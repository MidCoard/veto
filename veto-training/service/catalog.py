"""Transactional Trainer metadata. Recipes and model files stay in their original locations."""
import json
import os
from pathlib import Path

from psycopg.types.json import Json

from assets import entry, identity, local_path, model_available, references
import page_cursor
from store import database

ACTIVE = {"starting", "running", "pause_pending", "pausing", "exporting"}
RUN_LABELS = dict(starting="加载中", running="训练中", pause_pending="等待暂停", pausing="正在保存",
                  paused="已暂停", completed="已导出", failed="失败", interrupted="已中断", exporting="导出中")


def properties(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith(("#", "!")):
            key, value = line.split("=", 1)
            if "\\" in value:
                raise ValueError("Profile paths must use forward slashes")
            result[key.strip()] = value.strip()
    return result


def terms(*values):
    return [str(v).casefold() for v in values if v is not None]


def model_key(root, recipe):
    try:
        model = properties(root / recipe).get("base.model")
        return identity(local_path(root, model)) if model else None
    except (OSError, ValueError):
        return None


def bump(db):
    return db.execute("UPDATE trainer_state SET revision=revision+1 RETURNING revision").fetchone()["revision"]


def add_asset(db, asset):
    path = Path(asset["path"])
    available = asset["kind"] == "model" and model_available(path, asset["format"])
    added = db.execute("""INSERT INTO assets (id,payload,kind,name,terms,format,available,path_key,path_term)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (kind,path_key) DO NOTHING""",
        (asset["id"], Json(asset), asset["kind"], asset["name"], terms(asset["name"], asset["path"], asset["id"]),
         asset["format"], available, identity(path), asset["path"].casefold())).rowcount
    if added:
        page_cursor.changed(db, "assets")
    return added


def set_profile(db, root, item, custom):
    db.execute("""INSERT INTO profiles(id,payload,name,terms,custom,enabled,model_key)
        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE SET payload=excluded.payload,
        name=excluded.name,terms=excluded.terms,custom=excluded.custom,enabled=excluded.enabled,
        model_key=excluded.model_key WHERE excluded.custom OR NOT profiles.custom""",
        (item["id"], Json(item), item["name"], terms(item["name"], item["id"]), custom,
         item.get("enabled", True), model_key(root, item["properties"])))
    page_cursor.changed(db, "profiles")


def save_run(db, root, run):
    status = run["status"]
    name = run.get("name")
    if not name:
        profile = db.execute("SELECT name FROM profiles WHERE id=%s", (run["profile"],)).fetchone()
        name = profile["name"] if profile else run["profile"]
    values = (Json(dict(run, name=name)), status in ACTIVE, run.get("archived", False),
              terms(name, run["profile"], run["id"], status, RUN_LABELS.get(status)), run["id"])
    changed = db.execute("""UPDATE runs SET payload=%s,active=%s,archived=%s,terms=%s WHERE id=%s""", values)
    if not changed.rowcount:
        db.execute("""INSERT INTO runs(payload,active,archived,terms,id,profile,model_key)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", (*values, run["profile"], model_key(root, run["properties"])))
    page_cursor.changed(db, "runs")
    for output in run.get("artifacts", ()):
        db.execute("INSERT INTO outputs VALUES (%s,%s) ON CONFLICT DO NOTHING", (run["id"], identity(Path(output))))


def stream(db, query):
    # For recovery and destructive checks only. A normal psycopg cursor buffers the full result.
    with db.cursor(name="trainer_scan") as cur:
        cur.itersize = 64
        cur.execute(query)
        yield from cur


class Catalog:
    def __init__(self, root, path, templates, now):
        self.root = root
        self.store = database(root)
        with self.store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self.store.schema,))
            db.execute("DELETE FROM templates")
            page_cursor.changed(db, "templates")
            page_cursor.changed(db, "profiles")
            for index, item in enumerate(templates):
                if not item["id"].replace("-", "").isalnum():
                    raise ValueError("Invalid training profile identifier")
                db.execute("INSERT INTO templates VALUES (%s,%s,%s,%s,%s)",
                           (item["id"], index, item["name"], Json(item), terms(item["name"], item["id"])))
                set_profile(db, root, item, False)
            db.execute("DELETE FROM profiles WHERE NOT custom AND NOT removed AND id NOT IN (SELECT id FROM templates)")
            if not db.execute("SELECT 1 FROM trainer_state").fetchone():
                self.import_state(db, path, now)
            for row in db.execute("SELECT payload FROM runs WHERE active").fetchall():
                save_run(db, root, dict(row["payload"], status="interrupted", message="服务上次意外退出，可从完整保存点恢复。"))
            self.refresh_models(db)

    def import_state(self, db, path, now):
        previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for item in previous.get("customProfiles", []):
            set_profile(db, self.root, item, True)
        db.execute("UPDATE profiles SET removed=true WHERE id=ANY(%s)", (previous.get("removedProfiles", []),))
        for run in previous.get("runs", []):
            save_run(db, self.root, run)
        if not previous.get("runs"):
            for row in stream(db, "SELECT payload FROM profiles WHERE NOT removed ORDER BY ordinal"):
                profile = row["payload"]
                source = self.root / profile["properties"]
                output = self.root / properties(source)["output.directory"]
                if output.exists():
                    save_run(db, self.root, dict(id=profile["id"] + "-existing", profile=profile["id"],
                        properties=str(source), output=str(output), status="interrupted",
                        message=profile.get("previousStatus", "已有运行目录"), updated=now(), progress={}))
        if "assets" in previous:
            for asset in previous["assets"]:
                if not add_asset(db, asset):
                    raise ValueError("已有登记路径重复，迁移已回滚。")
        else:
            for row in stream(db, """SELECT payload FROM profiles WHERE enabled AND NOT removed
                                    UNION ALL SELECT payload FROM runs"""):
                try:
                    values = properties(self.root / row["payload"]["properties"])
                except (OSError, ValueError):
                    continue
                for asset in references(self.root, values):
                    add_asset(db, asset)
        db.execute("INSERT INTO trainer_state VALUES (true,%s)", (previous.get("revision", 0),))

    @staticmethod
    def refresh_models(db):
        for row in stream(db, "SELECT id,payload,available FROM assets WHERE kind='model'"):
            asset = row["payload"]
            available = model_available(Path(asset["path"]), asset["format"])
            if available != row["available"]:
                db.execute("UPDATE assets SET available=%s WHERE id=%s", (available, row["id"]))
                page_cursor.changed(db, "assets")

    def get(self, table, identifier):
        query = {"profiles": "SELECT payload FROM profiles WHERE NOT removed AND id=%s",
                 "runs": "SELECT payload FROM runs WHERE id=%s",
                 "assets": "SELECT payload FROM assets WHERE id=%s"}[table]
        with self.store.transaction() as db:
            row = db.execute(query, (identifier,)).fetchone()
            return row["payload"] if row else None

    def active(self, identifier):
        with self.store.transaction() as db:
            return bool(db.execute("SELECT 1 FROM runs WHERE active AND profile=%s LIMIT 1", (identifier,)).fetchone())

    def bump(self):
        with self.store.transaction() as db:
            return bump(db)

    def save(self, run, *, advance=False, outputs=()):
        with self.store.transaction() as db:
            save_run(db, self.root, run)
            for path, fmt in outputs:
                add_asset(db, entry(path, "model", run.get("name", run["id"]) + " / " + path.name, fmt))
            if advance:
                bump(db)

    def purge_registrations(self, target):
        key = identity(target)
        with self.store.transaction() as db:
            if db.execute("""DELETE FROM assets WHERE kind='dataset' AND
                            (path_key=%s OR starts_with(path_key,%s))""", (key, key + os.sep)).rowcount:
                page_cursor.changed(db, "assets")
                bump(db)
