// Agent-specific chat UI.
//
// Each folder under web/src/chat/ui/ is one adapter. Its index.js default-exports
//   { id, agents, readRequest, Request, uploads, Composer, prepare }
// Only id and agents are required. The general/ folder has no index.js: it holds
// the shared composer parts, not an adapter.
// - agents: the registry Agent IDs the adapter serves;
// - readRequest(call): turns the turn's clarification tool call into the
//   adapter's own request object, or returns null to fall back to option buttons;
// - Request: a React component rendering that request, with props
//   { request, active, disabled, onSubmit(text) }. onSubmit sends the text as
//   the next turn, exactly like a typed message.
// - uploads: named entries in the page's add menu, for an Agent whose workflow
//   reads one kind of material from a fixed place. Each is
//   { id, label, directory, description, beforeFirstTurn }: the picked files are
//   copied into /opt/agent/home/<directory>/ and the description is shown above
//   the message box. With beforeFirstTurn the entry is disabled once a message
//   has been sent. This is a page convenience, not an enforced rule: the plain
//   add entries and the terminal can still place files anywhere under
//   /opt/agent/home at any time.
// - Composer: a React component that replaces the free text box, with props
//   { frame, canSend, canAdd, sending, onSend(value), onAdd }. It renders
//   <ComposerFrame {...frame} error actions>input</ComposerFrame> from
//   general/ComposerFrame.jsx, so the box, add button and notes stay the same
//   for every Agent. onSend(value) sends one turn (text or a JSON value) and
//   resolves to whether it was sent. The page adds a "Free text" switch that
//   falls back to general/TextComposer.jsx.
// - prepare: { description }, text shown before the Agent is started, where the
//   page lets the user add files first (general/PreparePanel.jsx). It explains
//   what this Agent needs in place when it starts. The named `uploads` entries
//   are offered there too. Whether files are required is not decided here: the
//   server reads it from the unit's agent.toml and refuses the start without them.
// ui/index.js discovers the folders, so adding an adapter needs no other edit.

export function adapterFor(adapters, agentId) {
  if (!agentId) return null;
  return adapters.find(adapter => Array.isArray(adapter?.agents) && adapter.agents.includes(agentId)) || null;
}

// The adapter's request for a turn's clarification call, or null.
export function adapterRequest(adapter, call) {
  if (typeof adapter?.readRequest !== 'function' || !call) return null;
  try {
    return adapter.readRequest(call) || null;
  } catch {
    return null;
  }
}

// The adapter's explanation for the page shown before the Agent starts, or ''.
export function adapterPrepare(adapter) {
  const description = adapter?.prepare?.description;
  return typeof description === 'string' ? description.trim() : '';
}

// The adapter's named add-menu entries, each with whether it still takes files.
export function adapterUploads(adapter, turnsSent) {
  const uploads = Array.isArray(adapter?.uploads) ? adapter.uploads : [];
  return uploads
    .filter(upload => upload && /^[a-z][a-z0-9_-]*$/.test(upload.id || '') && upload.label
      && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(upload.directory || ''))
    .map(upload => ({ ...upload, available: !(upload.beforeFirstTurn && turnsSent > 0) }));
}
