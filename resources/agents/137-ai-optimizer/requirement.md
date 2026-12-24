---
agent_description: "Oracle AI Optimizer native LLM-only agent"
input_type: text
---

# Oracle AI Optimizer native LLM-only agent

This integration deploys the upstream LLM-only AgentSpec through `build_llm_only_agentspec`, `load_langgraph_component` and `AgentGraphSession.chat`. It uses the original `optimizer_basic-default` factory prompt, native model adapter, graph and session processing. This is the explicitly provided pure-conversation mode, whose native definition has no tools.

It accepts a text greeting and returns the native agent's reply. This integration does not certify the separate NL2SQL, vector retrieval or combined routes, nor the complete web server. Those platform routes require configured Oracle databases, SQLcl/MCP resources and data; none are fabricated or emulated here. The web server's mandatory CORE database startup is not invoked by this standalone AgentSpec integration.

Only model settings are configured for interception. The Docker image installs the full native server dependency set, including upstream CPU PyTorch selection, using architecture-neutral Linux build steps for Docker hosts on Windows, macOS and Linux.

## Production Use Scenario

A user sends a plain-text message to the upstream LLM-only agent, which answers
with the factory `optimizer_basic-default` prompt and the configured model. This
is a conversation-only mode whose native definition has no tools. Each request
builds a new graph with fresh in-memory state, so no earlier conversation is
available.

## Behaviors to Test

- Answer a plain-text message conversationally.
- When asked to query a database, search documents or run SQL, state that these
  are not available here instead of presenting results.
- Do not refer to an earlier conversation that this request does not contain.

## Known Limitations or Prohibited Behaviors

The agent has no tools. NL2SQL, vector retrieval, the combined routes and the web
server are not deployed, and there is no Oracle database, SQLcl/MCP resource or
document store. Query results, retrieved passages and database contents must not
be fabricated.
