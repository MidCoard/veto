# Shared model training

Offline Java API used by core screening and secret protection. Java starts and
monitors the shared Python QLoRA trainer, then exports GGUF with llama.cpp.
This module is excluded from the backend, plugin packages and user release bundle.

## Local management page

The Windows `veto-service.ps1` entry point manages the core process and a separate
loopback training console. They share a repository, not a runtime: the console
calls this module's Java CLI; restarting core does not restart training.
`Start` installs the current-user sign-in shortcut if necessary. `Status` reads actual
state; `Stop` waits for training to save before retiring the managed backend.
`Uninstall` removes automatic startup after the service has stopped.

```powershell
.\veto-service.ps1 -Action Start
.\veto-service.ps1 -Action Status
.\veto-service.ps1 -Action Stop
```

Local configuration lives in ignored `work/tmp/training-service/config.json`.
It supplies executable paths, preset training profiles, pinned backend JAR,
output limits and accounting roots. The page supports explicit starts, pause
requests and checkpoint selection. Service restarts never automatically retrain.
`runTimeoutSeconds` bounds the whole managed run (default 172800 seconds), separately
from the frozen Java/Python launch timeout and diagnostic no-progress thresholds.
Reaching this operational limit stops the worker and preserves existing complete
checkpoints; it is not a CUDA exception or GPU TDR diagnosis.
The optional host settings `trainingCpuLimit` (positive logical processor count)
and `trainingMemoryLimitBytes` (job commit) apply to the entire Windows training
and export process tree. The CPU limit also bounds BLAS and OpenMP thread counts.
Evaluation runs in its own single-processor job.

For native tool training, register the local Hugging Face text base on the Models
page. Import the training and validation JSONL files into one tool-calling dataset
with separate splits. Create a task from that dataset and inspect the saved
counts before starting. Keep the independent labelled inputs out of both splits.
For a text base declaring MTP layers, use a llama.cpp converter with `--no-mtp`
support. Both initial and recovered exports produce just the target model.
The host Python must support the base architecture. For example, the Qwen3.5
text projection was checked with Transformers 5.3.0 in a separate environment.
The default Transformers 4 environment cannot load that architecture.
Select the exported Q4 on the evaluation page and check its digest in the report.
This does not change the model used by the running application.

Create custom tasks in the page with a local Hugging Face model directory,
separate JSONL datasets, data format and training parameters. Saving a task does
not run it. Each run freezes its recipe; checkpoint resume uses that same recipe.
Saving checks the first record of each split. Before a fresh start, the console
also asks the configured Python interpreter to resolve the local architecture
through Transformers with remote code and GPU access disabled. This probe does
not load model weights or predict whether the full run fits in GPU memory.
Existing foreign backend listeners are reported as external rather than killed.
The startup shortcut runs at user sign-in, not before login; opening the page does
not require starting another frontend server. This console is developer-only and
is excluded from release artifacts. See [service/DESIGN.md](service/DESIGN.md) for
the deliberately separate UI scope.

The console requires PostgreSQL and the Python dependencies in
`veto-training/service/requirements.txt`. Configure its connection with
`VETO_TRAINER_DSN` or the repository's core datasource settings. The console
uses a schema assigned to its repository. The role needs permission to create
that schema. Install with `python -m pip install -r veto-training/service/requirements.txt`
in the console environment. Back up PostgreSQL alongside the project files.
The first launch imports the existing console catalogue and leaves the original
files in place. New edits are recorded in PostgreSQL.

The first startup after upgrading builds GIN indexes for literal searches,
including single characters, pairs and punctuation. Allow time for indexing
existing catalogues. No database extension is required. Longer searches
recheck candidates against each original field.

The console sends the last page’s opaque `cursor` when requesting the next,
previous or current page. On an unchanged collection PostgreSQL seeks from
the first or last ordered key. Counts and the selected record’s rank are
reused. The server keeps a bounded set of boundaries without row contents
or open transactions. Trainer writes change collection versions in the
same transaction. Use the Trainer APIs for edits. External SQL changes do
not advance these versions.

A different filter, a changed collection, an expired cursor or a direct
page jump resolves the requested page by number against current data.
This preserves exact totals and explicit page jumps. Initial counts and
arbitrary jumps can still scan many keys. Report cases already use indexed
row numbers and grouped filter positions.

