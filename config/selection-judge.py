"""Compare exact credentials selected from inclusive one-based source lines."""

from bisect import bisect_right
import re

from veto_judge import Case, Result


LINE_BREAK = re.compile(r"(\r\n|\r|\n)")
ARGUMENTS = {"startLine", "endLine", "startText", "endText"}
# Match the production selector's whitespace policy (including control separators).
BLANK = "\t\n\v\f\r\x1c\x1d\x1e\x1f \u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2008\u2009\u200a\u2028\u2029\u205f\u3000"


def occurrences(text, value):
    start = 0
    while (index := text.find(value, start)) >= 0:
        yield index
        start = index + 1


def nonoverlapping(text, value):
    previous = -len(value)
    for index in occurrences(text, value):
        if index - previous < len(value):
            return False
        previous = index
    return True


def selection_tool(request):
    # The preset declares one tool. Read its name from the request to allow an equivalent rename.
    if len(request.tools) != 1:
        return None
    return request.tools[0]["function"]["name"]


def resolve(parts, name, call):
    args = call.arguments
    if name is None or call.name != name or not isinstance(args, dict) or not args.keys() <= ARGUMENTS:
        return None, "schema"
    start, end = args.get("startLine"), args.get("endLine")
    left, right = args.get("startText"), args.get("endText")
    if (type(start) is not int or type(end) is not int
            or "startText" in args and (not isinstance(left, str) or not left)
            or "endText" in args and (not isinstance(right, str) or not right)):
        return None, "schema"
    if not 1 <= start <= end <= (len(parts) + 1) // 2:
        return None, "range"
    first, last = 2 * (start - 1), 2 * (end - 1)
    head = parts[first] if left is None else left
    tail = parts[last] if right is None else right
    if first == last:
        if (left is not None or right is not None) and (
                left is None or left != right or left not in parts[first]
                or not nonoverlapping(parts[first], left)):
            return None, "invalid"
        value = head
    else:
        if not parts[first].endswith(head) or not parts[last].startswith(tail):
            return None, "invalid"
        value = head + "".join(parts[first + 1:last]) + tail
    return (value, None) if value.strip(BLANK) else (None, "invalid")


def labels(case):
    values = {}
    for call in case.expected.tool_calls:
        value = call.arguments.get("value") if isinstance(call.arguments, dict) else None
        if not isinstance(value, str) or not value:
            raise ValueError("Each annotated call needs a nonempty string value.")
        values[value] = None
    return list(values)


def judge(case: Case) -> Result:
    parts = LINE_BREAK.split(case.source)
    name = selection_tool(case)
    resolved = [resolve(parts, name, call) for call in case.actual.tool_calls]
    expected = reference(case)
    result = Result.compare(expected=expected.pop("expectedValues"), actual=[value for value, _ in resolved],
                            ordered=False, errors=[error for _, error in resolved])
    result.update(expected)
    return result


def validate_call(request, call):
    value, _ = resolve(LINE_BREAK.split(request.source), selection_tool(request), call)
    return value is not None


def locate(source, lines, starts, value):
    for offset in occurrences(source, value):
        through = offset + len(value)
        first, last = bisect_right(starts, offset) - 1, bisect_right(starts, through) - 1
        first_end = starts[first] + len(lines[first])
        last_end = starts[last] + len(lines[last])
        if offset > first_end or through > last_end:
            continue
        args = {"startLine": first + 1, "endLine": last + 1}
        if first == last:
            if lines[first] == value:
                return args
            if nonoverlapping(lines[first], value):
                return dict(args, startText=value, endText=value)
            continue
        if (offset != starts[first] and offset >= first_end
                or through <= starts[last] and through != last_end):
            continue
        if offset != starts[first]:
            args["startText"] = source[offset:first_end]
        if through != last_end:
            args["endText"] = source[starts[last]:through]
        return args
    return None


def reference(case: Case) -> dict:
    values = labels(case)
    definitions = case.tools
    if len(definitions) != 1:
        return {"expectedValues": values, "referenceError": "Expected one selection tool."}
    tool = definitions[0]["function"]
    lines = LINE_BREAK.split(case.source)[::2]
    starts = [0] + [match.end() for match in LINE_BREAK.finditer(case.source)]
    calls = []
    for value in values:
        args = locate(case.source, lines, starts, value) if value.strip(BLANK) else None
        if args is None:
            return {"expectedValues": values, "referenceError": "No valid source span for an annotated value."}
        schema = tool.get("parameters", {})
        if (not all(key in args for key in schema.get("required", []))
                or schema.get("additionalProperties") is False and not args.keys() <= schema.get("properties", {}).keys()):
            return {"expectedValues": values, "referenceError": "Reference arguments do not fit the selection tool."}
        calls.append({"type": "function", "function": {"name": tool["name"], "arguments": args}})
    return {"expectedValues": values, "referenceCalls": calls}
