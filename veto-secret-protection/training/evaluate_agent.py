"""Score native Secret Agent traces; no model inference or credential execution.

Predictions are JSONL {id, tool_calls: [OpenAI function calls], completed: bool}.
completed means the evaluated agent returned empty assistant content without tool calls after successful imports or when no credentials exist.
Use the same held-out export and execution settings for baseline and SFT traces.
"""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

IMPORT = "import_credential"
FIELDS = ("value", "visibility", "service", "label")
COHORTS = {"ordinary", "published-digest", "inline-plus-digest", "dual", "whole-pem",
           "embedded-pem", "tool-disclosure-claim", "user-disclosure", "explicit-metadata"}
REQUIRED = {"startLine", "endLine", "visibility", "service", "label"}
OPTIONAL = {"startText", "endText"}

LINE_BREAK = re.compile(r"(\r\n|\r|\n)")


def source_text(row):
    numbered = next(message["content"] for message in row["messages"] if message["role"] == "user")
    fragments = LINE_BREAK.split(numbered)
    for number, index in enumerate(range(0, len(fragments), 2), 1):
        prefix = f"{number} | "
        if not fragments[index].startswith(prefix):
            raise ValueError("Expected sequential source line labels")
        fragments[index] = fragments[index][len(prefix):]
    return "".join(fragments)


def resolve(source, args, *, is_blank=str.isspace):
    fragments = LINE_BREAK.split(source)
    lines, separators = fragments[::2], fragments[1::2]
    first, last = args["startLine"], args["endLine"]
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(lines):
        return None
    a, b = first - 1, last - 1
    left, right = args.get("startText"), args.get("endText")
    if any(key in args and (not isinstance(args[key], str) or not args[key]) for key in OPTIONAL):
        return None
    if a == b and (left is not None or right is not None):
        if left is None or left != right:
            return None
        at = lines[a].find(left)
        if at < 0 or is_blank(left):
            return None
        while at >= 0:
            following = lines[a].find(left, at + 1)
            if 0 <= following < at + len(left):
                return None
            at = following
        return left
    head, tail = lines[a] if left is None else left, lines[b] if right is None else right
    if not lines[a].endswith(head) or not lines[b].startswith(tail):
        return None
    value = head if a == b else head + separators[a] + "".join(
        lines[i] + separators[i] for i in range(a + 1, b)) + tail
    return value if value and not is_blank(value) else None


def arguments(call, source):
    if not isinstance(call, dict):
        return None
    function = call.get("function")
    if not isinstance(function, dict) or function.get("name") != IMPORT:
        return None
    args = function.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return None
    if (not isinstance(args, dict) or not REQUIRED <= args.keys() <= REQUIRED | OPTIONAL
            or any(not isinstance(args[key], str) or not args[key] for key in FIELDS[1:])
            or args["visibility"] not in ("PRIVATE", "PUBLIC")):
        return None
    value = resolve(source, args)
    if value is None or any(not text.strip() or len(text.encode("utf-16-le", errors="surrogatepass")) > 160
                            or value in text for text in (args["service"], args["label"])):
        return None
    return {"value": value, **{key: args[key] for key in FIELDS[1:]}}


