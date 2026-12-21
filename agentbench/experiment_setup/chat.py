"""Resolve ordinary chat registrations or restore their pinned Hugging Face environments."""
import json
import re
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from agentbench.harness.registry import tomllib
from agentbench.observe.catalog import enabled_agents, resolve_agent
from agentbench.runtime.agentcontainer.config import docker_structure
from agentbench.sdk.common.workspace import prepare_workspace, workspace_policy
from .hugingface.bundle import cached_zip, check_source, download, file_sha256, unpack
from .issues.image import ensure_image, image_spec


def engine_platform(*, allow_unpublished=False):
    value = subprocess.check_output(
        ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], text=True).strip()
    if value not in ("linux/amd64", "linux/arm64"):
        if allow_unpublished and re.fullmatch(r"linux/[a-z0-9]+", value):
            return None
        raise ValueError(f"Unsupported Docker platform: {value}")
    return value


def read_chat_package(root, agent_id, *, platform=None):
    """Validate the selected identity and frozen base before touching Docker."""
    bundle = json.loads((root / "bundle.json").read_text(encoding="utf-8"))
    frozen = bundle.get("schema") == "abb.chat-worker.v1"
    if (not frozen and bundle.get("schema") != "abb.chat-bundle.v1") or bundle.get("agent_id") != agent_id:
        raise ValueError(f"Expected a chat package for {agent_id}")
    tag, archive, _ = image_spec(bundle)
    if not re.fullmatch(r"images/[\w.-]+\.tar", archive):
        raise ValueError("Expected a chat image archive under images/NAME.tar")
    registry = root / "resources" / "registry.toml"
    records = enabled_agents(registry)
    if len(records) != 1 or records[0]["agent_id"] != agent_id or records[0]["path"] != "unit":
        raise ValueError(f"Expected one enabled unit for {agent_id} in the chat package")
    agent = resolve_agent(records[0], registry)
    manifest = tomllib.loads((agent.path / "agent.toml").read_text(encoding="utf-8"))
    if ((not frozen and manifest.get("source", {}).get("method") != "install")
            or manifest.get("runtime", {}).get("execution") != "oneshot"):
        raise ValueError("Frozen chat units require install/ inputs and oneshot execution")
    _, dockerfile, _ = docker_structure(agent.path, manifest)
    if frozen:
        if bundle.get("atif_status") not in ("complete", "partial"):
            raise ValueError("Frozen worker missing trajectory status")
        if bundle.get("platform") != (platform or engine_platform()):
            raise ValueError("Frozen worker does not match this Docker engine")
        return agent, bundle
    bases = re.findall(r"(?im)^[ \t]*FROM[ \t]+(\S+)", dockerfile.read_text(encoding="utf-8"))
    if bases != [tag]:
        raise ValueError(f"Chat Dockerfile must use a single frozen base: FROM {tag}")
    return agent, bundle


