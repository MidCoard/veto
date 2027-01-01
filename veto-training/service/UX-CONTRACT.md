# Trainer interactions

FButton, FInput, FSelect and FDialog own controls and focus behavior.
Vue preserves form drafts and disclosure state across polling. Snapshot refresh
runs every 5 seconds while visible. Offline/stale actions fail without automatic
mutation retries. Keep real errors visible, no routine connection banners. Desktop
uses compact top navigation and grouped lists; narrow screens stack. Veto's 8px
thin scrollbar is shared by document, dialogs, tables and dropdowns. Menus use compact elevated popovers with visible selection. Buttons, navigation, rows and status chips have distinct hover/focus/semantic color states in both themes. Preserve keyboard focus.

Create saves a recipe without training and uses scoped reserve checks to avoid full-tree scan latency. Task forms use sample-reader section styling. Polling retains the Vue tree only when the complete snapshot is unchanged, so live progress always renders. Show the worker's counters in their own units. Data preparation and validation count samples, training counts optimizer steps, and export counts tensors. Keep merge progress indeterminate until the converter reports a total. Only registered artifacts indicate completion. Editing a task preserves its frozen dataset snapshot until the user selects another dataset or explicitly adopts its current version. Training policy offers fixed epochs or dynamic early stopping with configurable maximum epochs and patience; the UI displays effective batch from micro-batch × accumulation. Start/resume require confirmation. Resume
uses its frozen run recipe. Pause is acknowledged only when the worker saves a
complete checkpoint. Remove deletes the task from the list, persists across service
restarts and retains historical runs, recipes, datasets and models. Active tasks
cannot be removed. Disabled profiles are omitted. Task and model lists and their run histories share search, paging and row styles. Expand a run to inspect its ID, output, logs and report. The archive offers recovery or confirmed permanent deletion. Keep the exact target visible during confirmation and refusal. Unsaved form dismissal requires discard confirmation.

| Capability | Canonical owner | Source of truth | Verification |
|---|---|---|---|
| Form | CreateTask / FInput | profiles.validate | Vue and service tests |
| Select/Listbox | FSelect | api.ts formats | keyboard/browser |
| CRUD | App / Manager.action | service state | Vue/service tests |
| Toast | FAlert inline | request result | failed mutation test |
| Scrollbar | document / FDialog | DESIGN.md | responsive browser |

Requests remain loopback-only, same-origin and CSRF/revision checked. Emotion uses
a per-document nonce for styles under CSP. Scripts remain same-origin only.

The Model tab uses one Add Model dialog with Hugging Face and existing-local sources. Both feed the same catalog with task/run references. Remove Model permanently deletes the actual model after a full-path irreversible warning, including complete Hub cache entries. Affected task names appear in the warning; tasks remain and need a replacement rather than blocking deletion. Completed registered downloads are hidden and GGUF is marked inference-only. Task deletion removes configuration only. Task forms always require an active managed dataset and contain no JSONL/path source controls. Query-string navigation preserves the selected page on reload.

CreateTask chooses an owner template (Core screening or Secret), preserves editable settings, and saves without launching. Model selection uses registered trainable model names rather than a directory input; local-path registration belongs to the Model page. Existing unregistered recipes remain readable. New tasks select a compatible managed dataset by default. Editing restores the managed dataset that owns the frozen snapshots, and template changes do not erase task names. Task forms contain no JSONL/path source controls. Managed datasets own their prompt format, so the independent format control is absent. Edit affects future runs only. Users configure each task's output directory; unique run children are shown before start and in details. Saving does not create output. Every start automatically validates files, target-volume reserve and runtime prerequisites. These checks do not claim model quality. Completed runs expose model artifacts and register them in Models; deployment is separate.

All task cards show cached train/validation nonblank JSONL record counts. Counting does not imply semantic validation. Automatic validation errors appear in the action dialog. Focess UI uses compact desktop controls, with visible keyboard focus.


Dataset management shards at 1,000 records or 32 MB and uses file-level split, enable/disable and confirmed permanent deletion. The Samples action opens one record with previous/next navigation, structured source editing, Markdown-rendered prose and syntax-colored JSON. A full-record JSON mode preserves complete inspection, while each message has an independent raw/rendered Focess UI toggle. The structured editor adds/removes tools, calls and messages. Dataset definitions are stored once in dataset.json; records store and display editable tool_refs references, with full native tools materialized only in training snapshots. Users can add a shared definition from the Dataset page without editing files. Roles are changed through reader-style clickable badges; the record back action is 返回. Back to View preserves the record dialog and confirms discard inline without a second dialog; an add followed by delete is unchanged and does not prompt. Role cards use compact tinted badges, semantic role accents and aligned header controls; bodies avoid nested panels and redundant labels. Filename and previous / editable-current / total / next controls share one record toolbar; Enter or blur jumps without a separate button. Editor fields avoid duplicate floating labels while retaining accessible names. Tool definitions and calls have independent 阅读/原文 views. Saving keeps the current record open with persisted-content feedback, and numeric record jump avoids repeated next clicks. System uses Markdown, user starts as the complete raw JSON message with optional Markdown content rendering, assistant uses JSON/native tool-call cards, and empty assistant content with no tool_calls property displays a no-call state; JSON text inside content is not a no-call convention. Every collapsed role has a preview, and the editor shares the reader's role accents, tinted headers and spacing. Markdown supports GFM tables and fenced code without raw HTML or automatic remote-image requests; invalid JSON or native-message structure blocks saving. Desktop tables keep all file actions and full status labels visible without horizontal scrolling; narrow-screen overflow stays inside the table. Tasks automatically snapshot enabled files; existing runs remain unchanged. Legacy recycled records migrate into disabled files. No manual snapshot or recycle-bin action remains. Reuse Focess UI dialogs and controls.

