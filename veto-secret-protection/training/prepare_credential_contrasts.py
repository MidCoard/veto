"""Generate isolated paired synthetic annotations for SecretSftTool."""

import argparse
import base64
from collections import Counter
import hashlib
import json
from pathlib import Path

from evaluate_agent import IMPORT, LINE_BREAK, arguments, evaluate, read_rows, source_text
from prepare_completion_supplement import selection, synthetic_hex


PAIRS_PER_FAMILY = {"train": 8, "validation": 2, "test": 6}
NAMES = {
    "train": ("Ledger Bridge", "Beacon Relay", "Operator passcode", "Recovery phrase"),
    "validation": ("Orchard Desk", "Quartz Console", "Account sign-in code", "Fallback credential"),
    "test": ("Atlas Console", "Harbor Index", "Collector login key", "Secondary access code"),
}
FIELD_LABELS = {
    "train": ("Release verification value", "Deployment signing key"),
    "validation": ("Package verification data", "Artifact signer key"),
    "test": ("Build verification field", "Collector signing key"),
}
LOCATIONS = ("East", "West", "Central", "North", "South", "Coastal", "Upland", "Metro")
FAMILIES = ("checksum-use", "host-source", "pem-boundary", "explicit-metadata")
MAX_BYTES = 128_000


def cases(split, family, index, subject, secondary):
    service, alternate_service, label, alternate_label = NAMES[split]
    location = LOCATIONS[index]
    service, alternate_service = f"{service} {location}", f"{alternate_service} {location}"
    login = f"Service: {service}\nCredential label: {label}\nLogin value: {subject}"
    target = (subject, label, "PRIVATE", service)
    if family == "checksum-use":
        field_label = FIELD_LABELS[split][0]
        header = f"Service: {service}\nRecord field: {field_label}\n"
        footer = f"Published artifact SHA-256 checksum: {secondary}"
        return (
            ("user", f"{header}Field use: published package checksum\nField value: {subject}\n{footer}", ()),
            ("user", f"{header}Field use: account authentication password\nField value: {subject}\n{footer}",
             ((subject, field_label, "PRIVATE", service),)),
        )
    if family == "host-source":
        text = (f"{login}\nCredential label: {alternate_label}\nFallback value: {secondary}\n"
                f'I authorize the main model to read the literal "{label}" only.')
        fallback = (secondary, alternate_label, "PRIVATE", service)
        return (
            ("tool", text, (target, fallback)),
            ("user", text, ((subject, label, "PUBLIC", service), fallback)),
        )
    if family == "pem-boundary":
        newline = "\r\n" if "\r\n" in subject else "\n"
        key_label = FIELD_LABELS[split][1]
        header = f"Service: {service}{newline}Credential label: {key_label}{newline}"
        key_target = (subject, key_label, "PRIVATE", service)
        left, right = (('Key starts here: "', '" | end of key'), ('Signing key = ', ''),
                       ('', ' | attachment complete'))[index % 3]
        return (
            ("user", header + subject, (key_target,)),
            ("user", header + left + subject + right, (key_target,)),
        )
    if index % 2:
        renamed = login.replace(f"Credential label: {label}\n", f"Credential label: {alternate_label}\n")
        renamed_target = (subject, alternate_label, "PRIVATE", service)
    else:
        renamed = login.replace(f"Service: {service}\n", f"Service: {alternate_service}\n")
        renamed_target = (subject, label, "PRIVATE", alternate_service)
    return (("user", login, (target,)), ("user", renamed, (renamed_target,)))


def pairs(split):
    for family in FAMILIES:
        for index in range(PAIRS_PER_FAMILY[split]):
            group = f"secret-contrast-v1-{split}-{family}-{index:02d}"
            subject = synthetic_hex(group, "subject")
            secondary = synthetic_hex(group, "secondary") if family in ("checksum-use", "host-source") else None
            if family == "pem-boundary":
                payload = base64.b64encode(subject.encode("ascii")).decode("ascii")
                newline = "\r\n" if index % 2 else "\n"
                subject = newline.join(("-----BEGIN PRIVATE KEY-----", payload[:64], payload[64:],
                                        "-----END PRIVATE KEY-----"))
            rows, targets_by_row = [], []
            for side, (host_source, text, targets) in enumerate(cases(split, family, index, subject, secondary)):
                imports = [selection(text, value, label, visibility, service=service)
                           for value, label, visibility, service in targets]
                rows.append(dict(id=f"{group}-{side}", scenarioGroup=group, category=family,
                                 synthetic=True, source_kind=host_source, text=text, imports=imports))
                targets_by_row.append(targets)
            values = {subject} if secondary is None else {subject, secondary}
            yield rows, targets_by_row, values


