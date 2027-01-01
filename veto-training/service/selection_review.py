"""Apply local, versioned judge decisions to immutable evaluation evidence."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import eval_engine
from atomic import replace_with_retry
from selection_report import archived_input, load_report, selection_report, verified_targets


MAX_HISTORY_BYTES = 2_000_000
DEFAULT_REVIEW = {"revision": 0, "disposition": "auto", "note": "", "updatedAt": None}


def update_fields(payload, current):
    revision, note = payload.get("revision"), payload.get("note")
    if type(revision) is not int or revision != current["revision"]:
        raise ValueError("此处的判定已更新，请重新加载后再保存。")
    if not isinstance(note, str) or len(note) > 500 or "\0" in note:
        raise ValueError("备注最多 500 个字符。")
    note.encode("utf-8")
    return {"revision": revision + 1, "note": note, "updatedAt": datetime.now(timezone.utc).isoformat()}


def review_for(row, judge, decision):
    result = eval_engine.verdict(row, judge)
    if judge["kind"] == "archive" and "archivedPassed" in row:
        result["automaticPassed"] = row["archivedPassed"]
        if result["matched"] and not result["automaticPassed"] and not result["unmet"]:
            result["unmet"].append("historical")
    disposition = decision["disposition"]
    passed = result["automaticPassed"] if disposition == "auto" else disposition == "pass"
    return dict(decision, **result, passed=passed)


def latest_review(history, report_id, row):
    versions = history["reviews"].get(report_id, {}).get(str(row), ())
    return versions[-1] if versions else DEFAULT_REVIEW


def report_judge(report, history):
    if "plan" in report:
        return dict(report["plan"]["judge"], revision=report["plan"]["revision"])
    if not history["judge"]:
        return dict(kind="archive", revision=0, requireCompletion=False)
    frozen = history["judge"][-1]
    outcomes = frozen.get("automaticPassed")
    if (frozen.get("reportId") != report["reportId"] or not isinstance(outcomes, list)
            or len(outcomes) != len(report["cases"]) or any(type(x) is not bool for x in outcomes)
            or type(frozen.get("requireCompletion")) is not bool or type(frozen.get("revision")) is not int):
        raise ValueError("历史判定与报告不一致，请检查归档记录。")
    for case, passed in zip(report["cases"], outcomes, strict=True):
        case["archivedPassed"] = passed
    return dict(kind="archive", revision=frozen["revision"], requireCompletion=frozen["requireCompletion"])


def checked_row(report, report_id, row):
    if (not isinstance(report_id, str) or not re.fullmatch(r"[a-f0-9]{64}", report_id)
            or report["status"] != "completed" or report_id != report["reportId"]):
        raise ValueError("评测报告已变化，请刷新后重试。")
    if type(row) is not int or not 1 <= row <= len(report["cases"]):
        raise ValueError("评测行号超出范围。")
    return report["cases"][row - 1]


class SelectionReview:
    """The manager lock serializes reads and writes with report publication."""

    def __init__(self, root, state_dir, reserve, temporary_case=None):
        self.summaries = {}
        self.temporary_case = temporary_case
        self.root = root
        self.path = state_dir / "selection-review.json"
        self.reserve = reserve

    def history(self):
        try:
            if self.path.resolve() != self.path:
                raise ValueError("Unexpected judge history path")
            with self.path.open("rb") as stream:
                data = stream.read(MAX_HISTORY_BYTES + 1)
            if len(data) > MAX_HISTORY_BYTES:
                raise ValueError("Judge history exceeds its size limit")
            contents = json.loads(data)
            if (contents["version"] != 1 or not isinstance(contents["judge"], list)
                    or not isinstance(contents["reviews"], dict)):
                raise ValueError("Invalid judge history")
            return contents
        except FileNotFoundError:
            return {"version": 1, "judge": [], "reviews": {}}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            raise ValueError("无法读取评测判定记录。") from None

    def save(self, history):
        data = json.dumps(history, ensure_ascii=False, separators=(",", ":")).encode()
        if len(data) > MAX_HISTORY_BYTES:
            raise ValueError("评测判定记录已达到容量上限。")
        self.reserve(state_bytes=len(data))
        if self.path.resolve() != self.path:
            raise ValueError("评测判定目录不可用。")
        stream = NamedTemporaryFile(prefix=".selection-review-", dir=self.path.parent, delete=False)
        pending = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            replace_with_retry(pending, self.path)
        finally:
            pending.unlink(missing_ok=True)

    def report(self, report_id=None):
        report = selection_report(self.root, report_id=report_id)
        if report["status"] != "completed":
            return report
        history = self.history()
        judge = report_judge(report, history)
        for number, row in enumerate(report["cases"], 1):
            decision = latest_review(history, report["reportId"], number)
            verdict = review_for(row, judge, decision)
            row.pop("archivedPassed", None)
            row.update({key: verdict[key] for key in ("matched", "unmet", "automaticPassed", "passed")})
        if "plan" not in report:
            report["archiveRules"] = {key: judge[key] for key in ("kind", "requireCompletion")}
        return dict(report, judgeRevision=judge["revision"])

    def case(self, report_id, row):
        report, observation = load_report(self.root, row_number=row, report_id=report_id)
        counts = checked_row(report, report_id, row)
        history = self.history()
        judge = report_judge(report, history)
        decision = latest_review(history, report_id, row)
        if "plan" not in report:
            retention = "archive"
            inputs = archived_input(self.root, report, row)
            inputs["targetsReconstructed"] = inputs["targetMessages"] is not None
        else:
            if report["plan"]["saveDetails"]:
                retention = "saved"
            else:
                if self.temporary_case:
                    observation = self.temporary_case(report_id, row)
                retention = "temporary" if observation else "expired"
            inputs = {key: observation[key] if observation else None
                      for key in ("source", "messages", "tools", "expectedValues", "requestOptions")}
            inputs["targetMessages"] = observation.get("targetMessages") if observation else None
            if retention == "saved" and observation and inputs["targetMessages"] is None:
                inputs["targetMessages"] = verified_targets(self.root, report, row, observation)
                inputs["targetsReconstructed"] = inputs["targetMessages"] is not None
            if observation:
                inputs.update({key: observation[key] for key in ("referenceCalls", "referenceError") if key in observation})
        if observation is None:
            status = "no-calls" if counts["calls"] == 0 else "not-recorded"
            actual = {"status": "expired" if retention == "expired" else status, "turns": [], "truncated": False}
        else:
            status = "recorded" if observation["turns"] else "not-recorded"
            actual = dict(status=status, turns=observation["turns"], truncated=observation["truncated"])
            actual.update({key: observation[key] for key in ("reason", "items") if key in observation})
        return {"reportId": report_id, "row": row, **inputs, "retention": retention, "actual": actual,
                "judgeRevision": judge["revision"], "review": review_for(counts, judge, decision)}

    def save_review(self, payload):
        report_id, row = payload.get("reportId"), payload.get("row")
        report = selection_report(self.root, report_id=report_id)
        counts = checked_row(report, report_id, row)
        disposition = payload.get("disposition")
        if disposition not in ("auto", "pass", "fail"):
            raise ValueError("请选择复核结果。")
        history = self.history()
        judge = report_judge(report, history)
        previous = latest_review(history, report_id, row)
        decision = dict(update_fields(payload, previous), disposition=disposition, judgeRevision=judge["revision"])
        history["reviews"].setdefault(report_id, {}).setdefault(str(row), []).append(decision)
        self.save(history)
        return review_for(counts, judge, decision)