The first preview of a split indexes record ranges by file group. Publishing a
new manifest invalidates those ranges. The first view of a report builds
grouped scores and filter positions. Reviewing a row updates its group in the
same transaction. Replacing a report discards its groups and comparisons.
These indexes contain no copies of prompts or generated answers.

### Evaluation plans

On [评测](http://127.0.0.1:8778/?page=evaluations), choose 新建方案.
Select an evaluation dataset and an enabled split. A test split works
without a training job. A plan binds to the dataset revision. Review the changed
data and save a new version before running it again.

* Choose plain or numbered input. Place `{{input}}` once in the user template.
  An empty system field keeps the dataset system message. In 高级渲染规则,
  define literal variables and field markers as needed. The [rendering
  guide](service/RENDERING.md) describes the JSON. A blank rule object
  leaves the source untouched before optional numbering and templating.
* Choose no functions, the sample's functions, or a JSON array of OpenAI
  function definitions. The host simulates receipts locally. It never executes
  the declared tools.
* Select a Special Judge for exact text, contained text, JSON equality,
  native calls or a custom tool result. Text labels come from `output` or the final
  assistant reply. Tool labels come from assistant calls after the last user
  message. Check the preview for the actual model input, functions and labels.
* For Python Special Judge, install the pinned runtime once with
  `python veto-training/service/install_judge.py` from the repository root.
  Edit the function in Python 脚本 or import a single UTF-8 `.py` file.
  Use 试判样本 with an array of assistant choices. Trial runs the same sandbox
  as evaluation, without calling a model. See the [API and examples](service/JUDGE.md).
* Save, select a registered local GGUF and confirm the plan, split and model.
  The default timeout is four hours. Evaluation shares one worker slot with
  training and downloads. The model is opened for inference only.

The service stores completed reports by digest in `work/training-evaluations`.
A failed or cancelled run leaves previous results intact. Review a row and
optionally record a pass or fail with a note. Original scores remain unchanged.
Choose 保存逐条详情 in the plan to keep rendered messages, tool definitions,
reference answers and the full assistant output of every turn as plaintext on this
machine. Leave it off to
keep those details in memory until the next successful evaluation or a service
restart. The score report, plan settings and manual decisions still persist. Keep
sensitive material out of templates and notes.

Open 复核 to compare the plan reference with each model reply. A Python
result can supply reference calls or explain why it cannot reconstruct them.
Original targets remain available under the selected retention policy.
The expected batch has no rounds. Only training adds a supervised stop.
Expand 数据集原始标注 to see the original function, arguments, receipts and
completion. Other judges show the dataset reference directly. 判题详情 shows
what the judge compared.

To reproduce the training format, select the same saved plan and revision.
The offline full-data builder
`veto-secret-protection/training/prepare_full_selections.py` requires a new
destination plus `--plan-id <id> --revision <n>`. It reads the selected revision from the same PostgreSQL schema as the console.
It requires numbered input and a Python reference function. It uses the saved renderer and tools on the
training and validation sources only. It never reads the plan's test rows.
The saved reports and frozen snapshots stay unchanged.

Select 请求消息 for the full conversation or 完整请求 for the request fields,
tools and options. Use 下一轮 to inspect the history after tool receipts. The service
rejects a run over 64 MB of details or 16 MB of scores without replacing the previous
report. The optional config/evaluation-catalog.json registers reference files by
digest and holds the renderer and tools for historical request reconstruction.
An archive may show an initial request rebuilt from verified inputs. Reconstructed messages are labelled and never replace missing
model replies.

## Java API

```java
ModelTrainer trainer = new PythonModelTrainer(
        List.of(pythonExecutable), repository.resolve("veto-training/python"),
        repository, llamaCppDirectory, Duration.ofHours(4));
TrainingRequest request = TrainingCli.request(repository, taskProperties);
ModelTrainer.Result result = trainer.train(request, System.out::println);
if (result instanceof ModelTrainer.Completed completed) {
    Path artifact = completed.gguf();
}
```

`train` blocks until export completes or a pause is saved. From another thread or
process, call `trainer.requestPause(request.outputDirectory())`. The request is
acknowledged by a `ModelTrainer.Paused` result containing the complete checkpoint.
Continue with `trainer.resume(request, paused.checkpoint(), progress)` using the
same run and configuration. After a merge/conversion failure,
`trainer.export(request, progress)` reuses the merged model, saved adapter or an
optimization-finished checkpoint without rerunning optimization. Conversion writes
bounded temporary files and publishes nonempty GGUF outputs only after successful
completion; a partial file from a failed attempt is never completion evidence.
A file lock rejects concurrent writers. Interrupting the calling thread remains
emergency cancellation; it does not save the current step.

Checkpoints save optimizer, scheduler, RNG and Trainer/callback state at epoch
boundaries and every `checkpoint.steps` optimizer updates (default 100). Pausing
waits for an optimizer boundary; the checkpoint is marked complete only after all
state is written. Resume checks file hashes, model/data/configuration and runtime
versions. Incomplete or incompatible checkpoints are rejected. Retention keeps
two checkpoints, including the best when applicable, and removes an older point
only after the new point is checksummed and marked complete. A crash may lose work
since the last complete checkpoint. A pause arriving after optimization completes
may receive `Completed` instead. Export recovery is separate from mid-training resume.

Fresh training rejects existing output directories. A completed artifact is not
a quality approval or a runtime deployment. Model files and checkpoints remain ignored.

The run report lists unavailable artifacts and names the evaluated GGUF. Only a
matching local evaluation report supplies metrics. An absent report means this
console has no results for that run. It cannot rule out separate offline tests.
The console checks names and GGUF headers, not weight identity or deployment.

Open [服务](http://127.0.0.1:8778/?page=service) to inspect actual disk space,
current storage and managed or external companion services. The page can request
a graceful stop. The local service must be running for the browser to connect.
The 训练前检查 action checks the saved configuration and output volume without
starting an optimization. Starting, resuming and retrying export require confirmation.

The optional accounting.limitBytes caps current managed datasets and snapshots,
the Trainer runtime directory and evaluation reports. Leave space for the next
operation and the 8 MB allowance. Files already deleted and unrelated directories
do not consume the allowance. Old ledger contents are never read or reset. The
ledger file itself consumes its physical file size in the runtime directory.
Service files and each training run have their own size limits. Every destination
volume must retain reserveBytes. A failed admission is reported at the operation
and checked again on retry. It cannot permanently disable the console.

## Task configuration

- Core: [`screening.properties`](../veto-core/training/screening.properties).
- Secret: [`secret.properties`](../veto-secret-protection/training/secret.properties).

Paths resolve from the repository root. Set `python` to an interpreter with
[`python/requirements.txt`](python/requirements.txt) installed, and `llama.cpp` to
a directory containing `convert_hf_to_gguf.py`. `llama-quantize` must be in that
directory, its build directory, or `PATH`. The checked-in interpreter path targets
the existing Windows environment; use a local properties file on other hosts.
Choose a new `output.directory` for each run.

Prepare data with the task owner's tools before training. Core's
`prepare_screening_data.py --output-dir <new-directory>` produces structured candidate
annotations. Export each split with `:veto-core:screeningSft
-PscreeningSftInput=<annotations.jsonl> -PscreeningSftOutput=<new-compiled.jsonl>`;
this uses the same prompt builder as the production screening provider. Set Core's
`training.data` and `validation.data` to those exported files and use `prompt.format=raw`
with context 2048. The instruction/output storage fields contain the complete compiled
prompt and existing target; the trainer and HF evaluator add no instruction/chat wrapper.
The exporter refuses replacement or partial publication and bounds each file to 20 MB.
Core's scenario-disjoint evaluation measures label accuracy; HF results alone do not
establish GGUF runtime quality. Secret's
`prepare_agent_data.py` cleans and annotates the source corpus, and
`:veto-secret-protection:secretSft` exports native tool conversations with the
production-compiled prompt and schema. `evaluate_agent.py` scores recorded native
tool calls against that export, including visibility and completion. Each task
owns validation and evaluation.
Training and validation files must differ; keep final test data out of training
and checkpoint selection.

Native-tool training keeps the full conversation but projects vocabulary logits
only where the next token is supervised. This preserves causal loss and gradients
while reducing long-context memory use. It requires a model supporting
`logits_to_keep` and aligned `shift_labels`; Qwen2 is covered by the tests.
Worker logs include monotonic per-microbatch timing and CPU token metadata without
adding CUDA synchronization. Independent watchdogs report slow boundaries and no
progress, including preparation, validation batches and post-microbatch optimizer waits. Validation
reports a separate completed-sample counter and its actual row/token location;
it never advances optimizer steps. Configure
`VETO_SLOW_STEP_SECONDS` (default 120) and `VETO_NO_PROGRESS_SECONDS` (default 600);
require `0 < slow < no-progress`. These reports do not advance training counters
or diagnose GPU TDR. Normal training does not enable `CUDA_LAUNCH_BLOCKING` or
per-step synchronization.

`runtime-diagnostics.jsonl` retains exception type, original message, traceback
and exception chain, run/step/micro-step, numeric split-row IDs, token length and
last phase. CUDA codes remain explicitly unknown unless the exception exposes
one. Sample bodies are not logged. The console enables native Python fault output
and retains launcher failure evidence, exit codes and Windows Job memory peaks.
Job committed-memory limits and reported peaks are distinct from GPU VRAM; an
allocation can fail while the CUDA error still reports free device memory.

Windows event monitoring establishes a start cursor and checks new System events
independently of the training thread. Historical records remain separate. Driver
events retain event/discovery times, provider, event/record IDs, message and XML.
Unavailable formatted text is explicit; original EventData/UserData and XML remain
available as evidence without inventing a Windows description or CUDA code;
permission/read/shutdown failures are visible as unavailable or incomplete. Event-read
timeouts receive at most three attempts with the same cursor and interruptible 2/4-second
backoff. Successful reading reports recovery while preserving the earlier incomplete
interval; cursor gaps are still checked and records are deduplicated. Permission and
other read failures do not retry, and three timeouts leave monitoring visibly unavailable.
Shutdown stops scheduling reads and gives any pending query its normal 20-second
budget plus a two-second cleanup margin. The last batch is recorded before the
monitor ends. A real query failure or an exceeded shutdown deadline remains visible.
These retries never restart training or attribute a Windows event to CUDA.
The manager decodes structured records when concurrent console writes share a line;
plain prefixes, suffixes and adjacent records cannot silently hide an exception.
Undecodable diagnostic markers explicitly report incomplete stdout monitoring, and
the original bounded console log and diagnostic evidence remain available.
`nvlddmkm` Event 153 is a driver event, not CUDA 153, Linux Xid 153 or proof of TDR,
hardware damage or attribution to this worker. It does not trigger automatic
termination, configuration changes or retries. Failed in-memory state is not a
resume point; verified complete checkpoints remain available.

On Windows, pretrained safetensors use owned CPU buffers through the `pread`
backend (safetensors >= 0.8), avoiding the observed mapped-storage slicing fault.
Both model and configuration names retain the actual source for adapter metadata.
This requires host committed-memory headroom in addition to VRAM. Qwen2 training
on CUDA builds without Flash Attention uses explicit KV heads and the efficient
SDPA kernel; unsupported kernels fail visibly instead of silently using the
quadratic-memory math path. Merge/export reloads a standard fresh base model.

```text
./gradlew :veto-core:trainModel
./gradlew :veto-secret-protection:trainModel
```

Use `-PtrainingConfig=<properties-file>` to select another configuration.
Set `action=pause` to request a pause of that configuration's `output.directory`.
Set `action=resume` and `resume.checkpoint=<checkpoint-directory>` to continue it;
omit `action` or use `action=train` for a fresh run. Use `action=export` after a
failed merge/conversion to reuse completed outputs without training. Keep all
other task settings unchanged on resume/export. These actions are shared by both
Gradle training tasks. Train/resume perform real optimization; export does not.
The two tasks share `TrainingCli`, `PythonModelTrainer`, `train.py`, `export.py`
and `convert_to_gguf.py`; they retain separate
datasets, prompt formats and model names. Weights and checkpoints stay in ignored
model directories and must not enter Git or Git LFS.

## Verification

`./gradlew :veto-training:test` exercises both task configurations with real fixture
subprocesses, including failure, timeout, cancellation and artifact isolation.
It does not train a model. Python unit tests run with
`python -B -m unittest discover -s veto-training/python` from the repository root.

Run the Trainer service tests from the repository root with
`python -B veto-training/service/run_tests.py`. The configured PostgreSQL role
needs `CREATEDB`. The runner creates a separate database for each invocation and
drops it after the tests. Add `-k test_name` to run a focused subset.
Run the data preparation suite with the same isolated test runner and
`-s veto-secret-protection/training`.

Trainer UI uses Vue 3 + Focess UI, with labeled actions and a persisted light/dark choice. Run details hide artifacts whose files no longer exist and use current recovery state instead of stale historical prose. In `veto-training/service/web`, run `npm ci`, `npm test`, and `npm run build` before starting the service. The service serves `web/dist` at port 8778; Node is needed for builds, not at runtime. Task removal retains run history and model files.

The Model page uses one Add Model dialog for Hugging Face downloads and existing local content, with pause/resume, automatic registration and task/run references. Downloads pin a repository revision; optional access tokens are held only by the active worker. Models used by tasks remain removable; the confirmation names affected tasks and requires a replacement before future save/start. Every removal permanently deletes the actual model after a full-path warning, including the complete Hugging Face cache entry. New tasks select registered trainable models by name and must use a managed dataset. Dataset management owns JSONL import and the prompt format; task forms contain no JSONL/path source controls.

Create Task offers Core intent and Secret templates from host configuration, resolves cached base models locally, and preserves each task's prompt format and model name. Every task requires a user-selected output directory; each run creates and freezes a unique child path, shown before start and in run details. Edit changes future runs only. Save validates settings; start automatically verifies model/runtime and input files. Core additionally checks all labels and train/validation overlap within 20 MB per split. These checks do not load the model, measure quality, or guarantee GPU capacity. Completed GGUF/merged outputs appear in the run and Model page; activation in Core is separate from training. Runs expose logs, pause/save, checkpoint resume, immediate stop, and reversible archiving.

The Dataset page manages sharded JSONL files under ignored `work/training-datasets`, split at 1,000 records or 32 MB. Create, rename or archive a dataset, upload or import JSONL, browse and edit one record at a time, assign train/validation/test splits, and enable/disable or permanently delete files. Instruction records use structured instruction/output fields; native-tool records expose message roles/content and JSON tool arguments/definitions. Prose renders as Markdown with headings, lists, GFM tables, quotes, links and fenced code; raw HTML and automatic remote images are disabled. JSON text and tool schemas use syntax colors, and long messages collapse by default. Full-record JSON remains available, while each message has its own raw/rendered MUI toggle: system uses Markdown, user starts with the complete raw JSON message and offers Markdown content rendering, assistant uses JSON/native tool-call cards, and empty assistant content without a tool_calls property displays a no-call state. The structured editor adds/removes messages, tool definitions and assistant calls. Back to View keeps the record dialog open and confirms discarded edits inline; canonical comparison prevents an add-then-delete from prompting. Role cards use compact outlined badges, the reading label is 阅读, and tool definitions/calls also have independent reading/raw views. Native datasets can group identical tool definitions and update them asynchronously with progress, atomic publication and concurrent-write rejection. Native managed dataset version 5 stores full tool definitions once in dataset.json and tool_refs names in each record; users can add dataset-level definitions through the UI without editing files; record view/edit exposes reference chips, imports normalize definitions, and task snapshots expand references into full native tools. Invalid JSON, unknown references and malformed native conversations are rejected before publication. Selecting a dataset for a task publishes a fixed snapshot of enabled files automatically; no manual snapshot or recycle-bin action remains. Import preserves source files; record edits and other changes never alter existing run inputs. Search matches file names.

### Create a training copy in the browser

In **Datasets**, open an active native-tool dataset and choose **创建训练副本**. Enter the original user template, including its exact spaces and line breaks around a single `{{input}}` slot. Use the slot by itself to keep the entire message. Enter the fixed instruction to append to the existing first system message. Preview checks the enabled training and validation files and displays the first resulting pair. Review both messages and counts, then create the copy. Any template mismatch stops the operation. The copy has a new identity and excludes test and disabled files.

Select the new copy on the task form. Saving creates its immutable training snapshot. Check the recipe and explicitly start training. In the evaluation plan, apply the same system instructions and input layout to raw test data. When the user message already has line numbers, avoid adding another set. The copy operation preserves tool definitions, calls, receipts, end messages and supervision scope.

To compare two evaluations, select the reference report and click **设为基准**. Switch to the second report on the same page. The scores include the baseline numerators and denominators. Use **新增匹配** and **不再匹配** to review changed rows. This compares original matches independently of manual reviews. Both reports need matching test data, input rendering, tool definitions and judging settings. **取消对比** or leaving the page clears the baseline.
