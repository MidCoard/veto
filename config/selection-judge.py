"""Compare exact credentials selected from inclusive one-based source lines."""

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


def source_parts(request):
    parts = LINE_BREAK.split(request.source)
    for number, index in enumerate(range(0, len(parts), 2), 1):
        prefix = f"{number} | "
        if not parts[index].startswith(prefix):
            raise ValueError("Expected sequentially numbered source lines.")
        parts[index] = parts[index][len(prefix):]
    return parts


def expected_values(case, parts, name):
    if name is None:
        raise ValueError("Expected one selection tool.")
    values = []
    for call in case.expected.tool_calls:
        value, error = resolve(parts, name, call)
        if error:
            raise ValueError("Invalid annotated selection: " + error)
        values.append(value)
    return values


def reference(case: Case) -> dict:
    return {"expectedValues": expected_values(case, source_parts(case), selection_tool(case))}


def judge(case: Case) -> Result:
    parts = source_parts(case)
    name = selection_tool(case)
    resolved = [resolve(parts, name, call) for call in case.actual.tool_calls]
    return Result.compare(expected=expected_values(case, parts, name), actual=[value for value, _ in resolved],
                          ordered=False, errors=[error for _, error in resolved])


def validate_call(request, call):
    value, _ = resolve(source_parts(request), selection_tool(request), call)
    return value is not None
