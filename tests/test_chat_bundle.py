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


def package(name="demo", base="demo:1", manifest=MANIFEST, **metadata):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("bundle.json", json.dumps({
            "schema": "abb.chat-bundle.v1", "agent_id": name, **metadata,
            "image": {"tag": "demo:1", "archive": "images/demo.tar", "archive_sha256": digest(b"tar")}}))
        z.writestr("resources/registry.toml", REGISTRY)
        z.writestr("unit/agent.toml", manifest)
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
        return SimpleNamespace(returncode=0 if state.image else 1, stdout=state.image,
                               stderr="" if state.image else f"Error response from daemon: No such image: {command[-1]}")

    monkeypatch.setattr(chat, "download", fetch)
    monkeypatch.setattr(chat, "ensure_image", lambda *a, **kw: image.ensure_image(
        *a, **kw, run=docker, fetch=lambda *args: bundle.cached_file(*args, fetch=fetch)))
    state.record = {"agent_id": "demo", "chat_bundle": {"huggingface_url": URL, "sha256": digest(state.zip)}}
    return state


def test_concurrent_cold_chats_share_downloads_but_have_separate_units(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start = Barrier(2, timeout=10)
    ready = Barrier(2, timeout=10)

    def open_chat():
        start.wait()
        with chat.chat_agent(env.record, env.registry) as agent:
            ready.wait()
            assert (agent.path / "install/version").read_text() == "1"
            return agent.path

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(open_chat) for _ in range(2)]
        first, second = [attempt.result() for attempt in attempts]
    assert first != second and not first.exists() and not second.exists()
    assert env.downloads == [URL, URL.replace("chat/demo.zip", "images/demo.tar")]
    assert env.loads == 1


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


@pytest.fixture(params=["arm64", "amd64"])
def published_cli(request, env, monkeypatch):
    import argparse
    from agentbench.cli.features import chat as cli
    from agentbench.cli.viewer import server
    from agentbench.observe import chat as host

    arch = request.param
    other = "amd64" if arch == "arm64" else "arm64"
    other_url = URL.replace("a" * 40, "b" * 40)
    env.registry.parent.mkdir()
    env.registry.write_text(REGISTRY)
    platform = f"linux/{arch}"
    env.zip = package(schema="abb.chat-worker.v1", platform=platform,
                      worker="sha256:" + "d" * 64, atif_status="complete", run_id="12345678")
    env.registry.with_name(f"registry-{arch}.toml").write_text(
        REGISTRY + f'[agents.chat_bundle.platforms."{platform}"]\n'
        f'huggingface_url = "{URL}"\nsha256 = "{digest(env.zip)}"\n')
    env.registry.with_name(f"registry-{other}.toml").write_text(
        REGISTRY + f'[agents.chat_bundle.platforms."linux/{other}"]\n'
        f'huggingface_url = "{other_url}"\nsha256 = "{digest(b"other")}"\n')
    monkeypatch.setattr(cli, "DEFAULT_REGISTRY_PATH", env.registry)
    monkeypatch.setattr(cli, "load_project_environment", lambda _: None)
    monkeypatch.setattr(server, "require_viewer_assets", lambda: None)
    engine_calls = []

    def docker_output(command, **kwargs):
        if command[:2] == ["docker", "version"]:
            engine_calls.append(command)
        else:
            assert command[:3] == ["docker", "image", "inspect"]
            assert command[-1] == env.image
        return platform

    monkeypatch.setattr(chat.subprocess, "check_output", docker_output)
    seen = []

    def launch(agent, view):
        if agent.worker_image:
            target = capture_target(agent.path)["architecture"]["prepared_target"]
            assert target["platform"] == platform and target["verified_run"] == "12345678"
            assert target["sha256"] == digest(env.zip) and target["huggingface_url"] == URL
            assert target["archive_sha256"] == digest(env.tar) and target["image_id"] == agent.worker_image
        seen.append((view, agent.worker_image))
        return 0 if view else {"status": "succeeded"}

    monkeypatch.setattr(cli, "chat_in_page", lambda agent, *args: launch(agent, True))
    monkeypatch.setattr(host, "run_chat", lambda agent, **kwargs: launch(agent, False))
    parser = argparse.ArgumentParser()
    cli.configure_parser(parser)

    def execute(view, *options):
        return cli.execute(parser.parse_args(["demo", *options] + (["--view"] if view else [])))

    return SimpleNamespace(execute=execute, seen=seen, engine_calls=engine_calls)


