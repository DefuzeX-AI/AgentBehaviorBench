"""Upstream revisions select decoders only when replaying older builders."""
import pytest

from agentbench.trajectory.atif import BUILDER_VERSION
from agentbench.trajectory.integrations.identity import _LEGACY_IDS, adapter_id


@pytest.mark.parametrize("revision,agent_id", _LEGACY_IDS.items(), ids=list(_LEGACY_IDS.values()))
def test_adapter_follows_run_identity(revision, agent_id):
    original = {"architecture": {"source_revision": revision}}
    updated = {"architecture": {"source_revision": "new"}}
    run = {"agent_id": agent_id}
    for target in (original, updated, {}):
        assert adapter_id(run, target, BUILDER_VERSION) == agent_id
    assert adapter_id({}, original, BUILDER_VERSION) is None
    assert adapter_id({"agent_id": "other"}, original, BUILDER_VERSION) == "other"
    assert adapter_id({}, original, 17) == agent_id
    assert adapter_id(run, updated, 17) is None
