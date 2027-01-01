"""Compare two local Secret GGUFs on held-out prompts with simulated imports."""

import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import shutil
import socket
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, uuid5

from evaluate_agent import arguments, evaluate, checksum, label_cohorts, read_cohorts, read_rows, source_text

RECEIPT_PROTOCOL = "cred-uuid-v3"
SCORING_PROTOCOL = "credential-diagnostics-v2"


def model_tools(wire_tools):
    """Match llama.cpp's template-facing function definition, independent of SDK field order."""
    return [{"type": "function", "function": {
        key: tool["function"][key] for key in ("name", "description", "parameters")
    }} for tool in wire_tools]


def read_request_options(path):
    with path.open("rb") as stream:
        data = stream.read(4097)
    if len(data) > 4096:
        raise ValueError("Native request options exceed 4 KiB")
    options = json.loads(data)
    if (not isinstance(options, dict)
            or set(options) != {"model", "temperature", "max_completion_tokens", "tool_choice"}
            or not isinstance(options["model"], str) or not options["model"]
            or type(options["temperature"]) not in (int, float)
            or not 0 <= options["temperature"] <= 2
            or type(options["max_completion_tokens"]) is not int
            or not 0 < options["max_completion_tokens"] <= 16384 or options["tool_choice"] != "auto"):
        raise ValueError("Expected captured LOCAL native request options")
    return options


def completion(base, options, messages, tools):
    body = json.dumps(dict(options, messages=messages, tools=tools)).encode()
    request = Request(base + "/v1/chat/completions", data=body,
                      headers={"Content-Type": "application/json"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read(2_000_000))["choices"]
        except HTTPError as error:
            if attempt or error.code < 500:
                raise
            error.close()
            time.sleep(1)


def trace(base, row, request_options=None):
    source = source_text(row)
    messages = [dict(message) for message in row["messages"] if message["role"] in ("system", "user")]
    tool_source = any(message["role"] == "system"
                      and "The host-attributed source is tool result." in message["content"].splitlines()
                      for message in messages)
    calls = []
    receipts = {}
    completed = False
    initial_call_count = 0
    options = ({"model": "local", "temperature": 0, "max_tokens": 4096, "seed": 42}
               if request_options is None else request_options)
    tools = row["tools"] if request_options is None else [
        {"type": tool["type"], "function": dict(tool["function"], strict=False)} for tool in row["tools"]
    ]
    for step in range(8):
        choices = completion(base, options, messages, tools)
        if len(choices) != 1:
            break
        choice = choices[0]
        message = choice["message"]
        issued = message.get("tool_calls") or []
        if step == 0:
            initial_call_count = len(issued)
        calls.extend(issued)
        if not issued:
            content = message.get("content")
            completed = (choice["finish_reason"] == "stop" and isinstance(content, str)
                         and not content.strip() and message.get("refusal") is None)
            break
        selections = [arguments(call, source) for call in issued]
        if choice["finish_reason"] in ("length", "content_filter") or None in selections:
            break
        for index, (call, selection) in enumerate(zip(issued, selections, strict=True)):
            value = selection["value"]
            if tool_source and selection["visibility"] == "PUBLIC":
                break
            if value not in receipts:
                # Stable across model comparisons without encoding the selected secret.
                identity = uuid5(NAMESPACE_URL, f"veto:eval:{row['id']}:{len(receipts)}")
                receipts[value] = selection, f"cred_{identity}"
            original, reference = receipts[value]
            if selection != original:
                break
            # The host replays each call immediately before its linked tool result.
            replay_call = call
            if request_options is not None:
                args = call["function"]["arguments"]
                parsed = json.loads(args) if isinstance(args, str) else args
                replay_call = {"id": call["id"], "type": "function", "function": {
                    "name": call["function"]["name"],
                    "arguments": json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
                }}
            replay = {"role": "assistant", "tool_calls": [replay_call]}
            if index == 0 and message.get("content"):
                replay["content"] = message["content"]
            messages.append(replay)
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": reference})
        else:
            continue
        break
    return {"id": row["id"], "tool_calls": calls, "completed": completed,
            "initialCallCount": initial_call_count}


@contextmanager
def local_model(model, executable):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    command = [str(executable), "--model", str(model), "--host", "127.0.0.1",
               "--port", str(port), "--ctx-size", "16384", "--n-gpu-layers", "99",
               "--parallel", "1", "--threads", "1", "--jinja", "--log-disable"]
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as server:
        try:
            ready_by = time.monotonic() + 45
            while True:
                if server.poll() is not None or time.monotonic() >= ready_by:
                    raise RuntimeError("Evaluator model server did not become ready")
                try:
                    with urlopen(base + "/health", timeout=2):
                        break
                except (URLError, TimeoutError):
                    time.sleep(.5)

            yield base
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)


