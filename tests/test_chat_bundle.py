import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from agentbench.experiment_setup import chat
from agentbench.experiment_setup.hugingface import bundle
from agentbench.experiment_setup.issues import image
from agentbench.runtime.source import prepare_agent_source
from agentbench.trajectory.metadata import capture_target

URL = "https://huggingface.co/datasets/team/bench/resolve/" + "a" * 40 + "/chat/demo.zip"
REGISTRY = '''schema_version = "defuzex-bench.registry.v1"
[[agents]]
agent_id = "demo"
framework = "acp"
path = "unit"
'''
MANIFEST = '''agent_id = "demo"
[source]
method = "install"
[runtime]
type = "docker"
execution = "oneshot"
[build]
context = "."
dockerfile = "Dockerfile"
[launch]
argv = ["demo"]
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


def package(name="demo", base="demo:1", **metadata):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("bundle.json", json.dumps({
            "schema": "abb.chat-bundle.v1", "agent_id": name, **metadata,
            "image": {"tag": "demo:1", "archive": "images/demo.tar", "archive_sha256": digest(b"tar")}}))
        z.writestr("resources/registry.toml", REGISTRY)
        z.writestr("unit/agent.toml", MANIFEST)
        z.writestr("unit/Dockerfile", "FROM " + base)
        z.writestr("unit/requirement.md", "demo")
        z.writestr("unit/install/version", "1")
    return data.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = SimpleNamespace(downloads=[], loads=0, image="", zip=package(), tar=b"tar",
                            registry=tmp_path / "resources/registry.toml")

    def fetch(url, stream):
        state.downloads.append(url)
        stream.write(state.zip if url == URL else state.tar)

    def docker(command, **kwargs):
        if command[1] == "load":
            assert Path(command[-1]).read_bytes() == b"tar"
            state.loads += 1
            state.image = "sha256:" + "d" * 64
            return SimpleNamespace(returncode=0, stdout="Loaded image: demo:1\n")
        assert command[1:3] == ["image", "inspect"]
        return SimpleNamespace(returncode=0 if state.image else 1, stdout=state.image)

    monkeypatch.setattr(chat, "download", fetch)
    monkeypatch.setattr(chat, "ensure_image", lambda *a, **kw: image.ensure_image(
        *a, **kw, run=docker, fetch=lambda *args: bundle.cached_file(*args, fetch=fetch)))
    state.record = {"agent_id": "demo", "chat_bundle": {"huggingface_url": URL, "sha256": digest(state.zip)}}
    return state


def test_chat_download_reuse_and_repair(env, tmp_path):
    with chat.chat_agent(env.record, env.registry) as agent:
        prepare_agent_source(agent.path, cache_dir=tmp_path / "source-cache")
        assert (agent.path / "agent/version").read_text() == "1"
        assert capture_target(agent.path)["architecture"]["prepared_target"]["sha256"] == digest(env.zip)
        (agent.path / "install/version").unlink()
    assert not agent.path.exists()
    assert env.downloads == [URL, URL.replace("chat/demo.zip", "images/demo.tar")]
    env.downloads.clear()
    with chat.chat_agent(env.record, env.registry) as agent:
        assert (agent.path / "install/version").read_text() == "1"
    assert not env.downloads and env.loads == 1
    env.image = "sha256:other"
    with chat.chat_agent(env.record, env.registry):
        assert not env.downloads and env.loads == 2
    env.image = ""
    next(tmp_path.rglob("demo.tar")).write_bytes(b"bad")
    next(tmp_path.rglob("*.zip")).write_bytes(b"bad")
    with chat.chat_agent(env.record, env.registry):
        assert len(env.downloads) == 2 and env.loads == 3


@pytest.mark.parametrize("problem", ["agent", "base", "sha", "image", "unpinned"])
def test_invalid_packages_fail_closed(env, problem):
    pin = env.record["chat_bundle"]
    if problem in ("agent", "base"):
        env.zip = package("other") if problem == "agent" else package(base="demo:latest")
        pin["sha256"] = digest(env.zip)
    elif problem == "sha":
        env.zip = b"bad"
    elif problem == "image":
        env.tar = b"bad"
    else:
        pin["huggingface_url"] = URL.replace("a" * 40, "main")
    with pytest.raises(ValueError), chat.chat_agent(env.record, env.registry):
        pytest.fail("unexpected fallback")
    assert env.loads == 0


@pytest.mark.parametrize("view", [False, True])
def test_cli_uses_bundle_without_local_unit(env, monkeypatch, view):
    import argparse
    from agentbench.cli.features import chat as cli
    from agentbench.cli.viewer import server
    from agentbench.observe import chat as host

    env.registry.parent.mkdir()
    env.registry.write_text(REGISTRY + f'chat_bundle = {{ huggingface_url = "{URL}", sha256 = "{digest(env.zip)}" }}')
    seen = []

    def launch(agent, *args, **kwargs):
        seen.append((agent.path / "install/version").read_text())
        return 0 if view else {"status": "succeeded"}

    monkeypatch.setattr(cli, "load_project_environment", lambda _: None)
    monkeypatch.setattr(server, "require_viewer_assets", lambda: None)
    monkeypatch.setattr(cli, "chat_in_page", launch)
    monkeypatch.setattr(host, "run_chat", launch)
    parser = argparse.ArgumentParser()
    cli.configure_parser(parser)
    assert cli.execute(parser.parse_args(["demo", "--registry", str(env.registry)] + (["--view"] if view else []))) == 0
    assert seen == ["1"]


def test_pack_and_restore(tmp_path):
    import subprocess
    import sys
    package_dir = tmp_path / "experiments/chat/demo"
    package_dir.parent.mkdir(parents=True)
    bundle.unpack(io.BytesIO(package()), package_dir)
    images = tmp_path / "experiments/images"
    images.mkdir()
    (images / "demo.tar").write_bytes(b"tar")
    script = Path(__file__).resolve().parents[1] / "scripts/pack_chat.py"
    result = subprocess.run([sys.executable, str(script), "demo"], cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    hub = tmp_path / "experiments/chat-hub"
    archive = hub / "chat/demo.zip"
    assert bundle.file_sha256(archive) in result.stdout
    assert (hub / "images/demo.tar").read_bytes() == b"tar"
    bundle.unpack(archive, tmp_path / "restored")
    agent, _ = chat.read_chat_package(tmp_path / "restored", "demo")
    assert agent.agent_id == "demo"


def test_platform_pin_fails_before_download_on_unsupported_engine(env, monkeypatch):
    monkeypatch.setattr(chat, "engine_platform", lambda: "linux/arm64")
    env.record["chat_bundle"] = {"platforms": {"linux/amd64": env.record["chat_bundle"]}}
    with pytest.raises(ValueError, match="linux/arm64"), chat.chat_agent(env.record, env.registry):
        pytest.fail()
    assert not env.downloads


def test_local_worker_reference_is_bound_to_engine_and_image(env, monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "engine_platform", lambda: "linux/amd64")
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *a, **kw: "linux/amd64")
    data = package(schema="abb.chat-worker.v1", platform="linux/amd64",
                   atif_status="partial", run_id="12345678")
    (tmp_path / "chat").mkdir()
    (tmp_path / "chat/demo.zip").write_bytes(data)
    pin = {"local": True, "sha256": digest(data)}
    env.record["chat_bundle"] = {"platforms": {"linux/amd64": pin}}
    env.image = "sha256:" + "c" * 64
    cache = tmp_path / "experiments"
    cache.mkdir()
    (cache / (digest(b"tar") + ".id")).write_text(env.image)
    with chat.chat_agent(env.record, env.registry) as agent:
        assert agent.worker_image == env.image
        assert capture_target(agent.path)["architecture"]["prepared_target"]["atif_status"] == "partial"
    assert not env.downloads
    monkeypatch.setattr(chat, "engine_platform", lambda: "linux/arm64")
    env.record["chat_bundle"] = pin
    with pytest.raises(ValueError, match="does not match"), chat.chat_agent(env.record, env.registry):
        pytest.fail()


def test_partial_worker_remote_release_retains_status(env, monkeypatch):
    monkeypatch.setattr(chat, "engine_platform", lambda: "linux/amd64")
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *a, **kw: "linux/amd64")
    env.zip = package(schema="abb.chat-worker.v1", platform="linux/amd64", atif_status="partial", run_id="12345678")
    env.record["chat_bundle"]["sha256"] = digest(env.zip)
    messages = []
    with chat.chat_agent(env.record, env.registry, write=messages.append) as agent:
        assert capture_target(agent.path)["architecture"]["prepared_target"]["atif_status"] == "partial"
    assert any("partial ATIF" in msg for msg in messages)
    assert env.loads == 1


def test_partial_freeze_requires_a_successful_case(tmp_path):
    from scripts.chat_environment import file_sha256, save, verify_run

    case = tmp_path / "case.json"
    save(case, dict(agent_id="demo", case_id="check", turns=["Hello"]))
    directory = tmp_path / "12345678"
    step = directory / "steps" / "0001"
    step.mkdir(parents=True)
    trace = directory / "trajectory.atif.json"
    save(trace, dict(steps=[dict(source="user")]))
    worker = dict(agent_id="demo", case_id="check", case_sha256=file_sha256(case))
    save(directory / "worker.json", worker)
    run = dict(schema="abb.chat.run.v1", agent_id="demo", status="succeeded",
               host_trace_validation="succeeded", exit_code=0, turns=[{}], failed_turns=[],
               run_id=directory.name, atif=dict(status="partial", steps=1, sha256=file_sha256(trace)))
    save(directory / "run.json", run)
    save(step / "input.json", dict(payload="Hello"))
    save(step / "result.json", dict(status="succeeded", output="Hi"))
    assert verify_run(directory, case) == worker
    for output in [" ", "422 {'code': 'invalid_model_input'}", {"error": "timeout"},
                   {"text": "Error: Retry failed after 4 attempts"}, "Codex API error: HTTP 422"]:
        save(step / "result.json", dict(status="succeeded", output=output))
        with pytest.raises(ValueError, match="Unexpected turn"):
            verify_run(directory, case)
    save(step / "result.json", dict(status="succeeded", output="Hi"))
    for change in [dict(exit_code=1), dict(host_trace_validation="failed"), dict(failed_turns=[1]),
                   dict(atif=dict(run["atif"], sha256="0" * 64))]:
        save(directory / "run.json", dict(run, **change))
        with pytest.raises(ValueError, match="Incomplete chat evidence"):
            verify_run(directory, case)
