require('@opentelemetry/auto-instrumentations-node/register');

const env = process.env;
const messages = env.ABB_OTEL_NODE_CHAT === 'messages';
const base = messages ? env.ABB_OTEL_MESSAGES_BASE : env.ABB_AGENT_MODEL_BASE_URL;
const model = messages ? env.ABB_OTEL_MESSAGES_MODEL : env.ABB_AGENT_MODEL;
if ((messages || ['1', 'bundled'].includes(env.ABB_OTEL_NODE_CHAT)) && base && model &&
    env.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT === 'true') {
  const { trace, SpanKind } = require('@opentelemetry/api');
  // Some ESM clients import the installed Undici directly instead of using Node's fetch.
  const client = env.ABB_OTEL_NODE_UNDICI_ENTRY
    ? (process.argv[1] === env.ABB_OTEL_NODE_UNDICI_ENTRY
        ? require('node:module').createRequire(process.argv[1])('undici') : null)
    : globalThis;
  const instrument = fetch => require('./chat.cjs')(fetch, trace.getTracer('abb.node.chat'),
    SpanKind.CLIENT, base, model, messages);
  if (env.ABB_OTEL_NODE_CHAT === 'bundled') module.exports.instrument = instrument;
  else if (client) client.fetch = instrument(client.fetch);
}
