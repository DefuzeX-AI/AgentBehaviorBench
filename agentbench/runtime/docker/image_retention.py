"""Bound the content-addressed image tags one repository accumulates.

Every source change produces a new tag. Without a limit the superseded tags stay
on disk for good. The newest tags are kept, so a chat image and an evaluation
image of the same Agent can coexist, and nothing a live ABB process or an
existing container still uses is removed.
"""

from __future__ import annotations

from collections.abc import Iterable

from . import ownership

REPOSITORY_PREFIX = "defuzex-agentbench/"
DEFAULT_KEEP = 2


def prune_repository(commands, repository: str, *, keep: int = DEFAULT_KEEP,
                     protected: Iterable[str] = (), timeout: float = 60) -> list[str]:
    """Remove all but the newest ``keep`` tags; return the removed references."""
    if keep < 1:
        raise ValueError("At least one image tag must be kept")
    listed = commands.run(["image", "ls", repository, "--format", "{{.Tag}}"], cleanup=True, timeout=20)
    if listed.returncode != 0:
        return []
    # Docker lists images newest first.
    tags = [tag for tag in listed.stdout.splitlines() if tag and tag != "<none>"]
    in_use = set(protected) | ownership.claimed_images()
    removed = []
    for tag in tags[keep:]:
        reference = f"{repository}:{tag}"
        if reference in in_use:
            continue
        # Never forced: Docker refuses while any container still uses the image.
        if commands.run(["image", "rm", reference], cleanup=True, timeout=timeout).returncode == 0:
            removed.append(reference)
    return removed


def repositories(commands) -> list[str]:
    """Image repositories built by this runtime."""
    listed = commands.run(["image", "ls", "--filter", f"reference={REPOSITORY_PREFIX}*",
                           "--format", "{{.Repository}}"], cleanup=True, timeout=20)
    if listed.returncode != 0:
        return []
    return sorted({line for line in listed.stdout.splitlines() if line.startswith(REPOSITORY_PREFIX)})
