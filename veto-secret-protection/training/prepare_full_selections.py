"""Convert the frozen Secret Agent train/validation splits to four-field native turns."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

# Reuse the service's renderer and sandboxed reference generation without running inference.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "veto-training" / "service"))
try:
    from eval_engine import preview
    from evaluation_plans import read_config, validate_plan
finally:
    sys.path.pop(0)


def saved_plan(path, identifier, revision):
    plans = read_config(path.absolute(), [])
    matching = [item for item in plans if item["id"] == identifier and item["revision"] == revision]
    if len(matching) != 1:
        raise ValueError("Select one existing web plan and its exact revision")
    plan = matching[0]
    validate_plan(plan)
    judge = plan["judge"]
    if judge["kind"] != "python" or not plan["renderer"]["numberLines"]:
        raise ValueError("Training needs a numbered line-selection plan")
    return plan


def convert(row, plan):
    declared = {definition["function"]["name"] for definition in row["tools"]}
    for message in row["messages"]:
        for call in message.get("tool_calls", []):
            if message["role"] != "assistant" or call["function"]["name"] not in declared:
                raise ValueError("Unexpected or undeclared annotation tool")
    rendered = preview(plan, row)
    if [message["role"] for message in rendered["messages"]] != ["system", "user"]:
        raise ValueError("Expected one extraction request without prior assistant turns")
    if "referenceCalls" not in rendered:
        raise ValueError(rendered.get("referenceError", "Expected a line-selection reference"))
    messages = rendered["messages"]
    calls = rendered["referenceCalls"]
    if calls:
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        for index, call in enumerate(calls):
            call["id"] = f"import_{index}"
            reference = uuid5(NAMESPACE_URL, f"{row['id']}:{index}")
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": plan["judge"]["receiptPrefix"] + str(reference)})
    # The supervised stop belongs to training, even when the label requires no calls.
    messages.append({"role": "assistant", "content": ""})
    return {"id": row["id"], "tools": rendered["tools"], "assistant_loss": "all", "messages": messages}


def export(source, destination, plan):
    manifest = json.loads((source / "manifest.json").read_bytes())["splits"]
    destination.mkdir(exist_ok=False)
    outputs = {"planId": plan["id"], "planRevision": plan["revision"]}
    for split in ("train", "validation"):
        incoming, outgoing = hashlib.sha256(), hashlib.sha256()
        count = total = 0
        target = destination / (split + ".jsonl")
        with (source / target.name).open("rb") as stream, target.open("xb") as writer:
            for line in stream:
                incoming.update(line)
                row = convert(json.loads(line), plan)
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
    parser.add_argument("--plans", type=Path, required=True, help="Trainer evaluation-plans.json")
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--revision", type=int, required=True)
    options = parser.parse_args()
    selected = saved_plan(options.plans, options.plan_id, options.revision)
    print(export(Path(__file__).resolve().parent / "data/secret-agent", options.destination, selected))
