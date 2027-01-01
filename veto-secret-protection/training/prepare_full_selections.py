"""Build every native split from the frozen source corpus before importing into Trainer."""

import argparse
from bisect import bisect_right
from copy import deepcopy
import hashlib
import json
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from prepare_span_trial import TOOLS, source_origin, span_value
from selection_inference import system_for

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "veto-training" / "service"))
try:
    from datasets import SPLITS
    from eval_engine import read_call, source_and_target
    from input_rendering import LINE_BREAK, render
finally:
    sys.path.pop(0)


def occurrences(text, value):
    start = 0
    while (index := text.find(value, start)) >= 0:
        yield index
        start = index + 1


def candidate_spans(source, lines, starts, value):
    for offset in occurrences(source, value):
        through = offset + len(value)
        first, last = bisect_right(starts, offset) - 1, bisect_right(starts, through) - 1
        first_end = starts[first] + len(lines[first])
        last_end = starts[last] + len(lines[last])
        if offset > first_end or through > last_end:
            continue
        args = {"startLine": first + 1, "endLine": last + 1}
        if first == last:
            yield args if lines[first] == value else dict(args, startText=value, endText=value)
            continue
        if (offset != starts[first] and offset >= first_end
                or through <= starts[last] and through != last_end):
            continue
        if offset != starts[first]:
            args["startText"] = source[offset:first_end]
        if through != last_end:
            args["endText"] = source[starts[last]:through]
        yield args


def convert(row):
    source, history, targets = source_and_target(row)
    if [message["role"] for message in history] != ["system"]:
        raise ValueError("Expected one extraction request without prior assistant turns")
    origin = source_origin(history[0])
    system, user = render(source, history[0]["content"], {
        "system": system_for(origin), "numberLines": True, "template": "{{input}}", "rules": {}})
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    declared = {definition["function"]["name"] for definition in row["tools"]}
    values = {}
    for message in targets:
        for call in message.get("tool_calls", []):
            name, args = read_call(call)
            if message["role"] != "assistant" or name not in declared:
                raise ValueError("Unexpected or undeclared annotation tool")
            value = args.get("value")
            if not isinstance(value, str) or not value:
                raise ValueError("Expected a nonempty source annotation")
            values[value] = None

    lines = LINE_BREAK.split(source)[::2]
    starts = [0] + [match.end() for match in LINE_BREAK.finditer(source)]
    calls = []
    for value in values:
        for args in candidate_spans(source, lines, starts, value):
            call = {"type": "function", "function": {"name": TOOLS[0]["function"]["name"], "arguments": args}}
            if span_value(call, source) == value:
                calls.append(call)
                break
        else:
            raise ValueError("Annotation has no exact, unambiguous source span")
    if calls:
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        for index, call in enumerate(calls):
            call["id"] = f"import_{index}"
            reference = uuid5(NAMESPACE_URL, f"{row['id']}:{index}")
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": "cred_" + str(reference)})
    # The supervised stop belongs to training, even when the label requires no calls.
    messages.append({"role": "assistant", "content": ""})
    return {"id": row["id"], "tools": deepcopy(TOOLS), "assistant_loss": "all", "messages": messages}


def export(source, destination, splits=SPLITS):
    if destination.exists():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as temp:
        staging = Path(temp) / "native"
        staging.mkdir()
        outputs = write_splits(source, staging, splits)
        staging.rename(destination)
        return outputs


def write_splits(source, destination, splits):
    manifest = json.loads((source / "manifest.json").read_bytes())["splits"]
    outputs = {}
    for split in splits:
        incoming, outgoing = hashlib.sha256(), hashlib.sha256()
        count = total = 0
        target = destination / (split + ".jsonl")
        with (source / target.name).open("rb") as stream, target.open("xb") as writer:
            for line in stream:
                incoming.update(line)
                row = convert(json.loads(line))
                count += 1
                data = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                total += len(data)
                if total > 300_000_000:
                    raise ValueError("Exceeded managed dataset file limit")
                outgoing.update(data)
                writer.write(data)
        expected = manifest[split]
        if count != expected["rows"] or incoming.hexdigest() != expected["sha256"]:
            raise ValueError("Source changed during conversion")
        outputs[split] = dict(rows=count, bytes=total,
                              sourceSha256=incoming.hexdigest(), sha256=outgoing.hexdigest())
    (destination / "manifest.json").write_text(json.dumps(outputs, indent=2) + "\n", encoding="utf8")
    return outputs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--split", choices=SPLITS, action="append", help="Export only the named splits")
    options = parser.parse_args()
    print(export(Path(__file__).resolve().parent / "data/secret-agent", options.destination, options.split or SPLITS))
