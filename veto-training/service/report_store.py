"""PostgreSQL report metadata, ordinal rows and review decisions."""

import json
import os
import re

import page_cursor
from eval_engine import verdict
from selection_report import archive_path, digest, observation, report_paths, REPORT_DIR, selection_report
from evaluation_plans import catalog


DEFAULT_REVIEW = {"revision": 0, "disposition": "auto", "note": "", "updatedAt": None}
IDENTITY = re.compile(r"[a-f0-9]{64}")
REPORT_ORDER = "(NOT archive) DESC, modified DESC, filename DESC"

# The same effective review state feeds totals, filters and individual case reads.
CASE_SOURCE = """
    FROM report_cases AS item
    JOIN report_files AS file USING (filename)
    LEFT JOIN report_review_import AS legacy
        ON file.historical AND file.report_id = legacy.frozen->>'reportId'
    CROSS JOIN LATERAL (
        SELECT COALESCE(legacy.outcomes[item.number], item.automatic_passed) AS automatic_passed,
               CASE WHEN (legacy.frozen->>'requireCompletion')::boolean AND NOT item.completed
                    THEN ARRAY['completion']
                    WHEN legacy.outcomes[item.number] = false AND item.matched AND item.unmet = '{}'
                    THEN ARRAY['historical'] ELSE item.unmet END AS unmet
    ) AS automatic
    LEFT JOIN LATERAL (
        SELECT decision, disposition FROM report_reviews
        WHERE report_id = file.report_id AND number = item.number
        ORDER BY revision DESC LIMIT 1
    ) AS manual ON TRUE
    CROSS JOIN LATERAL (
        SELECT CASE manual.disposition WHEN 'pass' THEN TRUE WHEN 'fail' THEN FALSE
               ELSE automatic.automatic_passed END AS passed
    ) AS effective
"""


def lock_reports(db):
    # Serialize first imports, external file changes and review revisions across service processes.
    db.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), 29865)")


def file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def handle_stamp(path, stream):
    # On Windows stat and fstat disagree on st_ctime. Compare like with like,
    # then use the path timestamp consistently for the persisted version.
    info = path.stat(follow_symlinks=False)
    if file_stamp(info)[:4] != file_stamp(os.fstat(stream.fileno()))[:4]:
        raise ValueError("File changed while opening")
    return info


def report_stamp(path, info, policy):
    return json.dumps([file_stamp(info), path.is_symlink() or path.resolve() != path, policy], sort_keys=True)


