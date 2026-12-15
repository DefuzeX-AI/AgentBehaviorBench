import json

import pytest

from agentbench.harness.otel import create_session
from agentbench.harness.otel.config import parse_config
from agentbench.trajectory.evidence.otel import operations
from agentbench.trajectory.atif.sources.acp_otel import AcpOtelSource
from agentbench.trajectory.atif.sources.langfuse import LangfuseSource, generation_usage
from tests.test_atif_acp_otel import exported_span


def test_acp_langfuse_openai_call_matches_the_tool_metadata():
    request = {"messages": [{"role": "user", "content": "Read demo.txt"}], "tools": []}
    call = {"id": "call-42", "type": "function", "function": {"name": "read", "arguments": '{"path":"demo.txt"}'}}
    generation = exported_span("llm", 1, **{
        "langfuse.observation.type": "generation", "langfuse.observation.input": request,
        "langfuse.observation.output": {"role": "assistant", "content": None, "tool_calls": [call]},
    })
    execution = exported_span("tool.read", 2, parent=1, **{
        "langfuse.observation.type": "tool", "langfuse.observation.metadata.tool_call_id": '"call-42"',
        "langfuse.observation.metadata.tool_name": '"read"', "langfuse.observation.input": {"path": "demo.txt"},
        "langfuse.observation.output": {"content": "demo output"},
    })
    for row in (generation, execution):
        row["scope"]["name"] = "langfuse-sdk"
    source, issues = AcpOtelSource(), []
    refs = [{"file": "otel/spans.jsonl", "line": i, "raw": row} for i, row in enumerate((generation, execution), 1)]
    model, tool = [source.adopt(item, issues) for item in operations(refs)]
    assert not issues
    assert model["input"] == request
    assert model["output"]["tool_calls"] == [{"id": "call-42", "name": "read", "arguments": {"path": "demo.txt"}}]
    assert (tool["tool_call_id"], tool["tool_name"], tool["outputs"]) == ("call-42", "read", "demo output")


def test_langfuse_langchain_message_with_role_preserves_tool_arguments():
    row = exported_span("chat", 1, **{
        "langfuse.observation.type": "generation",
        "langfuse.observation.input": [{"role": "user", "content": "Read demo.txt"}],
        "langfuse.observation.output": {"role": "assistant", "tool_calls": [
            {"id": "call-42", "name": "read", "args": {"path": "demo.txt"}, "type": "tool_call"}]},
    })
    row["scope"]["name"] = "langfuse-sdk"
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": row}])
    model = AcpOtelSource().adopt(item, [])
    assert model["output"]["tool_calls"] == [{"id": "call-42", "name": "read", "arguments": {"path": "demo.txt"}}]


@pytest.mark.parametrize("metadata_id", [None, "call-42", "other-call"])
def test_js_tool_message_call_identity(metadata_id):
    output = {"lc": 1, "type": "constructor", "id": ["langchain_core", "messages", "ToolMessage"],
              "kwargs": {"tool_call_id": "call-42", "name": "read", "content": "example"}}
    attributes = {"langfuse.observation.type": "tool", "langfuse.observation.output": output}
    if metadata_id:
        attributes["langfuse.observation.metadata.tool_call_id"] = metadata_id
    row = exported_span("read", 1, **attributes)
    row["scope"]["name"] = "langfuse-sdk"
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": row}])
    issues = []
    tool = AcpOtelSource().adopt(item, issues)
    if metadata_id == "other-call":
        assert tool["tool_call_id"] is None
        assert [issue.code for issue in issues] == ["tool_id_conflict"]
    else:
        assert not issues
        assert (tool["tool_call_id"], tool["outputs"]) == ("call-42", "example")


@pytest.mark.parametrize("name,call_id,linked", [("read", "x", True), ("write", "x", False), ("write", "y", False)])
def test_inner_error_and_tool_identity(name, call_id, linked):
    body = {"tool_call_id": call_id, "name": name, "content": "failure", "status": "error"}
    row = exported_span("read", 1, **{
        "langfuse.observation.type": "tool", "langfuse.observation.metadata.tool_call_id": "x",
        "langfuse.observation.output": {"lc": 1, "type": "constructor",
            "id": ["langchain_core", "messages", "ToolMessage"], "kwargs": body}})
    row["scope"]["name"] = "langfuse-sdk"
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": row}])
    issues = []
    tool = AcpOtelSource().adopt(item, issues)
    assert tool["execution_status"] == "error"
    assert tool["tool_call_id"] == ("x" if linked else None)
    assert [issue.code for issue in issues] == ([] if linked else ["tool_id_conflict"])


def test_visible_reply_blocks_must_match_in_order():
    from agentbench.trajectory.atif.sources.response_coverage import _key
    parts = [{"type": "text", "text": "a"}, {"type": "reasoning", "reasoning": "internal"},
             {"type": "text", "text": " b"}]
    assert _key({"text": parts}) == _key({"text": "a b"})
    assert _key({"text": parts[::-1]}) != _key({"text": "a b"})
    assert _key({"text": [parts[1]]}) is None
    assert _key({"text": [*parts, {"type": "image"}]}) is None


