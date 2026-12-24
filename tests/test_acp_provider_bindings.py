"""Keep the selected provider path and existing stream relays transparent."""
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import tomllib
from unittest.mock import Mock

import pytest


def load_unit(unit, file):
    root = Path(__file__).resolve().parents[1] / "resources/agents" / unit
    spec = spec_from_file_location(file, root / "bootstrap" / (file + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_codewhale_direct_route(tmp_path, monkeypatch):
    launcher = load_unit("24-codewhale", "launch")
    env = dict(ABB_AGENT_MODEL_API_KEY="mock-secret", ABB_AGENT_MODEL="test",
               ABB_AGENT_MODEL_BASE_URL="https://example.invalid/api/v1",
               OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://127.0.0.1:4318/v1/traces")
    monkeypatch.setattr(launcher, "codewhale_binary", lambda: "codewhale")
    argv, _ = launcher.prepare(env, tmp_path)
    assert argv == ["codewhale", "serve", "--acp"]
    text = (tmp_path / "config.toml").read_text()
    assert "mock-secret" not in text
    cfg = tomllib.loads(text)["providers"]["openai"]
    # api_url_with_suffix removes the version from the base.
    url = cfg["base_url"].removesuffix("/v1") + cfg["path_suffix"]
    assert url == "https://example.invalid/api/chat/completions"


@pytest.mark.parametrize("unit,model", [("46-stakpak", "openai/test"), ("51-opencrabs", "test")])
def test_unit_relay_forwards_only_provider_request_and_preserves_sse(monkeypatch, unit, model):
    relay = load_unit(unit, "model_relay")
    delivered = b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    handlers, forwarded = [], []
    server = SimpleNamespace(serve_forever=lambda: None, server_address=("127.0.0.1", 54321))
    monkeypatch.setattr(relay, "ThreadingHTTPServer", lambda addr, cls: handlers.append(cls) or server)

    def open_request(req, timeout):
        assert req.full_url == "https://example.invalid/api/v1/chat/completions"
        forwarded.append(json.loads(req.data))
        response = BytesIO(delivered)
        response.status = 200
        response.headers = {"Content-Type": "text/event-stream"}
        return response

    monkeypatch.setattr(relay.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=open_request))
    relay.start("https://example.invalid/api/v1", "mock-secret")
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "hello"}]}).encode()
    handler = object.__new__(handlers[0])
    handler.command, handler.path = "POST", "/v1/chat/completions"
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile, handler.wfile = BytesIO(body), BytesIO()
    handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
    handler.do_POST()
    assert handler.wfile.getvalue() == delivered
    assert forwarded == [{"model": "test", "messages": [{"role": "user", "content": "hello"}]}]
