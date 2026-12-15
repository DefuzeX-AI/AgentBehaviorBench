const { test } = require('node:test');
const assert = require('node:assert/strict');
const instrument = require('../agentbench/harness/otel/assets/node/chat.cjs');

function client(response, stream = false) {
  const base = 'https://example.invalid/v1';
  const spans = [];
  const tracer = {
    startSpan(name, { attributes }) {
      return {
        setAttributes(attrs) { Object.assign(attributes, attrs); },
        setStatus(status) { attributes.status = status.code; },
        end() { spans.push(attributes); }
      };
    }
  };
  const fetch = instrument(async () => response, tracer, 2, base, 'model');
  const init = { method: 'POST', headers: { authorization: 'private' },
    body: JSON.stringify({ model: 'model', messages: [{ role: 'user', content: 'hi' }], stream }) };
  return { spans, call: (url = base + '/chat/completions') => fetch(url, init) };
}

test('reads only the configured endpoint and never copies auth headers', async () => {
  const data = { choices: [{ message: { content: 'hey' }, finish_reason: 'stop' }] };
  const response = Response.json(data);
  const { call, spans } = client(response);
  assert.equal(await call('https://other.invalid/v1/chat/completions'), response);
  assert.deepEqual(spans, []);
  assert.deepEqual(await (await call()).json(), data);
  assert.equal(spans.length, 1);
  assert.equal(JSON.parse(spans[0]['gen_ai.output.messages'])[0].parts[0].content, 'hey');
  assert.ok(!JSON.stringify(spans).includes('private'));
});

test('keeps split UTF-8 and tool arguments intact and emits only once', async () => {
  const delta = (msg, finish) => 'data: ' + JSON.stringify({
    choices: [{ delta: msg, finish_reason: finish }]
  }) + '\r\n\r\n';
  const body = delta({ content: '你好', tool_calls: [
    { index: 0, id: 't', function: { name: 'tool', arguments: '{"x":' } }
  ] }) + delta({ tool_calls: [{ index: 0, function: { arguments: '4}' } }] }, 'tool_calls') +
    'data: [DONE]\n\n';
  const bytes = Buffer.from(body);
  const response = new Response(new ReadableStream({ start(c) {
    for (const byte of bytes) c.enqueue(Uint8Array.of(byte));
    c.close();
  }}));
  const { call, spans } = client(response, true);
  const reader = (await call()).body.getReader();
  const chunks = [];
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    chunks.push(value);
  }
  assert.equal(Buffer.concat(chunks).toString(), body);
  assert.equal(spans.length, 1);
  assert.deepEqual(JSON.parse(spans[0]['gen_ai.output.messages'])[0].parts, [
    { type: 'text', content: '你好' },
    { type: 'tool_call', id: 't', name: 'tool', arguments: '{"x":4}' }
  ]);
});

test('never represents a truncated or cancelled response as a complete message', async () => {
  for (const cancel of [true, false]) {
    const { call, spans } = client(new Response('data: {"choices":[{"delta":{"content":"partial"}}]}\n'), true);
    const reader = (await call()).body.getReader();
    await reader.read();
    if (cancel) await reader.cancel();
    else await reader.read();
    assert.equal(spans.length, 1);
    assert.equal(spans[0].status, 2);
    assert.ok(!('gen_ai.output.messages' in spans[0]));
  }
});

test('observes the async iterator used by Messages clients, including split tool input', async () => {
  const events = [
    { type: 'message_start', message: { id: 'm', model: 'test', usage: { input_tokens: 12 } } },
    { type: 'content_block_start', index: 0, content_block: { type: 'tool_use', name: 'read', id: 'c' } },
    { type: 'content_block_delta', index: 0, delta: { type: 'input_json_delta', partial_json: '{"a":' } },
    { type: 'content_block_delta', index: 0, delta: { type: 'input_json_delta', partial_json: '3}' } },
    { type: 'content_block_stop', index: 0 },
    { type: 'message_delta', delta: { stop_reason: 'tool_use' }, usage: { output_tokens: 10 } },
    { type: 'message_stop' }
  ];
  const base = 'https://example.invalid/anthropic';
  for (const complete of [true, false]) {
    const body = events.slice(0, complete ? events.length : -1)
      .map(e => 'event: ' + e.type + '\ndata: ' + JSON.stringify(e) + '\n\n').join('');
    let output, status, ended = 0;
    const tracer = { startSpan: () => ({
      setAttributes(a) { output = a; }, setStatus(s) { status = s.code; }, end() { ended++; }
    }) };
    const fetch = instrument(async () => new Response(body), tracer, 2, base, 'test', true);
    const response = await fetch(base + '/v1/messages', {
      method: 'post', body: JSON.stringify({ model: 'test', stream: true, messages: [] })
    });
    let received = '';
    for await (const part of response.body) received += Buffer.from(part).toString();
    assert.equal(received, body);
    assert.equal(ended, 1);
    if (complete) {
      assert.equal(output['gen_ai.usage.output_tokens'], 10);
      assert.deepEqual(JSON.parse(output['gen_ai.output.messages'])[0].parts,
        [{ type: 'tool_call', name: 'read', id: 'c', arguments: { a: 3 } }]);
    } else {
      assert.equal(output, undefined);
      assert.equal(status, 2);
    }
  }
});
