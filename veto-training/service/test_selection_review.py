import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from report_pages import report_menu, report_page
from selection_report import digest, selection_report, verified_targets
from selection_review import SelectionReview
from store import database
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
        data = json.dumps(report, ensure_ascii=False).encode()
        self.path.write_bytes(data)
        return data

    def save_modern_report(self, settings, cases, **changes):
        configured = dict(settings, id="demo", revision=1, name="Fixture", dataset="example",
                          datasetRevision=1, split="test", saveDetails=False)
        rows = [dict(item, checkErrors=0) for item in cases]
        report = dict(judge="evaluation-v4", model="same.gguf", modelSha256="a" * 64, datasetSha256=self.data_hash,
                      runId="1" * 32, plan=configured, rows=len(rows), cases=rows)
        data = json.dumps(dict(report, **changes)).encode()
        identity = digest(data)
        (self.path.parent / f"evaluation-{identity}.json").write_bytes(data)
        return identity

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
        self.assertNotIn("synthetic", json.dumps(report_page(self.review)))
        self.data.write_bytes(self.data.read_bytes().replace(b"user=test", b"user=changed"))
        changed = self.review.case(self.report_id, 2)
        self.assertIsNone(changed["source"])
        self.assertIsNone(changed["expectedValues"])
        self.assertIsNone(changed["targetMessages"])
        self.assertEqual("not-recorded", changed["actual"]["status"])

    def test_match_gate_and_manual_outcome_are_independent_for_each_comparator(self):
        for kind in ("exact", "contains", "json", "calls"):
            counts = case(1, hit=1, calls=1, completed=False)
            definitions = [tool("locate")] if kind == "calls" else None
            report_id = self.save_modern_report(plan(kind, definitions, judge={"requireCompletion": True}), [counts])
            decision = self.review.save_review(dict(reportId=report_id, row=1, revision=0, note="", disposition="pass"))
            self.assertTrue(decision["matched"])
            self.assertFalse(decision["automaticPassed"])
            self.assertTrue(decision["passed"])
            self.assertEqual(["completion"], decision["unmet"])
            report_id = self.save_modern_report(plan(kind, definitions, judge={"requireCompletion": False}),
                                                [counts, dict(counts, hit=0, extra=1)])
            decision = self.review.save_review(dict(reportId=report_id, row=1, revision=0, note="", disposition="fail"))
            self.assertTrue(decision["automaticPassed"])
            self.assertFalse(decision["passed"])
            self.assertFalse(self.review.case(report_id, 2)["review"]["matched"])

    def test_review_preserves_frozen_decision_and_persists_manual_history(self):
        self.assertEqual([True, True], [line["passed"] for line in report_page(self.review)["cases"]])
        frozen = {"revision": 1, "reportId": self.report_id, "automaticPassed": [True, False], "requireCompletion": True, "note": "strict"}
        self.review.path.write_text(json.dumps({"version": 1, "judge": [frozen], "reviews": {}}), encoding="utf8")
        self.assertEqual(1, report_page(self.review)["judgeRevision"])
        self.assertFalse(self.review.case(self.report_id, 2)["review"]["automaticPassed"])
        row_action = {"reportId": self.report_id, "row": 2, "revision": 0, "note": "equivalent",
                      "disposition": "pass"}
        decision = self.review.save_review(row_action)
        self.assertEqual((1, False, True), (decision["revision"], decision["automaticPassed"], decision["passed"]))
        restarted = SelectionReview(self.root, self.root, lambda **limits: self.reservations.append(limits))
        self.assertEqual(decision, restarted.case(self.report_id, 2)["review"])
        aggregate = report_page(restarted)
        self.assertEqual("archive", aggregate["archiveRules"]["kind"])
        self.assertTrue(aggregate["cases"][1]["passed"])
        for key in ("matched", "unmet", "automaticPassed", "passed"):
            self.assertEqual(decision[key], aggregate["cases"][1][key])
        with self.assertRaisesRegex(ValueError, "已更新"):
            restarted.save_review(row_action)
        restored = restarted.save_review(dict(row_action, revision=1, disposition="auto", note=""))
        self.assertEqual((2, "auto", False), (restored["revision"], restored["disposition"], restored["passed"]))
        with database(self.root).transaction() as db:
            versions = db.execute("""
                SELECT disposition FROM report_reviews WHERE report_id = %s AND number = 2 ORDER BY revision
            """, (self.report_id,)).fetchall()
        self.assertEqual(["pass", "auto"], [entry["disposition"] for entry in versions])
        self.assertEqual(2, len(self.reservations))
        self.assertEqual(self.original, self.path.read_bytes())
        self.assertEqual(1, report_page(restarted)["cases"][1]["hit"])

    def test_frozen_decision_is_read_only_and_does_not_change_raw_hits(self):
        original = self.write_report([case(0, completed=False), case(1, calls=1, hit=1, equivalent=1)])
        history = {"version": 1, "judge": [dict(revision=1, reportId=digest(original), automaticPassed=[True, False],
                                                requireCompletion=False)], "reviews": {}}
        self.review.path.write_text(json.dumps(history), encoding="utf8")
        report = report_page(self.review)
        self.assertEqual([True, False], [item["passed"] for item in report["cases"]])
        self.assertEqual(["historical"], self.review.case(digest(original), 2)["review"]["unmet"])
        self.assertTrue(report["cases"][1]["matched"])
        self.assertEqual(history, json.loads(self.review.path.read_bytes()))
        incomplete = {"version": 1, "judge": [dict(history["judge"][0], automaticPassed=[True])], "reviews": {}}
        self.review.path.write_text(json.dumps(incomplete), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "历史判定"):
            report_page(self.review)
        self.review.path.write_text(json.dumps(history), encoding="utf8")
        self.write_report([case(0), case(1, calls=1, hit=1)])
        with self.assertRaisesRegex(ValueError, "历史判定"):
            report_page(self.review)

    def test_recorded_wrong_choice_stays_only_in_the_exact_case(self):
        wrong_call = dict(name="import_credential", arguments='{"startLine":1,"endLine":1}',
                          value="unexpected 选择", error=None, outcome="extra")
        observed = dict(turns=[dict(finishReason="tool_calls", content=None, calls=[wrong_call]),
                               dict(finishReason="stop", content="", calls=[])], truncated=False)
        empty = dict(turns=[dict(finishReason="stop", content="", calls=[])], truncated=False)
        data = self.write_report([case(0, observation=empty), case(1, calls=1, extra=1, observation=observed)],
                                 evidenceVersion=1)
        updated_id = digest(data)
        result = report_page(self.review)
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

    def test_sparse_filters_cross_block_boundaries_and_update_only_the_reviewed_block(self):
        failures = [1, 511, 512, 513, 1538, 1540]
        report_id = digest(self.write_report([case(int(i in failures)) for i in range(1, 1541)]))
        args = dict(report_id=report_id, filter_name="failed", size=4)
        first = report_page(self.review, **args)
        self.assertEqual(failures[:4], [row["number"] for row in first["cases"]])
        with patch("report_blocks.build_blocks", side_effect=AssertionError("rebuilt on read")):
            last = report_page(self.review, page=2, **args)
            self.assertEqual(failures[4:], [row["number"] for row in last["cases"]])
        self.review.save_review(dict(reportId=report_id, row=512, revision=0, note="", disposition="pass"))
        revised = report_page(self.review, **args)
        self.assertEqual([1, 511, 513, 1538], [row["number"] for row in revised["cases"]])
        self.assertEqual((5, 6, 1), (revised["total"], revised["filters"]["missed"], revised["summary"]["overridden"]))
        self.review.save_review(dict(reportId=report_id, row=512, revision=1, note="", disposition="auto"))
        self.assertEqual(first["cases"], report_page(self.review, **args)["cases"])

    def test_report_pages_keep_global_scores_and_refetch_after_review(self):
        rows = [case(0)] * 12 + [case(1), case(2, calls=3, hit=2, extra=1)]
        report_id = digest(self.write_report(rows))
        default = report_page(self.review)
        self.assertEqual((14, 14, 1, 10), (default["rows"], default["total"], default["page"], default["size"]))
        self.assertEqual(list(range(1, 11)), [row["number"] for row in default["cases"]])
        self.assertEqual((12, 2, 3, 3), tuple(default["summary"][field] for field in ("matched", "hit", "calls", "expected")))

        args = dict(report_id=report_id, filter_name="failed", size=1, page=50)
        last = report_page(self.review, **args)
        self.assertEqual((2, 2, 14), (last["page"], last["total"], last["cases"][0]["number"]))
        self.assertEqual(default["summary"], last["summary"])
        self.assertEqual(default["filters"], last["filters"])
        exact = report_page(self.review, **args, row_text=" 0012 ")
        self.assertEqual((1, 1, 12), (exact["page"], exact["total"], exact["cases"][0]["number"]))
        for value in ("1x", "0", "15", "４", "9" * 5000):
            with self.subTest(value=value[:12]):
                self.assertEqual([], report_page(self.review, **args, row_text=value)["cases"])

        self.review.save_review(dict(reportId=report_id, row=14, revision=0, note="test", disposition="pass"))
        updated = report_page(self.review, **args)
        self.assertEqual((1, 1, 13), (updated["page"], updated["total"], updated["cases"][0]["number"]))
        self.assertEqual(1, updated["summary"]["overridden"])
        self.assertEqual(1, updated["filters"]["failed"])
        self.assertEqual(default["summary"]["matched"], updated["summary"]["matched"])
        self.assertTrue(self.review.case(report_id, 14)["review"]["passed"])

    def test_menu_selection_and_exact_case_keep_verified_source_identity(self):
        identifiers = [self.save_modern_report(plan("exact"), [case(1, calls=1, hit=1)],
                                               model=f"Straße_{index}.gguf") for index in range(8)]
        for index, identity in enumerate(identifiers):
            path = self.path.parent / f"evaluation-{identity}.json"
            os.utime(path, (100 + index, 100 + index))
        first = report_menu(self.root, {})
        second = report_menu(self.root, dict(page=2, cursor=first["cursor"]))
        self.assertEqual(report_menu(self.root, dict(page=2)), second)
        self.assertEqual(first, report_menu(self.root, dict(cursor=second["cursor"])))
        selected = identifiers[0]
        menu = report_menu(self.root, {"q": "STRASSE_7", "selected": selected, "page": 50})
        self.assertEqual((9, 1, 1, 2), (menu["count"], menu["total"], menu["page"], menu["selectedPage"]))
        self.assertEqual((identifiers[-1], selected), (menu["items"][0]["reportId"], menu["selected"]["reportId"]))
        self.assertEqual(0, report_menu(self.root, {"q": "STRASSE%"})["total"])
        restarted = SelectionReview(self.root, self.root, lambda **kwargs: None)
        with patch("report_store.selection_report", side_effect=AssertionError("Report reparsed")):
            self.assertEqual(menu, report_menu(self.root, {"q": "STRASSE_7", "selected": selected, "page": 50}))
            self.assertEqual(1, report_page(restarted, report_id=selected)["cases"][0]["number"])
            self.assertTrue(restarted.case(selected, 1)["review"]["passed"])
        file = self.path.parent / f"evaluation-{selected}.json"
        original = file.read_bytes()
        file.write_bytes(original.replace(b"Stra", b"TEST"))
        self.assertEqual("invalid", report_page(restarted, report_id=selected)["status"])
        self.assertIsNone(report_menu(self.root, {"selected": selected})["selected"])
        file.write_bytes(original)
        self.assertEqual("completed", report_page(restarted, report_id=selected)["status"])

    def test_imported_review_revisions_stay_in_postgresql_after_restart(self):
        decision = dict(revision=1, disposition="pass", note="old decision", updatedAt="archived", judgeRevision=0)
        history = {"version": 1, "judge": [], "reviews": {self.report_id: {"2": [decision]}}}
        self.review.path.write_text(json.dumps(history), encoding="utf8")
        self.assertEqual("old decision", self.review.case(self.report_id, 2)["review"]["note"])
        changed = self.review.save_review(dict(reportId=self.report_id, row=2, revision=1, note="new", disposition="fail"))
        self.assertFalse(changed["passed"])
        restarted = SelectionReview(self.root, self.root, lambda **kwargs: None)
        self.assertEqual(changed, restarted.case(self.report_id, 2)["review"])
        self.assertEqual(history, json.loads(self.review.path.read_bytes()))

    def test_comparison_uses_report_identity_and_effective_settings_across_pages(self):
        save = self.save_modern_report
        good, bad = case(1, calls=1, hit=1), case(1, calls=1, extra=1)
        old = [bad, good, good, bad, good, bad, good, bad, good, bad, good, bad]
        new = [good, bad, *old[2:-1], good]
        settings = plan("exact")
        other_name = dict(settings, judge=dict(settings["judge"], ordered=True, receiptPrefix="unused_"))
        baseline = save(settings, old)
        current = save(other_name, new, model="renamed.gguf")
        changed = report_page(self.review, report_id=current, baseline_id=baseline, filter_name="gained", size=1, page=2)
        self.assertEqual((2, 1), (changed["filters"]["gained"], changed["filters"]["lost"]))
        self.assertEqual([12], [row["number"] for row in changed["cases"]])
        self.assertEqual(6, changed["comparison"]["summary"]["matched"])
        self.assertEqual(7, changed["summary"]["matched"])
        self.assertNotIn("missed", changed["filters"])

        incompatible = (
            (save(settings, new, datasetSha256="b" * 64), "测试数据或标注不同"),
            (save(plan("exact", renderer={"numberLines": True}), new), "输入格式不同"),
            (save(plan("exact", [tool("read")]), new), "工具定义不同"),
            (save(plan("exact", judge={"trim": True}), new), "判题规则不同"),
            (self.report_id, "历史报告缺少评测方案"),
            ("e" * 64, "无法读取基准报告"),
        )
        for identity, issue in incompatible:
            with self.subTest(issue=issue):
                result = report_page(self.review, report_id=current, baseline_id=identity)
                self.assertEqual("completed", result["status"])
                self.assertIn(issue, result["comparison"]["issue"])
                self.assertNotIn("gained", result["filters"])
                self.assertNotIn("summary", result["comparison"])

        python_rows = [dict(item, pythonMatched=True, compared=True) for item in old]
        original = plan("python")
        base_id = save(original, python_rows)
        for suffix in ("", "\n"):
            changed = plan("python", judge={"source": original["judge"]["source"] + suffix})
            renamed = save(changed, python_rows, model="second.gguf")
            result = report_page(self.review, report_id=renamed, baseline_id=base_id)
            self.assertEqual("判题规则不同，无法对比。" if suffix else "", result["comparison"]["issue"])

        tools = [tool("read")]
        first = save(plan("exact", tools, judge={"receiptPrefix": "first_"}), old)
        second = save(plan("exact", tools, judge={"receiptPrefix": "second_"}), new)
        self.assertIn("模拟回执前缀不同", report_page(self.review, report_id=second, baseline_id=first)["comparison"]["issue"])
