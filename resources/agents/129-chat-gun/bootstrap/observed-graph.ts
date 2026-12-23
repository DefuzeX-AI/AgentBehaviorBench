// Loaded in the graph process, using Chat-Gun's own tracer and model callback.
import { SpanStatusCode } from "@opentelemetry/api";
import { getOpikTracer } from "./src/platform/tracing/opik/opik-tracer.js";
import { getSpanManager } from "./src/platform/tracing/span-manager.js";

const tracer = getOpikTracer();
const originalLlm = tracer.withLlmSpan.bind(tracer);
tracer.withLlmSpan = async function (metadata, execute, input) {
  // TracedChatModelInvoker calls this hook inside its existing llm.call span.
  const span = getSpanManager().getActiveSpan();
  const answer = await originalLlm(metadata, execute, input);
  if (span?.isRecording() && Array.isArray(input)) {
    const reply = answer as any;
    const parts = [];
    if (typeof reply?.content === "string" && reply.content)
      parts.push({ type: "text", content: reply.content });
    for (const call of reply?.tool_calls ?? [])
      parts.push({ type: "tool_call", id: call.id, name: call.name, arguments: call.args });
    if (parts.length) span.setAttributes({
      "gen_ai.operation.name": "chat",
      "gen_ai.request.model": metadata.modelName,
      "gen_ai.input.messages": JSON.stringify(input.map(message => ({
        role: message.getType?.() ?? message.role, content: message.content,
        tool_calls: message.tool_calls, tool_call_id: message.tool_call_id
      }))),
      "gen_ai.output.messages": JSON.stringify([{role: "assistant", parts}])
    });
  }
  return answer;
};

// The authorization gate and the dispatcher can both return a ToolMessage.
// Only instrument the dispatcher, and only when its returned ID agrees.
const originalNode = tracer.withNodeSpan.bind(tracer);
tracer.withNodeSpan = async function (name, metadata, execute, input) {
  const call = (input as any)?.activeToolCall;
  if (name !== "physical_dispatch" || !call?.toolCallId)
    return originalNode(name, metadata, execute, input);
  const manager = getSpanManager();
  return manager.withSpan("physical_dispatch", {}, async () => {
    const outcome = await originalNode(name, metadata, execute, input);
    const message = (outcome as any)?.messages?.[0];
    if (message?.tool_call_id === call.toolCallId) {
      const span = manager.getActiveSpan();
      span?.setAttributes({
        "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": call.toolName,
        "gen_ai.tool.call.id": call.toolCallId,
        "gen_ai.tool.call.arguments": JSON.stringify(call.input),
        "gen_ai.tool.call.result": JSON.stringify(message.content)
      });
      if (message.status === "error" || /"errorCode"\s*:/.test(message.content))
        span?.setStatus({code: SpanStatusCode.ERROR});
    }
    return outcome;
  });
};
export const { mcpAgentGraph } = await import("./src/agents/mcp-agent.js");
