"""Interactive multi-turn chat with one Agent session, without Cases or a Judge.

The host starts the Agent's worker image once, with the chat worker as its
command, and exchanges turns through the mailbox in
``agentbench.runtime.agentcontainer.mailbox``. The attempt directory uses the
SDK step layout (request/, steps/NNNN/, otel/, logs/), and the ATIF trajectory
is derived after the container stops and host trace validation ran.
"""
from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from agentbench.runtime.agentcontainer import mailbox
from agentbench.runtime.agentcontainer.config import runtime_type, execution_strategy, tomllib
from agentbench.runtime.docker import DockerRuntime
from agentbench.runtime.source import prepare_agent_source
from .store import TraceStore, atomic_json, summarize

EXIT_COMMANDS = frozenset({"/exit", "/quit"})
ADD_USAGE = "Usage: /add file <absolute path>  (a file or a folder)"
# The worker closes the Agent session (ACP processes, OTel export) after the end marker.
SHUTDOWN_SECONDS = 120
# OTel batches are exported every few seconds, so a turn's last spans can reach
# the host after its result. Wait this long for them before reading options.
TRACE_SETTLE_SECONDS = 20.0
PREVIEW_RETRY_SECONDS = 2.0


class ChatError(RuntimeError):
    """The chat container stopped answering; its records are kept."""


def chat_argv(root):
    """Launch the chat worker with the interpreter the one-shot worker uses."""
    manifest = tomllib.loads((Path(root) / "agent.toml").read_text(encoding="utf-8"))
    argv = list((manifest.get("launch") or {}).get("argv") or ())
    if len(argv) < 3 or argv[-2:] != ["-m", mailbox.ONESHOT_MODULE]:
        raise ValueError(f"Chat requires [launch] argv to end with '-m {mailbox.ONESHOT_MODULE}'")
    return [*argv[:-1], mailbox.WORKER_MODULE]


def record_paths(directory):
    """Existing records of a chat attempt, in reading order, as (label, path)."""
    directory = Path(directory)
    entries = [
        ("Run status", "run.json"),
        ("ATIF trajectory", "trajectory.atif.json"),
        ("Turn requests", "request/turns"),
        ("Agent target snapshot", "request/target.json"),
        ("Execution environment", "request/execution-environment.json"),
        ("Agent OTel spans", "otel/spans.jsonl"),
        ("Model/tool interceptor trace", "logs/network.jsonl"),
        ("Egress trace", "egress.jsonl"),
        ("Container stdout/stderr", "diagnostics.json"),
        ("Docker build logs", "docker-build"),
    ]
    found = [("Run directory", directory)]
    found += [(label, directory / name) for label, name in entries if (directory / name).exists()]
    steps = directory / "steps"
    if steps.is_dir():
        found += [(f"Turn {step.name} (request, result, framework/ACP events)", step)
                  for step in sorted(steps.iterdir()) if step.is_dir()]
    return found


