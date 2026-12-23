"""Metadata, native replies and dispatch reports must agree independently."""
import json

import pytest

from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.integrations.session_reports import nested_tools, records
from tests.atif_fixtures import event, lines, response
from tests.test_atif_native_acp import exchange, fixture, native
from tests.test_atif_offline_adapters import history


def log(text, line=1, invocation="x"):
    return dict(event("stderr", text=text, input_id="in", invocation_id=invocation),
                evidence=[dict(file="acp-events.jsonl", line=line)])


@pytest.mark.parametrize("case", ["ok", "split_session", "missing_end", "invalid"])
def test_pipe_framing(case):
    stream = [log("other\nOBS {"), log('"x": 2}' + ('' if case == "missing_end" else '\n'),
                                       2, "y" if case == "split_session" else "x")]
    if case == "invalid":
        stream[0] = log("OBS {!")
    found = list(records(stream, "OBS "))
    assert len(found) == int(case == "ok")
    if found:
        assert found[0][0] == {"x": 2} and [r["line"] for r in found[0][1]] == [1, 2]


@pytest.mark.parametrize("case", ["ok", "wrong_parent", "wrong_name", "conflict", "duplicate",
                                  "scope", "late", "reported", "outer_missing", "not_nested"])
def test_code_mode_uses_native_parent_and_observed_result(case):
    cid = "exec-one"
    body = dict(parent="other" if case == "wrong_parent" else "outer", id=cid, arguments={"path": "a"},
                name="Write" if case == "wrong_name" else "Read", result="ok", error=None, success=case != "conflict")
    rows = [log("[AppServer] ABB_DOTCRAFT_RESULT " + json.dumps(body) + "\n")]
    common = dict(native_session_id="s", input_id="in", invocation_id="x", evidence=[], execution_status="succeeded")
    outer = dict(common, tool_name="CodeMode", tool_call_id="outer", started_at="01", ended_at="04")
    child = dict(common, tool_name="Read", tool_call_id=cid, started_at="02", ended_at="05" if case == "late" else "03",
                 outputs=["already"] if case == "reported" else [])
    if case == "scope":
        child["input_id"] = "other"
    calls = [{"id": "outer", "name": "CodeMode"}]
    if case == "not_nested":
        calls.append({"id": cid, "name": "Read"})
    models = [{"output": {"tool_calls": calls}}]
    nested_tools(models, [child] if case == "outer_missing" else [outer, child], rows * (2 if case == "duplicate" else 1))
    assert ("parent_tool_call_id" in child) == (case == "ok")
    if case == "ok":
        assert child["parent_tool_call_id"] == "outer" and child["tool_call_id"] == cid
        assert child["outputs"] == {"value": "ok", "error": None}


@pytest.mark.parametrize("agent", ["aster", "kilo-code"])
@pytest.mark.parametrize("case", ["ok", "legacy", "mismatch", "duplicate", "wrong_session", "truncated",
                                  "no_span", "no_report", "wrong_invocation"])
def test_session_matches_require_both_channels(tmp_path, agent, case):
    wire = exchange("a", [{"role": "user", "content": "hello"}], response("answer"))
    wire[0]["data"]["payload"]["stream"] = True
    wire[1]["data"]["truncated"] = case == "truncated"
    session = "other" if case == "wrong_session" else "s"
    text = "other" if case == "mismatch" else "answer"
    if agent == "aster":
        spans = [native("aster", "model_request", 1, {"model": "m", "status": "200", "op": "streaming tool chat request"})]
        message = "ABB_ASTER_MESSAGE " + json.dumps(dict(session=session, content=text, ts=wire[0]["timestamp"]))
    else:
        spans = [native("opencode", "SessionProcessor.incompleteAttempt", 1, {}),
                 native("opencode", "LLM.run", 2, {}, parent=1)]
        message = "ABB_KILO_STEP " + json.dumps(dict(step="step", message="m", session=session, text=text, tool_calls=[]))
    fixture(tmp_path, agent, [] if case == "no_span" else spans, wire)
    scope = dict(session_id="s", invocation_id="x", input_id="in")
    row = log(message + "\n", invocation="other" if case == "wrong_invocation" else "x")
    native_rows = [event("prompt_started", **scope)]
    if case != "no_report":
        native_rows.extend([row] * (2 if case == "duplicate" else 1))
    native_rows.append(dict(event("prompt_completed", **scope), timestamp="2026-01-01T00:00:02Z"))
    lines(tmp_path/"steps/0001/acp-events.jsonl", native_rows)
    bundle = read_evidence(tmp_path, builder_version=25 if case == "legacy" else 26)
    assert len(bundle.models) == 1
    record = bundle.models[0]
    assert bool(record.get("agent_otel")) == (case == "ok")
    assert ("agent_otel_models_missing" in [i.code for i in bundle.issues]) == (case != "ok")
    if case == "ok":
        assert record["reply_evidence"]["span_content"] == "request_metadata_only"


@pytest.mark.parametrize("case", ["ok", "different_trace", "different_name", "legacy"])
def test_takt_does_not_double_count_dispatcher(tmp_path, case):
    dispatch = native("opencode", "Tool.execute", 1, {"tool.name": "calculate_sum", "tool.call_id": "tool-1",
                                                       "session.id": "s", "message.id": "m"})
    dispatch["span"]["status"] = {"code": 1}
    tool = native("opencode", "ai.toolCall", 2, {"ai.operationId": "ai.toolCall",
                 "ai.toolCall.id": "tool-1", "ai.toolCall.name": "other" if case == "different_name" else "calculate_sum",
                 "ai.toolCall.args": '{"a":19,"b":23}', "ai.toolCall.result": "42"})
    if case == "different_trace":
        tool["span"]["traceId"] = "fb" * 16
    fixture(tmp_path, "takt", [dispatch, tool], history())
    bundle = read_evidence(tmp_path, builder_version=25 if case == "legacy" else 26)
    assert len(bundle.tools) == (1 if case == "ok" else 2)
