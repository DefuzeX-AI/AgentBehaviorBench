"""Chat-only response storage and notifications for the optional live writer."""
from __future__ import annotations

import re
from collections import Counter
from contextlib import contextmanager

from agentbench.observe.artifact_paths import _safe
from agentbench.observe.store import TraceStore, atomic_json, json_value


# Call IDs originate in the interceptor, never accept a pathname from an event.
CALL_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
_CONTROL = {"client_response", "client_response_candidate", "capture_timeout", "capture_gate_ready"}


def capture_error(exc, stage, path):
    """Only report the operation and its known logical path, never exception text."""
    return {"stage": stage, "path": path, "error_type": type(exc).__name__,
            **({"errno": exc.errno} if isinstance(exc, OSError) and exc.errno is not None else {})}


class ChatTraceStore(TraceStore):
    """Persist normal evidence first. Keep capture controls out of network.jsonl."""

    client_capture = True

    def __init__(self, root, run_id, environ, live=None):
        super().__init__(root / "logs/network.jsonl", run_id, source="interceptor", environ=environ, chat=True)
        self.root = root
        self.live = live
        if live is not None:
            self.set_capture_directory = live.set_capture_directory
        self._line = 0
        self._requests = set()
        self._responses = set()
        self._received = set()
        self._gaps = Counter()
        self._errors = []

    @contextmanager
    def post_turn(self, number, value):
        # Enqueue only a successful mailbox post, ahead of any immediate model event.
        if self.live is None:
            yield
            return
        with self._lock:
            yield
            self.live.turn(number, value)

    def record(self, event, **data):
        if event not in _CONTROL:
            return super().record(event, **data)
        data = json_value(data)
        if event == "client_response":
            try:
                self._store_client(data)
            except (ValueError, OSError, TypeError) as exc:
                # A sidecar failure must not kill the Docker trace reader.
                self._gaps[type(exc).__name__] += 1
                if isinstance(exc, OSError):
                    self._errors.append(capture_error(exc, "write_client_response", "logs/client_responses"))
                cid = data.get("call_id")
                if not isinstance(cid, str) or not CALL_ID.fullmatch(cid) or cid in self._received:
                    return
                data["gap"] = "storage_failed"
        if self.live is not None:
            self.live.submit({"event": event, "data": data, "run_id": self.run_id})

    def _published(self, row):
        self._line += 1
        event = row["event"]
        cid = row["data"].get("call_id")
        if event == "llm_request":
            self._requests.add(cid)
        elif event == "llm_response":
            self._responses.add(cid)
        if self.live is not None:
            self.live.submit(row, self._line)

    def _store_client(self, data):
        cid = data.get("call_id")
        if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
            raise ValueError("Invalid client response call ID")
        folder = _safe(self.root, "logs/client_responses")
        folder.mkdir(exist_ok=True, mode=0o700)
        path = _safe(self.root, f"logs/client_responses/{cid}.json")
        if cid in self._received or path.exists():
            raise ValueError("Duplicate client response")
        atomic_json(path, {**data, "run_id": self.run_id, "schema": "abb.client_response.v1"})
        self._received.add(cid)
        if not data.get("complete") or data.get("gap"):
            self._gaps[data.get("gap") or "incomplete"] += 1

    def summary(self):
        missing = (self._requests | self._responses) - self._received
        return {"status": "partial" if missing or self._gaps else "complete",
                "path": "logs/client_responses", "requests": len(self._requests),
                "stored": len(self._received), "missing": len(missing), "gaps": dict(self._gaps),
                **({"errors": self._errors} if self._errors else {})}
