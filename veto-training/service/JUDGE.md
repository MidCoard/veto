# Python Special Judge

Select **评测 → 编辑方案 → 判题方式 → Python Special Judge**. Write Python or import one UTF-8 file up to 64,000 bytes. Download the draft with 下载 .py 文件. Save a plan revision before starting an evaluation. Trial and preview do not change that revision.

## Example

```python
from veto_judge import Case, Result

def judge(case: Case):
    expected = [call.arguments["sku"] for call in case.expected.tool_calls]
    actual = [(call.arguments or {}).get("code", "") for call in case.actual.tool_calls]
    return Result.compare(expected, actual, ordered=False)
```

For a labelled call with `{"sku":"AB12"}`, try the following in 试判响应（JSON） using a tool named `lookup`.

```json
[
  {"message":{"role":"assistant","tool_calls":[{"id":"one","type":"function","function":{"name":"lookup","arguments":{"code":"AB12"}}}]},"finish_reason":"tool_calls"},
  {"message":{"role":"assistant","content":""},"finish_reason":"stop"}
]
```

Change the code to `AB13` and repeat. Each choice is one actual assistant turn. Use `[]` to test zero observed turns. A call can end the trial. Do not append a synthetic response after a rejected batch. The real worker uses a local model and the same scoring function.

## API v1

* `case.source` is the source text. `case.messages` and `case.tools` hold the initial rendered request. `case.turns` preserves response messages, finishReason and subsequent request additions. `case.expected.messages` contains all original targets. `case.actual.messages` contains model responses. Both expose the final assistant `content` and all assistant `tool_calls` with `name` and decoded `arguments` or None.
* `judge(case)` returns a boolean, `Result.pass_()`, `Result.fail(reason)` or `Result.compare(expected, actual, ordered=False, errors=None)`. Reasons are limited to 500 characters. Use a simple verdict when a task has no natural item counts.
* Compare two lists of strings. Each target can be matched once. Errors are a parallel list of None, `invalid`, `schema` or `range`. Invalid items may use None as their value. Comparison items follow the script’s order. They remain separate from model calls and receipt errors even when the counts agree. The host validates zero-based hit indices. Verdict-only cases do not contribute item counts.
* Optional `validate_call(request, call)` sees the current source, request messages and tools. Return a boolean. All calls in a batch must pass before the host simulates receipts. It receives no labels or other case state. No tool executes.
* Optional `reference(case)` returns a dictionary with `expectedValues` and optionally `referenceCalls` (an array of function calls with argument objects) or `referenceError`. Preview uses this entry point. Omit `referenceCalls` to display the dataset targets directly. To retain reference calls for review, include them in the dictionary returned by judge. See [the editable selection example](../../config/selection-judge.py).
* Reports store the exact script and versions even with detail retention off. Keep secrets out of source and diagnostics. The operator must be authorized to read the selected data. Do not give a script access to data its author may not see. A report read never runs Python.

## Runtime

Run `python veto-training/service/install_judge.py` to install digest-checked CPython 3.13.17 WASI and Wasmtime 51.0.0 under the ignored work/training-judge directory. Installer targets Windows and glibc Linux x86-64. The current Trainer process manager runs on Windows. Runtime availability is required for Python plans. Host Python is never a fallback.

Each call uses a fresh Wasmtime store. The guest gets its own read-only standard library and the input packet, no host directories, inherited environment, network sockets or external packages. Calls are limited to 128 MiB guest memory, 3 billion Wasm fuel, a four-second epoch deadline, 8 MB input and 2 MB output. Budget faults and script exceptions fail the evaluation without replacing the last complete report. The worker log excludes source and guest exception messages. Previews report safe categories and line numbers when available.
