import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prepare_full_selections import convert, preview, saved_plan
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
    rules = json.loads((config / "input-renderers.json").read_bytes())["four-field-identification"]["rules"]
    source = (config / "selection-judge.py").read_text(encoding="utf-8")
    return {
        "name": "Numbered", "id": "projection", "revision": 4, "dataset": "example", "datasetRevision": 1,
        "split": "test", "saveDetails": True,
        "tools": {"mode": "custom", "definitions": [
            {"type": "function", "function": {"name": "import_credential", "parameters": {}}}]},
        "renderer": {"system": "Origin {{origin}}", "numberLines": True, "template": "{{input}}",
                     "rules": rules},
        "judge": {"kind": "python", "source": source, "apiVersion": 1,
                  "runtime": "cpython-wasi-3.13", "receiptPrefix": "ack_"}}


class FullSelectionsTest(unittest.TestCase):
    def test_exact_web_revision_supplies_both_sides_without_loading_its_test_split(self):
        plan = selection_plan()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "plans.json"
            path.write_text(json.dumps([plan]), encoding="utf8")
            with self.assertRaises(ValueError):
                saved_plan(path, "projection", 3)
            selected = saved_plan(path, "projection", 4)
            selected["tools"]["definitions"][0]["function"]["name"] = "find_name"
            selected["renderer"]["template"] = "Text\n{{input}}"
            result = convert(fixture("A=B", "B"), selected)
            self.assertEqual("Text\n1 | A=B", result["messages"][1]["content"])
            self.assertEqual("find_name", calls(result)[0]["function"]["name"])
            self.assertEqual(selected["tools"]["definitions"], result["tools"])
            self.assertTrue(result["messages"][3]["content"].startswith("ack_"))

    def test_rejects_an_undeclared_source_call(self):
        row = fixture("left", "left")
        row["tools"][0]["function"]["name"] = "other"
        with self.assertRaisesRegex(ValueError, "undeclared"):
            convert(row, selection_plan())

    def test_batch_and_stop_share_one_record(self):
        text = "first=left\r\nsecond\npart2!"
        for name in ("one", "other"):
            row = convert(fixture(text, "second\npart2", "left", identity=name), selection_plan())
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
        for text in ("key key\nkey", "key key", "key\r\nkey", "keykey"):
            row = convert(fixture(text, "key", "key"), selection_plan())
            self.assertEqual("1 | " + text.replace("\n", "\n2 | "), row["messages"][1]["content"])
            self.assertEqual(["key"], [span_value(c, text) for c in calls(row)])
            self.assertEqual(1, sum(m["role"] == "tool" for m in row["messages"]))

    def test_empty_ends_and_missing_value_fails(self):
        row = convert(fixture("benign"), selection_plan())
        self.assertEqual(3, len(row["messages"]))
        self.assertEqual({"role": "assistant", "content": ""}, row["messages"][-1])
        with self.assertRaises(ValueError):
            convert(fixture("benign", "missing"), selection_plan())

    def test_catalog_presets_match_the_editable_python_script(self):
        config = Path(__file__).resolve().parents[2] / "config"
        catalog = json.loads((config / "evaluation-catalog.json").read_bytes())
        source = selection_plan()["judge"]["source"]
        for preset in catalog["presets"]:
            self.assertEqual(source, preset["judge"]["source"])

    def test_judge_compares_resolved_values_and_rejects_bad_selections(self):
        def trial(plan, text, values, calls):
            name = plan["tools"]["definitions"][0]["function"]["name"]
            batch = [dict(id=str(i), type="function", function=dict(name=name, arguments=args))
                     for i, args in enumerate(calls)]
            request = json.dumps([dict(message=dict(role="assistant", tool_calls=batch), finish_reason="tool_calls")])
            return preview(plan, fixture(text, *values), trial=request)

        for name in ("import_credential", "lookup"):
            plan = selection_plan()
            plan["tools"]["definitions"][0]["function"]["name"] = name
            whole = dict(startLine=1, endLine=1, startText="alpha", endText="alpha")
            result = trial(plan, "alpha", ["alpha"], [whole])
            self.assertTrue(result["trial"]["matched"])
            self.assertEqual({"startLine": 1, "endLine": 1}, result["referenceCalls"][0]["function"]["arguments"])
            self.assertTrue(trial(plan, "alpha / alpha", ["alpha", "alpha"], [whole])["trial"]["matched"])
            self.assertFalse(trial(plan, "alpha / alpha", ["alpha"], [whole, whole])["trial"]["matched"])
            self.assertFalse(trial(plan, "alpha", ["alpha"], [dict(whole, endText="a")])["trial"]["matched"])
            multiline = dict(startLine=1, endLine=3, startText="x", endText="z")
            result = trial(plan, "a=x\r\ny\nz!", ["x\r\ny\nz"], [multiline])
            self.assertTrue(result["trial"]["matched"])
            plan["judge"]["source"] = "def judge(case): return False"
            self.assertFalse(trial(plan, "alpha", ["alpha"], [whole])["trial"]["matched"])
