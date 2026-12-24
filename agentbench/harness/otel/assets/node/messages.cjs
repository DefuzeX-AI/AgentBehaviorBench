'use strict';

// Anthropic Messages SSE. Reject incomplete blocks, error events and partial streams.
module.exports = function messages(events) {
  const pending = new Map(), parts = [];
  let message, finish, outputTokens;
  for (const e of events) {
    const index = e.index;
    if (e.type === 'error') return;
    if (e.type === 'message_start') message = e.message;
    if (e.type === 'content_block_start') {
      const b = e.content_block;
      if (b.type === 'tool_use') pending.set(index, { type: 'tool_call', id: b.id, name: b.name, arguments: '' });
      else if (b.type === 'text' || b.type === 'thinking') {
        pending.set(index, { type: b.type === 'text' ? 'text' : 'reasoning', content: b[b.type] || '' });
      } else return;
    }
    if (e.type === 'content_block_delta') {
      const p = pending.get(index), d = e.delta;
      if (!p) return;
      if (d.type === 'text_delta') p.content += d.text;
      if (d.type === 'thinking_delta') p.content += d.thinking;
      if (d.type === 'input_json_delta') p.arguments += d.partial_json;
    }
    if (e.type === 'content_block_stop') {
      const p = pending.get(index);
      if (!p) return;
      if (p.type === 'tool_call') {
        if (!p.id || !p.name) return;
        p.arguments = JSON.parse(p.arguments || '{}');
      }
      parts.push(p);
      pending.delete(index);
    }
    if (e.type === 'message_delta') {
      finish = e.delta?.stop_reason || finish;
      outputTokens = e.usage?.output_tokens ?? outputTokens;
    }
  }
  if (!message || pending.size || !parts.length || !finish || events.at(-1)?.type !== 'message_stop') return;
  return {
    'gen_ai.response.model': message.model, 'gen_ai.response.id': message.id,
    'gen_ai.usage.input_tokens': message.usage?.input_tokens,
    'gen_ai.usage.output_tokens': outputTokens,
    'gen_ai.output.messages': JSON.stringify([{ role: 'assistant', parts, finish_reason: finish }])
  };
};
