"""Offline regression for captured code, credential fields, ATIF and replay."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.capture.replay.case import check_response_body
from agentbench.harness.otel.config import CaptureConfig
from agentbench.harness.otel.evidence import EvidenceWriter
from agentbench.observe.acp import ACPObserver
from agentbench.observe.store import TraceStore
from agentbench.trajectory.atif import attempt
from agentbench.runtime.agentcontainer import chat, mailbox
from tests.test_chat import FakeAgentSession, unit
from tests.atif_fixtures import call, response, save
from tests.test_chat_capture import capture, checkpoint, load  # noqa: F401


@pytest.fixture
def client(monkeypatch):
    src = Path(__file__).resolve().parents[1] / "agentbench/services/model-interceptor/src"
    monkeypatch.syspath_prepend(str(src))
    from defuzex_model_interceptor.observation import client_response
    return client_response


def test_code_round_trips_through_capture_atif_and_replay(client, capture, tmp_path, monkeypatch):  # noqa: F811
    code = "def login(user, password=None):\n    token = 0\n    total_token = 1\n    # 登录"
    key = "fixture-native-model-credential-12345"
    monkeypatch.setenv("DEMO_API_KEY", key)
    code += "\n# Authorization: Bearer " + key
    args = {"code": code, "max_token": 100, "total_token": 1, "token": 0, "api_key": key,
            "password": "test-only", "auth": {"accessToken": key, "cookie": "session=fixture"}}
    answer = response(code, [call(args=json.dumps(args, ensure_ascii=False, indent=2))])
    raw = json.dumps(answer, ensure_ascii=False, indent=2).encode() + b"\r\n"
    fields = dict(call_id="a", status=200, streaming=False, content_type="application/json", redacted=False)
    client._describe(fields, SimpleNamespace(content=raw, headers={"content-type": "application/json"}), {})
    capture.record("llm_request", call_id="a", payload={"tools": [{"name": "calculate_sum"}]})
    capture.record("llm_response", call_id="a", status=200, payload=answer)
    capture.record("client_response_candidate", **fields)
    draft, = checkpoint(tmp_path, "a.response.ready")["extra"]["abb"]["pending_candidates"]
    assert draft["payload"] == answer
    capture.record("client_response", **fields)
    capture.live.close()
    saved = load(tmp_path / "logs/client_responses/a.json")
    assert not saved["redacted"] and saved["body"].encode() == raw
    assert saved["client_payload"] == answer
    check_response_body(saved)
    rows = [json.loads(row) for row in (tmp_path / "logs/network.jsonl").read_bytes().splitlines()]
    assert rows[1]["data"]["payload"] == answer
    save(tmp_path / "request/target.json", {"architecture": {"source_revision": "frozen"}})
    report = attempt.write(tmp_path, run={"run_id": "demo", "agent_id": "fixture", "status": "succeeded"},
                           environ={"DEMO_API_KEY": key})
    assert report["path"] == "trajectory.atif.json", report
    for filename in ("trajectory.live.atif.json", "trajectory.atif.json"):
        step, = [s for s in load(tmp_path / filename)["steps"] if s["source"] == "agent"]
        assert step["message"] == code
        tool, = step["tool_calls"]
        assert tool["arguments"] == args


def test_every_argument_split_keeps_json_intact(client):
    args = '{"max_token": 100, "password": "fixture", "token": "example", "code": "password=None"}'
    for cut in range(len(args) + 1):
        parts = [args[:cut], args[cut:]]
        events = [{"choices": [{"delta": {"tool_calls": [{"function": {"arguments": part}}]}}]}
                  for part in parts]
        stream = "".join("data: " + json.dumps(e) + "\n\n" for e in events) + "data: [DONE]\n\n"
        payload = client._frames(stream, sse=True)
        assert payload["events"] == events, cut


def test_chat_worker_passes_the_original_input_and_saves_the_original_output(tmp_path, monkeypatch):
    key = "fixture-native-model-credential-12345"
    monkeypatch.setenv("DEMO_API_KEY", key)
    root, inbox, out = unit(tmp_path), tmp_path / "in", tmp_path / "out"
    payload = {"password": "fixture", "token": key, "text": "run with " + key}
    mailbox.post(mailbox.turn_path(inbox, 1), mailbox.turn(1, payload))
    mailbox.post(mailbox.end_path(inbox), {"end": True})
    seen = []

    class Adapter:
        async def ainvoke(self, value, **kwargs):
            seen.append(value)
            return SimpleNamespace(output=value, raw_output={"api_key": key})

    session = FakeAgentSession()
    session.capture_directory = None
    session.load = lambda *_: Adapter()
    assert asyncio.run(chat.serve(root, inbox, out, session_id="chat-1", session=session,
                                  publish=lambda path: None, poll=0.01)) == 0
    assert seen == [payload]
    folder = out / "steps/0001"
    assert load(folder / "input.json")["payload"] == payload
    assert load(folder / "request.json")["input"] == payload
    assert load(folder / "result.json")["output"] == payload
    assert load(folder / "result.json")["raw_output"] == {"api_key": key}
    events = [json.loads(row) for row in (folder / "framework.jsonl").read_bytes().splitlines()]
    assert events[0]["data"]["input"] == events[-1]["data"]["output"] == payload


def test_chat_acp_and_otel_keep_tool_arguments_and_results(tmp_path, monkeypatch):
    key = "fixture-credential-for-tool-result"
    monkeypatch.setenv("DEMO_API_KEY", key)
    args, result = {"password": key}, {"api_key": key, "token": 0}
    store = TraceStore(tmp_path / "framework.jsonl", "demo", source="framework", chat=True)
    acp = ACPObserver(store)
    acp.on_acp_event("session_update", {"update": {"sessionUpdate": "tool_call", "toolCallId": "t",
                                                   "status": "completed", "rawInput": args, "rawOutput": result}})
    acp_row = load(tmp_path / "acp-events.jsonl")["data"]["update"]
    assert acp_row["rawInput"] == args and acp_row["rawOutput"] == result
    rows = [json.loads(line) for line in store.path.read_bytes().splitlines()]
    assert next(r["data"]["input"] for r in rows if r["event"] == "span_start") == args
    assert next(r["data"]["output"] for r in rows if r["event"] == "span_end") == result

    writer = EvidenceWriter(tmp_path / "otel", CaptureConfig())
    writer.chat = True
    span = {"traceId": "12" * 16, "spanId": "34" * 8, "attributes": [
        {"key": "gen_ai.tool.call.arguments", "value": {"stringValue": json.dumps(args)}},
        {"key": "gen_ai.tool.call.result", "value": {"stringValue": json.dumps(result)}}]}
    writer.accept_json({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}, transport="fixture")
    assert load(tmp_path / "otel/spans.jsonl")["span"] == span


SECRET = "sk-live-EXAMPLE-0123456789abcdef"


def test_chat_error_events_keep_the_recorded_error_text(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    store = TraceStore(tmp_path / "framework.jsonl", "demo", source="framework", chat=True)
    body = {"password": "hunter2", "error": f"login to postgres failed with {SECRET}"}
    for name in ("span_error", "tool_failed", "failure", "llm_error"):
        store.record(name, span_id="x", **body)
    rows = [json.loads(line) for line in (tmp_path / "framework.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["data"]["error"] for row in rows] == [body["error"]] * 4
    assert all(row["data"]["password"] == "hunter2" for row in rows)
    # Outside a chat the store keeps its redaction.
    other = TraceStore(tmp_path / "suite.jsonl", "demo", source="framework")
    other.record("span_error", **body)
    assert SECRET in (tmp_path / "suite.jsonl").read_text(encoding="utf-8")


def test_chat_recordings_of_workspace_files_are_not_rewritten(tmp_path, monkeypatch):
    import inspect
    from agentbench.runtime.workspace_replay import WorkspaceRecorder
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    # The chat worker records folders without a secret list.
    assert "secrets=()" in inspect.getsource(chat)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    text = f"db=postgres\nkey={SECRET}\n"
    (workspace / "config.txt").write_text(text, encoding="utf-8", newline="\n")
    recorder = WorkspaceRecorder(workspace, tmp_path / "recorded", secrets=())
    recorder.finish()
    entry = json.loads((tmp_path / "recorded/baseline.json").read_text())["entries"]["config.txt"]
    assert entry["redacted"] is False
    assert (tmp_path / "recorded/blobs" / entry["blob"]).read_bytes() == text.encode()