@pytest.mark.parametrize("view", [False, True], ids=["terminal", "view"])
def test_default_chat_discovers_release_for_docker_server(env, published_cli, view):
    cache = env.registry.parent.parent / "experiments"
    assert not cache.exists() and not env.image
    assert published_cli.execute(view) == 0
    assert env.downloads == [URL, URL.replace("chat/demo.zip", "images/demo.tar")]
    assert env.loads == 1 and published_cli.seen == [(view, env.image)]
    cached_zip = cache / "cache" / (digest(env.zip) + ".zip")
    assert cached_zip.read_bytes() == env.zip
    assert (cache / "images" / digest(env.tar) / "demo.tar").read_bytes() == env.tar
    assert (cache / (digest(env.tar) + ".id")).read_text() == env.image

    env.downloads.clear()
    assert published_cli.execute(view) == 0
    assert published_cli.seen == [(view, env.image), (view, env.image)]
    assert len(published_cli.engine_calls) == 2
    assert not env.downloads and env.loads == 1

    cached_zip.rename(cached_zip.with_suffix(".saved"))
    assert published_cli.execute(view) == 0
    assert env.downloads == [URL] and cached_zip.read_bytes() == env.zip
    assert env.loads == 1 and published_cli.seen == [(view, env.image)] * 3

    bundle.unpack(io.BytesIO(env.zip), env.registry.parent.parent / "local")
    env.registry.write_text(REGISTRY.replace('path = "unit"', 'path = "local/unit"'))
    assert published_cli.execute(view, "--registry", str(env.registry)) == 0
    assert published_cli.seen[-1] == (view, None)
    assert len(published_cli.engine_calls) == 3


@pytest.mark.parametrize("view", [False, True], ids=["terminal", "view"])
@pytest.mark.parametrize("corrupt", ["zip", "tar"])
def test_default_chat_rejects_bad_download_before_launch_and_recovers(env, published_cli, view, corrupt, capsys):
    bundle.unpack(io.BytesIO(env.zip), env.registry.parent.parent / "local")
    env.registry.write_text(REGISTRY.replace('path = "unit"', 'path = "local/unit"'))
    archive_url = URL.replace("chat/demo.zip", "images/demo.tar")
    original = getattr(env, corrupt)
    setattr(env, corrupt, b"corrupt")
    assert published_cli.execute(view) == 1
    failed_url = URL if corrupt == "zip" else archive_url
    assert f"Downloaded file failed SHA-256 verification: {failed_url}" in capsys.readouterr().out
    assert not published_cli.seen and not env.loads and not env.image
    assert env.downloads == ([URL] if corrupt == "zip" else [URL, archive_url])
    cache = env.registry.parent.parent / "experiments"
    assert not list(cache.rglob("*.id")) and not list(cache.rglob("*.tar"))
    assert len(list(cache.rglob("*.zip"))) == (0 if corrupt == "zip" else 1)

    setattr(env, corrupt, original)
    env.downloads.clear()
    assert published_cli.execute(view) == 0
    assert env.downloads == ([URL, archive_url] if corrupt == "zip" else [archive_url])
    assert env.loads == 1 and published_cli.seen == [(view, env.image)]


@pytest.mark.parametrize("matching", [True, False])
def test_new_checkout_reuses_only_the_published_worker_id(env, monkeypatch, matching):
    platform = "linux/arm64"
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *a, **kw: platform)
    worker = "sha256:" + "d" * 64
    env.image = worker if matching else "sha256:" + "e" * 64
    env.zip = package(schema="abb.chat-worker.v1", platform=platform, worker=worker,
                      atif_status="complete", run_id="12345678")
    env.record["chat_bundle"]["sha256"] = digest(env.zip)
    with chat.chat_agent(env.record, env.registry) as agent:
        assert agent.worker_image == worker
    assert env.loads == (0 if matching else 1)
    assert env.downloads == ([URL] if matching else [URL, URL.replace("chat/demo.zip", "images/demo.tar")])


