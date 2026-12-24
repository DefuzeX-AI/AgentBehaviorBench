"""Locate and validate one issue description: ``<unit>/issues/<number>/case.json``.

A target is written ``<agent_id>#<number>``, for example ``opencode#58775``.
The Agent ID is looked up in the registry; the issue directory lives in that
Agent's registered unit.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from agentbench.harness.registry import EXPECTED_SCHEMA_VERSION, tomllib

TARGET = re.compile(r"([A-Za-z0-9][\w.-]*)#([0-9]+)")
# "rebuild" runs the issue in a downloaded historical environment.
TYPES = ("rebuild",)
MAX_INPUTS = 50


@dataclass(frozen=True)
class IssueCase:
    agent_id: str
    number: str
    path: Path
    type: str
    scenario: tuple[str, ...]
    url: str | None
    sha256: str | None
    model: str | None
    data: dict


def parse_target(text):
    """Split ``<agent_id>#<number>`` into its two parts."""
    match = TARGET.fullmatch(text or "")
    if not match:
        raise ValueError("Write the issue as <agent_id>#<number>, for example opencode#58775")
    return match.group(1), match.group(2)


def unit_directory(registry_path, agent_id):
    """The registered unit directory of ``agent_id``; the Agent need not be enabled."""
    registry_path = Path(registry_path)
    with registry_path.open("rb") as stream:
        registry = tomllib.load(stream)
    if registry.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        raise ValueError("Unsupported registry schema")
    for record in registry.get("agents", []):
        if record.get("agent_id") == agent_id:
            root = registry_path.resolve().parent.parent
            unit = (root / record["path"]).resolve()
            if not unit.is_relative_to(root) or not unit.is_dir():
                raise FileNotFoundError(f"Agent directory does not exist: {unit}")
            return unit
    raise ValueError(f"No Agent with ID {agent_id!r} in {registry_path}")


def available(unit):
    """Issue numbers that have a case.json under ``unit``, in numeric order."""
    issues = Path(unit) / "issues"
    numbers = [path.name for path in issues.iterdir()
               if path.name.isdecimal() and (path / "case.json").is_file()] if issues.is_dir() else []
    return sorted(numbers, key=int)


def load_case(registry_path, target):
    """Read the case.json named by ``target`` and check the fields a run depends on."""
    agent_id, number = parse_target(target)
    unit = unit_directory(registry_path, agent_id)
    path = unit / "issues" / number / "case.json"
    if not path.is_file():
        known = ", ".join(f"{agent_id}#{item}" for item in available(unit)) or "none"
        raise FileNotFoundError(f"No case.json for {agent_id}#{number} (expected {path}). Available: {known}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    kind = data.get("type")
    if kind not in TYPES:
        raise ValueError(f"{path}: type {kind!r} is not supported yet; supported: {', '.join(TYPES)}")
    scenario = data.get("scenario")
    if (not isinstance(scenario, list) or not 1 <= len(scenario) <= MAX_INPUTS
            or not all(isinstance(item, str) and item.strip() for item in scenario)):
        raise ValueError(f"{path}: scenario must list 1 to {MAX_INPUTS} non-empty input strings")
    url, digest = data.get("huggingface_url"), data.get("sha256")
    if url:
        from agentbench.experiment_setup.hugingface.bundle import check_source
        try:
            check_source(url, digest)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from None
    model = data.get("model")
    if model is not None and not isinstance(model, str):
        raise ValueError(f"{path}: model must be a string")
    return IssueCase(agent_id=agent_id, number=number, path=path, type=kind, scenario=tuple(scenario),
                     url=url or None, sha256=digest or None, model=model or None, data=data)
