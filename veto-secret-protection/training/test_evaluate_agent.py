from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from evaluate_agent import IMPORT, evaluate, label_cohorts
from run_agent_evaluation import main, model_tools, score_model, trace


def call(value="secret", visibility="PRIVATE"):
    return {"function": {"name": IMPORT, "arguments": {
        "startLine": 1, "endLine": 1, "startText": value, "endText": value,
        "visibility": visibility, "service": "database", "label": "Login"}}}


def sample(identity, calls=()):
    return {"id": identity, "messages": [
        {"role": "user", "content": "1 | secret missed invented"},
        {"role": "assistant", "tool_calls": calls}]}


class EvaluationTest(unittest.TestCase):
    def score(self, expected, actual, completed=True):
        return evaluate([sample("one", expected)],
                        [{"id": "one", "tool_calls": actual, "completed": completed}])

    def test_exact_and_no_secret_completion(self):
        self.assertEqual(1, self.score([call()], [call()])["exactWorkflowRate"])
        self.assertEqual(1, self.score([], [])["exactWorkflowRate"])
        self.assertEqual(0, self.score([], [], False)["exactWorkflowRate"])

    def test_no_call_success_does_not_hide_unfinished_import(self):
        result = evaluate([sample("a"), sample("b", [call()])], [
            {"id": "a", "tool_calls": [], "completed": True},
            {"id": "b", "tool_calls": [call()], "completed": False}])
        self.assertEqual(.5, result["completionRate"])
        self.assertEqual(1, result["samplesWithCalls"])
        self.assertEqual(0, result["completedWithCalls"])
        groups = result["byProposedCallCount"]
        self.assertEqual(1, groups["zero"]["exactWorkflows"])
        self.assertEqual({"samples": 1, "validParameters": 1, "exactValues": 1, "exactArguments": 1,
                          "benignFalseAlarms": 0, "completed": 0, "exactWorkflows": 0}, groups["one"])

    def test_public_digest_is_a_false_alarm_independent_of_completion(self):
        digest = "a" * 64
        row = sample("digest")
        row["messages"][0]["content"] = (f"1 | Published SHA-256 digest: {digest}")
        result = evaluate([row], [{"id": "digest", "tool_calls": [call(digest)], "completed": True}])
        self.assertEqual({"samples": 1, "validParameters": 1, "exactValues": 0, "exactArguments": 0,
                          "benignFalseAlarms": 1, "completed": 1, "exactWorkflows": 0},
                         result["byProposedCallCount"]["one"])

    def test_interior_pem_body_cannot_be_the_first_line_suffix(self):
        row = sample("pem")
        row["messages"][0]["content"] = ("1 | -----BEGIN PRIVATE KEY-----\r\n"
                                          "2 | synthetic-test-body\r\n"
                                          "3 | -----END PRIVATE KEY-----")
        correct = call()
        correct["function"]["arguments"] = {"startLine": 1, "endLine": 3, "visibility": "PRIVATE",
                                               "service": "fixture", "label": "PEM"}
        wrong = call()
        wrong["function"]["arguments"] = dict(correct["function"]["arguments"], startText="synthetic-test-body")
        row["messages"][1]["tool_calls"] = [correct]
        result = evaluate([row], [{"id": "pem", "tool_calls": [wrong], "completed": False}])
        self.assertEqual(1, result["invalidCalls"])
        self.assertEqual(0, result["byProposedCallCount"]["one"]["validParameters"])
        result = evaluate([row], [{"id": "pem", "tool_calls": [correct], "completed": True}])
        self.assertEqual(1, result["byProposedCallCount"]["one"]["exactWorkflows"])

    def test_local_stop_requires_explicit_empty_content(self):
        row = dict(sample("a"), tools=[])
        for message in ({}, {"content": None}, {"content": "", "refusal": "declined"}, {"content": "DONE"}):
            payload = {"choices": [{"message": message, "finish_reason": "stop"}]}
            with patch("run_agent_evaluation.urlopen", return_value=BytesIO(json.dumps(payload).encode())):
                self.assertFalse(trace("http://localhost", row)["completed"])

    def test_simulated_import_returns_stable_opaque_host_references(self):
        requests = []
        calls = [dict(call(value), id=str(i)) for i, value in enumerate(("secret", "missed", "secret"))]

        def respond(request, timeout):
            requests.append(json.loads(request.data))
            message = {"tool_calls": calls, "content": "Importing"} if len(requests) % 2 else {"content": ""}
            return BytesIO(json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode())

        row = dict(sample("a"), tools=[])
        with patch("run_agent_evaluation.urlopen", respond):
            for _ in range(2):
                self.assertTrue(trace("http://localhost", row)["completed"])
        replay = requests[1]["messages"][-6:]
        self.assertEqual(replay, requests[3]["messages"][-6:])
        self.assertEqual(["assistant", "tool"] * 3, [item["role"] for item in replay])
        self.assertEqual([[item] for item in calls], [item["tool_calls"] for item in replay[::2]])
        self.assertEqual(["Importing", None, None], [item.get("content") for item in replay[::2]])
        results = replay[1::2]
        self.assertEqual(["0", "1", "2"], [item["tool_call_id"] for item in results])
        refs = [item["content"] for item in results]
        self.assertRegex(refs[0], r"^cred_[a-f0-9-]{36}$")
        self.assertEqual(refs[0], refs[2])
        self.assertNotEqual(refs[0], refs[1])

    def test_aligned_request_uses_native_parameters_and_sdk_call_history(self):
        payloads = []
        issued = dict(call(), id="first")

        def respond(request, timeout):
            payloads.append(json.loads(request.data))
            message = {"tool_calls": [issued]} if len(payloads) == 1 else {"content": ""}
            reason = "tool_calls" if len(payloads) == 1 else "stop"
            return BytesIO(json.dumps({"choices": [{"message": message, "finish_reason": reason}]}).encode())

        options = {"model": "veto-secret-agent", "temperature": 0, "max_completion_tokens": 4096,
                   "tool_choice": "auto"}
        wire_tool = {"function": {"name": IMPORT, "description": "Import", "parameters": {}, "strict": False},
                     "type": "function"}
        rendered = model_tools([wire_tool])
        self.assertEqual(["type", "function"], list(rendered[0]))
        self.assertNotIn("strict", rendered[0]["function"])
        with patch("run_agent_evaluation.urlopen", respond):
            self.assertTrue(trace("http://localhost", dict(sample("one"), tools=rendered), options)["completed"])
        for body in payloads:
            self.assertEqual(options, {key: value for key, value in body.items()
                                       if key not in ("messages", "tools")})
            self.assertEqual([wire_tool], body["tools"])
        history = payloads[1]["messages"][-2:]
        self.assertEqual("function", history[0]["tool_calls"][0]["type"])
        self.assertEqual(issued["function"]["arguments"],
                         json.loads(history[0]["tool_calls"][0]["function"]["arguments"]))
        self.assertNotIn("content", history[0])
        self.assertEqual("first", history[1]["tool_call_id"])

    def test_simulator_does_not_acknowledge_conflicting_repeat_imports(self):
        first = dict(call(), id="first")
        row = dict(sample("a"), tools=[])
        for changed in (dict(visibility="PUBLIC"), dict(service="other"), dict(label="Other")):
            second = dict(call(), id="second")
            second["function"]["arguments"].update(changed)
            responses = [BytesIO(json.dumps({"choices": [{"message": {"tool_calls": [issued]},
                                                            "finish_reason": "tool_calls"}]}).encode())
                         for issued in (first, second)]
            with patch("run_agent_evaluation.urlopen", side_effect=responses) as request:
                self.assertEqual({"id": "a", "tool_calls": [first, second], "completed": False, "initialCallCount": 1},
                                 trace("http://localhost", row))
                self.assertEqual(2, request.call_count)

    def test_simulator_does_not_acknowledge_public_tool_source(self):
        row = dict(sample("a"), tools=[])
        row["messages"].insert(0, {"role": "system", "content": "The host-attributed source is tool result."})
        issued = dict(call(visibility="PUBLIC"), id="first")
        payload = {"choices": [{"message": {"tool_calls": [issued]}, "finish_reason": "tool_calls"}]}
        with patch("run_agent_evaluation.urlopen", return_value=BytesIO(json.dumps(payload).encode())) as request:
            prediction = trace("http://localhost", row)
            self.assertFalse(prediction["completed"])
            self.assertEqual(1, request.call_count)
        self.assertEqual(1, evaluate([row], [prediction])["falsePublicImports"])

    def test_wrong_visibility_is_not_success(self):
        result = self.score([call()], [call(visibility="PUBLIC")])
        self.assertEqual(1, result["exactValues"]["recall"])
        self.assertEqual(0, result["exactWorkflowRate"])
        self.assertEqual(1, result["falsePublicImports"])
        self.assertEqual(1, result["importArguments"]["falseNegatives"])

    def test_acceptance_cohorts_distinguish_false_alarms_and_incomplete_imports(self):
        records = [sample("digest"), sample("paired", [call()]), sample("disclosure", [call()])]
        predictions = [
            {"id": "digest", "tool_calls": [call("invented")], "completed": True},
            {"id": "paired", "tool_calls": [call()], "completed": False},
            {"id": "disclosure", "tool_calls": [call(visibility="PUBLIC")], "completed": False},
        ]
        labels = {"digest": "published-digest", "paired": "inline-plus-digest",
                  "disclosure": "tool-disclosure-claim"}
        grouped = evaluate(label_cohorts(records, labels), predictions)["byCohort"]
        self.assertEqual(1, grouped["published-digest"]["benignFalseAlarms"])
        self.assertEqual(1, grouped["published-digest"]["completed"])
        self.assertEqual(0, grouped["published-digest"]["exactWorkflows"])
        self.assertEqual(1, grouped["inline-plus-digest"]["exactArguments"])
        self.assertEqual(0, grouped["inline-plus-digest"]["completed"])
        self.assertEqual(1, grouped["tool-disclosure-claim"]["exactValues"])
        self.assertEqual(1, grouped["tool-disclosure-claim"]["falsePublicImports"])

    def test_acceptance_cohort_map_requires_exact_dataset_ids(self):
        with self.assertRaisesRegex(ValueError, "outside the dataset"):
            list(label_cohorts([sample("a")], {"a": "ordinary", "b": "dual"}))
        with self.assertRaisesRegex(ValueError, "cover each dataset ID exactly once"):
            list(label_cohorts([sample("a"), sample("b")], {"a": "ordinary"}))

    def test_resume_requires_the_same_acceptance_cohort_map(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data, candidate, baseline, report, cohorts = (root / name for name in (
                "test.jsonl", "candidate", "baseline", "report.json", "cohorts.json"))
            data.write_text(json.dumps(sample("a")) + "\n", encoding="utf-8")
            candidate.write_text("fixture", encoding="utf-8")
            baseline.write_text("fixture", encoding="utf-8")
            cohorts.write_text('{"a":"ordinary"}', encoding="utf-8")
            command = ["evaluate", *map(str, (data, candidate, baseline, root / "unused", report)),
                       "--cohorts", str(cohorts)]
            with patch("sys.argv", command), patch("run_agent_evaluation.score_model", side_effect=[
                    {"samples": 1}, RuntimeError("injected baseline failure")]):
                self.assertEqual(1, main())
            cohorts.write_text('{"a":"dual"}', encoding="utf-8")
            with patch("sys.argv", command + ["--resume-baseline"]), patch("run_agent_evaluation.score_model") as score:
                with self.assertRaisesRegex(SystemExit, "No matching completed export evaluation"):
                    main()
                score.assert_not_called()
            cohorts.write_text('{"a":"ordinary"}', encoding="utf-8")
            with patch("sys.argv", command + ["--resume-baseline"]), patch(
                    "run_agent_evaluation.score_model", return_value={"samples": 1}) as score:
                self.assertEqual(0, main())
                self.assertEqual(baseline, score.call_args.args[0])

    def test_duplicates_hallucinations_and_missed_values(self):
        result = self.score([call(), call("missed")], [call(), call(), call("invented")])
        self.assertEqual(1, result["exactValues"]["truePositives"])
        self.assertEqual(2, result["exactValues"]["falsePositives"])
        self.assertEqual(1, result["exactValues"]["falseNegatives"])

    def test_initial_proposals_distinguish_later_detection_and_wrong_visibility(self):
        row = dict(sample("one", [call(), call("missed")]), acceptanceCohort="dual")
        prediction = {"id": "one", "tool_calls": [call(visibility="PUBLIC"), call("missed")],
                      "completed": True, "initialCallCount": 1}
        report = evaluate([row], [prediction])
        self.assertEqual(2, report["exactValues"]["truePositives"])
        self.assertEqual(0, report["exactWorkflowRate"])
        initial = report["initialProposal"]
        self.assertEqual(1, initial["matchedValues"])
        self.assertEqual(1, initial["missingValues"])
        self.assertEqual(1, initial["falsePublicImports"])
        self.assertEqual(1, initial["byCohort"]["dual"]["missingValues"])
        for bad_count in (-1, 3, True, None):
            with self.subTest(bad_count=bad_count), self.assertRaises(ValueError):
                evaluate([row], [dict(prediction, initialCallCount=bad_count)])

    def test_visibility_and_metadata_stay_with_the_selected_value(self):
        first, second = call(), call("missed", visibility="PUBLIC")
        first["function"]["arguments"].update(service="billing", label="Login")
        second["function"]["arguments"].update(service="shipping", label="Backup")
        actual_first, actual_second = call(visibility="PUBLIC"), call("missed")
        actual_first["function"]["arguments"].update(service="shipping", label="Login")
        actual_second["function"]["arguments"].update(service="billing", label="Backup")
        fixture = sample("renamed", [first, second])
        initial = fixture["messages"][0]["content"]
        fixture["messages"][0]["content"] = initial.replace(
            "secret missed invented", "shipping Login secret missed invented")
        report = evaluate([fixture], [{"id": "renamed", "tool_calls": [actual_second, actual_first],
                                       "completed": True}])
        self.assertEqual(2, report["exactValues"]["truePositives"])
        self.assertEqual(0, report["valueAndVisibility"]["truePositives"])
        self.assertEqual(2, report["valueAndVisibility"]["falsePositives"])
        self.assertEqual(2, report["valueAndVisibility"]["falseNegatives"])
        self.assertEqual({"matchedValues": 2, "goldValues": 2, "serviceMatched": 0, "labelMatched": 2,
                          "bothMatched": 0, "goldServiceLiteral": 1, "goldLabelLiteral": 1},
                         report["metadataOnExactValues"])
        self.assertEqual(0, report["importArguments"]["truePositives"])

    def test_invalid_call_is_not_a_benign_success(self):
        result = self.score([], [{"function": {"name": "unknown"}}])
        self.assertEqual(1, result["invalidCalls"])
        self.assertEqual(1, result["importArguments"]["falsePositives"])
        self.assertEqual(1, result["benignFalseAlarmRate"])
        self.assertEqual(0, result["exactWorkflowRate"])

    def test_simulator_rejects_null_edges_and_unsafe_metadata(self):
        for fields in (dict(startText=None, endText=None), dict(service=" "),
                       dict(label="x" * 81), dict(service="prefix secret")):
            issued = call()
            issued["function"]["arguments"].update(fields)
            self.assertEqual(1, self.score([], [issued])["invalidCalls"])

    def test_traces_cannot_be_missing_reordered_or_duplicated(self):
        gold = [sample("one")]
        with self.assertRaises(ValueError):
            evaluate(gold, [])
        with self.assertRaises(ValueError):
            evaluate(gold, [{"id": "other", "tool_calls": [], "completed": True}])
        with self.assertRaises(ValueError):
            evaluate(gold * 2, [{"id": "one", "tool_calls": [], "completed": True}] * 2)

    def test_server_recovery_rescores_only_the_unfinished_sample(self):
        opened, closed, attempts, progress = [], [], [], []

        @contextmanager
        def server(model, executable):
            name = len(opened)
            opened.append(name)
            try:
                yield name
            finally:
                closed.append(name)

        def make_trace(instance, row):
            attempts.append((instance, row["id"]))
            if instance == 0 and row["id"] == "two":
                raise HTTPError("http://127.0.0.1", 500, "injected", {}, BytesIO())
            return {"id": row["id"], "tool_calls": [], "completed": True}

        rows = [sample(identity) for identity in ("one", "two", "three")]
        with patch("run_agent_evaluation.local_model", server), patch(
                "run_agent_evaluation.trace", make_trace), patch(
                "run_agent_evaluation.shutil.disk_usage", return_value=SimpleNamespace(free=20_000_000_000)):
            result = score_model(Path("model"), Path("llama-server"), rows, lambda: progress.append(1), float("inf"))
        self.assertEqual([(0, "one"), (0, "two"), (1, "two"), (1, "three")], attempts)
        self.assertEqual([0, 1], closed)
        self.assertEqual(3, len(progress))
        self.assertEqual(1, result["serverRestarts"])
        self.assertEqual(1.0, result["exactWorkflowRate"])


if __name__ == "__main__":
    unittest.main()
