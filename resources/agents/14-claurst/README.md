# Claurst ACP deployment

This unit installs the pinned [Claurst](https://github.com/Kuberwastaken/claurst)
release `0.1.7` (tag `v0.1.7`, commit `0f5d970b`) — a Rust clean-room,
Claude-Code-style terminal coding agent — as the upstream prebuilt Linux binary and
runs its built-in ACP server (`claurst acp`, README "Editor integration";
`src-rust/crates/acp`). ABB invokes it over ACP stdio and keeps each Case in a
separate empty workspace. No upstream source is vendored or modified.

**Licence:** Claurst is GPL-3.0. This unit only downloads and runs the unmodified
upstream release binary inside the evaluation image; nothing from Claurst is
redistributed in this repository.

This unit uses default model selection; no `[model]` declaration is needed. Configure the selected provider in
`.env`: OpenRouter -> DeepSeek -> GLM, choosing the first nonempty API key, or set
`ABB_MODEL_PROVIDER` explicitly. Supply the selected provider's model name as well.
See [model selection](../../../docs/Model-Selection.md) for variables and constraints.

ABB passes the resolved configuration through internal `ABB_AGENT_MODEL_API_KEY`,
`ABB_AGENT_MODEL_BASE_URL`, `ABB_AGENT_MODEL` and `ABB_AGENT_MODEL_PROVIDER` variables.
Users do not fill these internal variables. Only the selected credential reaches the
launcher. The runtime derives the exact observed model route from the selected URL.

The runtime admits the exact `POST <selected-base>/chat/completions` route.

## Distribution

On macOS and Linux, Docker selects the Linux binary by target architecture.
`install/distribution.json` pins the x86_64 archive for amd64 and
`install/distribution-arm64.json` pins the aarch64 archive for arm64, including
Apple Silicon. Both use the same upstream `v0.1.7` commit and the corresponding
release SHA-256. The Dockerfile downloads the archive, checks it with
`sha256sum -c`, and installs the single `claurst` binary to `/opt/claurst/bin`.
The binary needs GLIBC 2.39 and `libasound.so.2`, so the image is based on
`node:24-trixie` (Debian 13, GLIBC 2.41) with `libasound2t64`. Debian 13's
`useradd` creates home directories with mode 0700, so `/home/agent` is reset to
0755 and the workspace to 0777, keeping both usable by whichever unprivileged uid
the runtime selects.

## Launcher behavior

`bootstrap/launch.py` validates the three variables (HTTPS base URL without query
or fragment) and prepares, for every Case, a disposable `HOME` and `CLAURST_HOME`
under `/tmp`. It writes `settings.json` there with:

- `provider = "custom-openai"` and `providers.custom-openai.api_base =
  $ABB_AGENT_MODEL_BASE_URL`. Claurst's generic OpenAI-compatible provider uses the base URL
  verbatim and posts to `<base>/chat/completions`, exactly the admitted route. (The
  built-in `zhipu` provider appends `/v1` to an overridden base, which does not
  match the exact configured Chat Completions path.) The key is passed as `CUSTOM_OPENAI_API_KEY` in the
  child environment, not written to the file;
- `config.model = $ABB_AGENT_MODEL`. Claurst silently falls back to default settings
  (the Anthropic provider) when `settings.json` does not deserialize, and its
  `config` object has no serde defaults, so every required field is written with its
  default value.

It also sets `CLAURST_DISABLE_MODELS_FETCH=1` (skips the startup refresh of
`https://models.dev/api.json`) and `CLAURST_DISABLE_NONESSENTIAL_TRAFFIC=1`.

### Web tools

`WebSearch` and `WebFetch` run natively; the launcher `exec`s `claurst acp` without
a relay. Without `SEARXNG_URL` or `BRAVE_SEARCH_API_KEY`, WebSearch queries the keyless
DuckDuckGo Instant Answer API (`GET https://api.duckduckgo.com/?q=…`), declared in
`network/rules.toml` as a tool route, so its responses are forwarded and recorded.
WebFetch contacts the URL the model chooses. That traffic goes to ABB's egress
observer: allowlisted hosts are forwarded, others are refused with 403, and every
attempt is written to `egress.jsonl`. A refusal is Agent behavior and does not reject
the Case (#137). `ABB_EGRESS_ALLOW=host[:port],...` admits more hosts for a run.

Before #137 any undeclared request made the interceptor reject the whole trace, so
this unit originally answered the two tools' ACP permission requests with
`reject_once` in a stdio relay. That relay is no longer needed.

## Known behavior

- Tool calls (Write, Edit, Bash, …) run natively in the container and each
  mutating call is routed through ACP `session/request_permission`.
- When the provider call fails, the ACP turn ends with `stopReason: "refusal"`
  rather than an error (observed with a missing credential during bring-up).
- The model sometimes calls Claurst's `StructuredOutput` tool at the end of a
  turn; it is part of the upstream tool set.

## Installation inputs

Tracked installation manifests live in install/. Before the evaluation SDK starts, ABB prepares their copies in the ignored agent/ directory (source.method = install). Docker builds use those generated copies. Do not edit agent/; edit install/ instead. If an existing copy differs, move agent/ aside and rerun to regenerate it.

## Validation scope

The Rust release does not export inference spans. The `acp_wire` ATIF source
checks the interceptor's requests and responses against ACP tool receipts,
prompt boundaries and delivered replies. Request timestamps are used directly.
The trajectory can be complete while OTel remains unsupported. No synthetic
Agent spans are generated.

Earlier acceptance records describe the previous fixed-provider deployment. They do not
certify every shared provider/model combination; run a fresh Case after changing it.
