import json
import unittest
from unittest.mock import Mock, patch

from eval_engine import evaluate, prepare, preview, validate, verdict


def tool(name):
    return {"type": "function", "function": {"name": name, "description": "A test tool", "parameters": {}}}


def call(name, arguments, identifier="test-call"):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": arguments}}


def response(content="", calls=None, finish="stop"):
    return {"finish_reason": finish, "message": {"role": "assistant", "content": content, "tool_calls": calls or []}}


def plan(kind, definitions=None, *, renderer=None, judge=None):
    props = (dict(source="def judge(case): return True", apiVersion=1, runtime="cpython-wasi-3.13")
             if kind == "python" else dict(trim=False, ignoreCase=False, ordered=False,
                                           requireCompletion=False))
    return {"renderer": dict({"system": "", "template": "{{input}}", "numberLines": False, "rules": {}},
                             **(renderer or {})),
            "tools": {"mode": "custom" if definitions else "none", "definitions": definitions or []},
            "judge": dict(dict(kind=kind, receiptPrefix="ref_", **props), **(judge or {}))}


def native(source, calls, system="Dataset instructions", answer=""):
    return {"id": "test-row", "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": source},
        {"role": "assistant", "content": answer, "tool_calls": calls},
    ]}


class EvaluationEngineTest(unittest.TestCase):
    def test_many_tools_still_require_distinct_names(self):
        definitions = [tool(f"lookup_{i}") for i in range(65)]
        validate(plan("calls", definitions))
        with self.assertRaisesRegex(ValueError, "重复"):
            validate(plan("calls", [*definitions, definitions[-1]]))

    def test_intermediate_receipts_are_tool_settings_even_for_answer_judges(self):
        for kind in ("exact", "contains", "json"):
            for name in ("lookup", "read_inventory"):
                for prefix in ("", "item_"):
                    settings = plan(kind, [tool(name)], judge={"receiptPrefix": prefix})
                    complete = Mock(side_effect=[response(calls=[call(name, {})], finish="tool_calls"), response("7")])
                    scored = evaluate(settings, {"instruction": "Count", "input": "", "output": "7"}, complete)
                    receipt = complete.call_args.args[0][-1]
                    self.assertEqual(("tool", prefix), (receipt["role"], receipt["content"][:-36]))
                    self.assertEqual((1, 1, 1), (scored["expected"], scored["calls"], scored["hit"]))

    def test_plain_text_preview_and_run_share_the_rendered_messages(self):
        row = {"instruction": "Describe me {{input}}", "input": "Focess", "output": "  A workspace  "}
        settings = plan("exact", renderer={"system": "Source: local.", "template": "Query:\n{{input}}"},
                        judge={"trim": True, "ignoreCase": True})
        rendered = preview(settings, row)
        self.assertEqual("Describe me {{input}}\n\nFocess", rendered["source"])
        self.assertEqual(["  A workspace  "], rendered["expectedValues"])
        self.assertEqual([{"role": "system", "content": "Source: local."},
                          {"role": "user", "content": "Query:\nDescribe me {{input}}\n\nFocess"}],
                         rendered["messages"])
        complete = Mock(return_value=response("a WORKSPACE"))
        result = evaluate(settings, row, complete)
        complete.assert_called_once_with(rendered["messages"], [])
        self.assertEqual((1, 1, 1, True), (result["expected"], result["calls"], result["hit"], result["completed"]))
        changed = evaluate(settings, dict(row, output="Something else"), complete)
        self.assertEqual((0, 1), (changed["hit"], changed["extra"]))

    def test_contains_and_json_use_distinct_rules(self):
        row = {"instruction": "Instruction", "output": "blue"}
        self.assertEqual(1, evaluate(plan("contains"), row, lambda *_: response("a blue surface"))["hit"])
        self.assertEqual(0, evaluate(plan("exact"), row, lambda *_: response("a blue surface"))["hit"])
        blank = dict(row, output="")
        self.assertEqual(0, evaluate(plan("contains"), blank, lambda *_: response("unexpected"))["hit"])
        self.assertEqual(1, evaluate(plan("exact"), blank, lambda *_: response(""))["hit"])
        settings = plan("json")
        row["output"] = '{"other": [false, null], "result": 1}'
        success = evaluate(settings, row, lambda *_: response('{"result":1.00,"other":[false,null]}'))
        wrong = evaluate(settings, row, lambda *_: response('{"result":true,"other":[false,null]}'))
        malformed = evaluate(settings, row, lambda *_: response('{"result":1,"result":2}'))
        self.assertEqual((1, 1, 1, True), (success["hit"], wrong["extra"], malformed["invalid"],
                                         malformed["completed"]))
        with self.assertRaisesRegex(ValueError, "标注回复"):
            preview(settings, dict(row, output='{"bad":NaN}'))

    def test_native_calls_score_order_and_multiplicity_and_replay_only_model_calls(self):
        a = call("choose_route", {"route": "north"}, "label-a")
        b = call("look_up", {"code": 2}, "label-b")
        settings = plan("calls", [tool("choose_route"), tool("look_up")])
        row = native("Plan a route.", [a, b])
        row["messages"].extend([{"role": "tool", "content": "GOLD receipt", "tool_call_id": "label-a"},
                                {"role": "assistant", "content": "GOLD response"}])
        predicted = [call("look_up", '{"code": 2}', "actual-b"), call("choose_route", {"route": "north"}, "actual-a")]
        complete = Mock(side_effect=[response(calls=predicted, finish="tool_calls"), response("Done")])
        result = evaluate(settings, row, complete)
        self.assertEqual((2, 2, 2, True), (result["expected"], result["calls"], result["hit"], result["completed"]))
        history = complete.call_args_list[1].args[0]
        self.assertEqual(["system", "user", "assistant", "tool", "assistant", "tool"],
                         [message["role"] for message in history])
        self.assertEqual(["actual-b", "actual-a"], [history[3]["tool_call_id"], history[5]["tool_call_id"]])
        self.assertTrue(history[3]["content"].startswith("ref_"))
        observed = result["observation"]
        self.assertEqual(complete.call_args_list[0].args[0], observed["messages"])
        self.assertEqual(complete.call_args_list[0].args[1], observed["tools"])
        self.assertEqual([], observed["turns"][0]["additions"])
        self.assertEqual(history, observed["messages"] + observed["turns"][1]["additions"])
        self.assertEqual(predicted, observed["turns"][0]["response"]["tool_calls"])
        self.assertNotIn("GOLD", json.dumps(complete.call_args_list[1].args))
        settings["judge"]["ordered"] = True
        result = evaluate(settings, row, Mock(side_effect=[response(calls=predicted), response("Done")]))
        self.assertEqual((0, 2), (result["hit"], result["extra"]))
        settings["judge"]["ordered"] = False
        result = evaluate(settings, native("Plan.", [a, a]), Mock(side_effect=[
            response(calls=[call("choose_route", {"route": "north"}, str(i)) for i in range(3)]), response()]))
        self.assertEqual((2, 1), (result["hit"], result["duplicate"]))

    def test_ordered_match_at_its_own_position_survives_an_earlier_wrong_call(self):
        for name in ("lookup", "renamed"):
            row = native("Input", [call(name, {"n": 1}), call(name, {"n": 2})])
            choices = [response(calls=[call(name, {"n": 2}, key) for key in ("a", "b")]), response()]
            for ordered, outcomes in ((True, ["extra", "hit"]), (False, ["hit", "duplicate"])):
                settings = plan("calls", [tool(name)], judge={"ordered": ordered})
                scored = evaluate(settings, row, Mock(side_effect=choices))
                self.assertEqual(1, scored["hit"])
                self.assertFalse(verdict(scored, settings["judge"])["matched"])
                self.assertEqual(outcomes, [c["outcome"] for c in scored["observation"]["turns"][0]["calls"]])

    def test_dataset_tool_context_keeps_past_turns_and_omits_latest_answers(self):
        row = native("First", [call("find_color", {"color": "blue"}, "first")])
        definition = tool("find_color")
        extra_function = dict(definition["function"], label="ignored tool metadata")
        row["tools"] = [dict(definition, function=extra_function, label="ignored definition metadata")]
        row["messages"].extend([
            {"role": "tool", "tool_call_id": "first", "content": "Earlier result", "label": "unused metadata"},
            {"role": "assistant", "content": "Earlier answer"},
            {"role": "user", "content": "Next"},
            {"role": "assistant", "content": "", "tool_calls": [call("find_color", {"color": "red"}, "latest")]}])
        settings = plan("calls")
        settings["tools"]["mode"] = "dataset"
        result = preview(settings, row)
        self.assertEqual([tool("find_color")], result["tools"])
        self.assertEqual(["Dataset instructions", "First", "", "Earlier result", "Earlier answer", "Next"],
                         [message["content"] for message in result["messages"]])
        self.assertNotIn("unused metadata", json.dumps(result["messages"]))
        self.assertNotIn("red", json.dumps(result["messages"]))
        self.assertIn("red", result["expectedValues"][0])
        self.assertEqual(row["messages"][-1:], result["targetMessages"])

    def test_rejects_judges_that_cannot_score_the_annotated_target(self):
        instruction = {"instruction": "Input", "output": ""}
        tool_settings = plan("calls", [tool("tool")])
        with self.assertRaisesRegex(ValueError, "工具标注"):
            preview(tool_settings, instruction)
        wrong_tool = native("Input", [call("other_tool", {})])
        with self.assertRaisesRegex(ValueError, "未在本方案中声明"):
            preview(tool_settings, wrong_tool)
        argumentless = native("Input", [{"function": {"name": "tool"}}])
        self.assertEqual(["{}"], [json.dumps(json.loads(label)["arguments"])
                                  for label in preview(tool_settings, argumentless)["expectedValues"]])
        labelled_call = native("Input", [call("tool", {"field": "label"})], answer="")
        for kind in ("exact", "contains", "json"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "工具调用标注"):
                preview(plan(kind), labelled_call)

    @patch("python_judge.reference", return_value={"expectedValues": ["private label"]})
    @patch("python_judge.score")
    def test_python_text_trial_and_score_report_the_script_verdict(self, sandbox_score, reference):
        row = {"instruction": "Tell me a color.", "output": "private label"}
        settings = plan("python")
        prepared, gold = prepare(settings, row)
        self.assertIsNone(gold)
        self.assertEqual([], prepared["expectedValues"])
        self.assertEqual([{"role": "assistant", "content": "private label"}], prepared["targetMessages"])
        sandbox_score.return_value = dict(matched=True, compared=False, reason="accepted dialog", expectedValues=[], outcomes=[])
        trial = preview(settings, row, trial="[]")
        self.assertEqual(["private label"], trial["expectedValues"])
        self.assertTrue(trial["trial"]["automaticPassed"])
        self.assertEqual("accepted dialog", trial["trial"]["reason"])
        self.assertEqual([], sandbox_score.call_args.args[2])
        reference.assert_called_once_with(settings["judge"], prepared)

        choice = response("blue", finish="length")
        complete = Mock(return_value=choice)
        scored = evaluate(settings, row, complete)
        self.assertFalse(scored["completed"])
        self.assertTrue(verdict(scored, settings["judge"])["automaticPassed"])
        self.assertNotIn("reason", scored)
        complete.assert_called_once_with(prepared["messages"], [])
        reference.assert_called_once()
        sandbox_score.return_value.update(matched=False, reason="wrong dialog")
        self.assertFalse(preview(settings, row, trial=json.dumps([choice]))["trial"]["matched"])

    @patch("python_judge.check_calls")
    @patch("python_judge.score")
    def test_python_replay_uses_checked_calls_and_stable_receipt_identity(self, sandbox_score, check_calls):
        for name in ("lookup", "renamed"):
            settings = plan("python", [tool(name)])
            row = native("Inventory", [call("label", {"value": "gold"}, "gold-call")])
            proposed = call(name, {"b": 2, "a": 1}, "first")
            equivalent = call(name, '{"a":1,"b":2}', "second")
            choices = [response(calls=[proposed], finish="tool_calls"),
                       response(calls=[equivalent], finish="tool_calls"), response("Done")]
            hit = dict(value="gold", error=None, outcome="hit", targetIndex=0)
            duplicate = dict(value="gold", error=None, outcome="duplicate")
            sandbox_score.return_value = dict(matched=True, compared=True, reason="", expectedValues=["gold"],
                                                outcomes=[hit, duplicate])
            check_calls.reset_mock()
            check_calls.return_value = [True]
            complete = Mock(side_effect=choices)
            result = evaluate(settings, row, complete)
            self.assertEqual((True, 1, 1, True), (result["completed"], result["hit"], result["duplicate"],
                                                   result["pythonMatched"]))
            first = complete.call_args_list[1].args[0][-1]
            second = complete.call_args_list[2].args[0][-1]
            self.assertEqual(("first", "second"), (first["tool_call_id"], second["tool_call_id"]))
            self.assertEqual(first["content"], second["content"])
            self.assertNotIn("gold", json.dumps(check_calls.call_args.args[2:]))
            self.assertEqual([hit, duplicate], result["observation"]["items"])
            self.assertNotIn("targetIndex", result["observation"]["turns"][0]["calls"][0])

            check_calls.return_value = [False]
            sandbox_score.return_value = dict(matched=False, compared=True, reason="rejected", expectedValues=["gold"],
                                                outcomes=[dict(value=None, error="invalid", outcome="invalid")])
            complete = Mock(side_effect=choices)
            result = evaluate(settings, row, complete)
            self.assertEqual(1, complete.call_count)
            self.assertEqual((False, 1, False), (result["completed"], result["invalid"], result["pythonMatched"]))
            self.assertEqual("invalid", sandbox_score.call_args.args[2][0]["calls"][0]["error"])

    @patch("python_judge.reference", return_value={"expectedValues": []})
    @patch("python_judge.score", return_value=dict(matched=False, compared=False, reason="", expectedValues=[], outcomes=[]))
    def test_trial_preserves_finish_reason_and_rejects_invalid_choices(self, sandbox_score, _reference):
        row = {"instruction": "Input", "output": "Output"}
        settings = plan("python")
        for trial in ('[{"message":{},"message":{}}]', "null", "[false]", "[NaN]", "[{}]",
                      json.dumps([response()] * 7), json.dumps([response(), response()])):
            with self.subTest(trial=trial), self.assertRaises(ValueError):
                preview(settings, row, trial=trial)
        preview(settings, row, trial=json.dumps([response("partial", finish="length")]))
        self.assertEqual("length", sandbox_score.call_args.args[2][0]["finishReason"])
        self.assertEqual(1, len(sandbox_score.call_args.args[2]))

    def test_policy_validation_rejects_missing_placeholders_and_non_literal_templates(self):
        for template in ("No input", "{{input}}{{input}}", "{{input}} {{other}}", "{% command %}{{input}}"):
            with self.subTest(template=template), self.assertRaises(ValueError):
                validate(plan("exact", renderer={"template": template}))
        with self.assertRaises(ValueError):
            validate(plan("exact", renderer={"rules": {"run": "untrusted"}}))
        with self.assertRaises(ValueError):
            validate(plan("calls", [tool("same"), tool("same")]))
        with self.assertRaises(ValueError):
            validate(plan("python", judge={"toolName": "selector"}))
        with self.assertRaises(ValueError):
            validate(plan("exact", judge={"extraSetting": False}))

    def test_capture_keeps_all_six_turns_and_full_long_replies(self):
        settings = plan("calls", [tool("find_color")])
        row = native("Find the color.", [call("find_color", {"color": "blue"})])
        complete = Mock(return_value=response(calls=[call("find_color", {"color": "blue"})]))
        result = evaluate(settings, row, complete)
        self.assertEqual((6, 1, 5, False), (complete.call_count, result["hit"], result["duplicate"], result["completed"]))
        huge = {"instruction": "Answer", "output": "answer"}
        result = evaluate(plan("exact"), huge, lambda *_: response("z" * 16_000))
        self.assertFalse(result["observation"]["truncated"])
        self.assertEqual("z" * 16_000, result["observation"]["turns"][0]["response"]["content"])
