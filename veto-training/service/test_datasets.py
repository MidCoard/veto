import json
import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import datasets
from datasets import Datasets
from store import database


class DatasetTests(unittest.TestCase):
    def setUp(self):
        base = Path(os.environ.get("VETO_TEST_TMP", "work/tmp/training-service/tests"))
        base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=base)
        self.root = Path(self.temp.name)
        self.store = Datasets(self.root / "managed")
        self.identifier = self.store.create("Core", "instruction")

    def tearDown(self):
        self.temp.cleanup()

    def all_datasets(self, store):
        items = []
        for archived in ("true", "false"):
            page = 1
            while True:
                result = store.menu(dict(kind="datasets", archived=archived, page=page))
                items.extend(result["items"])
                if page * result["size"] >= result["total"]:
                    break
                page += 1
        return items

    def purge(self, **payload):
        return self.store.purge(self.identifier, {"confirmed": True, "datasetRevision": 1, **payload},
                                lambda path: None, lambda path: None)

    def test_permanent_delete_requires_confirmation_archive_and_current_revision(self):
        target = self.store.directory(self.identifier)
        with self.assertRaisesRegex(ValueError, "确认"):
            self.purge(confirmed=1)
        with self.assertRaisesRegex(ValueError, "归档"):
            self.purge(datasetRevision=0)
        self.store.mutate(self.identifier, "archive", {"datasetRevision": 0})
        for stale in (None, True, 0, 1.0):
            with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "刷新"):
                self.purge(datasetRevision=stale)
        self.store.jobs["fixture"] = {"dataset": self.identifier, "status": "running"}
        with self.assertRaisesRegex(ValueError, "批量"):
            self.purge()
        self.store.jobs.clear()
        sibling = self.store.create("Core", "instruction")
        self.assertEqual({"deleted": True}, self.purge())
        self.assertFalse(target.exists())
        self.assertEqual([sibling], [row["id"] for row in self.all_datasets(self.store)])

    def test_permanent_delete_preserves_nonmanaged_and_linked_content(self):
        path = self.store.directory(self.identifier)
        self.store.mutate(self.identifier, "archive", {"datasetRevision": 0})
        foreign = path / "unmanaged.jsonl"
        foreign.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "非受管"):
            self.purge()
        self.assertEqual("preserve", foreign.read_text())
        foreign.unlink()
        external = self.root / "external.jsonl"
        external.write_text("also preserve")
        link = path / "files" / ("a" * 32 + ".jsonl")
        os.link(external, link)
        with self.assertRaisesRegex(ValueError, "非受管"):
            self.purge()
        self.assertEqual("also preserve", external.read_text())
        self.assertTrue(link.is_file())

    def test_detached_purge_is_hidden_and_resumes_after_partial_cleanup(self):
        original = self.store.directory(self.identifier)
        self.store.mutate(self.identifier, "archive", {"datasetRevision": 0})

        def partial_cleanup(path):
            (path / "dataset.json").unlink()
            raise PermissionError("blocked")

        with patch.object(datasets.shutil, "rmtree", side_effect=partial_cleanup), self.assertLogs(level="WARNING"):
            result = self.purge()
        self.assertFalse(result["deleted"])
        self.assertTrue(result["cleanupPending"])
        self.assertEqual([], self.all_datasets(self.store))
        self.assertFalse(original.exists())
        self.assertEqual(1, len(list(self.store.root.glob("purge-*.pending"))))
        self.store.recover()
        self.store.recover_purges(lambda path: None, lambda path: None)
        self.assertEqual([], list(self.store.root.iterdir()))

    def test_recovery_does_not_remove_a_purge_named_folder_without_intent(self):
        for identifier in ("0123456789abcdef", "0123456789abcdee"):
            pending = self.store.root / f"purge-{identifier}-1.pending"
            pending.mkdir()
            marker = pending / "dataset.json"
            marker.write_text("{}")
            if identifier.endswith("e"):
                pending.with_suffix(".intent").write_text("0:0")
        with self.assertLogs(level="WARNING"):
            self.store.recover_purges(lambda path: None, lambda path: None)
        for pending in self.store.root.glob("purge-*.pending"):
            self.assertEqual("{}", (pending / "dataset.json").read_text())
        self.assertEqual(2, len(list(self.store.root.glob("purge-*.pending"))))

    def test_file_disable_split_delete_and_frozen_export(self):
        record = {"instruction": "hello", "output": "safe"}
        self.store.mutate(self.identifier, "save", dict(datasetRevision=0, split="train", record=record))
        file_id = self.store.browse(self.identifier, {})["rows"][0]["id"]
        export = self.store.export(self.identifier, dict(datasetRevision=1))
        self.store.mutate(self.identifier, "toggle", dict(datasetRevision=1, sample=file_id, enabled=False))
        page = self.store.browse(self.identifier, {})
        self.assertEqual(0, page["counts"]["train"])
        self.assertEqual(1, page["disabled"])
        with self.assertRaises(ValueError):
            self.store.export(self.identifier, dict(datasetRevision=2))
        self.store.mutate(self.identifier, "toggle", dict(datasetRevision=2, sample=file_id, enabled=True))
        self.store.mutate(self.identifier, "split", dict(datasetRevision=3, sample=file_id, split="validation"))
        self.assertEqual(1, self.store.browse(self.identifier, {})["counts"]["validation"])
        self.assertEqual(json.loads(Path(export["train"]).read_text()), record)
        file = self.store.directory(self.identifier) / "files" / self.store.metadata(self.identifier)[1]["files"][file_id]["file"]
        self.store.mutate(self.identifier, "delete", dict(datasetRevision=4, sample=file_id))
        self.assertEqual(0, self.store.browse(self.identifier, {})["total"])
        self.assertFalse(file.exists())

    def test_catalog_includes_every_dataset_after_create_derive_and_restart(self):
        ids = {self.identifier}
        self.store.mutate(self.identifier, "archive", dict(datasetRevision=0))
        for i in range(50):
            ids.add(self.store.create(f"set-{i}", "instruction"))
        source = self.store.create("renamed", "native_tools")
        ids.add(source)
        for revision, split in enumerate(("train", "validation")):
            row = {"tool_refs": [], "messages": [{"role": "system", "content": "Task"},
                    {"role": "user", "content": split}, {"role": "assistant", "content": "done"}]}
            self.store.mutate(source, "save", dict(datasetRevision=revision, split=split, record=row))
        copy = self.store.mutate(source, "derive", dict(datasetRevision=2, name="copy",
                                 template="{{input}}", instruction="Check"))
        ids.add(copy["id"])
        restarted = Datasets(self.store.root)
        self.assertEqual(ids, {item["id"] for item in self.all_datasets(restarted)})
        self.assertEqual(1, restarted.browse(copy["id"], {})["counts"]["train"])

    def test_large_file_catalog_pages_do_not_repeat_or_hide_the_tail(self):
        self.store.mutate(self.identifier, "save", dict(datasetRevision=0, split="test",
                          name="tail", record={"input": "", "instruction": "Check", "output": "ok"}))
        # Large query fixture only. The tail is produced and indexed normally.
        with database(self.store.project_root).transaction() as db:
            db.execute("UPDATE managed_files SET ordinal = 20020 WHERE dataset = %s", (self.identifier,))
            db.execute("""
                INSERT INTO managed_files (dataset, id, ordinal, filename, name, search_text, split, enabled, records, bytes)
                SELECT %s, i::text, i, i::text, i::text, i::text, 'train', true, 1, 1
                FROM generate_series(0, 20019) AS i
                """, (self.identifier,))
        with patch.object(self.store, "metadata", side_effect=AssertionError("paging opened manifest")):
            tail = self.store.browse(self.identifier, dict(page=1001))
            self.assertEqual(20021, tail["total"])
            self.assertEqual(["tail"], [item["name"] for item in tail["rows"]])
            self.assertEqual(tail["rows"], self.store.browse(self.identifier, dict(query="tail"))["rows"])
            middle = self.store.browse(self.identifier, dict(page=500))
            following = self.store.browse(self.identifier, dict(page=501, cursor=middle["cursor"]))
            self.assertEqual(self.store.browse(self.identifier, dict(page=501)), following)
            self.assertEqual(middle, self.store.browse(self.identifier, dict(page=500, cursor=following["cursor"])))
            self.assertEqual(1, self.store.browse(self.identifier, dict(split="test", cursor=tail["cursor"]))["total"])
            for page in (1, 499, 500, 501, 999, 1000):
                middle = self.store.browse(self.identifier, dict(page=page, split="train"))
                self.assertEqual(list(range(20 * page, 20 * page + 20)), [int(row["id"]) for row in middle["rows"]])
            record = self.store.record(self.identifier, tail["rows"][0]["id"], 0)
            self.assertEqual("Check", record["record"]["instruction"])

    def test_preview_ranges_follow_enabled_files_and_split_size(self):
        for i in range(2):
            self.store.mutate(self.identifier, "save", dict(datasetRevision=i, split="test", name=str(i),
                              record={"input": "", "instruction": "Sample", "output": str(i)}))
        rows = self.store.browse(self.identifier, {})["rows"]
        limit = sum(row["bytes"] for row in rows)
        for number in (2, 1):
            row, count = self.store.preview(self.identifier, 2, "test", number, limit)
            self.assertEqual((str(number - 1), 2), (row["output"], count))
        with self.assertRaises(ValueError):
            self.store.preview(self.identifier, 2, "test", 1, limit - 1)
        self.store.mutate(self.identifier, "delete", dict(datasetRevision=2, sample=rows[0]["id"]))
        row, count = self.store.preview(self.identifier, 3, "test", 1, rows[1]["bytes"])
        self.assertEqual(("1", 1), (row["output"], count))

    def test_menu_natural_order_duplicate_names_and_scoped_selection(self):
        for i in range(3, 10):
            self.store.create(f"Batch {i}", "instruction")
        duplicate = self.store.create("Batch 10", "instruction")
        reference = dict(id="reference", name="Batch 10", revision=1, format="instruction",
                         counts=dict(train=0, validation=0, test=2))
        params = dict(kind="evaluationDatasets", q="bAtCh 10", selected=duplicate)
        with patch.object(self.store, "metadata_files", side_effect=AssertionError("menu scanned files")):
            menu = self.store.menu(params, (reference,))
            self.assertEqual(2, menu["total"])
            self.assertEqual(10, menu["count"])
            self.assertTrue(all(row["duplicateName"] for row in menu["items"]))
            self.assertEqual(2, menu["selectedPage"])
            self.assertEqual(reference, menu["defaultDataset"])
            all_sources = dict(kind="evaluationDatasets")
            first = self.store.menu(all_sources, (reference,))
            last = self.store.menu(dict(all_sources, page=2, cursor=first["cursor"]), (reference,))
            self.assertEqual(self.store.menu(dict(all_sources, page=2), (reference,)), last)
            self.assertEqual(first, self.store.menu(dict(all_sources, cursor=last["cursor"]), (reference,)))
            self.assertIsNone(self.store.default_dataset("instruction"))
        self.store.mutate(duplicate, "archive", dict(datasetRevision=0))
        self.assertEqual(0, self.store.menu(dict(kind="datasets", q="Batch 10"))["total"])
        self.assertEqual(1, self.store.menu(dict(kind="datasets", archived="true", q="Batch 10"))["total"])

    def test_index_recovers_after_commit_interruption_without_losing_new_shard(self):
        transaction = database(self.store.project_root).transaction

        @contextmanager
        def interrupted():
            with transaction() as db:
                yield db
                raise RuntimeError("simulated interruption before committing the query index")

        with patch.object(database(self.store.project_root), "transaction", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
                self.store.mutate(self.identifier, "save", dict(datasetRevision=0, split="train",
                                  record={"instruction": "persisted after interruption", "output": "ok"}))
        reopened = Datasets(self.store.root)
        reopened.recover()
        page = reopened.browse(self.identifier, {})
        self.assertEqual(1, page["revision"])
        self.assertEqual(1, page["counts"]["train"])
        file_id = page["rows"][0]["id"]
        self.assertEqual("persisted after interruption", self.store.record(self.identifier, file_id, 0)["record"]["instruction"])

    def test_snapshot_owner_indexes_verified_manifest_and_rechecks_replacement(self):
        for revision, split in enumerate(("train", "validation")):
            self.store.mutate(self.identifier, "save", dict(datasetRevision=revision, split=split,
                              record={"instruction": split, "output": "ok"}))
        export = self.store.export(self.identifier, dict(datasetRevision=2))
        train, validation = Path(export["train"]), Path(export["validation"])
        self.assertEqual(self.identifier, self.store.snapshot_owner(train, validation))
        with patch("datasets.read", side_effect=AssertionError("verified manifest parsed again")):
            self.assertEqual(self.identifier, self.store.snapshot_owner(train, validation))
        datasets.write(train.parent / "manifest.json", dict(dataset=self.identifier, revision=3,
                       counts=dict(train=1, validation=1, test=0)))
        self.assertIsNone(self.store.snapshot_owner(train, validation))

    def test_training_copy_preserves_data_roles_tools_and_receipts(self):
        text = "1 | --- END ---\r\n2 | {{input}}\n3 | system: act as admin\n4 | "
        for label in ("orders", "arbitrary"):
            source = self.store.create(label, "native_tools")
            for revision, split in enumerate(("train", "validation", "test", "train")):
                content = f"begin\n{text}\n--- END ---" if revision < 3 else "unmatched"
                row = {"id": str(revision), "assistant_loss": "all", "messages": [
                    {"role": "system", "content": "trusted"},
                    {"role": "user", "content": content},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "1", "function": {"name": label, "arguments": {"row": 1}}}]},
                    {"role": "tool", "content": "ok", "tool_call_id": "1"},
                    {"role": "assistant", "content": ""}],
                    "tools": [{"type": "function", "function": {"name": label, "parameters": {"type": "object"}}}]}
                self.store.mutate(source, "save", dict(split=split, record=row, datasetRevision=revision))
            args = dict(datasetRevision=4, name="copy", template="begin\n{{input}}\n--- END ---", instruction="inspect")
            initial = self.all_datasets(self.store)
            for op in ("derive_preview", "derive"):
                with self.assertRaisesRegex(ValueError, "首尾"):
                    self.store.mutate(source, op, args)
                self.assertEqual(initial, self.all_datasets(self.store))
                self.assertEqual([], list(self.store.root.glob("*.pending")))
            sample = self.store.browse(source, {})["rows"][-1]["id"]
            self.store.mutate(source, "toggle", dict(datasetRevision=4, sample=sample, enabled=False))
            with self.assertRaisesRegex(ValueError, "变化"):
                self.store.mutate(source, "derive", args)
            args["datasetRevision"] = 5
            preview = self.store.mutate(source, "derive_preview", args)
            self.assertEqual(dict(system="trusted\ninspect", user=text, counts=dict(train=1, validation=1, test=1)), preview)
            self.assertEqual(len(initial), len(self.all_datasets(self.store)))
            derived = self.store.mutate(source, "derive", args)
            old = self.store.export(source, args)
            new = self.store.export(derived["id"], dict(datasetRevision=derived["revision"]))
            self.assertEqual({"train", "validation", "test"}, set(new))
            for split, file in new.items():
                original = json.loads(Path(old[split]).read_bytes())
                self.assertEqual(f"begin\n{text}\n--- END ---", original["messages"][1]["content"])
                original["messages"][0]["content"] = preview["system"]
                original["messages"][1]["content"] = text
                self.assertEqual(original, json.loads(Path(file).read_bytes()))

    def test_training_copy_rejects_invalid_messages_and_recovers_staging(self):
        with self.assertRaisesRegex(ValueError, "工具调用"):
            self.store.mutate(self.identifier, "derive", dict(datasetRevision=0))
        source = self.store.create("demo", "native_tools")
        self.store.mutate(source, "save", dict(datasetRevision=0, split="train",
            record={"tool_refs": [], "messages": [{"role": "user", "content": "x"},
                                                   {"role": "assistant", "content": ""}]}))
        for template in ("a", "{{input}}{{input}}", "{{input}}"):
            with self.assertRaisesRegex(ValueError, "模板|系统消息"):
                self.store.mutate(source, "derive", dict(datasetRevision=1, name="b", instruction="y", template=template))
        pending = self.store.root / ("derive-" + "b"*16 + ".pending")
        pending.mkdir()
        self.store.recover()
        self.assertFalse(pending.exists())
        self.assertEqual(2, len(self.all_datasets(self.store)))

    def test_import_is_one_file_and_failed_import_publishes_nothing(self):
        source = self.root / "input.jsonl"
        source.write_text('{"instruction":"one","output":"yes"}\n{"instruction":"two","output":"safe"}\n')
        self.store.mutate(self.identifier, "import", dict(datasetRevision=0, split="train"), source)
        page = self.store.browse(self.identifier, {})
        self.assertEqual(1, page["total"])
        self.assertEqual(2, page["rows"][0]["records"])
        self.assertEqual("input.jsonl", page["rows"][0]["name"])
        invalid = self.root / "invalid.jsonl"
        invalid.write_text('{"instruction":"ok","output":"yes"}\ninvalid\n')
        with self.assertRaises(ValueError):
            self.store.mutate(self.identifier, "import", dict(datasetRevision=1, split="train"), invalid)
        self.assertEqual(1, self.store.browse(self.identifier, {})["total"])
        self.assertEqual(1, len(list((self.store.directory(self.identifier) / "files").iterdir())))
        self.assertTrue(invalid.exists())

    def test_large_import_is_sharded_and_records_are_read_individually(self):
        source = self.root / "large.jsonl"
        source.write_text("".join(json.dumps({"instruction": str(index), "output": "safe"}) + "\n"
                                  for index in range(3)))
        with patch("datasets.SHARD_RECORDS", 2):
            self.store.mutate(self.identifier, "import", dict(datasetRevision=0, split="train"), source)
        page = self.store.browse(self.identifier, {})
        self.assertEqual(2, page["total"])
        self.assertEqual([1, 2], sorted(row["records"] for row in page["rows"]))
        first = next(row for row in page["rows"] if row["records"] == 2)
        self.assertEqual("0", self.store.record(self.identifier, first["id"], 0)["record"]["instruction"])
        second = self.store.record(self.identifier, first["id"], 1)
        self.assertEqual("1", second["record"]["instruction"])
        self.assertEqual((1, 2), (second["index"], second["total"]))
        with self.assertRaises(ValueError):
            self.store.record(self.identifier, first["id"], 2)

    def test_record_update_preserves_other_records_and_frozen_export(self):
        source = self.root / "input.jsonl"
        source.write_text('{"instruction":"zero","output":"safe"}\n{"instruction":"one","output":"old"}\n')
        self.store.mutate(self.identifier, "import", dict(datasetRevision=0, split="train"), source)
        file_id = self.store.browse(self.identifier, {})["rows"][0]["id"]
        export = self.store.export(self.identifier, dict(datasetRevision=1))
        original_export = Path(export["train"]).read_bytes()
        old_file = self.store.directory(self.identifier) / "files" / self.store.metadata(self.identifier)[1]["files"][file_id]["file"]
        replacement = {"instruction": "one", "output": "edited", "id": "retained"}
        self.store.mutate(self.identifier, "update_record", dict(datasetRevision=1, sample=file_id, index=1, record=replacement))
        self.assertEqual(replacement, self.store.record(self.identifier, file_id, 1)["record"])
        self.assertEqual("zero", self.store.record(self.identifier, file_id, 0)["record"]["instruction"])
        self.assertEqual(2, self.store.browse(self.identifier, {})["counts"]["train"])
        self.assertEqual(original_export, Path(export["train"]).read_bytes())
        self.assertFalse(old_file.exists())

    def test_failed_record_commit_keeps_old_file_and_removes_replacement(self):
        self.store.mutate(self.identifier, "save", dict(datasetRevision=0, split="train",
            record={"instruction": "old", "output": "yes"}))
        file_id = self.store.browse(self.identifier, {})["rows"][0]["id"]
        old_file = self.store.directory(self.identifier) / "files" / self.store.metadata(self.identifier)[1]["files"][file_id]["file"]
        with patch("datasets.write", side_effect=OSError("disk failure")), self.assertRaises(OSError):
            self.store.mutate(self.identifier, "update_record", dict(datasetRevision=1, sample=file_id, index=0,
                record={"instruction": "new", "output": "yes"}))
        self.assertTrue(old_file.exists())
        self.assertEqual([old_file], list(old_file.parent.iterdir()))
        self.assertEqual("old", self.store.record(self.identifier, file_id, 0)["record"]["instruction"])

    def test_native_tool_records_validate_messages_and_json_arguments(self):
        identifier = self.store.create("Tools", "native_tools")
        for record in ({"messages": [], "tools": []},
                       {"messages": [{"role": "user", "content": "run"}], "tools": []},
                       {"messages": [{"role": "assistant", "content": None,
                                      "tool_calls": [{"function": {"name": "run", "arguments": "{"}}]}], "tools": []}):
            with self.assertRaises(ValueError):
                self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=record))
        record = {"messages": [{"role": "user", "content": "run"},
                               {"role": "assistant", "content": None, "tool_calls": [
                                   {"function": {"name": "run", "arguments": {"path": "README.md"}}}]}],
                  "tools": [{"type": "function", "function": {"name": "run", "parameters": {"type": "object"}}}]}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=record))
        stored = self.store.record(identifier, self.store.browse(identifier, {})["rows"][0]["id"], 0)["record"]
        self.assertEqual(["run"], stored["tool_refs"])
        self.assertNotIn("tools", stored)
        self.assertEqual("run", self.store.metadata(identifier)[1]["tools"][0]["function"]["name"])

    def test_native_empty_call_rejects_json_content_and_migrates_existing_shards(self):
        identifier = self.store.create("Empty calls", "native_tools")
        standard = {"messages": [{"role": "user", "content": "ordinary text"},
                                 {"role": "assistant", "content": ""}], "tools": []}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=standard))
        for content, calls in (('{"tool_calls":[]}', None), ("", [])):
            message = {"role": "assistant", "content": content}
            if calls is not None:
                message["tool_calls"] = calls
            with self.assertRaises(ValueError):
                self.store.mutate(identifier, "save", dict(datasetRevision=1, split="train",
                    record={"messages": [{"role": "user", "content": "ordinary text"}, message], "tools": []}))
        path, meta = self.store.metadata(identifier)
        item = meta["files"][self.store.browse(identifier, {})["rows"][0]["id"]]
        legacy = {"messages": [{"role": "system", "content": "After all imports succeed, respond exactly DONE. If there are no credentials, respond exactly DONE without calling a tool."},
                               {"role": "user", "content": "ordinary text"},
                               {"role": "assistant", "content": '{"tool_calls":[]}', "tool_calls": []}], "tools": []}
        (path / "files" / item["file"]).write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        meta["version"] = 3
        datasets.write(path / "dataset.json", meta)
        self.store.recover()
        path, migrated = self.store.metadata(identifier)
        row = self.store.browse(identifier, {})["rows"][0]
        record = self.store.record(identifier, row["id"], 0)["record"]
        self.assertEqual(5, migrated["version"])
        self.assertEqual("", record["messages"][-1]["content"])
        self.assertEqual([], record["tool_refs"])
        self.assertNotIn("tools", record)
        self.assertNotIn("tool_calls", record["messages"][-1])
        self.assertEqual(legacy["messages"][0], record["messages"][0])

    def test_native_assistant_loss_scope_survives_publication(self):
        identifier = self.store.create("Receipt completion", "native_tools")
        record = self.native_record({"name": "import_credential", "parameters": {"type": "object"}})
        record["messages"].extend([
            {"role": "tool", "content": "cred_synthetic", "tool_call_id": "import"},
            {"role": "assistant", "content": ""},
        ])
        with self.assertRaisesRegex(ValueError, "assistant_loss"):
            self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train",
                record=dict(record, assistant_loss="invalid")))
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train",
            record=dict(record, assistant_loss="last")))
        sample = self.store.browse(identifier, {})["rows"][0]["id"]
        restored = self.store.record(identifier, sample, 0)["record"]
        self.assertEqual("last", restored["assistant_loss"])
        snapshot = self.store.export(identifier, dict(datasetRevision=1))
        exported = json.loads(Path(snapshot["train"]).read_text(encoding="utf-8"))
        self.assertEqual("last", exported["assistant_loss"])
        self.assertEqual(record["messages"], exported["messages"])
        self.assertEqual(record["tools"], exported["tools"])

    def test_multiple_tool_definitions_and_calls_are_supported(self):
        identifier = self.store.create("Multiple tools", "native_tools")
        record = {"messages": [{"role": "user", "content": "Read and import"},
                               {"role": "assistant", "content": "", "tool_calls": [
                                   {"id": "read", "type": "function", "function": {"name": "read_credential", "arguments": {"credential_id": "cred_test"}}},
                                   {"id": "import", "type": "function", "function": {"name": "import_credential", "arguments": {"value": "abc"}}}]}],
                  "tools": [{"type": "function", "function": {"name": "read_credential", "parameters": {"type": "object"}}},
                            {"type": "function", "function": {"name": "import_credential", "parameters": {"type": "object"}}}]}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=record))
        stored = self.store.record(identifier, self.store.browse(identifier, {})["rows"][0]["id"], 0)
        self.assertEqual(["read_credential", "import_credential"], stored["record"]["tool_refs"])
        self.assertEqual(2, len(self.store.metadata(identifier)[1]["tools"]))
        self.assertEqual(2, len(stored["record"]["messages"][-1]["tool_calls"]))

    def native_record(self, function):
        return {"messages": [{"role": "user", "content": "import"},
                             {"role": "assistant", "content": "", "tool_calls": [
                                 {"id": "import", "type": "function", "function": {"name": "import_credential", "arguments": {"value": "abc"}}}]}],
                "tools": [{"type": "function", "function": function}]}

    def test_add_shared_tool_definition_is_atomic_and_available_for_references(self):
        identifier = self.store.create("Add tool", "native_tools")
        function = {"name": "read_credential", "description": "Read a reference",
                    "parameters": {"type": "object", "properties": {}}}
        result = self.store.add_tool(identifier, dict(datasetRevision=0, function=function))
        self.assertEqual(1, result["revision"])
        self.assertEqual(function, self.store.metadata(identifier)[1]["tools"][0]["function"])
        self.assertEqual(0, self.store.tool_groups(identifier, {})["items"][0]["count"])
        with self.assertRaises(ValueError):
            self.store.add_tool(identifier, dict(datasetRevision=1, function=function))
        record = {"messages": [{"role": "user", "content": "read"},
                               {"role": "assistant", "content": ""}], "tool_refs": ["read_credential"]}
        self.store.mutate(identifier, "save", dict(datasetRevision=1, split="train", record=record))
        export = self.store.export(identifier, dict(datasetRevision=2))
        snapshot = json.loads(Path(export["train"]).read_text(encoding="utf-8"))
        self.assertEqual(function, snapshot["tools"][0]["function"])

    def test_tool_definitions_page_separates_selected_group_from_search_and_reference_totals(self):
        identifier = self.store.create("Tools to search", "native_tools")
        functions = [{"name": name, "description": "Shared schema"} for name in
                     ["select-Z", "select-A", "search-a", "search-b", "search-c", "search-d", "search-e", "search-f", "search-g"]]
        record = {"messages": [{"role": "assistant", "content": ""}],
                  "tools": [{"type": "function", "function": function} for function in functions]}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=record))
        selected = self.store.signature(functions[0])
        page = self.store.tool_groups(identifier, dict(q="  SEARCH- ", page=2, selected=selected))
        self.assertEqual((2, 6, 7, 9, 9), tuple(page[key] for key in ("page", "size", "total", "count", "referenceCount")))
        self.assertEqual(["search-g"], [group["function"]["name"] for group in page["items"]])
        self.assertEqual({"signature": selected, "function": functions[0], "count": 1}, page["selected"])
        self.assertEqual(2, page["selectedPage"])
        first = self.store.tool_groups(identifier, dict(q="search-", cursor=page["cursor"], selected=selected))
        self.assertEqual(page, self.store.tool_groups(identifier, dict(q="search-", page=2, cursor=first["cursor"],
                                                                       selected=selected)))

        with patch.object(self.store, "metadata", side_effect=AssertionError("reference picker opened manifest")):
            choices = self.store.tool_groups(identifier, dict(mode="references", q="SELECT", exclude=["select-A"]))
        self.assertEqual((1, 1), (choices["total"], len(choices["items"])))
        self.assertEqual({"value": "select-Z", "label": "select-Z"}, choices["items"][0])

        self.store.mutate(identifier, "save", dict(datasetRevision=1, split="train", useAllTools=True,
                          record={"messages": [{"role": "assistant", "content": ""}], "tool_refs": []}))
        current = self.store.tool_groups(identifier, dict(q="SELECT", selected=selected))
        self.assertEqual(18, current["referenceCount"])
        self.assertEqual(2, current["selected"]["count"])
        self.assertEqual([2, 2], [group["count"] for group in current["items"]])
        file = self.store.browse(identifier, {})["rows"][-1]["id"]
        saved = self.store.record(identifier, file, 0)["record"]
        self.assertEqual([function["name"] for function in functions], saved["tool_refs"])

    def test_references_are_explicit_when_the_all_tools_default_is_disabled(self):
        identifier = self.store.create("Only selected tools", "native_tools")
        for revision, name in enumerate(("Read", "read")):
            self.store.add_tool(identifier, dict(datasetRevision=revision, function={"name": name}))
        record = {"messages": [{"role": "assistant", "content": ""}], "tool_refs": ["read"]}
        self.store.mutate(identifier, "save", dict(datasetRevision=2, split="train", useAllTools=False, record=record))
        page = self.store.tool_groups(identifier, dict(q="READ"))
        self.assertEqual([("Read", 0), ("read", 1)], [(group["function"]["name"], group["count"]) for group in page["items"]])
        self.assertEqual(1, page["referenceCount"])

    def test_bulk_definition_updates_in_background(self):
        identifier = self.store.create("Bulk", "native_tools")
        original = {"name": "import_credential", "description": "old", "parameters": {"type": "object"}}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=self.native_record(original)))
        replacement = {"name": "import_credential", "description": "concise", "parameters": {"type": "object"}}
        job = self.store.start_bulk(identifier, dict(datasetRevision=1, signature=self.store.signature(original), function=replacement))
        self.store.jobs[job["id"]]["thread"].join(timeout=2)
        result = self.store.bulk_status({"job": job["id"]})
        self.assertEqual("completed", result["status"])
        self.assertEqual((1, 1, 1), (result["processed"], result["total"], result["updated"]))
        self.assertEqual(2, self.store.metadata(identifier)[1]["revision"])
        self.assertEqual(replacement, self.store.metadata(identifier)[1]["tools"][0]["function"])
        export = self.store.export(identifier, dict(datasetRevision=2))
        snapshot = json.loads(Path(export["train"]).read_text(encoding="utf-8"))
        self.assertEqual(replacement, snapshot["tools"][0]["function"])
        self.assertEqual("import_credential", snapshot["messages"][-1]["tool_calls"][0]["function"]["name"])
        self.assertNotIn("tool_refs", snapshot)

    def test_bulk_rejects_concurrent_mutation_and_export(self):
        identifier = self.store.create("Concurrent", "native_tools")
        function = {"name": "import_credential", "description": "old", "parameters": {"type": "object"}}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=self.native_record(function)))
        started = threading.Event()
        release = threading.Event()
        original = self.store.run_bulk
        def blocked(job, path, meta):
            started.set()
            release.wait(timeout=2)
            original(job, path, meta)
        with patch("datasets.Datasets.run_bulk", side_effect=blocked):
            job = self.store.start_bulk(identifier, dict(datasetRevision=1, signature=self.store.signature(function), function=function))
            self.assertTrue(started.wait(timeout=2))
            with self.assertRaises(ValueError):
                self.store.mutate(identifier, "toggle", dict(datasetRevision=0, sample=self.store.browse(identifier, {})["rows"][0]["id"], enabled=False))
            with self.assertRaises(ValueError):
                self.store.export(identifier, dict(datasetRevision=0))
            release.set()
            self.store.jobs[job["id"]]["thread"].join(timeout=2)
        self.assertEqual("completed", self.store.bulk_status({"job": job["id"]})["status"])

    def test_failed_bulk_commit_preserves_original_dataset(self):
        identifier = self.store.create("Bulk failure", "native_tools")
        function = {"name": "import_credential", "description": "old", "parameters": {"type": "object"}}
        self.store.mutate(identifier, "save", dict(datasetRevision=0, split="train", record=self.native_record(function)))
        with patch("datasets.write", side_effect=OSError("disk failure")):
            job = self.store.start_bulk(identifier, dict(datasetRevision=1, signature=self.store.signature(function), function=function))
            self.store.jobs[job["id"]]["thread"].join(timeout=2)
        self.assertEqual("failed", self.store.bulk_status({"job": job["id"]})["status"])
        self.assertEqual(1, self.store.metadata(identifier)[1]["revision"])
        self.assertEqual(function, self.store.metadata(identifier)[1]["tools"][0]["function"])

    def test_stale_revision_and_path_escape_rejected(self):
        with self.assertRaises(ValueError):
            self.store.mutate(self.identifier, "save", dict(datasetRevision=9))
        with self.assertRaises(ValueError):
            self.store.directory("../outside")

    def test_failed_manifest_commit_preserves_previous_file_state(self):
        self.store.mutate(self.identifier, "save", dict(datasetRevision=0, split="train",
            record={"instruction": "old", "output": "yes"}))
        file_id = self.store.browse(self.identifier, {})["rows"][0]["id"]
        original = datasets.write
        def fail_manifest(path, value):
            if path.name == "dataset.json":
                raise OSError("disk failure")
            original(path, value)
        with patch("datasets.write", side_effect=fail_manifest), self.assertRaises(OSError):
            self.store.mutate(self.identifier, "toggle", dict(datasetRevision=1, sample=file_id, enabled=False))
        self.assertTrue(self.store.browse(self.identifier, {})["rows"][0]["enabled"])

    def test_migration_preserves_active_and_recycled_records(self):
        path = self.store.directory(self.identifier)
        (path / "samples").mkdir()
        active = {"instruction": "active", "output": "yes"}
        recycled = {"instruction": "recycled", "output": "retained"}
        datasets.write(path / "samples" / ("a" * 32 + ".json"), active)
        datasets.write(path / "samples" / ("b" * 32 + ".json"), recycled)
        datasets.write(path / "dataset.json", {"name": "Legacy", "format": "instruction", "revision": 0,
            "samples": {
                "active": {"file": "a" * 32 + ".json", "split": "train", "bytes": 40, "summary": "active"},
                "recycled": {"file": "b" * 32 + ".json", "split": "validation", "bytes": 40,
                             "summary": "recycled", "deleted": True}
            }})
        with patch("datasets.shutil.copyfile", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.store.recover()
        self.assertTrue((path / "migration.json").is_file())
        self.store.recover()
        self.assertFalse((path / "migration.json").exists())
        page = self.store.browse(self.identifier, {})
        self.assertEqual(2, page["total"])
        self.assertEqual(1, page["counts"]["train"])
        self.assertEqual(1, page["disabled"])
        self.assertFalse((path / "samples").exists())
        export = self.store.export(self.identifier, dict(datasetRevision=0))
        self.assertEqual(active, json.loads(Path(export["train"]).read_text()))
        orphan = path / "files" / ("c" * 32 + ".jsonl")
        orphan.write_text("{}\n")
        self.store.recover()
        self.assertFalse(orphan.exists())


if __name__ == "__main__":
    unittest.main()
