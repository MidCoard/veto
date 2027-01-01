"""Apply local, versioned judge decisions to immutable evaluation evidence."""

from datetime import datetime, timezone
import json

from report_blocks import review_changed
from report_store import (DEFAULT_REVIEW, IDENTITY, exact_case, file_stamp, handle_stamp, indexed_report, lock_reports,
                          projected_case, read_evidence)
from selection_report import archived_input, verified_targets
from store import database


MAX_HISTORY_BYTES = 2_000_000


def update_fields(payload, current):
    revision, note = payload.get("revision"), payload.get("note")
    if type(revision) is not int or revision != current["revision"]:
        raise ValueError("此处的判定已更新，请重新加载后再保存。")
    if not isinstance(note, str) or len(note) > 500 or "\0" in note:
        raise ValueError("备注最多 500 个字符。")
    note.encode("utf-8")
    return {"revision": revision + 1, "note": note, "updatedAt": datetime.now(timezone.utc).isoformat()}


def public_review(row):
    verdict = {key: value for key, value in projected_case(row).items() if key not in row["counts"]}
    return dict(row["decision"] or DEFAULT_REVIEW, **verdict)


class SelectionReview:
    """Read authorized evidence on demand and persist revision-checked decisions."""

    def __init__(self, root, state_dir, reserve, temporary_case=None):
        self.temporary_case = temporary_case
        self.root = root
        self.path = state_dir / "selection-review.json"
        self.reserve = reserve

    def archived_history(self, expected_stamp):
        try:
            if self.path.resolve() != self.path or self.path.is_symlink():
                raise ValueError("Unexpected judge history path")
            with self.path.open("rb") as stream:
                if json.dumps(file_stamp(handle_stamp(self.path, stream))) != expected_stamp:
                    raise ValueError("Changed judge history")
                data = stream.read(MAX_HISTORY_BYTES + 1)
                if json.dumps(file_stamp(handle_stamp(self.path, stream))) != expected_stamp:
                    raise ValueError("Changed judge history")
            if len(data) > MAX_HISTORY_BYTES:
                raise ValueError("Judge history exceeds its size limit")
            contents = json.loads(data)
            if (contents["version"] != 1 or not isinstance(contents["judge"], list)
                    or not isinstance(contents["reviews"], dict)):
                raise ValueError("Invalid judge history")
            return contents
        except FileNotFoundError:
            if not expected_stamp:
                return {"version": 1, "judge": [], "reviews": {}}
            raise ValueError("无法读取评测判定记录。") from None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            raise ValueError("无法读取评测判定记录。") from None

    def import_reviews(self, db):
        try:
            stamp = json.dumps(file_stamp(self.path.stat(follow_symlinks=False)))
        except FileNotFoundError:
            stamp = ""
        current = db.execute("SELECT stamp FROM report_review_import WHERE singleton").fetchone()
        if current and current["stamp"] == stamp:
            return
        history = self.archived_history(stamp)
        db.execute("DELETE FROM report_blocks")
        frozen = history["judge"][-1] if history["judge"] else None
        outcomes = None
        if frozen is not None:
            if not isinstance(frozen, dict):
                raise ValueError("历史判定与报告不一致，请检查归档记录。")
            frozen = dict(frozen)
            outcomes = frozen.pop("automaticPassed", None)
            if not isinstance(outcomes, list) or any(type(value) is not bool for value in outcomes):
                raise ValueError("历史判定与报告不一致，请检查归档记录。")
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO report_reviews (report_id, number, revision, disposition, decision)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                ON CONFLICT DO NOTHING
            """, ((identity, int(number), item["revision"], item["disposition"], json.dumps(item))
                  for identity, rows in history["reviews"].items() for number, versions in rows.items()
                  for item in versions))
        db.execute("""
            INSERT INTO report_review_import (singleton, stamp, frozen, outcomes) VALUES (TRUE, %s, %s::jsonb, %s)
            ON CONFLICT (singleton) DO UPDATE SET stamp = excluded.stamp, frozen = excluded.frozen,
                                                  outcomes = excluded.outcomes
        """, (stamp, json.dumps(frozen) if frozen is not None else None, outcomes))

    def set_review_metadata(self, db, report):
        self.import_reviews(db)
        if "plan" in report:
            report["judgeRevision"] = report["plan"]["revision"]
            return
        recorded = db.execute("""
            SELECT frozen, cardinality(outcomes) AS rows FROM report_review_import WHERE singleton
        """).fetchone()
        frozen = recorded["frozen"]
        if frozen is not None and (frozen.get("reportId") != report["reportId"] or recorded["rows"] != report["rows"]
                                   or type(frozen.get("requireCompletion")) is not bool
                                   or type(frozen.get("revision")) is not int):
            raise ValueError("历史判定与报告不一致，请检查归档记录。")
        report["archiveRules"] = dict(kind="archive", requireCompletion=frozen["requireCompletion"] if frozen else False)
        report["judgeRevision"] = frozen["revision"] if frozen else 0

    def checked_case(self, db, report_id, number):
        if not isinstance(report_id, str) or not IDENTITY.fullmatch(report_id):
            raise ValueError("评测报告已变化，请刷新后重试。")
        file, report = indexed_report(db, self.root, report_id)
        if report["status"] != "completed":
            raise ValueError("评测报告已变化，请刷新后重试。")
        if type(number) is not int or not 1 <= number <= report["rows"]:
            raise ValueError("评测行号超出范围。")
        self.set_review_metadata(db, report)
        return file, report, exact_case(db, file["filename"], number)

    def case(self, report_id, row):
        with database(self.root).transaction() as db:
            lock_reports(db)
            file, report, record = self.checked_case(db, report_id, row)
        observation = read_evidence(self.root, file, report, record)
        counts = record["counts"]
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
                "judgeRevision": report["judgeRevision"], "review": public_review(record)}

    def save_review(self, payload):
        report_id, row = payload.get("reportId"), payload.get("row")
        disposition = payload.get("disposition")
        with database(self.root).transaction() as db:
            lock_reports(db)
            file, report, record = self.checked_case(db, report_id, row)
            if disposition not in ("auto", "pass", "fail"):
                raise ValueError("请选择复核结果。")
            previous = record["decision"] or DEFAULT_REVIEW
            decision = dict(update_fields(payload, previous), disposition=disposition, judgeRevision=report["judgeRevision"])
            encoded = json.dumps(decision, ensure_ascii=False)
            self.reserve(state_bytes=len(encoded.encode()))
            db.execute("""
                INSERT INTO report_reviews (report_id, number, revision, disposition, decision)
                VALUES (%s, %s, %s, %s, %s::jsonb)
            """, (report_id, row, decision["revision"], disposition, encoded))
            review_changed(db, report_id, row)
            return public_review(exact_case(db, file["filename"], row))
