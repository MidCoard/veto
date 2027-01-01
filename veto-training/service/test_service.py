from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

from atomic import replace_with_retry
from budget import Storage
from records import records
from server import Manager, atomic_json, checkpoints, handler, main, quality_report, training_report
from processes import Child
from selection_report import selection_report
from profiles import DEFAULTS, InvalidProfile, validate


class FakeChild:
    def __init__(self, *args, **kwargs):
        self.code = None
        self.closed = False
        self.args = args
        self.options = kwargs
        self.progress = kwargs.get("on_line", lambda line: None)
        if args and len(args[0]) > 2 and Path(args[0][2]).name == "check_architecture.py":
            self.code = 0

    def poll(self):
        return self.code

    def close(self):
        self.closed = True

    def resources(self):
        return {}


class RunReportTest(unittest.TestCase):
    def test_training_history_comes_from_verified_finished_checkpoint(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP")) as folder:
            output = Path(folder)
            checkpoint = output / "checkpoint-5000"
            checkpoint.mkdir()
            state_path = checkpoint / "trainer_state.json"
            state = {"global_step": 5000, "max_steps": 12500,
                     "best_model_checkpoint": str(output / "checkpoint-1250"),
                     "log_history": [{"step": 1250, "epoch": 1, "eval_loss": .179},
                                     {"step": 5000, "epoch": 4, "eval_loss": .275}],
                     "stateful_callbacks": {"EarlyStoppingCallback": {
                         "args": {"early_stopping_patience": 3},
                         "attributes": {"early_stopping_patience_counter": 3}}}}
            atomic_json(state_path, state)
            atomic_json(checkpoint / "complete.json", {
                "optimization_finished": True,
                "files": {"trainer_state.json": hashlib.sha256(state_path.read_bytes()).hexdigest()}})
            report = training_report(output, 5000)
            self.assertEqual("checkpoint-1250", report["bestCheckpoint"])
            self.assertTrue(report["earlyStopped"])
            self.assertEqual([.179, .275], [row["loss"] for row in report["validations"]])
            self.assertIsNone(training_report(output, 4900))
            atomic_json(state_path, {**state, "max_steps": 6000})
            self.assertIsNone(training_report(output, 5000))

    def test_quality_status_is_separate_and_completed_metrics_are_allowlisted(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP")) as folder:
            output = Path(folder)
            path = output / "quality-evaluation.json"
            model = output / "trained.gguf"
            model.touch()
            report = {"model": model.name, "status": "running", "completed": 7, "total": 8}
            atomic_json(path, report)
            self.assertEqual("running", quality_report(output, [str(model)])["status"])
            self.assertEqual({"status": "unavailable"}, quality_report(output, []))
            rate = dict(label="覆盖率", unit="rate", value=.75, internalId="private-id")
            count = dict(label="缺项", unit="count", value=2, warning=True)
            metrics = dict(samples=4, metrics=[rate, count], firstFailureIds=["private-id"])
            atomic_json(path, dict(report, status="failed", exported=metrics))
            self.assertEqual(.75, quality_report(output, [str(model)])["exported"][0]["value"])
            baseline = dict(metrics, metrics=[count, dict(rate, value=.5)])
            atomic_json(path, dict(report, status="completed", completed=8, exported=metrics, baseline=baseline))
            published = quality_report(output, [str(model)])
            self.assertEqual(model.name, published["model"])
            self.assertEqual(.5, published["baseline"][0]["value"])
            self.assertTrue(published["exported"][1]["warning"])
            self.assertNotIn("private-id", json.dumps(published))
            for changes in ({"samples": True}, {"metrics": [rate, rate]}, {"metrics": [count]},
                            {"metrics": [dict(rate, label="精度"), count]}, {"metrics": ["raw"]},
                            {"metrics": [dict(rate, unit="count", value=1), count]},
                            *({"metrics": [rate, dict(count, value=v)]} for v in (-1, .5, True, 2**53)),
                            *({"metrics": [dict(rate, value=v), count]} for v in (-.2, 1.01, True))):
                atomic_json(path, dict(report, status="completed", completed=8,
                                       exported=dict(metrics, **changes), baseline=baseline))
                self.assertEqual({"status": "invalid"}, quality_report(output, [str(model)]))

    def test_absent_and_invalid_evaluation_reports_are_distinct(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP")) as folder:
            output = Path(folder)
            self.assertIsNone(quality_report(output, []))
            for data in ("null", "{", "[]", '{"model":"folder/model.gguf"}',
                         '{"model":"model.gguf","status":"completed","completed":2,"total":2}'):
                (output / "quality-evaluation.json").write_text(data, encoding="utf-8")
                self.assertEqual({"status": "invalid"}, quality_report(output, ["model.gguf"]))


class ServiceTest(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("VETO_TEST_TMP", "work/tmp/training-service/tests"))
        base.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temporary.name).resolve()
        self.profile = self.root / "profile.properties"
        settings = self.custom_settings()
        model = Path(settings["base.model"])
        (model / "tokenizer.json").write_text('{}')
        (model / "model.safetensors").write_bytes(b'fixture')
        (self.root / "unused").touch()
        converter = self.root / "fake-llama"
        converter.mkdir()
        (converter / "convert_hf_to_gguf.py").touch()
        (converter / "llama-quantize.exe").touch()
        values = dict(settings, **{"output.directory":"models/old", "python":"unused", "llama.cpp":"fake-llama"})
        self.profile.write_text("\n".join(f"{k}={str(v).replace(chr(92), chr(47))}" for k,v in values.items()), encoding="utf-8")
        self.config = {"repository": str(self.root), "stateDirectory": str(self.root / "state"),
            "java": "unused", "trainingJar": "unused", "volumes": [str(self.root)],
            "reserveBytes": 0, "stateLimitBytes": 1_000_000, "modelLimitBytes": 1_000_000,
            "backendUrl": "http://127.0.0.1:8443", "profiles": [
                {"id": "secret", "name": "Secret", "scope": "fixture only", "properties": "profile.properties"}]}
        self.manager = Manager(self.config, FakeChild)

    def tearDown(self):
        self.manager.close()
        self.temporary.cleanup()

    def saved(self, table, manager=None):
        query = {"profiles": "SELECT payload FROM profiles WHERE NOT removed",
                 "customProfiles": "SELECT payload FROM profiles WHERE custom AND NOT removed",
                 "assets": "SELECT payload FROM assets", "runs": "SELECT payload FROM runs"}[table]
        with (manager or self.manager).store.transaction() as db:
            return [row["payload"] for row in db.execute(query + " ORDER BY ordinal")]

    def pages(self, kind, **kwargs):
        items = []
        page = 1
        while True:
            data = records(self.manager, dict(kind=kind, page=page, **kwargs))
            self.assertLessEqual(len(data["items"]), data["size"])
            items.extend(data["items"])
            if len(items) >= data["total"]:
                return items
            page += 1

    def action(self, route, **values):
        return self.manager.action(route.split("/"), {"revision": self.manager.revision, **values})

    def test_failed_startup_closes_socket_without_waiting_for_an_unstarted_thread(self):
        with (patch("server.argparse.ArgumentParser.parse_args"),
              patch("server.read_json", return_value=dict(self.config, port=0)),
              patch("server.faulthandler"), patch("server.ThreadingHTTPServer") as listener,
              patch("server.Manager", side_effect=ValueError("bad state"))):
            with self.assertRaisesRegex(ValueError, "bad state"):
                main()
        listener.return_value.shutdown.assert_not_called()
        listener.return_value.server_close.assert_called_once()

    def test_previous_cumulative_charge_cannot_lock_the_console_or_launch_a_worker(self):
        self.manager.close()
        state_dir = Path(self.config["stateDirectory"])
        accounting = state_dir / "accounting.json"
        atomic_json(accounting, {"used": 99_000_000, "files": {}})
        before = accounting.read_bytes()
        shared = self.root / "shared"
        shared.mkdir()
        (shared / "unrelated").write_bytes(b"z" * 10000)
        self.config["accounting"] = {"chargedBytes": 22_000_000, "limitBytes": 10_000_000,
                                     "roots": [str(shared)]}
        self.manager = Manager(self.config, FakeChild)
        state = self.manager.snapshot()
        self.assertNotIn("readOnlyReason", state)
        self.assertEqual(10_000_000, state["capacity"]["limitBytes"])
        self.assertLess(state["capacity"]["usedBytes"], 10000)
        self.assertTrue(self.action("profiles/secret/check")["ready"])
        self.assertIsNone(self.manager.worker)
        run = self.start()
        self.assertEqual("starting", run["status"])
        self.assertEqual(before, accounting.read_bytes())

    def test_capacity_recovers_without_restart_and_does_not_hide_history(self):
        self.config["accounting"] = {"limitBytes": 10_000_000}
        run = self.start()
        self.action("runs/" + run["id"] + "/stop", confirmed=True)
        output = self.manager.datasets.root
        output.mkdir(parents=True, exist_ok=True)
        retained = output / "retained"
        with retained.open("wb") as stream:
            stream.truncate(2_000_000)
        self.manager.tick()
        state = self.manager.snapshot()
        self.assertEqual(run["id"], self.pages("runs")[0]["id"])
        self.assertEqual(self.manager.storage.CAPACITY_WARNING, state["capacity"]["warning"])
        self.assertFalse(self.action("profiles/secret/check")["ready"])
        with self.assertRaisesRegex(ValueError, "上限"):
            self.start()
        with self.assertRaisesRegex(ValueError, "上限"):
            self.action("datasets/create", name="Any name", format="instruction")
        retained.unlink()
        self.assertNotIn("warning", self.manager.snapshot()["capacity"])
        self.assertTrue(self.action("profiles/secret/check")["ready"])
        self.assertIsNotNone(self.action("datasets/create", name="Other", format="instruction")["id"])

    def test_evaluation_is_exclusive_confirmed_and_releases_the_console(self):
        model = self.root / "arbitrary.gguf"
        model.write_bytes(b"GGUF")
        self.action("assets/create", name="Any", kind="model", path=str(model))
        asset = next(a for a in self.saved("assets") if a["name"] == "Any")
        with patch.object(self.manager, "evaluation") as evaluation:
            evaluation.active = False
            evaluation.snapshot.return_value = {"status": "idle"}
            with self.assertRaisesRegex(ValueError, "确认"):
                self.action("evaluation/start", asset=asset["id"])
            with self.assertRaisesRegex(ValueError, "GGUF"):
                self.action("evaluation/start", asset="unknown", confirmed=True)
            from test_evaluation import create_plan
            saved = create_plan(self.manager.evaluation_plans)
            binding = dict(planId=saved["id"], planRevision=saved["revision"])
            self.config["stateLimitBytes"] = 999_999
            with self.assertRaisesRegex(ValueError, "运行目录空间不足"):
                self.action("evaluation/start", asset=asset["id"], confirmed=True, **binding)
            evaluation.start.assert_not_called()
            self.config["stateLimitBytes"] = 2_000_000
            self.action("evaluation/start", asset=asset["id"], confirmed=True, **binding)
            evaluation.start.assert_called_once()
            evaluation.active = True
            self.assertTrue(self.manager.snapshot()["busy"])
            with self.assertRaises(ValueError):
                self.start()
            with self.assertRaisesRegex(ValueError, "评测"):
                self.action("assets/" + asset["id"] + "/remove", confirmed=True)
            with self.assertRaisesRegex(ValueError, "评测"):
                self.action("downloads/create", repo="Org/Model")
            self.action("evaluation/cancel", confirmed=True)
            evaluation.cancel.assert_called_once()
            self.assertTrue(model.exists())

    def test_all_training_purposes_check_files_before_launch(self):
        (self.root / "base-model/model.safetensors").unlink()
        with self.assertRaisesRegex(ValueError, "权重"):
            self.start()
        self.assertIsNone(self.manager.worker)

    def test_recipe_defaults_checked_are_frozen_for_launch(self):
        values = self.profile.read_text(encoding="utf-8").splitlines()
        self.profile.write_text("\n".join(line for line in values if not line.startswith("batch.size=")), encoding="utf-8")
        self.assertTrue(self.action("profiles/secret/check")["ready"])
        run = self.start()
        self.assertIn("batch.size=" + DEFAULTS["batch.size"], Path(run["properties"]).read_text(encoding="utf-8").splitlines())

    def test_asset_and_profile_share_first_nonblank_record_detection(self):
        settings = self.custom_settings()
        path = Path(settings["training.data"])
        renamed = path.with_name("renamed-training.jsonl")
        renamed.write_bytes(b"\n \t\n" + path.read_bytes())
        settings["training.data"] = str(renamed)
        self.action("assets/create", name="Renamed input", kind="dataset", path=str(renamed))
        self.action("profiles/create", name="Renamed task", settings=settings)
        renamed.write_text('\n{"instruction":"prompt","output":"answer"}\n', encoding="utf-8")
        with self.assertRaises(InvalidProfile) as raised:
            self.action("profiles/create", name="Wrong format", settings=settings)
        self.assertEqual("training.data", raised.exception.field)

    def test_upload_and_direct_dataset_recipe(self):
        import io
        result = self.action("datasets/create", name="Manual", format="native_tools")
        identifier = result["id"]
        record = b'{"messages":[{"role":"assistant","content":"done"}],"tools":[]}\n'
        for revision, split in enumerate(("train", "validation")):
            self.manager.upload_dataset(identifier, {"datasetRevision":[str(revision)], "split":[split]}, len(record), io.BytesIO(record))
        settings = self.custom_settings()
        settings["training.data"] = settings["validation.data"] = ""
        self.action("profiles/create", name="From dataset", settings=settings, dataset=identifier, datasetRevision=2)
        profile = next(p for p in self.saved("profiles") if p["name"] == "From dataset")
        self.assertIn("exports", self.manager.profile_settings(profile)["training.data"])
        rows = {row["id"]: row for row in self.pages("profiles")}
        self.assertEqual(identifier, rows[profile["id"]]["datasetId"])
        self.assertIsNone(rows["secret"]["datasetId"])
        fake = self.manager.datasets.root / identifier / "exports" / "2-12345678"
        fake.mkdir()
        for split in ("train", "validation"):
            (fake / (split + ".jsonl")).write_bytes(record)
        self.assertIsNone(self.manager.datasets.snapshot_owner(fake / "train.jsonl", fake / "validation.jsonl"))
        self.assertIsNone(self.manager.worker)

    def test_dataset_purge_protects_references_and_removes_unused_registrations(self):
        identifier = self.action("datasets/create", name="Retired", format="native_tools")["id"]
        record = {"messages": [{"role": "assistant", "content": "fixture"}], "tools": []}
        for revision, split in enumerate(("train", "validation")):
            self.action(f"datasets/{identifier}/save", datasetRevision=revision, split=split, record=record)
        settings = self.custom_settings()
        self.action("profiles/create", name="Uses retired data", settings=settings,
                    dataset=identifier, datasetRevision=2)
        task = next(profile for profile in self.saved("profiles") if profile["name"] == "Uses retired data")
        target = self.manager.datasets.directory(identifier)
        self.action(f"datasets/{identifier}/archive", datasetRevision=2)
        route = f"datasets/{identifier}/purge"

        def purge(**values):
            return self.action(route, **{"confirmed": True, "datasetRevision": 3, **values})

        with self.assertRaisesRegex(ValueError, "刷新"):
            purge(revision=-1)
        with self.assertRaisesRegex(ValueError, "任务.*Uses retired data"):
            purge()
        self.action(f"profiles/{task['id']}/remove")
        frozen = dict(id="frozen", name="Frozen run", properties=task["properties"], archived=True)
        frozen.update(profile=task["id"], status="interrupted", progress={}, output=str(self.root / "frozen"))
        self.manager.catalog.save(frozen)
        with self.assertRaisesRegex(ValueError, "运行.*Frozen run"):
            purge()
        with self.manager.store.transaction() as db:
            db.execute("DELETE FROM runs WHERE id='frozen'")
        plans = self.manager.evaluation_plans.store
        payload = json.dumps(dict(id="fixture", name="Retired data", revision=1, dataset=identifier, datasetRevision=2))
        with plans.transaction() as db:
            db.execute("""INSERT INTO evaluation_plans (payload, search_text)
                          VALUES (%s::json, %s)""", (payload, ["retired data"]))
        with self.assertRaisesRegex(ValueError, "评测方案"):
            purge()
        with plans.transaction() as db:
            db.execute("DELETE FROM evaluation_plans WHERE id = 'fixture'")
        self.assertTrue(target.exists())
        self.assertTrue(any(Path(asset["path"]).is_relative_to(target) for asset in self.saved("assets")))
        with patch.object(self.manager, "busy", return_value=True):
            with self.assertRaisesRegex(ValueError, "等待当前任务"):
                purge()
        self.assertEqual({"deleted": True}, purge())
        self.assertFalse(target.exists())
        self.assertTrue(Path(task["properties"]).exists())
        self.assertTrue(Path(settings["training.data"]).exists())
        self.assertFalse(any(Path(asset["path"]).is_relative_to(target) for asset in self.saved("assets")))
        restored = Manager(self.config, FakeChild)
        self.assertEqual(self.saved("assets", restored), self.saved("assets"))

    def test_download_pause_resume_and_register(self):
        row = self.action("downloads/create", repo="org/model", revisionName="main", token="hf_testing")
        worker = self.manager.downloads.worker
        self.assertEqual("hf_testing", worker.args[2]["HF_TOKEN"])
        self.assertNotIn("hf_testing", json.dumps(self.manager.downloads.active()))
        command_file = Path(worker.args[0][-1])
        self.assertNotIn("hf_testing", command_file.read_text(encoding="utf-8"))
        self.action(f"downloads/{row['id']}/pause")
        self.assertTrue(worker.closed)
        self.action(f"downloads/{row['id']}/resume")
        model = Path(row["path"])
        model.mkdir(parents=True)
        (model / "config.json").write_text('{}')
        self.manager.downloads.worker.progress('{"status":"completed","total":5,"downloaded":5}')
        self.manager.downloads.worker.code = 0
        self.manager.tick()
        self.assertTrue(any(a["path"] == model.as_posix() for a in self.saved("assets")))
        self.assertEqual([], self.pages("downloads"))

    def test_model_used_by_task_can_be_removed_with_confirmation(self):
        path = self.root / "base-model"
        asset = next(a for a in self.saved("assets") if a["kind"] == "model" and Path(a["path"]) == path)
        self.action(f"assets/{asset['id']}/remove", confirmed=True)
        self.assertFalse(path.exists())
        self.assertIsNotNone(self.manager.catalog.get("profiles", "secret"))

    def test_runtime_exception_survives_progress_shutdown_and_exit(self):
        run = self.start()
        evidence = {"type": "runtime_diagnostic", "kind": "training_exception",
                    "message": "injected CUDA failure", "optimizer_step": 12,
                    "micro_step": 3, "input_tokens": 123, "cuda_error_code": None,
                    "progress_state": "recent_progress", "traceback": "injected traceback"}
        self.manager.progress(run, json.dumps(evidence))
        self.manager.progress(run, json.dumps({"type": "step_complete", "step": 12}))
        for kind in ("monitor_incomplete", "monitor_unavailable", "windows_driver_event", "slow_step"):
            self.manager.progress(run, json.dumps({"type": "runtime_diagnostic", "kind": kind,
                                                  "message": "secondary warning"}))
            self.assertEqual(evidence, run["diagnostic"])
        self.assertTrue(run["monitorStatus"]["incomplete"])
        self.manager.progress(run, json.dumps({"type": "runtime_diagnostic", "kind": "monitor_ended",
                                              "incomplete": True}))
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertEqual("failed", run["status"])
        self.assertIn("injected CUDA failure", run["message"])
        self.assertEqual(evidence, run["diagnostic"])
        self.assertIn("unknown", run["message"])

    def test_native_worker_exit_preserves_actual_code_and_incomplete_monitor(self):
        run = self.start()
        self.manager.progress(run, json.dumps({"type": "runtime_diagnostic", "kind": "windows_monitor_started"}))
        (self.manager.state_dir / (run["id"] + ".log")).write_text(
            "java.io.IOException: Training subprocess exited with code -1073741819\n", encoding="utf-8")
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertEqual("failed", run["status"])
        self.assertEqual(-1073741819, run["diagnostic"]["native_process_exit_code"])
        self.assertIsNone(run["diagnostic"]["cuda_error_code"])
        self.assertTrue(run["monitorStatus"]["incomplete"])
        self.assertIn("-1073741819", self.pages("runs")[0]["message"])

    def test_final_reader_exception_keeps_worker_memory_evidence(self):
        run = self.start()
        worker = self.manager.worker
        evidence = {"type": "runtime_diagnostic", "kind": "training_exception",
                    "message": "injected CUDA OOM", "cuda_error_code": None}
        resources = {"status": "available", "job_commit_limit_bytes": 10_000_000_000,
                     "reported_peak_job_commit_bytes": 9_800_000_000}
        worker.code = 1
        with patch.object(worker, "resources", return_value=resources), patch.object(
                worker, "close", side_effect=lambda: self.manager.enqueue(run, json.dumps(evidence))):
            self.manager.tick()
        self.assertEqual("failed", run["status"])
        self.assertEqual("training_exception", run["diagnostic"]["kind"])
        self.assertEqual(resources, run["diagnostic"]["worker_resources"])
        self.assertIn("injected CUDA OOM", run["message"])

    def test_launcher_cleanup_error_preserves_original_message_and_chain(self):
        run = self.start()
        trace = ('Exception in thread "main" java.io.IOException: Training descendant did not retire\n'
                 '\tat TrainingProcess.run(TrainingProcess.java:99)\n'
                 'Caused by: java.util.concurrent.TimeoutException\n')
        trace = trace.replace("\n", "\r\n")
        (self.manager.state_dir / (run["id"] + ".log")).write_bytes(
            ("unrelated worker preamble\r\n" + trace).encode("utf-8"))
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertEqual("java.io.IOException", run["diagnostic"]["exception_type"])
        self.assertEqual(trace, run["diagnostic"]["traceback"])
        self.assertEqual("Training descendant did not retire", run["diagnostic"]["message"])
        self.assertIn("Training descendant did not retire", run["message"])
        self.assertIsNone(run["diagnostic"]["cuda_error_code"])

    def test_resume_keeps_previous_failure_without_masking_new_worker(self):
        run = self.start()
        checkpoint = self.checkpoint(run)
        self.manager.worker.code = 1
        self.manager.tick()
        previous = dict(run["diagnostic"])
        self.action(f"runs/{run['id']}/resume", checkpoint=checkpoint.name, confirmed=True)
        run = self.manager.worker_run
        self.assertEqual(previous, run["previousDiagnostic"])
        self.assertNotIn("diagnostic", run)
        self.assertNotIn("monitorStatus", run)
        current = {"type": "runtime_diagnostic", "kind": "monitor_unavailable", "message": "new denied"}
        self.manager.progress(run, json.dumps(current))
        self.assertEqual(current, run["diagnostic"])

    def test_native_exit_retains_last_structured_training_position(self):
        run = self.start()
        location = {"type": "micro_start", "optimizer_step": 12, "micro_step": 3,
                    "sample_ids": [8214], "input_tokens": 6776}
        (self.manager.state_dir / (run["id"] + ".log")).write_text(
            '[OK] mixed stdout ' + json.dumps(location) + ' trailing console output\nException in thread "main" java.io.IOException: '
            'Training subprocess exited with code -1073741819\n', encoding="utf-8")
        self.manager.worker.code = 1
        self.manager.tick()
        evidence = run["diagnostic"]
        self.assertEqual(run["id"], evidence["run_id"])
        for key in ("optimizer_step", "micro_step", "sample_ids", "input_tokens"):
            self.assertEqual(location[key], evidence[key])
        self.assertEqual("forward_backward", evidence["phase"])
        self.assertIsNone(evidence["cuda_error_code"])

    def test_worker_memory_query_failure_is_visible_without_hiding_exit(self):
        run = self.start()
        worker = self.manager.worker
        worker.code = 1
        with patch.object(worker, "resources", side_effect=PermissionError("injected query denied")):
            self.manager.tick()
        self.assertEqual("process_exit", run["diagnostic"]["kind"])
        self.assertEqual("unavailable", run["diagnostic"]["worker_resources"]["status"])
        self.assertIn("injected query denied", run["message"])

    def test_training_limits_only_use_available_processors(self):
        from processes import limited_affinity
        self.assertEqual(0b10100, limited_affinity(0b110100, 2))
        self.assertEqual(0b110100, limited_affinity(0b110100, 8))
        for value in (True, 0, -1, 2.5):
            with self.assertRaises(ValueError):
                limited_affinity(0b110100, value)
        self.config["trainingCpuLimit"] = 2
        self.start()
        self.assertEqual(2, self.manager.worker.options["training_cpu_limit"])
        self.assertEqual("2", self.manager.env(True)["OMP_NUM_THREADS"])
        self.assertEqual("1", self.manager.env()["OMP_NUM_THREADS"])

    @unittest.skipUnless(os.name == "nt", "Windows job accounting")
    def test_real_child_reports_job_memory_before_handle_closes(self):
        import sys
        child = Child([sys.executable, "-c", "data=bytearray(1000000);print(len(data))"],
                      self.root, dict(os.environ), self.root / "resource-test.log",
                      backend=True, memory_limit=256_000_000)
        deadline = time.monotonic() + 10
        try:
            while child.poll() is None:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            resources = child.resources()
            self.assertEqual(0, child.poll())
            self.assertEqual(256_000_000, resources["job_commit_limit_bytes"])
            self.assertGreater(resources["reported_peak_job_commit_bytes"], 1_000_000)
        finally:
            child.close()

    def test_stop_preserves_checkpoint_and_archive_restores_record(self):
        run = self.start()
        checkpoint = self.checkpoint(run)
        self.action(f"runs/{run['id']}/stop", confirmed=True)
        self.assertEqual("interrupted", run["status"])
        self.assertTrue(checkpoint.exists())
        self.action(f"runs/{run['id']}/archive")
        self.assertTrue(self.manager.catalog.get("runs", run["id"])["archived"])
        self.action(f"runs/{run['id']}/restore")
        self.assertFalse(self.manager.catalog.get("runs", run["id"])["archived"])

    def test_asset_registration_removal_preserves_files_and_tasks(self):
        self.custom_settings()
        path = self.root / "registered.jsonl"
        path.write_text('{"messages":[{"role":"assistant","content":"done"}],"tools":[]}\n')
        original = path.read_bytes()
        self.action("assets/create", kind="dataset", name="Training", path=str(path))
        asset = self.saved("assets")[-1]
        self.assertEqual("native_tools", asset["format"])
        with self.assertRaises(ValueError):
            self.action("assets/create", kind="dataset", name="Duplicate", path=str(path))
        self.action("assets/" + asset["id"] + "/remove")
        self.assertEqual(original, path.read_bytes())
        self.assertIsNotNone(self.manager.catalog.get("profiles", "secret"))
        restored = Manager(self.config, FakeChild)
        self.assertNotIn(asset["id"], [a["id"] for a in self.saved("assets", restored)])
        restored.close()

    def test_task_removal_retains_registered_assets(self):
        assets = list(self.saved("assets"))
        self.action("profiles/secret/remove", confirmed=True)
        self.assertEqual(assets, self.saved("assets"))
        self.assertTrue(self.profile.exists())

    def test_asset_formats_and_references(self):
        from assets import describe, register
        self.custom_settings()
        model = register(self.root, {"kind":"model", "name":"Base", "path":"base-model"})
        row = describe(model)
        self.assertTrue(row["trainable"])
        self.assertEqual(["Secret"], self.pages("modelTasks", owner=self.pages("models")[0]["id"]))
        gguf = self.root / "model.gguf"
        gguf.write_bytes(b"GGUFfixture")
        model = register(self.root, {"kind":"model", "name":"Inference", "path":str(gguf)})
        self.assertFalse(describe(model)["trainable"])
        invalid = self.root / "invalid.jsonl"
        invalid.write_text('{"text":"unsupported"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            register(self.root, {"kind":"dataset", "name":"Bad", "path":str(invalid)})

    def start(self):
        self.action("profiles/secret/start", confirmed=True)
        return self.manager.worker_run

    def test_architecture_is_checked_again_before_creating_a_run(self):
        self.assertTrue(self.action("profiles/secret/check")["ready"])
        checks = []

        def incompatible(command, cwd, env, log, **options):
            self.assertEqual("check_architecture.py", Path(command[2]).name)
            self.assertEqual("-1", env["CUDA_VISIBLE_DEVICES"])
            self.assertEqual("1", env["HF_HUB_OFFLINE"])
            self.assertTrue(options["backend"])
            child = FakeChild()
            child.code = 3
            options["on_line"]("architecture another_model 4.1.0")
            options["on_line"]("private local path")
            checks.append(child)
            return child

        self.manager.factory = incompatible
        before = list(self.saved("runs"))
        result = self.action("profiles/secret/check")
        self.assertFalse(result["ready"])
        self.assertIn("Transformers 4.1.0", result["issues"][0])
        self.assertNotIn("private", str(result))
        with self.assertRaisesRegex(ValueError, "another_model"):
            self.start()
        self.assertEqual(before, self.saved("runs"))
        self.assertEqual(2, len(checks))
        self.assertTrue(all(child.closed for child in checks))

    def test_unavailable_probe_never_admits_training(self):
        with patch.object(self.manager, "factory", side_effect=OSError("probe failed")):
            self.assertFalse(self.action("profiles/secret/check")["ready"])
        child = FakeChild()
        with patch.object(self.manager, "factory", return_value=child), \
                patch("readiness.time.monotonic", side_effect=[0, 121]):
            self.assertIn("超时", self.action("profiles/secret/check")["issues"][0])
        self.assertTrue(child.closed)
        self.assertIsNone(self.manager.worker)
        self.assertFalse(self.manager.busy())

    def test_cold_import_can_finish_in_the_second_minute(self):
        child = FakeChild()
        with patch.object(self.manager, "factory", return_value=child), \
                patch.object(child, "poll", side_effect=[None, 0]), \
                patch("readiness.time.monotonic", side_effect=[0, 61]):
            self.assertTrue(self.action("profiles/secret/check")["ready"])
        self.assertTrue(child.closed)
        self.assertIsNone(self.manager.worker)

    def test_slow_architecture_check_allows_live_state_and_reserves_worker(self):
        for operation in ("check", "start"):
            entered, finish = threading.Event(), threading.Event()

            def probe(*_):
                entered.set()
                if not finish.wait(10):
                    raise TimeoutError("preflight never released")

            with self.subTest(operation=operation), patch("server.architecture_issue", probe), \
                    ThreadPoolExecutor(max_workers=2) as pool:
                request = pool.submit(self.action, "profiles/secret/" + operation, confirmed=True)
                try:
                    self.assertTrue(entered.wait(5))
                    state = pool.submit(self.manager.snapshot).result(timeout=3)
                    self.assertTrue(state["busy"])
                    self.assertIsNone(self.manager.worker)
                    with self.assertRaises(ValueError):
                        self.start()
                    with self.assertRaises(ValueError):
                        self.action("profiles/secret/remove")
                    with self.assertRaises(ValueError):
                        self.action("evaluation/start", confirmed=True)
                finally:
                    finish.set()
                result = request.result(timeout=5)
                if operation == "check":
                    self.assertTrue(result["ready"])
                    self.assertFalse(self.manager.busy())
                else:
                    self.assertIsNotNone(self.manager.worker)
                    self.assertEqual(1, len(self.saved("runs")))

    def test_stop_during_preflight_prevents_late_launch(self):
        def stop(*_):
            self.action("service/stop")

        with patch("server.architecture_issue", stop), self.assertRaises(ValueError):
            self.start()
        self.assertTrue(self.manager.stopping)
        self.assertFalse(self.manager.busy())
        self.assertIsNone(self.manager.worker)
        self.assertEqual([], self.saved("runs"))

    def custom_settings(self):
        model = self.root / "base-model"
        model.mkdir(exist_ok=True)
        (model / "config.json").write_text('{}')
        for name in ("train.jsonl", "validation.jsonl"):
            (self.root / name).write_text('{"messages":[{"role":"assistant","content":"done"}],"tools":[]}\n', encoding="utf-8")
        return dict(DEFAULTS, **{"base.model": str(model), "training.data": str(self.root / "train.jsonl"),
                               "validation.data": str(self.root / "validation.jsonl"),
                               "output.directory": str(self.root / "chosen-output")})

    def test_model_removal_deletes_managed_external_and_hf_cache_contents(self):
        managed = self.root / "veto-training/models/downloaded"
        external = self.root / "external-model"
        for path in (managed, external):
            path.mkdir(parents=True)
            (path / "config.json").write_text('{}')
            (path / "model.safetensors").write_bytes(b'fixture')
        self.action("assets/create", kind="model", name="Managed", path=str(managed))
        asset = self.saved("assets")[-1]
        downloads = self.manager.downloads
        with downloads.store.transaction() as db:
            downloads.insert(db, dict(id="download", repo="org/model", requestedRevision="main",
                                      status="completed", registered=True, path=str(managed), downloaded=1, total=1))
        self.action(f"assets/{asset['id']}/remove", confirmed=True)
        self.assertFalse(managed.exists())
        with downloads.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM download_jobs WHERE id = 'download'").fetchone())
        self.action("assets/create", kind="model", name="External", path=str(external))
        asset = self.saved("assets")[-1]
        self.action(f"assets/{asset['id']}/remove", confirmed=True)
        self.assertFalse(external.exists())
        snapshot = self.root / "cache/models--org--model/snapshots/abc"
        snapshot.mkdir(parents=True)
        (snapshot / "config.json").write_text('{}')
        (snapshot / "model.safetensors").write_bytes(b'fixture')
        self.action("assets/create", kind="model", name="Cached", path=str(snapshot))
        asset = self.saved("assets")[-1]
        self.action(f"assets/{asset['id']}/remove", confirmed=True)
        self.assertFalse((self.root / "cache/models--org--model").exists())

    def test_record_counts_apply_to_every_task_and_invalidate_on_change(self):
        from assets import record_count
        settings = self.custom_settings()
        self.action("profiles/create", name="Counted", settings=settings)
        row = next(p for p in self.pages("profiles") if p["name"] == "Counted")
        self.assertEqual({"training.data":1,"validation.data":1}, row["counts"])
        path = self.root / "train.jsonl"
        path.write_bytes(b'{}\n\n{}')
        self.assertEqual(2, record_count(path))
        path.write_bytes(b'{}\n')
        self.assertEqual(1, record_count(path))
        self.assertIsNone(record_count(self.root / "missing.jsonl"))

    def test_core_template_preserves_purpose_and_checks_before_launch(self):
        (self.root / "base-model/tokenizer.json").unlink()
        settings = self.custom_settings()
        settings["prompt.format"] = "raw"
        settings["sequence.length"] = "1024"
        for filename, text in (("train.jsonl", "train"), ("validation.jsonl", "validation")):
            (self.root / filename).write_text(json.dumps({"instruction":text,"output":json.dumps({"relevance":"HIGH","danger":"SAFE","reason":"test"})}) + "\n", encoding="utf-8")
        core = self.root / "core.properties"
        core.write_text("python=unused\nllama.cpp=fake-llama\nmodel.name=veto-slm\nprompt.format=raw\nsequence.length=1024\n"
                        'preflight.output.fields={"relevance":["HIGH"],"danger":["SAFE"],"reason":[]}\n'
                        "preflight.group.field=scenarioGroup\n", encoding="utf-8")
        self.config["profiles"].append({"id":"renamed-core","name":"Renamed template",
                                        "properties":"core.properties","enabled":False})
        self.action("profiles/create", name="Core run", template="renamed-core", settings=settings)
        profile = next(p for p in self.saved("profiles") if p["name"] == "Core run")
        recipe = Path(profile["properties"]).read_text(encoding="utf-8")
        self.assertIn("model.name=veto-slm", recipe)
        self.assertEqual("renamed-core", profile["purpose"])
        self.assertIsNone(self.manager.worker)
        check_path = f"profiles/{profile['id']}/check"
        readiness = self.action(check_path)
        self.assertEqual({"training.data":1,"validation.data":1}, readiness["counts"])
        self.assertFalse(readiness["ready"])
        self.assertEqual(["模型缺少 tokenizer.json。"], readiness["issues"])
        validation = self.root / "validation.jsonl"
        valid = validation.read_text(encoding="utf-8")
        validation.write_text((self.root / "train.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
        self.assertTrue(any("重复" in issue for issue in self.action(check_path)["issues"]))
        validation.write_text(json.dumps({"instruction":"different","output":"{}"}), encoding="utf-8")
        self.assertTrue(any("无效" in issue for issue in self.action(check_path)["issues"]))
        validation.write_text(valid, encoding="utf-8")
        with self.assertRaises(ValueError):
            self.action("profiles/" + profile["id"] + "/start", confirmed=True)
        self.assertEqual([], self.saved("runs"))
        with patch("server.check", return_value={"ready":True,"issues":[],"counts":{}}):
            self.action("profiles/" + profile["id"] + "/start", confirmed=True)
        self.assertIn("model.name=veto-slm", Path(self.saved("runs")[-1]["properties"]).read_text())

    def test_template_labels_are_explicit_and_independent_of_identity(self):
        settings = self.custom_settings()
        settings["prompt.format"] = "instruction"
        for filename, text in (("train.jsonl", "one"), ("validation.jsonl", "two")):
            (self.root / filename).write_text(json.dumps(dict(instruction=text, output='{"sku":"x"}',
                                                            groupId=0)) + "\n", encoding="utf8")
        template = self.root / "labels.properties"
        template.write_text("python=unused\nllama.cpp=fake-llama\nmodel.name=any\n", encoding="utf8")
        self.config["profiles"].append(dict(id="screening", name="Any", properties=template.name))
        self.action("profiles/create", name="Any task", template="screening", settings=settings)
        profile = self.saved("customProfiles")[-1]
        check = f"profiles/{profile['id']}/check"
        self.assertTrue(self.action(check)["ready"])
        template.write_text('preflight.output.fields={"sku":["x"]}\n', encoding="utf8")
        self.assertTrue(self.action(check)["ready"])
        template.write_text('preflight.output.fields={"sku":["x"]}\npreflight.group.field=groupId\n', encoding="utf8")
        self.assertIn("重复", self.action(check)["issues"][0])
        for schema in ('{"sku":["y"]}', '[]', '{'):
            template.write_text("preflight.output.fields=" + schema, encoding="utf8")
            self.assertFalse(self.action(check)["ready"])

    def test_state_import_is_atomic_and_source_is_retired_after_commit(self):
        from assets import entry
        from catalog import Catalog
        from store import database
        project = self.root / "import"
        project.mkdir()
        path = project / "state.json"
        profile = dict(id="starter", name="Template", properties=str(self.profile))
        asset = entry(self.root / "base-model", "model")
        history = dict(revision=38, runs=[dict(id="prior", profile="starter", properties=str(self.profile),
                       output=str(project), status="running", progress={})], removedProfiles=["starter"])
        atomic_json(path, dict(history, assets=[asset, dict(asset, id="other")]))
        with self.assertRaisesRegex(ValueError, "重复"):
            Catalog(project, path, [profile], lambda: "now")
        with database(project).transaction() as db:
            for table in ("runs", "assets", "trainer_state"):
                self.assertIsNone(db.execute(f"SELECT 1 FROM {table}").fetchone())
        atomic_json(path, dict(history, assets=[asset]))
        catalog = Catalog(project, path, [profile], lambda: "now")
        self.assertEqual(39, catalog.bump())
        self.assertEqual("interrupted", catalog.get("runs", "prior")["status"])
        self.assertIsNone(catalog.get("profiles", "starter"))
        path.write_text("invalid after successful import", encoding="utf8")
        reopened = Catalog(project, path, [profile], lambda: "now")
        self.assertEqual(asset, reopened.get("assets", asset["id"]))
        self.assertEqual(40, reopened.bump())

    def test_deep_profile_page_projects_only_the_page_and_explicit_selection(self):
        with self.manager.store.transaction() as db:
            db.execute("""INSERT INTO profiles (id, name, terms, custom, enabled, payload)
                SELECT 'copy-'||n, 'Same', ARRAY['same','copy-'||n], true, true,
                       json_build_object('id','copy-'||n,'name','Same','properties','profile.properties','scope','S')
                FROM generate_series(1,10001) AS n ORDER BY n""")
        with patch.object(self.manager, "describe_profile", wraps=self.manager.describe_profile) as project:
            page = records(self.manager, dict(kind="profiles", q="SAME", page=1667, selected="secret"))
            self.assertEqual((10002, 10001, 5, 6), (page["count"], page["total"], len(page["items"]), project.call_count))
            self.assertTrue(all(row["duplicateName"] for row in page["items"]))
            self.assertEqual("copy-10001", page["items"][-1]["id"])
            self.assertEqual("secret", page["selected"]["id"])
        for query in ("%", "_", "same copy-1"):
            self.assertEqual(0, records(self.manager, dict(kind="profiles", q=query))["total"])

    def test_cursor_skips_ranking_and_counts_and_refreshes_after_catalog_changes(self):
        for i in range(14):
            self.action("profiles/create", name=f"Indexed {i}", settings=self.custom_settings())
        params = dict(kind="profiles", q="indexed", selected="secret")
        first = records(self.manager, params)
        self.assertTrue(first["cursor"])
        with self.manager.store.transaction() as db:
            with patch.object(db, "execute", wraps=db.execute) as traced:
                second = records(self.manager, dict(params, page=2, cursor=first["cursor"]))
                last = records(self.manager, dict(params, page=3, cursor=second["cursor"]))
                back = records(self.manager, dict(params, page=2, cursor=last["cursor"]))
                refreshed = records(self.manager, dict(params, page=2, cursor=back["cursor"]))
            statements = " ".join(str(call.args[0]).lower() for call in traced.call_args_list)
            self.assertNotIn("count(*)", statements)
            self.assertNotIn("offset %s", statements)
        self.assertEqual(second, back)
        self.assertEqual(back, refreshed)
        self.assertEqual(records(self.manager, dict(params, page=2)), second)
        self.assertEqual([f"Indexed {i}" for i in range(14)],
                         [item["name"] for group in (first, second, last) for item in group["items"]])
        for other in (dict(q="Indexed 1"), dict(selected=last["items"][0]["id"]), dict(page=3),
                      dict(kind="templates", q=""), dict(cursor="unknown")):
            request = dict(params, page=2, cursor=first["cursor"])
            request.update(other)
            actual = records(self.manager, request)
            request.pop("cursor")
            self.assertEqual(records(self.manager, request), actual)
        removed = first["items"][-1]["id"]
        self.action(f"profiles/{removed}/remove")
        changed = records(self.manager, dict(params, page=2, cursor=first["cursor"]))
        self.assertEqual(13, changed["total"])
        self.assertEqual(records(self.manager, dict(params, page=2)), changed)
        self.action("profiles/create", name="Indexed more", settings=self.custom_settings())
        self.assertEqual(14, records(self.manager, dict(params, page=3, cursor=changed["cursor"]))["total"])

    def test_indexed_search_keeps_field_boundaries_and_literal_unicode(self):
        with self.manager.store.transaction() as db:
            db.execute("""
                INSERT INTO profiles (id, name, terms, custom, enabled, payload)
                SELECT 'x-'||n, title, ARRAY[title, 'bcd'], true, true,
                       json_build_object('id','x-'||n,'name',title,'properties','profile.properties','scope','S')
                FROM (VALUES (1,'ab-bc'),(2,'abc'),(3,'上海_%'),(4,'海上_%'),(5,'ab')) AS names(n,title)
            """)
        for query, expected in (("海", 2), ("上海", 1), ("_%", 2), ("ABC", 1), ("abcd", 0)):
            with self.subTest(query=query):
                page = records(self.manager, dict(kind="profiles", q=query))
                self.assertEqual(expected, page["total"])
                self.assertEqual(expected, len(page["items"]))

    def test_large_lists_allow_create_start_restore_and_restart(self):
        for number in range(12):
            self.action("profiles/create", name=f"Task {number}", settings=self.custom_settings())
        task = next(p for p in self.saved("profiles") if p["name"] == "Task 11")
        for number in range(21):
            self.manager.catalog.save(dict(id=f"past-{number}", name="Repeat", profile=task["id"], status="interrupted",
                                progress={}, properties=task["properties"], output=str(self.root / "previous")))
        self.action("runs/past-0/archive")
        self.action("runs/past-0/restore")
        self.assertFalse(self.saved("runs")[0]["archived"])
        with patch("server.check", return_value={"ready": True, "issues": [], "counts": {}}):
            self.action(f"profiles/{task['id']}/start", confirmed=True)
        history = self.saved("runs")
        self.assertEqual(22, len(history))
        self.action(f"runs/{history[-1]['id']}/stop", confirmed=True)
        self.manager.close()
        self.manager = Manager(self.config, FakeChild)
        snapshot = self.manager.snapshot()
        self.assertTrue({"profiles", "downloads", "assets", "templates", "runs", "datasets"}.isdisjoint(snapshot))
        self.assertEqual(22, snapshot["runCount"])
        self.assertGreaterEqual(len(self.pages("profiles")), 12)
        self.assertEqual(22, len(self.pages("runs")))
        model = self.pages("models")[0]
        self.assertEqual(22, model["runCount"])
        self.assertEqual({r["id"] for r in history}, {r["id"] for r in self.pages("modelRuns", owner=model["id"])})
        selected = records(self.manager, dict(kind="profiles", selected=task["id"], q="tAsk 0"))
        self.assertEqual(["Task 0"], [item["name"] for item in selected["items"]])
        self.assertEqual(task["id"], selected["selected"]["id"])
        self.assertGreater(selected["selectedPage"], 1)
        last = records(self.manager, dict(kind="runs", q="REPEAT", page=999))
        self.assertEqual((21, 4, 3), (last["total"], last["page"], len(last["items"])))

    def test_selected_template_owns_runtime_and_edits_preserve_it(self):
        recipe = self.root / "another.properties"
        self.config["profiles"].append(dict(id="another", name="Another", properties=recipe.name))
        recipe.write_text("python=other-python\n", encoding="utf8")
        settings = self.custom_settings()
        with self.assertRaisesRegex(ValueError, "转换器"):
            self.action("profiles/create", name="Other", template="another", settings=settings)
        recipe.write_text("python=other-python\nllama.cpp=other-converter\ntimeout.seconds=1234\n", encoding="utf8")
        self.action("profiles/create", name="Other", template="another", settings=settings)
        identifier = next(p["id"] for p in self.saved("profiles") if p["name"] == "Other")
        recipe.write_text("python=new-python\nllama.cpp=new-converter\n", encoding="utf8")
        self.action(f"profiles/{identifier}/update", name="Renamed", settings=settings)
        current = self.manager.catalog.get("profiles", identifier)
        saved = Path(current["properties"]).read_text(encoding="utf8").splitlines()
        self.assertIn("python=other-python", saved)
        self.assertIn("llama.cpp=other-converter", saved)
        self.assertIn("timeout.seconds=1234", saved)
        current.pop("purpose")
        from catalog import set_profile
        with self.manager.store.transaction() as db:
            set_profile(db, self.root, current, True)
        with self.assertRaisesRegex(ValueError, "模板"):
            self.action(f"profiles/{identifier}/update", name="Again", settings=settings)

    def test_edit_keeps_frozen_run_recipe(self):
        settings = self.custom_settings()
        self.action("profiles/create", name="Original", settings=settings)
        profile = next(p for p in self.saved("profiles") if p["name"] == "Original")
        self.action("profiles/" + profile["id"] + "/start", confirmed=True)
        run = self.saved("runs")[-1]
        original = Path(run["properties"]).read_bytes()
        with self.assertRaises(ValueError):
            self.action("profiles/" + profile["id"] + "/update", name="Edited", settings=settings)
        self.manager.worker.code = 1
        self.manager.tick()
        settings["epochs"] = "5"
        self.action("profiles/" + profile["id"] + "/update", name="Edited", settings=settings)
        self.assertEqual(original, Path(run["properties"]).read_bytes())
        self.assertEqual("5", self.manager.profile_settings(self.manager.catalog.get("profiles", profile["id"]))["epochs"])

    def test_training_policy_persists_fixed_and_dynamic_patience(self):
        settings = self.custom_settings()
        settings["early.stopping.patience"] = "0"
        self.action("profiles/create", name="Fixed policy", settings=settings)
        profile = next(p for p in self.saved("profiles") if p["name"] == "Fixed policy")
        recipe = Path(profile["properties"]).read_text(encoding="utf-8")
        self.assertIn("early.stopping.patience=0", recipe)
        settings["early.stopping.patience"] = "3"
        self.action("profiles/" + profile["id"] + "/update", name="Dynamic policy", settings=settings)
        updated = self.manager.catalog.get("profiles", profile["id"])
        self.assertIn("early.stopping.patience=3", Path(updated["properties"]).read_text(encoding="utf-8"))
        settings["early.stopping.patience"] = "-1"
        with self.assertRaises(ValueError):
            self.action("profiles/" + profile["id"] + "/update", name="Invalid policy", settings=settings)

    def test_all_exports_are_registered_beyond_previous_catalog_and_output_limits(self):
        from assets import entry, register, record_count, references
        from catalog import add_asset
        assets = [entry(self.root / str(i), "model") for i in range(200)]
        with self.manager.store.transaction() as db:
            db.execute("DELETE FROM assets")
            for asset in assets:
                add_asset(db, asset)
        sample = self.root / "large.jsonl"
        sample.write_bytes(b'{"instruction":"x","output":"ok"}\n' * 200001)
        self.assertEqual(200001, record_count(sample))
        with self.manager.store.transaction() as db:
            add_asset(db, register(self.root, dict(kind="dataset", name="Long", path=str(sample))))
            for asset in references(self.root, {"base.model": "renamed"}):
                add_asset(db, asset)
        self.assertEqual(202, len(self.saved("assets")))
        run = self.start()
        output = Path(run["output"])
        (output / "gguf").mkdir(parents=True)
        for i in range(12):
            (output / "gguf" / f"variant-{i}.gguf").write_bytes(b"GGUFfixture")
        self.manager.worker.code = 0
        self.manager.tick()
        self.assertEqual(12, len(run["artifacts"]))
        linked = [a["path"] for a in self.pages("models", q="variant-") if a["runCount"] and
                  run["id"] in {r["id"] for r in self.pages("modelRuns", owner=a["id"])}]
        self.assertTrue(set(run["artifacts"]) <= set(linked))

    def test_all_complete_resumable_checkpoints_are_listed_in_step_order(self):
        for i in range(1, 8):
            checkpoint = self.root / f"checkpoint-{i}"
            checkpoint.mkdir()
            atomic_json(checkpoint / "complete.json", {"optimization_finished": i == 7})
        self.assertEqual([f"checkpoint-{i}" for i in range(6, 0, -1)], checkpoints(self.root))

    def test_completed_models_registered_and_visible_on_run(self):
        run = self.start()
        output = Path(run["output"])
        (output / "gguf").mkdir(parents=True)
        artifact = output / "gguf/model.gguf"
        artifact.write_bytes(b"GGUFfixture")
        self.manager.worker.code = 0
        self.manager.tick()
        self.assertEqual("completed", run["status"])
        self.assertIn(artifact.as_posix(), run["artifacts"])
        self.assertTrue(any(a["path"] == artifact.as_posix() for a in self.saved("assets")))
        atomic_json(output / "quality-evaluation.json",
                    dict(model=artifact.name, status="running", total=2, completed=0))
        for bad_header in (b"", b"broken"):
            artifact.write_bytes(bad_header)
            self.assertFalse(next(a for a in self.pages("models") if a["path"] == artifact.as_posix())["available"])
            row = self.pages("runs")[0]
            self.assertEqual("completed", row["status"])
            self.assertEqual(1, row["unavailableArtifactsCount"])
            self.assertEqual([artifact.name], self.pages("unavailableArtifacts", owner=run["id"]))
            self.assertEqual({"status": "unavailable"}, row["qualityReport"])
        artifact.write_bytes(b"GGUFfixture")
        self.assertEqual("running", self.pages("runs")[0]["qualityReport"]["status"])
        with patch("server.quality_report", side_effect=AssertionError("reopened quality report")):
            self.assertEqual([artifact.as_posix()], self.pages("artifacts", owner=run["id"]))
        self.assertTrue(self.pages("evaluationModels", q="model.gguf"))
        artifact.unlink()
        self.assertEqual([], self.pages("evaluationModels", q="model.gguf"))
        self.assertEqual([], self.pages("artifacts", owner=run["id"]))

    def test_export_retry_uses_completed_adapter_without_training_resume(self):
        run = self.start()
        output = Path(run["output"])
        adapter = output / "lora-adapter"
        adapter.mkdir(parents=True)
        (adapter / "adapter_config.json").write_text('{}')
        (adapter / "adapter_model.safetensors").write_bytes(b'adapter')
        point = self.checkpoint(run)
        (point / "complete.json").write_text('{"optimization_finished": true}')
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertEqual("failed", run["status"])
        self.assertEqual([], checkpoints(output))
        self.assertTrue(self.pages("runs")[0]["exportReady"])
        self.action(f"runs/{run['id']}/export", confirmed=True)
        run = self.manager.worker_run
        command_file = Path(self.manager.worker.args[0][-1])
        command = command_file.read_text()
        self.assertIn("action=export", command)
        self.assertNotIn("resume.checkpoint", command)
        self.assertEqual("exporting", run["status"])
        (output / "gguf").mkdir()
        (output / "gguf/model.gguf").write_bytes(b"GGUFfixture")
        self.manager.worker.code = 0
        self.manager.tick()
        self.assertEqual("completed", run["status"])

    def test_export_retry_requires_complete_merged_weights_or_finished_adapter(self):
        run = self.start()
        output = Path(run["output"])
        checkpoint = self.checkpoint(run)
        atomic_json(checkpoint / "complete.json", {"optimization_finished": True, "files": {"adapter_config.json": "old"}})
        (checkpoint / "adapter_config.json").write_text("{}", encoding="utf-8")
        merged = output / "merged"
        merged.mkdir()
        (merged / "config.json").write_text("{}", encoding="utf-8")
        atomic_json(merged / "model.safetensors.index.json", {"weight_map": {"one": "part-a.safetensors", "two": "part-b.safetensors"}})
        (merged / "part-a.safetensors").write_bytes(b"weights")
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertFalse(self.pages("runs")[0]["exportReady"])
        with self.assertRaisesRegex(ValueError, "没有可用于导出"):
            self.action(f"runs/{run['id']}/export", confirmed=True)
        (merged / "part-b.safetensors").write_bytes(b"weights")
        self.assertTrue(self.pages("runs")[0]["exportReady"])
        self.action(f"runs/{run['id']}/export", confirmed=True)
        run = self.manager.worker_run
        self.assertEqual("exporting", run["status"])

    def test_partial_gguf_from_failed_export_is_never_a_completion_shortcut(self):
        run = self.start()
        output = Path(run["output"])
        adapter = output / "lora-adapter"
        adapter.mkdir(parents=True)
        (adapter / "adapter_config.json").write_text('{}')
        (adapter / "adapter_model.safetensors").write_bytes(b'adapter')
        self.manager.worker.code = 1
        self.manager.tick()
        gguf = output / "gguf"
        gguf.mkdir()
        (gguf / "model-q4_k_m.gguf").write_bytes(b"GGUF-partial")
        self.action(f"runs/{run['id']}/export", confirmed=True)
        run = self.manager.worker_run
        self.assertEqual("exporting", run["status"])
        self.assertNotIn("artifacts", run)
        self.assertIsNotNone(self.manager.worker)

    def test_custom_recipe_persists_without_starting_training(self):
        settings = self.custom_settings()
        self.action("profiles/create", name="我的训练", settings=settings)
        self.assertIsNone(self.manager.worker)
        self.assertEqual([], self.saved("runs"))
        restored = Manager(self.config, FakeChild)
        profile = next(p for p in self.saved("profiles", restored) if p["name"] == "我的训练")
        self.assertEqual("16", restored.profile_settings(profile)["lora.rank"])
        identifier = profile["id"]
        self.action(f"profiles/{identifier}/start", confirmed=True)
        run = self.saved("runs")[-1]
        self.assertEqual((self.root / "chosen-output" / run["id"]).as_posix(), Path(run["output"]).as_posix())
        self.assertNotEqual(profile["properties"], run["properties"])
        self.assertIn("learning.rate=0.0001", Path(run["properties"]).read_text())
        self.assertIn("output.directory=" + Path(run["output"]).as_posix(), Path(run["properties"]).read_text())

    def test_remove_task_persists_and_retains_frozen_run_and_model(self):
        run = self.start()
        point = self.checkpoint(run)
        self.manager.worker.code = 1
        self.manager.tick()
        self.action("profiles/secret/remove")
        restored = Manager(self.config, FakeChild)
        self.assertIsNone(restored.catalog.get("profiles", "secret"))
        self.assertEqual(run["id"], self.saved("runs", restored)[0]["id"])
        self.assertTrue(point.exists())
        self.assertTrue(Path(run["properties"]).exists())
        self.action(f"runs/{run['id']}/resume", checkpoint=point.name, confirmed=True)
        run = self.manager.worker_run
        self.assertIsNotNone(self.manager.worker)

    def test_remove_running_task_is_rejected(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "暂停"):
            self.action("profiles/secret/remove")
        self.assertIsNotNone(self.manager.catalog.get("profiles", "secret"))

    def test_removed_custom_task_no_longer_uses_capacity_or_name(self):
        settings = self.custom_settings()
        self.action("profiles/create", name="temporary", settings=settings)
        identifier = self.saved("customProfiles")[0]["id"]
        self.action(f"profiles/{identifier}/remove")
        self.action("profiles/create", name="temporary", settings=settings)
        self.assertEqual(1, len(self.saved("customProfiles")))

    def test_custom_recipe_rejects_command_injection_and_invalid_parameters(self):
        settings = self.custom_settings()
        output_file = self.root / "output-file"
        output_file.write_text("not a directory")
        for changes in ({"python":"malicious"}, {"epochs":"3\naction=train"},
                        {"learning.rate":"NaN"}, {"lora.dropout":"1"},
                        {"batch.size":"0"}, {"sequence.length":"9999999"},
                        {"output.directory":str(output_file)}):
            with self.subTest(changes=changes), self.assertRaises(InvalidProfile):
                validate(self.root,"任务",dict(settings,**changes))
        self.assertIsNone(self.manager.worker)

    def test_custom_recipe_checks_data_and_local_model(self):
        settings = self.custom_settings()
        for key, value in [("base.model", "absent"), ("training.data", "missing.jsonl"),
                           ("validation.data", settings["training.data"]), ("prompt.format", "unsupported")]:
            with self.subTest(key=key), self.assertRaises(InvalidProfile):
                validate(self.root,"任务",dict(settings,**{key:value}))
        Path(settings["validation.data"]).write_text('{"instruction":"x","output":"y"}\n')
        with self.assertRaises(InvalidProfile) as error:
            validate(self.root,"任务",settings)
        self.assertEqual("validation.data",error.exception.field)

    def test_duplicate_recipe_name_is_not_saved_twice(self):
        settings = self.custom_settings()
        self.action("profiles/create",name="任务",settings=settings)
        with self.assertRaises(InvalidProfile):
            self.action("profiles/create",name="任务",settings=settings)
        self.assertEqual(1,len(self.saved("customProfiles")))

    def checkpoint(self, run):
        point = Path(run["output"]) / "checkpoint-100"
        point.mkdir(parents=True)
        (point / "complete.json").write_text('{"optimization_finished": false}')
        return point

    def test_confirmation_and_stale_revision_do_not_launch(self):
        with self.assertRaises(ValueError):
            self.action("profiles/secret/start")
        with self.assertRaises(ValueError):
            self.manager.action(["profiles", "secret", "start"], {"revision": -1, "confirmed": True})
        self.assertIsNone(self.manager.worker)

    def test_duplicate_start_rejected(self):
        run = self.start()
        self.assertTrue(Path(run["properties"]).is_file())
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(1, len(self.saved("runs")))

    def test_resume_uses_same_output_and_selected_checkpoint(self):
        run = self.start()
        point = self.checkpoint(run)
        self.manager.worker.code = 125
        self.manager.tick()
        self.action(f"runs/{run['id']}/resume", checkpoint=point.name, confirmed=True)
        run = self.manager.worker_run
        command_file = Path(self.manager.worker.args[0][-1])
        self.assertIn("action=resume", command_file.read_text())
        self.assertIn(point.as_posix(), command_file.read_text())
        self.assertEqual(1, len(self.saved("runs")))

    def test_resume_rejects_foreign_or_incomplete_checkpoint(self):
        run = self.start()
        self.manager.worker.code = 1
        self.manager.tick()
        for name in ("../checkpoint-100", "checkpoint-99"):
            with self.assertRaises(ValueError):
                self.action(f"runs/{run['id']}/resume", checkpoint=name, confirmed=True)

    def test_pause_while_starting_is_queued_until_worker_lock_exists(self):
        run = self.start()
        self.action(f"runs/{run['id']}/pause")
        self.assertEqual("pause_pending", run["status"])
        output = Path(run["output"])
        output.mkdir(parents=True)
        (output / "training.lock").touch()
        with patch("server.subprocess.run") as call:
            call.return_value.returncode = 0
            self.manager.tick()
        self.assertEqual("pausing", run["status"])

    def test_pause_request_is_not_saved_state(self):
        run = self.start()
        point = self.checkpoint(run)
        (point.parent / "training.lock").touch()
        with patch("server.subprocess.run") as call:
            call.return_value.returncode = 0
            self.action(f"runs/{run['id']}/pause")
            self.assertIn("TrainingCli", " ".join(call.call_args.args[0]))
        self.assertEqual("pausing", run["status"])
        (point.parent / "paused.checkpoint").write_text(point.name)
        self.manager.worker.code = 0
        self.manager.tick()
        self.assertEqual("paused", run["status"])

    def test_nonzero_exit_cannot_claim_pause_or_completion(self):
        run = self.start()
        point = self.checkpoint(run)
        (point.parent / "paused.checkpoint").write_text(point.name)
        self.manager.worker.code = 1
        self.manager.tick()
        self.assertEqual("failed", run["status"])

    def test_restart_marks_active_run_interrupted_and_never_restarts_training(self):
        self.start()
        restarted = Manager(self.config, FakeChild)
        self.assertEqual("interrupted", self.saved("runs", restarted)[0]["status"])
        self.assertIsNone(restarted.worker)

    def test_finished_optimization_is_not_resumable(self):
        run = self.start()
        point = self.checkpoint(run)
        (point / "complete.json").write_text('{"optimization_finished": true}')
        self.assertEqual([], checkpoints(point.parent))

    def test_progress_never_exposes_input_or_raw_messages(self):
        run = self.start()
        self.manager.progress(run, json.dumps({"type": "progress", "step": 5, "loss": .25,
                                               "input": "SECRET", "message": "SECRET"}))
        self.assertNotIn("SECRET", json.dumps(self.manager.snapshot()))
        self.assertEqual({"completed_step": 5, "loss": .25}, run["progress"])

    def test_step_start_and_complete_are_reported_immediately(self):
        run = self.start()
        self.manager.progress(run, json.dumps({"type": "step_start", "step": 1, "max_steps": 4}))
        self.assertEqual("running", run["status"])
        self.assertEqual("正在计算第 1 步。", run["message"])
        self.assertEqual(1, run["progress"]["current_step"])
        self.assertNotIn("completed_step", run["progress"])
        self.manager.progress(run, json.dumps({"type": "step_complete", "step": 1, "max_steps": 4}))
        self.assertEqual("已完成第 1 步。", run["message"])
        self.assertEqual(1, run["progress"]["completed_step"])

    def test_step_events_do_not_overwrite_pause_lifecycle(self):
        run = self.start()
        for status in ("pause_pending", "pausing"):
            run["status"] = status
            self.manager.progress(run, '{"type":"step_start","step":2,"max_steps":4}')
            self.assertEqual(status, run["status"])
            self.assertEqual(2, run["progress"]["current_step"])

    def test_full_numeric_queue_cannot_drop_training_completion(self):
        run = self.start()
        for index in range(100):
            self.manager.enqueue(run, json.dumps(
                {"type": "prepare", "prepare_step": index, "prepare_total": 100}))
        self.manager.enqueue(run, '{"type":"phase_complete","phase":"training"}')
        self.manager.tick()
        self.assertEqual("exporting", run["status"])
        self.assertEqual(99, run["progress"]["prepare_step"])

    def test_coalesced_steps_retain_completed_and_current_counts(self):
        run = self.start()
        self.manager.enqueue(run, '{"type":"step_complete","step":1,"max_steps":4}')
        self.manager.enqueue(run, '{"type":"step_start","step":2,"max_steps":4}')
        self.manager.tick()
        self.assertEqual(1, run["progress"]["completed_step"])
        self.assertEqual(2, run["progress"]["current_step"])
        self.assertEqual("正在计算第 2 步。", run["message"])

    def test_microbatch_diagnostics_never_change_training_metrics(self):
        run = self.start()
        self.manager.enqueue(run, '{"type":"micro_start","optimizer_step":7,"micro_step":1}')
        self.manager.tick()
        self.assertEqual({}, run["progress"])
        self.assertEqual("starting", run["status"])
        self.assertTrue(self.manager.metrics.empty())

    def test_validation_progress_does_not_advance_optimizer_and_survives_coalescing(self):
        run = self.start()
        self.manager.enqueue(run, '{"type":"step_complete","step":8}')
        self.manager.enqueue(run, '{"type":"validation_progress","validation_completed":2,"validation_total":4,"validation_optimizer_step":8}')
        self.manager.enqueue(run, '{"type":"validation_start","optimizer_step":8,"sample_ids":[2]}')
        self.manager.tick()
        self.assertEqual(8, run["progress"]["completed_step"])
        self.assertEqual(2, run["progress"]["validation_completed"])
        self.assertEqual("正在验证：2 / 4 条样本。", run["message"])
        self.manager.enqueue(run, '{"type":"step_start","step":9}')
        self.manager.tick()
        self.assertEqual("正在计算第 9 步。", run["message"])

    def test_prefixed_cuda_evidence_is_visible_before_the_worker_exits(self):
        run = self.start()
        worker = self.manager.worker
        failure = {"type":"runtime_diagnostic", "kind":"training_exception", "run_id":run["id"],
            "exception_type":"OutOfMemoryError", "message":"CUDA out of memory (injected)",
            "traceback":"ValueError: injected cause\nThe above exception caused\nOutOfMemoryError",
            "cuda_error_code":None, "optimizer_step":4, "micro_step":2, "sample_ids":[7], "input_tokens":6776}
        worker.progress('[OK] GPU: synthetic ' + json.dumps(failure) + ' trailing output')
        self.manager.tick()
        self.assertEqual(failure, run["diagnostic"])
        self.assertIs(worker, self.manager.worker)
        worker.code = 1
        self.manager.tick()
        self.assertEqual("failed", run["status"])
        for key, value in failure.items():
            self.assertEqual(value, run["diagnostic"][key])

    def test_concatenated_driver_and_progress_records_are_each_processed(self):
        run = self.start()
        records = [{"type":"step_complete", "step":3},
            {"type":"runtime_diagnostic", "kind":"windows_driver_event", "provider":"nvlddmkm",
             "event_id":153, "record_id":101, "message":"injected driver event", "optimizer_step":4},
            {"type":"step_start", "step":4}]
        prefix = '{"type":"step_complete","step":2}' * 65
        self.manager.worker.progress('prefix ' + prefix + ''.join(json.dumps(record) for record in records) + ' suffix')
        self.manager.tick()
        self.assertEqual(records[1], run["diagnostic"])
        self.assertEqual(3, run["progress"]["completed_step"])
        self.assertEqual(4, run["progress"]["current_step"])
        self.assertIsNotNone(self.manager.worker)
        self.assertIn("CUDA code=unknown", run["message"])

    def test_malformed_diagnostic_is_visible_without_misclassifying_plain_output(self):
        run = self.start()
        self.manager.worker.progress('[OK] normal output {not JSON}')
        self.manager.tick()
        self.assertNotIn("diagnostic", run)
        self.manager.worker.progress('{"type":"step_start","step":5}{"type":"runtime_diagnostic","kind":')
        self.manager.tick()
        self.assertEqual(5, run["progress"]["current_step"])
        self.assertEqual("monitor_incomplete", run["diagnostic"]["kind"])
        self.assertEqual("stdout", run["diagnostic"]["monitor"])
        self.assertTrue(run["monitorStatus"]["incomplete"])
        self.assertIsNotNone(self.manager.worker)

    def test_reader_recovery_preserves_the_incident_and_does_not_retry_training(self):
        run = self.start()
        worker = self.manager.worker
        failure = {"type":"runtime_diagnostic", "kind":"monitor_incomplete", "monitor":"windows",
                   "message":"injected read timeout", "timestamp":20}
        self.manager.progress(run, json.dumps(failure))
        self.manager.progress(run, json.dumps({"type":"runtime_diagnostic", "kind":"windows_monitor_recovered",
            "monitor":"windows", "incomplete":True, "timestamp":30}))
        self.assertEqual(failure, run["diagnostic"])
        self.assertEqual("windows_monitor_recovered", run["monitorStatus"]["kind"])
        self.assertTrue(run["monitorStatus"]["incomplete"])
        self.assertIs(worker, self.manager.worker)
        self.assertFalse(worker.closed)
        self.manager.progress(run, '{"type":"step_start","step":9}')
        self.assertEqual("正在计算第 9 步。", run["message"])
        self.assertEqual(failure, run["diagnostic"])
        self.manager.progress(run, '{"type":"runtime_diagnostic","kind":"training_exception","message":"injected CUDA failure"}')
        self.manager.progress(run, '{"type":"runtime_diagnostic","kind":"windows_monitor_recovered","incomplete":true}')
        self.assertEqual("training_exception", run["diagnostic"]["kind"])
        self.assertIn("injected CUDA failure", run["message"])

    def test_missing_driver_message_uses_raw_evidence_without_inventing_a_code(self):
        run = self.start()
        self.manager.progress(run, json.dumps({"type":"runtime_diagnostic", "kind":"windows_driver_event",
            "provider":"nvlddmkm", "event_id":153, "message":None,
            "raw_event_data":"injected EventData", "message_status":"unavailable"}))
        self.assertIn("injected EventData", run["message"])
        self.assertNotIn("Event 153: None", run["message"])
        self.assertIn("CUDA code=unknown", run["message"])

    def test_coalesced_micro_start_keeps_current_step_caption(self):
        run = self.start()
        self.manager.enqueue(run, '{"type":"step_complete","step":6}')
        self.manager.enqueue(run, '{"type":"step_start","step":7}')
        self.manager.enqueue(run, '{"type":"micro_start","optimizer_step":7,"micro_step":1}')
        self.manager.tick()
        self.assertEqual(6, run["progress"]["completed_step"])
        self.assertEqual(7, run["progress"]["current_step"])
        self.assertEqual("正在计算第 7 步。", run["message"])

    def test_coalesced_micro_complete_keeps_completed_step_caption(self):
        run = self.start()
        self.manager.enqueue(run, '{"type":"step_start","step":7}')
        self.manager.enqueue(run, '{"type":"step_complete","step":7}')
        self.manager.enqueue(run, '{"type":"micro_complete","optimizer_step":7,"micro_step":8}')
        self.manager.tick()
        self.assertEqual(7, run["progress"]["completed_step"])
        self.assertEqual("已完成第 7 步。", run["message"])

    def test_late_events_from_previous_launch_are_ignored(self):
        run = self.start()
        generation = self.manager.worker_generation
        self.manager.worker_generation += 1
        self.manager.progress(run, '{"type":"step_complete","step":9}', generation)
        self.assertNotIn("completed_step", run["progress"])

    def test_log_view_omits_repeated_map_progress_lines(self):
        run = self.start()
        path = Path(self.manager.state_dir) / (run["id"] + ".log")
        path.write_text("Map: 10%|██| 1000/10000\n[OK] Loaded 10000 records\n", encoding="utf-8")
        result = self.action("runs/" + run["id"] + "/logs")
        self.assertNotIn("Map:", result["text"])
        self.assertIn("Loaded 10000 records", result["text"])

    def test_converter_tensor_lines_update_export_progress(self):
        run = self.start()
        run["status"] = "exporting"
        self.manager.enqueue(run, "[ 5 / 338] blk.1.weight")
        self.manager.tick()
        self.assertEqual({"export_step": 5, "export_total": 338}, run["progress"])

    def test_configured_run_deadline_allows_long_training_then_preserves_recovery(self):
        run = self.start()
        point = self.checkpoint(run)
        worker = self.manager.worker
        self.config["runTimeoutSeconds"] = 345600
        self.manager.started = time.monotonic() - 172801
        self.manager.tick()
        self.assertIs(worker, self.manager.worker)
        self.assertFalse(worker.closed)
        self.manager.started = time.monotonic() - 345601
        self.manager.tick()
        self.assertTrue(worker.closed)
        self.assertIsNone(self.manager.worker)
        self.assertEqual("interrupted", run["status"])
        self.assertIn("345600", run["message"])
        self.assertTrue(point.is_dir())

    def test_default_run_deadline_remains_bounded(self):
        run = self.start()
        self.manager.started = time.monotonic() - 172801
        self.manager.tick()
        self.assertEqual("interrupted", run["status"])
        self.assertIn("172800", run["message"])

    def test_disk_stop_preserves_recovery_files(self):
        run = self.start()
        point = self.checkpoint(run)
        self.config["modelLimitBytes"] = 1
        worker = self.manager.worker
        self.manager.tick()
        self.assertTrue(worker.closed)
        self.assertEqual("interrupted", run["status"])
        self.assertTrue(point.exists())

    def test_stopping_service_waits_for_pause_and_closes_backend(self):
        run = self.start()
        point = self.checkpoint(run)
        (point.parent / "training.lock").touch()
        self.manager.backend = backend = FakeChild()
        self.manager.frontend = frontend = FakeChild()
        with patch("server.subprocess.run") as call:
            call.return_value.returncode = 0
            self.action("service/stop")
        self.assertFalse(self.manager.done.is_set())
        (point.parent / "paused.checkpoint").write_text(point.name)
        self.manager.worker.code = 0
        self.manager.tick()
        self.assertTrue(self.manager.done.is_set())
        self.assertTrue(backend.closed)
        self.assertTrue(frontend.closed)

    def test_application_environment_and_restart_limit(self):
        self.config["backend"] = {"port": 8443, "command": ["fixture"],
                                  "environment": {"JAVA_TOOL_OPTIONS": "fixture-plugin-directory"}}
        with patch("server.socket.create_connection", side_effect=OSError):
            for _ in range(3):
                self.manager.tick()
                self.assertIsNotNone(self.manager.backend)
                self.assertEqual("fixture-plugin-directory", self.manager.backend.args[2]["JAVA_TOOL_OPTIONS"])
                self.assertEqual(10_000_000_000, self.manager.backend.options["memory_limit"])
                self.manager.backend.code = 1
            self.manager.tick()
        self.assertIsNone(self.manager.backend)
        self.assertEqual("failed", self.manager.backend_status)

    def test_existing_foreign_listener_is_preserved(self):
        self.config["backend"] = {"port": 8443, "command": ["fixture"]}
        with patch("server.socket.create_connection"):
            self.manager.tick()
        self.assertIsNone(self.manager.backend)
        self.assertEqual("external", self.manager.backend_status)

    def test_service_stop_during_export_waits_without_requesting_pause(self):
        run = self.start()
        self.manager.progress(run, '{"type":"phase_complete","phase":"training"}')
        self.action("service/stop")
        self.assertTrue(self.manager.stopping)
        self.assertFalse(self.manager.done.is_set())
        self.assertEqual("exporting", run["status"])

    def test_disabled_profile_cannot_launch_through_api(self):
        from catalog import set_profile
        profile = self.manager.catalog.get("profiles", "secret")
        with self.manager.store.transaction() as db:
            set_profile(db, self.root, dict(profile, enabled=False), True)
        with self.assertRaises(ValueError):
            self.start()
        self.assertIsNone(self.manager.worker)

    def add_archive(self):
        (self.root / "config").mkdir(exist_ok=True)
        atomic_json(self.root / "config/evaluation-catalog.json",
                    dict(archive=dict(file="secret-selections.json", judge="secret-selection-v1"), datasets=[]))

    def test_selection_report_checks_version_counts_and_sensitive_fields(self):
        self.add_archive()
        path = self.root / "work/training-evaluations/secret-selections.json"
        path.parent.mkdir(parents=True)
        case = dict(expected=1, calls=1, hit=1, equivalent=1, invalid=0, duplicate=0, extra=0,
                    rangeErrors=0, boundaryErrors=0, completed=True, raw="sensitive")
        report = dict(judge="secret-selection-v1", model="example.gguf", modelSha256="0" * 64,
                      datasetSha256="1" * 64, cases=[case], rows=1, source="sensitive")
        atomic_json(path, report)
        result = selection_report(self.root)
        self.assertEqual("completed", result["status"])
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertEqual(1, result["cases"][0]["hit"])
        for invalid in (dict(report, judge="old"), dict(report, rows=2),
                        dict(report, model="outside/demo.gguf"), dict(report, cases=[]),
                        *(dict(report, cases=[dict(case, **changes)]) for changes in (
                            {"equivalent": 2}, {"hit": True}, {"expected": -1}, {"extra": 1}, {"rangeErrors": 1},
                            {"duplicate": 1, "calls": 1}, {"invalid": 1, "calls": 2}))):
            atomic_json(path, invalid)
            self.assertEqual({"status": "invalid"}, selection_report(self.root))
        path.write_bytes(b"{")
        self.assertEqual({"status": "invalid"}, selection_report(self.root))

    def test_http_review_revisions_are_independent_of_trainer_state(self):
        self.add_archive()
        report_file = self.root / "work/training-evaluations/secret-selections.json"
        report_file.parent.mkdir(parents=True)
        case = dict(expected=0, calls=0, hit=0, equivalent=0, invalid=0, duplicate=0, extra=0,
                    rangeErrors=0, boundaryErrors=0, completed=False)
        atomic_json(report_file, dict(judge="secret-selection-v1", model="example.gguf", modelSha256="0" * 64,
                                     datasetSha256="1" * 64, cases=[case], rows=1))
        revision = self.manager.revision
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.manager))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"

        def post(route, payload, token):
            return urlopen(Request(url + "/api/evaluation/" + route, data=json.dumps(payload).encode(),
                                   headers={"Origin": url, "X-Veto-CSRF": token}))

        try:
            with urlopen(url + "/api/selection-report") as response:
                report = json.load(response)
            self.assertTrue(report["cases"][0]["passed"])
            report_id = report["reportId"]
            payload = dict(confirmed=True, revision=0, row=1, reportId=report_id, disposition="fail", note="manual")
            with self.assertRaises(HTTPError) as unauthorized:
                post("review", payload, "invalid")
            self.assertEqual(403, unauthorized.exception.code)
            with self.assertRaises(HTTPError) as unconfirmed:
                post("review", dict(payload, confirmed=False), self.manager.token)
            self.assertEqual(409, unconfirmed.exception.code)
            case_url = url + f"/api/selection-case?row=1&report={report_id}"
            with urlopen(case_url) as response:
                detail = json.load(response)
            self.assertEqual("no-calls", detail["actual"]["status"])
            self.assertTrue(detail["review"]["automaticPassed"])
            with post("review", payload, self.manager.token) as response:
                self.assertFalse(json.load(response)["passed"])
            with self.assertRaises(HTTPError) as stale:
                post("review", payload, self.manager.token)
            self.assertEqual(409, stale.exception.code)
            with urlopen(case_url) as response:
                self.assertEqual("manual", json.load(response)["review"]["note"])
            with self.assertRaises(HTTPError) as cross_site:
                urlopen(Request(case_url, headers={"Sec-Fetch-Site": "cross-site"}))
            self.assertEqual(403, cross_site.exception.code)
            self.assertEqual(revision, self.manager.revision)
            self.assertFalse(self.manager.busy())
        finally:
            server.shutdown()
            server.server_close()

    def test_http_security_and_real_state(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.manager))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(url + "/api/state") as response:
                state = json.load(response)
            self.assertNotIn("profiles", state)
            with patch.object(self.manager.store, "transaction", side_effect=ValueError("Database unavailable")):
                with self.assertRaises(HTTPError) as failure:
                    urlopen(url + "/api/state")
                self.assertEqual(503, failure.exception.code)
                self.assertEqual({"error": "Database unavailable"}, json.load(failure.exception))
            with urlopen(url + "/api/records?kind=profiles&q=SECRET&page=2") as response:
                page = json.load(response)
            self.assertEqual(1, page["page"])
            self.assertIn("secret", [p["id"] for p in page["items"]])
            for query in ("kind=runs&page=0", "kind=runs&page=1&page=2", "kind=models&size=999", "kind=unknown"):
                with self.assertRaises(HTTPError) as failure:
                    urlopen(url + "/api/records?" + query)
                self.assertEqual(409, failure.exception.code)
            with urlopen(url + "/api/selection-report") as response:
                self.assertEqual({"status": "missing"}, json.load(response))
                self.assertEqual("no-store", response.headers["Cache-Control"])
            with self.assertRaises(HTTPError) as failure:
                urlopen(Request(url + "/api/selection-report", headers={"Sec-Fetch-Site": "cross-site"}))
            self.assertEqual(403, failure.exception.code)
            assets = self.root / "assets-fixture"
            (assets / "assets").mkdir(parents=True)
            (assets / "index.html").write_text('<meta name="csp-nonce" content="__VETO_NONCE__">')
            (assets / "assets/app-test.js").write_text('console.log("fixture")')
            with patch("server.ASSETS", assets):
                with urlopen(url + "/") as response:
                    html = response.read().decode()
                    policy = response.headers["Content-Security-Policy"]
                    self.assertNotIn("__VETO_NONCE__", html)
                    self.assertIn("'nonce-", policy)
                    self.assertNotIn("unsafe-inline", policy)
                    self.assertIn(html.split('content="')[1].split('"')[0], policy)
                with urlopen(url + "/assets/app-test.js") as response:
                    self.assertEqual(200, response.status)
                for path in ("/assets/../server.py", "/assets/%2e%2e/server.py", "/app.js"):
                    with self.assertRaises(HTTPError) as missing:
                        urlopen(url + path)
                    self.assertEqual(404, missing.exception.code)
            body = json.dumps({"revision": state["revision"], "confirmed": True}).encode()
            for headers in ({}, {"Origin": "https://evil.example", "X-Veto-CSRF": state["csrf"]}):
                with self.assertRaises(HTTPError) as failure:
                    urlopen(Request(url + "/api/profiles/secret/start", body, headers))
                self.assertEqual(403, failure.exception.code)
            with urlopen(Request(url + "/api/profiles/secret/start", body,
                         {"Origin": url, "X-Veto-CSRF": state["csrf"]})) as response:
                self.assertEqual(202, response.status)
            with self.assertRaises(HTTPError) as failure:
                urlopen(Request(url + "/api/state", headers={"Host": "evil.example"}))
            self.assertEqual(403, failure.exception.code)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_atomic_replace_retries_transient_windows_conflict(self):
        source, target = self.root / "state.tmp", self.root / "state.json"
        source.write_text("new", encoding="utf-8")
        original = Path.replace
        attempts = 0
        def flaky(path, destination):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise PermissionError("temporary file sharing conflict")
            return original(path, destination)
        with patch("pathlib.Path.replace", new=flaky), patch("atomic.time.sleep", return_value=None):
            replace_with_retry(source, target)
        self.assertEqual(3, attempts)
        self.assertEqual("new", target.read_text(encoding="utf-8"))

    def test_concurrent_atomic_json_writes_use_independent_temp_files(self):
        target = self.root / "state.json"
        barrier = threading.Barrier(2)
        def write(value):
            barrier.wait()
            atomic_json(target, {"value": value})
        threads = [threading.Thread(target=write, args=(value,)) for value in ("first", "second")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertIn(json.loads(target.read_text(encoding="utf-8"))["value"], ("first", "second"))
        self.assertEqual([], list(self.root.glob("state.json.*.tmp")))

    def test_current_storage_tracks_deletions_and_counts_each_retained_file_once(self):
        scope = self.manager.datasets.root
        scope.mkdir(parents=True, exist_ok=True)
        config = dict(self.config, accounting={"limitBytes": 10_000_000})
        storage = Storage(self.root, self.manager.state_dir, scope, config)
        path = scope / "any"
        path.write_bytes(b"abc")
        self.assertEqual(3, storage.usage()["datasetBytes"])
        path.rename(scope / "renamed")
        self.assertEqual(3, storage.usage()["datasetBytes"])
        (scope / "renamed").unlink()
        self.assertEqual(0, storage.usage()["datasetBytes"])
        path.write_bytes(b"new")
        restarted = Storage(self.root, self.manager.state_dir, scope, config)
        self.assertEqual(3, restarted.usage()["datasetBytes"])
        with self.assertRaisesRegex(ValueError, "上限"):
            restarted.require(data_bytes=2_000_000)

    def test_target_volume_checks_and_storage_probe_failures_do_not_end_the_service(self):
        self.config["reserveBytes"] = 1000
        with patch("budget.shutil.disk_usage") as usage:
            usage.return_value.free = 999
            self.manager.tick()
            self.assertFalse(self.action("profiles/secret/check")["ready"])
            with self.assertRaisesRegex(ValueError, "可用空间不足"):
                self.start()
            usage.return_value.free = 1000
            self.assertTrue(self.action("profiles/secret/check")["ready"])
            usage.side_effect = OSError("disk unavailable")
            self.assertIsNone(self.manager.snapshot()["storage"][str(self.root)])
            self.assertFalse(self.action("profiles/secret/check")["ready"])
        with patch("budget.directory_bytes", side_effect=PermissionError()):
            self.assertIn("error", self.manager.snapshot()["capacity"])
            self.assertFalse(self.action("profiles/secret/check")["ready"])

    @unittest.skipUnless(os.name == "nt", "Windows process ownership")
    def test_real_java_cli_start_pause_resume_and_export(self):
        repo = Path(__file__).resolve().parents[2]
        jar = repo / "veto-training/build/libs/veto-training-1.0.100.jar"
        java_home = os.environ.get("JAVA_HOME")
        self.assertTrue(java_home and jar.exists(), "Build the training JAR and configure JAVA_HOME")
        scripts = self.root / "veto-training/python"
        scripts.mkdir(parents=True)
        (scripts / "check_architecture.py").write_text("import sys\nassert len(sys.argv)==2\n")
        (self.root / "llama").mkdir()
        (self.root / "llama/convert_hf_to_gguf.py").touch()
        (self.root / "train.jsonl").write_text('{"messages":[{"role":"assistant","content":"done"}],"tools":[]}\n')
        (self.root / "eval.jsonl").write_text('{"messages":[{"role":"assistant","content":"done"}],"tools":[]}\n')
        (self.root / "fixture").mkdir()
        for filename in ("config.json", "tokenizer.json", "model.safetensors"):
            (self.root / "fixture" / filename).write_text('{}')
        (self.root / "llama/llama-quantize.exe").touch()
        (scripts / "train.py").write_text('''
import argparse,time
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--output-dir');p.add_argument('--resume-from-checkpoint')
a,_=p.parse_known_args();out=Path(a.output_dir)
if a.resume_from_checkpoint:
 (out/'merged').mkdir()
else:
 deadline=time.monotonic()+30
 while not (out/'pause.request').exists():
  if time.monotonic()>deadline: raise RuntimeError('Fixture pause timed out')
  time.sleep(.05)
 checkpoint=out/'checkpoint-1';checkpoint.mkdir();(checkpoint/'complete.json').write_text('{"optimization_finished":false}')
 (out/'paused.checkpoint').write_text(checkpoint.name)
''', encoding="utf-8")
        (scripts / "convert_to_gguf.py").write_text('''
import argparse
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--output-dir');p.add_argument('--model-name')
a,_=p.parse_known_args();out=Path(a.output_dir);out.mkdir()
(out/(a.model_name+'-q4_k_m.gguf')).write_bytes(b'fixture')
''', encoding="utf-8")
        import sys
        self.profile.write_text(f"""python={Path(sys.executable).as_posix()}
llama.cpp=llama
base.model=fixture
training.data=train.jsonl
validation.data=eval.jsonl
output.directory=models/initial
model.name=fixture
prompt.format=native_tools
timeout.seconds=60
""", encoding="utf-8")
        self.config.update(java=str(Path(java_home) / "bin/java.exe"), trainingJar=str(jar))
        self.manager.factory = lambda *args, **kwargs: Child(*args, **dict(kwargs, backend=True))
        run = self.start()
        deadline = time.monotonic() + 30
        while not (Path(run["output"]) / "training.lock").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.1)
        self.action(f"runs/{run['id']}/pause")
        while self.manager.worker:
            self.assertLess(time.monotonic(), deadline)
            self.manager.tick()
            time.sleep(.1)
        self.assertEqual("paused", run["status"], (self.manager.state_dir / (run["id"] + ".log")).read_text(encoding="utf-8", errors="replace"))
        self.action(f"runs/{run['id']}/resume", checkpoint="checkpoint-1", confirmed=True)
        run = self.manager.worker_run
        while self.manager.worker:
            self.assertLess(time.monotonic(), deadline)
            self.manager.tick()
            time.sleep(.1)
        self.assertEqual("completed", run["status"])
        self.assertEqual([], checkpoints(Path(run["output"])))


if __name__ == "__main__":
    unittest.main()
