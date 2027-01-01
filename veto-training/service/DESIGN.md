# Trainer UI

Vue 3 and @focess/ui own this standalone training console. The shared theme lives
in web/src/trainer.css. FNav links open the five views. Form controls, dialogs,
progress, disclosure and segmented choices use Focess UI. Run history and details
share a responsive workspace. Narrow screens stack.

No redundant branding or instructional banners. Interactive controls have distinct hover/focus states, selected navigation uses an accent bar, semantic status chips use restrained color, and dialogs retain elevation. Long paths remain readable without
inflating list rows. Python serves the Vite build from `web/dist`; training remains in
independent processes. Main Veto UI is outside this migration milestone.

The Model tab has one Add Model dialog for Hugging Face downloads and existing local content; both feed the same catalog and retain task/run references. Remove Model permanently deletes the actual model after full-path irreversible confirmation, including complete Hub cache entries. Bound tasks remain listed in the warning and need a replacement model; they do not block deletion. Completed registered downloads are hidden, and GGUF is inference-only. Task deletion removes configuration only. CreateTask selects registered models and active managed datasets only. Dataset paths and JSONL source selection are not task-form controls; JSONL import belongs to Dataset management. Query-string navigation preserves the selected page on reload.

Profile saves reserve 100 KB of current service capacity; training launch retains full checks. CreateTask uses sectioned Paper/tinted headers and accessible labels/placeholders consistent with the sample reader. No-op polling compares complete snapshots so unchanged revisions do not hide live progress. The service supervisor captures bounded process output and exit codes and restarts failures with persistent capped backoff. Epoch-start events include max_steps, batch size, accumulation, effective batch and learning rate so the UI can show 0% before the first optimizer log. Training and export are separate progress stages: training percentage never represents a usable artifact. The UI switches to merge/GGUF export progress with an indeterminate state until converter tensor counts arrive, then shows actual current/total tensor progress. Only completed artifact registration displays 全部完成 ·100%. CreateTask chooses an owner template (Core screening or Secret), preserves editable settings, and saves without launching. It selects registered trainable models by display name; other local models are registered on the Model page first. Existing unregistered recipes remain usable, while GGUF is not trainable. New tasks default to an active managed dataset compatible with the owner template. Managed-dataset selection is restored from frozen snapshots when editing, and template changes preserve user-entered task names. Task forms have no JSONL/path source controls. A selected managed dataset owns the prompt format; no independent format selector remains active. Edit affects future runs only. Each task requires a user-selected output directory; runs create unique children there without a hard-coded repository model path. The path appears in start confirmation and run details, with target-volume checks. Saving validates fields without creating output; every start automatically validates files and runtime prerequisites. These checks do not claim model quality. Completed runs expose model artifacts and register them in Models; deployment is separate.

All task cards show cached train/validation nonblank JSONL record counts. Counting does not imply semantic validation. Automatic validation errors appear in the action dialog. Focess UI uses compact desktop controls, with visible keyboard focus.


Dataset management shards JSONL files at 1,000 records or 32 MB, with file-level split, enable/disable and permanent deletion. A bounded record dialog navigates one record at a time, renders instruction/output and message content with react-markdown/remark-gfm, and edits source text and tool arguments without whole-record JSON editing. Every record offers a full JSON inspection mode, and each role message has its own raw/rendered switch using compact Focess UI toggles: system defaults to Markdown, user to the complete raw JSON message with optional Markdown content rendering, and assistant to JSON/native tool-call cards. The structured editor can add/remove messages, tool definitions and assistant calls. Native dataset version 5 stores unique full tool definitions in dataset.json and tool_refs names in each record. Record view/editor exposes editable references; native imports normalize definitions into the manifest, and snapshot export expands references into full native tools. Definition editing changes only the manifest atomically and preserves tool names so references/calls cannot diverge. Dataset-level add_definition creates a validated definition with zero initial references through a revision-checked atomic manifest write. Editor roles use clickable reader-style badges. Back to View keeps the record dialog open and uses inline discard confirmation instead of a nested dialog. Dirty state compares canonical record content, so add-then-delete does not prompt. Role cards use compact tinted badges and semantic role accents, the rendered label is 阅读, and tool definitions/calls also have independent reading/raw views. Message chrome uses a single tinted header with badge, toggle and explicit expand/collapse controls rather than a crowded Accordion arrow; message bodies avoid redundant nested panels and captions. Filename and a compact previous / editable-current / total / next pager form one quiet record toolbar, with Enter/blur navigation and no separate jump button. Editor fields use accessible names, placeholders and section captions rather than duplicate floating labels. Saving keeps the record dialog open, refreshes the persisted record and shows its file. Numeric record-number jump complements previous/next navigation. An assistant with empty content and no tool_calls property displays a concise no-call state; the obsolete JSON-text empty-call shape is rejected and current managed native shards migrate atomically without changing frozen exports. Every collapsed role shows a content or call preview. The structured editor uses the same role accents, tinted headers and spacing as the reader. Markdown source, tool definitions and unknown fields remain inspectable. Headings, lists, tables, quotes and fenced code use compact Focess UI styling; raw HTML and automatic remote images are disabled. JSON object/array text and tool schemas retain syntax-colored JSON. Record updates validate native message structure and publish a replacement shard with an atomic manifest revision. The table uses fixed proportional columns at desktop widths so file actions and status labels remain visible without horizontal scrolling; narrow screens retain contained table scrolling. Training policy supports fixed epochs (early.stopping.patience=0) and dynamic early stopping (positive consecutive non-improving epochs). Patience is propagated through service/Java/Python, included in checkpoint signatures and logs, and dynamic-only in the task UI. The UI shows micro-batch × accumulation = effective batch. Saving a task automatically creates a fixed snapshot of enabled files; existing runs remain unchanged. Legacy and oversized current stores migrate through journaled staging, retaining recycled records in disabled files. No manual snapshot or recycle-bin action remains. Reuse Focess UI dialogs and controls.

