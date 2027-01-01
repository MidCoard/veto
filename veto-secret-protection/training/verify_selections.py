"""Run the four-field Secret Special Judge on an unnumbered, value-labelled Secret Agent export."""

import argparse
from itertools import islice
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import ProxyHandler, build_opener, install_opener
from uuid import NAMESPACE_URL, uuid5

from evaluate_agent import IMPORT, LINE_BREAK, checksum, read_rows, source_text
from prepare_span_trial import (OPTIONAL, REQUIRED, TOOLS, calls, decode_call, grade_proposals, judge_proposals,
                                record, source_origin, span_value)
from run_agent_evaluation import completion, local_model
from selection_inference import RENDERER, system_for


OPTIONS = {"model": "secret-experiment", "temperature": 0, "tool_choice": "auto",
           "max_completion_tokens": 2048, "chat_template_kwargs": {"enable_thinking": False}}
REPORT = Path(__file__).resolve().parents[2] / "work/training-evaluations/secret-selections.json"
COUNTS = ("expected", "calls", "hit", "equivalent", "extra", "duplicate", "invalid", "rangeErrors",
          "boundaryErrors", "completed")
MAX_OBSERVATION_BYTES = 12_000
MAX_EVIDENCE_REPORT_BYTES = 16_000_000


def example(row):
    """Render only the source. Never feed gold tool calls to the model."""
    system, user, target, *receipts = row["messages"]
    if ((system["role"], user["role"], target["role"]) != ("system", "user", "assistant")
            or (receipts and [item["role"] for item in receipts] !=
                ["tool"] * len(target.get("tool_calls", [])) + ["assistant"])
            or any(item.get("tool_calls") for item in (system, user, *receipts))):
        raise ValueError("Expected one initial Secret extraction turn")
    origin = source_origin(system)
    source = user["content"]
    gold = set()
    gold_tool, = row["tools"]
    name = gold_tool["function"]["name"]
    if name.split("__")[-1] != IMPORT:
        raise ValueError("Expected a credential import dataset")
    for call in calls(row):
        function = call["function"]
        if function["name"] != name:
            raise ValueError("Undeclared gold tool")
        args = decode_call({"function": dict(function, name=IMPORT)})
        value = args.get("value") if args else None
        if not isinstance(value, str) or not value or value not in source:
            raise ValueError("Invalid expected credential")
        gold.add(value)
    request = record(row["id"], source, [])
    request["messages"].pop()
    request["messages"][0]["content"] = system_for(origin)
    if source_text(request) != source:
        raise ValueError("Numbering changed the original input")
    return request, gold


def invalid_reason(call, source):
    """Explain an already rejected selector. Never decide credit or admit a receipt here."""
    args = decode_call(call)
    if (args is None or not REQUIRED <= args.keys() <= REQUIRED | OPTIONAL
            or any(type(args[k]) is not int for k in REQUIRED)
            or any(not isinstance(args[k], str) or not args[k] for k in OPTIONAL & args.keys())):
        return "schema"
    if not 1 <= args["startLine"] <= args["endLine"] <= len(LINE_BREAK.findall(source)) + 1:
        return "range"
    return "boundary"


def text_for_review(value):
    if isinstance(value, str):
        value.encode("utf-8")
        return value
    return None


def review_call(call, source, value, outcome):
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict):
        function = {}
    raw = function.get("arguments")
    if "arguments" in function and not isinstance(raw, str):
        raw = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    return {"name": text_for_review(function.get("name")), "arguments": text_for_review(raw),
            "value": text_for_review(value), "error": invalid_reason(call, source) if value is None else None,
            "outcome": outcome}


def observed_output(turns, source, gold, proposals):
    """Keep complete turns up to the per-case limit. Never invent missing output."""
    graded = grade_proposals(source, gold, proposals)
    retained = []
    for finish, content, batch in turns:
        try:
            turn = {"finishReason": text_for_review(finish), "content": text_for_review(content),
                    "calls": [review_call(call, source, *next(graded)) for call in batch]}
            candidate = {"turns": retained + [turn], "truncated": False}
            if len(json.dumps(candidate, separators=(",", ":"))) > MAX_OBSERVATION_BYTES:
                break
        except UnicodeEncodeError:
            break
        retained.append(turn)
    return {"turns": retained, "truncated": len(retained) < len(turns)}