Dataset writes use per-dataset revision checks. Failed imports publish no partial files. New-sample input uses Focess UI multiline input; tables keep a readable minimum width within a local horizontal scroll region on narrow screens. Dataset budget checks preserve the global balance while scanning only the managed write scope.

Models supports Hub download, explicit pause/resume and automatic registration after complete download. Tokens are ephemeral, never stored in download metadata. Tasks may choose a managed dataset; save freezes train/validation exports. Runs expose bounded local logs, immediate stop, archive and restore. Dataset import accepts a browser file or a server path; archives retain samples and snapshots.

Completed runs use task names and only currently existing artifact filenames; deleted files are not shown as available. Full paths remain in model management and the output-directory disclosure. Hide redundant completed progress and empty resume sections. Training and validation loss remain distinct. Buttons use action labels, and the user's light/dark choice persists locally.

Retry export requires confirmation and never restarts optimization. It is available only with a complete merged model, saved adapter or optimization-finished checkpoint; such finished checkpoints never appear as ordinary resume choices. Keep retry failure in the run and logs. Ordinary dialogs and model references omit internal run IDs.

Pause pending/pausing states remain visible while numeric progress continues to arrive. Overall percentage counts completed optimizer steps, not a step that has only started. Phase transitions survive a full numeric-progress queue. A failed conversion remains retryable and cannot become completed merely because a partial GGUF file exists. Checkpoint retention preserves a verified recovery point when a newer save is interrupted.

RunDiagnostics owns incident progress wording. An alert's progress evidence takes precedence over startup/historical monitor records; only a newer timestamped progress_resumed observation can show resumed progress. Its header chip marks recovered progress on an active run while preserving the earlier warning and its tone. Recovered training progress never clears unavailable/incomplete monitoring. Terminal runs show that the process stopped. Preserve the original incident, unknown codes and monitor-coverage warnings in the same shared ContentSection.

Validation has its own completed-sample counter and progress bar, reused inside the existing run section. It never advances optimizer steps or overall training completion. A later optimizer step hides retained validation counts. Each validation batch updates the independent runtime monitor before/after prediction, with its actual numeric sample IDs and token length. If Windows cannot format event text, show that unavailability and preserved EventData/XML rather than a fabricated message.

## 2026-11-13 Trainer run workspace redesign (user directed; implementing)
Replace cramped run detail with a spacious primary run workspace, readable metric cells, a distinct checkpoint area and persistent diagnostics. Preserve Focess UI themes, confirmation, snapshot polling, start/pause/resume behavior and model/data screens. Use browser-only automation with no desktop input; no further training authorized. Runtime theme main.tsx remains token owner. Verify Vue tests, TypeScript/build and rendered desktop/mobile without mutating real runs.

2026-11-13 trainer workspace implementation verified: larger responsive run area, readable metric cells, emphasized pause/resume and persistent RunDiagnostics with original evidence, explicit unknown/unavailable states, and resumed progress retaining the incident. React 38 tests, TypeScript, production build, strict premium audit and diff whitespace checks pass. Build reports a 753 kB bundle warning. Browser-only desktop light/dark, logs and saved checkpoint verified on 8779 without desktop control or new training; mobile browser remains unverified. Prior backend gate failures remain documented; backend code unchanged by this UI pass. Evidence: work/tmp/trainer-ui-redesign/{final.png,desktop.png,frontend-gate.log,ui-audit.json,verification.json}.

## 2026-11-13 User rejects visual inconsistency (correction in progress)
Restore the established compact shell and shared tinted-header/outlined-body section treatment across forms, run detail and diagnostics. Remove oversized run title, dashboard metric cards and forced empty height. Retain diagnostics and existing controls. Browser-only verification, no training. This supersedes the earlier oversized workspace treatment.

