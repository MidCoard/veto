"""PostgreSQL-backed console views, called with the manager lock held."""
from pathlib import Path

from psycopg.types.json import Json

from assets import describe, identity, model_available
from catalog import terms
import page_cursor
from paging import sql_page
from report_pages import report_menu


def file_version(path):
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ino
    except OSError:
        return None


def run_version(run):
    output = Path(run["output"])
    step = run["progress"].get("completed_step")
    checkpoint = output / f"checkpoint-{step}"
    paths = [output, output / "quality-evaluation.json", checkpoint / "complete.json",
             checkpoint / "trainer_state.json", output / "merged", output / "gguf"]
    paths.extend(Path(item) if item.lower().endswith(".gguf") else Path(item) / "config.json"
                 for item in run.get("artifacts", ()))
    if run["status"] != "completed":
        paths.append(output / "lora-adapter")
        for directory in sorted(output.glob("checkpoint-*")):
            paths.extend((directory, directory / "complete.json"))
    return repr((run["status"], step, [file_version(path) for path in paths]))


def run_summary(manager, db, run):
    version = run_version(run)
    cached = db.execute("SELECT payload FROM run_summary WHERE run_id=%s AND stamp=%s",
                        (run["id"], version)).fetchone()
    if cached:
        result = dict(run, **cached["payload"])
        if run["status"] in ("failed", "interrupted"):
            result.update(manager.recovery_info(run, result["checkpointsCount"]))
        result.pop("properties", None)
        result.pop("artifacts", None)
        return result
    row = manager.describe_run(run)
    if run.get("artifacts"):
        present = [identity(Path(path)) for path in row["artifacts"]]
        outputs = [identity(Path(path)) for path in run["artifacts"]]
        db.execute("""UPDATE assets SET available=(path_key=ANY(%s))
                      WHERE kind='model' AND path_key=ANY(%s)""", (present, outputs))
        page_cursor.changed(db, "assets")
    parts = {}
    for field in ("checkpoints", "artifacts", "unavailableArtifacts"):
        parts[field] = row.pop(field)
        row[field + "Count"] = len(parts[field])
    if training := row.get("trainingReport"):
        parts["validations"] = training.pop("validations")
        training["validationCount"] = len(parts["validations"])
    quality = row.get("qualityReport")
    if quality and "model" in quality:
        quality["hasBaseline"] = "baseline" in quality
        paired = {metric["label"]: metric for metric in quality.pop("baseline", [])}
        parts["metrics"] = [dict(metric, baseline=paired.get(metric["label"]))
                            for metric in quality.pop("exported", [])]
        quality["metricCount"] = len(parts["metrics"])

    def details():
        for kind, items in parts.items():
            for ordinal, item in enumerate(items):
                if kind == "validations":
                    key, fields = str(item["step"]), terms(item["step"], item["epoch"])
                elif kind == "metrics":
                    key, fields = item["label"], terms(item["label"])
                else:
                    key, fields = item, terms(item)
                yield run["id"], kind, ordinal, key, fields, Json(item)

    db.execute("DELETE FROM run_details WHERE run_id=%s", (run["id"],))
    page_cursor.changed(db, "run_details")
    with db.cursor() as cursor:
        cursor.executemany("INSERT INTO run_details VALUES (%s,%s,%s,%s,%s,%s)", details())
    summary = {key: value for key, value in row.items() if key not in run}
    db.execute("""INSERT INTO run_summary VALUES (%s,%s,%s) ON CONFLICT (run_id)
                  DO UPDATE SET stamp=excluded.stamp, payload=excluded.payload""",
               (run["id"], version, Json(summary)))
    return row


def records(manager, params):
    if (params.keys() - {"kind", "owner", "archived", "selected", "q", "page", "cursor"}
            or params.get("archived", "false") not in ("true", "false")):
        raise ValueError("列表查询参数无效。")
    kind = params.get("kind")
    if kind == "downloads":
        return manager.downloads.menu(params)
    if kind in ("datasets", "evaluationDatasets"):
        extra = manager.evaluation_plans.choices() if kind == "evaluationDatasets" else ()
        return manager.datasets.menu(params, extra)
    if kind == "plans":
        return manager.evaluation_plans.menu(params)
    if kind == "reports":
        return report_menu(manager.root, params)
    with manager.store.transaction() as db:
        return catalog_page(manager, db, kind, params)


