"""Versioned local evaluation plans with explicit review-data retention."""
import hashlib
import json
import re
import secrets

from datasets import MAX_RECORD, SPLITS
import eval_engine
import page_cursor
from paging import sql_page
from store import database

MAX_DATA_BYTES = 64_000_000
MAX_CONFIG_BYTES = 1_500_000
MAX_PLAN_BYTES = 128_000


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def read_config(path, default):
    if path.resolve() != path:
        raise ValueError("评测配置路径不可用。")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_CONFIG_BYTES + 1)
        if len(data) <= MAX_CONFIG_BYTES:
            return json.loads(data)
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError):
        pass
    raise ValueError("评测配置损坏或超过大小限制。")


def catalog(root):
    return read_config(root / "config/evaluation-catalog.json", {"datasets": []})


def plan_values(plan):
    data = encode(plan)
    search = [plan[key].casefold() for key in ("name", "id")]
    return data.decode(), search


def validate_plan(plan, *, preview=False):
    keys = {"id", "revision", "dataset", "datasetRevision", "name", "split", "renderer", "tools", "judge", "saveDetails"}
    if (not isinstance(plan, dict) or plan.keys() != keys or not isinstance(plan["name"], str)
            or len(plan["name"]) > 80 or (not preview and not plan["name"].strip())
            or not isinstance(plan["dataset"], str)
            or not isinstance(plan["id"], str) or type(plan["revision"]) is not int
            or type(plan["datasetRevision"]) is not int or plan["split"] not in SPLITS
            or type(plan["saveDetails"]) is not bool or len(encode(plan)) > MAX_PLAN_BYTES):
        raise ValueError("请检查方案名称、数据集、划分和版本。方案最多 128 KB。")
    eval_engine.validate(plan)


def expand(raw, tools):
    if not raw.strip() or len(raw) > MAX_RECORD:
        raise ValueError("评测样本为空或超过 1 MB。")
    try:
        record = json.loads(raw)
        if "tool_refs" in record:
            record["tools"] = [tools[key] for key in record.pop("tool_refs")]
        return record
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("样本内容或工具引用无效。") from None


def trusted_source(root, spec):
    path = root / spec["path"]
    if not path.is_relative_to(root) or path.resolve() != path or path.suffix != ".jsonl":
        raise ValueError("参考数据集路径无效。")
    return path


def source_version(path, spec):
    info = path.stat()
    return json.dumps([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, spec["sha256"], spec["rows"]])


def verified_reference(root, spec, number):
    path = trusted_source(root, spec)
    if type(number) is not int or not 1 <= number <= spec["rows"]:
        raise ValueError("预览行号超出范围。")
    key = spec["path"]
    with database(root).transaction() as db, path.open("rb") as source:
        db.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), hashtext(%s))", (key,))
        version = source_version(path, spec)
        cached = db.execute("SELECT version FROM reference_sources WHERE path=%s", (key,)).fetchone()
        if not cached or cached["version"] != version:
            db.execute("DELETE FROM reference_sources WHERE path=%s", (key,))
            db.execute("INSERT INTO reference_sources VALUES (%s,%s)", (key, version))
            digest = hashlib.sha256()
            position = count = 0
            with db.cursor().copy("COPY reference_rows FROM STDIN") as rows:
                while raw := source.readline(MAX_RECORD + 1):
                    if len(raw) > MAX_RECORD or not raw.strip() or position + len(raw) > MAX_DATA_BYTES:
                        raise ValueError("参考文件超过容量或含空行。")
                    digest.update(raw)
                    count += 1
                    rows.write_row((key, count, position, len(raw), hashlib.sha256(raw).digest()))
                    position += len(raw)
            if digest.hexdigest() != spec["sha256"] or count != spec["rows"]:
                raise ValueError("数据行数或参考文件摘要不匹配。")
        item = db.execute("""SELECT start_byte,length,sha FROM reference_rows
                             WHERE path=%s AND number=%s""", (key, number)).fetchone()
        source.seek(item["start_byte"])
        data = source.read(item["length"])
        if source_version(path, spec) != version or hashlib.sha256(data).digest() != item["sha"]:
            raise ValueError("原始参考数据集无法核验。")
        return expand(data, {})


def reference_row(root, plan, sha, number):
    for spec in catalog(root)["datasets"]:
        if (spec["id"], spec["revision"], spec["split"], spec["sha256"]) == (
                plan["dataset"], plan["datasetRevision"], plan["split"], sha):
            return verified_reference(root, spec, number)
    raise ValueError("原始参考数据集无法核验。")


def plan_at_revision(root, identifier, revision):
    if isinstance(identifier, str) and type(revision) is int and 0 < revision < 2**63:
        with database(root).transaction() as db:
            row = db.execute("SELECT payload FROM evaluation_plans WHERE id = %s AND revision = %s",
                             (identifier, revision)).fetchone()
            if row:
                return row["payload"]
    raise ValueError("请保存方案并确认当前版本。")


