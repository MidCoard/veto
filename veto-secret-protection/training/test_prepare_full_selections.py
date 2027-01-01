import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prepare_full_selections import convert, export
from eval_engine import preview
from prepare_span_trial import calls, span_value


def fixture(text, *values, identity="one"):
    name = "fixture__import_credential"
    batch = [{"function": {"name": name, "arguments": {"value": v}}} for v in values]
    return {"id": identity, "tools": [{"function": {"name": name}}], "messages": [
        {"role": "system", "content": "The host-attributed source is tool result."},
        {"role": "user", "content": text},
        {"role": "assistant", "tool_calls": batch}]}


def selection_plan():
    config = Path(__file__).resolve().parents[2] / "config"
    source = (config / "selection-judge.py").read_text(encoding="utf-8")
    return {
        "name": "Numbered", "id": "projection", "revision": 4, "dataset": "example", "datasetRevision": 1,
        "split": "test", "saveDetails": True,
        "tools": {"mode": "dataset", "definitions": []},
        "renderer": {"system": "", "numberLines": False, "template": "{{input}}", "rules": {}},
        "judge": {"kind": "python", "source": source, "apiVersion": 1,
                  "runtime": "cpython-wasi-3.13", "receiptPrefix": "ack_"}}


class FullSelectionsTest(unittest.TestCase):
    def test_every_split_uses_the_same_native_contract(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            splits = {}
            for split in ("train", "validation", "test"):
                raw = json.dumps(fixture("A=B", "B", identity=split)).encode()
                (root / (split + ".jsonl")).write_bytes(raw)
                splits[split] = dict(rows=1, sha256=hashlib.sha256(raw).hexdigest())
            (root / "manifest.json").write_text(json.dumps(dict(splits=splits)), encoding="utf8")
            dest = root / "native"
            self.assertEqual(splits.keys(), export(root, dest).keys())
            for split in splits:
                row = json.loads((dest / (split + ".jsonl")).read_bytes())
                result = preview(selection_plan(), row)
                self.assertEqual(row["messages"][:2], result["messages"])
                self.assertEqual(row["messages"][2:], result["targetMessages"])
                self.assertEqual(["B"], result["expectedValues"])
                self.assertNotIn("referenceCalls", result)
                self.assertEqual(row["tools"], result["tools"])
                self.assertEqual(split, row["id"])
            (root / "test.jsonl").write_bytes(raw + b"\n")
            with self.assertRaisesRegex(ValueError, "Source changed"):
                export(root, root / "changed", ["test"])
            self.assertFalse((root / "changed").exists())

    def test_missing_or_repeated_numbering_and_wrong_annotations_fail(self):
        for text in ("plain", "1 | a\n1 | b"):
            row = convert(fixture("a", "a"))
            row["messages"][1]["content"] = text
            with self.assertRaises(ValueError):
                preview(selection_plan(), row)
        row = convert(fixture("1 | a", "a"))
        self.assertEqual("1 | 1 | a", row["messages"][1]["content"])
        self.assertEqual(["a"], preview(selection_plan(), row)["expectedValues"])
        for invalid in ({"value": "a"}, {"startLine": 2, "endLine": 2}):
            calls(row)[0]["function"]["arguments"] = invalid
            with self.assertRaises(ValueError):
                preview(selection_plan(), row)

    def test_rejects_an_undeclared_source_call(self):
        row = fixture("left", "left")
        row["tools"][0]["function"]["name"] = "other"
        with self.assertRaisesRegex(ValueError, "undeclared"):
            convert(row)

    def test_batch_and_stop_share_one_record(self):
        text = "first=left\r\nsecond\npart2!"
        for name in ("one", "other"):
            row = convert(fixture(text, "second\npart2", "left", identity=name))
            self.assertEqual("1 | first=left\r\n2 | second\n3 | part2!", row["messages"][1]["content"])
            self.assertEqual(["second\npart2", "left"], [span_value(c, text) for c in calls(row)])
            messages = row["messages"]
            self.assertEqual(["system", "user", "assistant", "tool", "tool", "assistant"],
                             [m["role"] for m in messages])
            self.assertIn("tool result", messages[0]["content"])
            self.assertEqual([c["id"] for c in calls(row)], [m["tool_call_id"] for m in messages[3:5]])
            self.assertEqual({"role": "assistant", "content": ""}, messages[-1])
            self.assertEqual("all", row["assistant_loss"])

    def test_repeated_values_share_one_call_without_mutating_the_source(self):
        later = convert(fixture("aaaa\naaa", "aaa"))
        self.assertEqual(2, calls(later)[0]["function"]["arguments"]["startLine"])
        for text in ("key key\nkey", "key key", "key\r\nkey", "keykey"):
            row = convert(fixture(text, "key", "key"))
            self.assertEqual("1 | " + text.replace("\n", "\n2 | "), row["messages"][1]["content"])
            self.assertEqual(["key"], [span_value(c, text) for c in calls(row)])
            self.assertEqual(1, sum(m["role"] == "tool" for m in row["messages"]))

    def test_empty_ends_and_missing_value_fails(self):
        row = convert(fixture("benign"))
        self.assertEqual(3, len(row["messages"]))
        self.assertEqual({"role": "assistant", "content": ""}, row["messages"][-1])
        with self.assertRaises(ValueError):
            convert(fixture("benign", "missing"))

    def test_judge_compares_resolved_values_and_rejects_bad_selections(self):
        def trial(plan, text, values, calls):
            row = convert(fixture(text, *values))
            row["tools"][0]["function"]["name"] = name
            for target in row["messages"][2].get("tool_calls", []):
                target["function"]["name"] = name
            batch = [dict(id=str(i), type="function", function=dict(name=name, arguments=args))
                     for i, args in enumerate(calls)]
            request = json.dumps([dict(message=dict(role="assistant", tool_calls=batch), finish_reason="tool_calls")])
            return preview(plan, row, trial=request)

        for name in ("import_credential", "lookup"):
            plan = selection_plan()
            whole = dict(startLine=1, endLine=1, startText="alpha", endText="alpha")
            result = trial(plan, "alpha", ["alpha"], [whole])
            self.assertTrue(result["trial"]["matched"])
            self.assertEqual({"startLine": 1, "endLine": 1}, result["targetMessages"][0]["tool_calls"][0]["function"]["arguments"])
            self.assertTrue(trial(plan, "alpha / alpha", ["alpha", "alpha"], [whole])["trial"]["matched"])
            self.assertFalse(trial(plan, "alpha / alpha", ["alpha"], [whole, whole])["trial"]["matched"])
            self.assertFalse(trial(plan, "alpha", ["alpha"], [dict(whole, endText="a")])["trial"]["matched"])
            multiline = dict(startLine=1, endLine=3, startText="x", endText="z")
            result = trial(plan, "a=x\r\ny\nz!", ["x\r\ny\nz"], [multiline])
            self.assertTrue(result["trial"]["matched"])
            plan["judge"]["source"] = "def judge(case): return False"
            self.assertFalse(trial(plan, "alpha", ["alpha"], [whole])["trial"]["matched"])
