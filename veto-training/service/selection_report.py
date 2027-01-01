"""Validate aggregate results separately from authorized row evidence."""
from collections import Counter
import hashlib
import json
from multiprocessing.shared_memory import SharedMemory
import re

import eval_engine
import python_judge
from frozen_evaluations import import_counts
from evaluation_plans import catalog, reference_row, validate_plan


REPORT_DIR = "work/training-evaluations"
MAX_SCORES_BYTES = 16_000_000
MAX_DETAILS_BYTES = 64_000_000
MAX_REPORT_BYTES = MAX_SCORES_BYTES + MAX_DETAILS_BYTES
COUNTS = ("expected", "calls", "hit", "extra", "duplicate", "invalid", "rangeErrors", "checkErrors")


def digest(value):
    return hashlib.sha256(value).hexdigest()


class TemporaryDetails:
    """Transfer a single run's private JSON rows without a file or logged subprocess output."""

    def __init__(self, name=None):
        self.owner = name is None
        self.memory = SharedMemory(name=name, create=self.owner, size=MAX_DETAILS_BYTES if self.owner else 0)
        self.position = 0

    def append(self, data):
        start = self.position
        end = start + 4 + len(data)
        if end > MAX_DETAILS_BYTES:
            raise ValueError("Review data too large")
        self.memory.buf[start:start + 4] = len(data).to_bytes(4, "little")
        self.memory.buf[start + 4:end] = data
        self.position = end

    def collect(self, report):
        records = []
        start = 0
        for row in report["cases"]:
            length = int.from_bytes(self.memory.buf[start:start + 4], "little")
            end = start + 4 + length
            if not length or end > MAX_DETAILS_BYTES:
                raise ValueError("Missing temporary row")
            data = bytes(self.memory.buf[start + 4:end])
            observation(dict(row, observation=json.loads(data)), report["plan"]["judge"])
            records.append(data)
            start = end
        return records

    def close(self):
        try:
            self.memory.close()
        finally:
            if self.owner:
                self.memory.unlink()


def validate_messages(messages):
    if not isinstance(messages, list) or any(
            not isinstance(item, dict) or item.get("role") not in ("system", "user", "assistant", "tool")
            or item.get("content") is not None and not isinstance(item["content"], str) for item in messages):
        raise ValueError("Invalid model input")


