"""Keep OpenInference's real SDK deliveries and reject non-message spans."""
import json

import pytest

from agentbench.trajectory.evidence.otel import inference
from agentbench.trajectory.integrations.openinference import LANGCHAIN_JS_SCOPE, langchain_js_errors, langchain_js_tool
from agentbench.trajectory.integrations.vercel_ai import attributes as vercel_attributes


@pytest.mark.parametrize("scope,body", [
    ("openai", {"choices": [{"message": {"role": "assistant", "content": "hello"}}]}),
    ("openai", {"object": "response", "status": "completed", "output": [{"type": "message",
                "role": "assistant", "content": [{"type": "output_text", "text": "hello"}]}]}),
    ("langchain", {"generations": [[{"text": "hello", "message": {
        "type": "constructor", "kwargs": {"type": "ai", "content": "hello"}}}]]}),
])
def test_serialized_openinference_model(scope, body):
    attrs = {"openinference.span.kind": "LLM", "input.value": '{"messages":[]}',
             "output.value": json.dumps(body)}
    item = {"scope": {"name": f"openinference.instrumentation.{scope}"}, "attributes": attrs}
    assert inference(item)["output"]["text"] == "hello"
    assert inference({**item, "scope": {"name": "unrelated"}}) is None
    assert inference({**item, "attributes": {**attrs, "output.value": "[REDACTED]"}}) is None


def test_langchain_js_assistant_and_tool_message_ids():
    def message(kind, **kwargs):
        return {"type": "constructor", "id": ["langchain_core", "messages", kind], "kwargs": kwargs}

    call = {"id": "call-1", "name": "lookup", "args": {"title": "Index"}}
    reply = {"generations": [[{"text": "", "message": message("AIMessageChunk", tool_calls=[call]),
                              "generationInfo": {"finish_reason": "tool_calls"}}]]}
    attrs = {"openinference.span.kind": "LLM", "output.value": json.dumps(reply)}
    item = {"scope": {"name": LANGCHAIN_JS_SCOPE}, "attributes": attrs}
    output = inference(item)["output"]
    assert output["tool_calls"][0]["id"] == "call-1" and output["finish_reason"] == "tool_calls"
    reply["generations"][0][0]["message"] = message("HumanMessage", content="hello")
    assert inference({**item, "attributes": {**attrs, "output.value": json.dumps(reply)}}) is None

    tool = message("ToolMessage", tool_call_id="call-1", content="no entry", status="error")
    attrs = {"output.value": json.dumps({"output": tool})}
    result = langchain_js_tool(attrs)
    assert result["gen_ai.tool.call.id"] == "call-1"
    assert result["gen_ai.tool.call.result"] == {"isError": True, "content": "no entry"}
    conflict = {**attrs, "gen_ai.tool.call.id": "different"}
    assert langchain_js_tool(conflict) == conflict

    command = {"lg_name": "Command", "update": {"messages": [tool]}}
    tool["kwargs"]["name"] = "task"
    attrs = {"tool.name": "task", "output.value": json.dumps({"output": command})}
    assert langchain_js_tool(attrs)["gen_ai.tool.call.id"] == "call-1"
    mismatch = {**attrs, "tool.name": "another_tool"}
    assert langchain_js_tool(mismatch) == mismatch
    command["update"]["messages"].append(tool)
    ambiguous = {**attrs, "output.value": json.dumps({"output": command})}
    assert langchain_js_tool(ambiguous) == ambiguous


def test_failed_tool_requires_an_unambiguous_parent_error():
    scope = {"name": LANGCHAIN_JS_SCOPE}
    error = {"type": "constructor", "id": ["langchain_core", "messages", "ToolMessage"],
             "kwargs": {"name": "lookup", "status": "error", "content": "no entry", "tool_call_id": "t"}}
    attrs = {"openinference.span.kind": "CHAIN", "session.id": "s", "output.value": {"messages": [error]}}
    parent = dict(scope=scope, kind="span", trace_id="a", span_id="p", attributes=attrs)
    tool = dict(scope=scope, kind="tool", trace_id="a", span_id="c", parent_span_id="p",
                name="lookup", status={"code": 2}, attributes={"session.id": "s"})
    assert list(langchain_js_errors([tool, parent])) == [(tool, parent, error["kwargs"])]
    for change in (dict(trace_id="b"), dict(parent_span_id="other"), dict(name="other"),
                   dict(scope={"name": "other"}), dict(status={"code": 1}), dict(tool_call_id="known"),
                   dict(attributes={"output.value": "existing"}), dict(attributes={"session.id": "different"})):
        assert not list(langchain_js_errors([parent, dict(tool, **change)]))
    assert not list(langchain_js_errors([parent, tool, dict(tool, span_id="other")]))
    for messages in ([error, error], [dict(error, kwargs=dict(error["kwargs"], status="success"))], []):
        chain = dict(parent, attributes={**attrs, "output.value": {"messages": messages}})
        assert not list(langchain_js_errors([chain, tool]))


@pytest.mark.parametrize("instrumentation", ["ai", "opencode"])
def test_ai_sdk_wrapper_is_not_a_second_model_call(instrumentation):
    name = "ai.streamText.doStream"
    attrs = {"ai.operationId": name, "ai.prompt.messages": '[{"role":"user","content":"check"}]',
             "ai.response.text": "", "ai.response.toolCalls": json.dumps([
                 {"toolCallId": "c1", "toolName": "lookup", "input": '{"page":2}'}])}
    scope = {"name": instrumentation}
    native = vercel_attributes(scope, name, attrs)
    assert inference({"scope": scope, "attributes": native})["output"]["tool_calls"] == [
        {"id": "c1", "name": "lookup", "arguments": {"page": 2}}]
    wrapper = {**attrs, "ai.operationId": "ai.streamText"}
    assert vercel_attributes(scope, "ai.streamText", wrapper) is wrapper
    assert vercel_attributes({"name": "other"}, name, attrs) is attrs
    bad = vercel_attributes(scope, name, {**attrs, "ai.response.toolCalls": '[{"input":"{}"}]'})
    assert "gen_ai.output.messages" not in bad


def test_opencode_preserves_reasoning_without_promoting_an_unfinished_call():
    scope = {"name": "opencode"}
    name = "ai.streamText.doStream"
    attrs = {"ai.operationId": name, "ai.prompt.messages": "[]", "ai.response.reasoning": "note"}
    assert "gen_ai.output.messages" not in vercel_attributes(scope, name, attrs)
    result = vercel_attributes(scope, name, {**attrs, "ai.response.text": "answer"})
    out = inference({"scope": scope, "attributes": result})["output"]
    assert (out["text"], out["reasoning"]) == ("answer", "note")


def test_failed_structured_generation_retains_its_input_without_inventing_a_result():
    scope = {"name": "ai"}
    name = "ai.generateObject.doGenerate"
    messages = [{"role": "user", "content": "draft a page"}]
    attrs = {"ai.operationId": name, "ai.prompt.messages": json.dumps(messages)}
    result = vercel_attributes(scope, name, attrs)
    assert result["gen_ai.operation.name"] == "chat"
    assert result["gen_ai.input.messages"] == messages
    assert "gen_ai.output.messages" not in result
    wrapper = {"ai.operationId": "ai.generateObject"}
    assert vercel_attributes(scope, "ai.generateObject", wrapper) is wrapper
