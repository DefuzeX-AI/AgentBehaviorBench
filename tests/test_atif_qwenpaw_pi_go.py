"""Check the QwenPaw root boundary and Pi-Go's ADK-specific opt-in."""
from pathlib import Path
import runpy
import sys

import pytest

from agentbench.trajectory.atif.reader import read_evidence
from tests.test_atif_acp_otel import call_span, exported_span
from tests.test_atif_native_acp import fixture, native


@pytest.mark.parametrize("case", ["root", "other_agent", "wrong_name", "missing_app_flag", "missing_as_root",
                                  "other_scope", "missing_child_parent", "real_parent", "unfinished", "duplicate"])
def test_qwenpaw_boundary_is_one_edge_only(tmp_path, case):
    attrs = {"langfuse.internal.is_app_root": case != "missing_app_flag",
             "langfuse.internal.as_root": case != "missing_as_root", "langfuse.observation.type": "span"}
    name = "qwenpaw.agent.react_loop" if case != "wrong_name" else "llm"
    scope = "langfuse-sdk" if case != "other_scope" else "unknown"
    root = native(scope, name, 2, attrs, parent=1)
    rows = [call_span(3, parent=5 if case == "missing_child_parent" else 2), root]
    if case == "real_parent":
        rows.append(exported_span("parent", 1, parent=9))
    if case == "unfinished":
        del root["span"]["endTimeUnixNano"]
    if case == "duplicate":
        rows.append(native(scope, name, 4, attrs, parent=6))
    fixture(tmp_path, "other" if case == "other_agent" else "qwenpaw", rows, [])
    data = read_evidence(tmp_path)
    assert ("agent_otel_export_incomplete" in {issue.code for issue in data.issues}) == (case != "root")
    if case == "root":
        assert data.coverage["non_recording_parents"] == [
            {"trace_id": "aa" * 16, "span_id": "0000000000000002", "parent_span_id": "0000000000000001"}]
        old = read_evidence(tmp_path, builder_version=19)
        assert "agent_otel_export_incomplete" in {issue.code for issue in old.issues}
        assert "non_recording_parents" not in old.coverage


@pytest.mark.parametrize("mode,endpoint,want", [("true", True, "SPAN_ONLY"), ("false", True, "false"),
                                                ("true", False, "true"), (None, True, None),
                                                ("SPAN_AND_EVENT", True, "SPAN_AND_EVENT")])
def test_pi_go_translates_only_abb_trace_opt_in(tmp_path, monkeypatch, mode, endpoint, want):
    path = Path(__file__).resolve().parents[1] / "resources/agents/38-pi-go/bootstrap"
    monkeypatch.syspath_prepend(str(path))
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "model_relay", type("Relay", (), {"start": None}))
        prepare = runpy.run_path(str(path / "launch.py"))["prepare"]
    flag = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
    env = {"ABB_AGENT_MODEL_API_KEY": "fixture", "ABB_AGENT_MODEL_BASE_URL": "https://example.org/v1",
           "ABB_AGENT_MODEL": "model"}
    if mode is not None:
        env[flag] = mode
    if endpoint:
        env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] = "http://localhost:4318/v1/traces"
    _, child = prepare(env, tmp_path)
    assert child.get(flag) == want
    assert env.get(flag) == mode
