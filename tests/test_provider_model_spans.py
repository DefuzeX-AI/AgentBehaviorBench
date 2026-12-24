"""Model observation boundaries and projection, independent of Docker and providers."""
import json
from types import SimpleNamespace

import pytest

from agentbench.harness.otel import model_client
from agentbench.harness.otel.config import CaptureConfig
from agentbench.harness.otel.evidence import EvidenceWriter
from agentbench.trajectory.evidence.otel import inference, operations


@pytest.fixture
def observer(monkeypatch, tmp_path):
    writer = EvidenceWriter(tmp_path, CaptureConfig(profile="native-otlp"))
    monkeypatch.setenv("ABB_OTEL_MODEL_CLIENT", "1")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://127.0.0.1:4318/v1/traces")

    def export(request, timeout):
        from io import BytesIO
        assert request.full_url == "http://127.0.0.1:4318/v1/traces"
        assert b"never-export" not in request.data
        writer.accept_json(json.loads(request.data), transport="http")
        return BytesIO(b"{}")

    monkeypatch.setattr(model_client.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=export))
    return tmp_path / "spans.jsonl"


def test_model_client_stream(observer):
    request = {"model": "test", "messages": [{"role": "user", "content": "check"}], "api_key": "never-export"}
    call = model_client.ModelCall(json.dumps(request).encode(), "test.sdk")
    for delta, finish in [
        ({"content": "查", "tool_calls": [{"id": "1", "index": 0,
            "function": {"name": "read", "arguments": '{"page":'}}]}, None),
        ({"tool_calls": [{"index": 0, "function": {"arguments": "2}"}}]}, "tool_calls"),
    ]:
        chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False)
        for byte in ("data: " + chunk + "\r\n\r\n").encode():
            call.feed(bytes([byte]))
    call.feed(b"data: [DONE]\n\n")
    call.finish()
    call.finish()
    row = json.loads(observer.read_text())
    assert row["origin"] == "auto_instrumented" and row["scope"]["name"] == "abb.instrumentation.test.sdk"
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": row}])
    decoded = inference(item)
    assert decoded["input"]["messages"] == request["messages"]
    assert decoded["output"]["text"] == "查"
    assert decoded["output"]["tool_calls"] == [{"id": "1", "name": "read", "arguments": {"page": 2}}]


def test_responses_api_input_and_final_output(observer):
    data = {"model": "test", "input": [{"role": "user", "content": "hi"}]}
    call = model_client.ModelCall(json.dumps(data).encode(), "test.sdk")
    result = {"type": "response.completed", "response": {"model": "test", "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}]}}
    call.feed(b"event: response.completed\ndata: " + json.dumps(result).encode() + b"\n\n")
    call.finish()
    row = json.loads(observer.read_text())
    item, = operations([{"file": "otel/spans.jsonl", "line": 1, "raw": row}])
    assert inference(item)["input"]["messages"] == data["input"]
    assert inference(item)["output"]["text"] == "ok"


@pytest.mark.parametrize("data", [b'{"error":"failed"}', b'data: {"choices":[{"delta":{"content":"partial"}}]}\n',
                                   b'data: {"broken":', b''])
def test_invalid_or_incomplete_response_does_not_produce_a_reply(observer, data):
    call = model_client.ModelCall(b'{"model":"example","messages":[]}', "test.sdk")
    call.feed(data)
    call.finish()
    assert not observer.exists()


def test_disabled_client_keeps_original_provider(observer, monkeypatch):
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "false")
    call = model_client.ModelCall(b'{"model":"example","messages":[]}', "test.sdk")
    call.feed(b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}')
    call.finish()
    assert not observer.exists()