class EvaluationPlans:
    def __init__(self, root, state, datasets, reserve):
        self.root = root
        self.datasets = datasets
        self.reserve = reserve
        self.store = database(root)
        with self.store.transaction() as db:
            migrated = db.execute("""INSERT INTO job_migrations (name) VALUES ('evaluation_plans')
                                     ON CONFLICT DO NOTHING RETURNING name""").fetchone()
            if migrated:
                for plan in reversed(read_config(state / "evaluation-plans.json", [])):
                    validate_plan(plan)
                    self.insert(db, plan_values(plan))

    @staticmethod
    def insert(db, values):
        db.execute("""INSERT INTO evaluation_plans (payload, search_text)
                      VALUES (%s::json, %s)""", values)
        page_cursor.changed(db, "evaluation_plans")

    def menu(self, params):
        with self.store.transaction() as db:
            return sql_page(db, params, source="evaluation_plans", key="id", search="search_text", search_array=True,
                            order="position DESC", fields="payload", name="name",
                            project=lambda row: row["payload"])

    def uses_dataset(self, identifier):
        with self.store.transaction() as db:
            return db.execute("SELECT 1 FROM evaluation_plans WHERE dataset = %s LIMIT 1",
                              (identifier,)).fetchone() is not None

    def choices(self):
        choices = []
        for spec in catalog(self.root)["datasets"]:
            if spec.get("archived"):
                continue
            counts = dict.fromkeys(SPLITS, 0)
            counts[spec["split"]] = spec["rows"]
            choices.append(dict(id=spec["id"], name=spec["name"], revision=spec["revision"],
                                format=spec["format"], counts=counts))
        return choices

    def selection(self, plan, row):
        validate_plan(plan, preview=row is not None)
        identifier, split = plan["dataset"], plan["split"]
        for spec in catalog(self.root)["datasets"]:
            if spec["id"] == identifier:
                if spec.get("archived"):
                    raise ValueError("参考数据集已归档，请重新选择数据集。")
                if split != spec["split"] or plan["datasetRevision"] != spec["revision"]:
                    raise ValueError("参考数据集版本或划分已变化。")
                if row is not None:
                    return verified_reference(self.root, spec, row), spec["rows"]
                return [trusted_source(self.root, spec)], {}, spec["rows"], spec["sha256"]
        if row is not None:
            return self.datasets.preview(identifier, plan["datasetRevision"], split, row, MAX_DATA_BYTES)
        if self.datasets.active_job(identifier):
            raise ValueError("请等待数据集批量操作完成。")
        path, meta = self.datasets.metadata(identifier)
        if meta.get("archived") or meta["revision"] != plan["datasetRevision"]:
            raise ValueError("数据集已变化，请重新选择数据集。")
        tools = {tool["function"]["name"]: tool for tool in meta.get("tools", [])}
        paths, count = [], 0
        for item in meta["files"].values():
            if item["enabled"] and item["split"] == split:
                if not re.fullmatch("[0-9a-f]{32}[.]jsonl", item["file"]):
                    raise ValueError("数据文件路径无效。")
                paths.append(path / "files" / item["file"])
                count += item["records"]
        if count <= 0:
            raise ValueError("所选划分没有已启用的样本。")
        return paths, tools, count, None

    def read(self, plan, row=None, *, trial=None):
        if row is not None:
            selected, total = self.selection(plan, row)
            return dict(eval_engine.preview(plan, selected, trial=trial), total=total)
        paths, tools, total, approved = self.selection(plan, None)
        data = bytearray()
        number = 0
        for path in paths:
            if path.resolve() != path or not path.is_file():
                raise ValueError("评测数据文件不可用。")
            with path.open("rb") as stream:
                while raw := stream.readline(MAX_RECORD + 1):
                    if len(raw) > MAX_RECORD or not raw.strip() or len(data) + len(raw) + 1 > MAX_DATA_BYTES:
                        raise ValueError("样本为空、单条超过 1 MB 或划分超过 64 MB。")
                    number += 1
                    data.extend(raw)
                    if not raw.endswith(b"\n") and not approved:
                        data.extend(b"\n")
        sha = hashlib.sha256(data).hexdigest()
        if number != total or (approved and sha != approved):
            raise ValueError("数据行数或参考文件摘要不匹配。")
        header = encode(dict(plan=plan, definitions=tools, total=total, datasetSha256=sha))
        if len(header) > 2_000_000:
            raise ValueError("工具定义过大。")
        return header + b"\n" + data

    def save(self, plan):
        validate_plan(plan)
        self.read(plan, 1)
        saved = dict(plan, name=plan["name"].strip(), id=plan["id"] or secrets.token_hex(8),
                     revision=plan["revision"] + 1)
        values = plan_values(saved)
        with self.store.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), hashtext(%s))", (saved["name"],))
            current = db.execute("SELECT revision FROM evaluation_plans WHERE id = %s FOR UPDATE",
                                 (plan["id"],)).fetchone()
            if (plan["id"] and not current) or plan["revision"] != (current["revision"] if current else 0):
                raise ValueError("方案版本已变化，请刷新后重试。")
            if db.execute("SELECT 1 FROM evaluation_plans WHERE name = %s AND id <> %s",
                          (saved["name"], saved["id"])).fetchone():
                raise ValueError("请使用不同的方案名称。")
            self.reserve(state_bytes=len(values[0].encode("utf-8")))
            if current:
                db.execute("""UPDATE evaluation_plans
                              SET payload = %s::json, search_text = %s, position = DEFAULT
                              WHERE id = %s""", (*values, saved["id"]))
                page_cursor.changed(db, "evaluation_plans")
            else:
                self.insert(db, values)
        return saved

    def get(self, identifier, revision):
        return plan_at_revision(self.root, identifier, revision)

    def snapshot(self, identifier, revision):
        return self.read(self.get(identifier, revision))
