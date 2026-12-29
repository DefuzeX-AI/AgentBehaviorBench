"""Page-driven chat: one ChatSession answered in the background, plus marks.

The viewer's HTTP handler stays thin; this controller owns the turn order, the
live trajectory preview and reviewer marks, which are written straight into
the saved trajectory once the chat has ended. A turn runs in a worker thread so
the page can poll the conversation while the Agent answers. Only one turn runs
at a time, matching the Agent session's own sequential contract.

The chat begins in the ``preparing`` phase: the page is open, the Agent is not
running, and files the page sends are held on the host. ``launch`` starts the
Agent with those files already in its container.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from agentbench.trajectory.atif import marks
from .chat import ChatSession

PHASES = ("preparing", "starting", "ready", "busy", "stopped", "ending", "ended")
UPLOAD_ID = re.compile(r"[0-9a-f-]{8,64}")
_UNSAFE_PART = re.compile(r'[\x00-\x1f<>:"|?*\\]')


def upload_parts(relative):
    """The segments of an uploaded file's relative path; unsafe paths are refused."""
    parts = str(relative or "").split("/")
    if not parts or any(not part or part in (".", "..") or _UNSAFE_PART.search(part) or len(part) > 255
                        for part in parts):
        raise ValueError(f"Unsafe upload path: {relative!r}")
    return parts


def _now():
    return datetime.now(timezone.utc).isoformat()


