"""Read Vercel AI SDK's provider and tool spans. Wrapper spans remain evidence."""
from . import decode_value as decode


def attributes(scope, name, attrs):
    if scope.get("name") not in ("ai", "opencode") or attrs.get("ai.operationId") != name:
        return attrs
    if name == "ai.toolCall":
        if not attrs.get("ai.toolCall.id") or not attrs.get("ai.toolCall.name"):
            return attrs
        return {**attrs, "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": attrs["ai.toolCall.name"], "gen_ai.tool.call.id": attrs["ai.toolCall.id"],
                "gen_ai.tool.call.arguments": attrs.get("ai.toolCall.args"),
                "gen_ai.tool.call.result": attrs.get("ai.toolCall.result")}
    if name not in ("ai.streamText.doStream", "ai.generateText.doGenerate", "ai.generateObject.doGenerate"):
        return attrs
    result = {**attrs, "gen_ai.operation.name": "chat"}
    messages = decode(attrs.get("ai.prompt.messages"))
    if not isinstance(messages, list):
        return result
    result["gen_ai.input.messages"] = messages
    calls = decode(attrs.get("ai.response.toolCalls", []))
    if not isinstance(calls, list) or any(not isinstance(call, dict) or not call.get("toolCallId")
            or not call.get("toolName") or "input" not in call for call in calls):
        return result
    parts = []
    text = attrs.get("ai.response.text")
    if isinstance(text, str):
        parts.append({"type": "text", "content": text})
    for call in calls:
        parts.append({"type": "tool_call", "id": call["toolCallId"], "name": call["toolName"],
                      "arguments": decode(call["input"])})
    if parts:
        reasoning = attrs.get("ai.response.reasoning")
        if scope.get("name") == "opencode" and isinstance(reasoning, str) and reasoning:
            parts.insert(0, {"type": "reasoning", "content": reasoning})
        result["gen_ai.output.messages"] = [{"role": "assistant", "parts": parts,
                                            "finish_reason": attrs.get("ai.response.finishReason")}]
    if "ai.prompt.tools" in attrs:
        result["gen_ai.tool.definitions"] = decode(attrs["ai.prompt.tools"])
    return result