def observation(row, judge):
    archived = judge is None
    kind = "archive" if archived else judge["kind"]
    python = kind == "python" and "pythonMatched" in row
    separate = python and "items" in row["observation"]
    actual = row["observation"]
    turns, truncated = actual["turns"], actual["truncated"]
    if (type(truncated) is not bool or not isinstance(turns, list) or len(turns) > 6
            or (not turns and not truncated)):
        raise ValueError("Invalid observations")
    approved_turns = []
    counts = Counter()
    for turn in turns:
        calls = turn["calls"]
        if not isinstance(calls, list):
            raise ValueError("Invalid observed calls")
        approved_calls = []
        for call in calls:
            fields = {key: observed_text(call[key]) for key in ("name", "arguments", "value")}
            error = call["error"]
            outcome = call["outcome"]
            if (error not in (None, "schema", "range", "invalid")
                    or (archived and (error is None) != (fields["value"] is not None))
                    or (separate and outcome is not None)
                    or (not separate and (outcome not in ("hit", "extra", "duplicate", "invalid")
                                          or (error is not None) != (outcome == "invalid")))):
                raise ValueError("Invalid selection result")
            approved_calls.append(dict(fields, error=error, outcome=outcome))
            if python and "targetIndex" in call:
                approved_calls[-1]["targetIndex"] = call["targetIndex"]
            counts[outcome] += 1
            if error == "range":
                counts["rangeErrors"] += 1
            if error == "invalid":
                counts["checkErrors"] += 1
        checked = dict(finishReason=observed_text(turn["finishReason"]),
                       content=observed_text(turn["content"]), calls=approved_calls)
        if not archived:
            reply, additions = turn["response"], turn["additions"]
            if (not isinstance(reply, dict) or not isinstance(additions, list)
                    or checked["content"] != reply.get("content")
                    or (not approved_turns and additions)):
                raise ValueError("Invalid model turn")
            validate_messages(additions)
            checked.update(response=reply, additions=additions)
        approved_turns.append(checked)
    result = {"turns": approved_turns, "truncated": truncated}
    if not archived:
        messages, tools, expected = actual["messages"], actual["tools"], actual["expectedValues"]
        validate_messages(messages)
        eval_engine.validate_tool_definitions(tools)
        if (truncated or not messages or not isinstance(actual["source"], str)
                or not isinstance(expected, list) or len(expected) != row["expected"]
                or any(not isinstance(item, str) for item in expected)):
            raise ValueError("Incomplete review details")
        if python:
            if not isinstance(actual.get("reason"), str) or len(actual["reason"]) > 500:
                raise ValueError("Invalid judge reason")
            result["reason"] = actual["reason"]
            result.update(python_judge.check_reference(actual))
            if separate:
                items = actual["items"]
                result["items"] = items
            else:
                items = [{k: v for k, v in call.items() if k not in ("name", "arguments")}
                         for turn in approved_turns for call in turn["calls"]]
            python_judge.validate_items(items, len(expected))
            counts = Counter(item["outcome"] for item in items)
            counts["rangeErrors"] = sum(item["error"] == "range" for item in items)
            counts["checkErrors"] = sum(item["error"] == "invalid" for item in items)
        if "targetMessages" in actual:
            targets = actual["targetMessages"]
            validate_messages(targets)
            if not targets or targets[-1]["role"] != "assistant" or any(
                    message["role"] not in ("assistant", "tool") for message in targets):
                raise ValueError("Invalid reference messages")
            result["targetMessages"] = targets
        options = actual["requestOptions"]
        if not isinstance(options, dict) or "messages" in options or "tools" in options:
            raise ValueError("Invalid request options")
        result.update(messages=messages, tools=tools, source=actual["source"], expectedValues=expected,
                      requestOptions=options)
    if (kind in ("calls", "archive", "python") and any(counts[key] > row[key] or (not truncated and counts[key] != row[key])
            for key in ("hit", "extra", "duplicate", "invalid", "rangeErrors", "checkErrors"))
            or archived and len(json.dumps(result, separators=(",", ":"))) > 12_000):
        raise ValueError("Invalid observation size or count")
    return result


def observed_text(value):
    if value is not None:
        if not isinstance(value, str):
            raise ValueError("Invalid observed text")
        value.encode("utf-8")
    return value


def archive_path(root):
    filename = catalog(root).get("archive", {}).get("file", "")
    if re.fullmatch(r"[\w.-]+\.json", filename):
        return root / REPORT_DIR / filename
    return None


def archive_data(root):
    config = catalog(root)
    return next((d for d in config["datasets"] if d["id"] == config.get("archive", {}).get("dataset")), {})


def report_paths(root):
    directory = root / REPORT_DIR
    if directory.resolve() != directory:
        raise ValueError("评测报告目录不可用。")
    previous = archive_path(root)
    for path in directory.glob("evaluation-*.json"):
        if re.fullmatch("evaluation-[a-f0-9]{64}[.]json", path.name) and path != previous:
            yield path
    if previous and previous.is_file():
        yield previous


JSON_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]]')
JSON_ARRAY = re.compile(r"\s*:\s*\[")


def evidence_spans(data):
    """Find byte ranges for individual case objects in the validated JSON document."""
    encoding = json.detect_encoding(data)
    text = data.decode(encoding)
    codec = encoding
    offset = 0
    if encoding == "utf-8-sig":
        codec, offset = "utf-8", 3
    elif encoding in ("utf-16", "utf-32"):
        codec = encoding + ("-le" if data[0] == 255 else "-be")
        offset = 2 if encoding == "utf-16" else 4
    depth = 0
    cases = False
    position = 0
    start = 0
    prefix = offset
    spans = []
    for token in JSON_TOKENS.finditer(text):
        symbol = token.group()
        if (depth == 1 and symbol.startswith('"') and JSON_ARRAY.match(text, token.end())
                and json.loads(symbol) == "cases"):
            cases = True
            spans.clear()
            position, offset = 0, prefix
        if cases and depth == 2 and symbol == "{":
            start = token.start()
        if cases and depth == 3 and symbol == "}":
            offset += len(text[position:start].encode(codec))
            position = token.end()
            size = len(text[start:position].encode(codec))
            part = data[offset:offset + size]
            spans.append((offset, size, digest(part)))
            offset += size
        if symbol in ("{", "["):
            depth += 1
        elif symbol in ("}", "]"):
            depth -= 1
            if cases and depth == 1:
                cases = False
    return spans


