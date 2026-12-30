"""Vendor-independent cancellation and finite runtime budgets."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass


class RunCancelled(RuntimeError):
    """The caller requested cooperative cancellation of this run."""


class RuntimeInfrastructureError(RuntimeError):
    """A shared runtime failure requires the Suite to stop dispatching work."""


class DockerCleanupError(RuntimeInfrastructureError):
    """Resources could not be confirmed removed within the cleanup budget."""


class RunControl:
    """A shareable cancellation signal; a new Suite must create a new control."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._forced = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def forced(self) -> bool:
        return self._forced.is_set()

    def cancel(self) -> None:
        self._cancelled.set()

    def force_cancel(self) -> None:
        self._forced.set()
        self.cancel()

    def check(self) -> None:
        if self.cancelled:
            raise RunCancelled("Agent test cancelled")

    def wait(self, seconds: float) -> bool:
        """Wait at most seconds; return True when cancellation was requested."""
        return self._cancelled.wait(seconds)


@dataclass(frozen=True, slots=True)
class Deadline:
    expires_at: float

    @classmethod
    def after(cls, seconds: float) -> "Deadline":
        if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Runtime timeout must be finite and positive")
        return cls(time.monotonic() + seconds)

    def remaining(self) -> float:
        return max(0.0, self.expires_at - time.monotonic())

    def check(self) -> None:
        if not self.remaining():
            raise TimeoutError("Runtime preparation exceeded its time budget")


@dataclass(frozen=True, slots=True)
class RuntimeLimits:
    command_seconds: float = 60
    preparation_seconds: float = 1800
    build_seconds: float = 1800
    startup_seconds: float = 45
    execution_seconds: float = 2400
    cleanup_seconds: float = 45
    # Model calls may still be streaming when the Agent exits (#417); allow
    # their terminal events to reach the trace before validation rejects them.
    trace_drain_seconds: float = 30

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> "RuntimeLimits":
        """Allow operators to budget Docker preparation on busy hosts."""
        overrides = {}
        for name, key in (
            ("command_seconds", "ABB_RUNTIME_COMMAND_TIMEOUT_SEC"),
            ("startup_seconds", "ABB_RUNTIME_STARTUP_TIMEOUT_SEC"),
            ("build_seconds", "ABB_RUNTIME_BUILD_TIMEOUT_SEC"),
            ("preparation_seconds", "ABB_RUNTIME_PREPARATION_TIMEOUT_SEC"),
            ("trace_drain_seconds", "ABB_TRACE_DRAIN_TIMEOUT_SEC"),
        ):
            if key in environ:
                try:
                    value = float(environ[key])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{key} must be finite and positive") from exc
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"{key} must be finite and positive")
                overrides[name] = value
        return cls(**overrides)

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
