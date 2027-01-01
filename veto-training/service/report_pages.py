"""Serve bounded report rows while computing scores across the complete report."""

import json
import re

from eval_engine import TEXT_JUDGES
from paging import positive, sql_page
from report_blocks import CHANGE_FILTERS, DETAIL_FILTERS, changes, filtered_numbers, totals
from report_store import CASE_SOURCE, REPORT_ORDER, indexed_report, lock_reports, projected_case, refresh_reports
from store import database

BASE_FILTERS = ("all", "failed")
FILTERS = BASE_FILTERS + DETAIL_FILTERS + CHANGE_FILTERS


def effective_judge(judge):
    kind = judge["kind"]
    if kind == "python":
        fields = ("source", "runtime", "apiVersion")
    else:
        options = {"exact": ("trim", "ignoreCase"), "contains": ("trim", "ignoreCase"), "calls": ("ordered",)}
        fields = ("requireCompletion", *options.get(kind, ()))
    return {key: judge[key] for key in ("kind", *fields)}


def comparison_issue(base, report, differences):
    if base["status"] != "completed":
        return "无法读取基准报告，请重新选择。"
    old_plan, plan = base.get("plan"), report.get("plan")
    if not old_plan or not plan:
        return "历史报告缺少评测方案，无法对比。"
    old_judge, judge = old_plan["judge"], plan["judge"]
    if (base["datasetSha256"] != report["datasetSha256"] or base["rows"] != report["rows"]
            or old_judge["kind"] != "python" and differences["different_targets"]):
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


def exact_row(row_text, rows):
    if not row_text:
        return None
    # Ignore leading zeros; bound integer parsing by the report's supported row range.
    digits = row_text.lstrip("0")
    if re.fullmatch(r"[0-9]+", row_text) and 0 < len(digits) <= len(str(rows)):
        return int(digits)
    return 0


def page_rows(db, filename, filters, *, filter_name, row_number, page, size):
    if row_number is not None:
        total = int(1 <= row_number <= filters["all"])
    else:
        total = filters.get(filter_name, 0)
    page = min(page, max(1, (total + size - 1) // size))
    start = (page - 1) * size
    if not total:
        numbers = []
    elif row_number is not None:
        numbers = [row_number]
    elif filter_name == "all":
        numbers = list(range(start + 1, min(start + size, total) + 1))
    else:
        numbers = filtered_numbers(db, filename, filter_name, start, size)
    rows = db.execute(f"""
        SELECT item.number, item.counts, item.matched, automatic.automatic_passed, automatic.unmet, effective.passed
        {CASE_SOURCE} WHERE item.filename = %s AND item.number = ANY(%s::integer[])
        ORDER BY item.number
    """, (filename, numbers)).fetchall() if numbers else []
    return dict(page=page, size=size, total=total, filters=filters,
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
        filename = file["filename"]
        text_judge = report.get("plan", {}).get("judge", {}).get("kind") in TEXT_JUDGES
        summary, filters = totals(db, filename, report["rows"], text_judge=text_judge)
        if baseline_id and baseline_id != report["reportId"]:
            base_file, base = indexed_report(db, review.root, baseline_id)
            differences = {}
            if base["status"] == "completed":
                review.set_review_metadata(db, base)
                if (base.get("plan") and report.get("plan") and base["rows"] == report["rows"]
                        and base["datasetSha256"] == report["datasetSha256"]):
                    differences = changes(db, filename, base_file["filename"])
            issue = comparison_issue(base, report, differences)
            report["comparison"] = {"issue": issue}
            if not issue:
                filters.update({key: differences[key] for key in CHANGE_FILTERS})
                report["comparison"]["summary"], _ = totals(db, base_file["filename"], base["rows"])
        result = page_rows(db, filename, filters, filter_name=filter_name,
                           row_number=exact_row(row_text.strip(), report["rows"]), page=page, size=size)
        return dict(report, **result, summary=summary)