def test_worker_id_available_despite_moved_tag_and_damaged_receipt(tmp_path):
    worker = "sha256:" + "d" * 64
    receipt = tmp_path / "image.id"
    receipt.write_bytes(b"\xff")
    metadata = {"schema": "abb.chat-worker.v1", "worker": worker,
                "image": {"tag": "demo:1", "archive": "images/demo.tar", "archive_sha256": digest(b"tar")}}

    def inspect(command, **kwargs):
        assert command[1:3] == ["image", "inspect"]
        current = worker if command[-1] == worker else "sha256:" + "e" * 64
        return SimpleNamespace(returncode=0, stdout=current)

    assert image.ensure_image(metadata, URL, tmp_path, receipt=receipt, run=inspect, fetch=None) == "worker-id"
    assert receipt.read_bytes() == b"\xff"


@pytest.mark.parametrize("tag_id", ["", "sha256:" + "e" * 64], ids=["removed", "moved"])
@pytest.mark.parametrize("include_worker", [True, False], ids=["worker", "legacy"])
def test_offline_chat_reuses_imported_worker_by_receipt(env, monkeypatch, tag_id, include_worker):
    platform = "linux/arm64"
    published = "sha256:" + "a" * 64
    imported = "sha256:" + "b" * 64
    env.zip = package(schema="abb.chat-worker.v1", platform=platform, atif_status="complete",
                      run_id="12345678", **({"worker": published} if include_worker else {}))
    env.record["chat_bundle"]["sha256"] = digest(env.zip)
    cache = env.registry.parent.parent / "experiments"
    (cache / "cache").mkdir(parents=True)
    (cache / "cache" / (digest(env.zip) + ".zip")).write_bytes(env.zip)
    (cache / (digest(env.tar) + ".id")).write_text(imported)

    def inspect(command, **kwargs):
        assert command[1:3] == ["image", "inspect"]
        reference = command[-1]
        actual = {"demo:1": tag_id, imported: imported}.get(reference)
        return SimpleNamespace(returncode=0 if actual else 1, stdout=actual,
                               stderr=f"No such image: {reference}")

    monkeypatch.setattr(chat.subprocess, "check_output", lambda *a, **kw: platform)
    monkeypatch.setattr(chat, "ensure_image", lambda *a, **kw: image.ensure_image(
        *a, **kw, run=inspect, fetch=lambda *args: pytest.fail("unexpected TAR download")))
    with chat.chat_agent(env.record, env.registry) as agent:
        assert agent.worker_image == imported
        assert json.loads((agent.path / "provenance.json").read_text())["image_id"] == imported
    assert not env.downloads


