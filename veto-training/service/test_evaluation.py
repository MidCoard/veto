import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluation import Evaluation, update_progress
from datasets import Datasets
from eval_worker import score
from evaluation_plans import EvaluationPlans
from report_pages import report_menu, report_page
from selection_report import selection_report, TemporaryDetails, verified_targets
from selection_review import SelectionReview
from test_eval_engine import call, native, plan, response, tool


class FakeChild:
    def __init__(self, command, cwd, env, log, **options):
        self.command, self.cwd, self.env, self.log, self.options = command, cwd, env, log, options
        self.code = None
        self.closed = False

    def poll(self):
        return self.code

    def close(self):
        self.closed = True


def create_plan(store):
    identifier = store.datasets.create("Sentiment", "instruction")
    store.datasets.mutate(identifier, "save", dict(datasetRevision=0, split="test",
                          record=dict(instruction="Classify", input="Wonderful", output="positive")))
    return store.save(dict(plan("exact"), id="", revision=0, name="Example", dataset=identifier,
                           datasetRevision=1, split="test", saveDetails=False))


class EvaluationTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP"))
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.job = Evaluation(self.root, self.root, {"evaluationTimeoutSeconds": 25}, FakeChild)
        self.addCleanup(self.job.close)
        self.job.executable.parent.mkdir(parents=True)
        self.job.executable.touch()
        self.job.directory.mkdir(parents=True)
        datasets = Datasets(self.root / "work/training-datasets")
        self.store = EvaluationPlans(self.root, self.root, datasets, lambda **kwargs: None)
        self.plan = create_plan(self.store)
        self.snapshot = self.store.snapshot(self.plan["id"], 1)
        self.model = self.root / "sample model.gguf"
        self.model.write_bytes(b"GGUF\0")
        self.asset = {"format": "gguf", "path": str(self.model), "name": "Registered model"}

    def test_python_temporary_comparison_and_failed_judge_keep_the_prior_report(self):
        script = ("from veto_judge import Result\n"
                  "def judge(case): return Result.compare([case.expected.content], [case.actual.content])")
        draft = dict(self.plan, judge=plan("python", judge={"source": script})["judge"])
        saved = self.store.save(draft)
        snapshot = self.store.snapshot(saved["id"], saved["revision"])
        self.job.start(self.asset, {}, snapshot)
        score(snapshot, self.model, self.job.pending, lambda *_: response("positive"), self.job.transfer)
        self.job.child.code = 0
        self.job.tick()
        report = selection_report(self.root)
        self.assertEqual("completed", report["status"])
        self.assertEqual((True, True), (report["cases"][0]["pythonMatched"], report["cases"][0]["compared"]))
        review = SelectionReview(self.root, self.root, lambda **kwargs: None, self.job.temporary_case)
        details = review.case(report["reportId"], 1)
        self.assertEqual("temporary", details["retention"])
        self.assertEqual(0, details["actual"]["items"][0]["targetIndex"])
        self.assertEqual([], details["actual"]["turns"][0]["calls"])
        self.assertNotIn("positive", json.dumps(report))
        self.job.start(self.asset, {}, snapshot)
        self.job.child.code = 6
        self.job.tick()
        self.assertEqual("failed", self.job.snapshot()["status"])
        self.assertIn("Python", self.job.snapshot()["message"])
        self.assertEqual(report, selection_report(self.root))
        self.assertEqual(details, review.case(report["reportId"], 1))

    def test_plan_paging_uses_saved_versions_across_restart_and_literal_search(self):
        plans = [self.store.save(dict(self.plan, id="", revision=0, name=f"Straße %{index}")) for index in range(8)]
        reopened = EvaluationPlans(self.root, self.root, self.store.datasets, lambda **kwargs: None)
        page = reopened.menu(dict(page=2, q="STRASSE %", selected=plans[0]["id"]))
        self.assertEqual([plans[1], plans[0]], page["items"])
        self.assertEqual((9, 8, 2, 2), (page["count"], page["total"], page["page"], page["selectedPage"]))
        self.assertEqual(plans[0], page["selected"])
        updated = reopened.save(dict(plans[0], name="Different name"))
        self.assertEqual(updated, reopened.menu({})["items"][0])
        with self.assertRaisesRegex(ValueError, "版本"):
            self.store.save(plans[0])
        with self.assertRaisesRegex(ValueError, "版本"):
            self.store.snapshot(plans[0]["id"], plans[0]["revision"])
        self.assertTrue(reopened.uses_dataset(self.plan["dataset"]))

    def test_migrated_plan_keeps_tool_schema_order_and_original_file(self):
        directory = TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP"))
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        legacy = root / "evaluation-plans.json"
        tools = dict(mode="custom", definitions=[tool("forecast")])
        saved = dict(self.plan, id="known", tools=tools)
        before = json.dumps([saved], ensure_ascii=False)
        legacy.write_text(before, encoding="utf-8")
        migrated = EvaluationPlans(root, root, self.store.datasets, lambda **kwargs: None)
        plan_read = migrated.get("known", saved["revision"])
        self.assertEqual(json.dumps(tools), json.dumps(plan_read["tools"]))
        self.assertEqual(before, legacy.read_text(encoding="utf-8"))
        legacy.write_text("[]", encoding="utf-8")
        reopened = EvaluationPlans(root, root, self.store.datasets, lambda **kwargs: None)
        self.assertEqual(saved, reopened.get("known", saved["revision"]))

    def test_launch_uses_only_registered_model_and_saved_plan_then_commits_on_success(self):
        self.assertEqual({"status": "idle"}, self.job.snapshot())
        env = {"OMP_NUM_THREADS": "1", "veto_trainer_dsn": "fixture-database-connection"}
        self.job.start(self.asset, env, self.snapshot)
        child = self.job.child
        self.assertTrue(child.options["backend"])
        self.assertEqual(10_000_000_000, child.options["memory_limit"])
        self.assertEqual(self.root, child.cwd)
        self.assertEqual({"OMP_NUM_THREADS": "1"}, child.env)
        self.assertEqual(Path(sys.executable).resolve(), Path(child.command[0]))
        self.assertEqual([str(self.job.verifier), "--model", str(self.model), "--snapshot", str(self.job.input),
                          "--executable", str(self.job.executable), "--staged-report", str(self.job.pending),
                          "--temporary-details", self.job.transfer.memory.name],
                         child.command[7:])
        self.assertEqual(self.snapshot, self.job.input.read_bytes())
        on_line = child.options["on_line"]
        for line in ("evaluation-progress 0/1", "ignored model text", "evaluation-progress 1/2", "evaluation-progress 1/1\r"):
            on_line(line)
        self.assertEqual({"status": "running", "model": "Registered model", "processed": 1, "total": 1},
                         self.job.snapshot())
        score(self.snapshot, self.model, self.job.pending, lambda *_: response("positive"), self.job.transfer)
        self.job.tick()
        self.assertEqual([], report_menu(self.root, {})["items"])
        child.code = 0
        self.job.tick()
        self.assertTrue(child.closed)
        self.assertFalse(self.job.active)
        self.assertFalse(self.job.pending.exists())
        self.assertEqual("completed", self.job.snapshot()["status"])
        self.assertEqual(1, selection_report(self.root)["cases"][0]["hit"])

    def test_full_split_past_ten_thousand_reaches_report_and_last_row_review(self):
        source = self.root / "large.jsonl"
        source.write_bytes(b'{"instruction":"Classify","input":"Good","output":"positive"}\n' * 10000)
        dataset = self.plan["dataset"]
        self.store.datasets.mutate(dataset, "import", dict(datasetRevision=1, split="test"), source)
        with patch.object(self.store.datasets, "metadata", side_effect=AssertionError("preview opened manifest")):
            updated = dict(self.plan, datasetRevision=2, saveDetails=True)
            self.assertEqual(10001, self.store.read(updated, 10001)["total"])
            saved = self.store.save(updated)
        snapshot = self.store.snapshot(saved["id"], saved["revision"])
        self.job.start(self.asset, {}, snapshot)
        self.job.child.options["on_line"]("evaluation-progress 10001/10001")
        self.assertEqual(10001, self.job.snapshot()["processed"])
        with patch("eval_worker.print", new=lambda *args, **kwargs: None, create=True):
            score(snapshot, self.model, self.job.pending, lambda *_: response("positive"), None)
        self.job.child.code = 0
        self.job.tick()
        report, = report_menu(self.root, {})["items"]
        self.assertEqual(10001, report["rows"])
        review = SelectionReview(self.root, self.root, lambda **kwargs: None)
        report_id = report["reportId"]
        with patch("report_store.selection_report", side_effect=AssertionError("Warm report must stay indexed")):
            self.assertTrue(review.case(report_id, 10001)["review"]["passed"])
            last = report_page(review, report_id=report_id, page=1500)
            self.assertEqual((1001, 10001), (last["page"], last["total"]))
            self.assertEqual([10001], [item["number"] for item in last["cases"]])

    def test_progress_follows_snapshot_size_and_does_not_move_backwards(self):
        state = dict(status="running", total=123456, processed=0)
        for value in ("100000/123456", "123457/123456", "110000/123457", "90000/123456"):
            update_progress(state, "evaluation-progress " + value)
        self.assertEqual(100000, state["processed"])

    def test_failure_timeout_and_cancel_never_replace_a_completed_report(self):
        for cause, expected in (("process", "failed"), ("invalid", "failed"), ("timeout", "failed"),
                                ("cancel", "cancelled")):
            with self.subTest(cause=cause):
                with patch("evaluation.time.monotonic", return_value=100):
                    self.job.start(self.asset, {}, self.snapshot)
                child = self.job.child
                self.job.pending.write_bytes(b"incomplete" if cause == "invalid" else b"{}")
                if cause == "cancel":
                    self.job.cancel()
                else:
                    child.code = 1 if cause == "process" else 0
                    with patch("evaluation.time.monotonic", return_value=125 if cause == "timeout" else 124):
                        self.job.tick()
                self.assertEqual(expected, self.job.snapshot()["status"])
                self.assertFalse(self.job.active)
                self.assertTrue(child.closed)
                self.assertFalse(self.job.pending.exists())
                self.assertFalse(self.job.input.exists())
                self.assertEqual([], report_menu(self.root, {})["items"])

    def test_retry_clears_only_managed_staging_and_checks_current_model_file(self):
        self.job.pending.write_text("old staging", encoding="utf-8")
        self.job.start(self.asset, {}, self.snapshot)
        self.assertFalse(self.job.pending.exists())
        self.job.cancel()
        new_path = self.model.with_name("Renamed.gguf")
        self.model.rename(new_path)
        asset = dict(self.asset, path=str(new_path))
        self.job.start(asset, {}, self.snapshot)
        self.assertIn(str(new_path), self.job.child.command)
        with self.assertRaises(ValueError):
            self.job.start(asset, {}, self.snapshot)
        self.job.cancel()
        new_path.write_bytes(b"invalid bytes")
        with self.assertRaises(ValueError):
            self.job.start(asset, {}, self.snapshot)
        self.assertFalse(self.job.active)
        self.assertEqual([], report_menu(self.root, {})["items"])

    def test_private_results_are_versioned_and_a_changed_plan_cannot_rewrite_previous_decisions(self):
        review = SelectionReview(self.root, self.root, lambda **kwargs: None, self.job.temporary_case)
        self.job.start(self.asset, {}, self.snapshot)
        score(self.snapshot, self.model, self.job.pending, lambda *_: response("other"), self.job.transfer)
        self.assertNotIn(b"positive", self.job.pending.read_bytes())
        self.assertNotIn(b"other", self.job.pending.read_bytes())
        self.job.child.code = 0
        self.job.tick()
        previous = report_page(review)
        self.assertFalse(previous["cases"][0]["passed"])
        detail = review.case(previous["reportId"], 1)
        self.assertEqual("temporary", detail["retention"])
        self.assertEqual(["positive"], detail["expectedValues"])
        self.assertEqual([{"role": "assistant", "content": "positive"}], detail["targetMessages"])
        self.assertEqual("other", detail["actual"]["turns"][0]["content"])
        self.assertEqual("Classify\n\nWonderful", detail["messages"][0]["content"])
        self.job.start(self.asset, {}, self.snapshot)
        self.job.cancel()
        self.assertEqual(detail, review.case(previous["reportId"], 1))
        restarted = SelectionReview(self.root, self.root, lambda **kwargs: None)
        self.assertEqual("expired", restarted.case(previous["reportId"], 1)["retention"])
        self.assertIsNone(restarted.case(previous["reportId"], 1)["targetMessages"])
        updated = self.store.save(dict(self.plan, judge=dict(self.plan["judge"], ignoreCase=True)))
        with self.assertRaises(ValueError):
            self.store.snapshot(self.plan["id"], 1)
        with self.assertRaises(ValueError):
            self.store.save(self.plan)
        snapshot = self.store.snapshot(updated["id"], 2)
        self.job.start(self.asset, {}, snapshot)
        score(snapshot, self.model, self.job.pending, lambda *_: response("POSITIVE"), self.job.transfer)
        self.job.child.code = 0
        self.job.tick()
        self.assertEqual(2, report_menu(self.root, {})["count"])
        self.assertTrue(report_page(review)["cases"][0]["passed"])
        self.assertEqual(previous, report_page(review, report_id=previous["reportId"]))
        self.assertEqual("expired", review.case(previous["reportId"], 1)["retention"])
        review.save_review(dict(reportId=previous["reportId"], row=1, disposition="pass", revision=0, note=""))
        self.assertTrue(report_page(review, report_id=previous["reportId"])["cases"][0]["passed"])
        self.assertEqual(0, review.case(report_page(review)["reportId"], 1)["review"]["revision"])

    def test_stale_dataset_split_and_snapshot_binding(self):
        self.assertEqual(["positive"], self.store.read(self.plan, 1)["expectedValues"])
        with self.assertRaises(ValueError):
            self.store.read(self.plan, 2)
        with self.assertRaises(ValueError):
            self.store.save(dict(self.plan, split="train"))
        self.store.datasets.mutate(self.plan["dataset"], "rename", dict(datasetRevision=1, name="Changed"))
        with self.assertRaises(ValueError):
            self.store.snapshot(self.plan["id"], 1)
        self.job.start(self.asset, {}, self.snapshot)
        score(self.snapshot, self.model, self.job.pending, lambda *_: response("positive"), self.job.transfer)
        wrong = json.loads(self.job.pending.read_bytes())
        wrong["plan"]["name"] = "Different"
        self.job.pending.write_text(json.dumps(wrong), encoding="utf8")
        self.job.child.code = 0
        self.job.tick()
        self.assertEqual("failed", self.job.snapshot()["status"])
        self.assertFalse(self.job.input.exists())
        self.assertEqual([], report_menu(self.root, {})["items"])

    def test_registered_source_does_not_imply_data_provenance(self):
        sample = native("Check tomorrow", [call("forecast", {"day": "tomorrow"})])
        sample["tools"] = [tool("forecast")]
        raw = json.dumps(sample).encode() + b"\n"
        fixture = self.root / "forecast.jsonl"
        fixture.write_bytes(raw)
        spec = dict(id="weather", revision=2, path=fixture.name, sha256=hashlib.sha256(raw).hexdigest(),
                    name="Weather", format="native_tools", rows=1, split="test")
        (self.root / "config").mkdir()
        (self.root / "config/evaluation-catalog.json").write_text(
            json.dumps(dict(datasets=[spec])), encoding="utf8")
        self.assertNotIn("synthetic", next(item for item in self.store.choices() if item["id"] == spec["id"]))
        settings = dict(plan("calls", [tool("forecast")]), name="Forecast", id="", revision=0,
                        dataset=spec["id"], datasetRevision=2, split="test", saveDetails=True)
        saved = self.store.save(settings)
        snapshot = self.store.snapshot(saved["id"], 1)
        self.job.start(self.asset, {}, snapshot)
        replies = iter([response(calls=[call("forecast", {"day": "today"})]), response()])
        score(snapshot, self.model, self.job.pending, lambda *_: next(replies))
        self.job.child.code = 0
        self.job.tick()
        review = SelectionReview(self.root, self.root, lambda **kwargs: None, self.job.temporary_case)
        report = report_page(review)
        self.assertFalse(report["cases"][0]["passed"])
        case = review.case(report["reportId"], 1)
        self.assertIn("tomorrow", case["expectedValues"][0])
        self.assertEqual(sample["messages"][2:], case["targetMessages"])
        evidence = {key: case[key] for key in ("source", "messages", "tools", "expectedValues")}
        self.assertEqual(case["targetMessages"], verified_targets(self.root, report, 1, evidence))
        for key, changed in (("source", "other"), ("messages", []), ("tools", []), ("expectedValues", [])):
            self.assertIsNone(verified_targets(self.root, report, 1, {**evidence, key: changed}))
        self.assertIn("today", case["actual"]["turns"][0]["calls"][0]["arguments"])
        self.assertNotIn("today", json.dumps(report))
        spec["archived"] = True
        (self.root / "config/evaluation-catalog.json").write_text(
            json.dumps(dict(datasets=[spec])), encoding="utf8")
        self.assertEqual([], self.store.choices())
        with self.assertRaisesRegex(ValueError, "归档"):
            self.store.snapshot(saved["id"], 1)
        with self.assertRaisesRegex(ValueError, "归档"):
            self.store.read(saved, 1)
        self.assertEqual(case["targetMessages"], verified_targets(self.root, report, 1, evidence))
        spec.pop("archived")
        (self.root / "config/evaluation-catalog.json").write_text(
            json.dumps(dict(datasets=[spec])), encoding="utf8")
        fixture.write_bytes(raw.replace(b"tomorrow", b"today"))
        self.assertIsNone(verified_targets(self.root, report, 1, evidence))
        with self.assertRaises(ValueError):
            self.store.snapshot(saved["id"], 1)
        self.assertEqual(case, review.case(report["reportId"], 1))
        self.assertEqual("saved", case["retention"])
        self.assertEqual("Check tomorrow", case["source"])
        self.assertEqual("forecast", case["tools"][0]["function"]["name"])
        self.assertEqual("tool", case["actual"]["turns"][1]["additions"][-1]["role"])

    @patch("python_judge.check_calls", return_value=[True])
    @patch("python_judge.reference")
    @patch("python_judge.score")
    def test_python_judge_trial_frozen_worker_and_review(self, sandbox_score, reference, _check_calls):
        sample = native("Choose a product", [call("catalog_label", {"item": {"id": "AB-12"}})])
        raw = json.dumps(sample).encode() + b"\n"
        (self.root / "products.jsonl").write_bytes(raw)
        spec = dict(id="products", revision=1, path="products.jsonl", sha256=hashlib.sha256(raw).hexdigest(),
                    name="Products", format="native_tools", rows=1, split="test")
        (self.root / "config").mkdir()
        (self.root / "config/evaluation-catalog.json").write_text(
            json.dumps(dict(datasets=[spec])), encoding="utf8")
        source = "def judge(case): return True"
        settings = dict(plan("python", [tool("lookup")], judge={"source": source}),
                        name="SKU", id="", revision=0, dataset="products", datasetRevision=1,
                        split="test", saveDetails=True)
        args = {"product": {"code": "ab12"}}
        choices = [response(calls=[call("lookup", args)], finish="tool_calls"), response()]
        reference.return_value = dict(expectedValues=["AB-12"], referenceCalls=[
            call("lookup", {"product": {"code": "AB-12"}})])

        def judge(settings, prepared, turns):
            self.assertEqual(sample["messages"][-1:], prepared["targetMessages"])
            self.assertEqual(args, turns[0]["response"]["tool_calls"][0]["function"]["arguments"])
            return dict(matched=settings["source"] == source, compared=True, reason="private verdict", **reference.return_value,
                        outcomes=[dict(value="ab12", error=None, outcome="hit", targetIndex=0)])

        sandbox_score.side_effect = judge
        trial = self.store.read(settings, 1, trial=json.dumps(choices))["trial"]
        self.assertTrue(trial["automaticPassed"])
        saved = self.store.save(settings)
        snapshot = self.store.snapshot(saved["id"], saved["revision"])
        updated = self.store.save(dict(saved, judge=dict(saved["judge"], source="def judge(case): return False")))
        stored = self.store.get(updated["id"], updated["revision"])
        changed = self.store.read(stored, 1, trial=json.dumps(choices))["trial"]
        self.assertFalse(changed["matched"])
        self.assertEqual(trial["hit"], changed["hit"])
        reference.reset_mock()
        sandbox_score.reset_mock()
        self.job.start(self.asset, {}, snapshot)
        replies = iter(choices)
        score(snapshot, self.model, self.job.pending, lambda *_: next(replies))
        self.job.child.code = 0
        self.job.tick()
        review = SelectionReview(self.root, self.root, lambda **kwargs: None, self.job.temporary_case)
        report = report_page(review)
        self.assertEqual(saved, report["plan"])
        self.assertTrue(report["cases"][0]["passed"])
        self.assertNotIn("private verdict", json.dumps(report))
        details = review.case(report["reportId"], 1)
        observed = details["actual"]["items"][0]
        self.assertIsNone(details["actual"]["turns"][0]["calls"][0]["outcome"])
        self.assertEqual((0, "ab12"), (observed["targetIndex"], observed["value"]))
        self.assertEqual(["AB-12"], details["expectedValues"])
        self.assertEqual({"product": {"code": "AB-12"}}, details["referenceCalls"][0]["function"]["arguments"])
        reference.assert_not_called()
        sandbox_score.assert_called_once()
        self.assertNotIn("ab12", json.dumps(report))

    def test_disabled_files_and_nonselected_splits_never_reach_the_worker(self):
        dataset = self.plan["dataset"]
        self.store.datasets.mutate(dataset, "save", dict(datasetRevision=1, split="train",
                                   record=dict(instruction="Not evaluated", output="outside")))
        snapshot = self.store.read(dict(self.plan, datasetRevision=2))
        self.assertNotIn(b"outside", snapshot)
        file = next(item for item in self.store.datasets.browse(dataset, {})["rows"] if item["split"] == "test")
        self.store.datasets.mutate(dataset, "toggle", dict(datasetRevision=2, sample=file["id"], enabled=False))
        with self.assertRaises(ValueError):
            self.store.read(dict(self.plan, datasetRevision=3))

    def test_managed_data_retention_follows_the_saved_plan_after_restart(self):
        rendered = dict(self.plan["renderer"], system="Colors", template="Question: {{input}}", numberLines=True)
        permanent = self.store.save(dict(self.plan, renderer=rendered, saveDetails=True))
        snapshot = self.store.snapshot(permanent["id"], 2)
        self.job.start(self.asset, {}, snapshot)
        self.assertIsNone(self.job.transfer)
        observed = []
        def complete(messages, tools):
            observed.append(messages)
            return response("Z" * 20_000)
        score(snapshot, self.model, self.job.pending, complete)
        self.job.child.code = 0
        self.job.tick()
        self.store.datasets.mutate(self.plan["dataset"], "rename", dict(datasetRevision=1, name="Renamed"))
        self.job.close()
        review = SelectionReview(self.root, self.root, lambda **kwargs: None)
        report = report_page(review)
        self.assertNotIn("Wonderful", json.dumps(report))
        self.assertNotIn("Z" * 100, json.dumps(report))
        case = review.case(report["reportId"], 1)
        self.assertEqual("saved", case["retention"])
        self.assertEqual(observed[0], case["messages"])
        self.assertEqual("Question: 1 | Classify\n2 | \n3 | Wonderful", case["messages"][1]["content"])
        self.assertEqual(["positive"], case["expectedValues"])
        self.assertEqual("Z" * 20_000, case["actual"]["turns"][0]["response"]["content"])

    def test_temporary_transfer_and_unknown_policy_do_not_silently_publish(self):
        for invalid in (None, 1, "yes"):
            with self.assertRaises(ValueError):
                self.store.save(dict(self.plan, saveDetails=invalid))
        self.job.start(self.asset, {}, self.snapshot)
        transfer = TemporaryDetails(self.job.transfer.memory.name)
        try:
            score(self.snapshot, self.model, self.job.pending, lambda *_: response("Temporary answer"), transfer)
        finally:
            transfer.close()
        self.assertNotIn(b"Temporary answer", self.job.pending.read_bytes())
        self.job.transfer.memory.buf[:4] = bytes(4)
        self.job.child.code = 0
        self.job.tick()
        self.assertEqual("failed", self.job.snapshot()["status"])
        self.assertIsNone(self.job.transfer)
        self.assertEqual([], report_menu(self.root, {})["items"])
