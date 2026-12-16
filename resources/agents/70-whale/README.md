# Whale native ACP integration

This unit builds the unmodified `cmd/whale-acp` server at the revision recorded
in `agent.toml`. Upstream currently describes the project as no longer maintained;
this integration remains pinned to Whale, not its suggested replacement.

## Reproduce

Use the repository setup instructions and Docker. Source preparation retrieves
and verifies the pinned Git tree before building the Go 1.26.2 binary. The ignored
`agent/` directory is generated source, never a committed integration artifact.

With the default ACP replacement policy, select the inference provider and model
using the [shared settings](../../../docs/Model-Selection.md). For example, an
OpenRouter target needs only its own model and key. Whale accepts a limited set
of model names, so the client profile uses `deepseek-v4-pro` and the native
Chat Completions transport. The client receives a proxy token. The interceptor
uses the actual selected model and its credential. Both model IDs are recorded
in run provenance. An unavailable target fails without fallback.

Observe mode performs no replacement. In that mode select the DeepSeek provider
and `deepseek-v4-pro` with a valid `DEEPSEEK_API_KEY`. Other selections fail
before launch. Keep credentials out of this directory and of evidence archives.

## Capability boundary

`requirement.md` describes the native tools and the empty Case workspace. External
tool egress, MCP services and LSP servers are not provisioned. Native tool and
permission handling are unchanged. Configuration validation, real execution,
Judge findings and certification are separate acceptance stages.

See the [2026-10-26 closeout](evaluation/2026-10-26-closeout.md) for earlier slot
numbering, synchronization checks and preserved historical evidence boundaries.
