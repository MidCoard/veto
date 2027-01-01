"""Untrusted Python runs only inside a fresh, capability-limited WASI guest."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from threading import Lock, Timer

RUNTIME = Path(__file__).resolve().parents[2] / "work/training-judge"
GUEST = Path(__file__).with_name("judge_guest.py")
GUEST_SHA = "19165271f96e2067e5d07e315500202f5a257a5055fbdc3611239abad82f0844"
MAX_OUTPUT = 2_000_000
LOCK = Lock()


class JudgeError(ValueError):
    """Safe to show in the plan editor. Never include sample data or guest diagnostics."""


def validate(judge):
    source = judge.get("source")
    if (judge.get("kind") != "python" or type(judge.get("apiVersion")) is not int
            or judge["apiVersion"] != 1 or judge.get("runtime") != "cpython-wasi-3.13"):
        raise JudgeError("不支持此 Python 判题版本。")
    if not isinstance(source, str) or not source.strip() or "\0" in source or len(source.encode()) > 64_000:
        raise JudgeError("请提供非空的 UTF-8 Python 脚本，最多 64,000 字节。")
    if not isinstance(judge.get("receiptPrefix"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", judge["receiptPrefix"]):
        raise JudgeError("模拟回执前缀只能包含英文字母、数字、下划线和连字符。")


@lru_cache(maxsize=1)
def runtime():
    try:
        if RUNTIME.resolve(strict=True) != RUNTIME or (RUNTIME / "lib").resolve(strict=True) != RUNTIME / "lib":
            raise OSError()
        binary = (RUNTIME / "python.wasm").read_bytes()
        if sha256(binary).hexdigest() != GUEST_SHA:
            raise OSError()
        sys.path.insert(0, str(RUNTIME))
        try:
            import wasmtime as wt
        finally:
            sys.path.remove(str(RUNTIME))
        if Path(wt.__file__).resolve().parent != RUNTIME / "wasmtime":
            raise ImportError()
        config = wt.Config()
        config.consume_fuel = True
        config.epoch_interruption = True
        config.parallel_compilation = False
        config.cranelift_opt_level = "none"
        engine = wt.Engine(config)
        module = wt.Module(engine, binary)
        linker = wt.Linker(engine)
        linker.define_wasi()
        # A guest waiting in a system call cannot observe a Wasm epoch interrupt.
        linker.allow_shadowing = True
        for entry in module.imports:
            if entry.name == "poll_oneoff":
                linker.define_func(entry.module, entry.name, entry.type, lambda *_: 76)
        return wt, engine, module, linker, GUEST.read_text(encoding="utf8")
    except Exception:
        raise JudgeError("Python 判题沙箱不可用，请检查固定版本的 WASI 运行时。") from None


def execute(payload):
    wt, engine, module, linker, guest = runtime()
    output = bytearray()
    written = 0

    def capture(data):
        nonlocal written
        written += len(data)
        if written > MAX_OUTPUT:
            engine.increment_epoch()
            return -1
        output.extend(data)
        return len(data)

    with wt.Store(engine) as store:
        store.set_limits(memory_size=128 * 1024 * 1024, instances=1)
        store.set_fuel(3_000_000_000)
        store.set_epoch_deadline(1)
        wasi = wt.WasiConfig()
        wasi.argv = ["python", "-B", "-S", "-s", "-P", "-c", guest, payload]
        wasi.env = [("PYTHONHOME", "/python"), ("PYTHONHASHSEED", "42"), ("PYTHONUTF8", "1")]
        wasi.preopen_dir(str(RUNTIME / "lib"), "/python/lib", fs_mutable=False)
        wasi.stdout_custom = capture
        # No inherited file descriptors, stderr, environment, working directory or sockets.
        store.set_wasi(wasi)
        timer = Timer(4, engine.increment_epoch)
        timer.start()
        try:
            instance = linker.instantiate(store, module)
            instance.exports(store)["_start"](store)
        except (wt.Trap, wt.WasmtimeError):
            raise JudgeError("Python 判题中断，请检查执行时间、内存和输出大小。") from None
        finally:
            timer.cancel()
            timer.join()
    if written > MAX_OUTPUT:
        raise JudgeError("Python 判题输出超过 2 MB。")
    return output


def invoke(judge, operation, **data):
    validate(judge)
    try:
        payload = json.dumps(dict(script=judge["source"], operation=operation, **data), ensure_ascii=False,
                             allow_nan=False, separators=(",", ":"))
        if len(payload.encode()) > 8_000_000:
            raise JudgeError("单条判题输入超过 8 MB。")
        # The linker and its interruption epoch are shared, the store and input never are.
        with LOCK:
            raw = execute(payload)
        response = json.loads(raw, parse_constant=reject_number)
        json.dumps(response, ensure_ascii=False, allow_nan=False).encode()
        if not isinstance(response, dict) or set(response) != {"ok"}:
            error = response.get("error") if isinstance(response, dict) else None
            line = response.get("line") if isinstance(response, dict) else None
            if error == "missing":
                raise JudgeError("请定义 judge(case) 函数。")
            location = f"第 {line} 行" if type(line) is int and 0 < line <= 64000 else ""
            category = error if error in ("SyntaxError", "IndentationError", "TypeError", "NameError", "IndexError",
                                         "KeyError", "MemoryError", "ValueError", "AttributeError", "ImportError",
                                         "ModuleNotFoundError", "ZeroDivisionError", "PermissionError") else "执行异常"
            raise JudgeError(f"Python 判题{location}出错（{category}）。")
        return response["ok"]
    except JudgeError:
        raise
    except Exception:
        raise JudgeError("Python 判题没有返回有效结果。") from None


def reject_number(_):
    raise JudgeError("判题结果包含非有限数字。")


def check_calls(judge, prepared, history, raw_calls):
    # Construct a separate packet. No target, result, or dataset ID crosses this boundary.
    result = invoke(judge, "validate_call", source=prepared["source"], messages=history,
                    tools=prepared["tools"], calls=raw_calls)
    if not isinstance(result, list) or len(result) != len(raw_calls) or any(type(v) is not bool for v in result):
        raise JudgeError("validate_call 必须返回布尔值。")
    return result


def check_reference(result):
    if not isinstance(result, dict):
        raise JudgeError("reference 必须返回字典。")
    values = result.get("expectedValues")
    if not isinstance(values, list) or len(values) > 10_000 or not all(isinstance(v, str) for v in values):
        raise JudgeError("expectedValues 必须是字符串数组。")
    if "referenceError" in result and (not isinstance(result["referenceError"], str)
                                       or len(result["referenceError"]) > 500 or "referenceCalls" in result):
        raise JudgeError("请检查参考调用的错误说明。")
    if "referenceCalls" in result:
        calls = result["referenceCalls"]
        if not isinstance(calls, list) or len(calls) > 10_000:
            raise JudgeError("referenceCalls 必须是工具调用数组。")
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if (not isinstance(function, dict) or call.get("type") != "function"
                    or not isinstance(function.get("name"), str) or not function["name"]
                    or not isinstance(function.get("arguments"), dict)):
                raise JudgeError("参考调用需要名称和参数对象。")
    return {k: result[k] for k in ("expectedValues", "referenceCalls", "referenceError") if k in result}


def reference(judge, prepared):
    return check_reference(invoke(judge, "reference", **prepared))


def validate_items(items, size):
    if not isinstance(items, list) or len(items) > 10_000:
        raise JudgeError("比较项数量超出限制。")
    used = set()
    for item in items:
        if not isinstance(item, dict) or not {"outcome", "error", "value"} <= item.keys() <= {
                "value", "error", "outcome", "targetIndex"}:
            raise JudgeError("比较项字段无效。")
        outcome, error = item["outcome"], item["error"]
        if (outcome not in ("hit", "extra", "duplicate", "invalid")
                or error not in (None, "invalid", "range", "schema")
                or (error is not None) != (outcome == "invalid")
                or not (isinstance(item["value"], str) or error and item["value"] is None)):
            raise JudgeError("请检查比较项的字符串值和错误类型。")
        if outcome == "hit":
            i = item.get("targetIndex")
            if type(i) is not int or not 0 <= i < size or i in used:
                raise JudgeError("命中项必须对应唯一且有效的标注下标。")
            used.add(i)
        elif "targetIndex" in item:
            raise JudgeError("只有命中项可以关联标注。")


def score(judge, prepared, turns):
    result = invoke(judge, "judge", **prepared, turns=turns)
    if type(result) is bool:
        result = {"matched": result}
    if (not isinstance(result, dict) or type(result.get("matched")) is not bool
            or not isinstance(result.get("reason", ""), str) or len(result.get("reason", "")) > 500):
        raise JudgeError("judge 必须返回布尔值或 Result，判定说明最多 500 个字符。")
    compared = "outcomes" in result
    if compared != ("expectedValues" in result):
        raise JudgeError("请同时返回标注和比较项。")
    items = result.get("outcomes", [])
    reference_data = check_reference(result) if compared else {"expectedValues": []}
    validate_items(items, len(reference_data["expectedValues"]))
    return dict(matched=result["matched"], compared=compared, reason=result.get("reason", ""),
                outcomes=items, **reference_data)