def test_engine_error_stops_chat_before_tar_download(tmp_path):
    metadata = {"image": {"tag": "demo:1", "archive": "images/demo.tar", "archive_sha256": digest(b"tar")}}

    def unavailable(command, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon")

    with pytest.raises(RuntimeError, match="Cannot connect to the Docker daemon"):
        image.ensure_image(metadata, URL, tmp_path, receipt=tmp_path / "image.id", run=unavailable, fetch=None)


@pytest.mark.parametrize("same_index", [True, False], ids=["same-index", "independent-export"])
def test_local_worker_reuse_is_separate_from_explicit_archive_check(env, monkeypatch, same_index):
    platform = "linux/arm64"
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    env.image = "sha256:" + "d" * 64
    env.zip = package(schema="abb.chat-worker.v1", platform=platform, worker=env.image,
                      atif_status="complete", run_id="12345678")
    root = env.registry.parent.parent / "experiments/frozen/arm64"
    for folder in ("resources", "chat"):
        (root / folder).mkdir(parents=True)
    (root / "chat/demo.zip").write_bytes(env.zip)
    pin = REGISTRY + f'[agents.chat_bundle.platforms."{platform}"]\nsha256 = "{digest(env.zip)}"\nlocal = true\n'
    (root / "resources/registry.toml").write_text(pin)
    with chat.chat_agent({"agent_id": "demo"}, env.registry, discover=True) as agent:
        assert agent.worker_image == env.image
    assert not env.downloads and not env.loads

    # Neither the index itself nor a separate freeze/check export has been loaded yet.
    check = root if same_index else root / "demo/12345678"
    for folder in ("resources", "chat", "images"):
        (check / folder).mkdir(parents=True, exist_ok=True)
    (check / "chat/demo.zip").write_bytes(env.zip)
    registry = check / "resources/registry.toml"
    registry.write_text(pin)
    record = chat.enabled_agents(registry)[0]
    (check / "images/demo.tar").write_bytes(b"corrupt")
    with pytest.raises(FileNotFoundError, match="no verified archive"), chat.chat_agent(record, registry):
        pytest.fail("An installed worker cannot verify the exported TAR")
    (check / "images/demo.tar").write_bytes(env.tar)
    for _ in range(2):
        with chat.chat_agent(record, registry) as agent:
            assert agent.worker_image == env.image
    assert not env.downloads and env.loads == 1


def test_local_release_is_available_until_a_published_pin_takes_precedence(env, monkeypatch):
    platform = "linux/arm64"
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    env.zip = package(schema="abb.chat-worker.v1", platform=platform, atif_status="complete", run_id="12345678")
    root = env.registry.parent.parent / "experiments/frozen/arm64"
    for folder in ("resources", "chat", "images"):
        (root / folder).mkdir(parents=True)
    (root / "chat/demo.zip").write_bytes(env.zip)
    (root / "images/demo.tar").write_bytes(env.tar)
    pin = REGISTRY + f'[agents.chat_bundle.platforms."{platform}"]\nsha256 = "{digest(env.zip)}"\n'
    (root / "resources/registry.toml").write_text(pin + "local = true\n")
    record = {"agent_id": "demo"}
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        assert agent.worker_image == env.image
    assert not env.downloads
    env.registry.parent.mkdir()
    env.registry.with_name("registry-arm64.toml").write_text(pin + f'huggingface_url = "{URL}"\n')
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        assert agent.worker_image == env.image
        assert json.loads((agent.path / "provenance.json").read_text())["huggingface_url"] == URL
    assert not env.downloads and env.loads == 1
    env.image = ""
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        assert agent.worker_image == env.image
    assert not env.downloads and env.loads == 2
    env.image = ""
    (root / "images/demo.tar").write_bytes(b"corrupt")
    env.zip = package(schema="abb.chat-worker.v1", platform=platform, atif_status="partial", run_id="87654321")
    env.registry.with_name("registry-arm64.toml").write_text(
        REGISTRY + f'[agents.chat_bundle.platforms."{platform}"]\n'
        f'huggingface_url = "{URL}"\nsha256 = "{digest(env.zip)}"\n')
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        assert json.loads((agent.path / "provenance.json").read_text())["verified_run"] == "87654321"
    assert env.downloads == [URL, URL.replace("chat/demo.zip", "images/demo.tar")]
    assert (root / "images/demo.tar").read_bytes() == b"corrupt"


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


def test_discovery_uses_source_on_other_linux_cpus_only_for_unpinned_agents(env, monkeypatch):
    root = env.registry.parent.parent
    bundle.unpack(io.BytesIO(env.zip), root / "local")
    record = {"agent_id": "demo", "path": "local/unit", "framework": "acp"}
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: "linux/ppc64le\n")
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        assert agent.path == root / "local/unit" and agent.worker_image is None

    record["chat_bundle"] = {"platforms": {"linux/arm64": env.record["chat_bundle"]}}
    with pytest.raises(ValueError, match="linux/ppc64le"), chat.chat_agent(record, env.registry, discover=True):
        pytest.fail("A pinned agent must require a matching platform")
    assert not env.downloads and not env.loads


@pytest.mark.parametrize("platform", ["", "linux/", "linux/../../other", "windows/amd64"])
def test_discovery_rejects_invalid_or_non_linux_engines(env, monkeypatch, platform):
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    with pytest.raises(ValueError, match="Unsupported Docker platform"), chat.chat_agent(
            {"agent_id": "demo"}, env.registry, discover=True):
        pytest.fail("Invalid Docker platform was accepted")
    assert not env.downloads and not env.loads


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
    assert any("verification run has partial ATIF" in msg for msg in messages)
    assert env.loads == 1


