"""Launch local, plan-bound evaluations and publish only complete reports."""

import json
from pathlib import Path
import re
import sys
import time

from assets import local_path, model_available
from atomic import replace_with_retry
from selection_report import REPORT_DIR, TemporaryDetails, selection_report


PROGRESS = re.compile(r"evaluation-progress ([0-9]+)/([0-9]+)")


def update_progress(state, line):
    match = PROGRESS.fullmatch(line.rstrip("\r"))
    if not match or state["status"] != "running":
        return
    total = state["total"]
    if match[2] != str(total) or len(match[1]) > len(match[2]):
        return
    processed = int(match[1])
    if state["processed"] <= processed <= total:
        state["processed"] = processed


class Evaluation:
    """Manager serializes lifecycle calls. The worker callback owns progress for its run."""

    def __init__(self, root, state_dir, config, child_factory):
        self.root = root
        self.factory = child_factory
        self.directory = root / REPORT_DIR
        self.pending = self.directory / ".evaluation.pending.json"
        self.input = self.directory / ".evaluation.snapshot"
        self.log = state_dir / "selection-evaluation.log"
        self.verifier = Path(__file__).resolve().with_name("eval_worker.py")
        self._check_report_paths()
        self.input.unlink(missing_ok=True)
        self.pending.unlink(missing_ok=True)
        self.executable = root / "models/llama.cpp/llama-server.exe"
        self.python = config.get("evaluationPython", sys.executable)
        self.timeout = config.get("evaluationTimeoutSeconds", 14_400)
        self.child = None
        self.deadline = None
        self.state = {"status": "idle"}
        self.transfer = None
        self.temporary_report = None
        self.temporary_rows = []

    def temporary_case(self, report_id, row):
        if self.temporary_report == report_id and 1 <= row <= len(self.temporary_rows):
            return json.loads(self.temporary_rows[row - 1])
        return None

    def _close_transfer(self):
        if self.transfer is not None:
            transfer, self.transfer = self.transfer, None
            transfer.close()

    @property
    def active(self):
        return self.child is not None

    def snapshot(self):
        return self.state.copy()

    def start(self, asset, env, snapshot):
        if self.active:
            raise ValueError("已有评测正在运行。")
        if asset.get("format") != "gguf":
            raise ValueError("请选择已登记的本地 GGUF 模型。")
        try:
            model = local_path(self.root, asset.get("path"))
            if model.as_posix().startswith("//") or not model_available(model, "gguf"):
                raise ValueError("已登记的 GGUF 文件不可用。")
            if any(path.resolve() != path or not path.is_file() for path in (self.verifier, self.executable)):
                raise ValueError("评测需要本地评测程序和 llama-server。")
            python = local_path(self.root, self.python)
            if python.as_posix().startswith("//") or not python.is_file():
                raise ValueError("评测需要本地 Python 3.11 或更高版本。")
            if type(self.timeout) is not int or not 1 <= self.timeout <= 86_400:
                raise ValueError("评测超时必须设为 1 到 86400 秒。")
            self._check_report_paths()
            if self.log.resolve() != self.log or (self.log.exists() and not self.log.is_file()):
                raise ValueError("评测日志路径不可用。")
            self.directory.mkdir(parents=True, exist_ok=True)
            # Recover a partial staging file left by service termination.
            self.pending.unlink(missing_ok=True)
            header = json.loads(snapshot[:snapshot.index(b"\n")])
            self.binding = {"datasetSha256": header["datasetSha256"], "plan": header["plan"],
                            "evidence": header["plan"]["saveDetails"], "model": model.name}
            self.input.unlink(missing_ok=True)
            try:
                with self.input.open("xb") as stream:
                    stream.write(snapshot)
            except OSError:
                self.input.unlink(missing_ok=True)
                raise
        except (OSError, RuntimeError):
            raise ValueError("无法访问评测所需的本地文件。") from None

        command = [str(python), "-E", "-S", "-B", "-u", "-X", "utf8", str(self.verifier),
                   "--model", str(model), "--snapshot", str(self.input), "--executable", str(self.executable),
                   "--staged-report", str(self.pending)]
        state = {"status": "running", "model": asset.get("name") or model.name, "total": header["total"], "processed": 0}
        deadline = time.monotonic() + self.timeout
        try:
            if not self.binding["evidence"]:
                self.transfer = TemporaryDetails()
                command.extend(["--temporary-details", self.transfer.memory.name])
            worker_env = {key: value for key, value in env.items() if key.upper() != "VETO_TRAINER_DSN"}
            child = self.factory(command, self.root, worker_env, self.log,
                                 backend=True, memory_limit=10_000_000_000,
                                 on_line=lambda line: update_progress(state, line))
        except (OSError, RuntimeError, ValueError):
            self._close_transfer()
            self.input.unlink(missing_ok=True)
            self.state = dict(state, status="failed", message="无法启动受限评测进程。")
            raise ValueError(self.state["message"]) from None
        self.child, self.deadline, self.state = child, deadline, state
        return self.snapshot()

    def _check_report_paths(self):
        if any(path.resolve() != path for path in (self.input, self.pending)):
            raise ValueError("评测报告目录必须位于仓库的本地工作区。")

    def tick(self):
        if not self.active:
            return
        if time.monotonic() >= self.deadline:
            self._finish("failed", "评测达到运行时限。")
            return
        try:
            code = self.child.poll()
        except OSError:
            self._finish("failed", "无法确认评测进程状态。")
            return
        if code is not None:
            row = self.state["processed"] + 1
            reasons = {
                2: f"第 {row} 条样本与方案不匹配，请在方案中预览该行。",
                3: f"第 {row} 条样本推理失败，请检查模型和输入长度。",
                4: "评测明细超过 64 MB 或评分记录超过 16 MB，请缩小数据范围。",
                5: "无法启动本地推理，请检查模型和 llama-server。",
                6: f"第 {row} 条样本的 Python 判题失败，请在方案中试判该行并检查沙箱。",
            }
            self._finish("completed" if code == 0 else "failed", reasons.get(code, "评测进程未生成完整报告。"))

    def _finish(self, status, message):
        child, self.child = self.child, None
        self.deadline = None
        try:
            child.close()
            self._check_report_paths()
            self.input.unlink(missing_ok=True)
            if status == "completed":
                report = selection_report(self.root, path=self.pending, validate_observations=True)
                total = self.state.get("total")
                if (report["status"] == "completed" and total == len(report["cases"])
                        and all(report.get(key) == value for key, value in self.binding.items())):
                    target = self.directory / ("evaluation-" + report["reportId"] + ".json")
                    if target.resolve() != target:
                        raise ValueError("评测报告路径无效。")
                    rows = self.transfer.collect(report) if self.transfer is not None else []
                    replace_with_retry(self.pending, target)
                    self.temporary_report = report["reportId"] if rows else None
                    self.temporary_rows = rows
                    count = len(report["cases"])
                    self.state.update(status="completed", processed=count, total=count)
                    return
                status = "failed"
            self.pending.unlink(missing_ok=True)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            status, message = "failed", "无法保存或清理本次评测的报告。"
        finally:
            self._close_transfer()
        self.state.update(status=status, message=message)

    def cancel(self):
        if self.active:
            self._finish("cancelled", "评测已取消。")
        return self.snapshot()

    def close(self):
        self.cancel()
        self.temporary_rows.clear()
        self.temporary_report = None
