import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { Observe } from '../resources/agents/05-opencode/bootstrap/observe.mjs';

test('exports only a finished native Effect root, once, with original IDs and nanoseconds', async () => {
  const requests = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    requests.push(JSON.parse(init.body));
    return new Response('{}');
  };
  try {
    const root = {
      name: 'Server.listen', parent: { _tag: 'None' }, traceId: '12'.repeat(16), spanId: '34'.repeat(8),
      status: { _tag: 'Started', startTime: 1797137749191849000n }
    };
    const current = { parent: { _tag: 'Some', value: root } };
    const context = { mapUnsafe: new Map([['effect/Tracer/ParentSpan', current]]) };
    globalThis['~effect/Fiber/currentFiber'] = { context };
    const observer = await Observe();
    assert.equal(requests.length, 0);
    Object.assign(root.status, { _tag: 'Ended', endTime: 1797137749329278625n, exit: { _tag: 'Success' } });
    observer.event();
    observer.event();
    assert.equal(requests.length, 1);
    const [span] = requests[0].resourceSpans[0].scopeSpans[0].spans;
    assert.equal(span.traceId, root.traceId);
    assert.equal(span.spanId, root.spanId);
    assert.equal(span.startTimeUnixNano, String(root.status.startTime));
    assert.equal(span.endTimeUnixNano, String(root.status.endTime));
  } finally {
    delete globalThis['~effect/Fiber/currentFiber'];
    globalThis.fetch = original;
  }
});

test('EOF flush waits for the processor and preserves the CLI exit code', () => {
  const module = new URL('../resources/agents/05-opencode/bootstrap/observe.mjs', import.meta.url);
  const script = `
    import { Observe } from '${module}';
    const processor = { forceFlush: async () => {
      await new Promise(resolve => setTimeout(resolve, 5));
      process.stdout.write('flushed');
    }};
    const parent = { span: { _spanProcessor: processor } };
    const context = { mapUnsafe: new Map([['effect/Tracer/ParentSpan', parent]]) };
    globalThis['~effect/Fiber/currentFiber'] = { context };
    await Observe();
    process.stdin.on('end', () => process.exit(7));
    process.stdin.resume();
  `;
  const run = spawnSync(process.execPath, ['--input-type=module', '-e', script], { input: '', timeout: 3000 });
  assert.equal(run.status, 7);
  assert.equal(run.stdout.toString(), 'flushed');
});
