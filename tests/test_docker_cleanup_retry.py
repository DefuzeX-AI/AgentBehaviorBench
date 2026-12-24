"""A removal that fails once must not leave containers or networks behind."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

from agentbench.runtime.contracts.execution import DockerCleanupError, RunControl
from agentbench.runtime.agentcontainer.config import ResourceLimits
from agentbench.runtime.docker.command import DockerCommandRunner
from agentbench.runtime.services import RuntimeServices


@pytest.fixture
def runtime_and_agent(tmp_path, monkeypatch):
    import agentbench.runtime.docker.runtime as module
    services = RuntimeServices(environ={})
    runtime = services.create_docker_runtime(control=RunControl(), run_id="run-1", network_pool=None)
    runtime.cleanup_retry_seconds = 0
    config = SimpleNamespace(build_context=tmp_path, dockerfile=tmp_path / "Dockerfile",
                             agent_id="test-agent", environment={}, workdir="/app",
                             argv=["echo", "test"], timeout_sec=3, resources=ResourceLimits(),
                             model_target=None, model_metadata_paths=(), replacement_model_provider=None)
    monkeypatch.setattr(module.AgentContainerConfig, "from_agent_dir", lambda *args, **kwargs: config)
    monkeypatch.setattr(module.InterceptionConfig, "from_agent_dir", lambda *args, **kwargs: None)
    runtime._images = SimpleNamespace(build=lambda **kwargs: "image:cached")
    return runtime, services, SimpleNamespace(path=tmp_path)


def _failing_start(runtime, agent, removal):
    """Fail after the network and Agent container exist, so cleanup has work to do."""
    calls = []

    def command(args, **kwargs):
        calls.append((list(args), kwargs))
        if args[0] == "create":
            # Reported as created by the daemon; the failure follows the create.
            return subprocess.CompletedProcess(args, 0, "agent-id", "")
        if "rm" in args:
            return removal(list(args), calls)
        return subprocess.CompletedProcess(args, 0, "id", "")

    def refuse(*args, **kwargs):
        raise RuntimeError("attach failed")

    runtime._commands = SimpleNamespace(run=command, start=refuse)
    return calls


def test_interrupted_removal_is_retried_until_the_resource_is_gone(runtime_and_agent):
    runtime, services, agent = runtime_and_agent
    attempts = {}

    def removal(args, calls):
        attempts[args[-1]] = attempts.get(args[-1], 0) + 1
        # An interrupted Docker client exits non-zero without any message.
        failed = args[:2] == ["container", "rm"] and attempts[args[-1]] == 1
        return subprocess.CompletedProcess(args, 1 if failed else 0, "", "")

    _failing_start(runtime, agent, removal)
    with pytest.raises(RuntimeError, match="attach failed"):
        runtime.start(agent)
    assert sorted(attempts.values()) == [1, 2]  # The network once, the container twice.
    assert all(item["status"] == "removed" for item in services.resource_registry.snapshot())
    services.close()


def test_removal_that_keeps_failing_is_reported_after_all_attempts(runtime_and_agent):
    runtime, services, agent = runtime_and_agent
    attempts = []

    def removal(args, calls):
        attempts.append(args)
        return subprocess.CompletedProcess(args, 1, "", "daemon unavailable")

    _failing_start(runtime, agent, removal)
    with pytest.raises(DockerCleanupError, match="daemon unavailable"):
        runtime.start(agent)
    assert len(attempts) == 2 * runtime.cleanup_attempts  # Container and network, every attempt.


def test_in_progress_autoremoval_confirms_absence(runtime_and_agent, monkeypatch):
    runtime, _, agent = runtime_and_agent
    monkeypatch.setattr("agentbench.runtime.docker.runtime.time.sleep", lambda _: None)
    count = 0

    def removal(args, calls):
        nonlocal count
        if args[:2] == ["container", "rm"]:
            count += 1
            message = (f"removal of container {args[-1]} is already in progress"
                       if count < 4 else f"No such container: {args[-1]}")
            return subprocess.CompletedProcess(args, 1, "", message)
        return subprocess.CompletedProcess(args, 0, "", "")

    _failing_start(runtime, agent, removal)
    with pytest.raises(RuntimeError, match="attach failed"):
        runtime.start(agent)
    assert count == 4


def test_each_resource_has_its_own_cleanup_budget(runtime_and_agent):
    runtime, services, agent = runtime_and_agent
    calls = _failing_start(runtime, agent, lambda args, calls: subprocess.CompletedProcess(args, 0, "", ""))
    with pytest.raises(RuntimeError, match="attach failed"):
        runtime.start(agent)
    deadlines = [kwargs["deadline"] for args, kwargs in calls if "rm" in args]
    assert len(deadlines) == 2 and deadlines[0] is not deadlines[1]


def test_cleanup_clients_are_isolated_from_the_console_interrupt(monkeypatch):
    runner = DockerCommandRunner(sys.executable)
    seen = []
    original = runner.start

    def start(args, **kwargs):
        seen.append(kwargs)
        return original(args, **kwargs)

    monkeypatch.setattr(runner, "start", start)
    runner.run(["-c", "pass"], cleanup=True, timeout=30)
    runner.run(["-c", "pass"], timeout=30)
    isolated, ordinary = seen
    assert isolated.get("creationflags") or isolated.get("start_new_session")
    assert "creationflags" not in ordinary and "start_new_session" not in ordinary


def test_chat_close_finishes_despite_a_repeated_interrupt(monkeypatch):
    import threading
    from agentbench.observe import chat
    release, messages = threading.Event(), []
    original = threading.Thread.join
    interrupts = iter([True, True])

    def join(self, timeout=None):
        if self.name == "abb-chat-close" and next(interrupts, False):
            release.set()
            raise KeyboardInterrupt
        return original(self, timeout)

    monkeypatch.setattr(threading.Thread, "join", join)
    result = chat.uninterrupted(lambda: release.wait(5) and "closed", messages.append)
    assert result == "closed"
    assert messages == ["Still removing the chat containers; please wait."] * 2


def test_chat_close_still_reports_its_own_failure():
    from agentbench.observe import chat
    with pytest.raises(ValueError, match="broken"):
        chat.uninterrupted(lambda: (_ for _ in ()).throw(ValueError("broken")))
