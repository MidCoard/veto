"""Managed JSONL dataset files; immutable training exports are derived from enabled files."""
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import struct
import tempfile
import threading
from functools import wraps
from pathlib import Path

from atomic import replace_with_retry
import dataset_index
from store import database

SPLITS = ("train", "validation", "test")
MAX_BYTES = 300_000_000
MAX_RECORD = 1_000_000
SHARD_RECORDS = 1000
SHARD_BYTES = 32_000_000
FILE_NAMES = {"train": "训练.jsonl", "validation": "验证.jsonl", "test": "测试.jsonl"}
DATASET_ID = re.compile(r"[0-9a-f]{16}")
PURGE_PENDING = re.compile(r"purge-([0-9a-f]{16})-([0-9]+)\.pending")
PURGE_ENTRIES = {
    "dataset": (r"dataset\.(?:json|tmp)", ((r"files", "files"), (r"exports", "exports"))),
    "files": (r"[0-9a-f]{32}\.(?:jsonl|tmp)", ()),
    "exports": (r"(?!)", ((r"[0-9]+-[0-9a-f]{8}(?:\.pending)?", "snapshot"),)),
    "snapshot": (r"manifest\.(?:json|tmp)|(?:train|validation|test)\.jsonl", ()),
}


def checked_entry(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("数据集目录含链接或重解析点，不能永久删除。")
    return info


def check_purge_tree(path, volume, kind="dataset"):
    info = checked_entry(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != volume:
        raise ValueError("数据集目录不在受管存储内，不能永久删除。")
    files, directories = PURGE_ENTRIES[kind]
    for entry in path.iterdir():
        info = checked_entry(entry)
        if stat.S_ISDIR(info.st_mode):
            subkind = next((label for pattern, label in directories if re.fullmatch(pattern, entry.name)), None)
            if subkind is not None:
                check_purge_tree(entry, volume, subkind)
                continue
        elif (re.fullmatch(files, entry.name) and stat.S_ISREG(info.st_mode)
                and info.st_dev == volume and info.st_nlink == 1):
            continue
        raise ValueError("数据集目录含非受管内容，不能永久删除。")


def purge_identity(path):
    info = checked_entry(path)
    return f"{info.st_dev}:{info.st_ino}\n".encode("ascii")


def write(path, value):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > (32_000_000 if path.name == "dataset.json" else MAX_RECORD):
        if path.name == "dataset.json":
            raise ValueError("数据集目录信息超过 32 MB，未保存更改。")
        raise ValueError("单条样本不能超过 1 MB。")
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    replace_with_retry(tmp, path)


def read(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("不支持链接文件。")
    if path.stat().st_size > (32_000_000 if path.name == "dataset.json" else MAX_RECORD):
        raise ValueError("文件超过读取上限。")
    return json.loads(path.read_text(encoding="utf-8"))


def json_empty_call(message):
    if message.get("role") != "assistant" or not isinstance(message.get("content"), str):
        return False
    try:
        return json.loads(message["content"]) == {"tool_calls": []}
    except ValueError:
        return False


def normalize_native(record, migrate_empty=False):
    for message in record.get("messages", []):
        if message.get("role") != "assistant":
            continue
        if migrate_empty and json_empty_call(message):
            message["content"] = ""
        if migrate_empty and message.get("tool_calls") == []:
            del message["tool_calls"]
    definitions = record.pop("tools", [])
    references = record.get("tool_refs", [])
    if not isinstance(definitions, list) or not isinstance(references, list):
        raise ValueError("工具引用必须是名称数组。")
    for tool in definitions:
        function = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
            raise ValueError("工具定义需要函数名称。")
        if function["name"] not in references:
            references.append(function["name"])
    record["tool_refs"] = references
    return definitions


def merge_definitions(meta, definitions):
    tools = meta.setdefault("tools", [])
    by_name = {tool["function"]["name"]: tool for tool in tools}
    for tool in definitions:
        function = tool["function"]
        if not isinstance(function.get("parameters", {}), dict):
            raise ValueError("工具参数结构必须是 JSON 对象。")
        existing = by_name.get(function["name"])
        if existing is not None and existing != tool:
            raise ValueError(f"工具 {function['name']} 存在不同定义。")
        if existing is None:
            tools.append(tool)
            by_name[function["name"]] = tool


def valid(record):
    if not isinstance(record, dict):
        raise ValueError("样本必须是 JSON 对象。")
    if isinstance(record.get("messages"), list) and isinstance(record.get("tool_refs"), list):
        messages = record["messages"]
        references = record["tool_refs"]
        if record.get("assistant_loss", "all") not in ("all", "last"):
            raise ValueError("assistant_loss 必须为 all 或 last。")
        if any(not isinstance(name, str) or not name.strip() for name in references) or len(set(references)) != len(references):
            raise ValueError("工具引用必须是不同的工具名称。")
        if not messages:
            raise ValueError("工具调用样本需要至少一条消息，并以 assistant 消息结束。")
        if not isinstance(messages[-1], dict) or messages[-1].get("role") != "assistant":
            raise ValueError("工具调用样本需要至少一条消息，并以 assistant 消息结束。")
        for message in messages:
            if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant", "tool"):
                raise ValueError("消息需要 system、user、assistant 或 tool 角色。")
            if not isinstance(message.get("content"), str) and message.get("content") is not None:
                raise ValueError("消息内容必须是文本。")
            if message["role"] == "tool" and not isinstance(message.get("tool_call_id"), str):
                raise ValueError("tool 消息需要 tool_call_id。")
            calls = message.get("tool_calls", [])
            if not isinstance(calls, list):
                raise ValueError("tool_calls 必须是数组。")
            if json_empty_call(message):
                raise ValueError("无工具调用时 content 应为空文本，并省略 tool_calls。")
            if message["role"] == "assistant" and "tool_calls" in message and not calls:
                raise ValueError("无工具调用时请省略 tool_calls 字段。")
            for call in calls:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
                    raise ValueError("工具调用需要函数名称。")
                if function["name"] not in references:
                    raise ValueError("工具调用必须引用数据集中的工具定义。")
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        raise ValueError("工具参数必须是 JSON 对象。") from None
                if not isinstance(arguments, dict):
                    raise ValueError("工具参数必须是 JSON 对象。")
        return "native_tools"
    if isinstance(record.get("instruction"), str) and isinstance(record.get("output"), str):
        return "instruction"
    raise ValueError("需要 instruction/output 或 messages/tool_refs 字段。")


def prepare_record(meta, record):
    if meta["format"] == "native_tools" and isinstance(record, dict):
        merge_definitions(meta, normalize_native(record))
    format = valid(record)
    if format != meta["format"]:
        raise ValueError("样本结构不匹配。")
    if format == "native_tools":
        known = {tool["function"]["name"] for tool in meta.get("tools", [])}
        if any(name not in known for name in record["tool_refs"]):
            raise ValueError("样本引用了数据集中不存在的工具。")


def remove_tree(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("不支持链接目录。")
    if path.exists():
        shutil.rmtree(path)


def reframe(record, prefix, suffix, instruction):
    """Only the operator's fixed text may cross into the system message."""
    if valid(record) != "native_tools":
        raise ValueError("需要原生工具调用样本。")
    messages = record["messages"]
    if (len(messages) < 3 or messages[0]["role"] != "system" or messages[1]["role"] != "user"
            or not all(isinstance(message.get("content"), str) for message in messages[:2])
            or any(message["role"] == "system" for message in messages[2:])):
        raise ValueError("需要以一条系统消息和一条用户消息开头。")
    content = messages[1]["content"]
    end = len(content) - len(suffix)
    if end < len(prefix) or not content.startswith(prefix) or not content.endswith(suffix):
        raise ValueError("用户消息与模板首尾不匹配，请检查空格和换行。")
    messages[1]["content"] = content[len(prefix):end]
    messages[0]["content"] += "\n" + instruction


def synchronized(method):
    @wraps(method)
    def invoke(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return invoke


class Datasets:
    def __init__(self, root, reserve=lambda size: None, *, project_root=None):
        self.root = root
        self.project_root = project_root if project_root is not None else root
        self.reserve = reserve
        self.jobs = {}
        self.lock = threading.RLock()
        self.stopping = False
        self.index_dirty = set()

    def stage_index(self, db, path, identifier, meta):
        dataset_index.stage(db, path, identifier, meta, SPLITS, MAX_RECORD, self.signature)

    def publish(self, path, meta, destination=None):
        identifier = path.name if destination is None else destination.name
        with database(self.project_root).transaction() as db:
            self.stage_index(db, path, identifier, meta)
            write(path / "dataset.json", meta)
            if destination is not None:
                path.rename(destination)
            # If PostgreSQL commit fails or its acknowledgement is lost, keep
            # the new shards and reconcile this manifest before another read.
            self.index_dirty.add(identifier)
        self.index_dirty.discard(identifier)

    def repair_index(self):
        if not self.index_dirty:
            return
        with database(self.project_root).transaction() as db:
            for identifier in self.index_dirty:
                path = self.root / identifier
                if (path / "dataset.json").exists():
                    actual, meta = self.metadata(identifier)
                    self.stage_index(db, actual, identifier, meta)
                else:
                    db.execute("DELETE FROM managed_datasets WHERE id = %s", (identifier,))
        self.index_dirty.clear()

    def shard(self, records, name, split, enabled):
        chunks, data, count = [], bytearray(), 0
        for record in records:
            line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(line) > MAX_RECORD + 1:
                raise ValueError("单条样本超过 1 MB。")
            if count and (count >= SHARD_RECORDS or len(data) + len(line) > SHARD_BYTES):
                chunks.append(bytes(data))
                data.clear()
                count = 0
            data.extend(line)
            count += 1
        if data:
            chunks.append(bytes(data))
        files = {}
        total = len(chunks)
        for index, content in enumerate(chunks, 1):
            identifier, filename = secrets.token_hex(8), secrets.token_hex(16) + ".jsonl"
            files[identifier] = dict(file=filename, name=name if total == 1 else f"{name} · {index}/{total}",
                                     split=split, enabled=enabled, records=0, bytes=len(content), content=content)
        return files

    @synchronized
    def recover(self):
        for pending in self.root.glob("derive-*.pending"):
            if re.fullmatch(r"derive-[0-9a-f]{16}\.pending", pending.name):
                remove_tree(pending)
        seen = []
        for metadata in self.metadata_files():
            path = self.directory(metadata.parent.name)
            seen.append(path.name)
            meta = read(metadata)
            if "samples" in meta:
                groups = {}
                if not (path / "migration.json").exists():
                    for item in meta["samples"].values():
                        record = read(path / "samples" / item["file"])
                        if meta["format"] == "native_tools":
                            merge_definitions(meta, normalize_native(record, True))
                        key = (item["split"], not item.get("deleted", False),
                               FILE_NAMES[item["split"]] + ("（已停用）" if item.get("deleted") else ""))
                        groups.setdefault(key, []).append(record)
                    if meta["format"] == "native_tools":
                        meta["version"] = 5
                        meta["revision"] += 1
                self.replace_shards(path, meta, groups)
            else:
                self.clean_unreferenced(path, meta)
                remove_tree(path / "samples")
                native_upgrade = meta["format"] == "native_tools" and meta.get("version", 2) < 5
                oversized = [item for item in meta["files"].values()
                             if item["records"] > SHARD_RECORDS or item["bytes"] > SHARD_BYTES]
                if native_upgrade or oversized:
                    selected = list(meta["files"].values()) if native_upgrade else oversized
                    groups = {}
                    if not (path / "migration.json").exists():
                        for item in selected:
                            with (path / "files" / item["file"]).open(encoding="utf-8") as stream:
                                records = [json.loads(line) for line in stream if line.strip()]
                            if native_upgrade:
                                for record in records:
                                    merge_definitions(meta, normalize_native(record, True))
                            groups[(item["split"], item["enabled"], item["name"])] = records
                        if native_upgrade:
                            meta["version"] = 5
                            meta["revision"] += 1
                    self.replace_shards(path, meta, groups, [item["file"] for item in selected])
                journal = path / "migration.json"
                if journal.exists():
                    remove_tree(Path(read(journal)["staging"]))
                    journal.unlink()
            with database(self.project_root).transaction() as db:
                self.stage_index(db, path, path.name, read(metadata))
        with database(self.project_root).transaction() as db:
            db.execute("DELETE FROM managed_datasets WHERE NOT id = ANY(%s)", (seen,))
        self.index_dirty.clear()

    def replace_shards(self, path, meta, groups, remove=()):
        journal = path / "migration.json"
        if journal.exists():
            recovery = read(journal)
            staging, files = Path(recovery["staging"]), recovery["files"]
            if meta["format"] == "native_tools" and "tools" in recovery:
                meta["tools"] = recovery["tools"]
                meta["revision"] = recovery["revision"]
                meta["version"] = recovery["version"]
        else:
            source_bytes = sum(len(json.dumps(record, ensure_ascii=False, separators=(",", ":"))) + 1
                               for records in groups.values() for record in records)
            staging = Path(tempfile.gettempdir()) / "veto-dataset-migration" / path.name
            remove_tree(staging)
            staging.mkdir(parents=True)
            if shutil.disk_usage(staging.parent).free < source_bytes + 64_000_000:
                raise ValueError("迁移暂存空间不足。")
            files = {}
            for (split, enabled, name), records in groups.items():
                for identifier, item in self.shard(records, name, split, enabled).items():
                    content = item.pop("content")
                    with (staging / item["file"]).open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    item["records"] = content.count(b"\n")
                    files[identifier] = item
            journal_data = {"staging": str(staging), "files": files}
            if meta["format"] == "native_tools":
                journal_data.update(tools=meta.get("tools", []), revision=meta["revision"], version=5)
            write(journal, journal_data)
        if "samples" in meta:
            remove_tree(path / "samples")
        else:
            for filename in remove:
                (path / "files" / filename).unlink(missing_ok=True)
        target = path / "files"
        target.mkdir(exist_ok=True)
        for item in files.values():
            destination = target / item["file"]
            if not destination.is_file() or destination.stat().st_size != item["bytes"]:
                shutil.copyfile(staging / item["file"], destination)
            with destination.open("r+b") as stream:
                os.fsync(stream.fileno())
            (staging / item["file"]).unlink(missing_ok=True)
        migrated = {key: value for key, value in meta.items() if key != "samples"}
        migrated["files"] = files if "samples" in meta else {
            **{key: item for key, item in meta["files"].items() if item["file"] not in remove}, **files}
        migrated["version"] = 5 if meta["format"] == "native_tools" else 2
        write(path / "dataset.json", migrated)
        remove_tree(staging)
        journal.unlink(missing_ok=True)

    def clean_unreferenced(self, path, meta):
        referenced = {item["file"] for item in meta["files"].values()}
        directory = path / "files"
        if directory.is_symlink() or directory.is_junction():
            raise ValueError("不支持链接目录。")
        if not directory.exists():
            return
        for file in directory.iterdir():
            if file.is_symlink() or file.is_junction():
                raise ValueError("不支持链接文件。")
            if (file.suffix in (".jsonl", ".tmp") and len(file.stem) == 32
                    and all(c in "0123456789abcdef" for c in file.stem)
                    and file.name not in referenced):
                file.unlink()

    def directory(self, identifier):
        if not isinstance(identifier, str) or not DATASET_ID.fullmatch(identifier):
            raise ValueError("数据集 ID 无效。")
        path = self.root / identifier
        if path.is_symlink() or path.is_junction() or not (path / "dataset.json").is_file():
            raise ValueError("数据集不存在。")
        return path

    def metadata_files(self):
        return (path for path in sorted(self.root.glob("*/dataset.json")) if DATASET_ID.fullmatch(path.parent.name))

    @synchronized
    def summary(self, identifier):
        self.repair_index()
        with database(self.project_root).transaction() as db:
            return self.indexed_dataset(db, identifier)

    @synchronized
    def menu(self, params, extra=()):
        self.repair_index()
        with database(self.project_root).transaction() as db:
            return dataset_index.menu(db, params, extra)

    @synchronized
    def default_dataset(self, format):
        self.repair_index()
        with database(self.project_root).transaction() as db:
            rows = db.execute(f"""
                SELECT {dataset_index.DATASET_FIELDS}
                FROM managed_datasets WHERE NOT archived AND format = %s ORDER BY id LIMIT 2
                """, (format,)).fetchall()
        return rows[0] if len(rows) == 1 else None

    @synchronized
    def create(self, name, format):
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or "\0" in name
                or format not in ("instruction", "native_tools")):
            raise ValueError("请填写名称并选择样本结构。")
        identifier = secrets.token_hex(8)
        path = self.root / f"derive-{identifier}.pending"
        (path / "files").mkdir(parents=True)
        try:
            self.publish(path, dict(version=5 if format == "native_tools" else 2, name=name.strip(),
                                    format=format, revision=0, files={}, tools=[]), self.root / identifier)
        finally:
            remove_tree(path)
        return identifier

    def metadata(self, identifier):
        path = self.directory(identifier)
        return path, read(path / "dataset.json")

    def purge_volume(self):
        for directory in (self.root, *self.root.parents):
            checked_entry(directory)
        if self.root.resolve() != self.root.absolute():
            raise ValueError("数据集存储路径含链接，不能永久删除。")
        return checked_entry(self.root).st_dev

    def check_purge_intent(self, pending, intent):
        try:
            info = checked_entry(intent)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 100:
                with intent.open("rb") as stream:
                    if stream.read(101) == purge_identity(pending):
                        return
        except FileNotFoundError:
            pass
        raise ValueError("找不到对应的永久删除确认记录，已保留暂存目录。")

    def finish_purge(self, pending, original, volume, detach_references):
        intent = pending.with_suffix(".intent")
        self.check_purge_intent(pending, intent)
        check_purge_tree(pending, volume)
        detach_references(original)
        shutil.rmtree(pending)
        intent.unlink()

    @synchronized
    def recover_purges(self, require_unused, detach_references):
        for intent in self.root.glob("purge-*.intent"):
            pending = intent.with_suffix(".pending")
            if match := PURGE_PENDING.fullmatch(pending.name):
                original = self.root / match[1]
                try:
                    volume = self.purge_volume()
                    try:
                        original.lstat()
                    except FileNotFoundError:
                        pass
                    else:
                        if pending.exists():
                            raise ValueError("Original dataset path still exists.")
                        # A shutdown before detach leaves the selected dataset untouched.
                        self.check_purge_intent(original, intent)
                        intent.unlink()
                        continue
                    if not pending.exists():
                        continue
                    require_unused(original)
                    self.finish_purge(pending, original, volume, detach_references)
                except (OSError, ValueError) as error:
                    logging.warning("Dataset %s purge cleanup is pending: %s", match[1], error)

    def referenced_by_dataset(self, target):
        for metadata in self.metadata_files():
            sibling = metadata.parent
            if sibling == target:
                continue
            if sibling.resolve().is_relative_to(target) or (sibling / "files").resolve().is_relative_to(target):
                return True
            try:
                if any((sibling / "files" / item["file"]).resolve().is_relative_to(target)
                       for item in read(metadata)["files"].values()):
                    return True
            except (AttributeError, KeyError, TypeError, RuntimeError) as error:
                raise ValueError("无法验证其他数据集的文件引用，请检查数据集存储目录。") from error
        return False

    @synchronized
    def purge(self, identifier, payload, require_unused, detach_references):
        if payload.get("confirmed") is not True:
            raise ValueError("请确认永久删除数据集。")
        revision = payload.get("datasetRevision")
        if type(revision) is not int or revision < 0:
            raise ValueError("数据集已变化，请刷新后重试。")
        if not isinstance(identifier, str) or not DATASET_ID.fullmatch(identifier):
            raise ValueError("数据集 ID 无效。")
        if self.active_job(identifier):
            raise ValueError("批量定义任务正在执行，请完成后重试。")
        original = self.root / identifier
        pending = self.root / f"purge-{identifier}-{revision}.pending"
        intent = pending.with_suffix(".intent")
        try:
            volume = self.purge_volume()
            if pending.exists() or pending.is_symlink() or pending.is_junction():
                if original.exists() or original.is_symlink() or original.is_junction():
                    raise ValueError("数据集有冲突的删除记录，请检查数据集存储目录。")
                self.check_purge_intent(pending, intent)
                require_unused(original)
            else:
                path = self.directory(identifier)
                check_purge_tree(path, volume)
                meta = read(path / "dataset.json")
                if revision != meta["revision"]:
                    raise ValueError("数据集已变化，请刷新后重试。")
                if meta.get("archived") is not True:
                    raise ValueError("请先归档此数据集。")
                require_unused(path)
                if intent.exists():
                    self.check_purge_intent(path, intent)
                else:
                    with intent.open("xb") as stream:
                        stream.write(purge_identity(path))
                        stream.flush()
                        os.fsync(stream.fileno())
                try:
                    path.rename(pending)
                except OSError:
                    intent.unlink(missing_ok=True)
                    raise
        except OSError as error:
            raise ValueError("无法移出数据集，请检查目录权限或关闭占用文件的程序后重试。") from error
        self.index_dirty.add(identifier)
        self.repair_index()
        try:
            self.finish_purge(pending, original, volume, detach_references)
        except (OSError, ValueError) as error:
            logging.warning("Dataset %s purge cleanup is pending: %s", identifier, error)
            return {"deleted": False, "cleanupPending": True,
                    "message": "数据集已移出归档列表，文件清理尚未完成。请关闭占用文件的程序后重启 Trainer，让服务继续清理。"}
        return {"deleted": True}

    @synchronized
    def snapshot_owner(self, training, validation):
        if training.name != "train.jsonl" or validation.name != "validation.jsonl" or training.parent != validation.parent:
            return None
        folder = training.parent
        try:
            identifier, exports, revision = folder.relative_to(self.root).parts
            if exports != "exports" or not re.fullmatch(r"\d+-[0-9a-f]{8}", revision):
                return None
            dataset = self.directory(identifier)
            manifest = folder / "manifest.json"
            for path in (dataset / "exports", folder, manifest, training, validation):
                if path.is_symlink() or path.is_junction():
                    return None
            if not all(path.is_file() for path in (manifest, training, validation)):
                return None
            stamp = self.snapshot_stamp(manifest)
        except (OSError, ValueError):
            return None

        self.repair_index()
        with database(self.project_root).transaction() as db:
            known = db.execute("""
                SELECT stamp FROM managed_snapshots WHERE dataset = %s AND snapshot = %s
                """, (identifier, revision)).fetchone()
            if known and known["stamp"] == stamp:
                return identifier
            try:
                exported = read(manifest)
                counts = exported["counts"]
                verified = (exported["dataset"] == identifier
                            and exported["revision"] == int(revision.split("-", 1)[0])
                            and all(type(counts[split]) is int and counts[split] > 0
                                    for split in ("train", "validation"))
                            and self.snapshot_stamp(manifest) == stamp)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                return None
            if verified:
                self.index_snapshot(db, identifier, revision, stamp)
                return identifier
            return None

    def snapshot_stamp(self, manifest):
        info = manifest.stat()
        return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"

    def index_snapshot(self, db, identifier, revision, stamp):
        db.execute("""
            INSERT INTO managed_snapshots (dataset, snapshot, stamp) VALUES (%s, %s, %s)
            ON CONFLICT (dataset, snapshot) DO UPDATE SET stamp = excluded.stamp
            """, (identifier, revision, stamp))

    @synchronized
    def browse(self, identifier, payload):
        self.repair_index()
        query = str(payload.get("query", "")).casefold()
        split = payload.get("split", "") or ""
        page = max(0, int(payload.get("page", 0)))
        where = """
            dataset = %s AND (%s = '' OR split = %s)
            AND (strpos(search_text, %s) > 0 OR strpos(id, %s) > 0)
            """
        args = (identifier, split, split, query, query)
        with database(self.project_root).transaction() as db:
            summary = self.indexed_dataset(db, identifier)
            stats = {field: summary[field] for field in ("counts", "disabled", "revision")}
            if "\0" in query or not isinstance(split, str) or "\0" in split:
                return dict(rows=[], total=0, **stats)
            total = db.execute(f"SELECT count(*) AS total FROM managed_files WHERE {where}", args).fetchone()["total"]
            start = page * 20
            rows = db.execute(f"""
                SELECT id, name, split, enabled, records, bytes FROM managed_files
                WHERE {where} ORDER BY ordinal, id LIMIT 20 OFFSET %s
                """, (*args, start)).fetchall() if start < total else []
        return dict(rows=rows, total=total, **stats)

    @synchronized
    def preview(self, identifier, revision, split, number, limit):
        self.repair_index()
        if self.active_job(identifier):
            raise ValueError("请等待数据集批量操作完成。")
        with database(self.project_root).transaction() as db:
            dataset = self.indexed_dataset(db, identifier)
            if dataset["archived"] or dataset["revision"] != revision:
                raise ValueError("数据集已变化，请重新选择数据集。")
            total = dataset["counts"][split]
            if not total:
                raise ValueError("所选划分没有已启用的样本。")
            if type(number) is not int or not 1 <= number <= total:
                raise ValueError("预览行号超出范围。")
            item = db.execute("""
                SELECT id, records + %s - last_row - 1 AS idx, size FROM (
                    SELECT id, records, sum(records) OVER (ORDER BY ordinal, id) AS last_row,
                           sum(bytes) OVER () AS size FROM managed_files
                    WHERE dataset=%s AND split=%s AND enabled
                ) files WHERE last_row >= %s ORDER BY last_row LIMIT 1
                """, (number, identifier, split, number)).fetchone()
            if not item or item["size"] > limit:
                raise ValueError("数据文件缺失或划分超过评测容量。")
            record = self.record(identifier, item["id"], item["idx"])["record"]
            if "tool_refs" in record:
                names = record.pop("tool_refs")
                definitions = {row["name"]: json.loads(row["definition"])
                               for row in db.execute("""SELECT name, definition FROM managed_tools
                                                     WHERE dataset=%s AND name=ANY(%s)""", (identifier, names))}
                if any(name not in definitions for name in names):
                    raise ValueError("样本引用了不存在的工具。")
                record["tools"] = [definitions[name] for name in names]
            return record, total

    @synchronized
    def record(self, identifier, sample, index):
        self.repair_index()
        if not isinstance(sample, str):
            raise ValueError("文件不存在。")
        if type(index) is not int or not 0 <= index < SHARD_RECORDS:
            raise ValueError("样本序号无效。")
        with database(self.project_root).transaction() as db:
            self.indexed_dataset(db, identifier)
            item = db.execute("""
                SELECT f.name, f.filename, f.split, f.enabled, f.records, f.bytes,
                       substring(o.offsets FROM %s FOR 8) AS offset
                FROM managed_files f JOIN managed_offsets o ON (f.dataset, f.id) = (o.dataset, o.file_id)
                WHERE f.dataset = %s AND f.id = %s
                """, (index * 8 + 1, identifier, sample)).fetchone()
        if item is None:
            raise ValueError("文件不存在。")
        if len(item["offset"]) != 8 or index >= item["records"]:
            raise ValueError("样本序号无效。")
        position, length = struct.unpack(">II", item["offset"])
        path = self.directory(identifier) / "files" / item["filename"]
        if (path.parent.is_symlink() or path.parent.is_junction() or path.is_symlink() or path.is_junction()
                or path.stat().st_size != item["bytes"] or length > MAX_RECORD + 1):
            raise ValueError("数据文件路径无效或内容已变化。")
        with path.open("rb") as stream:
            stream.seek(position)
            raw = stream.read(length)
        if len(raw) != length:
            raise ValueError("数据文件内容已变化，请刷新后重试。")
        return {"name": item["name"], "record": json.loads(raw), "index": index, "total": item["records"],
                "split": item["split"], "enabled": item["enabled"]}

    def indexed_dataset(self, db, identifier):
        if not isinstance(identifier, str) or not DATASET_ID.fullmatch(identifier):
            raise ValueError("数据集 ID 无效。")
        row = db.execute(f"SELECT {dataset_index.DATASET_FIELDS}, counts, disabled FROM managed_datasets WHERE id = %s",
                         (identifier,)).fetchone()
        if row is None:
            raise ValueError("数据集不存在。")
        return row

    def signature(self, function):
        return hashlib.sha256(json.dumps(function, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def job_view(self, job):
        return {key: value for key, value in job.items() if key not in ("thread", "function")}

    def active_job(self, identifier):
        return next((job for job in self.jobs.values() if job["dataset"] == identifier and job["status"] == "running"), None)

    @synchronized
    def tool_groups(self, identifier, payload):
        self.repair_index()
        mode = payload.get("mode", "definitions")
        if mode == "references":
            exclude = payload.get("exclude", [])
            if not isinstance(exclude, list) or any(not isinstance(name, str) for name in exclude):
                raise ValueError("已选引用必须是工具名称数组。")
        elif mode != "definitions":
            raise ValueError("工具列表类型无效。")
        active = self.active_job(identifier)
        if mode == "definitions" and active and payload.get("selected", "") == "":
            payload = {**payload, "selected": active["signature"]}
        with database(self.project_root).transaction() as db:
            meta = self.indexed_dataset(db, identifier)
            page = dataset_index.tool_page(db, identifier, payload, mode)
            if mode == "definitions":
                references = db.execute("""
                    SELECT coalesce(sum(count), 0)::bigint AS total FROM managed_tools WHERE dataset = %s
                    """, (identifier,)).fetchone()["total"]
                page.update(referenceCount=references, activeJob=self.job_view(active) if active else None,
                            revision=meta["revision"])
        return page

    @synchronized
    def add_tool(self, identifier, payload):
        self.repair_index()
        if self.active_job(identifier):
            raise ValueError("批量定义任务正在执行，请完成后重试。")
        path, meta = self.metadata(identifier)
        if payload.get("datasetRevision") != meta["revision"]:
            raise ValueError("数据集已变化，请刷新后重试。")
        if meta.get("archived"):
            raise ValueError("请先恢复此数据集。")
        if meta["format"] != "native_tools":
            raise ValueError("只有工具调用数据集支持工具定义。")
        function = payload.get("function")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
            raise ValueError("工具定义需要函数名称。")
        function["name"] = function["name"].strip()
        if any(tool["function"]["name"] == function["name"] for tool in meta.get("tools", [])):
            raise ValueError("工具名称已存在。")
        self.reserve(64_000_000)
        merge_definitions(meta, [{"type": "function", "function": function}])
        meta["revision"] += 1
        self.publish(path, meta)
        return {"revision": meta["revision"]}

    @synchronized
    def start_bulk(self, identifier, payload):
        self.repair_index()
        path, meta = self.metadata(identifier)
        if payload.get("datasetRevision") != meta["revision"]:
            raise ValueError("数据集已变化，请刷新后重试。")
        if meta.get("archived"):
            raise ValueError("请先恢复此数据集。")
        if meta["format"] != "native_tools":
            raise ValueError("只有工具调用数据集支持批量定义。")
        function = payload.get("function")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
            raise ValueError("工具定义需要函数名称。")
        if not isinstance(function.get("parameters", {}), dict):
            raise ValueError("工具参数结构必须是 JSON 对象。")
        signature = payload.get("signature")
        original = next((tool["function"] for tool in meta["tools"]
                         if self.signature(tool["function"]) == signature), None)
        if original is None:
            raise ValueError("工具定义分组不存在或已变化。")
        if function["name"] != original["name"]:
            raise ValueError("共享定义的工具名称不能修改，以免样本引用失效。")
        if self.stopping:
            raise ValueError("服务正在停止。")
        if self.active_job(identifier):
            raise ValueError("已有批量定义任务正在执行。")
        self.reserve(64_000_000)
        job = {"id": secrets.token_hex(8), "dataset": identifier, "signature": signature, "function": function,
               "resultSignature": self.signature(function),
               "status": "running", "processed": 0, "total": 1, "updated": 0,
               "revision": meta["revision"], "error": None, "thread": None}
        self.jobs[job["id"]] = job
        job["thread"] = threading.Thread(target=self.run_bulk, args=(job, path, meta), daemon=True,
                                         name=f"veto-dataset-bulk-{job['id']}")
        job["thread"].start()
        return self.job_view(job)

    @synchronized
    def run_bulk(self, job, path, meta):
        try:
            for tool in meta["tools"]:
                if self.signature(tool["function"]) == job["signature"]:
                    tool["function"] = job["function"]
                    break
            else:
                raise ValueError("工具定义已变化，请刷新后重试。")
            meta["revision"] += 1
            self.publish(path, meta)
            job["updated"] = 1
            job["processed"] = 1
        except BaseException as error:
            job["status"] = "failed"
            job["error"] = str(error)
            return
        job["status"] = "completed"

    @synchronized
    def bulk_status(self, payload):
        job = self.jobs.get(payload.get("job"))
        if job is None:
            raise ValueError("批量任务不存在。")
        return self.job_view(job)

    def close(self):
        with self.lock:
            self.stopping = True
            workers = [job["thread"] for job in self.jobs.values() if job["status"] == "running"]
        for worker in workers:
            worker.join(timeout=5)

    def derive(self, path, meta, payload, preview):
        template, instruction = payload.get("template"), payload.get("instruction")
        if meta["format"] != "native_tools":
            raise ValueError("仅工具调用数据集支持按消息模板创建副本。")
        if not isinstance(template, str) or template.count("{{input}}") != 1 or len(template) > 32_000:
            raise ValueError("原模板必须包含一个 {{input}}，最多 32,000 字。")
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 32_000:
            raise ValueError("请填写追加的系统指令，最多 32,000 字。")
        prefix, suffix = template.split("{{input}}")
        counts = {"train": 0, "validation": 0}
        files = [item for item in meta["files"].values() if item["enabled"] and item["split"] in counts]
        if not files:
            raise ValueError("没有启用的训练或验证文件。")
        name = payload.get("name")
        if not preview:
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or any(ord(c) < 32 for c in name):
                raise ValueError("请输入 1–80 个字符的副本名称。")
        tools = {tool["function"]["name"] for tool in meta["tools"]}
        first, total = None, 0
        result = {}
        identifier = secrets.token_hex(8)
        pending = self.root / f"derive-{identifier}.pending"
        if not preview:
            pending.mkdir()
        try:
            if not preview:
                (pending / "files").mkdir()
            for item in files:
                file = path / "files" / item["file"]
                if (not re.fullmatch(r"[0-9a-f]{32}\.jsonl", item["file"]) or file.resolve() != file
                        or file.stat().st_size != item["bytes"] or item["bytes"] > SHARD_BYTES):
                    raise ValueError("源文件已变化或路径无效。")
                rows = []
                with file.open("rb") as stream:
                    while raw := stream.readline(MAX_RECORD + 2):
                        if len(raw) > MAX_RECORD + 1:
                            raise ValueError("单条样本超过 1 MB。")
                        if not raw.strip():
                            continue
                        if len(rows) >= SHARD_RECORDS:
                            raise ValueError("文件记录数超过分片限制。")
                        row = json.loads(raw)
                        try:
                            reframe(row, prefix, suffix, instruction)
                            if not tools.issuperset(row["tool_refs"]):
                                raise ValueError("样本引用了未知工具。")
                        except ValueError as error:
                            raise ValueError(f"{item['name']} 第 {len(rows) + 1} 条。{error}") from error
                        if first is None:
                            first = dict(system=row["messages"][0]["content"], user=row["messages"][1]["content"])
                        rows.append(row)
                if len(rows) != item["records"]:
                    raise ValueError("文件记录数已变化，请刷新后重试。")
                counts[item["split"]] += len(rows)
                shards = self.shard(rows, item["name"], item["split"], True)
                shard_bytes = sum(entry["bytes"] for entry in shards.values())
                total += shard_bytes
                if total > MAX_BYTES:
                    raise ValueError("训练副本超过 300 MB。")
                if not preview:
                    self.reserve(shard_bytes)
                for key, entry in shards.items():
                    data = entry.pop("content")
                    entry["records"] = data.count(b"\n")
                    if not preview:
                        with (pending / "files" / entry["file"]).open("xb") as output:
                            output.write(data)
                            output.flush()
                            os.fsync(output.fileno())
                    result[key] = entry
            if first is None:
                raise ValueError("没有可复制的样本。")
            if preview:
                return dict(first, counts=counts)
            self.reserve(32_000_000)
            self.publish(pending, dict(version=5, name=name.strip(), format="native_tools", revision=1,
                                       files=result, tools=meta["tools"]), self.root / identifier)
            return dict(id=identifier, revision=1)
        finally:
            if not preview:
                remove_tree(pending)

    @synchronized
    def mutate(self, identifier, operation, payload, source=None):
        self.repair_index()
        if self.active_job(identifier):
            raise ValueError("批量定义任务正在执行，请完成后重试。")
        path, meta = self.metadata(identifier)
        if payload.get("datasetRevision") != meta["revision"]:
            raise ValueError("数据集已变化，请刷新后重试。")
        if operation in ("rename", "archive", "restore_dataset"):
            if operation == "rename":
                name = payload.get("name")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or any(ord(c) < 32 for c in name):
                    raise ValueError("请输入 1–80 个字符的名称。")
                meta["name"] = name.strip()
            else:
                meta["archived"] = operation == "archive"
            self.reserve(64_000_000)
            meta["revision"] += 1
            self.publish(path, meta)
            return {"revision": meta["revision"]}
        if meta.get("archived"):
            raise ValueError("请先恢复此数据集。")
        if operation in ("derive_preview", "derive"):
            return self.derive(path, meta, payload, operation == "derive_preview")
        if operation == "import":
            if source is None or not source.is_file() or source.stat().st_size > MAX_BYTES:
                raise ValueError("请选择不超过 300 MB 的 JSONL 文件。")
            source_limit = source.stat().st_size
            self.reserve(source_limit + 64_000_000)
        elif operation in ("save", "update_record"):
            self.reserve(MAX_RECORD + 64_000_000)
        created, obsolete = [], []
        try:
            if operation in ("save", "import"):
                split = payload.get("split")
                if split not in SPLITS:
                    raise ValueError("数据划分无效。")
                if operation == "save":
                    record = payload.get("record")
                    use_all_tools = payload.get("useAllTools", False)
                    if not isinstance(use_all_tools, bool):
                        raise ValueError("全部工具引用选项无效。")
                    if use_all_tools and meta["format"] == "native_tools" and isinstance(record, dict):
                        record = {**record, "tool_refs": [tool["function"]["name"] for tool in meta["tools"]]}
                    prepare_record(meta, record)
                    data = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                    if len(data) > MAX_RECORD + 1:
                        raise ValueError("单条样本不能超过 1 MB。")
                    records = [record]
                else:
                    records = []
                    consumed = 0
                    with source.open("rb") as input_stream:
                        while line := input_stream.readline(MAX_RECORD + 2):
                            consumed += len(line)
                            if consumed > source_limit:
                                raise ValueError("导入期间源文件发生变化，请重试。")
                            if len(line) > MAX_RECORD + 1:
                                raise ValueError("单条样本超过 1 MB。")
                            if line.strip():
                                record = json.loads(line)
                                prepare_record(meta, record)
                                records.append(record)
                if not records:
                    raise ValueError("文件没有样本。")
                name = payload.get("name") or (source.name if source is not None else "手动样本.jsonl")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 160 or any(ord(c) < 32 for c in name):
                    raise ValueError("文件名无效。")
                shards = self.shard(records, name.strip(), split, True)
                if sum(item["bytes"] for item in meta["files"].values()) + sum(item["bytes"] for item in shards.values()) > MAX_BYTES:
                    raise ValueError("数据集达到 300 MB 上限。")
                for key, item in shards.items():
                    content = item.pop("content")
                    target = path / "files" / item["file"]
                    created.append(target)
                    with target.open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    item["records"] = content.count(b"\n")
                    meta["files"][key] = item
            else:
                key = payload.get("sample")
                if key not in meta["files"]:
                    raise ValueError("文件不存在。")
                item = meta["files"][key]
                if operation == "update_record":
                    index = payload.get("index")
                    if type(index) is not int or not 0 <= index < item["records"]:
                        raise ValueError("样本序号无效。")
                    replacement = payload.get("record")
                    prepare_record(meta, replacement)
                    source_path = path / "files" / item["file"]
                    with source_path.open("rb") as stream:
                        lines = [line for line in stream if line.strip()]
                    if len(lines) != item["records"]:
                        raise ValueError("文件记录数已变化，请刷新后重试。")
                    data = (json.dumps(replacement, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                    if len(data) > MAX_RECORD + 1:
                        raise ValueError("单条样本不能超过 1 MB。")
                    lines[index] = data
                    content = b"".join(lines)
                    if len(content) > SHARD_BYTES:
                        raise ValueError("编辑后文件超过 32 MB，请通过导入重新分片。")
                    target = path / "files" / (secrets.token_hex(16) + ".jsonl")
                    with target.open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    created.append(target)
                    obsolete.append(source_path)
                    item["file"] = target.name
                    item["bytes"] = len(content)
                elif operation == "toggle":
                    if not isinstance(payload.get("enabled"), bool):
                        raise ValueError("文件状态无效。")
                    item["enabled"] = payload["enabled"]
                elif operation == "split":
                    if payload.get("split") not in SPLITS:
                        raise ValueError("数据划分无效。")
                    item["split"] = payload["split"]
                elif operation == "delete":
                    obsolete.append(path / "files" / item["file"])
                    del meta["files"][key]
                else:
                    raise ValueError("未知文件操作。")
            meta["revision"] += 1
            self.publish(path, meta)
        except BaseException:
            if identifier not in self.index_dirty:
                for file in created:
                    file.unlink(missing_ok=True)
            raise
        for file in obsolete:
            file.unlink(missing_ok=True)
        return {"revision": meta["revision"]}

    @synchronized
    def export(self, identifier, payload):
        if self.active_job(identifier):
            raise ValueError("批量定义任务正在执行，请完成后重试。")
        path, meta = self.metadata(identifier)
        if payload.get("datasetRevision") != meta["revision"]:
            raise ValueError("数据集已变化，请刷新后重试。")
        if meta.get("archived"):
            raise ValueError("请先恢复此数据集。")
        for manifest in sorted((path / "exports").glob(str(meta["revision"]) + "-*/manifest.json")):
            if manifest.parent.name.endswith(".pending"):
                continue
            exported = read(manifest)
            paths = {split: str(manifest.parent / (split + ".jsonl")) for split, count in exported["counts"].items() if count}
            if all(Path(file).is_file() and Path(file).stat().st_size for file in paths.values()):
                return paths
        items = [item for item in meta["files"].values() if item["enabled"]]
        if not any(item["split"] == "train" for item in items):
            raise ValueError("请先添加训练样本。")
        source_bytes = sum(item["bytes"] for item in items)
        if source_bytes > MAX_BYTES:
            raise ValueError("快照超过 300 MB。")
        definitions = {tool["function"]["name"]: tool for tool in meta.get("tools", [])}
        definition_bytes = sum(len(json.dumps(tool, ensure_ascii=False, separators=(",", ":"))) for tool in definitions.values())
        record_count = sum(item["records"] for item in items)
        self.reserve(source_bytes + definition_bytes * record_count + 2_000_000)
        folder = path / "exports" / (str(meta["revision"]) + "-" + secrets.token_hex(4))
        staging = folder.with_name(folder.name + ".pending")
        staging.mkdir(parents=True)
        counts = dict.fromkeys(SPLITS, 0)
        try:
            for split in SPLITS:
                with (staging / (split + ".jsonl")).open("wb") as stream:
                    for item in items:
                        if item["split"] != split:
                            continue
                        with (path / "files" / item["file"]).open("rb") as source:
                            if meta["format"] != "native_tools":
                                shutil.copyfileobj(source, stream, 1_000_000)
                            else:
                                for raw in source:
                                    if not raw.strip():
                                        continue
                                    record = json.loads(raw)
                                    record["tools"] = [definitions[name] for name in record["tool_refs"]]
                                    del record["tool_refs"]
                                    stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
                        counts[split] += item["records"]
                    stream.flush()
                    os.fsync(stream.fileno())
            write(staging / "manifest.json", dict(dataset=identifier, revision=meta["revision"], counts=counts))
            staging.rename(folder)
        except BaseException:
            remove_tree(staging)
            raise
        return {split: str(folder / (split + ".jsonl")) for split in SPLITS if counts[split]}