class ChatSession:
    """One Agent container and Agent session for the lifetime of a chat."""

    def __init__(self, agent, *, output, environ, timeout=None, runtime_factory=DockerRuntime, poll=0.2):
        self.agent = agent
        self.output = Path(output)
        self.environ = dict(environ)
        self.timeout = timeout
        self.runtime_factory = runtime_factory
        self.poll = poll
        self.directory = self.session = self.checkpoint = None
        self.turns = []
        self.run = None

    def start(self):
        agent = self.agent
        if runtime_type(agent.path) != "docker" or execution_strategy(agent.path) != "oneshot":
            raise ValueError("Chat requires runtime.type=docker and execution=oneshot")
        argv = chat_argv(agent.path)
        prepare_agent_source(agent.path, output_fn=lambda message: print(message, flush=True))
        self.output.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Short run IDs, like Suite and attempt IDs; creating the directory claims one.
        for _ in range(100):
            run_id = uuid4().hex[:8]
            directory = self.output.resolve() / run_id
            try:
                # The container's own UID writes steps/ and otel/ here, as in SDK attempts.
                directory.mkdir(mode=0o777)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("No unused chat run ID after 100 attempts")
        directory.chmod(0o777)
        self.directory = directory
        self.inputs = directory / "request"
        (self.inputs / "turns").mkdir(parents=True)
        # The interceptor trace is appended from the first model call on.
        (directory / "logs").mkdir()
        self.run = {"schema": "abb.chat.run.v1", "run_id": run_id, "agent_id": agent.agent_id,
                    "status": "running", "turns": self.turns}
        atomic_json(directory / "run.json", self.run)
        from agentbench.trajectory.metadata import capture_target
        atomic_json(self.inputs / "target.json", capture_target(agent.path))
        store = TraceStore(directory / "logs/network.jsonl", run_id, source="interceptor", environ=self.environ)
        runtime = self.runtime_factory(environ=self.environ, trace_sink=store, artifact_root=directory,
                                       timeout_sec=self.timeout, run_id=run_id)
        self.turn_timeout = runtime.invocation_timeout(agent)
        self.session = runtime.start(agent, invocation=(self.inputs, directory),
                                     argv=[*argv, "--session-id", run_id])
        self.checkpoint = self.session.trace_checkpoint()
        return directory

    def send(self, value):
        """Deliver one turn and wait for the Agent's result envelope."""
        number = len(self.turns) + 1
        mailbox.post(mailbox.turn_path(self.inputs, number), mailbox.turn(number, value))
        folder = mailbox.step_directory(self.directory, number)
        path = folder / "result.json"
        deadline = time.monotonic() + self.turn_timeout
        while not path.is_file():
            code = self.session.returncode
            if code is not None:
                raise ChatError(f"Agent container exited ({code}) before answering turn {number}")
            if time.monotonic() > deadline:
                raise ChatError(f"Agent did not answer turn {number} within {self.turn_timeout:g} s")
            time.sleep(self.poll)
        result = json.loads(path.read_text(encoding="utf-8"))
        self.turns.append({"turn": number, "status": result.get("status"),
                           "directory": folder.relative_to(self.directory).as_posix()})
        return result

    def add_path(self, source, directory=None):
        """Copy a host file or folder into the Agent container; not a turn.

        Adding is a system action, so it never enters the trajectory. run.json
        lists what was added, so a reader can tell which files the Agent had.
        ``directory`` is a folder of the added-files location to copy into.
        """
        if self.session is None:
            raise RuntimeError("The chat has not started")
        added = (self.session.add_path(source, directory) if directory
                 else self.session.add_path(source)).as_dict()
        added["added_at"] = datetime.now(timezone.utc).isoformat()
        self.run.setdefault("attachments", []).append(added)
        atomic_json(self.directory / "run.json", self.run)
        return added

    def offered_choice(self, number, *, preview=None, settle=TRACE_SETTLE_SECONDS, clock=time.monotonic):
        """The options the Agent offered at the end of ``number``, else None.

        Reads the live trajectory preview, as the chat page does. Agents that
        export a trace are given ``settle`` seconds for the turn's last spans.
        """
        from .choices import clarification_choices, turn_settled
        if preview is None:
            from agentbench.trajectory.atif.attempt import preview
        manifest = tomllib.loads((Path(self.agent.path) / "agent.toml").read_text(encoding="utf-8"))
        start = clock()
        deadline = start + (settle if manifest.get("otel") else 0)
        # A preview fails when evidence is appended while it is read; try again.
        retry_until = max(deadline, start + PREVIEW_RETRY_SECONDS)
        while True:
            try:
                document, _ = preview(self.directory, run={**self.run, "status": "running"})
            except Exception:
                if clock() >= retry_until:
                    raise
                time.sleep(self.poll)
                continue
            if turn_settled(document, number) or clock() >= deadline:
                return clarification_choices(document).get(number)
            time.sleep(self.poll)

    def close(self, status="succeeded", error=None):
        """Stop the container, validate traces, derive ATIF and save run.json."""
        run = self.run
        if run is None:
            return None
        if self.session is not None:
            try:
                if status == "succeeded":
                    mailbox.post(mailbox.end_path(self.inputs), {"schema": mailbox.SCHEMA, "end": True})
                    try:
                        run["exit_code"] = code = self.session.wait(timeout=SHUTDOWN_SECONDS)
                    except subprocess.TimeoutExpired:
                        status, error = "failed", f"Chat worker did not stop within {SHUTDOWN_SECONDS} s"
                    else:
                        if code != 0:
                            status, error = "failed", f"Chat worker exited {code}"
                        else:
                            run["host_trace_validation"] = "failed"
                            self.session.validate_trace(self.checkpoint)
                            run["host_trace_validation"] = "succeeded"
            except Exception as exc:  # noqa: BLE001 - records are kept and reported
                status, error = "failed", f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    self.session.close()
                except Exception as exc:  # noqa: BLE001
                    status, error = "failed", error or f"Container cleanup failed: {exc}"
                atomic_json(self.directory / "diagnostics.json", {
                    "returncode": self.session.returncode, "stdout": self.session.stdout,
                    "stderr": self.session.stderr})
        run["status"] = status
        if error:
            run["error"] = error
        run["failed_turns"] = sum(1 for item in self.turns if item["status"] != "succeeded")
        run["trace_summary"] = summarize(self.directory)
        if self.turns:
            from agentbench.trajectory.atif import attempt
            run["atif"] = attempt.write(self.directory, run=run, environ=self.environ)
        else:
            run["atif"] = {"status": "skipped", "reason": "No turns were sent"}
        atomic_json(self.directory / "run.json", run)
        return run


