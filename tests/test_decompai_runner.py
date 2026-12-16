"""Offline companion lifecycle, isolation and fixture boundary."""
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from agentbench.adapter.acp.config import ACPConfig
from agentbench.runtime.agentcontainer.config import ContainerConfigurationError, ResourceLimits
from agentbench.runtime.docker import reaper
from tests.test_docker_cleanup_retry import runtime_and_agent

UNIT = Path(__file__).resolve().parents[1] / "resources/agents/120-decompai"


def test_runner_requires_explicit_boolean_and_child_environment():
    assert not ResourceLimits.from_table({}).offline_runner
    for value in (1, "true", [], None):
        with pytest.raises(ContainerConfigurationError):
            ResourceLimits.from_table({"offline_runner": value})
    keys = ACPConfig.from_agent_dir(UNIT).env_keys
    assert {"ABB_OFFLINE_RUNNER", "TIKTOKEN_CACHE_DIR", "ABB_AGENT_MODEL_API_KEY"} <= set(keys)


@pytest.mark.parametrize("failure", ["image", "probe", "attach"])
def test_no_runner_privileges_or_leaks_on_failure(runtime_and_agent, failure):
    runtime, services, agent = runtime_and_agent
    from agentbench.runtime.agentcontainer.config import AgentContainerConfig
    config = AgentContainerConfig.from_agent_dir(agent.path)
    config.resources = ResourceLimits(offline_runner=True)
    config.environment = {"WORKER_KEY": "worker-only"}
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        out = "agent"
        if "{{json .Config.Volumes}}" in args:
            out = '{"unexpected":{}}' if failure == "image" else "null"
        if args[0] == "exec" and failure == "probe":
            return subprocess.CompletedProcess(args, 1, "", "probe failed")
        return subprocess.CompletedProcess(args, 0, out, "")

    def attach(*args, **kwargs):
        raise RuntimeError("attach failed")

    runtime._commands = SimpleNamespace(run=command, start=attach)
    with pytest.raises(RuntimeError, match={"image": "additional volumes", "probe": "probe failed",
                                            "attach": "attach failed"}[failure]):
        runtime.start(agent)
    assert all(item["status"] == "removed" for item in services.resource_registry.snapshot())
    created = [args for args in calls if args[0] == "create"]
    if failure != "image":
        runner = created[0]
        assert {"--network=none", "--read-only", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "type=volume,target=/run/abb-runner"} <= set(runner)
        assert not any("worker-only" in arg or "docker.sock" in arg or "privileged" in arg for arg in runner)
    if failure == "attach":
        assert "--volumes-from" in created[1] and "ABB_OFFLINE_RUNNER=1" in created[1]
        assert any(arg.endswith("-offline-runner:ro") for arg in created[1])
    else:
        assert len(created) < 2
    assert any("--volumes" in args and args[-1].endswith("-offline-runner") for args in calls)
    services.close()


def test_reaper_removes_runner_volume():
    name = "defuzex-" + "3" * 32 + "-offline-runner"
    assert reaper._NAME.fullmatch(name)
    calls = []

    def remove(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    report = reaper.remove(SimpleNamespace(run=remove), [reaper.Orphan("container", name, "x", "offline-runner", "running")])
    assert report.removed == [name] and "--volumes" in calls[0]


def test_fixed_sample_transport(tmp_path, monkeypatch):
    import sys
    monkeypatch.syspath_prepend(str(UNIT / "bootstrap"))
    import offline_runner
    import fixture_transport
    fixture = tmp_path / "program"
    fixture.write_bytes(b"test sample")
    monkeypatch.setattr(offline_runner, "FIXTURE", fixture)
    monkeypatch.setattr(fixture_transport, "FIXTURE", fixture)
    with pytest.raises(ValueError):
        offline_runner.analyze(b"other")
    seen = []

    def request(op):
        seen.append(op)
        return offline_runner.analyze(op).decode() if op == b"identity" else "recorded"

    monkeypatch.setattr(fixture_transport, "request", request)
    utils = SimpleNamespace(CommandResult=lambda out, err, combined: combined)
    monkeypatch.setitem(sys.modules, "src.utils", SimpleNamespace(utils=utils))
    _, evidence = fixture_transport.bind_fixture(tmp_path)
    sample = tmp_path / "sessions" / evidence["binary_sha256"] / fixture.name
    sample.parent.mkdir(parents=True)
    sample.write_bytes(fixture.read_bytes())
    path = sample.as_posix()
    if sys.platform == "win32":
        path = f"'{sample}'"
    assert utils.run_command_in_docker(f"objdump -ds {path}") == "recorded"
    for invalid in ("file wrong", f"other {path}", f"file {path} extra"):
        with pytest.raises(RuntimeError):
            utils.run_command_in_docker(invalid)
    sample.write_bytes(b"not fixture")
    with pytest.raises(RuntimeError):
        utils.run_command_in_docker(f"file {path}")
    assert seen == [b"identity", b"assembly"]
