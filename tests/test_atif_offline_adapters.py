"""v19 offline adapters preserve distinct execution and delivery evidence."""
import json

import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import stored_document
from agentbench.trajectory.integrations import llxprt, prompts
from tests.atif_fixtures import call, lines, response, save
from tests.test_atif_acp_wire import setup_run
from tests.test_atif_native_acp import exchange, fixture, native


def history(value="42"):
    messages = [{"role": "assistant", "tool_calls": [call()]},
                {"role": "tool", "tool_call_id": "tool-1", "content": value}]
    rows = exchange("a", [], response("", [call()])) + exchange("b", messages, response())
    rows[2]["timestamp"] = "2026-01-01T00:00:01+00:00"
    return rows


@pytest.mark.parametrize("case", ["ok", "error", "duplicate", "no_end", "conflict", "wrong_agent", "wrong_name"])
def test_takt_needs_real_execution_and_result(tmp_path, case):
    attrs = {"tool.name": "other" if case == "wrong_name" else "calculate_sum",
             "tool.call_id": "tool-1", "session.id": "s", "message.id": "m"}
    spans = [native("opencode", "Tool.execute", i, attrs) for i in range(1, 3 if case == "duplicate" else 2)]
    for span in spans:
        span["span"]["status"] = {"code": 2 if case == "error" else 1}
    if case == "no_end":
        del spans[0]["span"]["endTimeUnixNano"]
    rows = history()
    if case == "conflict":
        rows[2]["data"]["payload"]["messages"][0]["tool_calls"][0]["function"]["arguments"] = "{}"
    fixture(tmp_path, "other" if case == "wrong_agent" else "takt", spans, rows)
    result, data = build_export(tmp_path)
    assert not read_evidence(tmp_path, builder_version=18).tools
    assert result.validation["status"] == "partial"
    if case in ("ok", "error"):
        tool, = data.tools
        assert tool["execution_status"] == ("error" if case == "error" else "succeeded")
        assert tool["output_source"] == "model_request_tool_message"
        assert tool["outputs"] == "42"
        assert {e["file"] for e in tool["evidence"]} == {"network.jsonl", "otel/spans.jsonl"}
    else:
        assert not data.tools


@pytest.mark.parametrize("case", ["ok", "child", "child_conflict", "wrong_args", "wrong_result", "duplicate", "unknown"])
def test_home_action_requires_matching_tool_message(tmp_path, case):
    args = {"a": True if case == "wrong_args" else 19, "b": 23}
    emitted = {"id": "tool-1", "name": "calculate_sum", "args": args, "type": "tool_call"}
    msg = {"type": "tool", "data": {"id": "parent", "name": "calculate_sum", "tool_call_id": "tool-1",
           "content": "43" if case == "wrong_result" else "42", "status": "unknown" if case == "unknown" else "error"}}
    attrs = {"openinference.span.kind": "CHAIN",
             "input.value": json.dumps({"messages": [{"type": "ai", "data": {"tool_calls": [emitted]}}]}),
             "output.value": json.dumps({"messages": [msg]})}
    scope = "openinference.instrumentation.langchain"
    spans = [native(scope, "action", 1, attrs)]
    if case == "duplicate":
        spans.append(native(scope, "action", 2, attrs))
    if case.startswith("child"):
        msg["data"].update(id="child", content="43" if case == "child_conflict" else "42")
        spans.append(native(scope, "calculate_sum", 2, {"openinference.span.kind": "TOOL",
                            "output.value": json.dumps(msg)}, parent=1))
    fixture(tmp_path, "home-generative-agent", spans, history())
    result, data = build_export(tmp_path)
    if case in ("ok", "child"):
        tool, = data.tools
        assert tool["execution_status"] == "error" and tool["outputs"] == "42"
        assert len(tool["evidence"]) == len(spans)
        assert result.validation["tool_evidence"] == {"exact": 1}
    else:
        assert not any(t.get("tool_call_id") for t in data.tools)


@pytest.mark.parametrize("case", ["ok", "other", "changed_text", "extra_suffix"])
def test_llxprt_preserves_raw_text_and_checks_both_directions(tmp_path, case):
    rows = setup_run(tmp_path)
    user = rows[0]["data"]["payload"]["messages"][0]
    user["content"] += "\nUse TODO List to organize this effort."
    if case == "extra_suffix":
        user["content"] += " Extra"
    raw = "📋delivered text" + ("!" if case == "changed_text" else "")
    rows[-1]["data"]["payload"] = response(raw)
    lines(tmp_path / "network.jsonl", rows)
    save(tmp_path / "run.json", {"run_id": "run-a", "agent_id": "other" if case == "other" else "llxprt-code",
                                 "status": "succeeded"})
    result, data = build_export(tmp_path)
    doc = stored_document(result.document, tmp_path)
    assert doc["steps"][-2]["message"] == raw
    assert doc["steps"][-1]["message"] == "delivered text"
    assert doc["steps"][-1]["extra"]["abb"]["kind"] == "acp_reply"
    assert data.models[-1]["output"]["text"] == raw
    assert result.validation["status"] == ("complete" if case == "ok" else "partial")
    assert "unconfirmed_acp_reply" in {i.code for i in read_evidence(tmp_path, builder_version=18).issues}


def test_llxprt_does_not_strip_arbitrary_symbols_or_reorder_segments():
    assert llxprt.display("✅🟢🔶📋💻 ⚠️ ❌") == "[OK] WARNING: [ERROR]"
    assert llxprt.display("结果 — €500!") == "结果 — €500!"
    models = [dict(output={"text": t}, sources=["network"], status="complete", raw_response={})
              for t in ("✅first", "✅last")]
    parts = [dict(text=t, session="s", evidence=[{"file": "a", "line": i}])
             for i, t in enumerate(("[OK]last", "[OK]first"))]
    assert not llxprt.confirm_delivery(models, parts, "[OK]last[OK]first")
    assert all(m["sources"] == ["network"] for m in models)


def test_dotcraft_requires_title_and_actual_main_prompt():
    def wire(content):
        return {"input": {"messages": [{"role": "user", "content": content}]}, "raw_request": {}}
    first = wire(prompts._TITLE + "hello")
    main = wire([{"type": "text", "text": text} for text in ("hello", prompts._CHANNEL)])
    assert not prompts.confirm_prompt("dotcraft", [first], "hello")
    assert not prompts.confirm_prompt("dotcraft", [first, wire("hello!")], "hello")
    assert not prompts.confirm_prompt("other", [first, main], "hello")
    assert prompts.confirm_prompt("dotcraft", [first, main], "hello")
    assert main["prompt_transform"] == "dotcraft_request_source"