2026-11-13 consistency correction verified: restored compact original shell, removed oversized title/metric tiles/forced height, and extracted the existing form section styling into ContentSection shared by forms, run status and diagnostics. Existing sample reader styling is the reference. React 38 tests, TypeScript, production build, strict UI audit and diff checks pass; live desktop light/dark rendering verified on 8779 using browser-only operations. No new training. Prior backend failures and mobile-browser verification gap remain unchanged. Evidence: work/tmp/trainer-ui-consistency/{gate.log,audit.json,dark.png,light.png}.

Windows event-read timeouts receive at most three attempts with the same cursor; each failure stays visible as incomplete evidence. Explicit reader recovery never clears the earlier incident or a fatal training failure. Permission failures do not retry. Active incomplete text describes a monitoring gap rather than implying the training process has exited.

Completed runs show a compact training report and a separate model-effect assessment. Use terminal-checkpoint validation history to identify which weights were exported. The assessment starts as unrun, shows offline sample progress when available, and displays paired export/base results only after both evaluations finish. Never imply quality approval from loss or artifact registration.

## Export history and read-only recovery

Keep available run files and currently unavailable filenames separate. A missing
report, invalid report and unavailable evaluated file each have their own
explanation. Name the evaluated file, surface false public classifications and
only compare against a completed baseline. The historical export state does
not describe runtime deployment or approval.


## Browser operations and storage

Use the service page for current capacity, per-volume free bytes, companion status and
confirmed shutdown. Preserve entry to logs, inspection and recovery after an admission
failure. Measure retained managed files at each admission and on refresh. Ignore
historical growth and shared roots. Never silently raise limits or rewrite the old ledger.
The task check uses the same profile and destination checks as starting. It does not
start a worker. Confirm training, pause, recovery and export through the task page.

The evaluation page uses the registered asset ID, CSRF and current state revision.
The operator selects a versioned judge and labelled split. The host validates both, launches a bounded
job, reports progress, and publishes a validated report by atomic replacement. A
cancelled, failed or incomplete run leaves the previous completed report intact.
The current report is independent of each historical run's comparison.

The Python editor and UTF-8 .py import share one draft. Trial accepts an array of
assistant choices and saves nothing. Show syntax and runtime errors separately
from a failed verdict. Keep edits on failure and clear stale previews on change.
Show the source, API and runtime recorded by a Python report. Only compare
compatible settings and identical scripts. Verdict-only rows have no comparison
counts. Display comparison items separately when they do not align with calls.
Review overrides are separate from the plan and recorded evidence. The pass count
uses the saved rules and manual reviews. Accuracy, precision and recall keep the
original selection counts. Each row opens its own evidence and review dialog.
Compare the plan reference with recorded assistant responses. For recorded Python references
show only the expected calls under 方案参考输出. An empty list requires no calls.
Number only recorded model turns. Keep the
dataset's original calls and tool receipts under 数据集原始标注. For other judges
the original dataset messages are the reference. Indicate a failed conversion
without substituting the original tool as a valid plan response.
Preserve arguments, roles, order and empty replies. Identify tool receipts as
context. Only identical, complete assistant sequences can share a column.
Keep judge values and outcomes under 判题详情. Switch between all request
messages, the complete request for that round and the original sample. Explain when an older
report has no model output, including the case where it recorded zero calls.
Use judge and review revisions for saving. A failed save keeps the draft, and
closing a modified draft asks for confirmation. Read-only users can inspect rows.

Keep simulated receipt settings with the tools. Show them whenever the selected
source can supply tools. Keep a single report settings disclosure.
Show the saved comparator and bindings. Its expandable parameters use the
same effective settings as baseline comparison. Keep tool replay independent.
Do not infer whether a call was necessary from an empty target set. Omit
explanations of inactive settings and hypothetical changes. Show rule failures and changed
manual results separately when they differ from raw match counts. Paired
comparisons ignore inactive controls and use server-provided match flags.

Display independent run metrics in producer order, showing paired values under the same label even when the baseline order differs. Only an explicit exported warning flag triggers its alert. Archived rows expose the original reference output without deriving comparison items from unknown tool arguments.

## Counts and disclosure

Keep counts adjacent to their labels. Use layout spacing for related facts and preserve punctuation inside user data. Expandable sections use Focess icons, one per control. Verify Enter and Space, open state, focus after refresh and narrow layouts. Catalog search covers all entries before pagination. Sort managed datasets by name with a stable ID tie-breaker. Keep the same ordering in the training and evaluation pickers. Filter by stable IDs and paths as well as visible labels. Keep active downloads available while browsing the rest of the history.

Use FSelect for short fixed lists. For catalogs longer than a page, open a searchable Focess popover at the current selection, page through the results and commit only the chosen identity. Escape returns to the trigger. Page numbers start at one on screen. Enter jumps to a page without submitting the containing form.

Keep file search results tied to the latest query, and offer retry after a failed read. Apply review filters to the original row numbers, including after a page jump. On narrow screens keep the review action and verdict together, with counts on the following line.