def restore_missing_sample(unit, project, record):
    """Older worker ZIPs omitted the sample declared by their manifest."""
    manifest = tomllib.loads((unit / "agent.toml").read_text(encoding="utf-8"))
    policy = workspace_policy(manifest)
    fixture = policy.fixture
    if not fixture or (unit / fixture).exists() or not record.get("path"):
        return
    source = (project / record["path"]).resolve()
    if not source.is_relative_to(project) or not (source / fixture).is_dir():
        return
    try:
        local = tomllib.loads((source / "agent.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    # An ACP startup timeout can change between builds without changing the sample.
    # Compare parsed copies only. The session still uses the packaged manifest.
    for config in (manifest, local):
        adapter = config.get("adapter")
        if isinstance(adapter, dict) and adapter.get("type") == "acp":
            adapter.pop("handshake_timeout", None)
    if local == manifest:
        prepare_workspace(source, unit / fixture, policy)


def platform_registration(record, registry, platform):
    """Prefer a published pin, then a locally indexed release candidate."""
    arch = platform.split("/")[1]
    published = registry.with_name(f"registry-{arch}.toml")
    local = registry.parent.parent / "experiments" / "frozen" / arch / "resources" / "registry.toml"
    for path in (published, local):
        if not path.is_file():
            continue
        for release in enabled_agents(path):
            if release["agent_id"] != record["agent_id"]:
                continue
            if "chat_bundle" not in release:
                raise ValueError(f"Missing chat bundle for {record['agent_id']} in {path}")
            if path == local and release["chat_bundle"].get("platforms", {}).get(platform, {}).get("local") is not True:
                raise ValueError(f"Expected a local chat bundle in {path}")
            return release, path
    return record, registry


@contextmanager
def chat_agent(record, registry, *, discover=False, write=print):
    # Platform indexes supply pins. The original registration locates project samples.
    source_record = record
    project = Path(registry).resolve().parent.parent
    platform = None
    if discover and "chat_bundle" not in record:
        platform = engine_platform(allow_unpublished=True)
        if platform:
            record, registry = platform_registration(record, registry, platform)
    if "chat_bundle" not in record:
        yield resolve_agent(record, registry)
        return
    pin = record["chat_bundle"]
    if isinstance(pin, dict) and "platforms" in pin:
        platform = platform or engine_platform()
        pin = pin["platforms"].get(platform)
        if not pin:
            raise ValueError(f"No frozen chat environment for {platform}")
    if not isinstance(pin, dict):
        raise ValueError("chat_bundle requires huggingface_url and sha256")
    url, digest = pin.get("huggingface_url"), pin.get("sha256")
    cache = Path(registry).resolve().parent.parent / "experiments"
    write(f"Checking frozen chat environment for {record['agent_id']} ...")
    local = pin.get("local") is True
    # A published pin can refer to the worker already tested in this checkout.
    frozen = None
    if discover and platform and not local:
        frozen = cache / "frozen" / platform.split("/")[1]

    def fetch(source, stream):
        if frozen and re.fullmatch(r"[a-zA-Z0-9_.-]+", record["agent_id"]):
            candidate = frozen / "chat" / (record["agent_id"] + ".zip")
            if candidate.is_file() and file_sha256(candidate) == digest:
                write(f"Using verified local chat package: {candidate}")
                stream.write(candidate.read_bytes())
                return
        write(f"Downloading chat package: {source}")
        download(source, stream)

    if local:
        if url or not re.fullmatch(r"[a-zA-Z0-9_.-]+", record["agent_id"]):
            raise ValueError("Invalid local chat pin")
        archive = cache.parent / "chat" / (record["agent_id"] + ".zip")
        if file_sha256(archive) != digest:
            raise ValueError("Local chat ZIP does not match registry")
        cache.mkdir(parents=True, exist_ok=True)
    else:
        check_source(url, digest)
        cache.mkdir(parents=True, exist_ok=True)
        # A second concurrent chat can reuse the first download after validation.
        with FileLock(cache / (digest + ".zip.lock")):
            archive = cached_zip(url, digest, cache / "cache", fetch=fetch)
    # Isolate simultaneous sessions and always regenerate missing or edited files
    # from the verified small ZIP. The large image remains shared across sessions.
    with TemporaryDirectory(dir=cache, prefix="chat-") as temp:
        root = Path(temp) / "package"
        unpack(archive, root)
        agent, bundle = read_chat_package(root, record["agent_id"], platform=platform)
        if bundle["schema"] == "abb.chat-worker.v1":
            restore_missing_sample(agent.path, project, source_record)
        if bundle.get("atif_status") == "partial":
            write("The frozen worker's verification run has partial ATIF. Some trajectory events may be missing.")
        tag, _, image_digest = image_spec(bundle)
        images = cache.parent / "images" if local else cache / "images" / image_digest
        images.mkdir(parents=True, exist_ok=True)
        receipt = cache / (image_digest + ".id")
        if frozen and not receipt.exists():
            previous = frozen / "experiments" / receipt.name
            if previous.is_file():
                receipt = previous
        with FileLock(str(receipt) + ".lock"):
            source = ensure_image(bundle, url, images, receipt=receipt, write=write,
                                  reuse_local_worker=discover and local,
                                  alternate_dir=frozen / "images" if frozen else None)
            image_id = bundle["worker"] if source == "worker-id" else receipt.read_text()
        if bundle["schema"] == "abb.chat-worker.v1":
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
                raise ValueError("Invalid Docker worker ID")
            actual = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image_id],
                text=True).strip()
            if actual != bundle["platform"]:
                raise ValueError("Loaded worker has the wrong architecture")
            agent = replace(agent, worker_image=image_id)
            write(f"Using frozen worker {image_id} ({actual}, ATIF {bundle['atif_status']})")
        provenance = {"huggingface_url": url, "sha256": digest, "image_tag": tag,
                      "archive_sha256": image_digest, "image_id": image_id}
        if agent.worker_image:
            provenance.update(platform=actual, verified_run=bundle["run_id"], atif_status=bundle["atif_status"])
        (agent.path / "provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
        yield agent