def selection_report(root, *, path=None, validate_observations=False, report_id=None, spans=None):
    """Verify a report and return counts, metadata and optional evidence offsets."""
    try:
        if report_id is not None:
            if not isinstance(report_id, str) or not re.fullmatch("[a-f0-9]{64}", report_id):
                return {"status": "invalid"}
            path = root / REPORT_DIR / f"evaluation-{report_id}.json"
            if not path.exists():
                path = archive_path(root)
        elif path is None:
            previous = archive_path(root)
            path = max(report_paths(root), key=lambda item: (item != previous,
                       item.stat(follow_symlinks=False).st_mtime_ns, item.name), default=None)
        if path is None:
            return {"status": "missing"}
        if path.resolve() != path or path.is_symlink():
            return {"status": "invalid"}
        with path.open("rb") as stream:
            data = stream.read(MAX_REPORT_BYTES + 1)
        if len(data) > MAX_REPORT_BYTES:
            return {"status": "invalid"}
        report = json.loads(data)
        identity = digest(data)
        if (report_id is not None and identity != report_id) or (
                path.name.startswith("evaluation-") and path.name != f"evaluation-{identity}.json"):
            return {"status": "invalid"}
        if (not isinstance(report, dict)
                or any(not re.fullmatch("[0-9a-f]{64}", report[key]) for key in ("modelSha256", "datasetSha256"))
                or not isinstance(report["cases"], list) or type(report["rows"]) is not int
                or not 0 < report["rows"] == len(report["cases"])):
            return {"status": "invalid"}
        kind = "archive"
        metadata = {}
        if report["judge"] in ("evaluation-v2", "evaluation-v3", "evaluation-v4"):
            historical = report["judge"] != "evaluation-v4" and report["plan"]["judge"]["kind"] in ("span", "custom")
            plan = report["plan"]
            if historical:
                # Never run or attribute a replacement script to a pre-Python report.
                plan = dict(plan, judge=dict(kind="calls", trim=False, ignoreCase=False, ordered=False,
                            requireCompletion=plan["judge"]["requireCompletion"],
                            receiptPrefix=plan["judge"]["receiptPrefix"]))
                if report["judge"] == "evaluation-v2":
                    old = plan["renderer"]
                    if old["fieldHints"] is not False:
                        raise ValueError("Unsupported recorded renderer")
                    renderer = {key: old[key] for key in ("system", "template", "numberLines")}
                    plan = dict(plan, renderer=dict(renderer, rules=catalog(root)["archive"]["rendererRules"]))
            validate_plan(plan)
            capture = plan["saveDetails"]
            if (not re.fullmatch(r"[^:/\\\x00-\x1f]{1,245}\.gguf", report["model"], re.I)
                    or not re.fullmatch("[a-f0-9]{32}", report["runId"])
                    or not plan["id"] or plan["revision"] < 1):
                return {"status": "invalid"}
            kind = plan["judge"]["kind"]
            metadata = dict(plan=plan, evidence=capture)
            if historical:
                metadata["historicalJudge"] = report["plan"]["judge"]
        else:
            if isinstance(report.get("renderer"), str):
                metadata["renderer"] = report["renderer"]
            capture = "evidenceVersion" in report
            if (path != archive_path(root) or report["judge"] != catalog(root)["archive"]["judge"]
                    or not re.fullmatch(r"[\w.+-]{1,160}\.gguf", report["model"], re.ASCII)
                    or capture and (type(report["evidenceVersion"]) is not int or report["evidenceVersion"] != 1
                                    or report["datasetSha256"] != archive_data(root).get("sha256"))):
                return {"status": "invalid"}
        cases = []
        for row in report["cases"]:
            if report["judge"] not in ("evaluation-v3", "evaluation-v4"):
                import_counts(row)
            counts = {key: row[key] for key in COUNTS}
            if (not all(type(n) is int and 0 <= n <= 1_000_000 for n in counts.values())
                    or not counts["hit"] <= counts["expected"]
                    or counts["rangeErrors"] + counts["checkErrors"] > counts["invalid"]
                    or counts["calls"] != sum(counts[key] for key in ("hit", "extra", "duplicate", "invalid"))
                    or (counts["duplicate"] and not (counts["hit"] or counts["extra"]))
                    or type(row["completed"]) is not bool or ("plan" not in metadata and row["completed"] and counts["invalid"])
                    or (kind not in ("calls", "archive", "python") and (counts["calls"] != 1 or counts["expected"] != 1))
                    or ("observation" in row) != capture):
                return {"status": "invalid"}
            if kind == "python":
                if (type(row.get("pythonMatched")) is not bool or type(row.get("compared")) is not bool
                        or not row["compared"] and (counts["calls"] or counts["expected"])):
                    raise ValueError("Invalid Python verdict")
                counts.update(pythonMatched=row["pythonMatched"], compared=row["compared"])
            cases.append(dict(counts, completed=row["completed"]))
            if capture and validate_observations:
                observation(row, plan["judge"] if "plan" in metadata else None)
        if capture and spans is not None:
            spans.extend(evidence_spans(data))
            if len(spans) != len(cases):
                return {"status": "invalid"}
        return {"status": "completed", "judge": report["judge"], "model": report["model"],
                "modelSha256": report["modelSha256"], "datasetSha256": report["datasetSha256"],
                "reportId": identity, "cases": cases, **metadata}
    except FileNotFoundError:
        return {"status": "missing"}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
        return {"status": "invalid"}