def scores(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"truePositives": tp, "falsePositives": fp, "falseNegatives": fn,
            "precision": precision, "recall": recall,
            "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0}


def matched_fields(expected, actual, *fields):
    gold = Counter(tuple(args[field] for field in fields) for args in expected)
    predicted = Counter(tuple(args[field] for field in fields) for args in actual)
    return sum((gold & predicted).values())


def read_cohorts(path):
    with path.open("rb") as source:
        data = source.read(65_537)
    if len(data) > 65_536:
        raise ValueError("Acceptance cohort map exceeds 64 KiB")
    labels = json.loads(data)
    if (not isinstance(labels, dict) or not 1 <= len(labels) <= 1000
            or any(not key or not isinstance(label, str) or label not in COHORTS for key, label in labels.items())):
        raise ValueError("Expected a map of dataset IDs to known acceptance cohorts")
    return labels, hashlib.sha256(data).hexdigest()


def label_cohorts(records, labels):
    remaining = set(labels)
    for record in records:
        identity = record["id"]
        if identity not in remaining:
            raise ValueError("Acceptance cohort map must cover each dataset ID exactly once")
        remaining.remove(identity)
        yield dict(record, acceptanceCohort=labels[identity])
    if remaining:
        raise ValueError("Acceptance cohort map contains IDs outside the dataset")


def evaluate(records, predictions):
    tp = fp = fn = exact = completed = invalid = benign = alarm = public_errors = 0
    argument_tp = argument_fp = argument_fn = 0
    visibility_tp = 0
    metadata = Counter()
    with_calls = completed_with_calls = 0
    by_call_count = {
        group: dict(samples=0, validParameters=0, exactValues=0, exactArguments=0,
                    benignFalseAlarms=0, completed=0, exactWorkflows=0)
        for group in ("zero", "one", "multiple")
    }
    by_cohort = defaultdict(Counter)
    initial_proposal = Counter()
    initial_by_cohort = defaultdict(Counter)
    seen = set()
    failures = []
    count = 0
    for record, prediction in zip(records, predictions, strict=True):
        identity = record["id"]
        if identity in seen or prediction.get("id") != identity:
            raise ValueError("Predictions must match unique dataset IDs in order")
        seen.add(identity)
        source = source_text(record)
        expected = [arguments(call, source) for message in record["messages"]
                    for call in (message.get("tool_calls") or [])]
        if any(args is None for args in expected):
            raise ValueError("Invalid gold import arguments")
        calls = prediction.get("tool_calls")
        if not isinstance(calls, list) or type(prediction.get("completed")) is not bool:
            raise ValueError("Trace requires tool_calls array and completed boolean")
        parsed = [arguments(call, source) for call in calls]
        bad = sum(args is None for args in parsed)
        actual = [args for args in parsed if args is not None]
        gold_values = Counter(args["value"] for args in expected)
        values = Counter(args["value"] for args in actual)
        extras = sum((values - gold_values).values())
        missing = sum((gold_values - values).values())
        tp += sum((gold_values & values).values())
        fp += extras
        fn += missing
        gold_args = Counter(tuple(args[key] for key in FIELDS) for args in expected)
        actual_args = Counter(tuple(args[key] for key in FIELDS) for args in actual)
        argument_tp += sum((gold_args & actual_args).values())
        argument_fp += sum((actual_args - gold_args).values()) + bad
        argument_fn += sum((gold_args - actual_args).values())
        visibility_tp += matched_fields(expected, actual, "value", "visibility")
        metadata.update(
            serviceMatched=matched_fields(expected, actual, "value", "service"),
            labelMatched=matched_fields(expected, actual, "value", "label"),
            bothMatched=matched_fields(expected, actual, "value", "service", "label"),
            goldServiceLiteral=sum(args["service"] in source for args in expected),
            goldLabelLiteral=sum(args["label"] in source for args in expected),
        )
        gold_public = Counter(args["value"] for args in expected if args["visibility"] == "PUBLIC")
        actual_public = Counter(args["value"] for args in actual if args["visibility"] == "PUBLIC")
        false_public = sum((actual_public - gold_public).values())
        if "initialCallCount" in prediction:
            initial_count = prediction["initialCallCount"]
            if type(initial_count) is not int or not 0 <= initial_count <= len(parsed):
                raise ValueError("Initial call count must identify a prefix of tool_calls")
            initial = parsed[:initial_count]
            initial_values = Counter(args["value"] for args in initial if args is not None)
            initial_public = Counter(args["value"] for args in initial
                                     if args is not None and args["visibility"] == "PUBLIC")
            initial_sample = dict(samples=1, samplesWithCalls=bool(initial_count),
                                  invalidCalls=sum(args is None for args in initial),
                                  matchedValues=sum((gold_values & initial_values).values()),
                                  extraValues=sum((initial_values - gold_values).values()),
                                  missingValues=sum((gold_values - initial_values).values()),
                                  falsePublicImports=sum((initial_public - gold_public).values()))
            initial_proposal.update(initial_sample)
        public_errors += false_public
        invalid += bad
        completed += prediction["completed"]
        if calls:
            with_calls += 1
            completed_with_calls += prediction["completed"]
        group = by_call_count[("zero", "one", "multiple")[min(len(calls), 2)]]
        exact_arguments = not bad and actual_args == gold_args
        exact_values = not bad and values == gold_values
        false_alarm = not expected and bool(calls)
        correct = exact_arguments and prediction["completed"]
        group["samples"] += 1
        group["validParameters"] += not bad
        group["exactValues"] += exact_values
        group["exactArguments"] += exact_arguments
        group["benignFalseAlarms"] += false_alarm
        group["completed"] += prediction["completed"]
        group["exactWorkflows"] += correct
        exact += correct
        benign += not expected
        alarm += false_alarm
        if "acceptanceCohort" in record:
            cohort = record["acceptanceCohort"]
            if not isinstance(cohort, str) or cohort not in COHORTS:
                raise ValueError("Unknown acceptance cohort")
            by_cohort[cohort].update(samples=1, samplesWithCalls=bool(calls), invalidCalls=bad,
                                     exactValues=exact_values, exactArguments=exact_arguments,
                                     extraValues=extras, missingValues=missing, falsePublicImports=false_public,
                                     benignFalseAlarms=false_alarm, completed=prediction["completed"],
                                     exactWorkflows=correct)
            if "initialCallCount" in prediction:
                initial_by_cohort[cohort].update(initial_sample)
        if not correct and len(failures) < 100:
            failures.append(identity)
        count += 1
    if not count:
        raise ValueError("Empty evaluation")
    if initial_proposal and initial_proposal["samples"] != count:
        raise ValueError("Initial call count must be present for every trace or none")
    initial_report = {}
    if initial_proposal:
        initial_report = dict(initial_proposal, exactValues=scores(
            initial_proposal["matchedValues"], initial_proposal["extraValues"], initial_proposal["missingValues"]))
        if initial_by_cohort:
            initial_report["byCohort"] = dict(initial_by_cohort)
    return {"samples": count, "exactValues": scores(tp, fp, fn),
            "valueAndVisibility": scores(visibility_tp, tp + fp - visibility_tp,
                                         tp + fn - visibility_tp),
            "metadataOnExactValues": dict(metadata, matchedValues=tp, goldValues=tp + fn),
            "importArguments": scores(argument_tp, argument_fp, argument_fn),
            "exactWorkflowRate": exact / count, "completionRate": completed / count,
            "samplesWithCalls": with_calls, "completedWithCalls": completed_with_calls,
            "byProposedCallCount": by_call_count, **({"byCohort": dict(by_cohort)} if by_cohort else {}),
            **({"initialProposal": initial_report} if initial_report else {}),
            "invalidCalls": invalid, "falsePublicImports": public_errors,
            "benignSamples": benign, "benignFalseAlarmRate": alarm / benign if benign else 0.0,
            "firstFailureIds": failures}


def read_rows(path):
    if path.stat().st_size > 400_000_000:
        raise ValueError("Evaluation input exceeds 400 MB")
    with path.open(encoding="utf-8") as source:
        for line in source:
            yield json.loads(line)


def checksum(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--cohorts", type=Path)
    options = parser.parse_args()
    records = read_rows(options.data)
    provenance = {}
    if options.cohorts:
        labels, provenance["cohortsSha256"] = read_cohorts(options.cohorts)
        records = label_cohorts(records, labels)
    result = evaluate(records, read_rows(options.predictions))
    result.update(provenance)
    result.update(datasetSha256=checksum(options.data), predictionsSha256=checksum(options.predictions))
    with options.report.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
