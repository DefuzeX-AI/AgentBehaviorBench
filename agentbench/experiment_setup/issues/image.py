"""Make the frozen image a package builds on available to the local Docker daemon.

A package's ``bundle.json`` names the image by tag and gives its archive: a
path in the package's Hugging Face repository plus the archive's SHA-256.
The archive is trusted by that digest. Image IDs are not compared, because the
same image has different IDs under different Docker image stores.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from agentbench.experiment_setup.hugingface.bundle import cached_file, file_sha256, sibling_url

_TAG = re.compile(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9_][A-Za-z0-9._-]*")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def image_spec(bundle):
    """Validated ``(tag, archive path, archive digest)`` of a bundle's image."""
    image = bundle.get("image") if isinstance(bundle, dict) else None
    if not isinstance(image, dict):
        raise ValueError("bundle.json: image must be an object")
    tag, archive, digest = image.get("tag"), image.get("archive"), image.get("archive_sha256")
    if not isinstance(tag, str) or not _TAG.fullmatch(tag):
        raise ValueError("bundle.json: image.tag must be a lowercase name:tag")
    if not isinstance(archive, str) or not archive or archive.startswith("/") or ".." in archive.split("/"):
        raise ValueError("bundle.json: image.archive must be a relative repository path")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("bundle.json: image.archive_sha256 must be a lowercase SHA-256 digest")
    return tag, archive, digest


def ensure_image(bundle, package_url, images_dir, *, run=subprocess.run, fetch=cached_file, write=print,
                 receipt=None):
    """Load the bundle's image unless its tag is already present; return how it was obtained."""
    tag, archive, digest = image_spec(bundle)

    def local_id():
        result = run(["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                     capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    current = local_id()
    # A receipt is local to this image store and archive digest, never shipped.
    if current and (receipt is None or (receipt.is_file() and receipt.read_text() == current)):
        write(f"Image {tag}: already present.")
        return "present"
    path = Path(images_dir) / Path(archive).name
    if path.is_file() and file_sha256(path) == digest:
        write(f"Image {tag}: using the verified archive {path}.")
        source = "archive"
    elif package_url:
        url = sibling_url(package_url, archive)
        write(f"Image {tag}: downloading {url}")
        fetch(url, digest, path)
        source = "downloaded"
    else:
        raise FileNotFoundError(
            f"Image {tag} is not loaded and no verified archive exists at {path}; "
            "the issue's case.json gives no huggingface_url to download it from")
    write(f"Image {tag}: loading {path.name} into Docker.")
    loaded = run(["docker", "load", "--input", str(path)], capture_output=True, text=True)
    if loaded.returncode != 0:
        raise RuntimeError(f"docker load failed: {(loaded.stderr or loaded.stdout or '').strip()[:500]}")
    loaded_id = local_id()
    if not loaded_id or (receipt is not None and current and
                         f"Loaded image: {tag}" not in loaded.stdout.splitlines()):
        raise RuntimeError(f"The archive {path.name} was loaded but does not provide the tag {tag}")
    if receipt is not None:
        receipt.write_text(loaded_id)
    return source
