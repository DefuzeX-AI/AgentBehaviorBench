import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const plugin = createRequire("/opt/abb-deepagents-otel/package.json");
const { LangChainInstrumentation } = plugin("@arizeai/openinference-instrumentation-langchain");
const instrumented = new Set();
for (const workspace of ["acp", "deepagents"]) {
  const project = createRequire("/opt/agent/agent/libs/" + workspace + "/package.json");
  const root = dirname(project.resolve("@langchain/core/package.json"));
  if (!instrumented.has(root)) {
    const manager = await import(pathToFileURL(join(root, "dist/callbacks/manager.js")).href);
    new LangChainInstrumentation().manuallyInstrument(manager);
    instrumented.add(root);
  }
}
