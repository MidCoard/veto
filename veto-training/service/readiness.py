"""Bounded, CPU-only recipe checks. Does not load or train models."""
import hashlib
import json
import os
import re
import time
from pathlib import Path
from profiles import DEFAULTS, validate
from assets import record_count


def architecture_issue(root, values, env, factory):
    identifier = []

    def observe(line):
        match = re.fullmatch(r"architecture ([\w.-]{1,80}) ([\w.+-]{1,48})", line.strip())
        if match and not identifier:
            identifier.append(match.groups())

    command = [str(root / values["python"]), "-B", str(root / "veto-training/python/check_architecture.py"),
               str(root / values["base.model"])]
    env.update(CUDA_VISIBLE_DEVICES="-1", HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    # A cold Transformers import can exceed one minute on an idle-priority CPU.
    # Leave time for the other checks inside the browser's 180-second request.
    deadline = time.monotonic() + 120
    child = factory(command, root, env, Path(os.devnull), backend=True,
                    memory_limit=2_147_483_648, on_line=observe)
    try:
        while (code := child.poll()) is None:
            if time.monotonic() >= deadline:
                return "模型架构检查超时，请检查训练环境后重试。"
            time.sleep(.05)
    finally:
        child.close()
    if code == 0:
        return None
    if code == 3 and identifier:
        kind, version = identifier[0]
        return f"Transformers {version} 无法加载 {kind} 架构的配置。请检查模型配置或切换到支持该架构的训练环境。"
    return "无法验证模型架构。请检查训练 Python、Transformers 和本地模型配置。"


def check(root, config, values, template):
    issues, counts = [], {}
    try:
        _, settings = validate(root, "check", {k: values.get(k, v) for k, v in DEFAULTS.items()})
    except ValueError as error:
        return {"ready": False, "issues": [str(error)], "counts": counts}
    counts = {key: record_count(Path(settings[key])) for key in ("training.data", "validation.data")}
    model = Path(settings["base.model"])
    if not (model / "tokenizer.json").is_file():
        issues.append("模型缺少 tokenizer.json。")
    safetensors = ("model.safetensors", "model.safetensors.index.json")
    pytorch = ("pytorch_model.bin", "pytorch_model.bin.index.json")
    if not any((model / name).is_file() for name in safetensors + (() if os.name == "nt" else pytorch)):
        issues.append("模型目录缺少可用的权重文件。Windows 训练需要 Safetensors 权重。"
                      if os.name == "nt" else "模型目录缺少权重文件。")
    for key, label in (("java", "Java"), ("trainingJar", "训练程序")):
        if not (root / config[key]).is_file():
            issues.append(label + "路径不可用。")
    if not (root / values.get("python", "")).is_file():
        issues.append("训练 Python 路径不可用。")
    converter = root / values.get("llama.cpp", "")
    if not (converter / "convert_hf_to_gguf.py").is_file():
        issues.append("GGUF 转换程序不可用。")
    import shutil
    candidates = [converter / name for name in ("llama-quantize.exe", "llama-quantize", "build/bin/Release/llama-quantize.exe", "build/bin/llama-quantize.exe", "build/bin/llama-quantize")]
    if not any(p.is_file() for p in candidates) and not shutil.which("llama-quantize", path=config.get("environment", {}).get("PATH")):
        issues.append("GGUF 量化程序不可用。")
    if "preflight.output.fields" in template or "preflight.group.field" in template:
        check_labels(settings, template, counts, issues)
    return {"ready": not issues, "issues": issues, "counts": counts}


def check_labels(settings, template, counts, issues):
    """Apply only the output constraints declared by the selected host template."""
    group = template.get("preflight.group.field")
    try:
        fields = json.loads(template["preflight.output.fields"])
        if (not isinstance(fields, dict) or not fields or group == ""
                or any(not key or not isinstance(choices, list) or any(not isinstance(v, str) for v in choices)
                       for key, choices in fields.items())):
            raise ValueError()
    except (KeyError, ValueError, RecursionError):
        issues.append("训练模板的输出字段约束无效。")
        return
    if settings["prompt.format"] not in ("raw", "instruction"):
        issues.append("此模板要求指令与回答格式。")
        return
    training_inputs, training_groups = set(), set()
    overlap = False
    for key, label in (("training.data", "训练集"), ("validation.data", "验证集")):
        path = Path(settings[key])
        count = 0
        try:
            if path.stat().st_size > 20_000_000:
                issues.append(label + "超过 20 MB 的检查上限。")
                continue
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    count += 1
                    record = json.loads(line)
                    text = record["instruction"]
                    target = json.loads(record["output"])
                    if (not isinstance(text, str) or not text.strip() or not isinstance(target, dict)
                            or any(not isinstance(target.get(name), str) or choices and target[name] not in choices
                                   for name, choices in fields.items())):
                        raise ValueError()
                    identity = hashlib.sha256(text.strip().encode()).digest()
                    group_id = record.get(group) if group else None
                    if key == "training.data":
                        training_inputs.add(identity)
                        if group_id is not None:
                            training_groups.add(group_id)
                    elif identity in training_inputs or group_id in training_groups:
                        overlap = True
            if not count:
                raise ValueError()
            counts[key] = count
        except OSError:
            issues.append(label + "无法读取，请检查文件路径和权限。")
        except (ValueError, KeyError, TypeError, RecursionError):
            issues.append(f"{label}第 {count} 条记录或标注无效，请核对模板要求。")
    if overlap:
        issues.append("训练集与验证集存在重复输入或分组。")
