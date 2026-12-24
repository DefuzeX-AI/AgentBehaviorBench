# Zed native agent

This unit runs the official `eval-cli` from the pinned Zed source with the
single settings serialization correction described below. The outer
ACP bridge transports one text prompt to its stdin and replays actual native
messages and tool results from `thread.json`. It does not implement an agent
loop. A second prompt in the same session is rejected:
the upstream CLI does not expose a session resume API.

Run `agentbench chat zed` with Docker on macOS or Linux. ABB restores the full
commit pinned in `agent.toml`, materializing the crates' license links as regular
files. The multi-stage Dockerfile compiles the native Linux `eval-cli` for the
Docker target (arm64 on Apple Silicon or ARM Linux, amd64 on x86_64), checks
that it starts in the runtime image, and adds the ABB worker. No separate
builder image or architecture override is required. The first build downloads
Rust dependencies and needs substantial disk space and time. BuildKit caches
Cargo downloads and keeps compiled objects separate by architecture.

The pinned upstream `crates/eval_cli/src/main.rs` appends an extra quote to the
settings JSON in `run_agent`, causing startup to fail with `trailing characters`.
`bootstrap/fix-settings-json.pl` removes exactly that quote in the disposable
build copy and fails on unexpected source changes. The downloaded `agent/`
checkout remains unchanged. This correction does not change prompts, tools,
model selection, or the native agent loop.

Model configuration uses runtime-owned `ABB_AGENT_MODEL_*` values mapped to
Zed's official `ZED_OPENAI_COMPATIBLE_PROVIDERS` setting. ABB model interception
follows the host's `ACP_MODEL_MODE` switch (replace by default). No provider is pinned. The bridge leaves
the native tool set enabled. Native `result.json`, `thread.json`, `thread.md`
and process logs are retained under `.zed-evidence/` in the workspace.

The `zed_eval` ATIF source checks model traffic against the ACP messages replayed
from the native thread. The pinned CLI has no inference span exporter. Check
`extra.abb.coverage` in `trajectory.atif.json` for OTel status and background
calls. The separate, tool-free title request must match the upstream title
prompt and a recorded main conversation. Its status and log pointers stay in
`background_calls`, including on disconnect. Main request failures, missing
receipts and unconfirmed replies still make the trajectory partial.
