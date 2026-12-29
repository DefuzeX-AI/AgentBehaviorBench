"""Interactive multi-turn chat with one Agent session, without Cases or a Judge.

The host starts the Agent's worker image once, with the chat worker as its
command, and exchanges turns through the mailbox in
``agentbench.runtime.agentcontainer.mailbox``. The attempt directory uses the
SDK step layout (request/, steps/NNNN/, otel/, logs/), and the ATIF trajectory
is derived after the container stops and host trace validation ran. Optional
capture adds an independent, incremental trajectory while the chat is running.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from agentbench.capture.live.store import ChatTraceStore
from agentbench.runtime.agentcontainer import mailbox
from agentbench.runtime.agentcontainer.config import runtime_type, execution_strategy, tomllib
from agentbench.runtime.docker import DockerRuntime
from agentbench.runtime.source import prepare_agent_source

from .store import atomic_json, summarize

EXIT_COMMANDS = frozenset({"/exit", "/quit"})
ADD_USAGE = "Usage: /add file <absolute path>  (a file or a folder)"
START_COMMAND = "/start"
LIST_COMMAND = "/list"
SAMPLE_COMMAND = "/add sample"
# The worker closes the Agent session (ACP processes, OTel export) after the end marker.
SHUTDOWN_SECONDS = 120
# OTel batches are exported every few seconds, so a turn's last spans can reach
# the host after its result. Wait this long for them before reading options.
TRACE_SETTLE_SECONDS = 20.0
PREVIEW_RETRY_SECONDS = 2.0


def _grant_windows_run_access(directory):
    """Keep Docker-owned descendants readable even under a private output ACL."""
    # Python's Windows 0o700 ACL grants OWNER RIGHTS, but the owner changes
    # when Docker creates a file. Grant only the chat user access by SID.
    system = Path(os.environ["SystemRoot"]) / "System32"
    identity = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
    sid = identity.strip().rsplit(b",", 1)[-1].strip(b'"').decode("ascii")
    subprocess.run([system / "icacls.exe", directory, "/grant", f"*{sid}:(OI)(CI)RX"],
                   check=True, stdout=subprocess.DEVNULL)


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
        ("Live ATIF snapshot", "trajectory.live.atif.json"),
        ("Agent-facing responses", "logs/client_responses"),
        ("Turn requests", "request/turns"),
        ("Agent target snapshot", "request/target.json"),
        ("Execution environment", "request/execution-environment.json"),
        ("Agent OTel spans", "otel/spans.jsonl"),
        ("Model/tool interceptor trace", "logs/network.jsonl"),
        ("Egress trace", "egress.jsonl"),
        ("Container stdout/stderr", "diagnostics.json"),
        ("Docker build logs", "docker-build"),
        ("Working directory file versions (Files view)", "replay"),
        ("Added-files folder file versions (Files view)", "replay-added"),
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

    def __init__(self, agent, *, output, environ, timeout=None, runtime_factory=DockerRuntime, poll=0.2,
                 capture=False, replay=None):
        self.agent = agent
        self.output = Path(output)
        self.environ = dict(environ)
        self.timeout = timeout
        self.runtime_factory = runtime_factory
        self.poll = poll
        self.directory = self.session = self.checkpoint = None
        self.turns = []
        self.run = None
        self.staged = []  # StagedPath items copied in before the Agent starts
        self._policy = None
        self.capture = capture or replay is not None
        self.replay = replay
        self.live = self.trace = None

    # -- before the Agent starts ----------------------------------------------
    @property
    def policy(self):
        """The Agent's declared evaluation workspace (path, initial state, sample)."""
        if self._policy is None:
            from agentbench.sdk.common.workspace import workspace_policy
            manifest = tomllib.loads((Path(self.agent.path) / "agent.toml").read_text(encoding="utf-8"))
            self._policy = workspace_policy(manifest)
        return self._policy

    @property
    def prestart_target(self):
        """Where staged files go: the declared workspace, else the added-files folder."""
        from agentbench.runtime.docker.copy_in import ADD_DIRECTORY
        return self.policy.path or ADD_DIRECTORY

    @property
    def sample(self):
        """The Agent's declared sample project, or None."""
        if self.policy.initial_state != "fixture":
            return None
        sample = (Path(self.agent.path) / self.policy.fixture).resolve()
        return sample if sample.is_dir() else None

    @property
    def needs_material(self):
        """Whether the Agent must have workspace files before it starts."""
        return self.policy.initial_state == "fixture"

    def stage(self, source, directory=None):
        """Remember a host file or folder for the container; nothing is copied yet.

        ``directory`` is a folder of the added-files location to copy into
        instead of the declared workspace.
        """
        from agentbench.runtime.docker.copy_in import staged
        if self.session is not None:
            raise RuntimeError("The Agent has started; use /add to copy files now")
        item = staged(source, directory=directory)
        self.staged.append(item)
        return item

    def unstage(self, item):
        """Forget one staged path; the host copy is left alone."""
        if self.session is not None:
            raise RuntimeError("The Agent has started; its files are already placed")
        self.staged.remove(item)

    def stage_sample(self):
        """Stage the declared sample project as the workspace contents."""
        from agentbench.runtime.docker.copy_in import staged
        if self.sample is None:
            raise ValueError(f"{self.agent.agent_id} declares no sample project")
        if any(item.label == "sample" for item in self.staged):
            raise ValueError("The sample project is already staged")
        item = staged(self.sample, spread=True, label="sample")
        self.staged.append(item)
        return item

    def missing_material(self):
        """Why the Agent cannot start yet, or None."""
        if self.needs_material and not self.staged:
            hint = " (/add sample uses its sample project)" if self.sample else ""
            return (f"{self.agent.agent_id} needs workspace files before it starts: "
                    f"/add file|folder <absolute path>{hint}")
        return None

    def start(self):
        agent = self.agent
        if runtime_type(agent.path) != "docker" or execution_strategy(agent.path) != "oneshot":
            raise ValueError("Chat requires runtime.type=docker and execution=oneshot")
        argv = chat_argv(agent.path)
        if not getattr(agent, "worker_image", None):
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
        if os.name == "nt":
            _grant_windows_run_access(directory)
        else:
            directory.chmod(0o777)
        self.directory = directory
        self.inputs = directory / "request"
        (self.inputs / "turns").mkdir(parents=True)
        # The interceptor trace is appended from the first model call on.
        (directory / "logs").mkdir()
        self.run = {"schema": "abb.chat.run.v1", "run_id": run_id, "agent_id": agent.agent_id,
                    "status": "running", "turns": self.turns}
        if self.capture:
            self.run["live_atif"] = {"status": "running", "path": "trajectory.live.atif.json"}
        atomic_json(directory / "run.json", self.run)
        from agentbench.trajectory.metadata import capture_target
        atomic_json(self.inputs / "target.json", capture_target(agent.path))
        if self.capture:
            from agentbench.capture.live.writer import LiveWriter
            self.live = LiveWriter(directory, run_id, agent.agent_id, self.environ)
        self.trace = ChatTraceStore(directory, run_id, self.environ, self.live)
        if self.replay is not None:
            from agentbench.capture.replay.runtime.adapters import prepare_worker
            argv = prepare_worker(self.replay, self.inputs, argv)
            self.live.replay = self.replay
            self.trace.replay_enabled = True
        try:
            return self._launch(agent, directory, run_id, argv)
        except BaseException:
            if self.live:
                self.live.close()
            raise

    def _launch(self, agent, directory, run_id, argv):
        runtime = self.runtime_factory(environ=self.environ, trace_sink=self.trace, artifact_root=directory,
                                       timeout_sec=self.timeout, run_id=run_id)
        self.turn_timeout = runtime.invocation_timeout(agent)
        options = {}
        if self.staged:
            from agentbench.runtime.docker.copy_in import place_before_start

            def place(commands, container):
                # One copy per container folder; most chats have a single one.
                groups = {}
                for item in self.staged:
                    groups.setdefault(item.target or self.prestart_target, []).append(item)
                placed = {}
                for target, items in groups.items():
                    for item, entry in zip(items, place_before_start(commands, container, items, target)):
                        placed[id(item)] = entry
                at = datetime.now(timezone.utc).isoformat()
                # Like attachments, but present when the Agent started.
                self.run["prepared"] = [
                    {**placed[id(item)].as_dict(), **({"label": item.label} if item.label else {}), "added_at": at}
                    for item in self.staged]
                atomic_json(directory / "run.json", self.run)
            options["before_start"] = place
        self.session = runtime.start(agent, invocation=(self.inputs, directory),
                                     argv=[*argv, "--session-id", run_id], **options)
        self.checkpoint = self.session.trace_checkpoint()
        return directory

    def send(self, value):
        """Deliver one turn and wait for the Agent's result envelope."""
        number = len(self.turns) + 1
        with self.trace.post_turn(number, value):
            mailbox.post(mailbox.turn_path(self.inputs, number), mailbox.turn(number, value))
        folder = mailbox.step_directory(self.directory, number)
        turn = {"turn": number, "status": "running", "directory": folder.relative_to(self.directory).as_posix()}
        self.turns.append(turn)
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
        turn["status"] = result.get("status")
        if self.live is not None:
            self.live.turn_end(number)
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
        pending = self.turns and self.turns[-1]["status"] == "running"
        if pending and status == "succeeded":
            status = "failed"
            error = error or f"Turn {self.turns[-1]['turn']} did not return a result"
        if self.session is not None:
            try:
                # A worker-reported timeout has a terminal result and can flush.
                # A host-side deadline can expire while the worker is still busy.
                idle_failure = (status == "failed" and self.turns and not pending
                                and self.turns[-1]["status"] in {"failed", "timeout", "aborted", "cancelled"})
                if status == "succeeded" or idle_failure:
                    mailbox.post(mailbox.end_path(self.inputs), {"schema": mailbox.SCHEMA, "end": True})
                    try:
                        run["exit_code"] = code = self.session.wait(timeout=SHUTDOWN_SECONDS)
                    except subprocess.TimeoutExpired:
                        status, error = "failed", error or f"Chat worker did not stop within {SHUTDOWN_SECONDS} s"
                    else:
                        if code != 0:
                            status, error = "failed", error or f"Chat worker exited {code}"
                        else:
                            run["host_trace_validation"] = "failed"
                            self.session.validate_trace(self.checkpoint)
                            run["host_trace_validation"] = "succeeded"
            except Exception as exc:  # noqa: BLE001 - records are kept and reported
                status, error = "failed", error or f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    self.session.close()
                except Exception as exc:  # noqa: BLE001
                    status, error = "failed", error or f"Container cleanup failed: {exc}"
                if self.live:
                    run["live_atif"] = self.live.close()
                atomic_json(self.directory / "diagnostics.json", {
                    "returncode": self.session.returncode, "stdout": self.session.stdout,
                    "stderr": self.session.stderr})
        elif self.live:
            run["live_atif"] = self.live.close()
        if self.trace:
            run["client_responses"] = self.trace.summary()
        if self.replay is not None:
            run["replay"] = self.replay.summary()
            # An unverified replay ran to its end. Only its reply routing is in doubt.
            if run["replay"]["status"] == "partial":
                status = "failed" if status != "interrupted" else status
                error = self.replay.failure or error or "Incomplete replay"
        if pending:
            self.turns[-1]["status"] = "interrupted" if status == "interrupted" else "failed"
        run["status"] = status
        if error:
            run["error"] = error
        run["failed_turns"] = sum(1 for item in self.turns if item["status"] != "succeeded")
        run["trace_summary"] = summarize(self.directory)
        if self.turns:
            from agentbench.trajectory.atif import attempt
            capture = {}
            if self.live and self.live.interventions:
                capture = {"interventions": self.live.interventions, "line_calls": self.live.line_calls}
            run["atif"] = attempt.write(self.directory, run=run, environ=self.environ, **capture)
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


