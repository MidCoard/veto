"""Render evaluation inputs with bounded literal mappings and field rules."""

import re

LINE_BREAK = re.compile(r"(\r\n|\r|\n)")
PLACEHOLDER = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]{0,31})\}\}")
TEMPLATE_MARKERS = ("{{", "}}", "{%", "%}", "{#", "#}")
MAX_RENDERED = 2_000_000
CHARACTER_FIELDS = {"delimiters", "operators", "padding", "quotes", "valueCharacters"}
MARKER_FIELDS = CHARACTER_FIELDS | {"minValueLength", "requiredCharacters", "minFields", "prefix"}


def text(value, limit, *, single_line=False):
    return isinstance(value, str) and len(value) <= limit and (not single_line or LINE_BREAK.search(value) is None)


def validate_template(template, names):
    if (set(PLACEHOLDER.findall(template)) != names
            or any(marker in PLACEHOLDER.sub("", template) for marker in TEMPLATE_MARKERS)):
        raise ValueError("模板包含未定义的占位符、未使用的模板变量或指令。")


def validate_marker(rule):
    if (not isinstance(rule, dict) or rule.keys() != MARKER_FIELDS
            or any(not text(rule[key], 256, single_line=True) for key in CHARACTER_FIELDS)
            or any(not rule[key] for key in ("delimiters", "operators", "valueCharacters"))
            or not text(rule["prefix"], 200, single_line=True) or not rule["prefix"].strip()
            or type(rule["minValueLength"]) is not int or not 1 <= rule["minValueLength"] <= 512
            or type(rule["minFields"]) is not int or not 1 <= rule["minFields"] <= 64):
        raise ValueError("字段标记规则需要有效的分隔符、字符、长度、数量和前缀。")
    alphabet = set(rule["valueCharacters"])
    groups = rule["requiredCharacters"]
    if (not isinstance(groups, list) or len(groups) > 8
            or any(not text(group, 256) or not group or not set(group) <= alphabet for group in groups)):
        raise ValueError("字段标记的必需字符组必须为值字符的非空子集。")
    assignment_characters = [set(rule[key]) for key in ("operators", "padding", "quotes", "valueCharacters")]
    if sum(map(len, assignment_characters)) != len(set.union(*assignment_characters)):
        raise ValueError("赋值运算符、空白、引号和值字符不能重叠。")


def validate(renderer):
    if not isinstance(renderer, dict) or renderer.keys() != {"system", "template", "numberLines", "rules"}:
        raise ValueError("输入渲染规则的字段无效。")
    system, template, rules = (renderer[key] for key in ("system", "template", "rules"))
    if (not text(system, 32_000) or not text(template, 32_000) or template.count("{{input}}") != 1
            or type(renderer["numberLines"]) is not bool):
        raise ValueError("输入模板需要且只能包含一个 {{input}}。")
    validate_template(template, {"input"})
    if not isinstance(rules, dict) or not rules.keys() <= {"systemVariables", "fieldMarkers"}:
        raise ValueError("输入渲染规则仅支持系统变量和字段标记。")
    variables = rules.get("systemVariables", {})
    if not isinstance(variables, dict) or len(variables) > 8:
        raise ValueError("最多可定义 8 个系统变量。")
    validate_template(system, variables.keys())
    for variable in variables.values():
        if (not isinstance(variable, dict) or variable.keys() != {"default", "lines"}
                or not text(variable["default"], 512)
                or not isinstance(variable["lines"], dict) or len(variable["lines"]) > 32
                or any(not text(line, 512) or not line or line.splitlines() != [line] or not text(value, 512)
                       for line, value in variable["lines"].items())):
            raise ValueError("系统变量需要默认文本和有效的完整行映射。")
    markers = rules.get("fieldMarkers", [])
    if not isinstance(markers, list) or len(markers) > 4:
        raise ValueError("最多可定义 4 个字段标记规则。")
    for marker in markers:
        validate_marker(marker)


def render_system(system, old_system, variables):
    if not system:
        return old_system
    lines = set(old_system.splitlines()) if variables else set()

    def substitute(match):
        variable = variables[match[1]]
        matches = {value for line, value in variable["lines"].items() if line in lines}
        if len(matches) > 1:
            raise ValueError("样本系统消息映射到互相冲突的变量值。")
        return next(iter(matches), variable["default"])

    return PLACEHOLDER.sub(substitute, system)


def character_class(characters):
    return "[" + re.escape(characters) + "]"


def compile_marker(rule):
    delimiter = re.compile("(" + character_class(rule["delimiters"]) + ")")
    spacing = character_class(rule["padding"]) + "*" if rule["padding"] else ""
    quote = character_class(rule["quotes"]) + "?" if rule["quotes"] else ""
    value = character_class(rule["valueCharacters"]) + "{" + str(rule["minValueLength"]) + ",}"
    assignment = re.compile(character_class(rule["operators"]) + spacing + quote + "(" + value + ")")
    return delimiter, assignment, tuple(map(set, rule["requiredCharacters"])), rule["minFields"], rule["prefix"]


def mark_fields(line, marker):
    delimiter, assignment, groups, minimum, prefix = marker
    parts = delimiter.split(line)
    selected = []
    for index in range(0, len(parts), 2):
        for match in assignment.finditer(parts[index]):
            if all(group.intersection(match[1]) for group in groups):
                selected.append(index)
                break
    if len(selected) < minimum:
        return line
    if len(line) + len(selected) * len(prefix) > MAX_RENDERED:
        raise ValueError("渲染后的输入长度超过限制。")
    for index in selected:
        field = parts[index].lstrip()
        indent = len(parts[index]) - len(field)
        parts[index] = parts[index][:indent] + prefix + field
    return "".join(parts)


def render(source, old_system, renderer):
    """Return the effective system text and rendered user text."""
    validate(renderer)
    rules = renderer["rules"]
    system = render_system(renderer["system"], old_system, rules.get("systemVariables", {}))
    markers = [compile_marker(rule) for rule in rules.get("fieldMarkers", [])]
    template = renderer["template"]
    size = len(source) + len(template) - len("{{input}}")
    if size > MAX_RENDERED:
        raise ValueError("渲染后的输入长度超过限制。")
    parts = LINE_BREAK.split(source)
    for number, index in enumerate(range(0, len(parts), 2), 1):
        line = parts[index]
        for marker in markers:
            line = mark_fields(line, marker)
        if renderer["numberLines"]:
            line = f"{number} | {line}"
        size += len(line) - len(parts[index])
        if size > MAX_RENDERED:
            raise ValueError("渲染后的输入长度超过限制。")
        parts[index] = line
    return system, template.replace("{{input}}", "".join(parts))
