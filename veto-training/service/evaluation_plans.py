"""Versioned local evaluation plans with explicit review-data retention."""
import hashlib
import json
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile

from atomic import replace_with_retry
from datasets import MAX_RECORD, SPLITS
import eval_engine

MAX_DATA_BYTES = 64_000_000
MAX_PLANS_BYTES = 1_500_000
MAX_PLAN_BYTES = 128_000
MAX_ROWS = 10_000


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def read_config(path, default):
    if path.resolve() != path:
        raise ValueError("评测配置路径不可用。")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_PLANS_BYTES + 1)
        if len(data) <= MAX_PLANS_BYTES:
            return json.loads(data)
    except FileNotFoundError:
        return default
    except (ValueError, RecursionError):
        pass
    raise ValueError("评测配置损坏或超过大小限制。")


def catalog(root):
    return read_config(root / "config/evaluation-catalog.json", {"datasets": [], "presets": []})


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


def reference_row(root, plan, sha, number):
    for spec in catalog(root)["datasets"]:
        if (spec["id"], spec["revision"], spec["split"], spec["sha256"]) == (
                plan["dataset"], plan["datasetRevision"], plan["split"], sha):
            with trusted_source(root, spec).open("rb") as stream:
                data = stream.read(MAX_DATA_BYTES + 1)
            if len(data) <= MAX_DATA_BYTES and hashlib.sha256(data).hexdigest() == sha:
                return expand(data.split(b"\n")[number - 1], {})
    raise ValueError("原始参考数据集无法核验。")


class EvaluationPlans:
    def __init__(self, root, state, datasets, reserve):
        self.root = root
        self.path = state / "evaluation-plans.json"
        self.datasets = datasets
        self.reserve = reserve

    def list(self):
        config = catalog(self.root)
        choices = []
        for item in self.datasets.catalog():
            if not item["archived"]:
                counts = self.datasets.browse(item["id"], {})["counts"]
                choices.append(dict(item, counts=counts))
        for spec in config["datasets"]:
            counts = dict.fromkeys(SPLITS, 0)
            counts[spec["split"]] = spec["rows"]
            choices.append(dict(id=spec["id"], name=spec["name"], revision=spec["revision"],
                                format=spec["format"], counts=counts))
        return dict(plans=read_config(self.path, []), datasets=choices, presets=config["presets"])

    def selection(self, plan, *, preview):
        validate_plan(plan, preview=preview)
        identifier, split = plan["dataset"], plan["split"]
        for spec in catalog(self.root)["datasets"]:
            if spec["id"] == identifier:
                if split != spec["split"] or plan["datasetRevision"] != spec["revision"]:
                    raise ValueError("参考数据集版本或划分已变化。")
                return [trusted_source(self.root, spec)], {}, spec["rows"], spec["sha256"]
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
        if not 0 < count <= MAX_ROWS:
            raise ValueError("所选划分需包含 1 至 10,000 条启用的样本。")
        return paths, tools, count, None

    def read(self, plan, row=None, *, trial=None):
        paths, tools, total, approved = self.selection(plan, preview=row is not None)
        if row is not None and (type(row) is not int or not 1 <= row <= total):
            raise ValueError("预览行号超出范围。")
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
                    if number == row:
                        selected = expand(raw, tools)
                    data.extend(raw)
                    if not raw.endswith(b"\n") and not approved:
                        data.extend(b"\n")
        sha = hashlib.sha256(data).hexdigest()
        if number != total or (approved and sha != approved):
            raise ValueError("数据行数或参考文件摘要不匹配。")
        if row is not None:
            return dict(eval_engine.preview(plan, selected, trial=trial), total=total)
        header = encode(dict(plan=plan, definitions=tools, total=total, datasetSha256=sha))
        if len(header) > 2_000_000:
            raise ValueError("工具定义过大。")
        return header + b"\n" + data

    def save(self, plan):
        validate_plan(plan)
        self.read(plan, 1)
        plans = read_config(self.path, [])
        current = next((item for item in plans if item["id"] == plan["id"]), None)
        if (plan["id"] and not current) or plan["revision"] != (current["revision"] if current else 0):
            raise ValueError("方案版本已变化，请刷新后重试。")
        saved = dict(plan, name=plan["name"].strip(), id=plan["id"] or secrets.token_hex(8),
                     revision=plan["revision"] + 1)
        others = [item for item in plans if item["id"] != saved["id"]]
        if any(item["name"] == saved["name"] for item in others):
            raise ValueError("请使用不同的方案名称。")
        data = encode([saved, *others])
        if len(data) > MAX_PLANS_BYTES:
            raise ValueError("评测方案已达到容量上限。")
        self.reserve(state_bytes=len(data))
        stream = NamedTemporaryFile(prefix=".evaluation-plans-", dir=self.path.parent, delete=False)
        pending = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            replace_with_retry(pending, self.path)
        finally:
            pending.unlink(missing_ok=True)
        return saved

    def snapshot(self, identifier, revision):
        for plan in read_config(self.path, []):
            if plan["id"] == identifier and type(revision) is int and plan["revision"] == revision:
                return self.read(plan)
        raise ValueError("请保存方案并确认当前版本。")
