"""OpenInference message envelopes for OpenAI and LangChain SDKs."""
from collections import defaultdict

from ..content import framework_input, framework_output, model_input, model_output
from . import decode_json

LANGCHAIN_JS_SCOPE = "@arizeai/openinference-instrumentation-langchain"


def js_message(value, *classes):
    if (isinstance(value, dict) and value.get("type") == "constructor"
            and value.get("id") in (["langchain_core", "messages", cls] for cls in classes)
            and isinstance(value.get("kwargs"), dict)):
        return value["kwargs"]
    return None


def langchain_js_tool(attrs):
    output = decode_json(attrs.get("output.value"))
    value = output.get("output") if isinstance(output, dict) else None
    if isinstance(value, dict) and value.get("lg_name") == "Command":
        update = value.get("update")
        messages = update.get("messages") if isinstance(update, dict) else None
        if not isinstance(messages, list) or len(messages) != 1:
            return attrs
        value = messages[0]
    message = js_message(value, "ToolMessage")
    if message and message.get("name") and attrs.get("tool.name", message["name"]) != message["name"]:
        return attrs
    if not message or not isinstance(message.get("tool_call_id"), str) or not message["tool_call_id"]:
        return attrs
    if attrs.get("gen_ai.tool.call.id", message["tool_call_id"]) != message["tool_call_id"]:
        return attrs
    result = message.get("content")
    if message.get("status") == "error":
        result = {"isError": True, "content": result}
    return {**attrs, "gen_ai.tool.call.id": message["tool_call_id"], "gen_ai.tool.call.result": result}


def langchain_js_errors(items):
    """A failed TOOL may throw before recording output. Its CHAIN catches the error."""
    parents, children = {}, defaultdict(list)
    for span in items:
        if span["scope"].get("name") != LANGCHAIN_JS_SCOPE or not span.get("trace_id"):
            continue
        if span["kind"] == "tool" and span.get("parent_span_id"):
            children[span["trace_id"], span["parent_span_id"]].append(span)
        elif span["attributes"].get("openinference.span.kind") == "CHAIN":
            parents[span["trace_id"], span["span_id"]] = span
    for key, group in children.items():
        parent = parents.get(key)
        if not parent or len(group) != 1:
            continue
        tool = group[0]
        attrs, chain = tool["attributes"], parent["attributes"]
        if (tool.get("tool_call_id") or tool["status"].get("code") != 2
                or "output.value" in attrs or "gen_ai.tool.call.result" in attrs
                or (attrs.get("session.id") and chain.get("session.id") not in (None, attrs["session.id"]))):
            continue
        output = decode_json(chain.get("output.value"))
        messages = output.get("messages") if isinstance(output, dict) else None
        if not isinstance(messages, list) or len(messages) != 1:
            continue
        message = js_message(messages[0], "ToolMessage")
        if (message and message.get("status") == "error" and message.get("content")
                and message.get("name") == (attrs.get("tool.name") or tool["name"])
                and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"]):
            yield tool, parent, message


def model(item):
    """Read documented SDK payloads kept on OpenInference model spans."""
    attrs = item["attributes"]
    scope = item.get("scope", {}).get("name")
    if attrs.get("openinference.span.kind") != "LLM" or scope not in (
        "openinference.instrumentation.openai", "openinference.instrumentation.langchain", LANGCHAIN_JS_SCOPE
    ):
        return None
    request = decode_json(attrs.get("input.value"))
    response = decode_json(attrs.get("output.value"))
    if not isinstance(response, dict):
        return None
    if scope == "openinference.instrumentation.openai":
        choices = response.get("choices")
        if response.get("object") == "response":
            items = response.get("output")
            if (response.get("status") != "completed" or not isinstance(items, list)
                    or not any(isinstance(part, dict) and (
                        part.get("type") == "function_call" and part.get("call_id") and part.get("name")
                        or part.get("type") == "message" and part.get("role") == "assistant") for part in items)):
                return None
        elif (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
              or not isinstance(choices[0].get("message"), dict) or choices[0]["message"].get("role") != "assistant"):
            return None
        output = model_output(response)
        inputs = model_input(request)
    else:
        groups = response.get("generations")
        if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], list) or len(groups[0]) != 1:
            return None
        generation = groups[0][0]
        message = generation.get("message") if isinstance(generation, dict) else None
        value = message.get("kwargs") if isinstance(message, dict) and message.get("type") == "constructor" else None
        if scope == LANGCHAIN_JS_SCOPE:
            value = js_message(message, "AIMessage", "AIMessageChunk")
            if value is None:
                return None
            info = generation.get("generationInfo")
            generation = {**generation, "generation_info": info if isinstance(info, dict) else {}}
        elif not isinstance(value, dict) or value.get("type") not in ("ai", "AIMessageChunk"):
            return None
        output = framework_output({"generations": [[{**generation, "message": value}]]})
        inputs = framework_input(request.get("messages") if isinstance(request, dict) else request)
    if not (output.get("text") or output.get("tool_calls") or output.get("reasoning")):
        return None
    return {"input": inputs, "output": output}
