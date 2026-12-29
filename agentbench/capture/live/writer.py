"""One writer per capture chat. Network events are already durable before submit()."""
from __future__ import annotations

import queue
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from agentbench.observe.store import atomic_json, json_value
from agentbench.trajectory.atif import generate_trajectory
from agentbench.trajectory.atif.capture import attach_interventions
from agentbench.trajectory.atif.tool_sets import check_tool_sets

from . import FILENAME
from .store import CALL_ID, capture_error
from .tail import EvidenceTail

# Applies to opportunistic viewer updates only. Gateway checkpoints bypass it.
_IDLE_REFRESH_SECONDS = 0.5


@dataclass
class _TurnEnd:
    number: int
    ready: threading.Event = field(default_factory=threading.Event)


class LiveWriter:
    """Publish ATIF snapshots off the Docker log thread and acknowledge by call ID."""

    def __init__(self, directory, run_id, agent_id, environ):
        self.root = Path(directory)
        self._gate = None
        self._ready = False
        self.replay = None
        self._agent_id = agent_id
        self._run_id = run_id
        self._queue = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._consume, name=f"{run_id}-atif", daemon=True)
        self._tail = EvidenceTail(directory)
        self._errors = Counter()
        self._diagnostics = []
        self._pending = {}
        self._awaiting_delivery = set()
        self._delivered = set()
        self._gate_counts = Counter()
        self._revision = 0
        self._steps = 0
        self._unresolved = 0
        self._issues = Counter()
        self._closed = False
        self.line_calls = {}
        self.interventions = {}
        self._unlinked = []
        try:
            from agentbench.trajectory.atif import TraceBuffer
            self._trace = TraceBuffer(run_id, agent_id, require_client=True)
            self._tail.metadata(self._trace, self._failure)
        except Exception as exc:
            self._trace = None
            self._failure(exc, "initialize", "run.json")
        self._thread.start()

    def set_capture_directory(self, directory):
        self._gate = Path(directory)

    def submit(self, row, line=None):
        if not self._closed:
            self._queue.put((row, line))

    def turn(self, number, value):
        self.submit({"event": "host_turn", "data": {"number": number,
                     "value": json_value(value)}})

    def turn_end(self, number, *, timeout=15.0):
        """Flush the completed turn before accepting another interactive input."""
        if self._closed:
            return
        end = _TurnEnd(number)
        self._queue.put(end)
        if not end.ready.wait(timeout):
            # Capture must not change a successful Agent outcome.
            self._gap("turn_snapshot_timeout")

    def record_intervention(self, call_id, **evidence):
        """Explicit host input only. No inference from differences in wire payloads."""
        from agentbench.trajectory.atif.capture import annotate_intervention, intervention_time
        if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
            raise ValueError("Invalid intervention call ID")
        if self._closed:
            raise RuntimeError("Cannot record an intervention after capture has closed")
        evidence.setdefault("timestamp", intervention_time())
        annotate_intervention({"source": "agent", "message": ""}, **evidence)
        self.submit({"event": "host_intervention", "data": {
            "call_id": call_id, "record": json_value(evidence)}})

    def _gap(self, reason):
        self._errors[reason] += 1

    def _failure(self, exc, stage, path):
        diagnostic = capture_error(exc, stage, path)
        if diagnostic not in self._diagnostics:
            self._diagnostics.append(diagnostic)
            self._gap(diagnostic["error_type"])

    def _publish(self):
        from harbor.models.trajectories import Trajectory
        from agentbench.trajectory.atif.export import save_json
        from agentbench.trajectory.atif.media import externalize_media
        document = generate_trajectory(self._trace)
        if document is None:
            return False
        abb = document.setdefault("extra", {}).setdefault("abb", {})
        abb["live"] = {"revision": self._revision + 1, "final": False}
        if self._pending:
            # Rejected or interrupted drafts must never be execution steps.
            abb["pending_candidates"] = list(self._pending.values())
        self._unlinked = attach_interventions(document, self.interventions, self.line_calls)
        externalize_media(document, self.root, secrets=())
        check_tool_sets(document)
        Trajectory.model_validate(document)
        try:
            save_json(self.root / FILENAME, document)
        except OSError as exc:
            self._failure(exc, "write_snapshot", FILENAME)
            return False
        self._revision += 1
        self._steps = len(document["steps"])
        self._unresolved = len(abb.get("pending_requests", []))
        self._issues = Counter(i["code"] for i in abb.get("issues", []))
        if abb.get("unassigned_records"):
            self._issues["unassigned_records"] = len(abb["unassigned_records"])
        return True

    def _poll(self, final=False):
        if self._trace is None:
            return False
        return self._tail.poll(self._trace, self._failure, final=final)

    def _receive(self, row, line):
        name, data = row["event"], row["data"]
        cid = data.get("call_id")
        if (row.get("run_id") not in (None, self._run_id) or data.get("run_id") not in (None, self._run_id)
                or data.get("agent_id") not in (None, self._agent_id)):
            raise ValueError("Mismatched capture identity")
        if name == "capture_gate_ready":
            self._ready = True
            return False
        if name == "capture_timeout":
            self._gap("gate_" + str(data.get("reason", "timeout")))
            return False
        if self._trace is None:
            return False
        if name == "host_turn":
            if self.replay is not None:
                self.replay.turn = data["number"]
            self._tail.turn(data["number"])
            self._trace.turn(data["number"], data["value"])
        elif name == "host_intervention":
            self.interventions.setdefault(cid, []).append(data["record"])
        elif name == "client_response_candidate":
            # A preview of the exact client-side reply. Keep it out of steps.
            if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
                raise ValueError("Invalid candidate call ID")
            candidate = data.get("client_payload")
            self._pending[cid] = {"call_id": cid, "status": data.get("status"),
                                  "payload": candidate if candidate is not None else data.get("body")}
        elif name == "client_response":
            if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
                raise ValueError("Invalid client call ID")
            self._pending.pop(cid, None)
            self._awaiting_delivery.discard(cid)
            self._delivered.add(cid)
            if self.replay is not None:
                self.replay.delivered(data)
            if not data.get("complete") or data.get("gap"):
                self._gap("client_response_" + str(data.get("gap") or "incomplete"))
            self._trace.event(row, file=f"logs/client_responses/{cid}.json", line=None)
        else:
            if line is not None and cid and name in ("llm_request", "llm_response"):
                self.line_calls[line] = cid
            # Preserve source order. The shared reader requires delivery before
            # exposing any successful wire reply in an execution step.
            self._trace.event(row, file="logs/network.jsonl", line=line)
            status = data.get("status")
            if name == "llm_response" and cid not in self._delivered and (status is None or 200 <= status < 300):
                self._awaiting_delivery.add(cid)
                return False
            if name in ("llm_error", "observation_error"):
                self._pending.pop(cid, None)
                self._awaiting_delivery.discard(cid)
            return name in ("llm_request", "llm_response", "llm_error", "observation_error")
        return True

    def _ack(self, cid, phase, published):
        if self._gate is None:
            return
        if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
            self._gap("invalid_gate_id")
            return
        suffix = "ready" if published else "failed"
        try:
            atomic_json(self._gate / f"{cid}.{phase}.{suffix}", {"revision": self._revision})
            self._gate_counts[f"{phase}_{suffix}"] += 1
            if not published:
                self._gap("unpublished_" + phase)
        except OSError as exc:
            self._failure(exc, "write_ack", f"capture/{phase}.{suffix}")
            self._gap("ack_failed")

    def _consume(self):
        dirty = False
        refresh_at = monotonic() + _IDLE_REFRESH_SECONDS
        while True:
            try:
                item = self._queue.get(timeout=max(0, refresh_at - monotonic()))
            except queue.Empty:
                item = ()
            phase = None
            published = False
            stage, path = "receive", "logs/network.jsonl"
            try:
                if isinstance(item, _TurnEnd):
                    self._tail.turn_end(item.number)
                    dirty = True
                elif item:
                    row, line = item
                    phase = {"llm_request": "request", "client_response_candidate": "response"}.get(row["event"])
                    if row["event"] == "client_response":
                        path = "logs/client_responses"
                    dirty = self._receive(row, line) or dirty
                    # Drain ordinary events in FIFO order. Stop at each gate,
                    # even when the corresponding release is already queued.
                    if not phase:
                        continue
                stage, path = "poll", "steps"
                changed = self._poll(final=item is None)
                # Startup telemetry can be extensive. Until a reply has been
                # delivered there is no model step for a native receipt to
                # update. Retain those rows for the next forced checkpoint.
                dirty = dirty or (changed and bool(self._delivered))
                if item == () and not self._queue.empty():
                    # A checkpoint could have arrived during file I/O.
                    continue
                if self._trace is not None and (dirty or item is None):
                    stage, path = "generate_snapshot", FILENAME
                    published = self._publish()
                    dirty = False
                    if self.replay is not None and phase == "request" and published:
                        published = False
                        cid = row["data"]["call_id"]
                        if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
                            raise ValueError("Invalid replay call ID")
                        reply, revisions = self.replay.select(row["data"], self.root)
                        if reply is None:
                            # The gate rejects this request locally. Keep serving its siblings.
                            continue
                        if revisions:
                            self.interventions[cid] = json_value(revisions)
                        atomic_json(self._gate / f"{cid}.reply.json", reply)
                        published = True
            except Exception as exc:  # preserve the last valid snapshot and keep draining
                if self.replay is not None and not self.replay.failure:
                    self.replay.failure = f"Replay failed during {stage}: {type(exc).__name__}"
                self._failure(exc, stage, path)
            finally:
                if phase:
                    self._ack(row["data"].get("call_id"), phase, published)
                if isinstance(item, _TurnEnd):
                    item.ready.set()
                if not item or phase or isinstance(item, _TurnEnd):
                    # Start the next interval after publication. Slow exports
                    # must not cause catch-up scans for every queued token.
                    refresh_at = monotonic() + _IDLE_REFRESH_SECONDS
            if item is None:
                break

    def close(self):
        if not self._closed:
            self._closed = True
            self._queue.put(None)
            self._thread.join()
            if self._awaiting_delivery or self._pending:
                self._gap("missing_delivery")
            if self._gate is not None and not self._ready:
                self._gap("missing_gate_handshake")
            if self._unlinked or (self.interventions and not self._revision):
                self._gap("unlinked_intervention")
            from agentbench.trajectory.atif.contracts import evidence_gaps
            for code, count in evidence_gaps(self._issues, unresolved=self._unresolved).items():
                self._errors[code] = count
        return {"status": "partial" if self._errors else "complete" if self._revision else "empty",
                "steps": self._steps, "path": FILENAME if self._revision else None,
                "snapshots": self._revision, "gaps": dict(self._errors),
                **({"errors": self._diagnostics} if self._diagnostics else {}),
                "gate": dict(self._gate_counts), "issues": dict(self._issues)}
