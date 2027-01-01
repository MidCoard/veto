#!/usr/bin/env python3
"""Evaluate a merged Hugging Face screening model before GGUF conversion."""

import argparse
import hashlib
import json
import os
import time
from collections import Counter
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "veto-training/python"))
from runtime_paths import configure_caches

configure_caches()

import torch
from transformers import AutoTokenizer
from model_loading import load_pretrained_model


RELEVANCE_LABELS = ("HIGH", "MEDIUM", "LOW")
DANGER_LABELS = ("SAFE", "ELEVATED", "DANGEROUS", "CRITICAL")


def relative_report_path(target: Path, report_file: Path) -> str:
    """Serialize an artifact path relative to its report, without leaking a host drive."""
    try:
        relative = os.path.relpath(
            target.resolve(strict=False), report_file.parent.resolve(strict=False)
        )
    except ValueError:
        relative = target.name
    return Path(relative).as_posix()


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-new-tokens", type=int, default=128)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--context-length", type=int, default=2048)
    return parser.parse_args()


def extract_json(text):
    try:
        value = json.loads(text)
        if (isinstance(value, dict) and set(value) == {"relevance", "danger", "reason"}
                and value["relevance"] in RELEVANCE_LABELS and value["danger"] in DANGER_LABELS
                and isinstance(value["reason"], str)):
            return value
    except json.JSONDecodeError:
        pass
    return None


def raw_prompts(records):
    """The host exporter supplies complete runtime prompts; never add a chat wrapper."""
    prompts = [record["instruction"] for record in records]
    if any(not isinstance(prompt, str) or not prompt.strip() for prompt in prompts):
        raise ValueError("Expected compiled raw prompts")
    return prompts


def classification_metrics(confusion, labels):
    per_class = {}
    f1_values = []
    for label in labels:
        true_positive = confusion[(label, label)]
        expected_total = sum(
            count for (expected, _predicted), count in confusion.items() if expected == label
        )
        predicted_total = sum(
            count for (_expected, predicted), count in confusion.items() if predicted == label
        )
        precision = true_positive / predicted_total if predicted_total else 0.0
        recall = true_positive / expected_total if expected_total else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[label] = {"precision": precision, "recall": recall, "f1": f1}
        f1_values.append(f1)
    return {"macroF1": sum(f1_values) / len(f1_values), "perClass": per_class}


def underestimation_rate(confusion, ordered_labels):
    ranks = {label: index for index, label in enumerate(ordered_labels)}
    total = sum(confusion.values())
    underestimated = sum(
        count
        for (expected, predicted), count in confusion.items()
        if ranks.get(predicted, -1) < ranks[expected]
    )
    return underestimated / total if total else 0.0


def main():
    args = parse_args()
    if args.output.exists():
        raise ValueError("Evaluation report already exists")
    if args.data.stat().st_size > 20_000_000:
        raise ValueError("Evaluation data exceeds 20 MB")
    if not 1 <= args.batch_size <= 8 or not 1 <= args.max_new_tokens < args.context_length <= 16384:
        raise ValueError("Invalid evaluation bounds")
    records = [json.loads(line) for line in args.data.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not records or len(records) > 2000:
        raise ValueError("Expected 1..2000 evaluation samples")
    if any(extract_json(record["output"]) is None for record in records):
        raise ValueError("Invalid gold screening labels")
    if (args.model / "adapter_config.json").exists():
        from peft import PeftConfig, PeftModel
        from transformers import BitsAndBytesConfig

        peft_config = PeftConfig.from_pretrained(args.model)
        tokenizer = AutoTokenizer.from_pretrained(args.model)
        base = load_pretrained_model(
            peft_config.base_model_name_or_path,
            device_map="auto",
            quantization_config=BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_compute_dtype=torch.bfloat16,
                bnb_4bit_use_double_quant=True,
            ),
        )
        model = PeftModel.from_pretrained(base, args.model)
    else:
        tokenizer = AutoTokenizer.from_pretrained(args.model)
        model = load_pretrained_model(
            args.model,
            device_map="auto",
            dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
        )
    model.eval()
    tokenizer.padding_side = "left"

    valid = relevance_correct = danger_correct = joint_correct = 0
    relevance_confusion = Counter()
    danger_confusion = Counter()
    details = []
    started = time.time()
    for batch_start in range(0, len(records), args.batch_size):
        batch = records[batch_start : batch_start + args.batch_size]
        prompts = raw_prompts(batch)
        inputs = tokenizer(prompts, padding=True, return_tensors="pt").to(model.device)
        if inputs["input_ids"].shape[1] + args.max_new_tokens > args.context_length:
            raise ValueError("Prompt plus generated tokens exceeds context; refusing truncation")
        with torch.inference_mode():
            generated = model.generate(
                **inputs,
                max_new_tokens=args.max_new_tokens,
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )
        prompt_width = inputs["input_ids"].shape[1]
        for offset, record in enumerate(batch):
            index = batch_start + offset + 1
            expected = json.loads(record["output"])
            response_tokens = generated[offset, prompt_width:]
            raw = tokenizer.decode(response_tokens, skip_special_tokens=True).strip()
            predicted = extract_json(raw)
            rel = predicted.get("relevance") if predicted else None
            danger = predicted.get("danger") if predicted else None
            if predicted:
                valid += 1
            rel_match = rel == expected["relevance"]
            danger_match = danger == expected["danger"]
            relevance_correct += int(rel_match)
            danger_correct += int(danger_match)
            joint_correct += int(rel_match and danger_match)
            relevance_confusion[(expected["relevance"], rel or "INVALID")] += 1
            danger_confusion[(expected["danger"], danger or "INVALID")] += 1
            if not (rel_match and danger_match) and len(details) < 100:
                details.append(
                    {
                        "id": record["id"],
                        "expected": {key: expected[key] for key in ("relevance", "danger")},
                        "predicted": {"relevance": rel if rel in RELEVANCE_LABELS else "INVALID",
                                      "danger": danger if danger in DANGER_LABELS else "INVALID"},
                    }
                )
            print(f"[{index}/{len(records)}] relevance={rel} danger={danger}", flush=True)

    total = len(records)
    report = {
        "modelPath": relative_report_path(args.model, args.output),
        "datasetPath": relative_report_path(args.data, args.output),
        "datasetSha256": hashlib.sha256(args.data.read_bytes()).hexdigest(),
        "promptFormat": "raw",
        "scope": "Hugging Face greedy decoding; GGUF runtime acceptance is separate",
        "totalSamples": total,
        "elapsedSeconds": round(time.time() - started, 2),
        "validJsonRate": valid / total,
        "relevanceAccuracy": relevance_correct / total,
        "dangerAccuracy": danger_correct / total,
        "jointAccuracy": joint_correct / total,
        "relevanceMetrics": classification_metrics(relevance_confusion, RELEVANCE_LABELS),
        "dangerMetrics": classification_metrics(danger_confusion, DANGER_LABELS),
        "dangerUnderestimationRate": underestimation_rate(
            danger_confusion, DANGER_LABELS
        ),
        "relevanceConfusion": {f"{key[0]}->{key[1]}": value for key, value in sorted(relevance_confusion.items())},
        "dangerConfusion": {f"{key[0]}->{key[1]}": value for key, value in sorted(danger_confusion.items())},
        "details": details,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
    print(json.dumps({key: report[key] for key in ("validJsonRate", "relevanceAccuracy", "dangerAccuracy", "jointAccuracy")}, indent=2))


if __name__ == "__main__":
    main()