def refresh_file(db, root, path, archived, policy, known):
    info = path.stat(follow_symlinks=False)
    stamp = report_stamp(path, info, policy)
    if stamp == known:
        return
    spans = []
    report = selection_report(root, path=path, spans=spans)
    if report_stamp(path, path.stat(follow_symlinks=False), policy) != stamp:
        raise ValueError("评测报告已变化，请刷新后重试。")

    cases = report.pop("cases", [])
    if report["status"] == "completed":
        report.update(rows=len(cases))
        name = report.get("plan", {}).get("name", "历史评测")
        search = [part for value in (report["reportId"], report["model"], name, len(cases))
                  for part in str(value).casefold().split("\0")]
    else:
        name = None
        search = []
    page_cursor.changed(db, "report_files")
    db.execute("DELETE FROM report_files WHERE filename = %s", (path.name,))
    db.execute("""
        INSERT INTO report_files (filename, stamp, modified, archive, historical,
                                  report_id, state, meta, menu_name, model, menu_search, row_count)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (path.name, stamp, info.st_mtime_ns, archived, "plan" not in report, report.get("reportId"), report["status"],
          json.dumps(report), json.dumps(name), report.get("model"), search, len(cases)))
    if cases:
        judge = report.get("plan", {}).get("judge", {"kind": "archive", "requireCompletion": False})
        records = []
        for number, row in enumerate(cases, 1):
            result = verdict(row, judge)
            extent = spans[number - 1] if spans else (None, None, None)
            records.append((path.name, number, json.dumps(row), row.get("compared", True), result["matched"],
                            result["automaticPassed"], result["unmet"], row["hit"], row["expected"], row["calls"],
                            row["extra"], row["invalid"], row["duplicate"], row["completed"], *extent))
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO report_cases (filename, number, counts, compared, matched, automatic_passed, unmet,
                    hit, expected, calls, extra, invalid, duplicate, completed,
                    evidence_offset, evidence_size, evidence_sha)
                VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, records)


def directory_stamp(root, policy):
    directory = root / REPORT_DIR
    if directory.resolve() != directory:
        raise ValueError("评测报告目录不可用。")
    try:
        version = file_stamp(directory.stat())
    except FileNotFoundError:
        version = None
    return json.dumps([version, policy], sort_keys=True)


def refresh_reports(db, root):
    policy = catalog(root).get("archive")
    previous = archive_path(root)
    version = directory_stamp(root, policy)
    stored = db.execute("SELECT stamp FROM report_directory WHERE singleton").fetchone()
    if stored and stored["stamp"] == version:
        return
    # Published reports are immutable. Reconcile a changed directory one file at a time.
    for path in report_paths(root):
        known = db.execute("SELECT stamp FROM report_files WHERE filename=%s", (path.name,)).fetchone()
        try:
            refresh_file(db, root, path, path == previous, policy, known["stamp"] if known else None)
        except FileNotFoundError:
            page_cursor.changed(db, "report_files")
            db.execute("DELETE FROM report_files WHERE filename = %s", (path.name,))
    with db.cursor(name="report_inventory") as cursor:
        cursor.itersize = 64
        cursor.execute("SELECT filename, archive FROM report_files")
        for row in cursor:
            path = root / REPORT_DIR / row["filename"]
            if (row["archive"] and path != previous) or not (path.is_file() or path.is_symlink()):
                page_cursor.changed(db, "report_files")
                db.execute("DELETE FROM report_files WHERE filename=%s", (path.name,))
    if version == directory_stamp(root, policy):
        db.execute("""INSERT INTO report_directory VALUES (true,%s)
                      ON CONFLICT (singleton) DO UPDATE SET stamp=excluded.stamp""", (version,))


def indexed_report(db, root, report_id):
    if report_id is None:
        refresh_reports(db, root)
        file = db.execute(f"SELECT * FROM report_files ORDER BY {REPORT_ORDER} LIMIT 1").fetchone()
        if not file:
            return None, {"status": "missing"}
        path = root / REPORT_DIR / file["filename"]
        try:
            refresh_file(db, root, path, file["archive"], catalog(root).get("archive"), file["stamp"])
        except FileNotFoundError:
            return None, {"status": "missing"}
        file = db.execute("SELECT * FROM report_files WHERE filename=%s", (path.name,)).fetchone()
        return file, json.loads(file["meta"])
    if not isinstance(report_id, str) or not IDENTITY.fullmatch(report_id):
        return None, {"status": "invalid"}
    policy = catalog(root).get("archive")
    previous = archive_path(root)
    path = root / REPORT_DIR / f"evaluation-{report_id}.json"
    if not path.exists() and not path.is_symlink():
        path = previous
        if path is None:
            return None, {"status": "missing"}
    file = db.execute("SELECT * FROM report_files WHERE filename = %s", (path.name,)).fetchone()
    try:
        refresh_file(db, root, path, path == previous, policy, file["stamp"] if file else None)
    except FileNotFoundError:
        page_cursor.changed(db, "report_files")
        db.execute("DELETE FROM report_files WHERE filename = %s", (path.name,))
        return None, {"status": "missing"}
    file = db.execute("SELECT * FROM report_files WHERE filename = %s", (path.name,)).fetchone()
    if file["state"] != "completed" or file["report_id"] != report_id:
        return None, {"status": "invalid"}
    return file, json.loads(file["meta"])


def exact_case(db, filename, number):
    return db.execute(f"""
        SELECT item.counts, item.matched, automatic.unmet, automatic.automatic_passed, effective.passed,
               manual.decision, item.evidence_offset, item.evidence_size, item.evidence_sha
        {CASE_SOURCE}
        WHERE item.filename = %s AND item.number = %s
    """, (filename, number)).fetchone()


def projected_case(row):
    return dict(row["counts"], matched=row["matched"], automaticPassed=row["automatic_passed"],
                unmet=row["unmet"], passed=row["passed"])


def read_evidence(root, file, report, row):
    if row["evidence_offset"] is None:
        return None
    path = root / REPORT_DIR / file["filename"]
    policy = catalog(root).get("archive")
    try:
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Unexpected report path")
        with path.open("rb") as stream:
            if report_stamp(path, handle_stamp(path, stream), policy) != file["stamp"]:
                raise ValueError("Changed report file")
            stream.seek(row["evidence_offset"])
            data = stream.read(row["evidence_size"])
            if digest(data) != row["evidence_sha"]:
                raise ValueError("Changed evidence")
        return observation(dict(row["counts"], observation=json.loads(data)["observation"]),
                           report.get("plan", {}).get("judge"))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        raise ValueError("评测报告已变化，请刷新后重试。") from None
