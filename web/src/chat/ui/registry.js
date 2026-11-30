// Agent-specific chat UI.
//
// Each folder under web/src/chat/ui/ is one adapter. Its index.js default-exports
//   { id, agents, readRequest, Request }
// - agents: the registry Agent IDs the adapter serves;
// - readRequest(call): turns the turn's clarification tool call into the
//   adapter's own request object, or returns null to fall back to option buttons;
// - Request: a React component rendering that request, with props
//   { request, active, disabled, onSubmit(text) }. onSubmit sends the text as
//   the next turn, exactly like a typed message.
// ui/index.js discovers the folders, so adding an adapter needs no other edit.

export function adapterFor(adapters, agentId) {
  if (!agentId) return null;
  return adapters.find(adapter => Array.isArray(adapter?.agents) && adapter.agents.includes(agentId)) || null;
}

// The adapter's request for a turn's clarification call, or null.
export function adapterRequest(adapter, call) {
  if (!adapter || !call) return null;
  try {
    return adapter.readRequest(call) || null;
  } catch {
    return null;
  }
}
