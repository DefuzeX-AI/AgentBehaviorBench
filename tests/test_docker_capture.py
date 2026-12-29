"""Exercise the chat capture switches without starting a Docker client."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentbench.runtime.docker import ownership
from agentbench.runtime.docker.runtime import DockerRuntime
from agentbench.runtime.interception import (
    InterceptionConfig, InterceptionTraceState, StaticInterceptorImageProvider,
)


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setattr(ownership, "current_owner", lambda: "abcd1234abcd")
    runtime = DockerRuntime(
        environ={}, interceptor_image_provider=StaticInterceptorImageProvider("fake-image"),
    )
    for method in ("_run", "_create_resource", "_plan_resource", "_remove_resource"):
        monkeypatch.setattr(runtime, method, Mock())
    monkeypatch.setattr(runtime._commands, "run", Mock())
    monkeypatch.setattr(runtime, "_wait_for_interceptor",
                        lambda name, ca, **kwargs: ca.touch())
    monkeypatch.setattr(runtime, "_follow_trace", lambda *args: (None, None))
    return runtime


def start(runtime):
    return runtime._start_interceptor(
        agent_id="test", interception=InterceptionConfig("pem-env", {}, (), (), mode="observe"),
        suffix="test", network_name="isolated", trace_state=InterceptionTraceState(),
    )


@pytest.mark.parametrize("capture", [False, True])
def test_client_evidence_does_not_enable_gates(runtime, capture):
    if capture:
        runtime._trace_sink = SimpleNamespace(client_capture=True)
    interceptor, agent_env = start(runtime)
    with interceptor:
        command = runtime._create_resource.call_args.args[2]
        assert ("ABB_CLIENT_CAPTURE=1" in command) is capture
        assert not any("ABB_CAPTURE_GATE_DIR" in arg for arg in command)
        assert not (interceptor.ca_certificate.parent.parent / "capture").exists()
        assert not agent_env


def test_capture_signals_only_mounted_readonly_in_interceptor(runtime):
    def register(directory):
        runtime._create_resource.assert_not_called()
        assert directory.is_dir()
        (directory / "sample.request.ready").touch()

    sink = SimpleNamespace(client_capture=True, set_capture_directory=Mock(side_effect=register))
    runtime._trace_sink = sink
    interceptor, agent_env = start(runtime)
    with interceptor:
        command = runtime._create_resource.call_args.args[2]
        directory = interceptor.ca_certificate.parent.parent / "capture"
        sink.set_capture_directory.assert_called_once_with(directory)
        assert "ABB_CLIENT_CAPTURE=1" in command
        assert "ABB_CAPTURE_GATE_DIR=/run/abb-capture" in command
        assert f"type=bind,source={directory.resolve()},target=/run/abb-capture,readonly" in command
        assert not any(arg.startswith(f"type=bind,source={directory.parent.resolve()},") for arg in command)
        assert not agent_env
    assert not directory.exists()


def test_capture_registration_failure_removes_private_directory(runtime):
    register = Mock(side_effect=OSError("capture unavailable"))
    runtime._trace_sink = SimpleNamespace(client_capture=True, set_capture_directory=register)
    with pytest.raises(OSError, match="capture unavailable"):
        start(runtime)
    runtime._create_resource.assert_not_called()
    assert not register.call_args.args[0].parent.exists()