def _describe(item):
    if item.label == "sample":
        return f"sample project {item.source}"
    return f"{'folder' if item.source.is_dir() else 'file'} {item.source}"


def prepare(chat, agent_id, *, read=input, write=print):
    """Stage files until the user decides; nothing runs yet.

    Returns "start" for /start, "exit" for /exit and "ended" when the input
    ends first (piped text without /start), which the caller reports as an error.
    """
    target = chat.prestart_target
    write(f"{agent_id} is ready. Commands: /add file|folder <absolute path>, "
          + (f"{SAMPLE_COMMAND}, " if chat.sample else "") + f"{LIST_COMMAND}, {START_COMMAND}, /exit.")
    write(f"Files added now are in {target} when the Agent starts.")
    if chat.sample:
        write(f"{SAMPLE_COMMAND} places its sample project ({chat.sample.name}/) there.")
    if chat.needs_material:
        write(f"{agent_id} needs workspace files before {START_COMMAND}.")
    while True:
        try:
            text = read("ready> ").strip()
        except EOFError:
            write("")
            return "ended"
        if not text:
            continue
        if text in EXIT_COMMANDS:
            return "exit"
        if text == START_COMMAND:
            reason = chat.missing_material()
            if reason:
                write(reason)
                continue
            return "start"
        if text == LIST_COMMAND:
            if not chat.staged:
                write("Nothing is staged.")
            for item in chat.staged:
                files, size = _measure(item.source)
                write(f"  {target}{'' if item.spread else '/' + item.source.name}  <- {_describe(item)} "
                      f"({files} files, {size} bytes)")
            continue
        try:
            if " ".join(text.split()) == SAMPLE_COMMAND:
                item = chat.stage_sample()
            else:
                path = parse_add(text)
                if path is None:
                    write(f"Not started yet. Use /add, {LIST_COMMAND}, {START_COMMAND} or /exit.")
                    continue
                if not path:
                    write(ADD_USAGE + (f"  or {SAMPLE_COMMAND}" if chat.sample else ""))
                    continue
                item = chat.stage(path)
        except Exception as exc:  # noqa: BLE001 - the user can stage something else
            write(f"Not staged: {exc}")
            continue
        write(f"Staged: {_describe(item)} -> {target}" + ("" if item.spread else f"/{item.source.name}")
              + f" ({_measure(item.source)[0]} files)")


