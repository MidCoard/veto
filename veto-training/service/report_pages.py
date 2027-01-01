"""Serve bounded report rows while computing scores across the complete report."""

import json
import re

from eval_engine import TEXT_JUDGES
from paging import positive, sql_page
from report_store import CASE_SOURCE, REPORT_ORDER, indexed_report, lock_reports, projected_case, refresh_reports
from store import database

BASE_FILTERS = ("all", "failed")
DETAIL_FILTERS = ("missed", "extra", "invalid", "duplicate", "incomplete")
CHANGE_FILTERS = ("gained", "lost")
FILTERS = BASE_FILTERS + DETAIL_FILTERS + CHANGE_FILTERS


def effective_judge(judge):
    kind = judge["kind"]
    if kind == "python":
        fields = ("source", "runtime", "apiVersion")
    else:
        options = {"exact": ("trim", "ignoreCase"), "contains": ("trim", "ignoreCase"), "calls": ("ordered",)}
        fields = ("requireCompletion", *options.get(kind, ()))
    return {key: judge[key] for key in ("kind", *fields)}


def comparison_issue(db, base_file, base, file, report):
    if base["status"] != "completed":
        return "无法读取基准报告，请重新选择。"
    old_plan, plan = base.get("plan"), report.get("plan")
    if not old_plan or not plan:
        return "历史报告缺少评测方案，无法对比。"
    old_judge, judge = old_plan["judge"], plan["judge"]
    if (base["datasetSha256"] != report["datasetSha256"] or base["rows"] != report["rows"]
            or old_judge["kind"] != "python" and db.execute("""
                SELECT 1 FROM report_cases AS older JOIN report_cases AS newer USING (number)
                WHERE older.filename = %s AND newer.filename = %s AND older.expected <> newer.expected
                LIMIT 1
            """, (base_file["filename"], file["filename"])).fetchone()):
        return "测试数据或标注不同，无法逐行对比。"
    if json.dumps(old_plan["renderer"], sort_keys=True) != json.dumps(plan["renderer"], sort_keys=True):
        return "输入格式不同，无法对比。"
    old_tools, tools = old_plan["tools"], plan["tools"]
    # Property order in the tool schema can change the prompt rendered by the model template.
    if old_tools["mode"] != tools["mode"] or json.dumps(old_tools["definitions"]) != json.dumps(tools["definitions"]):
        return "工具定义不同，无法对比。"
    if old_tools["mode"] != "none" and old_judge["receiptPrefix"] != judge["receiptPrefix"]:
        return "模拟回执前缀不同，无法对比。"
    if (base.get("historicalJudge") != report.get("historicalJudge")
            or effective_judge(old_judge) != effective_judge(judge)):
        return "判题规则不同，无法对比。"
    return ""


def summarize(db, filename):
    return db.execute(f"""
        SELECT count(*) FILTER (WHERE item.matched) AS matched,
               count(*) FILTER (WHERE item.compared) AS compared,
               coalesce(sum(item.hit) FILTER (WHERE item.compared), 0) AS hit,
               coalesce(sum(item.calls) FILTER (WHERE item.compared), 0) AS calls,
               coalesce(sum(item.expected) FILTER (WHERE item.compared), 0) AS expected,
               count(*) FILTER (WHERE effective.passed) AS passed,
               count(*) FILTER (WHERE automatic.automatic_passed) AS "automaticPassed",
               count(*) FILTER (WHERE effective.passed <> automatic.automatic_passed) AS overridden,
               coalesce(bool_or(effective.passed <> automatic.automatic_passed
                       OR item.matched AND NOT automatic.automatic_passed), FALSE) AS "differentVerdict"
        {CASE_SOURCE}
        WHERE item.filename = %s
    """, (filename,)).fetchone()


