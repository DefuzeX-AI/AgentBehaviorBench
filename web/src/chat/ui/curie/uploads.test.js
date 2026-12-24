import assert from 'node:assert/strict';
import test from 'node:test';
import curie from './index.js';
import { adapterFor, adapterRequest, adapterUploads } from '../registry.js';

test('the Curie dataset entry is offered until a message has been sent', () => {
  const adapter = adapterFor([curie], 'curie');
  const [open] = adapterUploads(adapter, 0);
  assert.equal(open.id, 'dataset');
  assert.equal(open.directory, 'dataset');
  assert.equal(open.available, true);
  assert.match(open.description, /before the chat starts/);
  assert.equal(adapterUploads(adapter, 1)[0].available, false);
});

test('an Agent without an adapter or without uploads has no named entries', () => {
  assert.deepEqual(adapterUploads(null, 0), []);
  assert.deepEqual(adapterUploads({ id: 'x', agents: ['x'] }, 0), []);
});

test('entries whose directory is not one plain folder name are dropped', () => {
  const adapter = { uploads: [{ id: 'a', label: 'A', directory: '../x' }, { id: 'b', label: 'B', directory: 'a/b' },
    { id: 'c', label: 'C', directory: 'ok' }] };
  assert.deepEqual(adapterUploads(adapter, 0).map(upload => upload.id), ['c']);
});

test('an adapter may omit clarification rendering', () => {
  assert.equal(adapterRequest(curie, { arguments: {} }), null);
});

test('an adapter may explain what to prepare before the Agent starts', async () => {
  const { adapterPrepare } = await import('../registry.js');
  const { default: review } = await import('../open-code-review/index.js');
  assert.match(adapterPrepare(adapterFor([review], 'open-code-review')), /sample project/);
  assert.equal(adapterPrepare(curie), '');
  assert.equal(adapterPrepare(null), '');
});