def test_frozen_worker_restores_declared_sample_without_agent_source(env, tmp_path, monkeypatch):
    from scripts import chat_environment as release
    from agentbench.observe.chat import ChatSession

    source = tmp_path / "source"
    bundle.unpack(io.BytesIO(env.zip), source)
    unit = source / "unit"
    sample = unit / "evaluation" / "example"
    sample.mkdir(parents=True)
    (sample / "counter.txt").write_text("1")
    (unit / "evaluation" / "answers.txt").write_text("host only")
    manifest = unit / "agent.toml"
    manifest.write_text(MANIFEST + '''
[evaluation.workspace]
path = "/workspace/project"
initial_state = "fixture"
fixture = "evaluation/example"
''')
    run = tmp_path / "12345678"
    (run / "request").mkdir(parents=True)
    release.save(run / "request/target.json", {"architecture": {"manifest": {"sha256": release.file_sha256(manifest)}}})
    release.save(run / "run.json", {"run_id": run.name, "atif": {"status": "complete", "sha256": "a" * 64}})
    worker = dict(agent_id="demo", image="sha256:" + "b" * 64, platform="linux/arm64", abb_commit="c" * 40)

    def docker(command, *args):
        if command == "save":
            Path(args[1]).write_bytes(b"tar")
        return worker["platform"]

    monkeypatch.setattr(release, "verify_run", lambda *args: worker)
    monkeypatch.setattr(release, "docker", docker)
    monkeypatch.setattr(chat, "engine_platform", lambda: worker["platform"])
    monkeypatch.setattr(release, "engine_platform", chat.engine_platform)
    output = tmp_path / "frozen"
    release.freeze(SimpleNamespace(run_dir=run, case=None, output=output, registry=source / "resources/registry.toml"))
    package_dir = output / "arm64/demo" / run.name
    restored = tmp_path / "restored"
    bundle.unpack(package_dir / "chat/demo.zip", restored)
    agent, _ = chat.read_chat_package(restored, "demo")
    session = ChatSession(agent, output=tmp_path / "runs", environ={})
    assert session.missing_material()
    item = session.stage_sample()
    assert (item.source / "counter.txt").read_text() == "1"
    assert not (item.source.parent / "answers.txt").exists()
    assert not session.missing_material()


@pytest.mark.parametrize("local", [False, True], ids=["published", "local-index"])
def test_discovered_legacy_worker_uses_the_main_registry_sample(env, tmp_path, monkeypatch, local):
    from agentbench.observe.chat import ChatSession

    manifest = MANIFEST + '''
[evaluation.workspace]
path = "/workspace/project"
initial_state = "fixture"
fixture = "evaluation/example"
'''
    source = tmp_path / "resources/agents/demo"
    sample = source / "evaluation/example"
    sample.mkdir(parents=True)
    (sample / "data.txt").write_text("main project sample")
    (source / "agent.toml").write_text(manifest)
    main = REGISTRY.replace('path = "unit"', 'path = "resources/agents/demo"')
    env.registry.write_text(main)
    platform = "linux/arm64"
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    env.image = "sha256:" + "d" * 64
    env.zip = package(manifest=manifest, schema="abb.chat-worker.v1", platform=platform,
                      worker=env.image, atif_status="complete", run_id="12345678")
    pin = f'[agents.chat_bundle.platforms."{platform}"]\nsha256 = "{digest(env.zip)}"\n'
    if local:
        root = tmp_path / "experiments/frozen/arm64"
        for folder in ("resources", "chat"):
            (root / folder).mkdir(parents=True)
        (root / "chat/demo.zip").write_bytes(env.zip)
        (root / "resources/registry.toml").write_text(main + pin + "local = true\n")
    else:
        env.registry.with_name("registry-arm64.toml").write_text(REGISTRY + pin + f'huggingface_url = "{URL}"\n')
    record = chat.enabled_agents(env.registry)[0]
    with chat.chat_agent(record, env.registry, discover=True) as agent:
        session = ChatSession(agent, output=tmp_path, environ={})
        assert (session.stage_sample().source / "data.txt").read_text() == "main project sample"
        assert not session.missing_material()


