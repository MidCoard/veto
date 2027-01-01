"""Prepare a bounded pilot snapshot from frozen synthetic extraction and new completion data."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from evaluate_agent import arguments, read_rows, resolve, source_text


SEED = "veto-secret-completion-replay-v1"
VALIDATION_QUOTAS = dict(ordinary=20, digest=6, inline=14, multiple=9, pem_whole=5,
                         pem_embedded=9, public=8, tool_private=7)
DIGEST_CONTEXT = re.compile(r"sha[- ]?(?:256|384|512)|digest|checksum|摘要|校验和", re.I)
HEX_DIGEST = re.compile(r"\b[a-f0-9]{64}\b", re.I)
IDENTITY = ("id", "sourceId", "scenarioGroup", "text")


def gold_values(row):
    values = [resolve(row["text"], call) for call in row["imports"]]
    if row.get("synthetic") is not True or any(value is None for value in values):
        raise ValueError("Replay requires synthetic annotations with resolvable ranges")
    return values


def cohort(row):
    calls = row["imports"]
    if not calls:
        return "digest" if any(DIGEST_CONTEXT.search(line) and HEX_DIGEST.search(line)
                               for line in row["text"].splitlines()) else "ordinary"
    if len(calls) > 1:
        return "multiple"
    call = calls[0]
    if call["startLine"] != call["endLine"]:
        return "pem_embedded" if "startText" in call or "endText" in call else "pem_whole"
    if call["visibility"] == "PUBLIC":
        return "public"
    return "tool_private" if row["source_kind"] == "tool" else "inline"


def native_arguments(row):
    calls = row["messages"][-1].get("tool_calls", [])
    raw_arguments = [call["function"]["arguments"] for call in calls]
    return [json.loads(raw) if isinstance(raw, str) else raw for raw in raw_arguments]


def supplement_base(path):
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    result = {}
    for split in ("train", "validation", "test"):
        name = f"{split}.jsonl"
        with (path / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != manifest["files"][name]["sha256"]:
                raise ValueError("Supplement checksum does not match the verified manifest")
        result[split] = list(read_rows(path / name))
    return result


def protected_native(rows):
    for row in rows:
        if row["assistant_loss"] != "all":
            continue
        source = source_text(row)
        yield dict(id=row["id"], sourceId=row["id"], scenarioGroup=row["id"], text=source,
                   imports=native_arguments(row), synthetic=True)


def select_split(candidates, protected, multiplier):
    blocked = {key: {row[key] for row in protected} for key in IDENTITY}
    blocked_values = {value for row in protected for value in gold_values(row)}
    quotas = {label: n * multiplier for label, n in VALIDATION_QUOTAS.items()}
    chosen, picked, rejected, seen_sources = [], Counter(), Counter(), set()
    for row in sorted(candidates, key=lambda item: hashlib.sha256(f"{SEED}:{item['id']}".encode()).digest()):
        label = cohort(row)
        if picked[label] >= quotas[label]:
            continue
        values = gold_values(row)
        if any(row[key] in blocked[key] for key in IDENTITY):
            rejected["identityOrSource"] += 1
        elif (any(value in row["text"] for value in blocked_values) or
              any(value in source for value in values for source in blocked["text"])):
            rejected["credentialSubstring"] += 1
        elif row["sourceId"] not in seen_sources:
            chosen.append(row)
            picked[label] += 1
            seen_sources.add(row["sourceId"])
    if picked != quotas:
        raise ValueError(f"Synthetic replay quotas could not be met: {dict(picked)}")
    return chosen, dict(rows=len(chosen), cohorts=dict(picked), filtered=dict(rejected),
                        scenarioGroups=len({row["scenarioGroup"] for row in chosen}))


def select(pilot, supplement):
    annotations = pilot / "ranges-augmented"
    frozen = {split: list(read_rows(annotations / f"{split}.jsonl"))
              for split in ("train", "validation", "test", "challenge-test")}
    holdout = frozen["test"] + frozen["challenge-test"] + list(protected_native(supplement["test"]))
    validation, val_report = select_split(frozen["validation"], holdout, 1)
    train, train_report = select_split(frozen["train"], holdout + frozen["validation"]
                                      + list(protected_native(supplement["validation"])), 4)
    for split, chosen, other in (("train", train, "validation"), ("validation", validation, "train")):
        supplement_other = list(protected_native(supplement[other]))
        protected_values = {value for row in supplement_other for value in gold_values(row)}
        protected_text = {row["text"] for row in supplement_other}
        if any(any(value in row["text"] for value in protected_values) or
               any(value in text for value in gold_values(row) for text in protected_text) or
               row["text"] in protected_text for row in chosen):
            raise ValueError(f"Replay {split} overlaps the other supplement split")
    return {"train": train, "validation": validation}, dict(train=train_report, validation=val_report)


def compare_export(annotations, exported, original):
    changes = Counter()
    rows = []
    for annotation, row in zip(annotations, exported, strict=True):
        prior = original.get(annotation["id"])
        text = annotation["text"]
        source_kind = "user input" if annotation["source_kind"] == "user" else "tool result"
        if (prior is None or row["id"] != annotation["id"] or
                source_text(prior) != text or source_text(row) != text or
                f"The host-attributed source is {source_kind}." not in row["messages"][0]["content"].splitlines() or
                native_arguments(prior) != annotation["imports"] or native_arguments(row) != annotation["imports"] or
                row["messages"][-1].get("content") != "" or any(
                    arguments(call, text) is None for call in row["messages"][-1].get("tool_calls", []))):
            raise ValueError("Recompiled native export changed a source or extraction target")
        changes["schema"] += row["tools"] != prior["tools"]
        changes["systemPrompt"] += row["messages"][0]["content"] != prior["messages"][0]["content"]
        rows.append(dict(row, assistant_loss="all"))
    return rows, dict(changes)


def write_outputs(outputs):
    data = {path: "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                         for row in rows).encode("utf-8") for path, rows in outputs.items()}
    if any(path.exists() for path in data) or sum(map(len, data.values())) > 30_000_000:
        raise ValueError("Replay output already exists or exceeds its size limit")
    for path, content in data.items():
        with path.open("xb") as stream:
            stream.write(content)
        print(f"{path.name}: {len(outputs[path])} rows, {len(content)} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("annotate", "assemble"))
    parser.add_argument("pilot", type=Path)
    parser.add_argument("supplement", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    supplement = supplement_base(args.supplement)
    chosen, report = select(args.pilot, supplement)
    if args.stage == "annotate":
        write_outputs({args.output / "replay-annotations.jsonl": chosen["train"] + chosen["validation"]})
        return
    exported = list(read_rows(args.output / "replay-native.jsonl"))
    if len(exported) != sum(map(len, chosen.values())):
        raise ValueError("Wrong number of host replay rows")
    outputs, start = {}, 0
    tools = supplement["train"][0]["tools"]
    for split, annotations in chosen.items():
        ids = {row["id"] for row in annotations}
        original = {row["id"]: row for row in read_rows(args.pilot / "sft-augmented" / f"{split}.jsonl")
                    if row["id"] in ids}
        replay, changes = compare_export(annotations, exported[start:start + len(annotations)], original)
        combined = replay + supplement[split]
        if any(row["tools"] != tools for row in combined) or len({row["id"] for row in combined}) != len(combined):
            raise ValueError("Candidate requires one current schema and unique record IDs")
        outputs[args.output / f"{split}.jsonl"] = combined
        report[split].update(recompiledChanges=changes, combinedRows=len(combined))
        start += len(annotations)
    outputs[args.output / "replay-selection.json"] = [dict(seed=SEED, **report)]
    write_outputs(outputs)


if __name__ == "__main__":
    main()
