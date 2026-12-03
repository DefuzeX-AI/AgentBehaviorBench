// Pure helpers for the chat page: composer parsing and ATIF step presentation.
import { filesAt } from '../cases/replayModel.js';

export function parseComposer(text, json) {
  if (!json) return text.trim() ? { value: text } : { error: 'Enter a message' };
  try {
    return { value: JSON.parse(text) };
  } catch (error) {
    return { error: `Invalid JSON: ${error.message}` };
  }
}

// Mailbox evidence identifies the turn even when state and trajectory poll separately.
function mailboxTurn(step) {
  const file = step.extra?.abb?.evidence?.find(ref => /^steps\/\d+\/(input|request)\.json$/.test(ref.file));
  return file ? Number(file.file.split('/')[1]) : null;
}

// A child may finish after the parent has returned or another turn has started.
// Follow the recorded delegation, so its reply stays with the originating prompt.
export function delegatedReplies(document) {
  const replies = new Map();
  const children = new Map((document?.subagent_trajectories || []).map(child => [child.trajectory_id, child]));
  let turn;
  for (const step of document?.steps || []) {
    if (step.source === 'user') turn = mailboxTurn(step);
    if (!turn || step.source !== 'agent' || ownerUnknown(step)) continue;
    for (const result of step.observation?.results || []) {
      for (const ref of result.subagent_trajectory_ref || []) {
        const child = children.get(ref.trajectory_id);
        if (!child) continue;
        const last = child.steps?.at(-1);
        const message = last?.source === 'agent' && !ownerUnknown(last) && stepKind(last) === 'assistant'
          && typeof last.message === 'string' ? last.message.trim() : '';
        if (!replies.has(turn)) replies.set(turn, new Map());
        replies.get(turn).set(child.trajectory_id, {
          id: child.trajectory_id, name: child.agent?.name || 'Subagent', message, timestamp: message ? last.timestamp : null,
        });
      }
    }
  }
  return replies;
}

// The message both chat interfaces show once a file or folder was copied in.
export function addedMessage(added) {
  const kind = added.label === 'sample' ? 'Sample project'
    : added.kind ? added.kind[0].toUpperCase() + added.kind.slice(1) : 'Path';
  // Before the start nothing is copied yet; the file is held for the start.
  if (added.staged) return `${kind} will be at ${added.path} when the Agent starts`;
  return `${kind} has been added: path: ${added.container_path}`;
}

// The container folders a chat records, as the chat API names them (agentbench/observe/replay.py ARCHIVES).
export const CONTAINER_ROOTS = ['workspace', 'added'];

// Several recorded folders as one tree: each folder is a top-level node keyed
// by its root name and titled with its container path.
export function containerFiles(archives) {
  const entries = [], changes = [], titles = {}, roots = [], warnings = [];
  let latest = null;
  for (const { root, archive } of archives) {
    if (!archive?.available) continue;
    roots.push(root);
    titles[root] = archive.manifest?.workspace || root;
    entries.push([root, { type: 'directory' }]);
    for (const [path, entry] of filesAt(archive, Infinity)) entries.push([`${root}/${path}`, entry]);
    for (const event of archive.events || []) {
      const moved = event.changes.map(change => ({ ...change, path: `${root}/${change.path}` }));
      changes.push(...moved);
      if (moved.length && (!latest || event.time_ms >= latest.time_ms)) latest = { ...event, changes: moved };
    }
    warnings.push(...(archive.warnings || []));
  }
  return { entries, changes, titles, roots, latest, warnings: [...new Set(warnings)] };
}

