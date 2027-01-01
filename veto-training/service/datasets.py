"""Managed JSONL dataset files; immutable training exports are derived from enabled files."""
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
from pathlib import Path

from atomic import replace_with_retry
from paging import paginate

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


class Datasets:
    def __init__(self, root, reserve=lambda size: None):
        self.root = root
        self.reserve = reserve
        self.jobs = {}
        self.job_lock = threading.Lock()
        self.stopping = False
        self.tool_usage = None
        self.summaries = {}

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

    def recover(self):
        for pending in self.root.glob("derive-*.pending"):
            if re.fullmatch(r"derive-[0-9a-f]{16}\.pending", pending.name):
                remove_tree(pending)
        for metadata in self.metadata_files():
            path = self.directory(metadata.parent.name)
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

    def catalog(self, *, with_counts=False):
        # Managed metadata is atomically replaced. Retain only the menu fields, never files or tools.
        current, rows = {}, []
        for path in self.metadata_files():
            info = path.stat()
            stamp = (path, info.st_ino, info.st_mtime_ns, info.st_size)
            entry = self.summaries.get(stamp)
            if entry is None:
                meta = read(path)
                summary = dict(id=path.parent.name, name=meta["name"], format=meta["format"],
                               revision=meta["revision"], archived=meta.get("archived", False))
                counts = dict.fromkeys(SPLITS, 0)
                for item in meta["files"].values():
                    if item["enabled"]:
                        counts[item["split"]] += item["records"]
                entry = summary, counts
            current[stamp] = entry
            summary, counts = entry
            rows.append(dict(summary, counts=counts.copy()) if with_counts else summary.copy())
        self.summaries = current
        return rows

    def create(self, name, format):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or format not in ("instruction", "native_tools"):
            raise ValueError("请填写名称并选择样本结构。")
        identifier = secrets.token_hex(8)
        path = self.root / identifier
        (path / "files").mkdir(parents=True)
        write(path / "dataset.json", {"version": 5 if format == "native_tools" else 2, "name": name.strip(), "format": format, "revision": 0, "files": {}, "tools": []})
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
        try:
            self.finish_purge(pending, original, volume, detach_references)
        except (OSError, ValueError) as error:
            logging.warning("Dataset %s purge cleanup is pending: %s", identifier, error)
            return {"deleted": False, "cleanupPending": True,
                    "message": "数据集已移出归档列表，文件清理尚未完成。请关闭占用文件的程序后重启 Trainer，让服务继续清理。"}
        return {"deleted": True}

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
            exported = read(manifest)
            counts = exported["counts"]
            if (exported["dataset"] == identifier and exported["revision"] == int(revision.split("-", 1)[0])
                    and all(type(counts[split]) is int and counts[split] > 0 for split in ("train", "validation"))):
                return identifier
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        return None

    def browse(self, identifier, payload):
        _, meta = self.metadata(identifier)
        query = str(payload.get("query", "")).casefold()
        split = payload.get("split", "")
        page = max(0, int(payload.get("page", 0)))
        rows, counts, disabled = [], dict.fromkeys(SPLITS, 0), 0
        start, total = page * 20, 0
        for key, item in meta["files"].items():
            if item["enabled"]:
                counts[item["split"]] += item["records"]
            else:
                disabled += item["records"]
            if split and split != item["split"]:
                continue
            if query and query not in item["name"].casefold() and query not in key:
                continue
            if start <= total < start + 20:
                rows.append(dict(id=key, name=item["name"], split=item["split"], enabled=item["enabled"],
                                 records=item["records"], bytes=item["bytes"]))
            total += 1
        return dict(rows=rows, total=total, counts=counts, disabled=disabled,
                    revision=meta["revision"])

    def record(self, identifier, sample, index):
        path, meta = self.metadata(identifier)
        if sample not in meta["files"]:
            raise ValueError("文件不存在。")
        item = meta["files"][sample]
        if type(index) is not int or not 0 <= index < item["records"]:
            raise ValueError("样本序号无效。")
        records = []
        with (path / "files" / item["file"]).open("rb") as stream:
            while len(records) <= index:
                line = stream.readline(MAX_RECORD + 2)
                if not line:
                    break
                if len(line) > MAX_RECORD + 1:
                    raise ValueError("单条样本超过 1 MB。")
                if line.strip():
                    records.append(json.loads(line))
        if len(records) <= index:
            raise ValueError("样本序号无效。")
        return {"name": item["name"], "record": records[index], "index": index, "total": item["records"],
                "split": item["split"], "enabled": item["enabled"]}

    def signature(self, function):
        return hashlib.sha256(json.dumps(function, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    def job_view(self, job):
        return {key: value for key, value in job.items() if key not in ("thread", "function")}

    def active_job(self, identifier):
        return next((job for job in self.jobs.values() if job["dataset"] == identifier and job["status"] == "running"), None)

    def tool_reference_counts(self, path, meta, definitions):
        key = (path, meta["revision"])
        if self.tool_usage is None or self.tool_usage[0] != key:
            counts = dict.fromkeys(definitions, 0)
            for item in meta["files"].values():
                with (path / "files" / item["file"]).open(encoding="utf-8") as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        for name in json.loads(line).get("tool_refs", []):
                            if name not in counts:
                                raise ValueError(f"样本引用了不存在的工具 {name}。")
                            counts[name] += 1
            self.tool_usage = (key, counts)
        return self.tool_usage[1]

    def tool_groups(self, identifier, payload):
        with self.job_lock:
            path, meta = self.metadata(identifier)
            definitions = {tool["function"]["name"]: tool["function"] for tool in meta.get("tools", [])}
            names = sorted(definitions, key=lambda name: (name.casefold(), name))
            mode = payload.get("mode", "definitions")
            if mode == "references":
                exclude = payload.get("exclude", [])
                if not isinstance(exclude, list) or any(not isinstance(name, str) for name in exclude):
                    raise ValueError("已选引用必须是工具名称数组。")
                excluded = set(exclude)
                return paginate([name for name in names if name not in excluded], payload,
                                key=lambda name: name, search=lambda name: [name],
                                project=lambda name: {"value": name, "label": name})
            if mode != "definitions":
                raise ValueError("工具列表类型无效。")

            counts = self.tool_reference_counts(path, meta, definitions)
            active = self.active_job(identifier)
            if active and payload.get("selected", "") == "":
                payload = {**payload, "selected": active["signature"]}

            def signature(name):
                return self.signature(definitions[name])

            page = paginate(names, payload, key=signature, search=lambda name: [name],
                            project=lambda name: {"signature": signature(name), "function": definitions[name],
                                                  "count": counts[name]})
            return {**page, "referenceCount": sum(counts.values()),
                    "activeJob": self.job_view(active) if active else None, "revision": meta["revision"]}

    def add_tool(self, identifier, payload):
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
        write(path / "dataset.json", meta)
        return {"revision": meta["revision"]}

    def start_bulk(self, identifier, payload):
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
        with self.job_lock:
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

    def run_bulk(self, job, path, meta):
        try:
            for tool in meta["tools"]:
                if self.signature(tool["function"]) == job["signature"]:
                    tool["function"] = job["function"]
                    job["updated"] = 1
                    break
            else:
                raise ValueError("工具定义已变化，请刷新后重试。")
            meta["revision"] += 1
            write(path / "dataset.json", meta)
            job["processed"] = 1
        except BaseException as error:
            job["status"] = "failed"
            job["error"] = str(error)
            return
        job["status"] = "completed"

    def bulk_status(self, payload):
        job = self.jobs.get(payload.get("job"))
        if job is None:
            raise ValueError("批量任务不存在。")
        return self.job_view(job)

    def close(self):
        self.stopping = True
        for job in self.jobs.values():
            if job["status"] == "running":
                job["thread"].join(timeout=5)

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
            write(pending / "dataset.json", dict(version=5, name=name.strip(), format="native_tools",
                                                 revision=1, files=result, tools=meta["tools"]))
            pending.rename(self.root / identifier)
            return dict(id=identifier, revision=1)
        finally:
            if not preview:
                remove_tree(pending)

    def mutate(self, identifier, operation, payload, source=None):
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
            write(path / "dataset.json", meta)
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
            write(path / "dataset.json", meta)
        except BaseException:
            for file in created:
                file.unlink(missing_ok=True)
            raise
        for file in obsolete:
            file.unlink(missing_ok=True)
        return {"revision": meta["revision"]}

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
