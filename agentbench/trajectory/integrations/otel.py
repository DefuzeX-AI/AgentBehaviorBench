"""Normalize known instrumentation scopes before generic GenAI decoding."""
from ..content import model_output
from . import decode_json, gemini_otel, openinference, vercel_ai


def chat_message_attributes(attrs):
    """Translate OpenAI assistant messages embedded in GenAI attributes."""
    messages = decode_json(attrs.get("gen_ai.output.messages"))
    if not isinstance(messages, list) or not messages:
        return attrs
    normalized = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return attrs
        if "parts" in message:
            normalized.append(message)
            continue
        output = model_output({"choices": [{"message": message}]})
        parts = [{"type": kind, "content": output[kind]} for kind in ("text", "reasoning")
                 if isinstance(output[kind], str) and output[kind]]
        parts.extend({"type": "tool_call", **call} for call in output["tool_calls"])
        if not parts:
            return attrs
        normalized.append({"role": "assistant", "parts": parts})
    return {**attrs, "gen_ai.operation.name": "chat", "gen_ai.output.messages": normalized}


def attributes(data, *, legacy):
    scope = data["scope"]
    attrs = gemini_otel.attributes(scope, data["attributes"])
    if legacy:
        return attrs
    attrs = vercel_ai.attributes(scope, data["name"], attrs)
    if scope.get("name") == "lmnr.tracer" and attrs.get("lmnr.span.type") == "LLM":
        return chat_message_attributes(attrs)
    if scope.get("name") == openinference.LANGCHAIN_JS_SCOPE and attrs.get("openinference.span.kind") == "TOOL":
        return openinference.langchain_js_tool(attrs)
    return attrs


def normalize_operations(parsed, acp_sessions):
    """Resolve provider-specific dispatcher spans and native session prefixes."""
    # Docker Agent emits an execute_tool dispatcher and an inner execution
    # carrying the arguments/result. A denied call can have only the dispatcher.
    handlers = {(item["trace_id"], item["parent_span_id"], item["tool_call_id"])
                for item in parsed if item["scope"].get("name") == "docker-agent"
                and item["kind"] == "tool" and item["parent_span_id"] and item["tool_call_id"]
                and item["name"] in ("runtime.tool.handler", "runtime.tool.handler.runtime")}
    for item in parsed:
        # Bub namespaces its conversation by the transport channel. Resolve only
        # the default ACP channel and only to a session observed in this run.
        session = item["native_session_id"]
        if item["scope"].get("name") == "bub" and isinstance(session, str) and session.startswith("acp-server:"):
            native = session.removeprefix("acp-server:")
            if native in acp_sessions and session not in acp_sessions:
                item = {**item, "native_session_id": native}
        if (item["scope"].get("name") == "docker-agent" and item["name"] == "runtime.tool.call"
                and (item["trace_id"], item["span_id"], item["tool_call_id"]) in handlers):
            yield {**item, "kind": "span"}
        else:
            yield item
