import test from 'node:test';
import assert from 'node:assert/strict';
import { addedMessage, chatTimeline, containerFiles, formatBytes, preparedMessage, clarificationChoices, imageNote, insertNote, pastedImageName, delegatedReplies, flattenTrajectory, ownerUnknown, parseComposer, recordSources, stepKind, stepSummary, trajectoryStats } from './chatModel.js';

test('late subagent text follows the delegation back to its original mailbox turn', () => {
  const user = n => ({ source: 'user', extra: { abb: { evidence: [{ file: 'steps/000' + n + '/input.json' }] } } });
  const delegation = { source: 'agent', observation: { results: [{ subagent_trajectory_ref: [{ trajectory_id: 'child' }] }] } };
  const child = { trajectory_id: 'child', agent: { name: 'Writer' }, steps: [
    { source: 'agent', message: 'Writing…', tool_calls: [{ function_name: 'write' }] },
  ] };
  const document = { steps: [user(2), delegation, delegation, user(3)], subagent_trajectories: [child] };
  assert.equal(delegatedReplies(document).get(2).get('child').message, '');
  child.steps.push({ source: 'agent', message: '已完成。', timestamp: '2026-11-28T00:11:47Z' });
  document.subagent_trajectories.push({ ...child, trajectory_id: 'unlinked' });
  const replies = delegatedReplies(document);
  assert.deepEqual([...replies.keys()], [2]);
  assert.deepEqual([...replies.get(2).values()], [
    { id: 'child', name: 'Writer', message: '已完成。', timestamp: '2026-11-28T00:11:47Z' },
  ]);
});

test('clarification buttons use the structured choice call from their own turn', () => {
  const user = n => ({ source: 'user', extra: { abb: { evidence: [{ file: 'steps/000' + n + '/input.json' }] } } });
  const args = { question: 'Which format?', options: ['PDF', 'Text', 'Slides', 'HTML'] };
  const ask = { source: 'agent', llm_call_count: 1, tool_calls: [{ function_name: 'ask_clarification', arguments: args }] };
  const result = { source: 'agent', message: '1. PDF  2. Text' };
  const steps = [user(1), ask, result, user(2), result];
  assert.deepEqual([...clarificationChoices({ steps })], [[1, { ...args, context: '' }]]);
  assert.equal(clarificationChoices({ steps: [user(1), ask, { ...result, llm_call_count: 1 }] }).size, 0);
  assert.equal(clarificationChoices({ steps: [ask] }).size, 0);
});

test('composer sends text as typed and parses JSON input on request', () => {
  assert.deepEqual(parseComposer('你好', false), { value: '你好' });
  assert.equal(parseComposer('   ', false).error, 'Enter a message');
  assert.deepEqual(parseComposer('{"message": "hi"}', true), { value: { message: 'hi' } });
  assert.match(parseComposer('{oops', true).error, /JSON/);
});

test('steps are classified by source and tool use', () => {
  assert.equal(stepKind({ source: 'user' }), 'user');
  assert.equal(stepKind({ source: 'system' }), 'system');
  assert.equal(stepKind({ source: 'agent', message: '', tool_calls: [{ function_name: 'read' }] }), 'tool');
  assert.equal(stepKind({ source: 'agent', message: '', observation: { results: [{}] } }), 'tool');
  assert.equal(stepKind({ source: 'agent', message: 'done' }), 'assistant');
});

test('subagent steps follow the root with their depth, and stats count them', () => {
  const document = {
    trajectory_id: 'root', agent: { name: 'main' }, extra: { abb: { issues: [{ code: 'x' }] } },
    steps: [{ step_id: 1, source: 'user' }, { step_id: 2, source: 'agent', llm_call_count: 1 }],
    subagent_trajectories: [{ trajectory_id: 'child', agent: { name: 'helper' }, steps: [{ step_id: 1, source: 'agent', llm_call_count: 1 }] }],
  };
  assert.deepEqual(flattenTrajectory(document).map(row => [row.trajectoryId, row.depth, row.step.step_id]),
    [['root', 0, 1], ['root', 0, 2], ['child', 1, 1]]);
  const stats = trajectoryStats(document);
  assert.equal(stats.modelCalls, 2);
  assert.equal(stats.subagents, 1);
  assert.equal(stats.issues.length, 1);
});

test('a step and a tool call name the records that hold them', () => {
  const step = { source: 'agent', extra: { abb: { sources: ['network', 'trace'], owner: 'unknown' } },
    tool_calls: [{ function_name: 'exec', extra: { abb: { sources: ['acp'] } } }, { function_name: 'read' }] };
  assert.deepEqual(recordSources(step), ['network', 'trace']);
  assert.deepEqual(step.tool_calls.map(recordSources), [['acp'], []]);
  assert.equal(ownerUnknown(step), true);
  // A trajectory of another step source carries neither annotation.
  assert.deepEqual(recordSources({ source: 'agent', extra: { abb: {} } }), []);
  assert.equal(ownerUnknown({ source: 'agent' }), false);
});

