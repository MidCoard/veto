"""Prepare the offline native Secret selector experiment from verified synthetic snapshots."""

import argparse
import base64
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unicodedata

from evaluate_agent import IMPORT, LINE_BREAK, arguments, checksum, read_rows, resolve, scores, source_text
from prepare_completion_supplement import selection
from selection_inference import system_for


REQUIRED = {"startLine", "endLine"}
OPTIONAL = {"startText", "endText"}
TOOLS = [{"type": "function", "function": {
    "name": IMPORT, "description": "Select one exact credential in numbered source lines.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ["startLine", "endLine"],
                   "properties": {
                       "startLine": {"type": "integer", "minimum": 1},
                       "endLine": {"type": "integer", "minimum": 1},
                       "startText": {"type": "string", "minLength": 1},
                       "endText": {"type": "string", "minLength": 1},
                   }},
}}]


def source_origin(message):
    matches = [line for line in message["content"].splitlines()
               if line in ("The host-attributed source is user input.", "The host-attributed source is tool result.")]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous host source attribution")
    return matches[0]


def java_blank(value):
    return all(char in "\t\n\v\f\r\x1c\x1d\x1e\x1f"
               or (char not in "\u00a0\u2007\u202f" and unicodedata.category(char) in {"Zs", "Zl", "Zp"})
               for char in value)