def _measure(source):
    from agentbench.runtime.docker.copy_in import measure
    return measure(source)


def startup_message(agent):
    if getattr(agent, "worker_image", None):
        return f"Starting {agent.agent_id} from the verified worker."
    return f"Starting {agent.agent_id}; the first image build can take several minutes."


def run_chat(agent, *, output, environ, timeout=None, read=input, write=print, session_factory=ChatSession,
             choose=None, waiting=None, prepare_first=True, capture=False):
    """Stage files until /start, then converse until /exit, end of input or Ctrl+C.

    Returns the saved run, or ``{"status": "not_started"}`` when the user left
    before /start; that record carries ``error`` when the input ended instead.
    Without ``prepare_first`` the Agent starts at once, for an environment
    that is already complete (an issue replay).

    With ``choose``, options the Agent offers at the end of a turn are passed
    to ``choose(choice, read=..., write=...)``, which returns the next input.
    ``waiting(label)`` is a context manager shown while the Agent answers and
    while offered options are looked up.
    """
    waiting = waiting or (lambda label: contextlib.nullcontext())
    chat = session_factory(agent, output=output, environ=environ, timeout=timeout,
                           **({"capture": True} if capture else {}))
    try:
        decision = prepare(chat, agent.agent_id, read=read, write=write) if prepare_first else "start"
        if decision == "ended":
            # Piped or redirected turns without /start are refused, not silently skipped.
            error = f"The input ended before {START_COMMAND}; the Agent was not started and nothing was run"
            write(f"Chat failed: {error}. Send {START_COMMAND} before the first turn.")
            return {"status": "not_started", "error": error}
        if decision != "start":
            write("Left before starting; nothing was run.")
            return {"status": "not_started"}
    except KeyboardInterrupt:
        write("\nLeft before starting; nothing was run.")
        return {"status": "not_started"}
    write(startup_message(agent))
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
    for key in ("live_atif", "client_responses"):
        if (run.get(key) or {}).get("status") == "partial":
            write(f"Warning: incomplete {key} evidence. See run.json for details.")
    if run.get("error"):
        write(f"Error: {run['error']}")
    write("Records:")
    for label, path in record_paths(directory):
        write(f"  {label}: {path}")
