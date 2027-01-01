"""Serve bounded report rows while computing scores across the complete report."""

import json
import re

from eval_engine import TEXT_JUDGES
from paging import positive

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


def comparison_issue(base, report):
    if base["status"] != "completed":
        return "无法读取基准报告，请重新选择。"
    old_plan, plan = base.get("plan"), report.get("plan")
    if not old_plan or not plan:
        return "历史报告缺少评测方案，无法对比。"
    old_judge, judge = old_plan["judge"], plan["judge"]
    if (base["datasetSha256"] != report["datasetSha256"] or len(base["cases"]) != len(report["cases"])
            or old_judge["kind"] != "python" and any(
                old["expected"] != row["expected"] for old, row in zip(base["cases"], report["cases"]))):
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


def summarize(cases):
    totals = dict(matched=0, compared=0, hit=0, calls=0, expected=0, passed=0,
                  automaticPassed=0, overridden=0, differentVerdict=False)
    for row in cases:
        totals["matched"] += row["matched"]
        totals["passed"] += row["passed"]
        totals["automaticPassed"] += row["automaticPassed"]
        overridden = row["passed"] != row["automaticPassed"]
        totals["overridden"] += overridden
        totals["differentVerdict"] |= overridden or (row["matched"] and not row["automaticPassed"])
        if row.get("compared", True):
            totals["compared"] += 1
            for key in ("hit", "calls", "expected"):
                totals[key] += row[key]
    return totals


def exact_row(row_text, rows):
    if not row_text:
        return None
    # Ignore leading zeros; bound integer parsing by the report's supported row range.
    digits = row_text.lstrip("0")
    if re.fullmatch(r"[0-9]+", row_text) and 0 < len(digits) <= len(str(rows)):
        return int(digits)
    return 0


def filtered_rows(cases, base, *, text_judge, filter_name, row_text):
    filters = dict.fromkeys(BASE_FILTERS if text_judge else BASE_FILTERS + DETAIL_FILTERS, 0)
    if base is not None:
        filters.update(dict.fromkeys(CHANGE_FILTERS, 0))
    selected = []
    exact = exact_row(row_text, len(cases))
    for number, row in enumerate(cases, 1):
        matches = {"all": True, "failed": not row["passed"]}
        if not text_judge:
            matches.update(missed=row.get("compared", True) and row["hit"] < row["expected"],
                           extra=row["extra"] > 0, invalid=row["invalid"] > 0, duplicate=row["duplicate"] > 0,
                           incomplete=not row["completed"])
        if base is not None:
            was_matched = base[number - 1]["matched"]
            matches.update(gained=row["matched"] and not was_matched, lost=not row["matched"] and was_matched)
        for key, match in matches.items():
            filters[key] += match
        if number == exact or exact is None and matches.get(filter_name, False):
            selected.append(number)
    return selected, filters


def report_page(review, *, report_id=None, baseline_id=None, filter_name="all", row_text="", page=1, size=10):
    page, size = positive(page), positive(size)
    if size > 100:
        raise ValueError("评测明细分页参数无效。")
    if filter_name not in FILTERS:
        raise ValueError("评测明细筛选条件无效。")
    result = review.report(report_id)
    if result["status"] != "completed":
        return result
    report = dict(result)
    cases = report.pop("cases")
    base_cases = None
    if baseline_id and baseline_id != report["reportId"]:
        base = review.report(baseline_id)
        issue = comparison_issue(base, result)
        report["comparison"] = {"issue": issue}
        if not issue:
            base_cases = base["cases"]
            report["comparison"]["summary"] = summarize(base_cases)
    text_judge = report.get("plan", {}).get("judge", {}).get("kind") in TEXT_JUDGES
    selected, filters = filtered_rows(cases, base_cases, text_judge=text_judge, filter_name=filter_name,
                                     row_text=row_text.strip())
    total = len(selected)
    page = min(page, max(1, (total + size - 1) // size))
    start = (page - 1) * size
    return dict(report, rows=len(cases), page=page, size=size, total=total, filters=filters, summary=summarize(cases),
                cases=[dict(cases[number - 1], number=number) for number in selected[start:start + size]])
