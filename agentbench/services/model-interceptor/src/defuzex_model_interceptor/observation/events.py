"""Trace serialization; failures are sanitized at the output boundary."""
import json
import os
from ..error import InterceptionFailure

TRACE_PREFIX = "DEFUZEX_TRACE "


def client_capture_enabled():
    return os.environ.get("ABB_CLIENT_CAPTURE") == "1"


def emit(event: str, **data: object) -> None:
    # Log transports may decode fragments separately before reassembling a
    # long line. Escape Unicode only on the capture channel, never on the wire.
    capture = client_capture_enabled()
    print(
        TRACE_PREFIX + json.dumps({"event": event, **data}, ensure_ascii=capture),
        flush=True,
    )


def failure_fields(failure: InterceptionFailure, secrets: tuple[str, ...] = ()) -> dict[str, object]:
    return failure.to_event_fields()
