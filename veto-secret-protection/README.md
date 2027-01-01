# Secret protection plugin

The plugin processes user input and tool results before they enter the primary
Agent context. It creates a child Agent with the host-managed local provider,
its own prompt and the ordinary `import_credential` tool. Other Agent contexts
are not intercepted by this plugin.

The frozen local model proposes a selection. The owner sees its one-based line
and column range in Veto. Each proposal has three choices, including when a
tool returned the text. A saved tool grant cannot make this choice.

| Choice | What Veto publishes | Where the value lives |
| --- | --- | --- |
| Temporary | A session reference beginning with `s_` | In memory for this user and session, until session removal, logout or runtime shutdown |
| Permanent | A vault reference beginning with `cred_` | An encrypted note for this user, usable in other sessions |
| Decline | `[REDACTED]` at each occurrence | No new credential or usable reference |

Declining a new import leaves earlier saves unchanged. A cancelled or invalid
approval cannot authorize a save. Use **Copy reference** on a permanent marker
to paste it in another conversation. This copies only the opaque marker. The
owner's inline reveal is limited to live capture context.

Saving alone never authorizes a model to read the value. An explicit
`read_credential` call needs its own approval and an eligible public import
in the original owner and agent scope. Successful reads skip Secret processing
only while their content remains unchanged.

After a successful, settled model turn, the plugin checks the original text
for complete private-key PEM blocks, Basic and Bearer authorization headers,
line-leading Bearer tokens and explicit credential assignments such as
`api_key`, `access_token`, `client_secret` and `password`. It combines the
matches with the model's selections and previously known values before sending
text onward. This also covers a whole key when the model selected only its body.
The rules do not classify bare hashes or ordinary certificates by shape.

An exact vault receipt keeps its existing reference. A rule-only match becomes
an owner-, session- and agent-scoped temporary reference, viewable by the owner
through the plugin for up to 30 minutes. It cannot authorize a model read or
write to the vault. Literal examples may match. Unlabelled values and unfamiliar
formats may still be missed. Measure model exact-value recall (target 90%),
combined masking, false positives and completed vault imports separately.

### Using a protected reference in a tool

Pass a complete `[SECRET_REF:…]` marker or its bare `cred_` or `s_` identifier
as `credentialRef` to `read_github_repository`. Approval covers the exact
repository and a single authenticated request to the GitHub API. Declining
makes no request. The host does not substitute references inside ordinary
arguments, URLs, commands or messages.

A credential assigned to another service cannot be used for GitHub. If no
service was specified, the owner can authorize the declared service per call.
Permanent vault references require the same user's unlocked vault. Notes
marked local without a permanent decision stay local. Temporary saves require
the same session. Rule-only captures also require the original agent and
expire after 30 minutes. Promotion or removal revokes the temporary ID.
Service use never grants model access to plaintext.

Native network tools opt in by declaring one string component with
`@CredentialReference(service = "github")` and validating its entire format
with `@StringConstraint(pattern = CredentialReference.PATTERN)`. Call
`openCredential("credentialRef")` on the invocation capability. The service
comes from the screened declaration. Keep the destination fixed, filter
reflections, and consume the character array synchronously. Plugin code with
this capability is trusted to enforce the service destination and to avoid
logging or retaining the value.

The plugin uses the existing Agent, tool execution, HITL and cancellation paths.
Missing local inference or incomplete processing cancels publication instead of
passing the original text to the primary model.

The Secret model is bound to the Secret Protection plugin. The plugin selects
the local model, prompt, tools and receipt format for its child Agent. The
primary Agent and gateway intent classifier have independent model settings.
Training or exporting a model in Veto Trainer leaves the plugin binding intact.

Operators can set `veto.plugins.configuration[top.focess.secret-protection].modelPath`
to an explicit local GGUF path. The default is `./models/veto-secret-agent.gguf`.
Set the sibling `invocation` option to `LOCAL_NATIVE` (the plugin default) for
the frozen locator. It consumes the complete plugin prompt, a numbered source
and native call/receipt pairs. Approval evidence remains in Veto history.
`STANDARD` includes normal agent and provider guidance and approval observations.
Changing the invocation changes model inputs. Verify a different pairing before use.

The selected plugin inspects proposed arguments, including nested JSON keys and
values, before publishing a batch. It blocks literal live candidate values and
misplaced references. A whole reference in the fixed authentication slot still
needs service checks and approval. A read is a separate request to expose text
to the model. The classifier does not establish human intent or recognize
arbitrary encodings, secrets never captured or values past retention.

Runtime integration passes its automated checks. The earlier extraction-only model
is not a validated model for this tool-calling workflow. Release assembly requires the new
model artifact and its verified checksum; model files remain outside Git.