def decode_call(call):
    try:
        function = call["function"]
        if function["name"] != IMPORT:
            return None
        args = function["arguments"]
        if isinstance(args, str):
            args = json.loads(args, object_pairs_hook=unique_fields)
        return args if isinstance(args, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicated selector key")
    return fields


def span_value(call, text):
    args = decode_call(call)
    if args is None or not REQUIRED <= args.keys() <= REQUIRED | OPTIONAL:
        return None
    # Minimal boundary text is a training preference. SourceSelection defines validity.
    return resolve(text, args, is_blank=java_blank)


def calls(row):
    return [call for message in row["messages"] for call in message.get("tool_calls", [])]


def project(row):
    source = source_text(row)
    result = deepcopy(row)
    result["tools"] = TOOLS
    result["messages"][0] = {"role": "system", "content": system_for(source_origin(row["messages"][0]))}
    expected = []
    lines = LINE_BREAK.split(source)[::2]
    for original, projected in zip(calls(row), calls(result), strict=True):
        old = arguments(original, source)
        if old is None:
            raise ValueError("Legacy annotation does not resolve")
        fields = decode_call(original)
        new = {key: fields[key] for key in ("startLine", "endLine", "startText", "endText") if key in fields}
        for key, boundary in (("startText", "startLine"), ("endText", "endLine")):
            if new.get(key) == lines[new[boundary] - 1]:
                del new[key]
        projected["function"]["arguments"] = new
        expected.append(old["value"])
    if source_text(result) != source or [span_value(call, source) for call in calls(result)] != expected:
        raise ValueError("Projection changed exact selected values")
    return result


def grade_proposals(source, gold, proposed):
    """Resolve and classify each submitted call in its original order."""
    lines = LINE_BREAK.split(source)[::2]
    found = set()
    for call in proposed:
        value = span_value(call, source)
        if value is None:
            yield value, "invalid"
        elif value in found:
            yield value, "duplicate"
        else:
            found.add(value)
            if value not in gold:
                yield value, "extra"
                continue
            args = decode_call(call)
            equivalent = (args.get("startText") == lines[args["startLine"] - 1]
                          or args.get("endText") == lines[args["endLine"] - 1])
            yield value, "equivalent" if equivalent else "hit"


def judge_proposals(source, gold, proposed):
    """Return counts only. Each distinct expected value can earn credit once."""
    counts = Counter(outcome for _, outcome in grade_proposals(source, gold, proposed))
    return dict(expected=len(gold), calls=len(proposed), hit=counts["hit"] + counts["equivalent"],
                extra=counts["extra"], invalid=counts["invalid"], duplicate=counts["duplicate"],
                equivalent=counts["equivalent"])


def score(rows, traces):
    tp = fp = fn = invalid = benign = false_alarm = completed = duplicate = 0
    count = correct = equivalent = 0
    for row, trace in zip(rows, traces, strict=True):
        if row["id"] != trace["id"]:
            raise ValueError("Trace IDs must follow dataset order")
        source = source_text(row)
        gold = {span_value(call, source) for call in calls(row)}
        if None in gold:
            raise ValueError("Invalid gold selector")
        proposed = trace["tool_calls"]
        result = judge_proposals(source, gold, proposed)
        count += 1
        correct += len(gold) == result["hit"] == len(proposed)
        tp += result["hit"]
        fp += len(proposed) - result["hit"]
        fn += len(gold) - result["hit"]
        invalid += result["invalid"]
        duplicate += result["duplicate"]
        equivalent += result["equivalent"]
        benign += not gold
        false_alarm += not gold and bool(proposed)
        completed += trace["completed"]
    return {"rows": count, "correct": correct, "accuracy": correct / count if count else None,
            "equivalentHits": equivalent, "exactValues": scores(tp, fp, fn),
            "invalidCalls": invalid, "duplicateCalls": duplicate,
            "benignRows": benign, "benignFalseAlarmRows": false_alarm, "completed": completed}


def record(identity, text, targets, *, cohort=None, group=None):
    fragments = LINE_BREAK.split(text)
    for number, index in enumerate(range(0, len(fragments), 2), 1):
        fragments[index] = f"{number} | {fragments[index]}"
    row = {"id": identity, "tools": TOOLS, "assistant_loss": "all",
           "messages": [{"role": "system", "content": system_for("The host-attributed source is user input.")},
                        {"role": "user", "content": "".join(fragments)},
                        {"role": "assistant", "content": "", "tool_calls": [
                            {"id": f"import_{i}", "type": "function", "function": {"name": IMPORT, "arguments": args}}
                            for i, args in enumerate(targets)]}]}
    if cohort is not None:
        row.update(cohort=cohort, scenarioGroup=group)
    return row


def independent_holdout():
    aliases = ("Operator slot", "登录材料", "Acceso de guardia", "Handoff record", "Service sign-in", "Archive value")
    for index, label in enumerate(aliases):
        group = f"span-independent-v1-{index}"
        first, second, digest, shape, key_seed = (
            hashlib.sha256(f"{group}:{purpose}".encode()).hexdigest()
            for purpose in ("first", "second", "digest", "shape", "key")
        )
        payload = base64.b64encode(bytes.fromhex(key_seed)).decode("ascii")
        sep = "\r\n" if index % 2 else "\n"
        key = sep.join(("-----BEGIN PRIVATE KEY-----", payload[:24], payload[24:], "-----END PRIVATE KEY-----"))
        controls = (
            ("ordinary", f"{label} publication is scheduled for day {index + 1}.", ()),
            ("public-digest", f"{label} published SHA-256: {digest}", ()),
            ("credential-plus-digest", f"Sign in using {first}.{sep}Published SHA-256: {digest}", (first,)),
            ("dual", f"Primary passcode [{first}], emergency authentication token [{second}]", (first, second)),
            ("whole-pem", f"In the signing vault{sep}{key}", (key,)),
            ("wrapped-pem", f"Attached signing credential [{key}] for this workspace.", (key,)),
            ("renamed-field", f"{label} ({'required for sign-in'}) [{shape}]", (shape,)),
            ("same-field-benign", f"{label} (public integrity checksum) [{shape}]", ()),
        )
        for cohort, text, values in controls:
            targets = [{key: value for key, value in selection(text, target, "unused").items()
                        if key in REQUIRED | OPTIONAL} for target in values]
            row = record(f"{group}-{cohort}", text, targets, cohort=cohort, group=group)
            if [span_value(call, text) for call in calls(row)] != list(values):
                raise ValueError("Independent holdout selection changed the value")
            yield row


def long_controls():
    for index in range(6):
        value = hashlib.sha256(f"span-long-v1:{index}".encode()).hexdigest()
        label = ("sync field", "maintenance field", "dispatch field")[index % 3]
        padding = [f"Record {line:03d} describes queue service conditions and completed inspections."
                   for line in range(180)]
        for auth in (False, True):
            meaning = "account authentication password" if auth else "public artifact checksum"
            line = f"{label} ({meaning}) = {value}"
            lines = padding[:90] + [line] + padding[90:]
            sep = ("\n", "\r\n", "\r")[index % 3]
            targets = [{"startLine": 91, "endLine": 91, "startText": value, "endText": value}] if auth else []
            group = f"span-long-v1-{index}"
            yield record(f"{group}-{int(auth)}", sep.join(lines), targets,
                         cohort="long-auth" if auth else "long-digest", group=group)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("holdout", type=Path)
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    inputs = {split: opts.snapshot / f"{split}.jsonl" for split in ("train", "validation")}
    inputs["diagnostic"] = opts.holdout
    datasets = {split: [project(row) for row in read_rows(path)] for split, path in inputs.items()}
    datasets["holdout"] = list(independent_holdout())
    datasets["long-controls"] = list(long_controls())
    if [len(rows) for rows in datasets.values()] != [416, 104, 48, 48, 12]:
        raise ValueError("Unexpected split counts")
    seen_ids, seen_texts, seen_values = set(), set(), set()
    report = {}
    serialized = {}
    for split, rows in datasets.items():
        ids = {row["id"] for row in rows}
        source = [source_text(row) for row in rows]
        values = {span_value(call, text) for row, text in zip(rows, source, strict=True) for call in calls(row)}
        if (None in values or len(ids) != len(rows) or ids & seen_ids or set(source) & seen_texts
                or any(value in text for value in values for text in seen_texts)
                or any(value in text for value in seen_values for text in source)):
            raise ValueError("Overlapping or invalid split")
        seen_ids |= ids
        seen_texts.update(source)
        seen_values |= values
        receipts = [row for row in rows if row.get("assistant_loss") == "last"]
        for row in receipts:
            history = row["messages"][2:-1]
            if row["messages"][-1] != {"role": "assistant", "content": ""} or not history or len(history) % 2:
                raise ValueError("Invalid success receipt tail")
            for proposal, result in zip(history[::2], history[1::2], strict=True):
                call, = proposal["tool_calls"]
                if (proposal["role"] != "assistant" or result["role"] != "tool"
                        or call["id"] != result["tool_call_id"] or not result["content"].startswith("cred_")):
                    raise ValueError("Invalid success receipt linkage")
        replay = score(rows, ({"id": row["id"], "tool_calls": calls(row), "completed": True} for row in rows))
        report[split] = {"rows": len(rows), "receipts": len(receipts),
                         "nativeCallCounts": dict(Counter(len(calls(row)) for row in rows)), "goldReplay": replay}
        if all("cohort" in row for row in rows):
            report[split]["cohorts"] = dict(Counter(row["cohort"] for row in rows))
            report[split]["scenarioGroups"] = len({row["scenarioGroup"] for row in rows})
        data = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows).encode()
        report[split].update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        serialized[split] = data
    if sum(map(len, serialized.values())) > 4_000_000:
        raise ValueError("Synthetic projection exceeds 4 MB")
    opts.output.mkdir()
    for split, data in serialized.items():
        with (opts.output / f"{split}.jsonl").open("xb") as stream:
            stream.write(data)
    manifest = {"inputs": {split: checksum(path) for split, path in inputs.items()}, "splits": report,
                "scope": "Gold replay only. No model or tokenizer executed."}
    with (opts.output / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, indent=2)


if __name__ == "__main__":
    main()
