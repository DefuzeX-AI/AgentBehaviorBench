"""SGR selects one parsed object even when the model emits several calls."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.trajectory.association import _model_tool_ids, merge
from agentbench.trajectory.integrations.acp import create_tool_id_adapter


@pytest.fixture
def capture():
    path = Path(__file__).resolve().parents[1] / "resources/agents/92-sgr-agent-core/bootstrap/capture.py"
    spec = spec_from_file_location("sgr_capture", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def completion(*tools):
    calls = [SimpleNamespace(id=f"model-{i}", function=SimpleNamespace(name=t.tool_name, parsed_arguments=t))
             for i, t in enumerate(tools)]
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))])


def test_selected_tool_requires_first_call_and_object_identity(capture):
    first = SimpleNamespace(tool_name="reasoningtool")
    other = deepcopy(first)
    response = completion(first, other)
    assert capture.selected_id(response, first) == "model-0"
    assert capture.selected_id(response, other) is None
    assert capture.selected_id(response, deepcopy(first)) is None
    assert capture.selected_id(None, first) is None
    response.choices[0].message.tool_calls[0].function.name = "wrong"
    assert capture.selected_id(response, first) is None


@pytest.mark.parametrize("content", ["", "x" * 10023])
def test_sgr_uses_unabridged_return_and_native_acp_id(capture, content):
    class Update(SimpleNamespace):
        def model_copy(self, *, update):
            return Update(**{**vars(self), **update})

    class Generator:
        def _emit(self, update):
            self.sent.append(update)

        def add_tool_call(self, phase_id, tool):
            self._emit(Update(session_update="tool_call", tool_call_id="uuid", field_meta={"other": 1}))

        def add_tool_result(self, phase_id, value, tool_name):
            self._emit(Update(session_update="tool_call_update", tool_call_id="uuid",
                              field_meta={"other": 1}, display=value[:8000]))

    g = capture.instrument_generator(Generator)()
    g.sent = []
    tool = SimpleNamespace(tool_name="read", model_dump=lambda **kw: {"path": "/f"})
    token = capture._selection.set({"completion": completion(tool)})
    try:
        g.add_tool_call("1-action", tool)
    finally:
        capture._selection.reset(token)
    g.add_tool_result("1-action", content)
    start, end = g.sent
    assert start.tool_call_id == end.tool_call_id == "uuid"
    assert start.field_meta == end.field_meta == {"other": 1, "abb.sgr.phase": "1-action",
                                                 "abb.sgr.modelCallId": "model-0"}
    assert start.raw_input == {"path": "/f"}
    assert end.raw_output == content and end.display == content[:8000]


def receipt():
    meta = {"abb.sgr.phase": "1-action", "abb.sgr.modelCallId": "m"}
    updates = [dict(sessionUpdate="tool_call", title="read", rawInput={"path": "f"}),
               dict(sessionUpdate="tool_call_update", status="completed", rawOutput="")]
    return [dict(event="session_update", data=dict(session_id="s", invocation_id="v", input_id="i",
                update=dict(**row, toolCallId="uuid", _meta=meta.copy())),
                evidence=[{"file": "acp-events.jsonl", "line": i}]) for i, row in enumerate(updates, 1)]


def adapter(version=18, agent_id="sgr-agent-core"):
    return create_tool_id_adapter({"architecture": {"source_revision": "new-commit"}}, agent_id=agent_id,
                                  source="acp_otel", network=[], version=version)


def test_sgr_model_and_acp_id_preserved_without_duplicate_execution():
    models = [dict(evidence=[{"file": "otel/spans.jsonl", "line": 2}], output={"tool_calls": [{"id": "m", "name": "read", "arguments": {"path": "f"}},
                                          {"id": "unused", "name": "read", "arguments": {"path": "f"}}]})]
    tools = [dict(tool_call_id="m", evidence=[{"file": "otel/spans.jsonl", "line": 1}], outputs="")]
    merge(models, tools, [], receipt(), tool_ids=adapter())
    tool, = tools
    assert tool["tool_id_protocol"] == "sgr" and tool["tool_call_id"] == "m"
    assert tool["acp_tool_call_id"] == "uuid" and len(tool["evidence"]) == 3
    assert tool["outputs"] == ""


@pytest.mark.parametrize("case", ["legacy", "other", "truncated", "conflict", "session", "missing", "repeated"])
def test_sgr_never_falls_back_to_phase_or_call_order(case):
    events = receipt()
    last = events[-1]["data"]
    reports = {("s", "uuid"): events}
    if case == "truncated":
        last["update"].pop("rawOutput")
    if case == "conflict":
        last["update"]["_meta"]["abb.sgr.modelCallId"] = "another"
    if case == "session":
        last["session_id"] = "another"
    if case == "missing":
        for row in events:
            row["data"]["update"].pop("_meta")
    if case == "repeated":
        reports["s", "second"] = deepcopy(events)
        for row in reports["s", "second"]:
            row["data"]["update"]["toolCallId"] = "second"
    protocol = adapter(14 if case == "legacy" else 18, "other" if case == "other" else "sgr-agent-core")
    assert not _model_tool_ids(reports, [{"output": {"tool_calls": [{"id": "m"}]}}], protocol)


def test_export_includes_only_prompt_requests_beyond_langfuse_defaults(capture, monkeypatch):
    import sys
    from types import ModuleType

    filters = ModuleType("langfuse.span_filter")
    filters.is_default_export_span = lambda s: s.name == "generation"
    monkeypatch.setitem(sys.modules, "langfuse.span_filter", filters)
    span = SimpleNamespace(instrumentation_scope=SimpleNamespace(name="acp.telemetry"),
                           name="acp.request", attributes={"method": "session/prompt"})
    assert capture.export_span(span)
    span.attributes["method"] = "session/new"
    assert not capture.export_span(span)
    span.attributes["method"] = "session/prompt"
    span.instrumentation_scope.name = "other"
    assert not capture.export_span(span)
    span.name = "generation"
    assert capture.export_span(span)
