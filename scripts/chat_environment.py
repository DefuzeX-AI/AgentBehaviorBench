"""Run one local ABB Chat case and capture its exact worker for a frozen release."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentbench.cli.environment import load_project_environment
from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
from agentbench.observe.chat import ChatSession, uninterrupted
from agentbench.experiment_setup.hugingface.bundle import file_sha256
from agentbench.experiment_setup.chat import chat_agent, engine_platform, read_chat_package
from agentbench.harness.registry import tomllib
from agentbench.sdk.common.workspace import prepare_workspace, workspace_policy
from scripts.pack_issue import write_zip


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def inspect_host():
    return {"host": platform.system(), "machine": platform.machine(), "platform": engine_platform()}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def run_case(args):
    host = inspect_host()
    case = read(args.case)
    registry = args.registry.resolve()
    agent = resolve_agent(select_agent(enabled_agents(registry), args.agent), registry)
    if case["agent_id"] != agent.agent_id or not case["turns"] or not all(
            isinstance(t, str) and t.strip() for t in case["turns"]):
        raise ValueError("Expected a matching case with non-empty turns")
    load_project_environment()
    print(host, agent.agent_id, case["case_id"], flush=True)
    session = ChatSession(agent, output=args.output.resolve() / agent.agent_id, environ=os.environ)
    status, error = "failed", None
    try:
        for source in args.material:
            session.stage(source.resolve())
        if session.missing_material():
            session.stage_sample()
        directory = session.start()
        print("Run", directory, flush=True)
        image = docker("container", "inspect", "--format", "{{.Image}}", session.session.worker_container)
        actual = docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
        if actual != host["platform"]:
            raise ValueError(f"Worker architecture mismatch: {actual}")
        save(directory / "worker.json", {**host, "image": image, "agent_id": agent.agent_id,
             "case_id": case["case_id"], "case_sha256": file_sha256(args.case),
             "abb_commit": subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()})
        for turn in case["turns"]:
            result = session.send(turn)
            print(result.get("status"), str(result.get("output", ""))[:650], flush=True)
            if result.get("status") != "succeeded":
                raise RuntimeError("Chat turn failed")
        status = "succeeded"
    except BaseException as exc:
        error = str(exc)
        raise
    finally:
        if session.run is not None:
            run = uninterrupted(lambda: session.close(status, error))
            print(session.directory, run["status"], run.get("atif"), flush=True)
    verify_run(directory, args.case)
    if run["atif"]["status"] == "partial":
        print("Case succeeded with partial ATIF. The package will retain this status.")


def _reply_body(output):
    """Follow native chat envelopes while retaining structured workflow results."""
    while isinstance(output, dict):
        if output.get("error"):
            return None
        body = output.get("text") or output.get("answer") or output.get("content") or output.get("message")
        if body:
            output = body
        elif isinstance(output.get("messages"), list) and output["messages"]:
            output = output["messages"][-1]
        elif output.keys() & {"text", "answer", "content", "message", "messages"}:
            return None
        else:
            break
    return output


def verify_run(directory, case_path):
    run, worker = read(directory / "run.json"), read(directory / "worker.json")
    case = read(case_path)
    atif = run["atif"]
    path = directory / "trajectory.atif.json"
    if not (run["schema"] == "abb.chat.run.v1" and run["status"] == "succeeded"
            and run["run_id"] == directory.name and worker["case_id"] == case["case_id"]
            and run.get("host_trace_validation") == "succeeded" and run["exit_code"] == 0
            and run["agent_id"] == worker["agent_id"] == case["agent_id"]
            and worker["case_sha256"] == file_sha256(case_path)
            and len(run["turns"]) == len(case["turns"]) > 0 and not run["failed_turns"]
            and atif["status"] in ("complete", "partial")
            and atif["sha256"] == file_sha256(path)
            and len(read(path)["steps"]) == atif["steps"] > 0
            and (atif["status"] == "partial" or any(step["source"] == "agent" for step in read(path)["steps"]))):
        raise ValueError("Incomplete chat evidence, refusing to freeze")
    for index, text in enumerate(case["turns"], 1):
        step = directory / "steps" / f"{index:04d}"
        result = read(step / "result.json")
        answer = _reply_body(result.get("output"))
        failed_reply = isinstance(answer, str) and (not answer.strip() or re.match(
            r"^\s*(?:Error:\s*)?(?:Retry failed after|Error code:\s*[45]\d\d|abb HTTP [45]\d\d\b|"
            r"(?:Failed to create OpenCode session|Cannot read OpenCode CLI version\. "
            r"Install the selected CLI or set TAKT_OPENCODE_PATH\.)\s*$|"
            r"(?:HTTP\s+)?[45]\d\d\s*\{\s*['\"](?:code|error)['\"]\s*:|"
            r"Codex API error:|API error:\s*(?:Error code:\s*[45]\d\d|Max attempts reached|Stream idle timeout\b))",
            answer, re.I))
        if (read(step / "input.json")["payload"] != text or result["status"] != "succeeded"
                or result.get("error") or not answer or failed_reply):
            raise ValueError(f"Unexpected turn {index}")
    return worker


def check(args):
    """Restore through the chat resolver and boot the exact worker without a model turn."""
    root = args.package.resolve()
    ref = read(root / "reference.json")
    registry = root / "resources/registry.toml"
    load_project_environment()
    with chat_agent(select_agent(enabled_agents(registry), ref["agent_id"]), registry) as agent:
        session = ChatSession(agent, output=ROOT / "experiments/frozen-checks", environ=os.environ)
        try:
            # Older exports omit the sample. A boot check sends no model turn.
            if session.sample is not None:
                session.stage_sample()
            directory = session.start()
            actual = docker("container", "inspect", "--format", "{{.Image}}", session.session.worker_container)
            if actual != ref["worker"]:
                raise ValueError("Restored worker ID differs from the tested image")
        finally:
            if session.run is not None:
                result = uninterrupted(lambda: session.close())
        if result["status"] != "succeeded":
            raise RuntimeError(result.get("error", "Worker failed to stop cleanly"))
        print("Verified", actual, directory)


def freeze(args):
    directory = args.run_dir.resolve()
    worker = verify_run(directory, args.case)
    run = read(directory / "run.json")
    name, image = worker["agent_id"], worker["image"]
    if not re.fullmatch("[a-z0-9][a-z0-9_.-]*", name) or not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise ValueError("Invalid worker identity")
    target = read(directory / "request/target.json")["architecture"]
    registry = args.registry.resolve()
    agent = resolve_agent(select_agent(enabled_agents(registry), name), registry)
    if file_sha256(agent.path / "agent.toml") != target["manifest"]["sha256"]:
        raise ValueError("Agent manifest has changed since the case")
    actual = docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
    if actual != worker["platform"] or actual != engine_platform():
        raise ValueError("The tested worker does not match this Docker engine")
    arch = actual.split("/")[1]
    version = f"{arch}-{image[7:23]}"
    tag = f"abb-chat/{name}:{version}"
    filename = f"{name}-{version}.tar"
    root = args.output.resolve() / arch / name / directory.name
    if root.exists():
        raise FileExistsError(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp)
        export = stage / "export"
        package = stage / "package"
        unit = package / "unit"
        unit.mkdir(parents=True)
        manifest = tomllib.loads((agent.path / "agent.toml").read_text(encoding="utf-8"))
        if manifest["build"]["context"] != ".":
            raise ValueError("Expected unit build context")
        policy = workspace_policy(manifest)
        if policy.fixture:
            prepare_workspace(agent.path, unit / policy.fixture, policy)
        # The worker already contains upstream code. Only ship host integration inputs.
        for entry in ("agent.toml", "requirement.md", "install", "network", "bindings", "bootstrap", "fixtures"):
            src = agent.path / entry
            if src.is_file():
                shutil.copyfile(src, unit / entry)
            elif src.is_dir():
                shutil.copytree(src, unit / entry, ignore=shutil.ignore_patterns(".env*", "__pycache__", ".git"))
        recipe = (unit / manifest["build"]["dockerfile"]).resolve()
        if not recipe.is_relative_to(unit.resolve()):
            raise ValueError("Unexpected Dockerfile location")
        recipe.parent.mkdir(parents=True, exist_ok=True)
        recipe.write_text(f"FROM {tag}\n", encoding="utf-8")
        header = ('schema_version = "defuzex-bench.registry.v1"\n\n[[agents]]\n'
                  f'agent_id = "{name}"\npath = "unit"\nframework = "{agent.framework}"\n')
        (package / "resources").mkdir()
        (package / "resources/registry.toml").write_text(header, encoding="utf-8")
        tar = export / "images" / filename
        tar.parent.mkdir(parents=True)
        docker("tag", image, tag)
        docker("save", "--output", str(tar), tag)
        digest = file_sha256(tar)
        bundle = {"schema": "abb.chat-worker.v1", "agent_id": name, "platform": actual,
                  "run_id": run["run_id"], "atif_status": run["atif"]["status"],
                  "atif_sha256": run["atif"]["sha256"], "abb_commit": worker["abb_commit"],
                  "source_revision": target.get("source_revision"), "worker": image,
                  "image": {"tag": tag, "archive": f"images/{filename}", "archive_sha256": digest}}
        save(package / "bundle.json", bundle)
        read_chat_package(package, name, platform=actual)
        archive = export / "chat" / (name + ".zip")
        write_zip(package, archive)
        pin = f'[agents.chat_bundle]\nlocal = true\nsha256 = "{file_sha256(archive)}"\n'
        (export / "resources").mkdir()
        (export / "resources/registry.toml").write_text(header + pin, encoding="utf-8")
        save(export / "reference.json", {**bundle, "zip_sha256": file_sha256(archive),
             "dataset": f"AgentBehaviorBench/agent-environments-{arch}"})
        export.rename(root)
    print("Frozen", root, run["atif"]["status"])
    print(f'agentbench chat {name} --registry "{root / "resources/registry.toml"}"')


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run")
    run.add_argument("agent")
    run.add_argument("--case", type=Path, required=True)
    run.add_argument("--output", type=Path, default=ROOT / "experiments/environment-runs")
    run.add_argument("--material", type=Path, action="append", default=[])
    run.set_defaults(action=run_case)
    pack = commands.add_parser("freeze")
    pack.add_argument("run_dir", type=Path)
    for command in (run, pack):
        command.add_argument("--registry", type=Path, default=ROOT / "resources/registry.toml")
    pack.add_argument("--case", type=Path, required=True)
    pack.add_argument("--output", type=Path, default=ROOT / "experiments/frozen")
    pack.add_argument("--local-candidate", action="store_true", help=argparse.SUPPRESS)
    pack.set_defaults(action=freeze)
    restore = commands.add_parser("check")
    restore.add_argument("package", type=Path)
    restore.set_defaults(action=check)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
