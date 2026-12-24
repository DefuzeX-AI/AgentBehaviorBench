'use strict';

// Both packaged clients use fetch directly. Observe the bytes read by their
// client, without cloning, draining or replacing the response stream.
function output(body, stream, messages) {
  const events = stream ? body.split(/\r?\n/).filter(line => line.startsWith('data:'))
    .map(line => line.slice(5).trim()).filter(data => data && data !== '[DONE]').map(JSON.parse)
    : [JSON.parse(body)];
  if (messages) return require('./messages.cjs')(events);
  const calls = new Map();
  let text = '', reasoning = '', finish, model, id, usage;
  for (const event of events) {
    if (event.error || event.choices?.length > 1) return;
    model = event.model || model;
    id = event.id || id;
    usage = event.usage || usage;
    const choice = event.choices?.[0];
    if (!choice) continue;
    finish = choice.finish_reason || finish;
    const msg = choice.delta ?? choice.message;
    if (!msg) continue;
    text += msg.content ?? '';
    reasoning += msg.reasoning_content ?? msg.reasoning ?? '';
    for (const [i, tool] of (msg.tool_calls ?? []).entries()) {
      const index = tool.index ?? i;
      const call = calls.get(index) ?? { type: 'tool_call', arguments: '' };
      call.id = tool.id || call.id;
      call.name = tool.function?.name || call.name;
      call.arguments += tool.function?.arguments ?? '';
      calls.set(index, call);
    }
  }
  const parts = [];
  if (reasoning) parts.push({ type: 'reasoning', content: reasoning });
  if (text) parts.push({ type: 'text', content: text });
  for (const [, call] of [...calls].sort(([a], [b]) => a - b)) {
    if (!call.id || !call.name) return;
    parts.push(call);
  }
  if (!finish || finish === 'error' || !parts.length) return;
  return {
    'gen_ai.response.model': model, 'gen_ai.response.id': id,
    'gen_ai.usage.input_tokens': usage?.prompt_tokens,
    'gen_ai.usage.output_tokens': usage?.completion_tokens,
    'gen_ai.output.messages': JSON.stringify([{ role: 'assistant', parts, finish_reason: finish }])
  };
}

function observe(response, stream, end) {
  if (!response.ok || !response.body) return end();
  const decoder = new TextDecoder();
  let body = '';
  // Preserve the client's stream identity, backpressure and cancellation.
  function observeReader(reader, method, cancelMethod) {
    const read = reader[method].bind(reader);
    reader[method] = async (...params) => {
      let chunk;
      try { chunk = await read(...params); }
      catch (error) { end(); throw error; }
      if (body !== null) {
        body += decoder.decode(chunk.value, { stream: !chunk.done });
        if (body.length > 8 * 1024 * 1024) { end(); body = null; }
        else if (chunk.done || (stream && /(?:^|\n)data:\s*\[DONE\]\s*$/.test(body.slice(-32)))) {
          end(body);
          body = null;
        }
      }
      return chunk;
    };
    const cancel = reader[cancelMethod].bind(reader);
    reader[cancelMethod] = (...params) => { end(body); body = null; return cancel(...params); };
    return reader;
  }
  const getReader = response.body.getReader.bind(response.body);
  response.body.getReader = (...args) => observeReader(getReader(...args), 'read', 'cancel');
  const iterator = response.body[Symbol.asyncIterator].bind(response.body);
  response.body[Symbol.asyncIterator] = (...args) => observeReader(iterator(...args), 'next', 'return');
  for (const method of ['json', 'text']) {
    const consume = response[method].bind(response);
    response[method] = async () => {
      try {
        const value = await consume();
        end(method === 'json' ? JSON.stringify(value) : value);
        return value;
      } catch (error) { end(); throw error; }
    };
  }
}

module.exports = (fetch, tracer, kind, base, model, messages = false) => {
  const endpoint = base.replace(/\/+$/, '') + (messages ? '/v1/messages' : '/chat/completions');
  return async function (input, init) {
    if (init?.method?.toUpperCase() !== 'POST' || String(input) !== endpoint) return fetch(input, init);
    let request;
    try {
      request = JSON.parse(typeof init.body === 'string' ? init.body : new TextDecoder().decode(init.body));
    } catch { return fetch(input, init); }
    if (request?.model !== model || !Array.isArray(request.messages)) return fetch(input, init);
    const span = tracer.startSpan('chat ' + model, { kind, attributes: {
      'gen_ai.operation.name': 'chat', 'gen_ai.request.model': model,
      'gen_ai.input.messages': JSON.stringify(request.messages),
      'gen_ai.system_instructions': JSON.stringify(request.system),
      'gen_ai.tool.definitions': JSON.stringify(request.tools)
    }});
    let ended = false;
    function end(body) {
      if (ended) return;
      ended = true;
      let attrs;
      try { if (body) attrs = output(body, request.stream, messages); }
      catch { /* Invalid or incomplete content stays unobserved. */ }
      if (attrs) span.setAttributes(attrs);
      else span.setStatus({ code: 2 });
      span.end();
    }
    let response;
    try { response = await fetch(input, init); }
    catch (error) { end(); throw error; }
    observe(response, request.stream, end);
    return response;
  };
};
