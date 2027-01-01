"""Bounded views over Trainer records. Call with the manager lock held."""
import re
from collections import Counter
from pathlib import Path

from assets import describe_assets, model_available
from paging import paginate
from selection_report import report_list


RUN_LABELS = dict(starting="加载中", running="训练中", pause_pending="等待暂停", pausing="正在保存",
                  paused="已暂停", completed="已导出", failed="失败", interrupted="已中断", exporting="导出中")
DOWNLOAD_LABELS = dict(discovering="读取模型信息", downloading="下载中", paused="已暂停",
                       failed="下载失败", completed="已下载")


def by_name(item):
    parts = re.split(r"([0-9]+)", item["name"].casefold())
    return tuple((1, int(part)) if part.isascii() and part.isdigit() else (0, part) for part in parts), item["id"]


def named_page(rows, params, project=dict, *, fields=("name", "id")):
    names = Counter(row["name"] for row in rows)

    def render(row):
        item = project(row)
        if names[row["name"]] > 1:
            item["duplicateName"] = True
        return item

    return paginate(rows, params, key=lambda row: row["id"], search=lambda row: (row.get(k) for k in fields),
                    project=render)


def run_summary(manager, run):
    row = manager.describe_run(run)
    for field in ("checkpoints", "artifacts", "unavailableArtifacts"):
        row[field + "Count"] = len(row.pop(field))
    if training := row.get("trainingReport"):
        training["validationCount"] = len(training.pop("validations"))
    quality = row.get("qualityReport")
    if quality and "model" in quality:
        quality["metricCount"] = len(quality.pop("exported", []))
        quality["hasBaseline"] = "baseline" in quality
        quality.pop("baseline", None)
    return row


def run_parts(manager, kind, owner, params):
    source = next((row for row in manager.state["runs"] if row["id"] == owner), None)
    if source is None:
        raise ValueError("运行记录不存在。")
    run = manager.describe_run(source)
    if kind == "validations":
        return paginate((run.get("trainingReport") or {}).get("validations", []), params,
                        key=lambda row: str(row["step"]), search=lambda row: (row["step"], row["epoch"]))
    if kind == "metrics":
        report = run.get("qualityReport") or {}
        paired = {metric["label"]: metric for metric in report.get("baseline", [])}
        return paginate(report.get("exported", []), params, key=lambda row: row["label"],
                        search=lambda row: (row["label"],),
                        project=lambda row: dict(row, baseline=paired.get(row["label"])))
    return strings(run[kind], params)


def strings(values, params):
    return paginate(values, params, key=str, search=lambda value: (value,))


def model_links(manager, owner):
    model = next((row for row in manager.state["assets"] if row["kind"] == "model" and row["id"] == owner), None)
    if not model:
        raise ValueError("模型不存在。")
    return describe_assets([model], manager.asset_references())[0]


def records(manager, params):
    if (params.keys() - {"kind", "owner", "archived", "selected", "q", "page"}
            or params.get("archived", "false") not in ("true", "false")):
        raise ValueError("列表查询参数无效。")
    kind, owner = params.get("kind"), params.get("owner")
    archived = params.get("archived") == "true"
    if kind == "profiles":
        rows = [item for item in manager.profiles.values() if item.get("enabled", True)]
        active = {r["profile"] for r in manager.state["runs"] if r["status"] in
                  ("starting", "running", "pause_pending", "pausing", "exporting")}

        def profile(item):
            row = manager.describe_profile(item)
            row["active"] = item["id"] in active
            if row.get("datasetId"):
                _, meta = manager.datasets.metadata(row["datasetId"])
                row["datasetArchived"] = meta.get("archived", False)
            return row
        return named_page(rows, params, profile)
    if kind == "templates":
        datasets = [row for row in manager.datasets.catalog() if not row["archived"]]

        def template(item):
            candidates = [d for d in datasets if d["format"] == item["settings"]["prompt.format"]]
            return dict(item, defaultDataset=candidates[0] if len(candidates) == 1 else None)
        return named_page(manager.templates(), params, template)
    if kind in ("runs", "modelRuns"):
        identifiers = set(model_links(manager, owner)["runs"]) if kind == "modelRuns" else None
        rows = [row for row in reversed(manager.state["runs"]) if
                (row["id"] in identifiers if identifiers is not None else bool(row.get("archived")) == archived)]

        def fields(row):
            name = row.get("name", manager.profiles.get(row["profile"], {}).get("name"))
            return name, row["profile"], row["id"], row["status"], RUN_LABELS.get(row["status"])
        return paginate(rows, params, key=lambda row: row["id"], search=fields,
                        project=lambda row: run_summary(manager, row))
    if kind in ("artifacts", "unavailableArtifacts", "checkpoints", "metrics", "validations"):
        return run_parts(manager, kind, owner, params)
    if kind == "downloads":
        rows = [row for row in manager.downloads.snapshot() if row["status"] not in ("discovering", "downloading")]
        return paginate(rows, params, key=lambda row: row["id"], search=lambda row:
                        (row["id"], row["repo"], row["status"], DOWNLOAD_LABELS.get(row["status"])))
    if kind == "modelTasks":
        return strings(model_links(manager, owner)["tasks"], params)
    if kind == "paths":
        return strings([a["path"] for a in manager.state["assets"] if a["kind"] == "dataset"], params)
    if kind in ("models", "trainingModels", "evaluationModels"):
        rows = [row for row in manager.state["assets"] if row["kind"] == "model"]
        if kind == "models":
            page = named_page(rows, params, fields=("name", "path", "id"))
            page["items"] = describe_assets(page["items"], manager.asset_references())
            for row in page["items"]:
                row["taskCount"] = len(row.pop("tasks"))
                row["runCount"] = len(row.pop("runs"))
            return page
        fmt = "gguf" if kind == "evaluationModels" else "huggingface"
        rows = [row for row in rows if row["format"] == fmt and model_available(Path(row["path"]), fmt)]
        if kind == "trainingModels" and params.get("selected"):
            selected = params["selected"].replace("\\", "/")
            match = next((row for row in rows if row["path"].replace("\\", "/") == selected), None)
            if match:
                params = dict(params, selected=match["id"])
        return named_page(rows, params, fields=("name", "path", "id"))
    if kind in ("datasets", "evaluationDatasets"):
        rows = (manager.evaluation_plans.choices() if kind == "evaluationDatasets" else
                [row for row in manager.datasets.catalog() if row["archived"] == archived])
        rows.sort(key=by_name)
        page = named_page(rows, params)
        if kind == "evaluationDatasets":
            page["defaultDataset"] = next((d for d in rows if any(d["counts"].values())), rows[0] if rows else None)
        return page
    if kind == "plans":
        return named_page(manager.evaluation_plans.plans(), params)
    if kind == "reports":
        rows = report_list(manager.root, manager.selection_review.summaries)
        page = paginate(rows, params, key=lambda row: row["reportId"],
                        search=lambda row: (row["reportId"], row["model"], row["name"], row["rows"]))
        page["latestReportId"] = rows[0]["reportId"] if rows else ""
        return page
    raise ValueError("列表类型无效。")
