import { pathToFileURL } from 'node:url';

const emit = (event: unknown) => process.stdout.write(JSON.stringify(event) + '\n');
console.log = (...args: unknown[]) => console.error(...args);
let input = '';
for await (const chunk of process.stdin) input += chunk.toString();
const request = JSON.parse(input);
const native = '/opt/agent/agent/apps/server/src';
try {
  if (process.env.ABB_OTEL_PROFILE === 'node-auto' && process.env.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT === 'true') {
    const { createRequire } = await import('node:module');
    const { dirname, join } = await import('node:path');
    const plugin = createRequire('/opt/abb-searchat-otel/package.json');
    const { LangChainInstrumentation } = plugin('@arizeai/openinference-instrumentation-langchain');
    // The pinned Yarn workspaces resolve two different versions of LangChain core.
    const instrumented = new Set<string>();
    for (const project of ['apps/server', 'packages/deepresearch']) {
      const requireApp = createRequire('/opt/agent/agent/' + project + '/package.json');
      const entry = join(dirname(requireApp.resolve('@langchain/core/package.json')), 'dist/callbacks/manager.js');
      if (!instrumented.has(entry)) {
        new LangChainInstrumentation().manuallyInstrument(await import(pathToFileURL(entry).href));
        instrumented.add(entry);
      }
    }
  }
  const { default: models } = await import(pathToFileURL(native + '/model.json').href, { with: { type: 'json' } });
  models.push({
    provider: 'abb', type: 'openai', apiMode: 'openai-completions',
    baseURL: process.env.ABB_AGENT_MODEL_BASE_URL,
    apiKey: process.env.ABB_AGENT_MODEL_API_KEY,
    models: [{ name: process.env.ABB_AGENT_MODEL }],
  });
  const { SearchChat } = await import(pathToFileURL(native + '/core/agent/search/index.ts').href);
  const agent = new SearchChat({ provider: 'abb', model: process.env.ABB_AGENT_MODEL });
  let completed = false;
  await agent.chat({ messages: [...request.history, { role: 'user', content: request.text }] },
    (message: any, done?: boolean) => {
      if (message) {
        emit({ type: 'native_event', message });
        if (message.role === 'assistant' && message.content) emit({ type: 'token', content: message.content });
      }
      if (done) completed = true;
    });
  if (!completed) throw new Error('The native SearchChat stream did not complete');
} catch (error) {
  emit({ type: 'error', error: String(error) });
  process.exitCode = 1;
}