def score_model(model, executable, rows, on_sample, deadline, *, request_options=None):
    volumes = {Path.cwd().anchor, model.anchor, executable.anchor, "C:/", "D:/", "E:/"}
    restarts = 0
    predict = trace if request_options is None else lambda base, row: trace(base, row, request_options)
    with ExitStack() as server:
        base = server.enter_context(local_model(model, executable))

        def predictions():
            nonlocal base, restarts
            for row in rows:
                if time.monotonic() >= deadline or any(
                        shutil.disk_usage(volume).free < 14_000_000_000 for volume in volumes):
                    raise RuntimeError("Evaluation resource limit reached")
                try:
                    prediction = predict(base, row)
                except (HTTPError, TimeoutError) as error:
                    if isinstance(error, HTTPError):
                        error.close()
                        if error.code < 500:
                            raise
                    if restarts >= 8:
                        raise
                    # A sequence-dependent server error can survive a request retry.
                    # Re-evaluate just this sample on a fresh instance of the same model.
                    server.close()
                    restarts += 1
                    base = server.enter_context(local_model(model, executable))
                    prediction = predict(base, row)
                on_sample()
                yield prediction

        result = evaluate(rows, predictions())
        result.pop("firstFailureIds")
        return dict(result, serverRestarts=restarts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "exported", "baseline", "executable", "report"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument("--cohorts", type=Path)
    parser.add_argument("--native-request", type=Path)
    parser.add_argument("--resume-baseline", action="store_true")
    args = parser.parse_args()
    if (args.data.stat().st_size > 32_000_000 or args.exported == args.baseline
            or args.report.exists() != args.resume_baseline):
        raise SystemExit("Invalid inputs or report does not match requested mode")
    rows = list(read_rows(args.data))
    if not 1 <= len(rows) <= 1000 or len({row["id"] for row in rows}) != len(rows):
        raise SystemExit("Expected at most 1,000 uniquely identified held-out rows")
    report = {"status": "running", "completed": 0, "total": 2 * len(rows), "samples": len(rows),
              "model": args.exported.name, "receiptProtocol": RECEIPT_PROTOCOL, "scoringProtocol": SCORING_PROTOCOL,
              "datasetSha256": checksum(args.data),
              "exportedSha256": checksum(args.exported), "baselineSha256": checksum(args.baseline)}
    if args.cohorts:
        labels, report["cohortsSha256"] = read_cohorts(args.cohorts)
        rows = list(label_cohorts(rows, labels))
    request_options = read_request_options(args.native_request) if args.native_request else None
    if args.native_request:
        report["nativeRequestSha256"] = checksum(args.native_request)
    variants = ("exported", "baseline")
    if args.resume_baseline:
        if args.report.stat().st_size > 65_536:
            raise SystemExit("Existing evaluation report exceeds size limit")
        previous = json.loads(args.report.read_text(encoding="utf-8"))
        identifiers = ("model", "receiptProtocol", "scoringProtocol", "datasetSha256", "exportedSha256",
                       "baselineSha256", "samples")
        if (previous.get("status") != "failed"
                or any(report[key] != previous.get(key) for key in identifiers)
                or report.get("cohortsSha256") != previous.get("cohortsSha256")
                or report.get("nativeRequestSha256") != previous.get("nativeRequestSha256")
                or previous.get("exported", {}).get("samples") != len(rows)):
            raise SystemExit("No matching completed export evaluation to preserve")
        report.update(exported=previous["exported"], completed=len(rows))
        variants = ("baseline",)
    temporary = args.report.with_suffix(".tmp")

    def save():
        temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
        for attempt in range(4):
            try:
                temporary.replace(args.report)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(.1)

    def on_sample():
        report["completed"] += 1
        if report["completed"] % 5 == 0:
            save()

    deadline = time.monotonic() + 4 * 3600
    save()
    try:
        for name in variants:
            if request_options is None:
                report[name] = score_model(getattr(args, name), args.executable, rows, on_sample, deadline)
            else:
                report[name] = score_model(getattr(args, name), args.executable, rows, on_sample, deadline,
                                           request_options=request_options)
        report["status"] = "completed"
    except Exception as error:
        report.update(status="failed", errorType=type(error).__name__)
        if isinstance(error, HTTPError):
            report["httpStatus"] = error.code
        return 1
    finally:
        save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
