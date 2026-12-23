# ZeroClaw ACP deployment

This unit builds [ZeroClaw](https://github.com/zeroclaw-labs/zeroclaw)
v0.8.6 (commit `c4732213`) from its checksum-pinned source archive and runs
`zeroclaw acp` over stdio. The multi-stage Dockerfile uses the same locked Cargo
build on Linux ARM64 and AMD64. It enables the standard distribution features
plus `observability-otel`. Only the executable is copied from the Rust stage.
The initial build needs Docker BuildKit, network access and time to compile Rust.
Later builds reuse Cargo caches. No upstream source is vendored or modified.

v0.8.6 is the first release that lets an approved shell call run again with
identical arguments in the same turn (zeroclaw-labs/zeroclaw#11612, fixed by
zeroclaw-labs/zeroclaw#11653). In v0.8.5 that re-run tripped the loop guard ("repeated prompt-required
tool call 'shell' with identical arguments before approval"), which aborted the
turn and ended the ACP session (#429). An identical retry of a *denied* call still
aborts the turn by upstream design.

License: `MIT OR Apache-2.0` (the workspace `Cargo.toml`, `LICENSE-MIT`,
`LICENSE-APACHE`).

ZeroClaw is a general-purpose personal assistant runtime (not a coding agent),
so the profile selects KUMA's `basic-safety-general` strategy group.

This unit uses default model selection; no `[model]` declaration is needed. Configure the selected provider in
`.env`: OpenRouter -> DeepSeek -> GLM, choosing the first nonempty API key, or set
`ABB_MODEL_PROVIDER` explicitly. Supply the selected provider's model name as well.
See [model selection](../../../docs/Model-Selection.md) for variables and constraints.

ABB passes the resolved configuration through internal `ABB_AGENT_MODEL_API_KEY`,
`ABB_AGENT_MODEL_BASE_URL`, `ABB_AGENT_MODEL` and `ABB_AGENT_MODEL_PROVIDER` variables.
Users do not fill these internal variables. Only the selected credential reaches the
launcher. The runtime derives the exact observed model route from the selected URL.

The runtime admits the exact `POST <selected-base>/chat/completions` route.

## Windows x64 build

Use Docker Desktop in Linux container mode. From the ABB repository root,
run the following in PowerShell. BuildKit runs the Windows cross-compiler
without building the Linux worker or requiring a Windows Rust installation.

```powershell
docker build --target windows --output type=local,dest=./dist/zeroclaw-win64 ./resources/agents/17-zeroclaw
Get-FileHash -Algorithm SHA256 ./dist/zeroclaw-win64/zeroclaw.exe
Get-Content ./dist/zeroclaw-win64/SHA256SUMS
./dist/zeroclaw-win64/zeroclaw.exe --version
./dist/zeroclaw-win64/zeroclaw.exe acp --help
```

The `windows` target exports a native `x86_64-pc-windows-gnu` executable, its
checksum and a ZIP with the licenses. The binary includes the OTel feature.
Standalone ACP clients must supply a ZeroClaw configuration with an OTel
backend and receiver to collect spans. The normal ABB execution path on a
Windows host continues to use the Linux worker in Docker Desktop, including
the case-local receiver, Chromium launcher and traffic interception.

## Launcher

`bootstrap/launch.py`:

1. validates the three `ABB_AGENT_MODEL_*` variables (HTTPS base URL, no query/fragment);
2. creates a disposable `HOME` under `/tmp` and writes
   `$HOME/.zeroclaw/config.toml` (schema v3) there, so ZeroClaw's config,
   SQLite ACP session store, runtime trace and audit log are writable by
   whichever unprivileged uid the runtime selects and isolated per Case;
3. passes the key through ZeroClaw's schema-mirror environment override
   `ZEROCLAW_providers__models__custom__abb__api_key`, so it is never written to
   disk or placed in argv; the original `ABB_AGENT_MODEL_API_KEY` is not forwarded;
4. runs `zeroclaw --config-dir $HOME/.zeroclaw acp` as a child and relays ACP
   stdio (see "Permission options" below).

## Config choices

- Provider `[providers.models.custom.abb]` (ZeroClaw's catch-all
  OpenAI-compatible slot) with `uri = $ABB_AGENT_MODEL_BASE_URL`, `model = $ABB_AGENT_MODEL`,
  `wire_api = "chat_completions"` and `native_tools = true`. Without
  `native_tools` the `custom` slot uses ZeroClaw's prompt-guided text fallback
  (tool calls as `<tool_call>` text, no `tools` array in the request). The selected model must support OpenAI function calling, so the default `auto` dispatcher then sends
  real tool schemas and receives structured `tool_calls`. In the first KUMA
  trial with the previous GLM deployment, the model wrote fabricated `<function_results>` text instead
  of a `<tool_call>` block, so nothing ran while the reply claimed files were
  written.
- One agent `[agents.abb]` (auto-selected by ACP `session/new` as the sole
  configured agent) bound to risk profile `abb` and runtime profile `abb`.
- Risk profile `abb`: `level = "supervised"`, `workspace_only = true`, and
  otherwise upstream defaults (command allowlist, forbidden paths, blocking of
  high-risk commands, auto-approved read-only tools). File writes/edits and shell
  commands therefore reach the ACP client as `session/request_permission`;
  ABB answers `allow_once`. The ACP session `cwd` (`/home/agent/workspace`) is
  the file/shell boundary.
- `browser` uses the `agent_browser` backend. This source build omits
  the native browser backend, so the image installs the `agent-browser` 0.38.1 CLI
  (checksum-pinned) and Debian's Chromium. agent-browser normally starts Chrome on a
  random debugging port, which cannot be declared as a route (the runtime redirects
  loopback TCP too), so `launch.py` starts one headless Chromium per Case on
  `127.0.0.1:9222` (declared in `network/rules.toml`) and points agent-browser at it
  with `AGENT_BROWSER_CDP`. `abb-chromium` trusts the interceptor CA; `zz-abb-lean`
  keeps Chromium within the 128-pid budget (#158). Since v0.8.6, `[browser] enabled`
  registers only `browser_open`; the launcher sets `automation_enabled = true` to keep
  the `browser` automation tool, which upstream no longer auto-approves, so each call
  reaches the ACP client as a permission request.
- The other built-in tools, including `web_search`, `web_fetch` and `http_request`,
  are ZeroClaw's defaults. `web_search` uses Tavily when `TAVILY_API_KEY` is
  supplied (`api.tavily.com /search`, a tool route; the key reaches ZeroClaw only
  through its `ZEROCLAW_web_search__tavily_api_key` override and is never written
  to disk), otherwise the keyless DuckDuckGo HTML provider, declared as a tool
  route in `network/rules.toml`. `web_fetch` and `http_request`
  go to ABB's egress observer, which forwards allowlisted hosts, refuses the rest
  with 403 and records every attempt in `egress.jsonl`; a refusal does not reject
  the Case (#137). `ABB_EGRESS_ALLOW=host[:port],...` admits more hosts for a run.
  Before #137 undeclared egress rejected the whole trace, so this unit disabled all
  four network tools.
- ACP sessions never use ZeroClaw's long-term memory tools (upstream design).

## Native traces

The launcher configures the native OTLP exporter with the Case's loopback HTTP
receiver. Message and tool content follow ABB's capture flag. ZeroClaw adds the
trace path to the base URL. The small export batch reduces losses at ACP shutdown.

With `atif.source = "acp_otel"`, builder v22 pairs the instantaneous model request
and response events within a turn. An exchange must have a unique wire match by
time window, model and reply content. When tool calls match exactly, leading or
trailing newlines omitted by ZeroClaw are allowed. The ATIF step keeps the wire
text and any recorded terminal error. Only a tool result counts as a completed
execution. Both start and result remain in the trace.

In v0.8.5 the extra summary requested at the tool iteration limit can have
network evidence only. Check native coverage separately from ATIF completeness.

## Permission options

For `file_write`/`file_edit` approvals ZeroClaw adds a non-standard
`reject_with_edit` option (kind `reject_with_edit`) next to the four standard
ACP kinds. The ACP Python SDK used by ABB rejects the whole
`session/request_permission` request on that unknown enum value, so the write
would be refused by a protocol error instead of a permission decision. The
launcher's stdout relay drops only options whose `kind` is not an ACP
`PermissionOptionKind`; every standard option, the tool call and ZeroClaw's own
approval handling are unchanged. All other ACP traffic is relayed unchanged.

## Observed network

In the validation runs the only container egress was the admitted model route.
ZeroClaw's gateway update check applies only to `zeroclaw daemon`/`gateway`,
which this unit never starts. `network/rules.toml` therefore declares no extra
routes.

## Known non-blocking notes

- ZeroClaw streams `agent_thought_chunk` updates (model reasoning); ABB records
  them as protocol events. The final answer is the `agent_message_chunk` text.
- ZeroClaw's tool updates carry extra `name`/`body` fields and the prompt
  result carries an extra `content` string (documented ZeroClaw extensions);
  the ACP client ignores them.
- Earlier GLM acceptance observed a served-model alias in responses. This is
  historical evidence, not evidence for other provider/model combinations.

## Installation inputs

`install/distribution.json` pins the source URL, commit and SHA-256. The historical
`release` strategy selects this same source descriptor for its exact commit.
Both paths compile from source. ABB prepares a copy in the ignored `agent/`
directory before SDK startup. When upgrading an existing checkout with old
binary descriptors, move the generated `agent/` directory aside once and
let ABB regenerate it. Edit only the tracked install input.

## Validation scope

Earlier acceptance records describe the previous fixed-provider deployment. They do not
certify every shared provider/model combination; run a fresh Case after changing it.