Models supports Hub download, explicit pause/resume and automatic registration after complete download. Tokens are ephemeral, never stored in download metadata. Tasks may choose a managed dataset; save freezes train/validation exports. Runs expose bounded local logs, immediate stop, archive and restore. Dataset import accepts a browser file or a server path; archives retain samples and snapshots.

Completed runs show human task names and currently existing artifact filenames only; deleted files are not presented as available results. Full paths remain in model management and the output-directory disclosure. Hide the completed progress bar, repeated completion message and empty resume section; keep training and validation loss separate. Failed/interrupted records without recovery use concise current-state text rather than stale historical prose. Buttons use action labels, and a persisted light/dark choice uses Veto-compatible tokens.

Failed or interrupted exports expose retry only when a complete merged model, saved adapter or optimization-finished checkpoint exists. Export never reruns optimization; finished checkpoints are export sources, not ordinary resume inputs. Explicit conversion retry replaces only the current run's expected partial GGUF outputs. Ordinary confirmations and asset references use task/run names rather than internal run IDs.

Run lifecycle transitions and numeric metrics are independent: progress events cannot change pause_pending or pausing back to running, and late events from a previous launch are ignored. Lifecycle events are never dropped behind numeric progress; bounded queues coalesce only superseded metrics. current_step and completed_step are separate so an in-flight step is not counted as complete. A new checkpoint is checksummed and marked complete before bounded retention removes an older complete checkpoint; an interrupted save cannot delete the last valid recovery point. GGUF converter and quantizer write bounded temporary files and publish final filenames only after successful exit and nonempty-output validation. Export completion requires a successful current conversion, never the mere presence of a partial GGUF left by a failed attempt.

Microbatch diagnostics record monotonic wall/process/thread timing and CPU collator token metadata without adding CUDA synchronization. The independent watchdog reports slow steps and no progress at configurable boundaries (defaults 120/600 seconds); these observations are not a GPU TDR diagnosis. Training and validation batches both update its location/heartbeat. Validation reuses the run section's sample counter and progress bar without advancing optimizer counts. Diagnostic events never advance UI step counters. RunDiagnostics uses the incident's progress evidence unless a newer timestamped progress-resumed observation exists; stopped runs never imply ongoing progress. Missing Windows formatted text is explicit, with original EventData/XML retained.

## 2026-11-13 Trainer run workspace redesign (user directed; implementing)
Replace cramped run detail with a spacious primary run workspace, readable metric cells, a distinct checkpoint area and persistent diagnostics. Preserve Focess UI themes, confirmation, snapshot polling, start/pause/resume behavior and model/data screens. Use browser-only automation with no desktop input; no further training authorized. Runtime theme main.tsx remains token owner. Verify Vue tests, TypeScript/build and rendered desktop/mobile without mutating real runs.

2026-11-13 trainer workspace implementation verified: larger responsive run area, readable metric cells, emphasized pause/resume and persistent RunDiagnostics with original evidence, explicit unknown/unavailable states, and resumed progress retaining the incident. React 38 tests, TypeScript, production build, strict premium audit and diff whitespace checks pass. Build reports a 753 kB bundle warning. Browser-only desktop light/dark, logs and saved checkpoint verified on 8779 without desktop control or new training; mobile browser remains unverified. Prior backend gate failures remain documented; backend code unchanged by this UI pass. Evidence: work/tmp/trainer-ui-redesign/{final.png,desktop.png,frontend-gate.log,ui-audit.json,verification.json}.

