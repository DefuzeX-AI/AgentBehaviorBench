import { createInterface } from 'node:readline';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';
const reader=createInterface({input:process.stdin});
const [line]=await Promise.all([new Promise(resolve=>reader.once('line',resolve))]);reader.close();
const input=JSON.parse(line);
if(!input.conversationId)delete input.conversationId;
if (process.env.ABB_OTEL_PROFILE === 'node-auto' && process.env.OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT === 'true') {
  const backend = createRequire('/opt/agent/agent/backend/package.json');
  const root = dirname(backend.resolve('@langchain/core/package.json'));
  const manager = await import(pathToFileURL(join(root, 'dist/callbacks/manager.js')).href);
  const plugin = createRequire('/opt/abb-structureclaw-otel/package.json');
  const { LangChainInstrumentation } = plugin('@arizeai/openinference-instrumentation-langchain');
  new LangChainInstrumentation().manuallyInstrument(manager);
}
const {getAgentService}=await import('/opt/agent/agent/backend/dist/agent-langgraph/agent-service.js');
const {prisma}=await import('/opt/agent/agent/backend/dist/utils/database.js');
try {
 const result=await getAgentService().run(input);
 process.stdout.write('ABB_RESULT '+JSON.stringify(result)+'\n');
} finally {await prisma.$disconnect();}
