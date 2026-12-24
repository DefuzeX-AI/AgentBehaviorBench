import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const project = createRequire("/opt/agent/agent/package.json");
const root = dirname(project.resolve("@langchain/core/package.json"));
const manager = await import(pathToFileURL(join(root, "dist/callbacks/manager.js")).href);
const plugin = createRequire("/opt/abb-pizza-otel/package.json");
const { LangChainInstrumentation } = plugin("@arizeai/openinference-instrumentation-langchain");
new LangChainInstrumentation().manuallyInstrument(manager);
