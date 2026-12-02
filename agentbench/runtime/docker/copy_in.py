"""Copy a host file or folder into a running Agent container.

Chat users add material the Agent should work on (documents, images, code).
Every copy lands in ``/opt/agent/home``, created when an image lacks it, and
belongs to the container's own user, so the Agent may read, change or delete it
like its own files. A name already taken there gets a ``-2``, ``-3``... suffix;
nothing in the container is overwritten.

The archive is built on the host with the container user's UID/GID and sent
with ``docker cp -a -``, which keeps that ownership. Symbolic links inside a
folder are copied as links, never followed, so no other host content is read.
"""
from __future__ import annotations

import os
import re
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

AGENT_ROOT = "/opt/agent"
ADD_DIRECTORY = AGENT_ROOT + "/home"
MAX_ADD_BYTES = 1 << 30
# Generous for a local daemon; large folders get proportionally longer.
COPY_SECONDS = 60
COPY_BYTES_PER_SECOND = 20 * 1024 * 1024
# `docker start --attach` returns before the container reports running.
START_SECONDS = 15


class CopyInError(RuntimeError):
    """The path was not added; the message says why."""


@dataclass(frozen=True, slots=True)
class AddedPath:
    source: str
    container_path: str
    kind: str  # "file" or "folder"
    files: int
    bytes: int

    def as_dict(self):
        return {"source": self.source, "container_path": self.container_path, "kind": self.kind,
                "files": self.files, "bytes": self.bytes}


def measure(source: Path) -> tuple[int, int]:
    """Count regular files and their bytes without following links."""
    if source.is_file():
        return 1, source.stat().st_size
    files = size = 0
    for root, directories, names in os.walk(source, followlinks=False):
        for name in names:
            path = Path(root, name)
            if not path.is_symlink() and path.is_file():
                files += 1
                size += path.stat().st_size
    return files, size


def archive(source: Path, name: str, uid: int, gid: int, target, *, parent: str | None = None) -> None:
    """Write ``source`` as ``name`` into a tar owned by ``uid:gid``.

    With ``parent``, the archive also creates that directory (each level of
    a nested ``a/b``) and puts ``name`` inside it, for a container that does
    not have it yet.
    """
    def owned(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid, info.gid, info.uname, info.gname = uid, gid, "", ""
        # The owner writes; others read. Windows reports every file as world-writable.
        if info.isdir() or info.mode & 0o111:
            info.mode = 0o755
        elif not info.issym():
            info.mode = 0o644
        return info

    with tarfile.open(fileobj=target, mode="w", format=tarfile.PAX_FORMAT) as tar:
        if parent:
            levels = PurePosixPath(parent).parts
            for depth in range(1, len(levels) + 1):
                directory = tarfile.TarInfo("/".join(levels[:depth]))
                directory.type, directory.mtime = tarfile.DIRTYPE, int(time.time())
                tar.addfile(owned(directory))
            name = f"{parent}/{name}"
        tar.add(source, arcname=name, recursive=True, filter=owned)


def _exec(commands, container, *argv, timeout=30):
    return commands.run(["exec", container, *argv], timeout=timeout)


def wait_running(commands, container, *, seconds=START_SECONDS, poll=0.2, clock=time.monotonic):
    """Return once the container runs; a container that never does is an error."""
    deadline = clock() + seconds
    while True:
        result = commands.run(["container", "inspect", "--format", "{{.State.Running}}", container], timeout=30)
        if result.returncode == 0 and (result.stdout or "").strip() == "true":
            return
        if clock() >= deadline:
            raise CopyInError("The Agent container is not running")
        time.sleep(poll)


def _number(commands, container, flag):
    result = _exec(commands, container, "id", flag)
    text = (result.stdout or "").strip()
    if result.returncode != 0 or not text.isdigit():
        raise CopyInError(f"Could not read the container user ({(result.stderr or '').strip() or 'no output'})")
    return int(text)


def _has_directory(commands, container, path):
    """Whether ``path`` is a directory in the container; another kind of entry is an error."""
    if _exec(commands, container, "test", "-d", path).returncode == 0:
        return True
    if _exec(commands, container, "test", "-e", path).returncode == 0:
        raise CopyInError(f"{path} exists in the container but is not a folder")
    return False


def free_name(commands, container, name, parent=ADD_DIRECTORY):
    """``name``, or the first ``name-N`` not yet present under ``parent``."""
    stem, suffix = (name, "") if name.startswith(".") else os.path.splitext(name)
    for index in range(1, 101):
        candidate = name if index == 1 else f"{stem}-{index}{suffix}"
        result = _exec(commands, container, "test", "-e", str(PurePosixPath(parent, candidate)))
        if result.returncode == 1:
            return candidate
        if result.returncode != 0:
            raise CopyInError(f"Could not check {parent} in the container ({(result.stderr or '').strip()})")
    raise CopyInError(f"No free name for {name} under {parent} after 100 attempts")


def copy_into(commands, container, source, *, parent=ADD_DIRECTORY, directory=None,
              limit=MAX_ADD_BYTES) -> AddedPath:
    """Copy one host file or folder into ``parent`` of a running container.

    ``directory`` names a folder of ``parent`` to copy into instead, for an
    Agent whose workflow reads one kind of material from a fixed place. Missing folders below the Agent root are
    created, owned by the container user.
    """
    if directory:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(directory)):
            raise CopyInError(f"Not a plain folder name: {directory!r}")
        parent = str(PurePosixPath(parent, directory))
    source = Path(source)
    if not source.is_absolute():
        raise CopyInError(f"Give an absolute path: {source}")
    if not source.exists():
        raise CopyInError(f"No such file or folder: {source}")
    source = source.resolve()
    if not (source.is_file() or source.is_dir()):
        raise CopyInError(f"Only files and folders can be added: {source}")
    files, size = measure(source)
    if size > limit:
        raise CopyInError(f"{source} holds {size} bytes; the limit is {limit} bytes")
    wait_running(commands, container)
    uid, gid = _number(commands, container, "-u"), _number(commands, container, "-g")
    name = free_name(commands, container, source.name or "added", parent)
    # The deepest folder that already exists receives the archive; the archive
    # itself creates the missing levels below it.
    target, missing = PurePosixPath(parent), []
    # The Agent root is every Agent's working directory, so it is not probed.
    while str(target) not in (AGENT_ROOT, "/") and not _has_directory(commands, container, str(target)):
        missing.insert(0, target.name)
        target = target.parent
    with tempfile.TemporaryFile() as tar:
        archive(source, name, uid, gid, tar, parent="/".join(missing) or None)
        tar.seek(0)
        result = commands.run(["cp", "-a", "-", f"{container}:{target}"], stdin=tar,
                              timeout=COPY_SECONDS + size / COPY_BYTES_PER_SECOND)
    if result.returncode != 0:
        raise CopyInError(f"docker cp failed: {(result.stderr or '').strip() or result.returncode}")
    return AddedPath(str(source), str(PurePosixPath(parent, name)), "file" if source.is_file() else "folder",
                     files, size)
