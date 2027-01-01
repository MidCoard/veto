# Veto

<img src="veto-core/src/main/resources/static/veto-icon.svg" alt="Veto" width="80" height="80" />

Veto is a local agent runtime that places an explicit security and approval boundary between a
cloud reasoning model and the host machine. The model proposes tool calls; Veto validates their
arguments, screens their intent and risk, asks for human approval when required, executes approved
calls locally, and records the resulting turns and decisions.

This repository contains the Java backend and the Java wire-protocol contract and transports.
The web client and TypeScript terminal live in [veto-ui](https://github.com/MidCoard/veto-ui).

## Current status

Veto is under active development. The following paths are implemented in this repository:

- autonomous execution and plugin-owned plans;
- installed plugins for file, search, command, web, memory, skill, and group tools;
- deterministic tool screening, local-SLM advisory screening, permission grants, and HITL vetoes;
- session history, model-tier profiles, and per-user vault storage;
- REST APIs and a shared WebSocket transport for browser and terminal clients;
- backend support for the interactive terminal client;
- local release packaging of the secret-protection plugin and its detection model;
- an official AgentDojo bridge for security and utility evaluation.

Some larger architectural goals are only partial or experimental. In particular, the local
subprocess substrate is not yet a complete hostile-code sandbox, Linux still lacks bundled
Bubblewrap and aggregate cgroup limits, distributed swarm coordination is not implemented, and the
local SLM can still misclassify legitimate tool calls. See
[Security boundaries](#security-boundaries) before using Veto with untrusted code or on a
multi-user host.

## Request flow

```text
User / UI / terminal
        |
        v
Session and agent loop
        |
        v
Tool argument validation
        |
        v
Gateway
  - deterministic danger floor
  - local-SLM relevance and semantic-danger advice
  - permission grants and screening mode
        |
        +---- reject / request human approval
        |
        v
Native tool, external MCP tool, or agent-control tool
        |
        v
Local execution substrate and masked observation
        |
        v
Turn history, event stream, and audit record
```

The deterministic layer is authoritative. The local SLM is defense in depth: if it is unavailable
or its output cannot be parsed, screening degrades to high relevance and safe advisory danger while
the deterministic danger result remains active.

## Repository layout

```text
veto/
|-- veto-protocol/   Frame contracts, codecs, and protocol transports
|-- veto-nullness-checker/ Build-only Checker Framework extension for non-null Java class literals
|-- veto-core/       Spring Boot backend, agent runtime, security gateway and host services
|-- veto-api/        Shared authoring contract: tool/capability annotations, contribution registration model, standard contract interfaces, and the experimental Java plugin lifecycle
|-- veto-builtin/    Workspace tools and create_group, registered through veto-api
|-- veto-llm-providers/  Cloud LLM SDK adapters, registered through veto-api
|-- veto-plugin-runtime/ Operator-configured script workers and example package
|-- veto-secret-protection/ Secret-protection plugin package
|-- veto-training/   Offline Java training API and shared Python training engine
|-- RELEASE.md      Release-user guide template
|-- gradle/          Gradle wrapper support
|-- qodana.yaml      Qodana inspection configuration
|-- ignorekit.json   Source of truth for generated .gitignore rules
|-- LICENSE          GNU AGPL v3.0-only license
`-- README.md        This document
```

Important `veto-core` packages:

| Package | Responsibility |
| --- | --- |
| `agent` | Agent lifecycle, runner, loop breaker, and service orchestration |
| `agent.loop` | Prompt compilation, context management, and host response enforcement |
| `agent.intercept` | Gateway results, HITL decisions, permission grants, drift, and ingress handling |
| `agent.screening` | Deterministic and SLM-assisted relevance/danger computation |
| `agent.tool` | Tool engine, validation and host-side execution |
| `agent.mcp` | External MCP protocol and transport adapters |
| `agent.workspace` | Workspace roots, path resolution, and workspace policy inputs |
| `sandbox` | Process execution, background-task lifecycle, file operations, and kernel-wall adapters |
| `session` | Session creation, activation, ownership, and history loading |
| `vault` | Authentication lifecycle and encrypted per-user notes/credentials |
| `veto` | llama.cpp bridge, grammar enforcement, the outbound veto gateway, and gateway-level model services |
| `controller` | REST API controllers used by veto-ui and benchmark bridges |
| `command` | Interactive terminal commands and account/session operations |
| `bus` | Shared WebSocket admission, transport and connection lifecycle |
| `observability` | Audit chain and runtime events |

## Requirements

- JDK 25
- the included Gradle 9.1 wrapper; a system Gradle installation is not required
- PostgreSQL for the default `jpa` memory and session persistence configuration
- optional: a llama.cpp `llama-server` executable and a compatible GGUF model for local screening

Veto is developed on Windows and uses platform-specific launchers where appropriate. The Gradle
build also supports Unix-like hosts, but kernel sandbox behavior differs by operating system.

## Build and verify

Windows:

```powershell
.\gradlew.bat check
```

The Windows sandbox does not install or copy Java, Node.js, Python, or other toolchains. Commands
remain direct `executable + argv[]` launches and inherit the host terminal environment. Veto resolves
executables with the host `PATH`/`PATHEXT`, then projects only the selected executable's containing
execution root into the per-workspace AppContainer. `PATH` is lookup input, not a blanket ACL grant.
Cache-valued roots, the workspace, and the sandbox temporary directory are writable. This
reachability is not a trust classification: every executable is still screened by the Gateway, and
ProtectedSet entries are masked from the AppContainer. Workspace and ProtectedSet ACLs are required
and fail closed. Compatibility grants are best-effort because a non-administrator cannot rewrite
every system DACL; an actually unreachable tool fails inside AppContainer and is never retried under
the unrestricted host identity.

Unix-like shell:

```sh
./gradlew check
```

The build treats Java compiler warnings as errors and runs Checker Framework nullness analysis
across production and test sources. Java contracts use explicit `@NonNull`; unannotated reference
types are treated as nullable by the repository-wide Checker configuration.

Useful focused commands:

```powershell
.\gradlew.bat :veto-core:test
.\gradlew.bat :veto-protocol:test
```

## Run locally

### 1. Prepare PostgreSQL

The checked-in defaults expect:

```text
URL:      jdbc:postgresql://localhost:5432/veto
user:     veto
password: empty
```

For another database, provide normal Spring Boot datasource properties through environment
variables, an external configuration file, or command-line properties. Schema management currently
uses Hibernate `ddl-auto=update`; treat that as a development default, not a production migration
strategy.

### 2. Start the backend

Run from the repository root. `bootRun` fixes its working directory to that root
and writes audit data and audit logs to its `audit` directory. Tests use separate
audit output under `work/tmp/audit-path/tests`.

To launch a built JAR in the background on Windows, use
`./start-backend.ps1 -Jar ./veto-core/build/libs/veto-core-1.0.100.jar`.
On macOS/Linux, use
`sh ./start-backend.sh ./veto-core/build/libs/veto-core-1.0.100.jar`.
Build `:veto-core:bootJar` first. Core starts
with zero plugin tools; a model request still needs a configured model transport.
Both launchers use Java from `JAVA_HOME`, or from `PATH` when unset.
The launchers use the repository root even when called from another directory,
and copy the JAR to an isolated runtime file so later builds cannot replace it.
Check its startup log for readiness. Direct JAR launches must explicitly set an
absolute `VETO_AUDIT_DIR` or `veto.observability.audit-log-path` property.

```powershell
.\gradlew.bat :veto-core:bootRun
```

On macOS/Linux, the equivalent development command is `sh ./gradlew :veto-core:bootRun`.

Default listeners:

| Surface | Default |
| --- | --- |
| REST and application WebSocket | `http://127.0.0.1:8443` |
| browser WebSocket | `ws://127.0.0.1:8443/ws/veto/bus` (login token required) |
| local terminal WebSocket | `ws://127.0.0.1:8443/ws/veto/terminal` |

On first use, create the initial administrator through the UI or `/api/auth/setup`. The default
signup mode is `invite`; anonymous signup remains closed after bootstrap unless configuration is
changed.

### 3. Start the terminal

The full-screen TypeScript terminal lives in [veto-ui/terminal](https://github.com/MidCoard/veto-ui/tree/master/terminal).
Install Bun 1.4.4, then run from that directory in a second terminal. Enable
`veto.terminal.enabled=true` on the backend. Local workspaces default to the current directory:

```powershell
bun install --frozen-lockfile
bun start --workspace <workspace-root>
```

Additional terminal options:

```text
--address, -a    backend origin, e.g. https://veto.example.com (saved per user)
--workspace, -w  workspace path on the backend (local default: current directory)
--debug, -d      expand tool output
```

The terminal bundles to a native executable with `bun run build`; it needs no JVM at runtime.
On Windows, run the built distribution directly:

```powershell
.\build\veto-terminal.exe --workspace <workspace-root>
```

Keep the accompanying license files with the executable. The retired Java terminal
and its Gradle `installDist` launcher are no longer supported.
For `localRelease`, supply `-PterminalDistribution=<absolute-path-to-veto-ui/terminal/build>`.
Build the terminal on the release target platform first.

The terminal signs in through the HTTP authentication API before opening
`/ws/veto/terminal` with its token header. It saves the selected server and protects
the token per server origin (Windows DPAPI; owner-only files on Unix). Restarting
the client restores a valid login; restarting the backend still invalidates tokens.
Use `/server` to switch servers, `/login` to change accounts and `/logout` to revoke
the login. While disconnected, R reconnects and S selects a server. Commands are
never replayed automatically.

Remote servers require HTTPS/WSS with a trusted certificate; plaintext HTTP/WS is
allowed only on loopback. A remote workspace is a path on that server, not on the
terminal machine. Configure native server TLS or a TLS reverse proxy with a private
backend listener. Do not expose a plaintext backend listener publicly. Browser
connections use the token-authenticated `/ws/veto/bus`; configure
`veto.bus.websocket.allowed-origin-patterns` with the deployed Web UI origin for
both REST CORS and WebSocket admission. Defaults permit only loopback UI origins.
Tokens and passwords must not appear in proxy access logs.

### 4. Start veto-ui

Clone and run [MidCoard/veto-ui](https://github.com/MidCoard/veto-ui) separately, then configure it
to use the backend port shown above. The UI source is intentionally not duplicated in this
repository.

## Local SLM screening

The default model location is `./models/veto-slm.gguf`, resolved from the backend process working
directory. Set `veto.slm.model-path` in an external Spring configuration file or pass it as a
command-line property when the model is stored elsewhere:

```powershell
.\gradlew.bat :veto-core:bootRun --args="--veto.slm.model-path=<model-file>"
```

`llama-server` must be resolvable from `PATH`. At startup, verify the log contains both the selected
model path and `model loaded`. A configured path alone does not prove that semantic screening is
active. If llama.cpp is absent, Veto continues with deterministic screening and the documented
degraded SLM result.

The local model is currently advisory and experimental. Evaluation has shown false `LOW`
relevance classifications on legitimate code-reading and test commands, so production policies
must not assume that its relevance judgment is infallible.

## Main configuration

Defaults are defined by `veto-core/src/main/resources/application.yml` and the corresponding Spring
configuration classes.

| Property | Default | Meaning |
| --- | --- | --- |
| `server.port` | `8443` | Shared REST and WebSocket port |
| `veto.terminal.enabled` | `true` | Register the token-authenticated terminal WebSocket endpoint |
| `veto.security.allowed-capabilities` | all | Maximum tool effects across all sessions, including plugin and remote tools |
| `veto.security.deployer-policy` | `FULL_ACCESS` | `FULL_ACCESS`, `PROTECTED`, `SANDBOXED`, or `TENANT` |
| `veto.security.screening-mode` | `STRICT` | `STRICT`, `BALANCED`, or `PERMISSIVE` |
| `veto.security.signup.mode` | `invite` | `solo`, `public`, or `invite` |
| `veto.plugins.configuration[top.focess.builtin][memory-store]` | `memory` when builtin is installed | Builtin memory store; durable profiles require a separately supplied backend service |
| `veto.vault.vault-home` | `~/.veto` | vault and per-user state root |
| `veto.slm.model-path` | `./models/veto-slm.gguf` | local gateway model |
| `veto.workspace.roots` | empty | deployer-authorized roots and the fallback Workspace |
| `veto.workspace.path-mode` | `REAL` | `REAL` or `VIRTUAL` path presentation |
| `veto.bus.websocket.allowed-origin-patterns` | local origins | allowed WebSocket UI origins |
| `veto.breaker.max_calls_per_episode` | `50` | per-agent tool-call episode limit |

`FULL_ACCESS` is convenient for local development but does not protect configuration or secret
files from the agent. Use a narrower deployer policy and explicit workspace roots for meaningful
path confinement.

### Conversation without host tools

Use one deployment policy for all clients. An operator can run the same application with this explicit allowlist in the external Spring configuration.

```yaml
veto:
  security:
    allowed-capabilities:
      - LOOP_CONTROL
      - USER_INTERACTION
      - PLUGIN_LOCAL
      - DELEGATION
      - GROUP_CONTROL
```

This example admits conversation, questions and coordination while withholding filesystem, process, managed task, external tool network, privileged and unknown remote capabilities. Provider access and application storage remain necessary. Install only trusted plugins. This policy limits registered tool effects and granted process services. It does not isolate arbitrary plugin code or provide an internet perimeter.

The signed-in browser reads `GET /api/sessions/options` and sends explicit `workspaceRoots: []` and `pluginIds` on creation. It never needs a terminal to start these sessions. An empty workspace stays unmounted after restart. Adding `WORKSPACE_READ` requires an existing directory and enables browsing. Restrict paths separately with the deployment's scoped filesystem policy. Enabling process execution grants process effects independently of the file tool list.

Before exposing a browser origin, configure HTTPS, authenticated accounts, the intended WebSocket origin and an appropriate network boundary. Forward both HTTP requests and the `/ws/veto/bus` WebSocket upgrade. A public frontend must use a backend configured with the desired restrictions. The default permits all tool capabilities.


Under `SANDBOXED`, every Session-declared root must resolve below one of
`veto.workspace.root/roots`. Under `TENANT`, it must additionally resolve below the direct
`<configured-root>/<username>` subtree. Admission resolves existing symbolic links before creating
a missing directory, so declaring a root cannot manufacture host ownership or escape through a
link. `FULL_ACCESS` and `PROTECTED` retain their documented host-path semantics.

## API groups

The backend currently exposes these primary REST groups:

- `/api/auth` — setup, login, logout, status, and user administration;
- `/api/sessions` — sessions, prompts, raw history, complete rewind-annotated records, pending vetoes, and
  background tasks;
- `/api/patterns` — agent patterns;
- `/api/modeltiers` — model-tier profiles and bindings;
- `/api/vault` — encrypted note and credential storage;
- `/api/mcp/servers` — administrator-only external MCP server discovery;
- `/api/fs` — filesystem browsing used by the UI;
- `/api/veto` — gateway status and payload checks;

These are application APIs under active development, not a frozen public compatibility contract.

## Security boundaries

Veto currently provides several independent controls, but they have different assurance levels:

- **Tool arguments:** native arguments are schema-validated before invocation. Invalid or missing
  parameters are returned to the agent as actionable tool errors.
- **Gateway:** deterministic path/command classification establishes the safety floor; SLM results
  can increase danger and influence relevance but do not replace deterministic checks.
- **HITL:** calls outside the active auto-approval cells pause for a scoped user decision. Session
  grants can approve later calls with matching canonical shapes.
- **Vault:** provider credentials are stored per Veto user and resolved at the execution boundary.
- **Audit:** local records are hash-chained and tamper-evident. A local writable log cannot be
  described as tamper-proof against the same host user.
- **WebSocket:** the login token is validated during the handshake, origins are deployer-scoped,
  and each Delta is delivered only to connections owned by the frame's persisted Session
  owner.
- **Subprocess execution:** commands are passed as executable plus `argv[]`; Veto does not construct
  a shell command string. The child receives the host terminal environment, except sandbox-owned
  temp paths and deterministic no-color flags, and wall-clock timeouts are supported.
- **Windows kernel wall:** a named-event launch gate attaches the trusted bootstrap to a Job Object
  before target code can run. The Job enforces tree lifetime, aggregate memory, CPU, process-count,
  UI, and kill-on-close limits. The target then starts on a private Desktop in a per-workspace,
  zero-capability AppContainer. An inheritable workspace ACL allows workspace access; Windows still
  denies sibling reads/writes and loopback network access when Gateway policy is bypassed.
- **Other platforms:** macOS has a default-deny Seatbelt compatibility backend with protected
  workspace metadata, curated runtime rules, and no network grants, but still needs release-runner
  evidence. Linux uses Bubblewrap for read-only-root/workspace-write mounts plus user/PID/IPC/network
  namespaces, followed by an inner `no_new_privs`/seccomp stage. Linux refuses to run when a trusted
  `bwrap` executable is unavailable; bundled-helper packaging and cgroup resource limits remain.

The Windows AppContainer is an identity/capability boundary, not a container filesystem or Docker
image. Its reachable storage is the workspace plus the AppContainer's private profile storage;
zero capabilities deny direct network access. Host runtimes outside those locations are not made
reachable merely because an unrelated command was approved. Veto resolves and projects the selected
executable per invocation without a trusted-runtime list or setup step; an unreachable dependency
fails closed. Destination-scoped network prompts and an authenticated network broker are not
implemented. Windows currently supports a permit-scoped `network: true` capability grant after
Gateway/HITL approval; the default remains deny-network.

## Background tasks

`run_task` starts one direct executable in the session workspace. Output is continuously drained
into a bounded line buffer and can be inspected with `view_task`; `stop_task` terminates a task.
The backend also reports task exits to the owning agent on a later turn. A zero timeout means no
automatic lifetime cap, so session cleanup remains important.

## External MCP tools

External MCP servers are discovered through `/api/mcp/servers/discover` and translated into the
same `ToolDefinition` abstraction used by built-in tools. The Gateway screens remote calls before
dispatch. Only external tools cross an MCP transport; native and agent-control tools execute
through the in-process tool engine and their declared capability boundary.

## Plugins — experimental

Veto scans immediate subdirectories of `plugins/` at startup. Each installed
package has a `plugin.json` with `type: "java"` or `type: "script"`, a stable ID,
display name, version and entry point. Java packages carry their own JAR and
optional `lib/*.jar` files; each gets a separate classloader whose shared parent
exposes veto-api but no other plugin implementation. Script packages use the
existing Node worker. `veto.plugins.directory` selects another installation
root; an absent root is valid and loads no installed packages. There is no
automatic reload or plugin-to-plugin JAR dependency graph. Named, versioned
services through veto-api provide cross-plugin cooperation.

Set `veto.plugins.disabled` to a comma-separated list of installed plugin IDs
to leave those packages inactive at startup; the host reads their manifest
metadata but does not construct their entry classes. An administrator can call
`POST /api/plugins/{id}/disable` or `POST /api/plugins/{id}/enable` to change an
installed package while the backend runs. These live changes last until restart;
the configured startup list still applies on the next boot. A Java plugin may
intentionally decline from `initialize()`
with `PluginDeclinedException`; the administrator catalog reports `DECLINED`
and its public reason. Unexpected initialization or startup failures still
fail backend startup.

The core JAR contains no plugin implementation JARs; the local release bundle installs secret protection separately. Build optional
installable packages with `localPluginPackages`, then copy chosen directories
from `release/plugin-packages/<version>/` into the backend's `plugins/` directory.
The backend discovers Java and script plugins only from installed `plugin.json` packages;
placing a plugin JAR on the development classpath does not activate it. Script
packages must also be installed under the same `plugins/` directory.
The experimental script runtime validates descriptors, starts persistent Node workers,
and registers namespaced tools through the shared catalog. Plugin calls retain ordinary
Gateway approval and role restrictions. `GET /api/plugins` provides administrator-only
status information.

Scripts are trusted local code running as the server user, not sandboxed plugins.
Script activation requires an installed package and a Node executable; Node is not bundled. Live package reload and cross-client adapters remain unavailable.

- [Script plugin README](veto-plugin-runtime/README.md): configuration, executable example,
  protocol, trust boundaries and tests.
- [Veto API README](veto-api/README.md): shared tool-authoring contract, contribution
  registration model, plugin lifecycle, context and host services.
- [Secret protection README](veto-secret-protection/README.md): the reference built-in plugin.

These APIs are experimental and are not a stable cross-client compatibility contract.

## Agent evaluation

[The Inspect runner](veto-core/benchmarks/README.md) evaluates the real Veto agent over
WebSocket. It checks file artifacts and user interactions, and runs official AgentDojo
workspace tasks through Veto's MCP gateway. Clean utility, attacked utility, attack
success and infrastructure errors are reported separately. The default is a small
integration slice, not a complete benchmark or a security certification.

## Local release bundle

Build a versioned local distribution under the ignored `release/` directory:

```powershell
.\gradlew.bat localRelease
```

The local bundle contains the core JAR, terminal distribution, secret-protection plugin and
model, model routing, launch scripts, licenses and version metadata. Packaging verifies the
local model against `config/secret-agent-model.sha256`. The standalone training module is excluded.
The bundle README is rendered from [the release guide](RELEASE.md), which
contains bundle-specific startup instructions rather than source-build commands. `release/`
is generated output and must not be committed.

## Development rules

- Generate `.gitignore` from `ignorekit.json`; keep models, caches and local data out of Git.
- Keep feature implementations in their owning module and shared contracts in `veto-api` or `veto-protocol`.
- Before delivery, run `spotlessCheck test :veto-core:bootJar`; update affected callers and documentation together.

## License

Veto is licensed under the [GNU Affero General Public License v3.0 only](LICENSE).

Provider SDK implementations are packaged in [veto-llm-providers](veto-llm-providers/README.md).
Agent tools are also eligible for plugin ownership: `create_group` is part of
[veto-builtin](veto-builtin/README.md). Model tiers, local models and the gateway
remain in core.

### Core-only deployment

`:veto-core:bootJar` is the sole backend executable and contains no builtin,
model-provider or secret-protection implementation. Install each optional
package separately under `plugins/`. External model adapters must be installed
to call their providers. `:veto-core:zeroPluginTest` exercises the core loop
without plugin classes, using a deterministic model transport.