class ChatController:
    def __init__(self, agent, *, output, environ, timeout=None, session_factory=ChatSession,
                 preview=None, capture=False):
        self.agent = agent
        self.capture = capture
        self.chat = session_factory(agent, output=output, environ=environ, timeout=timeout,
                                    **({"capture": True} if capture else {}))
        self.lock = threading.RLock()
        self.turns = []
        self.phase = "preparing"
        self.error = None
        self.run = None
        self.ended = threading.Event()
        self._preview = preview
        self._cached = (None, None)
        self._uploads = {}  # upload ID -> [staging directory, bytes received]
        self._staged = []  # what the page lists before the start, in the order of chat.staged
        self._starter = None
        self._start_failed = False

    @property
    def directory(self):
        return self.chat.directory

    def start(self):
        """Start the Agent and wait until it runs; ``launch`` does this in the background."""
        with self.lock:
            self.phase = "starting"
        try:
            directory = self.chat.start()
        except BaseException as exc:
            with self.lock:
                self.phase, self.error, self._start_failed = "stopped", f"{type(exc).__name__}: {exc}", True
            raise
        finally:
            self._release()
        with self.lock:
            # An end requested during the start keeps its own phase.
            if self.phase == "starting":
                self.phase = "ready"
        return directory

    # -- before the Agent starts ---------------------------------------------
    def launch(self):
        """Start the Agent in the background; the page follows the phase."""
        with self.lock:
            if self.phase != "preparing":
                raise RuntimeError(f"The Agent cannot be started while the chat is {self.phase}")
            if self.chat.missing_material():
                raise RuntimeError(f"{self.agent.agent_id} needs workspace files before it starts; add them first")
            self.phase = "starting"
            self._starter = threading.Thread(target=self._launch, name="abb-chat-start", daemon=True)
        self._starter.start()

    def _launch(self):
        try:
            self.start()
        except Exception:  # noqa: BLE001 - start() recorded the failure for the page
            pass

    def use_sample(self):
        """Stage the Agent's declared sample project."""
        with self.lock:
            self._require_preparing()
            return self._listed(self.chat.stage_sample())

    def unstage(self, entry_id):
        """Drop one path staged before the start."""
        with self.lock:
            self._require_preparing()
            entry = next((entry for entry in self._staged if entry["id"] == entry_id), None)
            if entry is None:
                raise ValueError("Nothing is staged under that ID")
            self.chat.unstage(entry["item"])
            self._staged.remove(entry)
        if entry["hold"] is not None:
            shutil.rmtree(entry["hold"], ignore_errors=True)

    def _require_preparing(self):
        if self.phase != "preparing":
            raise RuntimeError(f"Files are staged before the start; the chat is {self.phase}")

    def _listed(self, item, hold=None):
        """Record a staged path for the page; ``hold`` is its host copy to remove later."""
        from agentbench.runtime.docker.copy_in import measure
        files, size = measure(item.source)
        target = item.target or self.chat.prestart_target
        entry = {"id": uuid4().hex[:8], "name": item.source.name, "kind": "folder" if item.source.is_dir() else "file",
                 "files": files, "bytes": size, "label": item.label,
                 "path": target if item.spread else f"{target}/{item.source.name}", "staged": True}
        self._staged.append({**entry, "item": item, "hold": hold})
        return entry

    def _hold(self, folder, directory):
        """Stage one uploaded file or folder; its host copy stays until the Agent has started."""
        try:
            entries = list(folder.iterdir())
            if len(entries) != 1:
                raise ValueError("An upload must hold exactly one file or folder")
            item = self.chat.stage(entries[0], directory) if directory else self.chat.stage(entries[0])
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return self._listed(item, hold=folder)

    def _release(self):
        """Remove the host copies of staged uploads; the container has them or never will."""
        with self.lock:
            holds = [entry["hold"] for entry in self._staged if entry["hold"] is not None]
            for entry in self._staged:
                entry["hold"] = None
        for folder in holds:
            shutil.rmtree(folder, ignore_errors=True)

    def _preparation(self):
        """What the page shows before the start; None once the Agent has been started."""
        if self.phase not in ("preparing", "starting"):
            return None
        chat = self.chat
        return {"target": chat.prestart_target, "needs_material": chat.needs_material,
                "sample": chat.sample.name if chat.sample else None,
                "staged": [{key: value for key, value in entry.items() if key not in ("item", "hold")}
                           for entry in self._staged]}

    # -- turns -------------------------------------------------------------
    def submit(self, value):
        if isinstance(value, str) and not value.strip():
            raise ValueError("A turn needs some input")
        with self.lock:
            if self.phase != "ready":
                raise RuntimeError(f"The chat cannot accept a turn while it is {self.phase}")
            record = {"turn": len(self.turns) + 1, "input": value, "status": "pending", "sent_at": _now()}
            self.turns.append(record)
            self.phase = "busy"
        threading.Thread(target=self._answer, args=(record,), name="abb-chat-turn", daemon=True).start()
        return dict(record)

    def _answer(self, record):
        try:
            result = self.chat.send(record["input"])
        except Exception as exc:  # noqa: BLE001 - the page shows the failure
            with self.lock:
                record.update(status="failed", error=f"{type(exc).__name__}: {exc}", answered_at=_now())
                if self.phase == "busy":
                    self.phase, self.error = "stopped", record["error"]
            return
        with self.lock:
            record.update(status=result.get("status"), answered_at=_now())
            if result.get("status") == "succeeded":
                record["output"] = result.get("output")
            else:
                record["error"] = result.get("error", "unknown error")
            if self.phase == "busy":
                if result.get("session_usable") is False:
                    self.phase, self.error = "stopped", "The Agent session is no longer usable"
                else:
                    self.phase = "ready"

    # -- added files ---------------------------------------------------------
    def upload(self, upload_id, relative, stream, size):
        """Stage one file the page sends; ``commit`` copies the batch into the Agent."""
        from agentbench.runtime.docker.copy_in import MAX_ADD_BYTES
        if not UPLOAD_ID.fullmatch(str(upload_id or "")):
            raise ValueError("Invalid upload ID")
        parts = upload_parts(relative)
        with self.lock:
            if self.phase not in ("preparing", "ready", "busy"):
                raise RuntimeError(f"Files cannot be added while the chat is {self.phase}")
            staged = self._uploads.get(upload_id)
            if staged is None:
                staged = self._uploads[upload_id] = [Path(tempfile.mkdtemp(prefix="abb-chat-upload-")), 0]
            if staged[1] + size > MAX_ADD_BYTES:
                raise ValueError(f"An upload may hold at most {MAX_ADD_BYTES} bytes")
            staged[1] += size
        target = staged[0].joinpath(*parts)
        if target.exists():
            raise ValueError(f"Already uploaded: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        remaining = size
        with target.open("wb") as handle:
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise ValueError("The upload ended early")
                handle.write(chunk)
                remaining -= len(chunk)

    def commit(self, upload_id, directory=None):
        """Copy one staged file or folder into the Agent container and drop the staging copy.

        ``directory`` is a folder of the added-files location to copy into.
        Before the start nothing is copied: the upload is kept for the start.
        """
        with self.lock:
            staged = self._uploads.pop(str(upload_id or ""), None)
            if staged is None:
                raise KeyError(upload_id)
            if self.phase not in ("preparing", "ready", "busy"):
                shutil.rmtree(staged[0], ignore_errors=True)
                raise RuntimeError(f"Files cannot be added while the chat is {self.phase}")
            if self.phase == "preparing":
                # Under the lock, so the start cannot begin between the check and the staging.
                return self._hold(staged[0], directory)
        try:
            entries = list(staged[0].iterdir())
            if len(entries) != 1:
                raise ValueError("An upload must hold exactly one file or folder")
            return self.chat.add_path(entries[0], directory) if directory else self.chat.add_path(entries[0])
        finally:
            shutil.rmtree(staged[0], ignore_errors=True)

    def _drop_uploads(self):
        with self.lock:
            uploads, self._uploads = list(self._uploads.values()), {}
        for directory, _ in uploads:
            shutil.rmtree(directory, ignore_errors=True)

    def raw(self, number):
        """Recorded request, input and result of one turn, as saved."""
        directory = self.chat.directory / "steps" / f"{int(number):04d}"
        found = {}
        for name in ("input", "request", "result"):
            path = directory / f"{name}.json"
            if path.is_file():
                found[name] = json.loads(path.read_text(encoding="utf-8"))
        if not found:
            raise KeyError(number)
        return found

    def files(self, query):
        """One page of the recorded files of a container folder (``root``: workspace or added)."""
        from .replay import ARCHIVES, replay
        root = query.get("root", "workspace")
        root = root[0] if isinstance(root, list) else root
        if root not in ARCHIVES:
            raise ValueError("Unknown folder")
        if self.chat.directory is None:
            return {"available": False, "events": [], "next": None, "warnings": []}
        return replay(self.chat.directory, query, archive=ARCHIVES[root])

    # -- end ---------------------------------------------------------------
    def end(self, *, wait=False):
        """Stop the Agent, save the trajectory and record paths; idempotent."""
        with self.lock:
            if self.phase in ("ending", "ended"):
                thread = None
            else:
                status = ("interrupted" if self.phase == "busy" else "failed" if self._start_failed
                          else "succeeded")
                self.phase = "ending"
                # Not a daemon: the containers must be removed even if the caller exits.
                thread = threading.Thread(target=self._close, args=(status,), name="abb-chat-end")
        if thread is not None:
            thread.start()
        if wait:
            self.ended.wait()

    def _close(self, status):
        if self._starter is not None:
            # A container that is still being created cannot be removed; let the start finish.
            self._starter.join()
        self._drop_uploads()
        self._release()
        error = ("Ended while the Agent was answering" if status == "interrupted"
                 else self.error if status == "failed" else None)
        try:
            run = self.chat.close(status, error)
        except Exception as exc:  # noqa: BLE001
            run = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        if run is None:
            # Nothing was created: the Agent was never started, or its start failed at once.
            run = {"status": "failed", "error": error} if status == "failed" else {"status": "not_started"}
        with self.lock:
            self.run, self.phase = run, "ended"
            self._cached = (None, None)
        self.ended.set()

    def state(self):
        with self.lock:
            run = self.run or {}
            return {"agent_id": self.agent.agent_id, "phase": self.phase, "error": self.error,
                    "run_id": self.chat.directory.name if self.chat.directory else None,
                    "directory": str(self.chat.directory) if self.chat.directory else None,
                    "turns": [dict(turn) for turn in self.turns],
                    "prepare": self._preparation(),
                    "prepared": [dict(item) for item in (self.chat.run or {}).get("prepared") or ()],
                    "attachments": [dict(item) for item in (self.chat.run or {}).get("attachments") or ()],
                    "result": {key: run.get(key) for key in ("status", "error", "atif", "failed_turns")} if run else None,
                    "trajectory_path": self._saved_trajectory() if self.phase == "ended" else None}

    def _saved_trajectory(self):
        path = self.chat.directory / "trajectory.atif.json" if self.chat.directory else None
        return str(path) if path is not None and path.is_file() else None

    # -- trajectory and marks ---------------------------------------------
    def _signature(self):
        directory = self.chat.directory
        files = [path for name in ("steps", "otel") if (directory / name).is_dir()
                 for path in sorted((directory / name).rglob("*")) if path.is_file()]
        files += [path for path in (directory / "logs/network.jsonl", directory / "trajectory.atif.json") if path.is_file()]
        return tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files)

    def trajectory(self):
        """The saved trajectory once the chat ended, else a live preview."""
        if self.chat.directory is None:
            return {"status": "pending", "steps": 0}
        with self.lock:
            ended, run = self.phase == "ended", dict(self.run or self.chat.run or {})
        if self.capture and not ended:
            from agentbench.capture.live import FILENAME
            from .artifact_paths import artifact_file
            try:
                live = artifact_file(self.chat.directory, FILENAME)
                stat = live.stat()
            except FileNotFoundError:
                return {"status": "pending", "steps": 0}
            except (ValueError, OSError) as exc:
                return {"status": "failed", "error": type(exc).__name__}
            signature = (False, stat.st_size, stat.st_mtime_ns, stat.st_ino)
        else:
            signature = (ended, self._signature())
        cached_signature, cached = self._cached
        if cached_signature == signature:
            return cached
        saved = self.chat.directory / "trajectory.atif.json"
        try:
            if ended:
                if not saved.is_file():
                    atif = run.get("atif") or {}
                    payload = {"status": atif.get("status", "unavailable"), "saved": False,
                               "error": atif.get("error") or atif.get("reason")}
                    self._cached = (signature, payload)
                    return payload
                document, status = json.loads(saved.read_text(encoding="utf-8")), (run.get("atif") or {}).get("status")
            elif self.capture:
                document = json.loads(live.read_text(encoding="utf-8"))
                status = "partial"
            else:
                if not any(turn.get("answered_at") for turn in self.turns):
                    return {"status": "pending", "steps": 0}
                preview = self._preview
                if preview is None:
                    from agentbench.trajectory.atif.attempt import preview
                document, validation = preview(self.chat.directory, run={**run, "status": "running"})
                status = validation.get("status")
        except ModuleNotFoundError as exc:
            payload = {"status": "unavailable", "error": f"Harbor is not installed ({exc.name})"}
        except Exception as exc:  # noqa: BLE001 - keep showing the last good preview
            if cached is not None and cached.get("document") is not None:
                return {**cached, "warning": f"{type(exc).__name__}: {exc}"}
            payload = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        else:
            payload = {"status": status, "saved": ended, "document": document}
        self._cached = (signature, payload)
        return payload

    def mark(self, trajectory_id, step_id, reason):
        """Write one mark into the saved trajectory at once."""
        self._require_saved()
        mark, digest = marks.add(self.chat.directory, trajectory_id, step_id, reason)
        self._recorded(digest)
        return mark

    def unmark(self, trajectory_id, step_id, created_at):
        self._require_saved()
        self._recorded(marks.remove(self.chat.directory, trajectory_id, step_id, created_at))

    def _require_saved(self):
        with self.lock:
            saved = (self.phase == "ended" and self.chat.directory is not None
                     and (self.chat.directory / "trajectory.atif.json").is_file())
        if not saved:
            raise RuntimeError("Steps can be marked once the chat has ended and trajectory.atif.json is saved")

    def _recorded(self, digest):
        """Keep run.json's trajectory hash in step with the edited file."""
        with self.lock:
            run = self.run
            if run and isinstance(run.get("atif"), dict):
                run["atif"]["sha256"] = digest
                from .store import atomic_json
                atomic_json(self.chat.directory / "run.json", run)
            self._cached = (None, None)
