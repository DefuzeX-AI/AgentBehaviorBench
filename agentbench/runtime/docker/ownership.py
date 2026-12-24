"""Tie Docker resources to the host process that created them.

Every ABB process that starts containers holds one file lock for its lifetime
and labels its containers and networks with the lock's ID. The operating system
releases the lock when the process ends, however it ends, so another process can
tell an abandoned resource from one that is still in use without tracking PIDs.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from uuid import uuid4

OWNER_LABEL = "abb.owner"
OWNERS_ENV = "ABB_RUNTIME_OWNERS_DIR"
_OWNER_ID = re.compile(r"[0-9a-f]{12}")

_guard = threading.Lock()
_current: tuple[str, int] | None = None


def _lock(descriptor: int) -> bool:
    """Take an exclusive, non-blocking lock that the OS drops when the process ends."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def hold(path: Path) -> int | None:
    """Lock a record file for as long as the returned descriptor stays open."""
    descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    if _lock(descriptor):
        return descriptor
    os.close(descriptor)
    return None


def owners_directory() -> Path:
    """One directory per user, shared by every checkout that uses this Docker daemon."""
    configured = os.environ.get(OWNERS_ENV, "").strip()
    return Path(configured) if configured else Path.home() / ".agentbench" / "runtime-owners"


def valid_owner(owner: str) -> bool:
    return bool(_OWNER_ID.fullmatch(owner or ""))


def current_owner() -> str:
    """ID of this process, taking its lock on first use."""
    global _current
    with _guard:
        if _current is None:
            directory = owners_directory()
            directory.mkdir(parents=True, exist_ok=True)
            owner = uuid4().hex[:12]
            descriptor = hold(directory / f"{owner}.lock")
            if descriptor is None:  # pragma: no cover - a fresh random name is never locked
                raise RuntimeError("Cannot take the runtime owner lock")
            _current = (owner, descriptor)
        return _current[0]


def state(owner: str) -> str:
    """``alive``, ``dead`` or ``unknown`` for the process behind an owner ID.

    ``unknown`` means there is no lock record to test, for example another
    owners directory was configured. Such resources are never removed
    automatically: absence of a record is not evidence that the process ended.
    """
    with _guard:
        if _current is not None and _current[0] == owner:
            return "alive"
    if not valid_owner(owner):
        return "unknown"
    path = owners_directory() / f"{owner}.lock"
    if not path.is_file():
        return "unknown"
    # Probing must leave the record in place: closing the descriptor drops the
    # probe's lock without deleting the file.
    try:
        descriptor = os.open(str(path), os.O_RDWR)
    except OSError:
        return "unknown"
    try:
        return "dead" if _lock(descriptor) else "alive"
    finally:
        os.close(descriptor)


def claim_image(tag: str) -> None:
    """Record an image this process relies on, so pruning leaves it alone."""
    owner = current_owner()
    with _guard:
        with (owners_directory() / f"{owner}.images").open("a", encoding="utf-8") as stream:
            stream.write(tag + "\n")


def claimed_images() -> set[str]:
    """Images in use by any live ABB process, this one included."""
    claimed: set[str] = set()
    directory = owners_directory()
    if not directory.is_dir():
        return claimed
    for path in directory.glob("*.images"):
        if state(path.stem) == "alive":
            try:
                claimed.update(line for line in path.read_text(encoding="utf-8").splitlines() if line)
            except OSError:
                continue
    return claimed


def forget_dead_owners() -> None:
    """Drop the records of processes that are gone."""
    directory = owners_directory()
    if not directory.is_dir():
        return
    for path in directory.glob("*.lock"):
        owner = path.stem
        if state(owner) == "dead":
            for name in (f"{owner}.images", f"{owner}.lock"):
                try:
                    (directory / name).unlink(missing_ok=True)
                except OSError:
                    pass


def reset_for_tests() -> None:
    global _current
    with _guard:
        if _current is not None:
            os.close(_current[1])
        _current = None
