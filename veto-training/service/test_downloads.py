import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from download_worker import download
from downloads import Downloads


class DownloadWorkerTests(unittest.TestCase):
    def test_many_small_files_use_the_same_download_budget(self):
        files = [SimpleNamespace(rfilename=name, size=1) for name in
                 ["config.json", "model.safetensors", *(f"part-{i}.json" for i in range(500))]]
        api = SimpleNamespace(model_info=lambda *args, **kwargs: SimpleNamespace(sha="a"*40, siblings=files))
        def fetch(repo, filename, *, revision, local_dir):
            path = local_dir / filename
            path.write_bytes(b"x")
            return str(path)
        module = SimpleNamespace(HfApi=lambda: api, hf_hub_download=fetch)
        with tempfile.TemporaryDirectory() as directory, patch.dict("sys.modules", huggingface_hub=module), \
                patch("download_worker.emit") as emit:
            download(dict(path=directory, repo="org/files", revision="main", maxBytes=502, reserveBytes=0))
            emit.assert_called_with(status="completed", downloaded=502, total=502, revision="a"*40)

    def test_pins_revision_and_rejects_oversized_plan_before_weight_download(self):
        base = Path(os.environ.get("VETO_TEST_TMP", "work/tmp/training-service/tests"))
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            root = Path(directory)
            files = [SimpleNamespace(rfilename='config.json', size=2),
                     SimpleNamespace(rfilename='model.safetensors', size=4)]
            api = SimpleNamespace(model_info=lambda *args, **kwargs: SimpleNamespace(sha='a'*40, siblings=files))
            calls = []
            def fetch(repo, filename, *, revision, local_dir):
                calls.append((repo, filename, revision))
                path = local_dir / filename
                path.write_bytes(b'{}' if filename == 'config.json' else b'data')
                return str(path)
            modules = {'huggingface_hub': SimpleNamespace(HfApi=lambda:api, hf_hub_download=fetch)}
            request = dict(path=str(root/'model'), repo='org/model', revision='main', maxBytes=5, reserveBytes=0)
            with patch.dict('sys.modules', modules):
                with self.assertRaisesRegex(ValueError, '上限'):
                    download(request)
                self.assertEqual([], calls)
                request['maxBytes'] = 10
                download(request)
                self.assertEqual(['a'*40, 'a'*40], [call[2] for call in calls])
                self.assertEqual(6, json.loads((root/'model/.download-plan.json').read_text())['total'])


class DownloadJobsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP"))
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.legacy = self.root / "downloads.json"

    def row(self, identifier, **fields):
        return dict(dict(id=identifier, repo=f"org/{identifier}", requestedRevision="main",
                         path=str(self.root / "models" / identifier), status="paused", downloaded=0, total=0), **fields)

    def test_migration_keeps_order_resumes_pinned_revision_and_ignores_legacy_after_commit(self):
        rows = [self.row(str(index)) for index in range(13)]
        rows[0].update(status="completed", registered=True)
        rows[1].update(status="downloading", revision="a" * 40, total=20, downloaded=7)
        rows[2]["archived"] = True
        self.legacy.write_text(json.dumps(rows), encoding="utf-8")
        factory = lambda command, *args, on_line, **kwargs: SimpleNamespace(
            request=json.loads(Path(command[-1]).read_text(encoding="utf-8")),
            progress=on_line, poll=lambda: None, close=lambda: None)
        jobs = Downloads(self.root, self.root, factory)
        page = jobs.menu(dict(q="org/1", selected="12", page=5))
        self.assertEqual(["1", "10", "11", "12"], [row["id"] for row in page["items"]])
        self.assertEqual((11, 4, 1, 2), (page["count"], page["total"], page["page"], page["selectedPage"]))
        self.assertEqual("paused", page["items"][0]["status"])
        self.legacy.write_text("[]", encoding="utf-8")
        jobs.start({}, "python", {}, 0, 100, "1")
        self.assertEqual("a" * 40, jobs.worker.request["revision"])
        self.assertEqual(7, jobs.active()["downloaded"])
        interrupted = jobs.worker
        jobs.pause("1")
        jobs.start({}, "python", {}, 0, 100, "1")
        interrupted.progress('{"downloaded":20,"status":"completed"}')
        self.assertEqual(7, jobs.active()["downloaded"])
        jobs.pause("1")
        reopened = Downloads(self.root, self.root, factory)
        self.assertEqual("12", reopened.menu(dict(selected="12"))["selected"]["id"])

    def test_migration_retries_after_rollback_and_registers_only_successful_exit(self):
        self.legacy.write_text(json.dumps([self.row("first"), {"id": "invalid"}]), encoding="utf-8")
        with self.assertRaises(KeyError):
            Downloads(self.root, self.root, None)
        self.legacy.write_text(json.dumps([self.row("first", status="failed")]), encoding="utf-8")

        def factory(*args, on_line, **kwargs):
            worker = SimpleNamespace(code=None, progress=on_line, close=lambda: None)
            worker.poll = lambda: worker.code
            return worker

        jobs = Downloads(self.root, self.root, factory)
        self.assertEqual(1, jobs.menu({})["count"])
        jobs.start({}, "python", {}, 0, 100, "first")
        jobs.worker.progress('{"status":"completed","total":5,"downloaded":5}')
        self.assertEqual([], jobs.pending_registration())
        self.assertEqual("discovering", jobs.active()["status"])
        jobs.worker.code = 1
        jobs.tick()
        self.assertEqual("failed", jobs.menu({})["items"][0]["status"])
        jobs.start({}, "python", {}, 0, 100, "first")
        jobs.worker.progress('{"status":"completed","total":5,"downloaded":5}')
        jobs.worker.code = 0
        jobs.tick()
        self.assertEqual(["first"], [row["id"] for row in jobs.pending_registration()])
        jobs.mark_registered("first")
        self.assertEqual([], jobs.pending_registration())
        self.assertEqual(0, jobs.menu({})["count"])