def verified_targets(root, report, row_number, observation):
    """Recover missing reference messages only from an identical registered evaluation input."""
    try:
        plan = report["plan"]
        row = reference_row(root, plan, report["datasetSha256"], row_number)
        fields = ["source", "messages", "tools"]
        if "historicalJudge" in report or plan["judge"]["kind"] == "python":
            prepared = eval_engine.render_input(plan, row)
        else:
            prepared, _ = eval_engine.prepare(plan, row)
            fields.append("expectedValues")
        if all(prepared[key] == observation[key] for key in fields):
            return prepared["targetMessages"]
    except (IndexError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        return None
    return None


def archived_input(root, report, row_number):
    """Reconstruct only when the registered renderer and reference input still match the archive."""
    unavailable = dict(source=None, expectedValues=None, targetMessages=None, messages=None, tools=None, reconstructed=False)
    known = unavailable
    try:
        spec = archive_data(root)
        if report["datasetSha256"] != spec.get("sha256") or spec["rows"] != report["rows"]:
            return unavailable
        source_id = dict(dataset=spec["id"], datasetRevision=spec["revision"], split=spec["split"])
        row = reference_row(root, source_id, report["datasetSha256"], row_number)
        # The old format has counts, not a projection of the original targets.
        source, _, targets = eval_engine.source_and_target(row)
        known = dict(unavailable, source=source, targetMessages=targets)
        config = catalog(root)
        archive = config["archive"]
        if not archive.get("renderer") or report.get("renderer") != archive["renderer"]:
            return known
        renderer, tools = (archive["input"][key] for key in ("renderer", "tools"))
        settings = json.dumps([renderer, tools], ensure_ascii=False,
                              sort_keys=True, separators=(",", ":")).encode()
        if digest(settings) != archive.get("inputSha256"):
            return known
        prepared = eval_engine.render_request(renderer, tools, row)
        return dict(known, messages=prepared["messages"], tools=prepared["tools"], reconstructed=True)
    except (IndexError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        return known
