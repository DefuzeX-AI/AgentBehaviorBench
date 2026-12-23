"""Place ABB dependency layers where Docker can keep them cached.

Agent Dockerfiles copy the ABB runtime with ``COPY .abb-runtime/ ...``. That
layer changes with every ABB source edit, and Docker rebuilds everything after a
changed layer. Dependency installs appended after it were therefore downloaded
again on each edit. Placed before it, they stay cached and an ABB edit only
recreates the small copy layers.

The move is made only when it cannot change the result: nothing after the
runtime copy may run a command or alter the build environment. Otherwise the
layers are appended, as before.
"""

from __future__ import annotations

import re

_RUNTIME_COPY = re.compile(r"(?i)\s*COPY\s+(?:--\S+\s+)*\.abb-runtime/?\s+\S+\s*")
# Instructions that neither execute anything nor change what a later RUN sees.
_PASSIVE = frozenset({"COPY", "USER", "CMD", "ENTRYPOINT", "LABEL", "EXPOSE", "VOLUME", "STOPSIGNAL"})


def _instructions(lines: list[str]) -> list[tuple[int, str]]:
    """(first line index, keyword) of every instruction, following continuations."""
    found, continuing = [], False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not continuing:
            found.append((index, stripped.split(None, 1)[0].upper()))
        continuing = stripped.endswith("\\")
    return found


def _insertion_point(lines: list[str]) -> tuple[int, str] | None:
    """Line index of the runtime copy and the USER to restore, when moving is safe."""
    instructions = _instructions(lines)
    stage = max((position for position, (_, keyword) in enumerate(instructions) if keyword == "FROM"),
                default=None)
    if stage is None:
        return None
    final = instructions[stage + 1:]
    target = next((position for position, (index, keyword) in enumerate(final)
                   if keyword == "COPY" and _RUNTIME_COPY.fullmatch(lines[index])), None)
    if target is None:
        return None
    before = [lines[index].split(None, 1)[1].strip() for index, keyword in final[:target] if keyword == "USER"]
    after = final[target + 1:]
    # Without an earlier USER the active user is the base image's, which is not
    # known here. That is harmless only while COPY and metadata follow.
    passive = _PASSIVE | ({"WORKDIR"} if before else set())
    if any(keyword not in passive for _, keyword in after):
        return None
    if not before and not any(keyword == "USER" for _, keyword in after):
        return None
    return final[target][0], (before[-1] if before else "root")


def add_dependency_layers(source: str, layers: list[str], final_user: str) -> str:
    """Add build instructions that run as given, then restore the image user.

    ``layers`` start with their own ``USER`` instruction. They are inserted
    before the ABB runtime copy when that is safe, and appended otherwise.
    """
    lines = source.split("\n")
    # A here-document can contain lines that look like instructions.
    point = None if "<<" in source else _insertion_point(lines)
    if point is None:
        return source + "\n" + "\n".join([*layers, "USER " + final_user]) + "\n"
    index, restore = point
    return "\n".join([*lines[:index], *layers, "USER " + restore, *lines[index:]])
