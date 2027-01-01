"""Run one fixed evaluation snapshot against a private local llama-server."""
import argparse
from contextlib import closing, contextmanager, nullcontext
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
import socket
import subprocess
import time

import eval_engine
from evaluation_plans import encode, expand, validate_plan
from python_judge import JudgeError
from selection_report import MAX_DETAILS_BYTES, MAX_SCORES_BYTES, TemporaryDetails


class InvalidSample(ValueError):
    pass


class InferenceError(RuntimeError):
    pass


class ReportTooLarge(ValueError):
    pass


def request(port, path, body=None):
    client = HTTPConnection("127.0.0.1", port, timeout=60 if body else 2)
    try:
        client.request("POST" if body else "GET", path, body, {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("本地推理服务返回错误。")
        data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("本地推理结果过大。")
        return json.loads(data)
    finally:
        client.close()


def request_options(model, tools):
    options = dict(model=model.name, temperature=0, max_completion_tokens=2048,
                   chat_template_kwargs={"enable_thinking": False})
    if tools:
        options["tool_choice"] = "auto"
    return options


@contextmanager
def local_model(model, executable):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [str(executable), "--model", str(model), "--host", "127.0.0.1",
               "--port", str(port), "--ctx-size", "16384", "--n-gpu-layers", "99",
               "--parallel", "1", "--threads", "1", "--jinja", "--log-disable"]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as server:
        try:
            ready_by = time.monotonic() + 90
            while True:
                if server.poll() is not None or time.monotonic() >= ready_by:
                    raise RuntimeError("本地模型未能启动。")
                try:
                    request(port, "/health")
                    break
                except (OSError, ValueError):
                    time.sleep(.5)

            def complete(messages, tools):
                if server.poll() is not None:
                    raise InferenceError
                payload = dict(request_options(model, tools), messages=messages)
                if tools:
                    payload["tools"] = tools
                try:
                    choice, = request(port, "/v1/chat/completions", encode(payload))["choices"]
                    return choice
                except (ValueError, OSError, KeyError, TypeError) as error:
                    raise InferenceError from error

            yield complete
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)


def score(snapshot, model, output, complete, temporary=None):
    header, raw = snapshot.split(b"\n", 1)
    config = json.loads(header)
    plan = config["plan"]
    validate_plan(plan)
    total = config["total"]
    if hashlib.sha256(raw).hexdigest() != config["datasetSha256"]:
        raise ValueError("评测快照已改变。")
    with model.open("rb") as stream:
        model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if plan["saveDetails"] != (temporary is None):
        raise ValueError("评测明细保存方式与方案不一致。")
    meta = dict(judge="evaluation-v4", runId=secrets.token_hex(16), plan=plan, model=model.name,
                modelSha256=model_hash, datasetSha256=config["datasetSha256"], rows=total)
    detail_bytes = 0
    print(f"evaluation-progress 0/{total}", flush=True)
    with output.open("xb") as stream:
        stream.write(encode(meta)[:-1] + b',"cases":[')
        processed = 0
        for line in raw.splitlines():
            try:
                row = expand(line, config["definitions"])
                result = eval_engine.evaluate(plan, row, complete)
            except JudgeError:
                raise
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                raise InvalidSample from error
            observation = result.pop("observation")
            observation["requestOptions"] = request_options(model, observation["tools"])
            details = encode(observation)
            detail_bytes += len(details) + 4
            if detail_bytes > MAX_DETAILS_BYTES:
                raise ReportTooLarge
            chunk = encode(result)
            if temporary is None:
                chunk = chunk[:-1] + b',"observation":' + details + b'}'
            else:
                temporary.append(details)
            if stream.tell() + len(chunk) + 3 > MAX_SCORES_BYTES + (detail_bytes if temporary is None else 0):
                raise ReportTooLarge
            if processed:
                stream.write(b",")
            stream.write(chunk)
            processed += 1
            print(f"evaluation-progress {processed}/{total}", flush=True)
        if processed != total:
            raise ValueError("评测快照行数不符。")
        stream.write(b"]}")


def main():
    parser = argparse.ArgumentParser()
    for arg in ("model", "snapshot", "executable", "staged-report"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--temporary-details")
    args = parser.parse_args()
    try:
        snapshot = args.snapshot.read_bytes()
        transfer = closing(TemporaryDetails(args.temporary_details)) if args.temporary_details else nullcontext()
        with transfer as temporary, local_model(args.model, args.executable) as complete:
            score(snapshot, args.model, args.staged_report, complete, temporary)
    except Exception as error:
        # Never persist provider bodies, inputs or reference answers in the worker log.
        print("evaluation-failed", type(error).__name__, flush=True)
        return {InvalidSample: 2, InferenceError: 3, ReportTooLarge: 4,
                RuntimeError: 5, JudgeError: 6}.get(type(error), 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
