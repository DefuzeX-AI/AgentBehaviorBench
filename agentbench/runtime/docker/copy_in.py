"""Copy a host file or folder into an Agent container.

Chat users add material the Agent should work on (documents, images, code).
Files staged before the Agent starts are placed in its declared workspace (or
``/opt/agent/home``) once the container is created; see ``place_before_start``.
Every later copy lands in ``/opt/agent/home``, created when an image lacks it, and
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
# One `docker cp container:path -` read before the Agent starts.
READ_SECONDS = 120
# Docker's answers for a path that is not in the container (current and older wording).
_NOT_FOUND = ("could not find the file", "no such container:path")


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
    with tarfile.open(fileobj=target, mode="w", format=tarfile.PAX_FORMAT) as tar:
        owned = _add_parents(tar, parent, uid, gid)
        tar.add(source, arcname=f"{parent}/{name}" if parent else name, recursive=True, filter=owned)


def _owned_by(uid: int, gid: int):
    """A tar filter giving every entry to ``uid:gid``."""
    def owned(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid, info.gid, info.uname, info.gname = uid, gid, "", ""
        # The owner writes; others read. Windows reports every file as world-writable.
        if info.isdir() or info.mode & 0o111:
            info.mode = 0o755
        elif not info.issym():
            info.mode = 0o644
        return info
    return owned


def _add_parents(tar, parent, uid, gid):
    """Add each level of ``parent`` as an owned folder; return the ownership filter."""
    owned = _owned_by(uid, gid)
    if parent:
        levels = PurePosixPath(parent).parts
        for depth in range(1, len(levels) + 1):
            directory = tarfile.TarInfo("/".join(levels[:depth]))
            directory.type, directory.mtime = tarfile.DIRTYPE, int(time.time())
            tar.addfile(owned(directory))
    return owned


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


# -- Before the Agent starts -------------------------------------------------
# Chat can stage files that the Agent must find at launch (for example the
# project a code reviewer opens). They are copied once the container exists and
# before it starts, so `docker exec` is unavailable: the container user comes
# from its configuration and /etc/passwd, and the target folder is read with
# `docker cp ... -`, which works on a created container.

@dataclass(frozen=True, slots=True)
class StagedPath:
    """A host file or folder waiting for the Agent container.

    With ``spread`` the entries of a folder are placed directly in the target
    folder instead of under the folder's own name (a sample project that is
    the workspace itself). ``target`` names the container folder for this
    path when it is not the session's own target.
    """
    source: Path
    spread: bool = False
    label: str | None = None
    target: str | None = None


def staged(source, *, spread=False, label=None, directory=None, limit=MAX_ADD_BYTES) -> StagedPath:
    """Validate a host path for a later copy; nothing is copied yet.

    ``directory`` names a folder of the added-files location to copy into,
    as it does for ``copy_into``.
    """
    target = None
    if directory:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(directory)):
            raise CopyInError(f"Not a plain folder name: {directory!r}")
        target = str(PurePosixPath(ADD_DIRECTORY, directory))
    source = Path(source)
    if not source.is_absolute():
        raise CopyInError(f"Give an absolute path: {source}")
    if not source.exists():
        raise CopyInError(f"No such file or folder: {source}")
    source = source.resolve()
    if not (source.is_file() or source.is_dir()):
        raise CopyInError(f"Only files and folders can be added: {source}")
    if spread and not source.is_dir():
        raise CopyInError(f"Only a folder can be spread into the target: {source}")
    if measure(source)[1] > limit:
        raise CopyInError(f"{source} holds more than {limit} bytes")
    return StagedPath(source, spread, label, target)


def _read_out(commands, container, path, *, first_only=False, contents=False, timeout=READ_SECONDS):
    """Members of ``docker cp container:path -`` as (TarInfo, content); None when the path does not exist.

    With ``first_only`` only the entry for ``path`` itself is read. File
    contents are read only with ``contents``; a listing needs the names alone.
    Only Docker's own "not found" answer means the path is missing: any other
    failure, an incomplete archive or a read longer than ``timeout`` is an
    error, so a failed read is never mistaken for a free name.
    """
    import subprocess
    import threading
    with tempfile.TemporaryFile() as errors:
        process = commands.start(["cp", f"{container}:{path}", "-"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=errors)
        timed_out = threading.Event()

        def stop():
            timed_out.set()
            process.kill()

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        members, incomplete, stopped_early = [], False, False
        try:
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|") as tar:
                    for member in tar:
                        content = tar.extractfile(member).read() if contents and member.isfile() else None
                        members.append((member, content))
                        if first_only:
                            stopped_early = True
                            break
            except (tarfile.TarError, OSError, EOFError):
                incomplete = True
            if stopped_early and process.poll() is None:
                process.kill()
            process.stdout.close()
            # The timer ends a client that never exits.
            code = process.wait()
        except BaseException:
            process.kill()
            raise
        finally:
            timer.cancel()
        if timed_out.is_set():
            raise CopyInError(f"Reading {path} from the container took longer than {timeout:g} s")
        if stopped_early:
            return members
        errors.seek(0)
        detail = errors.read().decode("utf-8", "replace").strip()
    if code != 0:
        if any(marker in detail.lower() for marker in _NOT_FOUND):
            return None
        raise CopyInError(f"Could not read {path} from the container ({detail or code})")
    if incomplete or not members:
        raise CopyInError(f"Could not read {path} from the container (incomplete archive)")
    return members


def created_user(commands, container) -> tuple[int, int]:
    """UID and GID the created container will run as."""
    result = commands.run(["container", "inspect", "--format", "{{.Config.User}}", container], timeout=30)
    if result.returncode != 0:
        raise CopyInError(f"Could not inspect the container ({(result.stderr or '').strip()})")
    user, _, group = (result.stdout or "").strip().partition(":")
    if not user:
        return 0, 0
    if user.isdigit() and (not group or group.isdigit()):
        return int(user), int(group or user)
    members = _read_out(commands, container, "/etc/passwd", contents=True) or []
    text = next((content for member, content in members if content is not None), b"").decode("utf-8", "replace")
    for line in text.splitlines():
        fields = line.split(":")
        if len(fields) >= 4 and user in (fields[0], fields[2]):
            if group and not group.isdigit():
                raise CopyInError(f"Named container groups are not supported: {group}")
            return int(fields[2]), int(group or fields[3])
    raise CopyInError(f"The container user {user} is not in /etc/passwd")


def place_before_start(commands, container, items, target, *, limit=MAX_ADD_BYTES) -> list[AddedPath]:
    """Copy staged paths into folder ``target`` of a created, not yet started container.

    Names already present are never overwritten: a staged file or folder gets
    a ``-2``... suffix, and a spread entry that is already present is an error.
    Missing folders of ``target`` are created, owned by the container user.
    """
    items = list(items)
    if not items:
        return []
    if sum(measure(item.source)[1] for item in items) > limit:
        raise CopyInError(f"The staged files hold more than {limit} bytes")
    uid, gid = created_user(commands, container)
    target = PurePosixPath(target)
    existing, missing = target, []
    while True:
        probe = _read_out(commands, container, str(existing), first_only=True)
        if probe is not None:
            if not probe[0][0].isdir():
                raise CopyInError(f"{existing} exists in the container but is not a folder")
            break
        if str(existing.parent) in ("/", str(existing)):
            raise CopyInError(f"No folder of {target} exists in the container")
        missing.insert(0, existing.name)
        existing = existing.parent
    taken = set()
    if not missing:
        prefix = target.name + "/"
        taken = {m.name[len(prefix):].split("/", 1)[0] for m, _ in (_read_out(commands, container, str(target)) or [])
                 if m.name.startswith(prefix)}
    entries = []  # (host path, name in target)
    for item in items:
        if item.spread:
            for child in sorted(item.source.iterdir()):
                if child.name in taken:
                    raise CopyInError(f"{PurePosixPath(target, child.name)} already exists in the container")
                taken.add(child.name)
                entries.append((child, child.name))
            continue
        name = item.source.name or "added"
        stem, suffix = (name, "") if name.startswith(".") else os.path.splitext(name)
        for index in range(1, 101):
            candidate = name if index == 1 else f"{stem}-{index}{suffix}"
            if candidate not in taken:
                break
        else:
            raise CopyInError(f"No free name for {name} under {target} after 100 attempts")
        taken.add(candidate)
        entries.append((item.source, candidate))
    parent = "/".join(missing) or None
    size = sum(measure(source)[1] for source, _ in entries)
    with tempfile.TemporaryFile() as tar_file:
        with tarfile.open(fileobj=tar_file, mode="w", format=tarfile.PAX_FORMAT) as tar:
            owned = _add_parents(tar, parent, uid, gid)
            for source, name in entries:
                tar.add(source, arcname=f"{parent}/{name}" if parent else name, recursive=True, filter=owned)
        tar_file.seek(0)
        result = commands.run(["cp", "-a", "-", f"{container}:{existing}"], stdin=tar_file,
                              timeout=COPY_SECONDS + size / COPY_BYTES_PER_SECOND)
    if result.returncode != 0:
        raise CopyInError(f"docker cp failed: {(result.stderr or '').strip() or result.returncode}")
    added = []
    for item in items:
        if item.spread:
            files, total = measure(item.source)
            added.append(AddedPath(str(item.source), str(target), "folder", files, total))
        else:
            name = next(name for source, name in entries if source == item.source)
            files, total = measure(item.source)
            added.append(AddedPath(str(item.source), str(PurePosixPath(target, name)),
                                   "file" if item.source.is_file() else "folder", files, total))
    return added