def test_network_reply_coverage_respects_multiplicity_and_delivery(tmp_path):
    from agentbench.trajectory.atif.export import build_export
    from tests.test_atif_acp_otel import attempt
    from tests.atif_fixtures import lines, response, event
    row = exported_span("chat", 1, **{
        "langfuse.observation.type": "generation", "langfuse.observation.input": [],
        "langfuse.observation.output": {"role": "assistant", "content": "delivered"}})
    row["scope"]["name"] = "langfuse-sdk"
    attempt(tmp_path, [row])
    reply = event("llm_response", payload=response("upstream"), client_payload=response("delivered"))
    lines(tmp_path / "network.jsonl", [reply, reply, event("llm_response", payload={})])
    result, bundle = build_export(tmp_path, source="langfuse")
    assert result.validation["status"] == "partial"
    assert bundle.coverage["model_responses"] == {"file": "network.jsonl", "matched": 1,
        "unmatched_lines": [2], "unverifiable_lines": [3], "model_records": 1}
    assert any(i.code == "model_response_gap" for i in bundle.issues)


@pytest.mark.parametrize("visible", [True, False])
def test_orphan_visibility_never_confers_ownership(tmp_path, visible):
    from agentbench.trajectory.atif.export import build_export
    from agentbench.trajectory.atif.slim import stored_document
    from tests.test_atif_acp_otel import attempt
    from tests.atif_fixtures import save

    row = exported_span("chat", 2, parent=1, **{
        "langfuse.observation.type": "generation", "langfuse.observation.input": [],
        "langfuse.observation.output": {"role": "assistant", "content": "observed"}})
    row["scope"]["name"] = "langfuse-sdk"
    attempt(tmp_path, [row], adapter="langgraph")
    path = tmp_path / "request/target.json"
    target = json.loads(path.read_text())
    target["runtime"]["atif"] = {"source": "langfuse"}
    if visible:
        target["runtime"]["atif"]["unassigned_steps"] = True
    save(path, target)
    result, _ = build_export(tmp_path)
    assert result.validation["status"] == "partial"
    assert result.validation["observed_models"] == result.validation["unassigned_records"] == 1
    assert result.validation["assigned_records"] == 0
    assert {"missing_parent", "unassigned_record"} <= {i["code"] for i in result.validation["issues"]}
    stored = stored_document(result.document, tmp_path)
    assert len(stored["extra"]["abb"]["unassigned_records"]) == int(not visible)
    models = [s for s in stored["steps"] if s.get("llm_call_count")]
    assert len(models) == int(visible)
    if visible:
        assert models[0]["message"] == "observed"
        detail = models[0]["extra"]["abb"]
        assert detail["owner"] == "unknown"
        assert detail["evidence"] == [{"file": "otel/spans.jsonl", "line": 1}]


@pytest.mark.parametrize("failed", [True, False])
def test_generation_without_a_reply(failed):
    span = exported_span("chat", 1, **{
        "langfuse.observation.type": "generation",
        "langfuse.observation.input": [{"role": "user", "content": "hello"}],
        "langfuse.observation.level": "ERROR" if failed else "DEFAULT",
    })
    span["scope"]["name"] = "langfuse-sdk"
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": span}])
    source, issues = LangfuseSource(), []
    source.recorded(None, include_network=False, issues=issues)
    record = source.adopt(item, issues)
    if failed:
        assert record["kind"] == "model" and record["status"] == "error"
        assert record["output"]["text"] is None
        assert [issue.code for issue in issues] == ["unfinished_or_failed_model"]
    else:
        assert record is None
        assert [issue.code for issue in issues] == ["missing_generation_output"]


def test_official_callback_exports_generation_and_tool(tmp_path):
    pytest.importorskip("langfuse.langchain")
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    @tool
    def echo(value: str) -> str:
        """Return the value."""
        return value

    call = {"name": "echo", "args": {"value": "ping"}, "id": "call-1", "type": "tool_call"}
    model = FakeMessagesListChatModel(responses=[AIMessage(content="", tool_calls=[call])])
    session = create_session(parse_config({"framework": "langgraph"}), tmp_path, "test-graph")
    try:
        session.attach(None, "langgraph", "test-graph")
        assert session.handler is not None
        config = {"callbacks": [session.handler], "metadata": {"abb_invocation_id": "invoke-1"}}
        model.invoke("Call echo", config=config)
        echo.invoke(call, config=config)
    finally:
        session.close()

    rows = (tmp_path / "spans.jsonl").read_text(encoding="utf-8").splitlines()
    refs = ({"file": "otel/spans.jsonl", "line": n, "raw": json.loads(row)} for n, row in enumerate(rows, 1))
    source, issues = LangfuseSource(), []
    source.recorded(None, include_network=False, issues=issues)
    records = {record["kind"]: record for item in operations(refs) if (record := source.adopt(item, issues))}
    assert not issues
    assert records["model"]["output"]["tool_calls"] == [{"id": "call-1", "name": "echo", "arguments": {"value": "ping"}}]
    assert records["tool"]["tool_call_id"] == "call-1"
    assert records["tool"]["input_arguments"] == {"value": "ping"}
    assert records["tool"]["outputs"] == "ping"
    assert all(record["invocation_id"] == "invoke-1" for record in records.values())


def test_exclusive_langfuse_usage_and_overlapping_priority_tiers():
    usage = generation_usage({"input": 21, "input_cache_read": 9, "input_priority": 30,
                              "output": 2, "output_reasoning": 4, "total": 36})
    assert usage["prompt_tokens"] == 30 and usage["completion_tokens"] == 6
    assert usage["prompt_tokens_details"] == {"cached_tokens": 9}
