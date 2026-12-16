"""Windows checkouts can contain files beyond MAX_PATH even with long paths disabled."""
import os
from pathlib import Path

import pytest

from agentbench.runtime.docker.build_paths import build_path
from agentbench.runtime.docker.image_builder import _content_digest
from agentbench.runtime.docker.worker_build import worker_build_context
from tests.test_issue85 import agent_config


def test_long_snapshot_staged_hashed_and_cleaned(tmp_path):
    config = agent_config(tmp_path, framework="acp")
    relative = Path("agent/packages/cli/src/config/extensions/__snapshots__") / ("x" * 200 + ".snap.svg")
    source = build_path(config.agent_root / relative)
    source.parent.mkdir(parents=True)
    # Keep pytest teardown independent of the host's long-path policy.
    try:
        source.write_bytes(b"before")
        (config.agent_root / "ground_truth").mkdir()
        (config.agent_root / "ground_truth/answer").write_bytes(b"private")
        with worker_build_context(config) as (root, dockerfile):
            assert not str(root).startswith("\\\\?\\")
            assert dockerfile.parent == root
            assert not (root / "ground_truth").exists()
            staged = build_path(root / relative)
            assert staged.read_bytes() == b"before"
            digest = _content_digest(root)
            staged.write_bytes(b"after!")
            assert _content_digest(root) != digest
        assert not root.exists()
        assert source.read_bytes() == b"before"
    finally:
        source.unlink(missing_ok=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
def test_unc_and_extended_paths():
    path = build_path(r"\\server\share\test")
    assert str(path) == r"\\?\UNC\server\share\test"
    assert build_path(path) == path