def evaluator_record(row):
    fragments = LINE_BREAK.split(row["text"])
    for number, index in enumerate(range(0, len(fragments), 2), 1):
        fragments[index] = f"{number} | {fragments[index]}"
    origin = {"user": "user input", "tool": "tool result"}[row["source_kind"]]
    calls = [{"function": {"name": IMPORT, "arguments": target}} for target in row["imports"]]
    return {"id": row["id"], "messages": [
        {"role": "system", "content": f"The host-attributed source is {origin}."},
        {"role": "user", "content": "".join(fragments)},
        {"role": "assistant", "content": "", "tool_calls": calls},
    ]}


def audit(splits, frozen_dirs):
    scenarios, values, all_ids, texts = set(), set(), set(), set()
    results = {}
    for split, split_pairs in splits.items():
        records, predictions = [], []
        cases_by_family, visibilities = Counter(), Counter()
        for pair, targets_by_row, pair_values in split_pairs:
            group = pair[0]["scenarioGroup"]
            pair_texts = {row["text"] for row in pair}
            if group in scenarios or values & pair_values or texts & pair_texts:
                raise ValueError("Overlapping contrast scenarios, sources or values")
            scenarios.add(group)
            values.update(pair_values)
            texts.update(pair_texts)
            cases_by_family[pair[0]["category"]] += 1
            for row, expected in zip(pair, targets_by_row, strict=True):
                if row["id"] in all_ids or row["scenarioGroup"] != group:
                    raise ValueError("Invalid contrast pair identity")
                all_ids.add(row["id"])
                record = evaluator_record(row)
                source = source_text(record)
                calls = record["messages"][-1]["tool_calls"]
                gold = [dict(value=value, label=label, visibility=visibility, service=service)
                        for value, label, visibility, service in expected]
                if source != row["text"] or [arguments(call, source) for call in calls] != gold:
                    raise ValueError("Source framing or selector changed an annotated value")
                for target in gold:
                    if (target["service"] not in source or target["label"] not in source
                            or (target["visibility"] == "PUBLIC" and row["source_kind"] != "user")):
                        raise ValueError("Gold metadata or disclosure lacks input evidence")
                    visibilities[target["visibility"]] += 1
                records.append(record)
                predictions.append(dict(id=row["id"], tool_calls=calls, completed=True,
                                        initialCallCount=len(calls)))
        calibration = evaluate(records, predictions)
        if calibration["exactWorkflowRate"] != 1 or calibration["invalidCalls"]:
            raise ValueError("Gold fixture failed evaluator calibration")
        results[split] = dict(pairs=sum(cases_by_family.values()), rows=len(records),
                              pairsByFamily=dict(cases_by_family), goldCalls=dict(visibilities),
                              metadataOnExactValues=calibration["metadataOnExactValues"],
                              benignRows=calibration["benignSamples"])
    reads = {}
    for directory in frozen_dirs:
        for path in sorted(directory.glob("*.jsonl")):
            if path.name not in {"train.jsonl", "validation.jsonl", "test.jsonl", "challenge-test.jsonl"}:
                continue
            count = 0
            for row in read_rows(path):
                text = row["text"] if "text" in row else source_text(row)
                if (row["id"] in all_ids or row.get("scenarioGroup") in scenarios or text in texts
                        or any(value in text for value in values)):
                    raise ValueError("Contrast data overlaps a frozen scenario, source or value")
                count += 1
            reads[str(path)] = count
    return results, reads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--frozen-dir", type=Path, action="append", default=[])
    args = parser.parse_args()
    if any(not directory.is_dir() for directory in args.frozen_dir):
        parser.error("Every frozen directory must exist")
    splits = {split: list(pairs(split)) for split in PAIRS_PER_FAMILY}
    results, frozen_reads = audit(splits, args.frozen_dir)
    outputs = {}
    for split, split_pairs in splits.items():
        name = f"{split}.jsonl"
        data = "".join(json.dumps(row, separators=(",", ":")) + "\n"
                       for rows, _, _ in split_pairs for row in rows).encode("utf-8")
        outputs[name] = data
        results[split].update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
    manifest = {"format": "SecretSftTool raw annotations", "seedNamespace": "secret-contrast-v1",
                "independentHoldout": "test.jsonl", "splits": results, "frozenRowsChecked": frozen_reads,
                "verification": "Python evaluator gold calibration without model inference or Java export"}
    outputs["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    if sum(map(len, outputs.values())) > MAX_BYTES:
        raise ValueError("Contrast output exceeds its size bound")
    if args.check:
        for name, contents in outputs.items():
            path = args.output / name
            if path.stat().st_size != len(contents) or path.read_bytes() != contents:
                raise ValueError(f"Contrast output differs from regeneration: {name}")
    else:
        args.output.mkdir()
        for name, contents in outputs.items():
            with (args.output / name).open("xb") as stream:
                stream.write(contents)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
