"""Local maintainer console. Training stays behind the shared Java API/CLI."""
import argparse
import faulthandler
import hashlib
import json
import os
import queue
import re
import runpy
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from processes import Child
from budget import Storage
from evaluation import Evaluation
from evaluation_plans import EvaluationPlans, catalog as evaluation_catalog
from datasets import Datasets
from downloads import Downloads
from profiles import DEFAULTS, InvalidProfile, validate
from assets import entry, identity, include_references, local_path, model_available, register, record_count
from atomic import replace_with_retry
from readiness import architecture_issue, check
from selection_report import MAX_REPORT_BYTES, MAX_SCORES_BYTES
from selection_review import SelectionReview
from report_pages import report_page
from records import records

ASSETS = Path(__file__).parent / "web" / "dist"
ACTIVE = {"starting", "running", "pause_pending", "pausing", "exporting"}
# The exporter is a separate CLI. Load its pure merge check without adding its
# worker directory to the console's module search path.
complete_merged = runpy.run_path(str(Path(__file__).resolve().parents[1] / "python" / "export.py"))["complete_merged"]


def stamp():
    return datetime.now(timezone.utc).isoformat()


def structured_records(line):
    """Decode current worker records even when concurrent stdout writes share a line."""
    decoder = json.JSONDecoder()
    offset = 0
    # Bound attempts to recover from malformed JSON, without truncating valid records.
    failures = 0
    while failures < 64:
        start = line.find("{", offset)
        if start < 0:
            return
        try:
            value, offset = decoder.raw_decode(line, start)
        except (ValueError, RecursionError):
            offset = start + 1
            failures += 1
            continue
        if isinstance(value, dict) and isinstance(value.get("type"), str):
            yield value


def read_json(path, default=None):
    if not path.exists():
        return default
    if path.stat().st_size > 2_000_000:
        raise ValueError("State file exceeds its size limit")
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_json(path, value):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > 2_000_000:
        raise ValueError("服务状态文件超过 2 MB，未保存更改。")
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_bytes(data)
    replace_with_retry(temporary, path)


def properties(path):
    # Maintainer profiles use ordinary key=value properties, without Java escapes.
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith(("#", "!")):
            key, value = line.split("=", 1)
            if "\\" in value:
                raise ValueError("Profile paths must use forward slashes")
            result[key.strip()] = value.strip()
    return result


def locked(path):
    if not path.exists():
        return False
    import msvcrt
    with path.open("r+b") as stream:
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        return False


def checkpoints(output):
    if not output.exists() or (output / "merged").exists() or (output / "gguf").exists():
        return []
    result = []
    for path in output.glob("checkpoint-*"):
        if path.is_symlink() or path.is_junction() or not path.name.removeprefix("checkpoint-").isdigit():
            continue
        try:
            marker = read_json(path / "complete.json")
            if isinstance(marker, dict) and marker and not marker.get("optimization_finished", False):
                result.append(path.name)
        except (OSError, ValueError, RecursionError):
            continue
    return sorted(result, key=lambda name: int(name.split("-")[1]), reverse=True)


def export_ready(output):
    def regular(path):
        return path.is_file() and not path.is_symlink() and not path.is_junction()

    def has_adapter(path):
        return (not path.is_symlink() and not path.is_junction()
                and regular(path / "adapter_config.json") and any(
                    regular(path / name) for name in ("adapter_model.safetensors", "adapter_model.bin")))

    try:
        merged = output / "merged"
        metadata = [merged / name for name in ("config.json", "model.safetensors.index.json", "pytorch_model.bin.index.json")]
        if (not merged.is_symlink() and not merged.is_junction()
                and all(not regular(path) or path.stat().st_size <= 2_000_000 for path in metadata)
                and complete_merged(merged)):
            return True
    except (OSError, ValueError, AttributeError, RecursionError):
        pass
    try:
        if has_adapter(output / "lora-adapter"):
            return True
    except OSError:
        pass
    for checkpoint in output.glob("checkpoint-*"):
        try:
            if not has_adapter(checkpoint) or not regular(checkpoint / "complete.json"):
                continue
            marker = read_json(checkpoint / "complete.json")
            # The worker verifies the declared file digests before loading weights.
            if (isinstance(marker, dict) and marker.get("optimization_finished") is True
                    and isinstance(marker.get("files"), dict) and marker["files"]):
                return True
        except (OSError, ValueError, RecursionError):
            continue
    return False


