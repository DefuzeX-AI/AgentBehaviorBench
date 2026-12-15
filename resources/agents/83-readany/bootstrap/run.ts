// Transport only: all reasoning, routing, prompts and tools remain upstream.
console.log = (...values) => console.error(...values);
let request = "";
for await (const chunk of process.stdin) request += chunk.toString();
const input = JSON.parse(request);
const core = "/opt/agent/agent/packages/core/src";
if (process.env.ABB_OTEL_PROFILE === "node-auto" && process.env.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT === "true") {
  const { createRequire } = await import("node:module");
  const plugin = createRequire("/opt/abb-readany-otel/package.json");
  const { LangChainInstrumentation } = plugin("@arizeai/openinference-instrumentation-langchain");
  // The pinned application imports the ESM callback manager from its pnpm workspace.
  const manager = await import("/opt/agent/agent/node_modules/@langchain/core/dist/callbacks/manager.js");
  new LangChainInstrumentation().manuallyInstrument(manager);
}
const { setPlatformService } = await import(`${core}/services/platform.ts`);
const { createNodePlatformService } = await import("/opt/agent/agent/packages/cli/src/platform/node-platform.ts");
const platform = createNodePlatformService(process.env);
setPlatformService(platform);
const { initDatabase, closeDB, closeLocalDB } = await import(`${core}/db/database.ts`);
await initDatabase();
try {
  const { activeAttachment } = await import("./library.ts");
  const book = await activeAttachment(platform, input);
  const { streamReadingAgent } = await import(`${core}/ai/agents/reading-agent.ts`);
  const { getAvailableTools } = await import(`${core}/ai/tools/index.ts`);
  const { getBuiltinSkills } = await import(`${core}/ai/skills/builtin-skills.ts`);
  const { useSettingsStore } = await import(`${core}/stores/settings-store.ts`);
  const endpoint = {id: "abb", name: "ABB runtime", provider: "custom",
    apiKey: process.env.ABB_AGENT_MODEL_API_KEY,
    baseUrl: process.env.ABB_AGENT_MODEL_BASE_URL,
    models: [process.env.ABB_AGENT_MODEL], modelsFetched: false};
  const aiConfig = {...useSettingsStore.getState().aiConfig,
    endpoints: [endpoint], activeEndpointId: "abb", activeModel: process.env.ABB_AGENT_MODEL};
  for await (const event of streamReadingAgent({aiConfig, book,
      semanticContext: null, enabledSkills: getBuiltinSkills().filter(s => s.enabled),
      isVectorized: false, getAvailableTools}, input.text, input.history)) {
    process.stdout.write(JSON.stringify(event)+"\n");
  }
} finally {
  await closeDB();
  await closeLocalDB();
}
