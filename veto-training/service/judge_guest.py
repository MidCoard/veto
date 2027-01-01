"""Guest entry point. Loaded as text by the WASI runner, never imported by the host."""
import json
import sys
from types import ModuleType


class Call:
    def __init__(self, raw):
        function = raw.get("function") if isinstance(raw, dict) else None
        function = function if isinstance(function, dict) else {}
        self.name = function.get("name")
        args = function.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        self.arguments = args if isinstance(args, dict) else None


class Response:
    def __init__(self, messages):
        self.messages = messages
        self.content = None
        self.tool_calls = []
        for message in messages:
            if message.get("role", "assistant") != "assistant":
                continue
            self.content = message.get("content")
            calls = message.get("tool_calls")
            if calls is not None:
                self.tool_calls.extend(Call(c) for c in (calls if isinstance(calls, list) else [calls]))


class Request:
    def __init__(self, data):
        self.source = data["source"]
        self.messages = data["messages"]
        self.tools = data["tools"]


class Case(Request):
    def __init__(self, data):
        super().__init__(data)
        self.expected = Response(data["targetMessages"])
        self.turns = data.get("turns", [])
        self.actual = Response([turn["response"] for turn in self.turns])


class Result:
    @staticmethod
    def pass_(reason=""):
        return {"matched": True, "reason": reason}

    @staticmethod
    def fail(reason=""):
        return {"matched": False, "reason": reason}

    @staticmethod
    def compare(expected, actual, ordered=False, errors=None):
        """One-to-one matching. Duplicate labels require separate predictions."""
        if not isinstance(expected, list) or not isinstance(actual, list) or type(ordered) is not bool:
            raise TypeError()
        if errors is None:
            errors = [None] * len(actual)
        positions = {}
        for i, key in enumerate(expected):
            positions.setdefault(key, []).append(i)
        outcomes = []
        seen = {}
        hits = 0
        for i, (value, error) in enumerate(zip(actual, errors, strict=True)):
            item = {"value": value, "error": error}
            outcomes.append(item)
            if error is not None:
                item["outcome"] = "invalid"
                continue
            count = seen.get(value, 0)
            seen[value] = count + 1
            targets = positions.get(value, [])
            if (ordered and i < len(expected) and value == expected[i]) or (not ordered and count < len(targets)):
                item.update(outcome="hit", targetIndex=i if ordered else targets[count])
                hits += 1
            else:
                item["outcome"] = "duplicate" if count >= max(1, len(targets)) else "extra"
        return dict(matched=hits == len(expected) == len(actual), expectedValues=expected, outcomes=outcomes)


def invoke(data):
    if sys.platform != "wasi":
        raise RuntimeError("WASI guest only")
    module = ModuleType("veto_judge")
    module.Case, module.Call, module.Request, module.Result = Case, Call, Request, Result
    sys.modules[module.__name__] = module
    script = {"__name__": "judge"}
    exec(compile(data["script"], "judge.py", "exec"), script)
    if not callable(script.get("judge")):
        return {"error": "missing"}
    if data["operation"] == "validate_call":
        request = Request(data)
        validate = script.get("validate_call")
        return {"ok": [True if validate is None else validate(request, Call(call)) for call in data["calls"]]}
    case = Case(data)
    if data["operation"] == "reference":
        ref = script.get("reference")
        return {"ok": ref(case) if ref else {"expectedValues": []}}
    return {"ok": script["judge"](case)}


def main():
    output = sys.stdout
    sys.stdout = sys.stderr
    try:
        answer = json.dumps(invoke(json.loads(sys.argv[1])), allow_nan=False, ensure_ascii=False)
    except BaseException as exc:
        trace = exc.__traceback__
        line = exc.lineno if isinstance(exc, SyntaxError) else None
        while trace is not None:
            if trace.tb_frame.f_code.co_filename == "judge.py":
                line = trace.tb_lineno
            trace = trace.tb_next
        answer = json.dumps({"error": type(exc).__name__, "line": line})
    output.write(answer)
    output.flush()


if __name__ == "__main__":
    main()