def training_report(output, step):
    if type(step) is not int or step < 1:
        return None
    checkpoint = output / f"checkpoint-{step}"
    path = checkpoint / "trainer_state.json"
    try:
        marker = read_json(checkpoint / "complete.json")
        if not marker or not marker["optimization_finished"]:
            return None
        with path.open("rb") as stream:
            data = stream.read(2_000_001)
        if len(data) > 2_000_000 or hashlib.sha256(data).hexdigest() != marker["files"]["trainer_state.json"]:
            return None
        state = json.loads(data)
        if state["global_step"] != step:
            return None
        rows = [{"step": row["step"], "epoch": row["epoch"], "loss": row["eval_loss"]}
                for row in state["log_history"] if "eval_loss" in row]
        best = Path(state["best_model_checkpoint"] or "").name
        callback = state.get("stateful_callbacks", {}).get("EarlyStoppingCallback", {})
        patience = callback.get("args", {}).get("early_stopping_patience", 0)
        count = callback.get("attributes", {}).get("early_stopping_patience_counter", 0)
        return {"validations": rows, "bestCheckpoint": best if re.fullmatch(r"checkpoint-\d+", best) else None,
                "earlyStopped": 0 < patience <= count and step < state["max_steps"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def quality_report(output, artifacts):
    invalid = {"status": "invalid"}
    missing = object()
    try:
        report = read_json(output / "quality-evaluation.json", missing)
        if report is missing:
            return None
        if not isinstance(report, dict):
            return invalid
        model = report["model"]
        if not isinstance(model, str) or not model or Path(model).name != model:
            return invalid
        if model not in {Path(path).name for path in artifacts if Path(path).suffix.lower() == ".gguf"}:
            return {"status": "unavailable"}
        status = report["status"]
        completed, total = report["completed"], report["total"]
        if (status not in ("running", "completed", "failed") or type(completed) is not int
                or type(total) is not int or not 0 <= completed <= total or total <= 0 or total % 2):
            return invalid
        result = {"status": status, "model": model, "completed": completed, "total": total}
        for variant in ("exported", "baseline"):
            values = report.get(variant)
            if values is None:
                continue
            if not isinstance(values, dict) or type(values["samples"]) is not int or values["samples"] != total // 2:
                return invalid
            metrics = values["metrics"]
            if not isinstance(metrics, list) or not metrics:
                return invalid
            items = {}
            for metric in metrics:
                if not isinstance(metric, dict):
                    return invalid
                label, unit, value = metric["label"], metric["unit"], metric["value"]
                warning = metric.get("warning", False)
                if (not isinstance(label, str) or not 1 <= len(label) <= 60
                        or not label.isprintable() or label.strip() != label or label in items
                        or type(warning) is not bool or unit not in ("count", "rate")
                        or unit == "count" and (type(value) is not int or not 0 <= value < 2**53)
                        or unit == "rate" and (type(value) not in (int, float) or not 0 <= value <= 1)):
                    return invalid
                items[label] = dict(label=label, unit=unit, value=value, warning=warning)
            if variant == "baseline":
                if "exported" not in result:
                    return invalid
                columns = result["exported"]
                if len(items) != len(columns) or any(
                        col["unit"] != items[col["label"]]["unit"] for col in columns):
                    return invalid
                result[variant] = [items[col["label"]] for col in columns]
            else:
                result[variant] = list(items.values())
        if "exported" in result and completed < total // 2:
            return invalid
        if "baseline" in result and ("exported" not in result or completed != total):
            return invalid
        if status == "completed" and "baseline" not in result:
            return invalid
        return result
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return invalid


class Manager:
    def __init__(self, config, child_factory=Child):
        self.config = config
        self.root = Path(config["repository"]).resolve()
        self.datasets = Datasets(self.root / "work/training-datasets", self.reserve_dataset)
        self.state_dir = Path(config["stateDirectory"]).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.state_dir / "state.json"
        self.lock = threading.RLock()
        self.factory = child_factory
        self.checking = False
        self.downloads = Downloads(self.root, self.state_dir, child_factory)
        self.worker = None
        self.worker_run = None
        self.worker_generation = 0
        self.events = queue.Queue()
        self.metrics = queue.Queue(maxsize=1)
        self.backend = None
        self.backend_restarts = []
        self.backend_status = "starting"
        self.frontend = None
        self.frontend_restarts = []
        self.frontend_status = "starting"
        self.stopping = False
        self.done = threading.Event()
        self.token = secrets.token_urlsafe(32)
        self.storage = Storage(self.root, self.state_dir, self.datasets.root, config)
        self.evaluation_plans = EvaluationPlans(self.root, self.state_dir, self.datasets, self.storage.require)
        self.evaluation = Evaluation(self.root, self.state_dir, config, child_factory)
        self.selection_review = SelectionReview(self.root, self.state_dir, self.storage.require, self.evaluation.temporary_case)
        self.evaluation_revision = 0
        self.datasets.recover()
        self.profiles = {p["id"]: p for p in config["profiles"]}
        if any(not k.replace("-", "").isalnum() for k in self.profiles):
            raise ValueError("Invalid training profile identifier")
        self.state = read_json(self.path, {"revision": 0, "runs": []})
        self.state.setdefault("customProfiles", [])
        self.state.setdefault("removedProfiles", [])
        self.profiles.update({p["id"]: p for p in self.state["customProfiles"]})
        for identifier in self.state["removedProfiles"]:
            self.profiles.pop(identifier, None)
        for run in self.state["runs"]:
            if run["status"] in ACTIVE:
                run.update(status="interrupted", message="服务上次意外退出；可从完整保存点恢复。")
        if not self.state["runs"]:
            for profile in self.profiles.values():
                source = self.root / profile["properties"]
                output = self.root / properties(source)["output.directory"]
                if output.exists():
                    self.state["runs"].append({"id": profile["id"] + "-existing",
                        "profile": profile["id"], "properties": str(source), "output": str(output),
                        "status": "interrupted", "message": profile.get("previousStatus", "已有运行目录"),
                        "updated": stamp(), "progress": {}})
        if "assets" not in self.state:
            self.state["assets"] = []
            for _, _, values in self.asset_references():
                self.state["assets"] = include_references(self.root, self.state["assets"], values)
        self.save()
        self.datasets.recover_purges(self.require_dataset_unused, self.remove_dataset_registrations)

    def save(self):
        atomic_json(self.path, self.state)

    def change(self, run, **values):
        run.update(values, updated=stamp())
        self.state["revision"] += 1
        self.save()

    def describe_run(self, run):
        row = dict(run)
        row["name"] = run.get("name", self.profiles.get(run["profile"], {}).get("name", run["profile"]))
        row.pop("properties", None)
        row["checkpoints"] = checkpoints(Path(run["output"]))
        row["exportReady"] = run["status"] in ("failed", "interrupted") and export_ready(Path(run["output"]))
        row["artifacts"] = []
        row["unavailableArtifacts"] = []
        for artifact in run.get("artifacts", []):
            path = Path(artifact)
            if model_available(path, "gguf" if path.suffix.lower() == ".gguf" else "huggingface"):
                row["artifacts"].append(artifact)
            else:
                row["unavailableArtifacts"].append(path.name)
        if run["status"] == "completed":
            output = Path(run["output"])
            row["trainingReport"] = training_report(output, run["progress"].get("completed_step"))
            row["qualityReport"] = quality_report(output, row["artifacts"])
        if run["status"] in ("failed", "interrupted") and not row["checkpoints"] and not row["exportReady"] and not run.get("diagnostic"):
            row["message"] = "没有可恢复的保存点或模型，请查看日志。"
        return row

    def snapshot(self):
        with self.lock:
            return {"revision": self.state["revision"], "csrf": self.token,
                "capacity": self.storage.snapshot(),
                "evaluation": dict(self.evaluation.snapshot(), revision=self.evaluation_revision),
                "backend": self.backend_status, "frontend": self.frontend_status, "stopping": self.stopping,
                "busy": self.busy(), "runCount": len(self.state["runs"]),
                "activeDownload": self.downloads.active(),
                "activeRun": self.worker_run["id"] if self.worker_run else None,
                "storage": self.storage.volumes(),
                "reserveBytes": self.config["reserveBytes"],
                "backendUrl": self.config["backendUrl"]}

    def profile_settings(self, profile):
        values = properties(self.root / profile["properties"])
        return {key: values.get(key, default) for key, default in DEFAULTS.items()}

    def describe_profile(self, profile):
        settings = self.profile_settings(profile)
        files = {key: self.root / settings[key] if settings[key] else None
                 for key in ("training.data", "validation.data")}
        row = {key: profile[key] for key in ("id", "name", "scope")}
        row.update(purpose=profile.get("purpose", profile["id"]), enabled=profile.get("enabled", True),
                   settings=settings, counts={key: record_count(path) if path is not None else None
                                              for key, path in files.items()})
        if all(path is not None for path in files.values()):
            row["datasetId"] = self.datasets.snapshot_owner(files["training.data"], files["validation.data"])
        return row

    def templates(self):
        result = []
        for profile in self.config["profiles"]:
            settings = self.profile_settings(profile)
            model = settings["base.model"]
            if model and not (self.root / model).exists():
                cache = Path(self.config.get("environment", {}).get("HF_HOME", str(Path.home() / ".cache/huggingface"))) / "hub" / ("models--" + model.replace("/", "--"))
                ref = cache / "refs/main"
                if ref.is_file():
                    snapshot = cache / "snapshots" / ref.read_text().strip()
                    if (snapshot / "config.json").is_file():
                        settings["base.model"] = snapshot.as_posix()
            result.append({"id": profile["id"], "name": profile["name"], "settings": settings})
        return result

    def check_profile(self, profile, values):
        template_id = profile.get("purpose", profile["id"])
        template = next((item for item in self.config["profiles"] if item["id"] == template_id), None)
        if template is None:
            raise ValueError("任务关联的训练模板不可用。")
        constraints = properties(self.root / template["properties"])
        result = check(self.root, self.config, values, constraints)
        try:
            output = local_path(self.root, values.get("output.directory"))
            self.storage.require(destination=output)
            result["destination"] = str(output)
            result["freeBytes"] = shutil.disk_usage(output.anchor).free
            if result["ready"]:
                issue = architecture_issue(self.root, values, self.env(True), self.factory)
                if issue:
                    raise ValueError(issue)
        except (OSError, ValueError) as error:
            result["issues"].append(str(error))
            result["ready"] = False
        return result

    def register_outputs(self, run):
        output = Path(run["output"])
        paths = [(p, "gguf") for p in sorted((output / "gguf").glob("*.gguf"))]
        if (output / "merged/config.json").is_file():
            paths.append((output / "merged", "huggingface"))
        known = {identity(Path(a["path"])) for a in self.state["assets"] if a["kind"] == "model"}
        for path, format in paths:
            if identity(path) not in known:
                self.state["assets"].append(entry(path, "model", run.get("name", run["id"]) + " / " + path.name, format))
        run["artifacts"] = [p.as_posix() for p, _ in paths]

    def asset_references(self):
        references = []
        sources = [("tasks", p["name"], self.root / p["properties"])
                   for p in self.profiles.values() if p.get("enabled", True)]
        sources += [("runs", r["id"], Path(r["properties"])) for r in self.state["runs"]]
        for group, label, source in sources:
            try:
                values = properties(source)
                for key in ("base.model", "training.data", "validation.data"):
                    if values.get(key):
                        values[key] = str(local_path(self.root, values[key]))
                references.append((group, label, values))
            except (OSError, ValueError):
                continue
        for run in self.state["runs"]:
            for artifact in run.get("artifacts", []):
                references.append(("runs", run["id"], {"base.model": artifact}))
        return references

    def require_dataset_unused(self, target):
        def points_to_dataset(value):
            return bool(value) and local_path(self.root, value).is_relative_to(target)

        sources = [("任务", profile["name"], self.root / profile["properties"])
                   for profile in self.profiles.values()]
        sources.extend(("运行", run.get("name", run["id"]), Path(run["properties"]))
                       for run in self.state["runs"])
        for group, name, source in sources:
            try:
                settings = properties(source)
                referenced = source.resolve().is_relative_to(target) or any(
                    points_to_dataset(settings.get(key))
                    for key in ("training.data", "validation.data", "base.model", "output.directory"))
            except (OSError, ValueError) as error:
                raise ValueError(f"无法检查{group}「{name}」的配置，请修复配置后重试。") from error
            if referenced:
                if group == "运行":
                    raise ValueError(f"运行「{name}」的冻结输入仍引用此数据集，不能永久删除。")
                raise ValueError(f"任务「{name}」引用了此数据集，请先为任务选择其他数据集。")
        if any(points_to_dataset(value) for run in self.state["runs"]
               for value in [run.get("output"), *run.get("artifacts", [])]):
            raise ValueError("运行历史引用了此数据集，不能永久删除。")
        if any(asset["kind"] != "dataset" and points_to_dataset(asset["path"])
               for asset in self.state["assets"]):
            raise ValueError("已登记的模型引用了此数据集，不能永久删除。")
        if any(plan["dataset"] == target.name for plan in self.evaluation_plans.plans()):
            raise ValueError("已保存的评测方案引用了此数据集，请先将方案改用其他数据集。")
        if any(points_to_dataset(spec["path"]) for spec in evaluation_catalog(self.root)["datasets"]):
            raise ValueError("配置的评测数据源引用了此数据集，不能永久删除。")
        if self.datasets.referenced_by_dataset(target):
            raise ValueError("另一个数据集引用了此数据集，不能永久删除。")

    def remove_dataset_registrations(self, target):
        assets = [asset for asset in self.state["assets"] if asset["kind"] != "dataset"
                  or not local_path(self.root, asset["path"]).is_relative_to(target)]
        if len(assets) != len(self.state["assets"]):
            next_state = dict(self.state, assets=assets, revision=self.state["revision"] + 1)
            atomic_json(self.path, next_state)
            self.state = next_state

    def create_profile(self, payload, editing=None):
        templates = {profile["id"]: profile for profile in self.config["profiles"]}
        if editing:
            recipe = self.profiles[editing]
            purpose = recipe.get("purpose", editing)
        else:
            purpose = payload.get("template", next(iter(templates), None))
            recipe = templates.get(purpose) if isinstance(purpose, str) else None
        if not recipe or not isinstance(purpose, str) or purpose not in templates:
            raise InvalidProfile("name", "任务关联的训练模板不可用。")
        source = properties(self.root / recipe["properties"])
        if not source.get("python") or not source.get("llama.cpp"):
            raise InvalidProfile("name", "训练配置缺少 Python 或 GGUF 转换器路径。")
        runtime = {k: source[k] for k in ("python", "llama.cpp", "timeout.seconds") if k in source}
        settings_input = dict(payload.get("settings") or {})
        if payload.get("dataset"):
            validate(self.root, payload.get("name"), settings_input, check_data=False)
            counts = self.datasets.browse(payload["dataset"], {})["counts"]
            if not counts["train"] or not counts["validation"]:
                raise InvalidProfile("dataset", "数据集需要训练和验证样本。")
            snapshots = self.datasets.export(payload["dataset"], {"datasetRevision": payload.get("datasetRevision")})
            settings_input.update({"training.data": snapshots["train"], "validation.data": snapshots["validation"]})
        name, settings = validate(self.root, payload.get("name"), settings_input)
        if any(p["name"] == name and p["id"] != editing and p.get("enabled", True) for p in self.profiles.values()):
            raise InvalidProfile("name", "已有同名任务，请换一个名称。")
        self.storage.require(state_bytes=100_000)
        identifier = editing or "custom-" + secrets.token_hex(6)
        runtime["model.name"] = source.get("model.name", identifier)
        runtime.update(settings)
        assets = include_references(self.root, self.state["assets"], settings)
        runtime["action"] = "train"
        path = self.state_dir / (identifier + "-recipe-" + secrets.token_hex(4) + ".properties")
        path.write_text("\n".join(f"{k}={v}" for k, v in runtime.items()), encoding="utf-8")
        profile = {"id": identifier, "purpose": purpose, "name": name, "properties": str(path), "enabled": True,
                   "scope": f"{Path(settings['base.model']).name} · {settings['prompt.format']} · {settings['epochs']} 轮"}
        next_state = dict(self.state,
            customProfiles=[p for p in self.state["customProfiles"] if p["id"] != identifier] + [profile],
            assets=assets, revision=self.state["revision"] + 1)
        atomic_json(self.path, next_state)
        self.state = next_state
        self.profiles[identifier] = profile

    def busy(self):
        return self.checking or self.worker is not None or self.downloads.worker is not None or self.evaluation.active

    def evaluation_changed(self):
        self.state["revision"] += 1
        self.evaluation_revision = self.state["revision"]

    def evaluation_action(self, operation, payload):
        if operation == "preview":
            if type(payload.get("row")) is not int:
                raise ValueError("请填写预览行号。")
            return self.evaluation_plans.read(payload.get("plan"), payload["row"], trial=payload.get("trial"))
        if payload.get("confirmed") is not True:
            raise ValueError("请确认评测操作。")
        if operation == "save":
            return self.evaluation_plans.save(payload.get("plan"))
        if operation == "start":
            if self.busy():
                raise ValueError("请等待训练、下载或评测结束。")
            asset = next((a for a in self.state["assets"] if a["id"] == payload.get("asset")), None)
            if not asset or asset["kind"] != "model" or asset["format"] != "gguf":
                raise ValueError("请选择已登记的 GGUF 模型。")
            snapshot = self.evaluation_plans.snapshot(payload.get("planId"), payload.get("planRevision"))
            plan = json.loads(snapshot[:snapshot.index(b"\n")])["plan"]
            limit = MAX_REPORT_BYTES if plan["saveDetails"] else MAX_SCORES_BYTES
            self.storage.require(data_bytes=limit + len(snapshot), state_bytes=1_000_000)
            self.evaluation.start(asset, self.env(), snapshot)
        elif operation == "cancel":
            self.evaluation.cancel()
        elif operation == "review":
            if self.stopping:
                raise ValueError("服务正在停止。")
            return self.selection_review.save_review(payload)
        else:
            raise ValueError("未知评测操作。")
        self.evaluation_changed()

    def env(self, training=False):
        result = dict(os.environ)
        result.update(self.config.get("environment", {}))
        result.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                      PYTHONUNBUFFERED="1", PYTHONFAULTHANDLER="1",
                      TMP=str(self.state_dir), TEMP=str(self.state_dir))
        threads = min(8, self.config.get("trainingCpuLimit", 8)) if training else 1
        for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            result[key] = str(threads)
        return result

    def command(self, path):
        return [self.config["java"], "-Xmx512m", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
                f"-Djava.io.tmpdir={self.state_dir}",
                "-cp", self.config["trainingJar"], "top.focess.veto.training.TrainingCli",
                str(self.root), str(path)]

    def launch(self, run, action, checkpoint=None):
        self.storage.require(output=Path(run["output"]))
        for other in self.state["runs"]:
            output = Path(other["output"])
            if locked(output / "training.lock") or locked(output / "worker.lock"):
                raise ValueError("已有训练进程；等待它保存并退出后再继续。")
        profile = properties(Path(run["properties"]))
        profile["action"] = action
        if checkpoint:
            profile["resume.checkpoint"] = (Path(run["output"]) / checkpoint).as_posix()
        command_file = self.state_dir / (run["id"] + "-command.properties")
        command_file.write_text("\n".join(f"{k}={v}" for k, v in profile.items()), encoding="utf-8")
        if action == "resume":
            if run.get("diagnostic"):
                run["previousDiagnostic"] = run.pop("diagnostic")
            run.pop("monitorStatus", None)
            run.pop("workerResources", None)
        if action == "export":
            self.change(run, status="exporting", message="正在合并并导出模型，不会重新训练。")
        else:
            self.change(run, status="starting", message="正在加载模型和数据。")
        self.worker_generation += 1
        generation = self.worker_generation
        try:
            self.worker = self.factory(self.command(command_file), self.root, self.env(True),
                self.state_dir / (run["id"] + ".log"), training_memory_limit=self.config.get("trainingMemoryLimitBytes"),
                training_cpu_limit=self.config.get("trainingCpuLimit"),
                on_line=lambda line: self.enqueue(run, line, generation))
            self.worker_run = run
            self.started = time.monotonic()
        except BaseException:
            self.change(run, status="failed", message="无法启动训练进程；检查本机日志。")
            raise

    def enqueue(self, run, line, generation=None):
        records = list(structured_records(line))
        diagnostic_markers = len(re.findall(r'"type"\s*:\s*"runtime_diagnostic"', line))
        if diagnostic_markers > sum(record.get("type") == "runtime_diagnostic" for record in records):
            now = time.time()
            records.append({
                "type": "runtime_diagnostic", "kind": "monitor_incomplete", "monitor": "stdout",
                "run_id": run["id"], "timestamp": now, "discovered_at": now,
                "message": "Structured diagnostic could not be decoded; original worker output is retained in the run log",
            })
        if not records:
            match = re.match(r"^\[\s*(\d+)\s*/\s*(\d+)\]", line)
            if not match:
                return
            current, total = int(match[1]), int(match[2])
            if total <= 0 or current > total:
                return
            records = [{"type": "export_progress", "export_step": current, "export_total": total}]
        for data in records:
            self.queue_worker_record(run, data, generation)

    def queue_worker_record(self, run, data, generation):
        generation = self.worker_generation if generation is None else generation
        event = (run, generation, json.dumps(data))
        if data.get("type") not in ("prepare", "progress", "step_start", "step_complete", "export_progress",
                                   "micro_start", "micro_complete", "micro_error", "validation_start", "validation_progress"):
            self.events.put_nowait(event)
            return
        if "step" in data:
            data = dict(data)
            key = "current_step" if data["type"] == "step_start" else "completed_step"
            data[key] = data.pop("step")
            event = (run, generation, json.dumps(data))
        try:
            self.metrics.put_nowait(event)
        except queue.Full:
            try:
                previous = self.metrics.get_nowait()
            except queue.Empty:
                previous = None
            if previous and previous[:2] == event[:2]:
                merged = json.loads(previous[2])
                merged.update(data)
                event = (run, generation, json.dumps(merged))
            self.metrics.put_nowait(event)

    def progress(self, run, line, generation=None):
        try:
            data = json.loads(line)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        with self.lock:
            if run["status"] not in ACTIVE or generation is not None and generation != self.worker_generation:
                return
            if "step" in data and isinstance(data["step"], (int, float)):
                data = dict(data)
                key = "current_step" if data.get("type") == "step_start" else "completed_step"
                data[key] = data.pop("step")
            # Only structured metrics; never return input text, credentials or raw logs.
            values = {key: value for key, value in data.items()
                      if key in ("current_step", "completed_step", "epoch", "loss", "eval_loss", "max_steps",
                                 "batch_size", "accumulation_steps", "effective_batch", "learning_rate",
                                 "export_step", "export_total", "prepare_step", "prepare_total",
                                 "validation_completed", "validation_total", "validation_optimizer_step")
                      and isinstance(value, (int, float))}
            run["progress"].update(values)
            if values:
                run["updated"] = stamp()
            if values and run["status"] == "starting":
                message = run["message"] if run.get("diagnostic") else "训练进行中。"
                self.change(run, status="running", message=message)
            event_type = data.get("type")
            if event_type == "runtime_diagnostic":
                kind = data.get("kind", "unknown")
                if kind in ("monitor_ended", "windows_monitor_started", "windows_historical_event", "progress_resumed", "windows_monitor_recovered"):
                    run["monitorStatus"] = data
                    self.save()
                    return
                if kind in ("monitor_unavailable", "monitor_incomplete"):
                    run["monitorStatus"] = dict(data, incomplete=True)
                # Shutdown/driver/watchdog warnings must not hide the worker's failure.
                if run.get("diagnostic", {}).get("kind") in ("training_exception", "process_exit"):
                    if kind not in ("training_exception", "process_exit"):
                        self.save()
                        return
                run["diagnostic"] = data
                kind = data.get("kind", "unknown")
                message = data.get("message") or data.get("raw_event_data") or data.get("attribution") or kind
                position = (f"step={data.get('optimizer_step')}, micro={data.get('micro_step')}, "
                            f"samples={data.get('sample_ids')}, tokens={data.get('input_tokens')}, "
                            f"phase={data.get('phase')}")
                if kind == "windows_driver_event":
                    message = f"{data.get('provider')} Event {data.get('event_id')}: {message} · 仅时间相关，原因未知"
                code = data.get("cuda_error_code")
                code_label = code if code is not None else "unknown"
                self.change(run, message=(
                    f"{kind}: {message} · {position} · "
                    f"{data.get('progress_state', 'unknown')} · CUDA code={code_label}"))
            diagnostic = run.get("diagnostic", {})
            reader_recovered = (diagnostic.get("kind") in ("monitor_incomplete", "monitor_unavailable")
                                and diagnostic.get("monitor") == "windows"
                                and run.get("monitorStatus", {}).get("kind") == "windows_monitor_recovered")
            if any(key in values for key in ("current_step", "completed_step", "validation_completed")) and (not diagnostic or reader_recovered):
                if run["status"] in ("starting", "running"):
                    current = run["progress"].get("current_step", 0)
                    completed = run["progress"].get("completed_step", 0)
                    progress = run["progress"]
                    validating = progress.get("validation_total", 0) > 0 and current <= progress.get("validation_optimizer_step", -1)
                    if validating:
                        message = f"正在验证：{progress.get('validation_completed', 0)} / {progress['validation_total']} 条样本。"
                    else:
                        message = f"正在计算第 {current} 步。" if current > completed else f"已完成第 {completed} 步。"
                    self.change(run, status="running", message=message)
                else:
                    self.save()
            if event_type == "phase_complete" and data.get("phase") == "training":
                self.change(run, status="exporting", message="训练完成，正在合并并导出模型。")

    def upload_dataset(self, identifier, query, length, stream):
        with self.lock:
            if self.stopping:
                raise ValueError("服务正在停止。")
            if self.checking:
                raise ValueError("请等待训练前检查结束。")
            if not 0 < length <= 300_000_000:
                raise ValueError("文件需要在 300 MB 以内。")
            path, metadata = self.datasets.metadata(identifier)
            revision = int(query.get("datasetRevision", ["-1"])[0])
            split = query.get("split", [""])[0]
            if revision != metadata["revision"] or split not in ("train", "validation", "test"):
                raise ValueError("数据集已变化或划分无效，请刷新后重试。")
            self.reserve_dataset(length * 2 + 64_000_000)
            temporary = path / ("upload-" + secrets.token_hex(8) + ".jsonl")
            remaining = length
            try:
                with temporary.open("wb") as target:
                    while remaining:
                        chunk = stream.read(min(1_000_000, remaining))
                        if not chunk:
                            raise ValueError("上传中断，未导入任何样本。")
                        if shutil.disk_usage(self.root).free < self.config["reserveBytes"]:
                            raise ValueError("磁盘空间不足，上传已停止。")
                        target.write(chunk)
                        remaining -= len(chunk)
                return self.datasets.mutate(identifier, "import", {"datasetRevision": revision, "split": split,
                    "name": query.get("name", [temporary.name])[0]}, temporary)
            finally:
                temporary.unlink(missing_ok=True)

    def reserve_dataset(self, size):
        self.storage.require(data_bytes=size)

    def require_current(self, payload):
        if payload.get("revision") != self.state["revision"]:
            raise ValueError("状态已变化，请刷新后重试。")
        if self.stopping:
            raise ValueError("服务正在停止。")

    def check_or_start(self, identifier, payload, start):
        # Reserve the worker slot, but keep GET /api/state responsive while
        # the configured Python process imports Transformers.
        with self.lock:
            self.require_current(payload)
            if self.busy():
                raise ValueError("请等待当前任务结束后再检查或启动训练。")
            if identifier not in self.profiles:
                raise ValueError("任务不存在。")
            profile = self.profiles[identifier]
            if start:
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认开始训练。")
                if not profile.get("enabled", True):
                    raise ValueError("此任务尚未配置可执行的训练计划。")
            values = {**DEFAULTS, **properties(self.root / profile["properties"])}
            self.checking = True
        try:
            result = self.check_profile(profile, values)
            with self.lock:
                self.require_current(payload)
                if not start:
                    return result
                if not result["ready"]:
                    raise ValueError("；".join(result["issues"]))
                self.start_profile(profile, values)
        finally:
            with self.lock:
                self.checking = False

    def start_profile(self, profile, values):
        identifier = profile["id"]
        run_id = identifier + "-" + secrets.token_hex(6)
        output = (self.root / values["output.directory"]) / run_id
        values["output.directory"] = output.as_posix()
        values["action"] = "train"
        path = self.state_dir / (run_id + ".properties")
        path.write_text("\n".join(f"{k}={v}" for k, v in values.items()), encoding="utf-8")
        run = {"id": run_id, "name": profile["name"], "profile": identifier, "properties": str(path),
               "output": str(output), "status": "starting", "progress": {}, "updated": stamp()}
        self.state["runs"].append(run)
        try:
            self.launch(run, "train")
        except (OSError, ValueError):
            self.change(run, status="failed", message="训练未能启动；检查配置或资源条件后重试。")
            raise

    def action(self, parts, payload):
        if len(parts) == 3 and parts[0] == "profiles" and parts[2] in ("check", "start"):
            return self.check_or_start(parts[1], payload, start=parts[2] == "start")
        with self.lock:
            if parts == ["evaluation", "review"]:
                return self.evaluation_action(parts[1], payload)
            self.require_current(payload)
            if self.checking and parts != ["service", "stop"]:
                raise ValueError("请等待训练前检查结束。")
            if len(parts) == 2 and parts[0] == "evaluation":
                return self.evaluation_action(parts[1], payload)
            if len(parts) == 3 and parts[0] == "datasets":
                identifier, operation = parts[1:]
                if operation == "browse":
                    return self.datasets.browse(identifier, payload)
                if operation == "record":
                    return self.datasets.record(identifier, payload.get("sample"), payload.get("index"))
                if operation == "tool_groups":
                    return self.datasets.tool_groups(identifier, payload)
                if operation == "bulk_status":
                    return self.datasets.bulk_status(payload)
            if parts == ["datasets", "create"]:
                self.reserve_dataset(100_000)
                return {"id": self.datasets.create(payload.get("name"), payload.get("format"))}
            if len(parts) == 3 and parts[0] == "datasets":
                identifier, operation = parts[1:]
                if operation == "add_tool":
                    return self.datasets.add_tool(identifier, payload)
                if operation == "bulk_tools":
                    return self.datasets.start_bulk(identifier, payload)
                if operation == "purge":
                    if type(payload.get("revision")) is not int:
                        raise ValueError("状态已变化，请刷新后重试。")
                    if self.busy():
                        raise ValueError("请等待当前任务结束后再永久删除数据集。")
                    return self.datasets.purge(identifier, payload, self.require_dataset_unused,
                                               self.remove_dataset_registrations)
                source = local_path(self.root, payload.get("path")) if operation == "import" else None
                return self.datasets.mutate(identifier, operation, payload, source)
            if parts == ["downloads", "create"] or len(parts) == 3 and parts[0] == "downloads":
                operation = "create" if len(parts) == 2 else parts[2]
                identifier = None if len(parts) == 2 else parts[1]
                if operation in ("create", "resume"):
                    if self.worker or self.evaluation.active:
                        raise ValueError("请先暂停训练或结束评测，再下载模型。")
                    self.storage.require()
                    values = properties(self.root / self.config["profiles"][0]["properties"])
                    return self.downloads.start(payload, self.root / values["python"], self.env(),
                                                self.config["reserveBytes"], self.config.get("downloadLimitBytes", 10_000_000_000), identifier)
                if operation == "pause":
                    self.downloads.pause(identifier)
                    return
                raise ValueError("未知下载操作。")
            if parts == ["profiles", "create"]:
                self.create_profile(payload)
                return
            if parts == ["assets", "create"]:
                self.storage.require(state_bytes=100_000)
                asset = register(self.root, self.state["assets"], payload)
                next_state = dict(self.state, assets=[*self.state["assets"], asset], revision=self.state["revision"] + 1)
                atomic_json(self.path, next_state)
                self.state = next_state
                return
            if parts == ["service", "stop"]:
                if self.worker_run and self.worker_run["status"] != "exporting":
                    self.pause(self.worker_run)
                self.stopping = True
                self.state["revision"] += 1
                return
            if len(parts) != 3:
                raise ValueError("未知操作。")
            kind, identifier, action = parts
            if kind == "assets" and action == "remove":
                if self.evaluation.active:
                    raise ValueError("评测期间无法移除模型。")
                asset = next((a for a in self.state["assets"] if a["id"] == identifier), None)
                if asset is None:
                    raise ValueError("模型不存在。")
                if asset["kind"] == "model":
                    path = Path(asset["path"])
                    if payload.get("confirmed") is not True:
                        raise ValueError("请确认永久删除模型。")
                    target = path
                    if path.parent.name == "snapshots" and path.parent.parent.name.startswith("models--"):
                        target = path.parent.parent
                    if target.exists():
                        if target.is_symlink() or target.is_junction():
                            raise ValueError("模型路径不能是链接。")
                        if target.is_dir():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    self.downloads.remove(path)
                next_state = dict(self.state, assets=[a for a in self.state["assets"] if a["id"] != identifier],
                                  revision=self.state["revision"] + 1)
                atomic_json(self.path, next_state)
                self.state = next_state
                return
            if kind == "profiles" and action == "update":
                if identifier not in self.profiles:
                    raise ValueError("任务不存在。")
                if any(r["profile"] == identifier and r["status"] in ACTIVE for r in self.state["runs"]):
                    raise ValueError("请先暂停该任务的训练。")
                self.create_profile(payload, identifier)
                return
            if kind == "profiles" and action == "remove":
                if identifier not in self.profiles:
                    raise ValueError("任务不存在。")
                if any(r["profile"] == identifier and r["status"] in ACTIVE for r in self.state["runs"]):
                    raise ValueError("请先暂停该任务的训练。")
                # Remove only the saved task from the list. Frozen run recipes,
                # datasets and all model artifacts retain their current owner.
                next_state = dict(self.state, removedProfiles=[*self.state["removedProfiles"], identifier],
                    customProfiles=[p for p in self.state["customProfiles"] if p["id"] != identifier],
                    revision=self.state["revision"] + 1)
                atomic_json(self.path, next_state)
                self.state = next_state
                del self.profiles[identifier]
                return
            run = next((r for r in self.state["runs"] if r["id"] == identifier), None)
            if kind != "runs" or run is None:
                raise ValueError("运行不存在。")
            if action == "logs":
                path = self.state_dir / (run["id"] + ".log")
                if not path.exists():
                    return {"text": "暂无日志。"}
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size - 64_000))
                    text = stream.read(64_000).decode("utf-8", errors="replace")
                text = re.sub(r"hf_[A-Za-z0-9]+", "[redacted]", text)
                text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("Map:"))
                return {"text": text or "暂无阶段日志。"}
            if action in ("archive", "restore"):
                if run["status"] in ACTIVE:
                    raise ValueError("请先暂停训练。")
                run["archived"] = action == "archive"
                self.state["revision"] += 1
                self.save()
            elif action == "stop":
                if payload.get("confirmed") is not True or run is not self.worker_run or not self.worker:
                    raise ValueError("请确认停止当前训练。")
                self.worker.close()
                self.worker = self.worker_run = None
                self.change(run, status="interrupted", message="已停止，可从已有完整保存点恢复。")
            elif action == "pause":
                self.pause(run)
            elif action == "export":
                if run.get("archived"):
                    raise ValueError("请先恢复运行记录。")
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认重新导出。")
                if self.busy() or run["status"] in ACTIVE:
                    raise ValueError("已有训练或导出运行。")
                output = Path(run["output"])
                if not export_ready(output):
                    raise ValueError("没有可用于导出的完整模型或优化完成保存点。")
                self.launch(run, "export")
            elif action == "resume":
                if run.get("archived"):
                    raise ValueError("请先恢复运行记录。")
                checkpoint = payload.get("checkpoint")
                if self.busy() or run["status"] in ACTIVE or checkpoint not in checkpoints(Path(run["output"])):
                    raise ValueError("没有可恢复的完整保存点，或已有训练运行。")
                if payload.get("confirmed") is not True:
                    raise ValueError("请确认恢复训练。")
                self.launch(run, "resume", checkpoint)
            else:
                raise ValueError("未知操作。")

    def pause(self, run):
        if run is not self.worker_run or not self.worker or run["status"] not in ACTIVE:
            raise ValueError("此轮训练没有运行。")
        output = Path(run["output"])
        if (output / "merged").exists():
            raise ValueError("已进入导出阶段；请等待导出结束。")
        if not (output / "training.lock").exists():
            self.change(run, status="pause_pending", message="正在启动，启动后会暂停并保存。")
            return
        values = properties(Path(run["properties"]))
        values["action"] = "pause"
        path = self.state_dir / "pause.properties"
        path.write_text("\n".join(f"{k}={v}" for k, v in values.items()), encoding="utf-8")
        # Use the very same Java public API as CLI callers. No model is loaded.
        result = subprocess.run(self.command(path), cwd=self.root, env=self.env(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30, creationflags=0x08000000 if os.name == "nt" else 0)
        if result.returncode:
            raise ValueError("暂停请求未被接受；请刷新训练状态。")
        self.change(run, status="pausing", message="已请求暂停；等待当前步骤完成并保存。")

    def tick(self):
        self.downloads.tick()
        with self.lock:
            if self.evaluation.active:
                self.evaluation.tick()
                if not self.evaluation.active:
                    self.evaluation_changed()
            for row in self.downloads.snapshot():
                if row["status"] == "completed" and self.downloads.worker is None and not row.get("registered"):
                    path = Path(row["path"])
                    if not any(identity(Path(a["path"])) == identity(path) for a in self.state["assets"]):
                        self.state["assets"].append(entry(path, "model", row["repo"], "huggingface"))
                        self.state["revision"] += 1
                        self.save()
                    with self.downloads.lock:
                        next(r for r in self.downloads.rows if r["id"] == row["id"])["registered"] = True
                        self.downloads.save()
            while not self.events.empty():
                run, generation, line = self.events.get_nowait()
                self.progress(run, line, generation)
            if not self.metrics.empty():
                run, generation, line = self.metrics.get_nowait()
                self.progress(run, line, generation)
            if self.worker:
                run = self.worker_run
                code = self.worker.poll()
                if code is not None:
                    try:
                        resources = self.worker.resources()
                    except BaseException as error:
                        resources = {"status": "unavailable", "message": str(error)}
                    self.worker.close()
                    # Closing the reader can enqueue the last exception/monitor record.
                    while not self.events.empty():
                        event_run, generation, line = self.events.get_nowait()
                        self.progress(event_run, line, generation)
                    run["workerResources"] = resources
                    self.worker = self.worker_run = None
                    output = Path(run["output"])
                    saved = checkpoints(output)
                    marker = output / "paused.checkpoint"
                    if code == 0 and marker.exists() and marker.read_text().strip() in saved:
                        self.change(run, status="paused", message="状态已保存，可以恢复。")
                    elif code == 0 and any((output / "gguf").glob("*.gguf")):
                        self.register_outputs(run)
                        self.change(run, status="completed", message="模型已导出；尚未通过质量验收或部署。")
                    else:
                        log_path = self.state_dir / (run["id"] + ".log")
                        if run.get("diagnostic", {}).get("kind") not in ("training_exception", "process_exit"):
                            raw_exit = None
                            text = ""
                            if log_path.exists():
                                with log_path.open("rb") as stream:
                                    stream.seek(max(0, log_path.stat().st_size - 1_000_000))
                                    text = stream.read(1_000_000).decode("utf-8", errors="replace")
                                matches = re.findall(r"Training subprocess exited with code (-?\d+)", text)
                                if matches:
                                    raw_exit = int(matches[-1])
                            launcher_errors = list(re.finditer(
                                r'^Exception in thread "[^"]+" ([\w.$]+): (.+)$', text, re.MULTILINE))
                            launcher_error = launcher_errors[-1] if launcher_errors else None
                            location = {"run_id": run["id"], "optimizer_step": run["progress"].get(
                                "current_step", run["progress"].get("completed_step"))}
                            for record in (record for line in text.splitlines()
                                           for record in structured_records(line)):
                                if record.get("run_id", run["id"]) != run["id"]:
                                    continue
                                if record.get("type") in ("micro_start", "micro_complete"):
                                    location["phase"] = "forward_backward" if record["type"] == "micro_start" else "micro_complete"
                                for key in ("optimizer_step", "micro_step", "sample_ids", "input_tokens", "phase"):
                                    if record.get(key) is not None:
                                        location[key] = record[key]
                            self.progress(run, json.dumps({
                                **location,
                                "type": "runtime_diagnostic", "kind": "process_exit",
                                "timestamp": time.time(), "launcher_exit_code": code,
                                "native_process_exit_code": raw_exit,
                                "message": (launcher_error.group(2).rstrip("\r") if launcher_error else
                                            f"Training subprocess exited with code {raw_exit}"
                                            if raw_exit is not None else f"Training launcher exited with code {code}"),
                                "exception_type": launcher_error.group(1) if launcher_error else None,
                                "traceback": text[launcher_error.start():][-65536:] if launcher_error else None,
                                "cuda_error_code": None,
                                "code_status": "unknown",
                            }))
                        if resources:
                            run["diagnostic"]["worker_resources"] = resources
                        if run.get("monitorStatus", {}).get("kind") != "monitor_ended":
                            run["monitorStatus"] = {"kind": "monitor_incomplete", "incomplete": True,
                                                    "message": "Worker exited without completing monitoring"}
                        message = (f"导出失败（退出码 {code}）；可修复问题后重试，或查看本机日志。"
                                   if run["status"] == "exporting" else
                                   f"训练已停止（退出码 {code}）；检查本机日志。")
                        self.change(run, status="failed", message=run.get("message", message) if run.get("diagnostic") else message)
                    if resources.get("status") == "unavailable":
                        self.change(run, message=run["message"] + f" · Windows 进程内存监测不可用：{resources.get('message')}")
                else:
                    try:
                        if run["status"] == "pause_pending" and (Path(run["output"]) / "training.lock").exists():
                            self.pause(run)
                        self.storage.require(output=Path(run["output"]))
                        self.save()
                        run_timeout = self.config.get("runTimeoutSeconds", 172800)
                        if time.monotonic() - self.started > run_timeout:
                            raise ValueError(f"运行已达到 {run_timeout} 秒上限。")
                    except ValueError as error:
                        # Emergency disk stop cannot promise a new checkpoint.
                        self.worker.close()
                        self.worker = self.worker_run = None
                        self.change(run, status="interrupted", message=str(error))
            if self.stopping and not self.worker:
                if self.evaluation.active:
                    self.evaluation.cancel()
                self.evaluation.close()
                self.downloads.close()
                if self.backend:
                    self.backend.close()
                    self.backend = None
                if self.frontend:
                    self.frontend.close()
                    self.frontend = None
                self.done.set()
                return
            for name in ("backend", "frontend"):
                try:
                    self.tick_application(name)
                except (OSError, ValueError):
                    setattr(self, name + "_status", "failed")

    def tick_application(self, name):
        cfg = self.config.get(name)
        if not cfg:
            setattr(self, name + "_status", "disabled")
            return
        child = getattr(self, name)
        if child and child.poll() is not None:
            child.close()
            child = None
            setattr(self, name, None)
        if not child:
            try:
                with socket.create_connection(("127.0.0.1", cfg["port"]), timeout=.2):
                    setattr(self, name + "_status", "external")
                    return
            except OSError:
                pass
            now = time.monotonic()
            restarts = [t for t in getattr(self, name + "_restarts") if now - t < 600]
            setattr(self, name + "_restarts", restarts)
            if len(restarts) >= 3:
                setattr(self, name + "_status", "failed")
                return
            self.storage.require()
            env = self.env()
            env.update(cfg.get("environment", {}))
            child = self.factory(cfg["command"], cfg.get("cwd", self.root), env,
                                 self.state_dir / (name + ".log"), backend=True,
                                 memory_limit=10_000_000_000 if name == "backend" else 2 * 1024**3)
            setattr(self, name, child)
            restarts.append(now)
        try:
            with socket.create_connection(("127.0.0.1", cfg["port"]), timeout=.2):
                setattr(self, name + "_status", "running")
        except OSError:
            setattr(self, name + "_status", "starting")

    def close(self):
        self.evaluation.close()
        self.datasets.close()
        self.downloads.close()
        if self.worker:
            self.worker.close()
        if self.backend:
            self.backend.close()
        if self.frontend:
            self.frontend.close()


def handler(manager):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def reply(self, status, data, content_type="application/json; charset=utf-8", nonce=None):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            styles = f" 'nonce-{nonce}'" if nonce else ""
            self.send_header("Content-Security-Policy", f"default-src 'self'; script-src 'self'; style-src 'self'{styles}; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def allowed(self, mutation=False):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            return (self.headers.get("Host") == urlparse(origin).netloc
                    and self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")
                    and (not mutation or (self.headers.get("Origin") == origin
                         and secrets.compare_digest(self.headers.get("X-Veto-CSRF", ""), manager.token))))

        def do_GET(self):
            if not self.allowed():
                self.reply(403, {"error": "仅允许本机同源访问。"})
                return
            target = urlparse(self.path)
            route = target.path
            if route == "/api/state":
                self.reply(200, manager.snapshot())
                return
            if route in ("/api/records", "/api/selection-report", "/api/selection-case"):
                try:
                    with manager.lock:
                        params = parse_qs(target.query, max_num_fields=8, keep_blank_values=True, strict_parsing=True)
                        if any(len(values) != 1 for values in params.values()):
                            raise ValueError("查询参数重复。")
                        query = {key: values[0] for key, values in params.items()}
                        if route == "/api/records":
                            result = records(manager, query)
                        elif route == "/api/selection-report":
                            if query.keys() - {"report", "baseline", "filter", "row", "page", "size"}:
                                raise ValueError("评测查询参数无效。")
                            result = report_page(manager.selection_review, report_id=query.get("report"),
                                baseline_id=query.get("baseline"), filter_name=query.get("filter", "all"),
                                row_text=query.get("row", ""), page=query.get("page", "1"), size=query.get("size", "10"))
                        else:
                            if query.keys() != {"report", "row"}:
                                raise ValueError("需要评测报告和行号。")
                            report_id = query["report"]
                            row = query["row"]
                            if not re.fullmatch(r"[1-9][0-9]*", row):
                                raise ValueError("评测行号无效。")
                            result = manager.selection_review.case(report_id, int(row))
                    self.reply(200, result)
                except ValueError as error:
                    self.reply(409, {"error": str(error)})
                return
            if route == "/" and (ASSETS / "index.html").is_file():
                nonce = secrets.token_urlsafe(24)
                html = (ASSETS / "index.html").read_text(encoding="utf-8").replace("__VETO_NONCE__", nonce)
                self.reply(200, html.encode(), "text/html; charset=utf-8", nonce)
            elif re.fullmatch(r"/assets/[A-Za-z0-9_.-]+\.(js|css)", route) and (ASSETS / route[1:]).is_file():
                content_type = "text/javascript" if route.endswith(".js") else "text/css"
                self.reply(200, (ASSETS / route[1:]).read_bytes(), content_type + "; charset=utf-8")
            else:
                self.reply(404, {"error": "页面不存在。"})

        def do_POST(self):
            if not self.allowed(True):
                self.reply(403, {"error": "请求来源无效，请刷新本机页面。"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= (300_000_000 if urlparse(self.path).path.endswith("/upload") else 2_000_000) or not self.path.startswith("/api/"):
                    raise ValueError("请求无效。")
                route = urlparse(self.path)
                upload = re.fullmatch(r"/api/datasets/([a-f0-9]{16})/upload", route.path)
                if upload:
                    result = manager.upload_dataset(upload[1], parse_qs(route.query), length, self.rfile)
                    self.reply(202, result)
                    return
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("请求无效。")
                result = manager.action(self.path.removeprefix("/api/").split("/"), payload)
                self.reply(202, result if result is not None else {"accepted": True})
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                self.reply(409, {"error": str(error), "field": getattr(error, "field", None)})

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    config = read_json(args.config)
    diagnostic_path = Path(config["stateDirectory"]) / "service-exception.log"
    with diagnostic_path.open("a", encoding="utf-8") as diagnostics:
        faulthandler.enable(file=diagnostics)
        server = None
        manager = None
        try:
            # Binding happens before any process launch; a second start cannot create duplicates.
            server = ThreadingHTTPServer(("127.0.0.1", config["port"]), BaseHTTPRequestHandler)
            server.daemon_threads = True
            manager = Manager(config)
            server.RequestHandlerClass = handler(manager)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                while not manager.done.wait(2):
                    manager.tick()
            finally:
                # shutdown waits for serve_forever, which never runs on a failed startup.
                server.shutdown()
        except BaseException:
            traceback.print_exc(file=diagnostics)
            diagnostics.flush()
            raise
        finally:
            if server is not None:
                server.server_close()
            if manager is not None:
                manager.close()
            faulthandler.disable()


if __name__ == "__main__":
    main()
