"""Remove containers, networks and secret directories whose owner process is gone.

A run removes its own resources when it ends. This module covers the runs that
could not: a closed terminal, a killed process, a Docker daemon that was down
during cleanup. Resources of a live owner are never touched. Resources created
before ownership labels existed are removed only on explicit request.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import ownership

SECRET_PREFIX = "defuzex-model-interceptor-"
# Only names this runtime generates are ever removed, whatever their labels say.
_NAME = re.compile(r"defuzex-[0-9a-f]{32}-(agent|interceptor|egress-observer|egress|mounts|offline-runner)")
_SECRET = re.compile(re.escape(SECRET_PREFIX) + r"([0-9a-f]{12})-")
_LISTINGS = (
    ("container", ["ps", "--all", "--filter", "label=abb.role", "--format",
                   '{{.Names}}\t{{.Label "abb.owner"}}\t{{.Label "abb.role"}}\t{{.State}}']),
    ("network", ["network", "ls", "--filter", "label=abb.role", "--format",
                 '{{.Name}}\t{{.Label "abb.owner"}}\t{{.Label "abb.role"}}\t-']),
)

_once = threading.Lock()
_swept = False


@dataclass(frozen=True, slots=True)
class Orphan:
    kind: str
    name: str
    owner: str
    role: str
    state: str


@dataclass(slots=True)
class ReapReport:
    removed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def scan(commands, *, include_unowned: bool = False, timeout: float = 20) -> list[Orphan]:
    """List abandoned ABB resources, containers before networks."""
    found: list[Orphan] = []
    states: dict[str, str] = {}
    for kind, arguments in _LISTINGS:
        listed = commands.run(arguments, cleanup=True, timeout=timeout)
        if listed.returncode != 0:
            raise RuntimeError(f"Cannot list Docker {kind}s: {(listed.stderr or listed.stdout).strip()}")
        for line in listed.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 4 or not _NAME.fullmatch(fields[0]):
                continue
            name, owner, role, state = fields
            if owner not in states:
                states[owner] = ownership.state(owner)
            # Without a testable owner record the resource is only removed on request.
            if states[owner] == "dead" or (states[owner] == "unknown" and include_unowned):
                found.append(Orphan(kind, name, owner, role, state))
    return found


def secret_directories(*, include_unowned: bool = False) -> list[Path]:
    """Interceptor configuration directories left in the temporary directory."""
    found = []
    for path in Path(tempfile.gettempdir()).glob(SECRET_PREFIX + "*"):
        if not path.is_dir() or path.is_symlink():
            continue
        match = _SECRET.match(path.name)
        owner_state = ownership.state(match[1]) if match is not None else "unknown"
        if owner_state == "dead" or (owner_state == "unknown" and include_unowned):
            found.append(path)
    return found


def remove(commands, orphans, *, timeout: float = 30) -> ReapReport:
    report = ReapReport()
    for orphan in sorted(orphans, key=lambda item: item.kind != "container"):
        arguments = [orphan.kind, "rm", *(["--force"] if orphan.kind == "container" else []), orphan.name]
        if orphan.kind == "container" and orphan.name.endswith("-offline-runner"):
            arguments.insert(-1, "--volumes")
        try:
            removed = commands.run(arguments, cleanup=True, timeout=timeout)
            done = removed.returncode == 0
        except Exception:  # noqa: BLE001 - reported, never raised
            done = False
        (report.removed if done else report.failed).append(orphan.name)
    return report


def reap(commands, *, include_unowned: bool = False) -> ReapReport:
    """Remove everything abandoned; live owners keep their resources."""
    report = remove(commands, scan(commands, include_unowned=include_unowned))
    for path in secret_directories(include_unowned=include_unowned):
        shutil.rmtree(path, ignore_errors=True)
        (report.failed if path.exists() else report.removed).append(str(path))
    if not report.failed:
        ownership.forget_dead_owners()
    return report


def reap_once(commands) -> ReapReport | None:
    """Best-effort sweep, once per process, before the first container starts."""
    global _swept
    with _once:
        if _swept:
            return None
        _swept = True
    try:
        return reap(commands)
    except Exception:  # noqa: BLE001 - a failed sweep must never block a run
        return None


def reset_for_tests() -> None:
    global _swept
    with _once:
        _swept = False