test('a mark summary names the step briefly', () => {
  assert.deepEqual(stepSummary({ step_id: 3, source: 'agent', message: 'a\n\nb' }), { step_id: 3, source: 'agent', summary: 'a b' });
  assert.equal(stepSummary({ step_id: 4, source: 'agent', message: '', tool_calls: [{ function_name: 'exec' }] }).summary, 'exec');
});

test('added files sit between turns in time order and read the same as in the terminal', () => {
  const turns = [{ turn: 1, sent_at: '2026-11-29T10:00:00Z' }, { turn: 2, sent_at: '2026-11-29T10:05:00Z' }];
  const added = { kind: 'folder', container_path: '/opt/agent/home/data', added_at: '2026-11-29T10:01:00Z' };
  assert.deepEqual(chatTimeline(turns, [added]).map(entry => entry.turn?.turn ?? 'added'), [1, 'added', 2]);
  assert.deepEqual(chatTimeline(turns, undefined).map(entry => entry.turn.turn), [1, 2]);
  assert.equal(addedMessage(added), 'Folder has been added: path: /opt/agent/home/data');
});

test('a pasted image gets a time-based name and a note on its own line', () => {
  const at = new Date(2026, 10, 29, 9, 5, 7);
  assert.equal(pastedImageName({ name: 'image.png', type: 'image/png' }, at), 'pasted-20261129-090507.png');
  assert.equal(pastedImageName({ name: 'shot.jpeg', type: 'image/jpeg' }, at, 1), 'pasted-20261129-090507-2.jpg');
  assert.equal(pastedImageName({ name: 'x.heic', type: 'image/heic' }, at), 'pasted-20261129-090507.heic');
  const note = imageNote('/opt/agent/home/a.png');
  assert.equal(note, 'I uploaded an image, its path is /opt/agent/home/a.png');
  assert.deepEqual(insertNote('', 0, 0, note), { text: note, caret: note.length });
  assert.equal(insertNote('What is this?', 13, 13, note).text, `What is this?\n${note}`);
  assert.equal(insertNote('Look  please', 5, 5, note).text, `Look \n${note}\n please`);
  assert.equal(insertNote('replace me', 0, 10, note).text, note);
});

test('files placed before the start come first and say so', () => {
  const turns = [{ turn: 1, sent_at: '2026-12-03T10:00:05Z' }];
  const prepared = [{ kind: 'folder', label: 'sample', container_path: '/work', added_at: '2026-12-03T10:00:00Z' },
    { kind: 'file', container_path: '/work/a.py', added_at: '2026-12-03T10:00:00Z' }];
  assert.deepEqual(chatTimeline(turns, [], prepared).map(entry => entry.prepared?.container_path ?? entry.turn.turn), ['/work', '/work/a.py', 1]);
  assert.equal(preparedMessage(prepared[0]), 'Sample project was in place when the Agent started: path: /work');
  assert.equal(preparedMessage(prepared[1]), 'File was in place when the Agent started: path: /work/a.py');
  assert.equal(addedMessage({ staged: true, kind: 'file', path: '/work/a.py' }), 'File will be at /work/a.py when the Agent starts');
  assert.equal(formatBytes(5), '5 B');
  assert.equal(formatBytes(1536), '1.5 KB');
});

test('recorded container folders become one tree with a node per folder', () => {
  const workspace = { available: true, manifest: { workspace: '/home/agent/workspace' }, warnings: ['w'],
    baseline: { time_ms: 1, entries: { 'app.py': { type: 'file', blob: 'a' }, lib: { type: 'directory' } } },
    events: [{ sequence: 1, time_ms: 5, changes: [{ path: 'app.py', before: { type: 'file', blob: 'a' }, after: { type: 'file', blob: 'b' } }] }] };
  const added = { available: true, manifest: { workspace: '/opt/agent/home' }, warnings: ['w'], baseline: { time_ms: 2, entries: {} },
    events: [{ sequence: 1, time_ms: 9, changes: [{ path: 'notes.txt', before: null, after: { type: 'file', blob: 'c' } }] }] };
  const model = containerFiles([{ root: 'workspace', archive: workspace }, { root: 'added', archive: added },
    { root: 'other', archive: { available: false } }]);
  assert.deepEqual(model.roots, ['workspace', 'added']);
  assert.deepEqual(model.titles, { workspace: '/home/agent/workspace', added: '/opt/agent/home' });
  assert.deepEqual(model.entries.map(([path, entry]) => `${path}:${entry.blob || entry.type}`),
    ['workspace:directory', 'workspace/app.py:b', 'workspace/lib:directory', 'added:directory', 'added/notes.txt:c']);
  assert.deepEqual(model.changes.map(change => change.path), ['workspace/app.py', 'added/notes.txt']);
  assert.equal(model.latest.changes[0].path, 'added/notes.txt');
  assert.deepEqual(model.warnings, ['w']);
  assert.deepEqual(containerFiles([]).roots, []);
});