def verify(base, row, *, capture=False):
    request, gold = example(row)
    source = source_text(request)
    history = list(request["messages"])
    proposals = []
    turns = []
    references = {}
    completed = False
    for _ in range(6):
        choice, = completion(base, OPTIONS, history, TOOLS)
        reply = choice["message"]
        batch = reply.get("tool_calls") or []
        proposals.extend(batch)
        if capture:
            turns.append((choice.get("finish_reason"), reply.get("content"), batch))
        if reply.get("reasoning_content") or reply.get("refusal"):
            break
        if not batch:
            text = reply.get("content")
            completed = choice["finish_reason"] == "stop" and isinstance(text, str) and not text.strip()
            break
        values = [span_value(call, source) for call in batch]
        if None in values or choice["finish_reason"] in ("length", "content_filter"):
            break
        ids = [call.get("id") for call in batch]
        if not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(ids):
            break
        # Gold never participates in receipt admission. Equivalent calls share an opaque reference.
        for i, (call, value) in enumerate(zip(batch, values, strict=True)):
            if value not in references:
                identity = uuid5(NAMESPACE_URL, f"{row['id']}:{len(references)}")
                references[value] = f"cred_{identity}"
            args = json.dumps(decode_call(call), ensure_ascii=False, separators=(",", ":"))
            replay = {"id": call["id"], "type": "function", "function": {"name": IMPORT, "arguments": args}}
            message = {"role": "assistant", "tool_calls": [replay]}
            if i == 0 and reply.get("content"):
                message["content"] = reply["content"]
            history.extend((message, {"role": "tool", "tool_call_id": call["id"], "content": references[value]}))
    counts = judge_proposals(source, gold, proposals)
    errors = [invalid_reason(call, source) for call in proposals if span_value(call, source) is None]
    result = dict(counts, completed=completed, rangeErrors=errors.count("range"), boundaryErrors=errors.count("boundary"))
    if capture:
        result["observation"] = observed_output(turns, source, gold, proposals)
    return result


def publish(path, model, model_hash, dataset_hash, cases, *, staged=False, capture=False):
    model_id = model.name
    if not re.fullmatch(r"[\w.+-]{1,160}\.gguf", model_id, re.ASCII):
        model_id = f"model-{model_hash[:16]}.gguf"
    report = {"judge": "secret-selection-v1", "renderer": RENDERER, "selector": "distinct-value-v2",
              "model": model_id, "modelSha256": model_hash,
              "datasetSha256": dataset_hash, "rows": len(cases),
              "cases": [{key: case[key] for key in COUNTS} for case in cases]}
    if capture:
        if not staged:
            raise ValueError("Selection evidence requires managed publication")
        report["evidenceVersion"] = 1
        for result, case in zip(report["cases"], cases, strict=True):
            result["observation"] = case["observation"]
    data = json.dumps(report, separators=(",", ":")).encode()
    limit = MAX_EVIDENCE_REPORT_BYTES if capture else 4_000_000
    if (not cases or len(data) > limit or path.resolve() != path.absolute()
            or not all(re.fullmatch("[0-9a-f]{64}", digest) for digest in (model_hash, dataset_hash))):
        raise ValueError("Expected a bounded, nonempty local report")
    if staged:
        # Only the manager promotes a staged report after observing a successful exit.
        with path.open("xb") as stream:
            stream.write(data)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def run(options):
    # Both health checks and synthetic requests belong to this loopback worker.
    install_opener(build_opener(ProxyHandler({})))
    staged = options.staged_report is not None
    rows = read_rows(options.data)
    if staged and options.data.stat().st_size > 32_000_000:
        raise ValueError("Managed evaluation input exceeds 32 MB")
    model_hash, data_hash = checksum(options.model), checksum(options.data)
    capture_sha = options.capture_synthetic_sha256
    capture = capture_sha is not None
    if capture and (not staged or capture_sha != data_hash):
        raise ValueError("Selection evidence requires the approved synthetic input")
    if staged:
        rows = list(islice(rows, 10_001))
        if not 1 <= len(rows) <= 10_000:
            raise ValueError("Managed evaluation needs 1 to 10,000 labelled rows")
        print(f"evaluation-progress 0/{len(rows)}", flush=True)
    cases = []
    with local_model(options.model, options.executable) as base:
        for row in rows:
            cases.append(verify(base, row, capture=capture))
            if staged:
                print(f"evaluation-progress {len(cases)}/{len(rows)}", flush=True)
    if checksum(options.data) != data_hash or checksum(options.model) != model_hash:
        raise ValueError("Inputs changed during verification")
    publish(options.staged_report if staged else REPORT, options.model, model_hash, data_hash, cases,
            staged=staged, capture=capture)
    return len(cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "data", "executable"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--staged-report", type=Path)
    parser.add_argument("--capture-synthetic-sha256")
    options = parser.parse_args()
    if options.staged_report is None:
        print(f"Published {run(options)} rows to Veto Train")
    else:
        try:
            run(options)
        except Exception:
            # Model output and labelled source text must never reach managed logs.
            raise SystemExit("Special Judge failed before completing the report") from None


if __name__ == "__main__":
    main()
