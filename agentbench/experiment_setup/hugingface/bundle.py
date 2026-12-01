"""Download a pinned issue package from Hugging Face and keep one verified local copy.

A package is a ZIP addressed by a URL pinned to a full commit plus the ZIP's
SHA-256. The verified ZIP is cached by digest, unpacked once per issue, and the
unpacked copy records the digest it came from in ``MARKER``.
"""

import hashlib
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

# Files every unpacked package holds; the packing script checks the same list.
REQUIRED = ("bundle.json", "resources/registry.toml", "unit/agent.toml")
# Written inside an unpacked package: the SHA-256 of the ZIP it was unpacked from.
MARKER = ".bundle-sha256"
_PINNED = re.compile(r"(/datasets/[\w.-]+/[\w.-]+/resolve/[a-fA-F0-9]{40}/)(.+)")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def check_source(url, digest):
    """Accept only a Hugging Face dataset file pinned to a full commit, with its digest."""
    parts = urlsplit(url) if isinstance(url, str) else None
    if (parts is None or parts.scheme != "https" or parts.netloc != "huggingface.co"
            or parts.query or parts.fragment or not _PINNED.fullmatch(parts.path)):
        raise ValueError("Expected a Hugging Face dataset file URL pinned to a full commit")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("Expected a lowercase SHA-256 digest")


def sibling_url(url, path):
    """The URL of another file in the same repository at the same commit."""
    parts = urlsplit(url)
    names = path.split("/")
    if not path or any(name in ("", ".", "..") for name in names):
        raise ValueError(f"Invalid repository path: {path!r}")
    return urlunsplit(parts._replace(path=_PINNED.fullmatch(parts.path).group(1) + path))


def download(url, destination):
    request = Request(url)
    if token := os.environ.get("HF_TOKEN"):
        # urllib omits unredirected headers when following the signed CDN redirect.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=120) as response:
        shutil.copyfileobj(response, destination, 1024 * 1024)


def sha256(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return sha256(stream)


def cached_file(url, digest, target, *, fetch=download):
    """Return ``target`` holding the file with ``digest``, downloading it when needed."""
    check_source(url, digest)
    target = Path(target)
    if target.is_file() and file_sha256(target) == digest:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        part = Path(stage) / "download"
        with part.open("w+b") as stream:
            fetch(url, stream)
            stream.seek(0)
            if sha256(stream) != digest:
                raise ValueError(f"Downloaded file failed SHA-256 verification: {url}")
        os.replace(part, target)
    return target


def cached_zip(url, digest, cache, *, fetch=download):
    return cached_file(url, digest, Path(cache) / (digest + ".zip"), fetch=fetch)


def unpack(archive, destination):
    """Extract a package ZIP into the new directory ``destination`` and check it is complete."""
    destination = Path(destination)
    destination.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            parts = member.filename.rstrip("/").split("/")
            if any(p in ("", ".", "..") or p.endswith((" ", "."))
                   or re.search(r'[\\:<>|"?*\x00-\x1f]', p)
                   or PureWindowsPath(p).is_reserved() for p in parts):
                raise ValueError(f"Invalid archive path: {member.filename!r}")
            path = destination.joinpath(*parts)
            if member.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, path.open("xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
    missing = [name for name in REQUIRED if not (destination / name).is_file()]
    if missing:
        raise ValueError("Incomplete issue package: missing " + ", ".join(missing))


def local_package(directory, url, digest, cache, *, fetch=download, write=print):
    """Return the unpacked package at ``directory``, downloading it only when it is absent.

    An existing directory is never replaced:

    - its marker equals ``digest``: used as the verified copy;
    - it has no marker: used as a local, unverified package;
    - its marker differs from ``digest``: refused.
    """
    directory = Path(directory)
    if directory.exists():
        marker = directory / MARKER
        if not marker.is_file():
            write(f"Using the local package at {directory}; it was not downloaded and is not verified.")
            return directory
        recorded = marker.read_text(encoding="utf-8").strip()
        if digest and recorded != digest:
            raise ValueError(
                f"{directory} was unpacked from another package ({recorded[:12]}..., expected "
                f"{digest[:12]}...). Delete that directory to download the current package.")
        write(f"Using the verified package at {directory}.")
        return directory
    if not url:
        raise FileNotFoundError(
            f"No local package at {directory}, and the issue's case.json gives no huggingface_url")
    check_source(url, digest)
    cached = Path(cache) / (digest + ".zip")
    if cached.is_file() and file_sha256(cached) == digest:
        write(f"Using the verified download {cached.name}.")
    else:
        write(f"Downloading the issue package: {url}")
    archive = cached_zip(url, digest, cache, fetch=fetch)
    directory.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".unpack-", dir=directory.parent))
    try:
        unpack(archive, stage / "package")
        (stage / "package" / MARKER).write_text(digest + "\n", encoding="utf-8")
        os.replace(stage / "package", directory)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    write(f"Unpacked the verified package to {directory}.")
    return directory