Native SFT extraction records end at the assistant's exact import tool calls. A separate
completion record contains the successful calls and opaque receipts as context and targets an
empty assistant message with no `tool_calls`. It sets `assistant_loss` to `last` so replayed
calls and receipts receive no loss. Extraction records use `all`, the default for native-tool
records. No-credential inputs also target empty assistant content.
The public tool name is `import_credential` through the plugin's preferred-name contract;
the generated plugin-prefix alias is not used by the Agent, SFT data or evaluator.

The live tool and `secretSft` export use a flat, closed selection schema.
Location-only calls are private by default. Explicit public disclosure requires
host consent. Inline selections use identical boundary texts. Whole lines omit
both. A multi-line selection may supply just the partial first or last boundary.
One import covers all non-overlapping occurrences of an exact value. The
selector rejects mismatched boundaries and partial overlaps. Line numbers are the only transformation applied to the source.

After model settlement, unconfirmed long opaque identifiers with mixed case,
digits and varied characters receive temporary owner-scoped references. They
are not written to the vault. A reference can preserve equality for reasoning.
An ordinary tool receiving the marker does not gain plaintext access.

The frozen Qwen3.5-2B Q4_K_M snapshot has SHA-256
`330624dff9bff41b3723bcbea27a34360374b3e88eea873e526489d5ceff4b93`.
Verify that digest before reproducing the frozen test. Regenerate evaluation inputs from annotations after changing
the prompt or schema. Replaying an old JSONL file replays its old tool definition.

To build the synthetic supplement in a fresh ignored directory, run
`python -B veto-secret-protection/training/prepare_completion_supplement.py annotate <directory>`.
Use `:veto-secret-protection:secretSft` with `-PsecretSftInput=<directory>/annotations.jsonl`
and `-PsecretSftOutput=<directory>/native.jsonl`, then run the same Python command with
`assemble` in place of `annotate`. Import `train.jsonl` and `validation.jsonl` into a native-tool
dataset with their corresponding splits. Reserve `test.jsonl` for offline workflow evaluation.
Completion records model accepted private imports. The public import examples supervise
extraction, while disclosure approval still requires isolated host verification.

`training/prepare_completion_replay.py` prepares the separate pilot snapshot from the frozen
range-pilot inputs and the verified supplement. Run `annotate <pilot-directory> <supplement-directory>
<output-directory>`, export `replay-annotations.jsonl` to `replay-native.jsonl` with `secretSft`, and
run `assemble` with the same directories. The resulting `train.jsonl` and `validation.jsonl` include
the supplement and selected extraction replay. Keep both existing holdouts separate from them.

`training/run_agent_evaluation.py` uses stable simulated `cred_` UUIDs within
each sample. It replays each successful call as an assistant message immediately
followed by its tool result with the same call ID, including calls from one batch.
It stops on conflicting metadata or visibility for a repeated value, or a PUBLIC
proposal from tool output. The report's `receiptProtocol` must match the runner's
`RECEIPT_PROTOCOL` to resume a baseline. Check `byProposedCallCount` for the
zero, one and multiple call groups. Compare `validParameters`, `exactValues`,
`completed` and `exactWorkflows` within each group. A high
value recall can coexist with unfinished imports. Check `exactWorkflowRate`,
`falsePublicImports` and benign false alarms before considering a release. A
local comparison simulates tool results and does not verify actual vault writes
or the message received by the primary model.

Run `prepare_completion_supplement.py cohorts <directory>` on the verified fresh
holdout to create `holdout-cohorts.json`. Pass it as `--cohorts` to either evaluator
for separate ordinary, PEM, digest, single and dual import, and disclosure counts.
The cohort file contains only IDs and labels, and its digest is included in the report.

The local Qwen2.5 model uses its Hermes-style chat template to represent native tool calls.
This is not provider-enforced structured output; the host validates empty assistant content
for no-call completion. Template support and automated tests do not establish small-model
generation quality; that requires separate held-out model acceptance.

### Local selector and training inputs

The frozen locator sees the native `import_credential` function with required `startLine` and `endLine` and optional `startText` and `endText`. The host argument type additionally supports `visibility`, `service` and `label`. Those fields do not control retention. The host restricts service binding and disclosure separately.

The frozen system-instruction candidate used the numbered four-field dataset and a saved evaluation plan. For reproduction, use the system message from that plan revision, including its final instruction about untrusted source data. The user message contains only numbered source, with no field hints.

Run `python -B veto-secret-protection/training/prepare_full_selections.py <new-directory>` on the verified source corpus. Use `--split test` to prepare just the holdout. The converter applies the plugin prompt and line numbering once. Each split has the same tool definition, selection arguments, linked receipts and final stop. Import the files into one native-tool dataset under their respective splits. Training consumes only train and validation.

In the evaluation editor choose the test split, leave the system override empty, keep `{{input}}`, disable numbering, set rendering rules to `{}` and select dataset tools. Upload [the Python judge](../config/selection-judge.py) and use `cred_` for simulated receipts. The judge removes exactly one sequential line prefix and resolves both annotated and predicted calls against the same text. No target or receipt goes into the initial request.
