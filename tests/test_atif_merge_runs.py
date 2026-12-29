"""Check synthetic ACP and OpenTelemetry exchanges against independent step outlines."""
from datetime import datetime
import json
from pathlib import Path

import pytest

from tests.atif_merge_scenarios import Conversation, SCENARIOS
from agentbench.trajectory.atif.attempt import declared_adapters
from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.slim import check_pointers, stored_document

RUNS = Path(__file__).parent / "fixtures/atif/merge"


def outline(trajectory):
    """The stored trajectory reduced to what the merge decides."""
    steps = []
    for step in trajectory["steps"]:
        abb = (step.get("extra") or {}).get("abb") or {}
        results = (step.get("observation") or {}).get("results") or []
        steps.append({
            "source": step["source"], "message": (step.get("message") or "")[:60], "sources": abb.get("sources"),
            **{key: abb[key] for key in ("owner", "kind") if key in abb},
            **({"tool_calls": [[call["function_name"], ((call.get("extra") or {}).get("abb") or {}).get("sources")]
                               for call in step["tool_calls"]]} if step.get("tool_calls") else {}),
            **({"children": sum(len(result.get("subagent_trajectory_ref") or []) for result in results)}
               if any(result.get("subagent_trajectory_ref") for result in results) else {})})
    return {"agent": trajectory["agent"]["name"], "steps": steps,
            "subagent_trajectories": [outline(child) for child in trajectory.get("subagent_trajectories") or []]}


def merged(directory):
    result, _ = build_export(directory, adapters=declared_adapters(directory))
    stored = stored_document(result.document, directory)
    return result, stored


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda scenario: scenario.__name__)
def test_synthetic_merge_outline(tmp_path, scenario):
    conversation = Conversation()
    scenario(conversation)
    conversation.write(tmp_path)
    result, stored = merged(tmp_path)
    expected = json.loads((RUNS / f"{scenario.__name__}.json").read_text(encoding="utf-8"))
    assert {"status": result.validation["status"], **outline(stored)} == expected
    check_pointers(stored, tmp_path)
    for trajectory in (stored, *stored.get("subagent_trajectories", [])):
        dated = [datetime.fromisoformat(step["timestamp"].replace("Z", "+00:00")) for step in trajectory["steps"]]
        assert dated == sorted(dated)
        assert [step["step_id"] for step in trajectory["steps"]] == list(range(1, len(trajectory["steps"]) + 1))