## 2026-11-13 User rejects visual inconsistency (correction in progress)
Restore the established compact shell and shared tinted-header/outlined-body section treatment across forms, run detail and diagnostics. Remove oversized run title, dashboard metric cards and forced empty height. Retain diagnostics and existing controls. Browser-only verification, no training. This supersedes the earlier oversized workspace treatment.

2026-11-13 consistency correction verified: restored compact original shell, removed oversized title/metric tiles/forced height, and extracted the existing form section styling into ContentSection shared by forms, run status and diagnostics. Existing sample reader styling is the reference. React 38 tests, TypeScript, production build, strict UI audit and diff checks pass; live desktop light/dark rendering verified on 8779 using browser-only operations. No new training. Prior backend failures and mobile-browser verification gap remain unchanged. Evidence: work/tmp/trainer-ui-consistency/{gate.log,audit.json,dark.png,light.png}.

Windows event-read timeouts receive at most three attempts with the same cursor; each failure stays visible as incomplete evidence. Explicit reader recovery never clears the earlier incident or a fatal training failure. Permission failures do not retry. Active incomplete text describes a monitoring gap rather than implying the training process has exited.

2026-11-15 user screenshot reports raw floating-point epoch1.6280000000000001 in run header. Format that header with the existing zh-CN Intl.NumberFormat maximum4 fractional digits used by metric cells, yielding1.628 without trailing zeros. Display only; preserve actual epoch/progress/model/checkpoint values, current layout and active training. Verify existing UI suite/type/build/audit and real read-only browser header.

Completed runs show a compact training report and a separate model-effect assessment. Use terminal-checkpoint validation history to identify which weights were exported. The assessment starts as unrun, shows offline sample progress when available, and displays paired export/base results only after both evaluations finish. Never imply quality approval from loss or artifact registration.


## Browser operations and storage

Use the service page for current capacity, per-volume free bytes, companion status and
confirmed shutdown. Preserve entry to logs, inspection and recovery after an admission
failure. Measure retained managed files at each admission and on refresh. Ignore
historical growth and shared roots. Never silently raise limits or rewrite the old ledger.
The task check uses the same profile and destination checks as starting. It does not
start a worker. Confirm training, pause, recovery and export through the task page.

### Storage and recovery

Use one PostgreSQL schema per resolved project root. The console shares the core
datasource by default. VETO_TRAINER_DSN selects a separate database when set.
Keep the database and project directory together in backups. A different checkout
path has its own schema. Keep this mapping stable during moves.

On startup, import tasks, runs, asset registrations, downloads and plans from the
original state files once per collection. Each import and its completion marker
commit together. The service keeps the input files intact. Mutations then write
PostgreSQL only. The original reviewed reports and their frozen decisions remain
readable. New manual decisions append to the database with a revision check.
Use the configured PostgreSQL role only in the console. Worker environments
exclude the connection override.

Managed dataset manifests publish after durable shard writes. Stage the SQL index
in the same operation. Reconcile an interrupted commit against the published
manifest on recovery or before serving a dirty dataset. A sample preview fetches
the row offset and the referenced definitions in their recorded order. Reference
sources are verified against their registered digest and row count before indexing.
The worker still receives a fully validated immutable split on evaluation start.
Models, recipes, logs, datasets and report evidence remain local files. The storage
page counts the managed filesystem roots. Database storage is administered separately.

GET /api/state provides service status, revision, run count and active transfer progress.
GET /api/records takes kind, optional owner, archived, q, selected and a one-based page.
PostgreSQL filters and orders each collection before projecting the requested page.
Literal search uses case-folded fields and bound parameters. Percent and underscore
are ordinary characters. Stable keys break ties. Counts and positions are SQL
aggregates. Only the current page and the explicitly selected record need presentation.
The response distinguishes count before filtering from total matches. A selected record
and its unfiltered page keep a picker stable outside the search results. Related tasks,
runs, validation scores, metrics, checkpoints and outputs load separately by owner.
The dataset tool_groups read also checks the dataset revision. Reading a sample does
not send the catalogue of tools. A new sample can bind to all tools at save time.

GET /api/selection-report returns aggregate metrics, filter counts and one case page.
Comparison and row lookup run before paging. Evidence stays behind /api/selection-case.
PostgreSQL stores report summaries, per-row scores and byte ranges for evidence.
Indexing checks the report identity on first read and after a source change. An
individual review checks the file version and the digest of the requested fragment.
The original file retains the input, expected response and actual model output.
Under the manager lock, evaluation/preview renders one
row, evaluation/save verifies the split and plan revision and evaluation/start binds a
registered GGUF to the saved plan and dataset revision. Each action uses CSRF and the
current service revision. A bounded local worker reads one temporary immutable input
snapshot, calls the same renderer as preview and evaluates the selected judge. Cancellation,
failure and restart retire staging files. A successful run publishes a validated report
by digest. Review revisions bind to that digest and row. The required saveDetails flag on a saved plan controls retention for every source.
Saved rows include the original source, initial messages, tools, request options, per-turn
additions, reference messages (targetMessages), judge labels (expectedValues)
and full assistant messages. Only the case endpoint exposes saved row details.
Preview and scoring share the reference split. An instruction record supplies
its output as an assistant message. A conversation retains all target turns
including tool receipts. Neither goes to the inference client. A missing target
sequence in a saved report can be recovered only after verifying the registered
dataset version, split, digest, row and prepared inputs and labels.

