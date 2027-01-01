"""Render and score one managed evaluation sample with explicit inference and judge boundaries."""

from collections import Counter
from copy import deepcopy
from decimal import Decimal
import json
import re
from uuid import NAMESPACE_URL, uuid5

import input_rendering
import python_judge


TEXT_JUDGES = ("exact", "contains", "json")
FUNCTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_TURNS = 6
SECTION_KEYS = {
    "renderer": {"system", "template", "numberLines", "rules"},
    "tools": {"mode", "definitions"},
    "judge": {"kind", "trim", "ignoreCase", "ordered", "requireCompletion",
              "receiptPrefix"},
}


def unique_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("JSON 字段重复。")
    return values


def reject_constant(_):
    raise ValueError("JSON 数值无效。")


def parse_json(text, **number_handlers):
    return json.loads(text, object_pairs_hook=unique_fields, parse_constant=reject_constant, **number_handlers)


def json_key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def json_answer(text):
    return parse_json(text, parse_int=Decimal, parse_float=Decimal)


def equal_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(equal_json(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(equal_json(value, right[key]) for key, value in left.items())
    return left == right


def validate_tool_definitions(definitions):
    if not isinstance(definitions, list) or len(definitions) > 64:
        raise ValueError("工具定义必须是数组，且最多 64 项。")
    names = set()
    for definition in definitions:
        function = definition.get("function") if isinstance(definition, dict) else None
        if (not isinstance(function, dict) or definition.get("type") != "function"
                or not isinstance(function.get("name"), str) or not FUNCTION_NAME.fullmatch(function["name"])
                or not isinstance(function.get("description", ""), str)
                or not isinstance(function.get("parameters", {}), dict)
                or ("strict" in function and type(function["strict"]) is not bool)):
            raise ValueError("需要有效的原生函数定义。")
        if function["name"] in names:
            raise ValueError("工具名称不能重复。")
        names.add(function["name"])
    return names


def validate(plan):
    """Validate the editable rendering, tool and judge sections."""
    if not isinstance(plan, dict) or not isinstance(plan.get("judge"), dict):
        raise ValueError("请提供判题规则。")
    fields = SECTION_KEYS
    if plan["judge"].get("kind") == "python":
        fields = dict(fields, judge={"kind", "source", "apiVersion", "runtime", "receiptPrefix"})
    if any(not isinstance(plan.get(key), dict) or plan[key].keys() != keys for key, keys in fields.items()):
        raise ValueError("评测计划的输入、工具或判题字段无效。")
    renderer, tools, judge = (plan[key] for key in ("renderer", "tools", "judge"))
    input_rendering.validate(renderer)

    mode, definitions = tools.get("mode"), tools.get("definitions")
    if mode not in ("none", "dataset", "custom") or (mode != "custom" and definitions != []):
        raise ValueError("请选择工具来源，只能在自定义模式设置工具定义。")
    names = validate_tool_definitions(definitions)
    if mode == "custom" and not names:
        raise ValueError("请至少定义一个自定义工具。")
    if mode == "custom" and any(
            item.keys() != {"type", "function"}
            or not {"name", "parameters"} <= item["function"].keys() <= {"name", "description", "parameters", "strict"}
            for item in definitions):
        raise ValueError("自定义工具需要名称和参数结构，可选填描述和 strict。")

    kind = judge.get("kind")
    if kind == "python":
        python_judge.validate(judge)
        return
    if (kind not in (*TEXT_JUDGES, "calls")
            or any(type(judge.get(key)) is not bool for key in
                   ("trim", "ignoreCase", "ordered", "requireCompletion"))
            or not isinstance(judge.get("receiptPrefix"), str)):
        raise ValueError("请选择有效的判题规则。")
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", judge["receiptPrefix"]):
        raise ValueError("模拟回执前缀只能包含英文字母、数字、下划线和连字符。")
    if kind == "calls" and mode == "none":
        raise ValueError("此判题方式需要原生工具定义。")


def input_history(messages):
    history = []
    for message in messages:
        role, content = message["role"], message.get("content")
        if content is not None and not isinstance(content, str):
            raise ValueError("对话消息内容必须是文本。")
        if role == "system" and content is None:
            continue
        item = {"role": role, "content": content}
        if role == "assistant" and "tool_calls" in message:
            calls = message["tool_calls"]
            if not isinstance(calls, list):
                raise ValueError("历史工具调用必须是数组。")
            item["tool_calls"] = []
            for call in calls:
                name, args = read_call(call, allow_missing=True)
                if args is None or not isinstance(call.get("id"), str) or not call["id"]:
                    raise ValueError("历史工具调用需要标识、函数名称和 JSON 参数。")
                item["tool_calls"].append(
                    {"id": call["id"], "type": "function",
                     "function": {"name": name, "arguments": json_key(args)}})
        if role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                raise ValueError("历史工具消息缺少调用标识。")
            item["tool_call_id"] = call_id
        history.append(item)
    return history


def source_and_target(row):
    if "messages" not in row:
        instruction, extra, output = row.get("instruction"), row.get("input", ""), row.get("output")
        if not all(isinstance(value, str) for value in (instruction, extra, output)):
            raise ValueError("样本的 instruction、input 和 output 必须是文本。")
        source = instruction + "\n\n" + extra if extra else instruction
        return source, [], [{"role": "assistant", "content": output}]

    messages = row["messages"]
    if not isinstance(messages, list) or not messages or any(
            not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant", "tool")
            for message in messages):
        raise ValueError("样本消息角色无效。")
    users = [i for i, message in enumerate(messages) if message["role"] == "user"]
    if not users or messages[-1]["role"] != "assistant":
        raise ValueError("对话样本需要用户输入和末尾的标注回复。")
    index = users[-1]
    source = messages[index].get("content")
    if not isinstance(source, str) or any(message["role"] == "system" for message in messages[1:]):
        raise ValueError("对话样本需要文本输入，系统消息只能在开头。")
    return source, input_history(messages[:index]), messages[index + 1:]


def read_call(call, *, allow_missing=False):
    function = call.get("function") if isinstance(call, dict) else None
    if not isinstance(function, dict) or call.get("type", "function") != "function":
        return None, None
    name = function.get("name")
    arguments = function.get("arguments", {} if allow_missing else None)
    if not isinstance(name, str) or not FUNCTION_NAME.fullmatch(name):
        return None, None
    try:
        if isinstance(arguments, str):
            arguments = parse_json(arguments)
        if isinstance(arguments, dict):
            json_key(arguments)
            return name, arguments
    except (ValueError, TypeError, RecursionError):
        pass
    return name, None


def can_export_text(value):
    if not isinstance(value, str):
        return None
    value.encode("utf-8")
    return value


def comparison_key(value, judge):
    if judge["trim"]:
        value = value.strip()
    return value.casefold() if judge["ignoreCase"] else value


def expected_answers(kind, targets):
    if kind == "python":
        return [], None
    if kind in TEXT_JUDGES:
        if any(message["role"] == "tool" or message.get("tool_calls") for message in targets):
            raise ValueError("文本或 JSON 判题需要标注回复，不能使用工具调用标注。")
        answer = targets[-1].get("content")
        if not isinstance(answer, str):
            raise ValueError("此判题方式需要文本格式的标注回复。")
        if kind == "json":
            try:
                return [answer], json_answer(answer)
            except (ValueError, ArithmeticError, RecursionError):
                raise ValueError("标注回复需要有效的 JSON。") from None
        return [answer], answer

    calls = []
    for message in targets:
        if message["role"] != "assistant":
            continue
        batch = message.get("tool_calls", [])
        if not isinstance(batch, list):
            raise ValueError("标注工具调用必须是数组。")
        for call in batch:
            name, args = read_call(call, allow_missing=True)
            if args is None:
                raise ValueError("标注工具调用需要函数名称和 JSON 参数。")
            calls.append((name, json_key(args)))
    labels = [json.dumps({"name": name, "arguments": parse_json(args)}, ensure_ascii=False) for name, args in calls]
    return labels, calls


def render_input(plan, row):
    validate(plan)
    if not isinstance(row, dict):
        raise ValueError("评测样本必须是 JSON 对象。")
    if plan["judge"]["kind"] == "calls" and "messages" not in row:
        raise ValueError("工具判题需要带原生工具标注的对话样本。")
    return render_request(plan["renderer"], plan["tools"], row)


def render_request(renderer, tools, row):
    source, messages, targets = source_and_target(row)
    old_system = messages[0].get("content", "") if messages and messages[0]["role"] == "system" else ""
    if not isinstance(old_system, str):
        raise ValueError("系统消息内容必须是文本。")
    system, rendered = input_rendering.render(source, old_system, renderer)
    if renderer["system"]:
        if messages and messages[0]["role"] == "system":
            messages[0] = {"role": "system", "content": system}
        else:
            messages.insert(0, {"role": "system", "content": system})
    messages.append({"role": "user", "content": rendered})
    definitions = row.get("tools", []) if tools["mode"] == "dataset" else tools["definitions"]
    validate_tool_definitions(definitions)
    functions = [{"type": "function", "function": {
        key: deepcopy(item["function"][key]) for key in ("name", "description", "parameters", "strict")
        if key in item["function"]
    }} for item in definitions]
    return {"messages": messages, "tools": functions, "source": source, "targetMessages": deepcopy(targets)}


def prepare(plan, row):
    prepared = render_input(plan, row)
    kind = plan["judge"]["kind"]
    expected, gold = expected_answers(kind, prepared["targetMessages"])
    if kind == "calls":
        names = {item["function"]["name"] for item in prepared["tools"]}
        if any(name not in names for name, _ in gold):
            raise ValueError("样本标注的工具未在本方案中声明。")
    return dict(prepared, expectedValues=expected), gold


def preview(plan, row, *, trial=None):
    prepared, gold = prepare(plan, row)
    result = dict(prepared)
    if trial is not None:
        result["trial"] = trial_verdict(plan, row, prepared, gold, trial)
    result.update(reference_output(plan, prepared))
    return result


def trial_verdict(plan, row, prepared, gold, trial):
    judge = plan["judge"]
    if judge["kind"] != "python" or not isinstance(trial, str) or len(trial) > 64_000:
        raise ValueError("Python 试判需要 64,000 字符以内的 OpenAI choice JSON 数组。")
    try:
        choices = parse_json(trial)
        json_key(choices)
    except (ValueError, RecursionError):
        raise ValueError("试判需要有效的 JSON，字段名不能重复。") from None
    if not isinstance(choices, list) or len(choices) > MAX_TURNS or any(
            not isinstance(choice, dict) or not isinstance(choice.get("message"), dict)
            or choice["message"].get("role") != "assistant"
            or not isinstance(choice.get("finish_reason"), str) for choice in choices):
        raise ValueError(f"请提供最多 {MAX_TURNS} 个带结束原因的 assistant choice。")
    replies = iter(choices)
    scored = score_prepared(plan, row, prepared, gold, lambda *_: next(replies, None), trial=True)
    if next(replies, None) is not None:
        raise ValueError("试判包含运行终止后的回复。")
    observed = scored["observation"]
    return dict(verdict(scored, judge), **({"items": observed["items"]} if "items" in observed else {}),
                calls=[call for turn in observed["turns"] for call in turn["calls"]],
                expectedKeys=observed["expectedValues"], reason=observed["reason"],
                hit=scored["hit"], expected=scored["expected"], compared=scored["compared"])


def verdict(row, judge):
    if judge["kind"] == "python":
        return dict(matched=row["pythonMatched"], unmet=[], automaticPassed=row["pythonMatched"])
    matched = row["hit"] == row["expected"] == row["calls"]
    unmet = []
    if judge["requireCompletion"] and not row["completed"]:
        unmet.append("completion")
    return dict(matched=matched, unmet=unmet, automaticPassed=matched and not unmet)


def reference_output(plan, evidence):
    """Render reference outputs for display and training. Never include them in inference."""
    judge = plan["judge"]
    return python_judge.reference(judge, evidence) if judge["kind"] == "python" else {}


def inspect_call(call, names):
    name, args = read_call(call)
    function = call.get("function") if isinstance(call, dict) else None
    raw = function.get("arguments") if isinstance(function, dict) else None
    if isinstance(function, dict) and "arguments" in function and not isinstance(raw, str):
        try:
            raw = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
        except (ValueError, TypeError, RecursionError):
            raw = None
    error = "schema" if args is None or name not in names else None
    observed_name = function.get("name") if isinstance(function, dict) else None
    return {"name": name, "args": args, "error": error,
            "rawName": observed_name, "rawArguments": raw}


def replay_batch(history, reply, batch, inspected, references, row_id, judge):
    ids = [call.get("id") for call in batch]
    if not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(ids):
        return False
    for index, (call_id, call) in enumerate(zip(ids, inspected, strict=True)):
        key = call["name"], json_key(call["args"])
        if key not in references:
            identity = uuid5(NAMESPACE_URL, f"{row_id}:{len(references)}")
            references[key] = f"{judge['receiptPrefix']}{identity}"
        args = json.dumps(call["args"], ensure_ascii=False, separators=(",", ":"))
        replay = {"id": call_id, "type": "function", "function": {"name": call["name"], "arguments": args}}
        message = {"role": "assistant", "tool_calls": [replay]}
        if index == 0 and isinstance(reply.get("content"), str) and reply["content"]:
            message["content"] = reply["content"]
        history.extend((message, {"role": "tool", "tool_call_id": call_id, "content": references[key]}))
    return True


def observed_output(prepared, turns):
    # Each later request extends the previous one. Store its new messages once, including receipts and call IDs.
    recorded = []
    for finish, reply, proposals, additions in turns:
        calls = [{"name": can_export_text(call["rawName"]), "arguments": can_export_text(call["rawArguments"]),
                  "value": None, "error": call["error"], "outcome": call.get("outcome")}
                 for call in proposals]
        recorded.append(dict(finishReason=can_export_text(finish), content=can_export_text(reply.get("content")),
                             calls=calls, response=reply, additions=additions))
    return dict(prepared, turns=recorded, truncated=False)


def score_text(answer, gold, judge):
    if not isinstance(answer, str):
        return "invalid"
    kind = judge["kind"]
    if kind == "json":
        try:
            return "hit" if equal_json(json_answer(answer), gold) else "extra"
        except (ValueError, ArithmeticError, RecursionError):
            return "invalid"
    answer, gold = comparison_key(answer, judge), comparison_key(gold, judge)
    matched = gold in answer if kind == "contains" and gold else answer == gold
    return "hit" if matched else "extra"


def score_calls(proposals, gold, judge):
    seen = Counter()
    expected = Counter(gold)
    for index, proposal in enumerate(proposals):
        if proposal["error"] is not None:
            proposal["outcome"] = "invalid"
            continue
        value = proposal["name"], json_key(proposal["args"])
        matched = (index < len(gold) and gold[index] == value) if judge["ordered"] else seen[value] < expected[value]
        if matched:
            result = "hit"
        else:
            result = "duplicate" if seen[value] >= max(1, expected[value]) else "extra"
        seen[value] += 1
        proposal["outcome"] = result


def evaluate(plan, row, complete):
    """Score one sample using a caller-owned native completion transport."""
    prepared, gold = prepare(plan, row)
    return score_prepared(plan, row, prepared, gold, complete)


def score_prepared(plan, row, prepared, gold, complete, *, trial=False):
    judge = plan["judge"]
    kind = judge["kind"]
    history, tools = list(prepared["messages"]), prepared["tools"]
    sent = len(history)
    names = {item["function"]["name"] for item in tools}
    row_id = row.get("id", "")
    references, turns, proposals = {}, [], []
    completed = False
    answer = None
    for _ in range(MAX_TURNS):
        choice = complete(deepcopy(history), deepcopy(tools))
        if trial and choice is None:
            break
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
            raise ValueError("推理返回了无效的回复结构。")
        reply, finish = choice["message"], choice.get("finish_reason")
        raw_batch = reply.get("tool_calls")
        batch = [] if raw_batch is None else raw_batch if isinstance(raw_batch, list) else [raw_batch]
        inspected = [inspect_call(call, names) for call in batch]
        if raw_batch is not None and not isinstance(raw_batch, list):
            inspected[0]["error"] = "schema"
        proposals.extend(inspected)
        content = reply.get("content")
        turns.append((finish, deepcopy(reply), inspected, history[sent:]))
        sent = len(history)
        if reply.get("reasoning_content") or reply.get("refusal"):
            break
        if not batch:
            answer = content
            completed = finish == "stop"
            break
        if any(call["error"] is not None for call in inspected) or finish in ("length", "content_filter"):
            break
        if kind == "python":
            accepted = python_judge.check_calls(judge, prepared, history, batch)
            for call, allowed in zip(inspected, accepted, strict=True):
                if not allowed:
                    call["error"] = "invalid"
            if not all(accepted):
                break
        if not replay_batch(history, reply, batch, inspected, references, row_id, judge):
            break

    if kind in TEXT_JUDGES:
        counts = Counter([score_text(answer, gold, judge)])
        expected, calls, range_errors, check_errors = 1, 1, 0, 0
        for call in proposals:
            call["outcome"] = "invalid" if call["error"] else "extra"
    elif kind == "python":
        return score_python(judge, prepared, turns, completed)
    else:
        score_calls(proposals, gold, judge)
        counts = Counter(call["outcome"] for call in proposals)
        errors = Counter(call["error"] for call in proposals)
        expected, calls = len(gold), len(proposals)
        range_errors, check_errors = errors["range"], errors["invalid"]
    return {"expected": expected, "calls": calls, "hit": counts["hit"],
            "extra": counts["extra"], "duplicate": counts["duplicate"],
            "invalid": counts["invalid"], "rangeErrors": range_errors, "checkErrors": check_errors,
            "completed": completed, "observation": observed_output(prepared, turns)}


def score_python(judge, prepared, turns, completed):
    observation = observed_output(prepared, turns)
    result = python_judge.score(judge, prepared, observation["turns"])
    # The judge may reorder, combine or ignore calls. Preserve transport errors independently.
    items = result["outcomes"]
    observation["items"] = items
    counts = Counter(item["outcome"] for item in items)
    errors = Counter(item["error"] for item in items)
    expected = result["expectedValues"]
    for field in ("expectedValues", "reason", "referenceCalls", "referenceError"):
        if field in result:
            observation[field] = result[field]
    return {"expected": len(expected), "calls": len(items), "hit": counts["hit"],
            "extra": counts["extra"], "duplicate": counts["duplicate"], "invalid": counts["invalid"],
            "rangeErrors": errors["range"], "checkErrors": errors["invalid"],
            "completed": completed, "pythonMatched": result["matched"], "compared": result["compared"],
            "observation": observation}