def exact_row(row_text, rows):
    if not row_text:
        return None
    # Ignore leading zeros; bound integer parsing by the report's supported row range.
    digits = row_text.lstrip("0")
    if re.fullmatch(r"[0-9]+", row_text) and 0 < len(digits) <= len(str(rows)):
        return int(digits)
    return 0


def page_rows(db, filename, baseline, *, text_judge, filter_name, row_number, page, size):
    filters = {"all": "TRUE", "failed": "NOT effective.passed"}
    if not text_judge:
        filters.update(missed="item.compared AND item.hit < item.expected", extra="item.extra > 0",
                       invalid="item.invalid > 0", duplicate="item.duplicate > 0", incomplete="NOT item.completed")
    source, args = CASE_SOURCE, ()
    if baseline is not None:
        source += " JOIN report_cases AS base ON base.filename = %s AND base.number = item.number"
        args = (baseline,)
        filters.update(gained="item.matched AND NOT base.matched", lost="NOT item.matched AND base.matched")
    source += " WHERE item.filename = %s"
    args += (filename,)
    predicate, row_args = (("item.number = %s", (row_number,)) if row_number is not None
                           else (filters.get(filter_name, "FALSE"), ()))
    counts = ", ".join(f'count(*) FILTER (WHERE {test}) AS "{key}"' for key, test in filters.items())
    totals = db.execute(f"SELECT {counts}, count(*) FILTER (WHERE {predicate}) AS total {source}",
                        row_args + args).fetchone()
    total = totals.pop("total")
    page = min(page, max(1, (total + size - 1) // size))
    rows = db.execute(f"""
        SELECT item.number, item.counts, item.matched, automatic.automatic_passed, automatic.unmet, effective.passed
        {source} AND ({predicate})
        ORDER BY item.number LIMIT %s OFFSET %s
    """, args + row_args + (size, (page - 1) * size)).fetchall()
    return dict(page=page, size=size, total=total, filters=totals,
                cases=[dict(projected_case(row), number=row["number"]) for row in rows])


def report_menu(root, params):
    with database(root).transaction() as db:
        lock_reports(db)
        refresh_reports(db, root)
        latest = db.execute(f"""
            SELECT report_id FROM report_files WHERE state = 'completed' ORDER BY {REPORT_ORDER} LIMIT 1
        """).fetchone()
        result = sql_page(db, params, source="report_files", key="report_id", search="menu_search",
                          order=REPORT_ORDER, where="state = 'completed'", search_array=True,
                          fields='report_id AS "reportId", row_count AS rows, model, menu_name AS name',
                          project=lambda row: dict(row, name=json.loads(row["name"])))
        return dict(result, latestReportId=latest["report_id"] if latest else "")


def report_page(review, *, report_id=None, baseline_id=None, filter_name="all", row_text="", page=1, size=10):
    page, size = positive(page), positive(size)
    if size > 100:
        raise ValueError("评测明细分页参数无效。")
    if filter_name not in FILTERS:
        raise ValueError("评测明细筛选条件无效。")
    with database(review.root).transaction() as db:
        lock_reports(db)
        file, report = indexed_report(db, review.root, report_id)
        if report["status"] != "completed":
            return report
        review.set_review_metadata(db, report)
        baseline = None
        if baseline_id and baseline_id != report["reportId"]:
            base_file, base = indexed_report(db, review.root, baseline_id)
            if base["status"] == "completed":
                review.set_review_metadata(db, base)
            issue = comparison_issue(db, base_file, base, file, report)
            report["comparison"] = {"issue": issue}
            if not issue:
                baseline = base_file["filename"]
                report["comparison"]["summary"] = summarize(db, baseline)
        text_judge = report.get("plan", {}).get("judge", {}).get("kind") in TEXT_JUDGES
        result = page_rows(db, file["filename"], baseline, text_judge=text_judge, filter_name=filter_name,
                           row_number=exact_row(row_text.strip(), report["rows"]), page=page, size=size)
        return dict(report, **result, summary=summarize(db, file["filename"]))