def catalog_page(manager, db, kind, params):
    owner = params.get("owner")
    base = dict(key="id", search="terms", search_array=True, order="ordinal", fields="payload")
    visible = "enabled AND NOT removed"
    if kind == "profiles":
        def profile(item):
            row = manager.describe_profile(item["payload"])
            row["active"] = item["active"]
            if row.get("datasetId"):
                row["datasetArchived"] = manager.datasets.summary(row["datasetId"])["archived"]
            return row
        base["fields"] += ", EXISTS (SELECT 1 FROM runs WHERE profile=profiles.id AND active) AS active"
        return sql_page(db, params, **base, source="profiles", where=visible, name="name", project=profile)
    if kind == "templates":
        def template(item):
            row = manager.describe_template(item["payload"])
            return dict(row, defaultDataset=manager.datasets.default_dataset(row["settings"]["prompt.format"]))
        return sql_page(db, params, **base, source="templates", name="name", project=template)
    if kind in ("modelTasks", "modelRuns"):
        model = db.execute("SELECT path_key FROM assets WHERE kind='model' AND id=%s", (owner,)).fetchone()
        if not model:
            raise ValueError("模型不存在。")
        path = model["path_key"]
        if kind == "modelTasks":
            return sql_page(db, params, source="profiles", key="name", search="terms[1]", candidates="terms", order="ordinal",
                            fields="name", where=visible + " AND model_key=%s", args=(path,),
                            project=lambda row: row["name"])
    if kind in ("runs", "modelRuns"):
        base["order"] = "ordinal DESC"
        if kind == "modelRuns":
            where = "model_key=%s OR id IN (SELECT run_id FROM outputs WHERE path_key=%s)"
            args = (path, path)
        else:
            where, args = "archived=%s", (params.get("archived") == "true",)
        return sql_page(db, params, **base, source="runs", where=where, args=args,
                        project=lambda row: run_summary(manager, db, row["payload"]))
    if kind in ("artifacts", "unavailableArtifacts", "checkpoints", "metrics", "validations"):
        run = manager.catalog.get("runs", owner)
        if not run:
            raise ValueError("运行记录不存在。")
        run_summary(manager, db, run)
        return sql_page(db, params, **base, source="run_details", where="run_id=%s AND kind=%s",
                        args=(owner, kind), project=lambda row: row["payload"])
    if kind == "paths":
        return sql_page(db, params, source="assets", where="kind='dataset'", fields="payload->>'path' AS path",
                        key="payload->>'path'", search="path_term", candidates="terms", order="ordinal", project=lambda row: row["path"])
    if kind == "models":
        def model_row(item):
            row = describe(item["payload"])
            if row["available"] != item["available"]:
                db.execute("UPDATE assets SET available=%s WHERE id=%s", (row["available"], row["id"]))
                page_cursor.changed(db, "assets")
            return dict(row, taskCount=item["tasks"], runCount=item["runs"])
        base["fields"] += """, available,
            (SELECT count(*) FROM profiles WHERE enabled AND NOT removed AND model_key=assets.path_key) AS tasks,
            (SELECT count(*) FROM (
                SELECT id FROM runs WHERE model_key=assets.path_key
                UNION SELECT run_id FROM outputs WHERE path_key=assets.path_key
            ) linked) AS runs"""
        return sql_page(db, params, **base, source="assets", where="kind='model'", name="name", project=model_row)
    if kind in ("trainingModels", "evaluationModels"):
        fmt = "gguf" if kind == "evaluationModels" else "huggingface"
        if kind == "trainingModels" and params.get("selected"):
            selected = identity(Path(params["selected"].replace(chr(92), "/")))
            match = db.execute("SELECT id FROM assets WHERE kind='model' AND path_key=%s", (selected,)).fetchone()
            if match:
                params = dict(params, selected=match["id"])
        # A model can disappear outside Trainer. Never offer missing files, and
        # refill the requested page after retiring any stale availability flags.
        while True:
            page = sql_page(db, params, **base, source="assets", name="name",
                            where="kind='model' AND available AND format=%s", args=(fmt,),
                            project=lambda row: row["payload"])
            missing = [item["id"] for item in (*page["items"], page["selected"])
                       if item and not model_available(Path(item["path"]), fmt)]
            if not missing:
                return page
            db.execute("UPDATE assets SET available=false WHERE id=ANY(%s)", (missing,))
            page_cursor.changed(db, "assets")
    raise ValueError("列表类型无效。")