Python API v1 receives a separate request for each sandbox entry point.
The host uses the pinned CPython WASI guest in python_judge. Guest code sees
only the standard library and the current packet. The receipt validator receives
the request and proposed calls without targets. The host sends simulated receipts
only after approval. The judge receives original targets and recorded turns and
returns a verdict, optional comparison items, reason and optional reference calls.
Trial uses the supplied responses in order and never synthesizes a closing turn.
No user module runs on the host or while reading a report. The training converter
uses the same reference function and adds its own supervised stop.
With retention off, the worker transfers details through bounded shared memory.
The manager keeps the most recent completed evaluation's temporary rows until the next
success or restart. A failed replacement preserves them. The on-disk report retains
scores, plan and review metadata. Existing archive requests can be reconstructed only
from matching catalog materials and are labelled accordingly. No plan chooses an
executable, path or remote endpoint.
The current report is independent of each historical run's comparison.

### Native training copies

The dataset routes `derive_preview` and `derive` check the managed revision, activity, initial message roles and literal outer text. The preview never writes a dataset. Both paths use the same transform, holding the existing manager lock. The service only appends operator-supplied fixed instructions to the system role. Nothing taken from the source user message is interpolated into system. A fresh dataset ID and new shards preserve the split and order of every enabled file (train, validation and test), message content between the two fixed ends, tool references and targets. Stage the metadata last and rename the complete directory into place. Reject stale revisions and incomplete matches. Remove abandoned staging directories on service recovery. The ordinary task export takes the snapshot. Only train and validation feed optimization. Archived catalog sources are reserved for digest-verified report review and excluded from new plans.

Report and case verdicts share review_for. Built-in judges compare hit,
expected and actual counts before applying any completion requirement.
Python supplies the verdict independently of any optional matched pairs.
The host enforces index bounds and uniqueness. Manual disposition changes
the pass count only. An evaluation-v4 snapshot pins the script, API and runtime
and records pythonMatched and compared for Python cases. Case details hold
the optional reason, reference calls, returned comparison items and mapping.
Read-only archives retain their recorded decisions. See JUDGE.md and RENDERING.md.
Receipt prefixes apply to replay for every judge using tools.

### Evaluation ownership

The Python plan owns domain labels, resolution, comparison, and optional receipt validation. A pre-plan archive exposes original target messages after input verification. Missing comparison values stay unknown. Legacy field decoding retains recorded counts and never applies a boundary rule. Any frozen decision snapshot must match the report digest and include one verdict per row. Manual decisions remain independent.

An independent paired quality-evaluation.json uses the exported and baseline samples and metrics arrays. Each metric declares label, unit (rate or count), numeric value and an optional warning boolean. Only these four fields are public. Require the same labels and units on both sides and pair by label. The producer owns the meaning, thresholds and warning flags. A comparison needs no task-specific field names.

### Task identity and readiness

A new task uses its chosen host template for Python, conversion, timeout and artifact naming. Editing uses the saved recipe. Only the current trusted template supplies optional preflight.output.fields and preflight.group.field constraints. Preflight and start share the same validation. A registered dataset can be offered for editing only when both split paths and the export manifest identify it. Keep the existing snapshot until the user explicitly changes the binding.

Catalogs and histories have no item-count quotas. Creating, deriving, registering and restoring records use the same storage and execution checks regardless of list size. Pagination limits each response without dropping later matches. Every eligible checkpoint, exported model and validation result is included. The dataset manifest and individual records retain their byte budgets.

The evaluation snapshot determines the number of rows. Progress cannot move backwards or change that total. A report must contain exactly the declared number of rows. File, model context, inference turn, time and sandbox budgets still apply.

Model references identify each run by its immutable ID. The model and task views render the same run records, including the saved name, status and time.

Only archived managed datasets can be purged. POST datasets/{id}/purge requires a matching service revision, datasetRevision and confirmed=true. Block active use and references from tasks, frozen runs, saved plans and other registered sources. Verify file ownership before detaching the directory. Persist deletion intent bound to that directory before renaming it. Remove obsolete registrations, then remove the detached tree. Pending cleanup remains distinct from success and can resume after restart. External originals and stored reports are outside the deletion boundary.

Plan creation starts with a dataset and the user's settings. A historical renderer and tool definition stored under archive.input are read only for the matching archive digest. They are never offered for creating a plan.
