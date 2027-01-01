"""Content-free training location, exception evidence and independent watchdogs."""
import json
import os
import subprocess
import threading
import time
import traceback
import xml.etree.ElementTree as ET

WINDOWS_QUERY_TIMEOUT = 20
WINDOWS_SHUTDOWN_GRACE = 2


class RuntimeMonitor:
    def __init__(self, run_id, emit, slow_seconds=120, stall_seconds=600):
        if not 0 < slow_seconds < stall_seconds:
            raise ValueError("Require 0 < slow timeout < no-progress timeout")
        self.emit = emit
        self.slow_seconds = slow_seconds
        self.stall_seconds = stall_seconds
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.location = dict(run_id=run_id, optimizer_step=None, micro_step=None,
                             sample_ids=None, input_tokens=None, phase="initializing")
        self.last_progress = time.monotonic()
        self.started_at = time.time()
        self.incomplete = False
        self.reported = None

    def report(self, kind, **evidence):
        with self.lock:
            record = dict(self.location)
            elapsed = time.monotonic() - self.last_progress
        record.update(type="runtime_diagnostic", kind=kind, timestamp=time.time(),
                      discovered_at=time.time(), started_at=self.started_at,
                      seconds_without_progress=elapsed,
                      progress_state="no_progress" if elapsed >= self.stall_seconds else
                      "slow_step" if elapsed >= self.slow_seconds else "recent_progress")
        record.update(evidence)
        if kind in ("monitor_incomplete", "monitor_unavailable"):
            self.incomplete = True
        self.emit(record)

    def progress(self, **location):
        with self.lock:
            self.location.update(location)
            self.last_progress = time.monotonic()
            previous = self.reported
            self.reported = None
        if previous:
            self.report("progress_resumed")

    def exception(self, error):
        # No locals or input tensors: preserve the exception, not sample contents.
        code = getattr(error, "cuda_error_code", None)
        if not isinstance(code, (int, str)):
            code = None
        self.report("training_exception", exception_type=type(error).__qualname__,
                    message=str(error), traceback="".join(traceback.format_exception(error)),
                    cuda_error_code=code, code_status="available" if code is not None else "unknown",
                    failed_state_recoverable=False)

    def start(self):
        # Establish the cursor before admitting any training work.
        self.initial_windows = None
        if os.name == "nt":
            try:
                self.initial_windows = self.read_windows()
            except BaseException as error:
                self.report("monitor_unavailable", monitor="windows", message=str(error))
        self.progress_thread = threading.Thread(target=self.watch_progress, daemon=True)
        self.windows_thread = threading.Thread(target=self.watch_windows, daemon=True)
        self.progress_thread.start()
        self.windows_thread.start()

    def close(self):
        self.stopped.set()
        self.progress_thread.join(timeout=1)
        # Stop scheduling reads, but give the in-flight query its normal budget
        # to deliver the last batch (or its real failure) before ending coverage.
        self.windows_thread.join(timeout=WINDOWS_QUERY_TIMEOUT + WINDOWS_SHUTDOWN_GRACE)
        if self.progress_thread.is_alive():
            self.report("monitor_incomplete", monitor="shutdown", worker="progress",
                        message="Progress watchdog exceeded its shutdown deadline")
        if self.windows_thread.is_alive():
            self.report("monitor_incomplete", monitor="shutdown", worker="windows",
                        message="Windows event reader exceeded its shutdown deadline; the last batch could not be confirmed")
        self.report("monitor_ended", ended_at=time.time(), incomplete=self.incomplete)

    def check_progress(self):
        with self.lock:
            elapsed = time.monotonic() - self.last_progress
            state = "no_progress" if elapsed >= self.stall_seconds else "slow_step" if elapsed >= self.slow_seconds else None
            if state == self.reported:
                return
            self.reported = state
        if state:
            self.report(state, message="No completed training boundary observed; this is not a GPU TDR diagnosis")

    def watch_progress(self):
        try:
            while not self.stopped.wait(1):
                self.check_progress()
        except BaseException as error:
            self.report("monitor_unavailable", monitor="progress", message=str(error))

    def query_windows(self, cursor=None):
        # Cursor covers all System records, including unrelated providers.
        predicate = "" if cursor is None else f" | Where-Object {{ $_.RecordId -gt {int(cursor)} }}"
        script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference='Stop'; $all=@(Get-WinEvent -LogName System -MaxEvents 2048); "
        script += "$events=@($all" + predicate + "); "
        script += """
        @{cursor=($all | Measure-Object RecordId -Maximum).Maximum;
          oldest=($all | Measure-Object RecordId -Minimum).Minimum;
          events=@($events | Where-Object {
            $_.ProviderName -match 'nvlddmkm|Display' -and $_.Level -le 2
          } | ForEach-Object {
            @{event_time=$_.TimeCreated.ToUniversalTime().ToString('o');
              provider=$_.ProviderName; event_id=$_.Id; record_id=$_.RecordId;
              message=$_.Message; xml=$_.ToXml()}
          })} | ConvertTo-Json -Depth 6 -Compress
        """
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=WINDOWS_QUERY_TIMEOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "Windows event query failed")
        return json.loads(result.stdout)

    def read_windows(self, cursor=None):
        """Retry only bounded reader timeouts; never discard the last event cursor."""
        for attempt in range(1, 4):
            if self.stopped.is_set():
                return None
            try:
                result = self.query_windows(cursor)
                if attempt > 1:
                    self.report("windows_monitor_recovered", monitor="windows", incomplete=True,
                                query_attempt=attempt, last_successful_cursor=cursor,
                                recovered_cursor=result["cursor"],
                                message="Windows event reading resumed; earlier incomplete evidence is retained")
                return result
            except subprocess.TimeoutExpired as error:
                self.report("monitor_incomplete", monitor="windows", query_attempt=attempt,
                            query_attempt_limit=3, last_successful_cursor=cursor,
                            exception_type=type(error).__qualname__, message=str(error),
                            traceback="".join(traceback.format_exception(error)))
                if attempt == 3:
                    raise
                if self.stopped.wait(attempt * 2):
                    return None

    def watch_windows(self):
        if os.name != "nt":
            self.report("monitor_unavailable", monitor="windows", message="Windows event monitor unavailable on this platform")
            return
        try:
            initial = getattr(self, "initial_windows", None)
            if hasattr(self, "initial_windows") and initial is None:
                return
            if initial is None:
                initial = self.read_windows()
            if initial is None:
                return
            cursor = initial["cursor"]
            if cursor is None:
                raise RuntimeError("System event cursor unavailable")
            self.report("windows_monitor_started", cursor=cursor,
                        message="Historical events are not current-run alerts")
            for event in initial["events"]:
                self.report_windows_event("windows_historical_event", event)
            while not self.stopped.wait(2):
                batch = self.read_windows(cursor)
                if batch is None:
                    return
                if batch["oldest"] > cursor + 1 or batch["cursor"] < cursor:
                    self.report("monitor_incomplete", monitor="windows", message="System event cursor gap or log reset")
                for event in sorted(batch["events"], key=lambda item: item["record_id"]):
                    if event["record_id"] <= cursor:
                        continue
                    self.report_windows_event("windows_driver_event", dict(event,
                        attribution="Temporal correlation only; process and GPU cause unknown"))
                cursor = batch["cursor"]
        except BaseException as error:
            self.report("monitor_unavailable", monitor="windows", message=str(error))

    def report_windows_event(self, kind, event):
        evidence = dict(event)
        evidence["message_status"] = "available" if evidence.get("message") else "unavailable"
        if not evidence.get("message"):
            try:
                root = ET.fromstring(evidence["xml"])
                namespace = "{http://schemas.microsoft.com/win/2004/08/events/event}"
                payload = root.find(namespace + "EventData")
                if payload is None:
                    payload = root.find(namespace + "UserData")
                if payload is not None:
                    evidence["raw_event_data"] = ET.tostring(payload, encoding="unicode")
                else:
                    evidence["event_data_status"] = "unavailable"
            except (ET.ParseError, KeyError, TypeError):
                # The original XML remains evidence even when payload decoding fails.
                evidence["event_data_status"] = "unavailable"
        self.report(kind, **evidence)