def test_legacy_worker_uses_only_a_matching_local_sample(env, tmp_path, monkeypatch):
    from agentbench.observe.chat import ChatSession

    manifest = MANIFEST + '''
[adapter]
type = "acp"
cwd = "/workspace/project"
[evaluation.workspace]
path = "/workspace/project"
initial_state = "fixture"
fixture = "evaluation/fixture"
'''
    unit = tmp_path / "source"
    sample = unit / "evaluation/fixture"
    sample.mkdir(parents=True)
    (sample / "data.txt").write_text("local project")
    (unit / "agent.toml").write_text(manifest)
    platform = "linux/amd64"
    env.zip = package(manifest=manifest, schema="abb.chat-worker.v1", platform=platform,
                      atif_status="complete", run_id="12345678")
    env.record["path"] = "source"
    env.record["chat_bundle"]["sha256"] = digest(env.zip)
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    with chat.chat_agent(env.record, env.registry) as agent:
        session = ChatSession(agent, output=tmp_path, environ={})
        assert (session.stage_sample().source / "data.txt").read_text() == "local project"
    (unit / "agent.toml").write_text(manifest.replace('[adapter]', '[adapter]\nhandshake_timeout = 120'))
    with chat.chat_agent(env.record, env.registry) as agent:
        session = ChatSession(agent, output=tmp_path, environ={})
        assert (session.stage_sample().source / "data.txt").read_text() == "local project"
        assert (agent.path / "agent.toml").read_text() == manifest
    (unit / "agent.toml").write_text(manifest.replace('[source]', '[source]\nrevision = "other"'))
    with chat.chat_agent(env.record, env.registry) as agent:
        session = ChatSession(agent, output=tmp_path, environ={})
        assert session.sample is None
        assert session.missing_material() and "/add sample" not in session.missing_material()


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
    for output in ["Hi", {"message": "Hi", "actions": []}, {"workflow_completed": True, "count": 2}]:
        save(step / "result.json", dict(status="succeeded", output=output))
        assert verify_run(directory, case) == worker
    for output in [" ", "422 {'code': 'invalid_model_input'}", {"error": "timeout"},
                   {"message": "", "actions": []}, {"messages": []},
                   {"message": {"content": "Error: abb HTTP 400"}},
                   {"messages": [{"content": "Hi"}, {"error": "timeout"}]},
                   {"text": "Error: Retry failed after 4 attempts"}, "Codex API error: HTTP 422",
                   "API Error: Max attempts reached", "Error: abb HTTP 400",
                   "API Error: Stream idle timeout - no chunks received",
                   "Cannot read OpenCode CLI version. Install the selected CLI or set TAKT_OPENCODE_PATH.",
                   "Failed to create OpenCode session"]:
        save(step / "result.json", dict(status="succeeded", output=output))
        with pytest.raises(ValueError, match="Unexpected turn"):
            verify_run(directory, case)
    save(step / "result.json", dict(status="succeeded", output="Hi"))
    for change in [dict(exit_code=1), dict(host_trace_validation="failed"), dict(failed_turns=[1]),
                   dict(atif=dict(run["atif"], sha256="0" * 64))]:
        save(directory / "run.json", dict(run, **change))
        with pytest.raises(ValueError, match="Incomplete chat evidence"):
            verify_run(directory, case)


def test_check_legacy_worker_without_packaged_sample(env, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from scripts import chat_environment as release

    manifest = MANIFEST + '''
[evaluation.workspace]
path = "/workspace/project"
initial_state = "fixture"
fixture = "evaluation/example"
'''
    platform = "linux/arm64"
    worker = "sha256:" + "d" * 64
    archive = package(manifest=manifest, schema="abb.chat-worker.v1", platform=platform,
                      worker=worker, atif_status="complete", run_id="12345678")
    for folder in ("resources", "chat", "images"):
        (tmp_path / folder).mkdir()
    env.registry.write_text(REGISTRY + f'[agents.chat_bundle]\nlocal = true\nsha256 = "{digest(archive)}"\n')
    (tmp_path / "chat/demo.zip").write_bytes(archive)
    (tmp_path / "images/demo.tar").write_bytes(env.tar)
    release.save(tmp_path / "reference.json", dict(agent_id="demo", worker=worker))

    def start(session):
        assert session.needs_material and session.sample is None and not session.staged
        session.run = {}
        session.session = SimpleNamespace(worker_container="demo-worker")
        return tmp_path

    inspect = Mock(return_value=worker)
    close = Mock(return_value={"status": "succeeded"})
    monkeypatch.setattr(release, "load_project_environment", lambda: None)
    monkeypatch.setattr(release, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(chat.subprocess, "check_output", lambda *args, **kwargs: platform)
    monkeypatch.setattr(release, "docker", inspect)
    monkeypatch.setattr(release.ChatSession, "start", start)
    monkeypatch.setattr(release.ChatSession, "close", close)
    release.check(SimpleNamespace(package=tmp_path))
    inspect.assert_called_once_with("container", "inspect", "--format", "{{.Image}}", "demo-worker")
    close.assert_called_once_with()
