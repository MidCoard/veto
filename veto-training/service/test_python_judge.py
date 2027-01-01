"""Exercise the actual, pinned WASI guest, including hostile and malformed scripts."""
import json
import unittest

import eval_engine
import python_judge
from test_eval_engine import plan, response, native, call, tool


class PythonJudgeTest(unittest.TestCase):
    def test_large_comparisons_validate_each_entry_and_unique_target(self):
        count = 10001
        reference = {"expectedValues": ["value"] * count}
        self.assertEqual(reference, python_judge.check_reference(reference))
        items = [dict(outcome="hit", error=None, value="value", targetIndex=i) for i in range(count)]
        python_judge.validate_items(items, count)
        items[-1]["targetIndex"] = 0
        with self.assertRaises(python_judge.JudgeError):
            python_judge.validate_items(items, count)

    def run_text(self, source, text="green"):
        config = plan("python", judge={"source": source})
        return eval_engine.evaluate(config, {"instruction": "Pick", "output": "green"},
                                    lambda *_: response(text))

    def test_equal_counts_do_not_let_a_script_overwrite_rejected_calls(self):
        source = """
from veto_judge import Result

def validate_call(request, call):
    return False

def judge(case):
    return Result.compare(["text"], [case.actual.content])
"""
        settings = plan("python", [tool("lookup")], judge={"source": source})
        choice = response("text", [call("lookup", {})], "tool_calls")
        row = native("input", [])
        result = eval_engine.evaluate(settings, row, lambda *_: choice)
        trial = eval_engine.preview(settings, row, trial=json.dumps([choice]))["trial"]
        for calls, items in ((result["observation"]["turns"][0]["calls"], result["observation"]["items"]),
                             (trial["calls"], trial["items"])):
            self.assertEqual("invalid", calls[0]["error"])
            self.assertIsNone(calls[0]["outcome"])
            self.assertEqual("hit", items[0]["outcome"])
            self.assertEqual(0, items[0]["targetIndex"])

    def test_fresh_state_no_network_environment_or_host_files(self):
        source = """
import os, sys
def judge(case):
    assert sys.platform == "wasi"
    assert not set(os.environ).difference({"PYTHONHOME", "PYTHONHASHSEED", "PYTHONUTF8", "LC_CTYPE"})
    for path, mode in [("config/evaluation-catalog.json","rb"),("/python/lib/test-write","w"),
                       ("/python/lib/../../config/evaluation-catalog.json","rb")]:
        try:
            open(path, mode)
            return False
        except OSError:
            pass
    try:
        import socket
        socket.socket()
        return False
    except (OSError, ImportError, AttributeError):
        pass
    assert not hasattr(sys,"prior")
    sys.prior = 1
    return True
"""
        for _ in range(2):
            result = self.run_text(source)
            self.assertTrue(result["pythonMatched"])
            self.assertFalse(result["compared"])

    def test_fuel_memory_input_and_output_limits_do_not_fall_back(self):
        for source in ("def judge(c):\n while True: pass", "def judge(c): return bytearray(200000000)",
                       "def judge(c): return 'a'*3000000", "def judge(c): return 42",
                       "def judge(c):\n import time; time.sleep(90)", "def judge(c): raise Exception('private')",
                       "def judge(:", "x=42", "def judge(c): return {'matched':1}"):
            with self.subTest(source=source), self.assertRaises(python_judge.JudgeError) as caught:
                self.run_text(source)
            self.assertNotIn("private", str(caught.exception))
        with self.assertRaises(python_judge.JudgeError):
            self.run_text("界"*25000)
        self.assertTrue(self.run_text("def judge(c): return True")["pythonMatched"])

    def test_text_comparisons_and_explicit_verdict_are_independent(self):
        source = """from veto_judge import Result
def judge(case):
    return Result.compare([case.expected.content], [case.actual.content])
"""
        result = self.run_text(source)
        self.assertEqual((1, 1, 1), (result["hit"], result["calls"], result["expected"]))
        self.assertEqual(0, result["observation"]["items"][0]["targetIndex"])
        self.assertFalse(self.run_text(source, "blue")["pythonMatched"])
        self.assertFalse(self.run_text("from veto_judge import Result\ndef judge(c): return Result.fail('why')")["pythonMatched"])

    def test_validator_receives_no_targets_even_in_guest_arguments(self):
        source = """import sys
def validate_call(request, call):
    return "PRIVATE" + "_TARGET" not in str(sys.argv) and not hasattr(request, "expected")
def judge(case):
    return case.expected.content == "PRIVATE" + "_TARGET" and len(case.turns) == 2
"""
        config = plan("python", [tool("a")], judge={"source": source})
        choices = iter([response(calls=[call("a", {})], finish="tool_calls"), response()])
        result = eval_engine.evaluate(config, native("x", [], answer="PRIVATE_TARGET"), lambda *_: next(choices))
        self.assertTrue(result["pythonMatched"])

    def test_invalid_pairs_are_rejected(self):
        hit = dict(value="a", outcome="hit", error=None, targetIndex=0)
        for pair in ([hit, hit], [dict(hit, targetIndex=True)], [dict(hit, targetIndex=2)]):
            with self.assertRaises(python_judge.JudgeError):
                python_judge.validate_items(pair, 2)

    def test_renaming_and_changing_only_the_script(self):
        source = """
from veto_judge import Result
def judge(case):
    target = case.expected.tool_calls[0].arguments["category"]
    value = case.actual.tool_calls[0].arguments["classification"]["code"]
    return Result.compare([target], [value.upper()])
"""
        for name in ("lookup", "pick_sku"):
            settings = plan("python", [tool(name)], judge={"source": source})
            row = native("alpha", [call("label", {"category": "A"})])
            args = {"classification": {"code": "a"}}
            trial = json.dumps([response(calls=[call(name, args)], finish="tool_calls"), response()])
            result = eval_engine.preview(settings, row, trial=trial)
            self.assertTrue(result["trial"]["matched"])
            self.assertEqual(1, result["trial"]["hit"])
            settings["judge"]["source"] = source.replace("value.upper()", "value")
            self.assertFalse(eval_engine.preview(settings, row, trial=trial)["trial"]["matched"])
