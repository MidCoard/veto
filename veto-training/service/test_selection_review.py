import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from selection_report import digest, selection_report, verified_targets
from selection_review import SelectionReview, review_for
from test_eval_engine import plan, tool


def case(expected, **changes):
    return dict(dict(expected=expected, calls=0, hit=0, equivalent=0, extra=0, duplicate=0,
                     invalid=0, rangeErrors=0, boundaryErrors=0, completed=True), **changes)


def labelled_source(identity, source, values):
    tool = "test_plugin__import_credential"
    return {"id": identity, "tools": [{"function": {"name": tool}}], "messages": [
        {"role": "system", "content": "synthetic context"}, {"role": "user", "content": source},
        {"role": "assistant", "tool_calls": [{"function": {"name": tool, "arguments": {"value": value}}}
                                            for value in values]},
    ]}


class SelectionReviewTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=os.environ.get("VETO_TEST_TMP"))
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / "work/training-evaluations/original.json"
        self.path.parent.mkdir(parents=True)
        self.data = self.root / "samples/approved.jsonl"
        self.data.parent.mkdir(parents=True)
        rows = [labelled_source("renamed-negative", "clean", []),
                labelled_source("renamed-positive", "login=synthetic\r\nuser=test", ["synthetic", "synthetic"])]
        data = "".join(json.dumps(row) + "\n" for row in rows).encode()
        self.data.write_bytes(data)
        self.data_hash = digest(data)
        (self.root / "config").mkdir()
        config = dict(archive=dict(file=self.path.name, judge="sample-v1", dataset="example"),
                      datasets=[dict(id="example", path="samples/approved.jsonl", rows=2, revision=1, split="test",
                                     sha256=self.data_hash)])
        (self.root / "config/evaluation-catalog.json").write_text(json.dumps(config), encoding="utf8")
        self.reservations = []
        self.review = SelectionReview(self.root, self.root, lambda **limits: self.reservations.append(limits))
        self.original = self.write_report([case(0), case(1, calls=1, hit=1, equivalent=1, completed=False)])
        self.report_id = digest(self.original)

    def write_report(self, cases, **changes):
        report = dict(judge="sample-v1", model="test.gguf", modelSha256="0" * 64,
                      datasetSha256=self.data_hash, rows=len(cases), cases=cases)
        report.update(changes)
        data = json.dumps(report).encode()
        self.path.write_bytes(data)
        return data

    def test_archived_input_requires_verified_settings_without_running_scripts(self):
        path = self.root / "config/evaluation-catalog.json"
        config = json.loads(path.read_bytes())
        settings = plan("calls", [tool("locate")], renderer={"numberLines": True})
        archived_input = {key: settings[key] for key in ("renderer", "tools")}
        encoded = json.dumps(list(archived_input.values()), ensure_ascii=False,
                             sort_keys=True, separators=(",", ":")).encode()
        config["archive"].update(renderer="exact-request", input=archived_input, inputSha256=digest(encoded))
        report = self.write_report([case(0), case(1)], renderer="exact-request")
        path.write_text(json.dumps(config), encoding="utf8")
        result = self.review.case(digest(report), 2)
        self.assertEqual("locate", result["tools"][0]["function"]["name"])
        self.assertNotIn("referenceCalls", result)
        self.assertTrue(result["reconstructed"])
        archived_input["tools"]["definitions"][0]["function"]["description"] = "Changed"
        path.write_text(json.dumps(config), encoding="utf8")
        changed = self.review.case(digest(report), 2)
        self.assertNotIn("referenceCalls", changed)
        self.assertFalse(changed["reconstructed"])
        self.assertIsNone(changed["messages"])
        self.assertIsNone(changed["tools"])
        self.assertEqual(result["targetMessages"], changed["targetMessages"])

    def test_historical_reference_recovery_uses_the_actual_request_not_current_tool_names(self):
        from eval_engine import render_input
        row = json.loads(self.data.read_bytes().splitlines()[1])
        settings = dict(plan("calls", [tool("renamed")]), dataset="example", datasetRevision=1, split="test")
        report = dict(plan=settings, datasetSha256=self.data_hash, historicalJudge={"kind": "frozen"})
        request = render_input(settings, row)
        self.assertEqual(row["messages"][2:], verified_targets(self.root, report, 2, request))
        self.assertIsNone(verified_targets(self.root, report, 2, dict(request, tools=[])))

    def test_original_targets_survive_without_inventing_historical_comparison_values(self):
        negative = self.review.case(self.report_id, 1)
        self.assertEqual(("clean", None, "no-calls", []),
                         (negative["source"], negative["expectedValues"], negative["actual"]["status"],
                          negative["actual"]["turns"]))
        positive = self.review.case(self.report_id, 2)
        self.assertEqual(("login=synthetic\r\nuser=test", None, "not-recorded"),
                         (positive["source"], positive["expectedValues"], positive["actual"]["status"]))
        self.assertEqual(2, len(positive["targetMessages"][0]["tool_calls"]))
        self.assertNotIn("synthetic", json.dumps(self.review.report()))
        self.data.write_bytes(self.data.read_bytes().replace(b"user=test", b"user=changed"))
        changed = self.review.case(self.report_id, 2)
        self.assertIsNone(changed["source"])
        self.assertIsNone(changed["expectedValues"])
        self.assertIsNone(changed["targetMessages"])
        self.assertEqual("not-recorded", changed["actual"]["status"])

    def test_match_gate_and_manual_outcome_are_independent_for_each_comparator(self):
        for kind in ("exact", "contains", "json", "calls"):
            rule = plan(kind, judge={"requireCompletion": True})["judge"]
            counts = case(1, hit=1, calls=1, completed=False)
            decision = review_for(counts, rule, {"disposition": "pass"})
            self.assertTrue(decision["matched"])
            self.assertFalse(decision["automaticPassed"])
            self.assertTrue(decision["passed"])
            self.assertEqual(["completion"], decision["unmet"])
            rule.update(requireCompletion=False)
            decision = review_for(counts, rule, {"disposition": "fail"})
            self.assertTrue(decision["automaticPassed"])
            self.assertFalse(decision["passed"])
            self.assertFalse(review_for(dict(counts, hit=0, equivalent=0), rule, {"disposition": "auto"})["matched"])

    def test_review_preserves_frozen_decision_and_persists_manual_history(self):
        self.assertEqual([True, True], [line["passed"] for line in self.review.report()["cases"]])
        frozen = {"revision": 1, "reportId": self.report_id, "automaticPassed": [True, False], "requireCompletion": True, "note": "strict"}
        self.review.path.write_text(json.dumps({"version": 1, "judge": [frozen], "reviews": {}}), encoding="utf8")
        self.assertEqual(1, self.review.report()["judgeRevision"])
        self.assertFalse(self.review.case(self.report_id, 2)["review"]["automaticPassed"])
        row_action = {"reportId": self.report_id, "row": 2, "revision": 0, "note": "equivalent",
                      "disposition": "pass"}
        decision = self.review.save_review(row_action)
        self.assertEqual((1, False, True), (decision["revision"], decision["automaticPassed"], decision["passed"]))
        restarted = SelectionReview(self.root, self.root, lambda **limits: self.reservations.append(limits))
        self.assertEqual(decision, restarted.case(self.report_id, 2)["review"])
        aggregate = restarted.report()
        self.assertEqual("archive", aggregate["archiveRules"]["kind"])
        self.assertTrue(aggregate["cases"][1]["passed"])
        for key in ("matched", "unmet", "automaticPassed", "passed"):
            self.assertEqual(decision[key], aggregate["cases"][1][key])
        with self.assertRaisesRegex(ValueError, "已更新"):
            restarted.save_review(row_action)
        restored = restarted.save_review(dict(row_action, revision=1, disposition="auto", note=""))
        self.assertEqual((2, "auto", False), (restored["revision"], restored["disposition"], restored["passed"]))
        versions = restarted.history()["reviews"][self.report_id]["2"]
        self.assertEqual(["pass", "auto"], [entry["disposition"] for entry in versions])
        self.assertEqual(2, len(self.reservations))
        self.assertEqual(self.original, self.path.read_bytes())
        self.assertEqual(1, restarted.report()["cases"][1]["hit"])

    def test_frozen_decision_is_read_only_and_does_not_change_raw_hits(self):
        original = self.write_report([case(0, completed=False), case(1, calls=1, hit=1, equivalent=1)])
        history = {"version": 1, "judge": [dict(revision=1, reportId=digest(original), automaticPassed=[True, False],
                                                requireCompletion=False)], "reviews": {}}
        self.review.path.write_text(json.dumps(history), encoding="utf8")
        report = self.review.report()
        self.assertEqual([True, False], [item["passed"] for item in report["cases"]])
        self.assertEqual(["historical"], self.review.case(digest(original), 2)["review"]["unmet"])
        self.assertTrue(report["cases"][1]["matched"])
        self.assertEqual(history, self.review.history())
        incomplete = {"version": 1, "judge": [dict(history["judge"][0], automaticPassed=[True])], "reviews": {}}
        self.review.path.write_text(json.dumps(incomplete), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "历史判定"):
            self.review.report()
        self.review.path.write_text(json.dumps(history), encoding="utf8")
        self.write_report([case(0), case(1, calls=1, hit=1)])
        with self.assertRaisesRegex(ValueError, "历史判定"):
            self.review.report()

    def test_recorded_wrong_choice_stays_only_in_the_exact_case(self):
        wrong_call = dict(name="import_credential", arguments='{"startLine":1,"endLine":1}',
                          value="unexpected", error=None, outcome="extra")
        observed = dict(turns=[dict(finishReason="tool_calls", content=None, calls=[wrong_call]),
                               dict(finishReason="stop", content="", calls=[])], truncated=False)
        empty = dict(turns=[dict(finishReason="stop", content="", calls=[])], truncated=False)
        data = self.write_report([case(0, observation=empty), case(1, calls=1, extra=1, observation=observed)],
                                 evidenceVersion=1)
        updated_id = digest(data)
        result = self.review.report()
        self.assertNotIn("unexpected", json.dumps(result))
        self.assertNotIn("arguments", json.dumps(result))
        self.assertEqual("recorded", self.review.case(updated_id, 1)["actual"]["status"])
        self.assertEqual(dict(observed, status="recorded"), self.review.case(updated_id, 2)["actual"])
        self.assertFalse(result["cases"][1]["passed"])
        with self.assertRaisesRegex(ValueError, "报告已变化"):
            self.review.case(self.report_id, 2)
        with self.assertRaisesRegex(ValueError, "报告已变化"):
            self.review.save_review({"reportId": self.report_id, "row": 2})
        with self.assertRaisesRegex(ValueError, "超出范围"):
            self.review.case(updated_id, 3)
        self.assertEqual("completed", selection_report(self.root, validate_observations=True)["status"])
        self.write_report([case(0, observation=empty), case(1, calls=1, hit=1, observation=observed)],
                          evidenceVersion=1)
        self.assertEqual("invalid", selection_report(self.root, validate_observations=True)["status"])

    def test_unapproved_report_cannot_disclose_rows_or_labels(self):
        source = self.write_report([case(0), case(1)], datasetSha256="9" * 64)
        result = self.review.case(digest(source), 2)
        self.assertIsNone(result["source"])
        self.assertIsNone(result["expectedValues"])
        self.assertEqual({"status": "no-calls", "turns": [], "truncated": False}, result["actual"])
        self.write_report([case(0), case(1)], datasetSha256="9" * 64, evidenceVersion=1)
        self.assertEqual("invalid", selection_report(self.root)["status"])