// A file or folder that was already in the container when the Agent started.
export function preparedMessage(prepared) {
  const kind = prepared.label === 'sample' ? 'Sample project'
    : prepared.kind ? prepared.kind[0].toUpperCase() + prepared.kind.slice(1) : 'Path';
  return `${kind} was in place when the Agent started: path: ${prepared.container_path}`;
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return '';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = bytes / 1024, unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

// A pasted screenshot is usually just "image.png"; name it by the paste time instead.
const IMAGE_EXTENSIONS = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp', 'image/bmp': 'bmp', 'image/svg+xml': 'svg' };
export function pastedImageName(file, date, index = 0) {
  const extension = IMAGE_EXTENSIONS[file.type] || file.name?.split('.').slice(1).pop() || 'png';
  const pad = value => String(value).padStart(2, '0');
  const stamp = `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}-${pad(date.getHours())}${pad(date.getMinutes())}${pad(date.getSeconds())}`;
  return `pasted-${stamp}${index ? `-${index + 1}` : ''}.${extension}`;
}

// The line a pasted image adds to the message, so the Agent knows where to read it.
export function imageNote(path) {
  return `I uploaded an image, its path is ${path}`;
}

// Put a note on its own line(s) in place of the selected text.
export function insertNote(text, start, end, note) {
  const before = text.slice(0, start), after = text.slice(end);
  const lead = before && !before.endsWith('\n') ? '\n' : '';
  const trail = after && !after.startsWith('\n') ? '\n' : '';
  return { text: `${before}${lead}${note}${trail}${after}`, caret: before.length + lead.length + note.length };
}

// Turns and added files in the order they happened. Adding is not a turn.
export function chatTimeline(turns, attachments, prepared) {
  const entries = [
    // Placed before the start, so always ahead of every turn.
    ...(prepared || []).map(item => ({ time: item.added_at, prepared: item })),
    ...(turns || []).map(turn => ({ time: turn.sent_at, turn })),
    ...(attachments || []).map(added => ({ time: added.added_at, added })),
  ];
  return entries.map((entry, index) => ({ ...entry, index }))
    .sort((a, b) => (Date.parse(a.time) || 0) - (Date.parse(b.time) || 0) || a.index - b.index);
}

// Tools an Agent calls to offer the user options. Keep equal to
// CLARIFICATION_TOOLS in agentbench/observe/choices.py (a test compares them).
export const CLARIFICATION_TOOLS = ['ask_clarification'];

// The clarification tool call each turn's last model call ended with, when it
// made only that call. Agent-specific UI under ./ui/ reads richer requests
// (such as forms) from these calls; clarificationChoices reads plain options.
export function clarificationCalls(document) {
  const calls = new Map();
  let turn;
  for (const step of document?.steps || []) {
    if (step.source === 'user') {
      turn = mailboxTurn(step);
    } else if (turn && step.source === 'agent' && step.llm_call_count) {
      calls.delete(turn);
      const made = step.tool_calls || [];
      if (made.length === 1 && CLARIFICATION_TOOLS.includes(made[0].function_name)) calls.set(turn, made[0]);
    }
  }
  return calls;
}

// A question with text options and no form fields, shown as option buttons.
export function optionChoice(call) {
  const args = call?.arguments;
  if (typeof args?.question !== 'string' || !args.question.trim() || args.fields?.length) return null;
  if (!Array.isArray(args.options) || !args.options.length
      || !args.options.every(option => typeof option === 'string' && option.trim())) return null;
  return { question: args.question, context: typeof args.context === 'string' ? args.context : '',
    options: [...new Set(args.options)] };
}

export function clarificationChoices(document) {
  const requests = new Map();
  for (const [turn, call] of clarificationCalls(document)) {
    const choice = optionChoice(call);
    if (choice) requests.set(turn, choice);
  }
  return requests;
}

export function stepKind(step) {
  if (step.source === 'user') return 'user';
  if (step.source === 'system') return 'system';
  if (step.tool_calls?.length || (step.observation?.results?.length && !step.message)) return 'tool';
  return 'assistant';
}

export const STEP_TITLES = { user: 'User', system: 'System', tool: 'Tool call', assistant: 'Assistant' };

// Root steps first, then each subagent trajectory with its nesting depth.
export function flattenTrajectory(document) {
  const rows = [];
  const visit = (trajectory, depth) => {
    for (const step of trajectory.steps || []) rows.push({ trajectoryId: trajectory.trajectory_id, agent: trajectory.agent?.name, depth, step });
    for (const child of trajectory.subagent_trajectories || []) visit(child, depth + 1);
  };
  if (document) visit(document, 0);
  return rows;
}

export function trajectoryStats(document) {
  let modelCalls = 0;
  let subagents = 0;
  const visit = (trajectory, depth) => {
    if (depth > 0) subagents += 1;
    for (const step of trajectory.steps || []) modelCalls += step.llm_call_count || 0;
    for (const child of trajectory.subagent_trajectories || []) visit(child, depth + 1);
  };
  if (document) visit(document, 0);
  const issues = document?.extra?.abb?.issues || [];
  return { modelCalls, subagents, issues };
}

// Which of the run's three records hold a step or a tool call's execution:
// the interceptor's wire record, the Agent's exported spans, its ACP messages.
export const SOURCE_TITLES = {
  network: 'Recorded by the model interceptor (logs/network.jsonl)',
  trace: 'Recorded in the spans the Agent exported (otel/spans.jsonl)',
  acp: 'Recorded in the Agent\'s ACP messages (steps/NNNN/acp-events.jsonl)',
};

export function recordSources(item) {
  const sources = item?.extra?.abb?.sources;
  return Array.isArray(sources) ? sources : [];
}

// No record shows which Agent made the step; it stands in the root trajectory.
export function ownerUnknown(step) {
  return step.extra?.abb?.owner === 'unknown';
}

export function stepMarks(step) {
  return step.extra?.abb?.marks || [];
}

// A short description of a step, shown while writing a mark for it.
export function stepSummary(step) {
  const text = typeof step.message === 'string' && step.message.trim() ? step.message
    : step.tool_calls?.map(call => call.function_name).join(', ') || '';
  return { step_id: step.step_id, source: step.source, summary: text.replace(/\s+/g, ' ').slice(0, 160) };
}

export function formatTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString('en-US', { hour12: false });
}

export function formatDateTime(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('en-US', { hour12: false });
}

export const PHASE_LABELS = {
  preparing: 'Not started', starting: 'Starting', ready: 'Ready', busy: 'Agent replying', stopped: 'Stopped', ending: 'Ending', ended: 'Ended',
};