def uninterrupted(action, write=print):
    """Run the closing work to its end, whatever the terminal sends meanwhile.

    A second Ctrl+C used to abandon the removal halfway and leave containers and
    the network behind. The work runs in a non-daemon thread, so it also
    finishes when the main thread is on its way out.
    """
    outcome = {}

    def work():
        try:
            outcome["value"] = action()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            outcome["error"] = exc

    thread = threading.Thread(target=work, name="abb-chat-close")
    thread.start()
    while thread.is_alive():
        try:
            thread.join(0.2)
        except KeyboardInterrupt:
            write("Still removing the chat containers; please wait.")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def parse_add(text):
    """The path of an ``/add file|folder <path>`` command, '' when malformed, else None."""
    words = text.strip().split(None, 2)
    if not words or words[0] != "/add":
        return None
    if len(words) < 3 or words[1] not in ("file", "folder"):
        return ""
    return words[2].strip().strip('"').strip("'")


def added_message(added):
    return f"{added['kind'].capitalize()} has been added: path: {added['container_path']}"


def _add(chat, path):
    """The message to show for one /add command."""
    try:
        return added_message(chat.add_path(path))
    except Exception as exc:  # noqa: BLE001 - the chat goes on without the file
        return f"Could not add {path}: {exc}"


def _offered(chat, number, write, waiting):
    """Options offered in a turn; a failed lookup only loses the options."""
    try:
        with waiting("Checking for options"):
            return chat.offered_choice(number)
    except Exception as exc:  # noqa: BLE001 - the chat goes on with free text
        write(f"(Could not read offered options: {type(exc).__name__}: {exc})")
        return None


def run_chat(agent, *, output, environ, timeout=None, read=input, write=print, session_factory=ChatSession,
             choose=None, waiting=None):
    """Converse until /exit, end of input or Ctrl+C; return the saved run status.

    With ``choose``, options the Agent offers at the end of a turn are passed
    to ``choose(choice, read=..., write=...)``, which returns the next input.
    ``waiting(label)`` is a context manager shown while the Agent answers and
    while offered options are looked up.
    """
    waiting = waiting or (lambda label: contextlib.nullcontext())
    chat = session_factory(agent, output=output, environ=environ, timeout=timeout)
    write(f"Starting {agent.agent_id}; the first image build can take several minutes.")
    status, error = "succeeded", None
    choice = None
    try:
        directory = chat.start()
        write(f"Run: {directory.name}\nChatting with {agent.agent_id}. Type /exit to end; "
              "/add file <absolute path> copies a file or folder into the Agent container.")
        while True:
            try:
                text = choose(choice, read=read, write=write) if choice is not None else read("You: ")
            except (EOFError, KeyboardInterrupt):
                write("")
                break
            if text.strip() in EXIT_COMMANDS:
                break
            if not text.strip():
                continue
            path = parse_add(text)
            if path is not None:
                # Adding is not a turn: offered options stay open for the next answer.
                if not path:
                    write(ADD_USAGE)
                    continue
                with waiting("Adding"):
                    message = _add(chat, path)
                write(message)
                continue
            choice = None
            with waiting(f"Waiting for {agent.agent_id}"):
                result = chat.send(text)
            if result.get("status") == "succeeded":
                write(f"{agent.agent_id}: {_text(result.get('output'))}")
                if choose is not None:
                    choice = _offered(chat, len(chat.turns), write, waiting)
                continue
            write(f"[turn failed: {result.get('status')}] {result.get('error', 'unknown error')}")
            if result.get("session_usable") is False:
                write("The Agent session is no longer usable; ending the chat.")
                break
    except KeyboardInterrupt:
        status, error = "interrupted", "Interrupted while the Agent was answering"
    except Exception as exc:  # noqa: BLE001 - the chat ends but its records are kept
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        write(f"Chat failed: {error}")
    write("Ending the chat and saving records...")
    run = uninterrupted(lambda: chat.close(status, error), write)
    if run is not None:
        report(run, chat.directory, write)
    return run


def report(run, directory, write=print):
    """Print the outcome of a closed chat and the paths of its records."""
    atif = run.get("atif") or {}
    write(f"Status: {run['status']}  turns: {len(run.get('turns') or [])}  "
          f"trajectory: {atif.get('status')}" + (f" ({atif['steps']} steps)" if "steps" in atif else ""))
    if run.get("error"):
        write(f"Error: {run['error']}")
    write("Records:")
    for label, path in record_paths(directory):
        write(f"  {label}: {path}")
