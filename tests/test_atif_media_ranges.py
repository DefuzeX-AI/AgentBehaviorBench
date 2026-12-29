"""Compact storage must be reversible without a model or an external service."""
import base64
from copy import deepcopy
import json

import pytest

from agentbench.trajectory.atif.capture import attach_interventions
from agentbench.trajectory.atif.media import externalize_media, restore_media
from agentbench.trajectory.atif.slim import check_pointers, compact_pointers, iter_pointers, stored_document
from tests.test_atif_slim import built


def test_order_and_file_boundaries():
    refs = [{"file": "a", "line": line} for line in (None, 1, 2, 3, 5, 4, 4)]
    refs += [{"file": "b", "line": 5}, {"file": "b", "line": 6, "detail": True}]
    packed = compact_pointers(refs)
    assert packed == [refs[0], {"file": "a", "line_start": 1, "line_end": 3}, *refs[4:]]
    assert list(iter_pointers(packed)) == refs


@pytest.mark.parametrize("bounds", [(0, 1), (True, 2), (3, 2), (1, 4), (2, None)])
def test_invalid_or_out_of_bounds(tmp_path, bounds):
    (tmp_path / "log").write_bytes(b"a\nb\nc")
    pointer = {"file": "log", "line_start": bounds[0], "line_end": bounds[1]}
    with pytest.raises(ValueError):
        check_pointers({"extra": {"abb": {"evidence": [pointer]}}}, tmp_path)


def test_intervention_in_interior_of_range():
    meta = {"evidence": [{"file": "logs/network.jsonl", "line_start": 5, "line_end": 9}]}
    step = {"source": "agent", "llm_call_count": 1, "extra": {"abb": meta}}
    record = dict(intervention_id="j", original_response={"message": "original"},
                  revised_response={"message": "replacement", "tool_calls": []},
                  judge={"feedback": "revise", "root_cause": "wrong", "error_type": "error"},
                  original_source="replay", response_source="live")
    interventions = {"call": [record]}
    assert attach_interventions({"steps": [step]}, interventions, {7: "call", 9: "other"}) == ["call"]
    assert attach_interventions({"steps": [step]}, interventions, {7: "call"}) == []
    assert meta["call_id"] == "call"
    assert meta["capture"][0]["judge"]["feedback"] == "revise"
    assert meta["capture"][0]["revised_response"] == record["revised_response"]


def test_lossless_sidecars(tmp_path):
    full = built(tmp_path, "acp_otel")
    encoded = base64.b64encode(bytes(range(256))).decode()
    blocks = [{"type": "image", "base64": encoded, "mime_type": "image/png"},
              {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}},
              {"type": "input_audio", "input_audio": {"format": "wav", "data": "YQ=="}},
              {"text": "untouched 文字"}]
    text = json.dumps(blocks, indent=3, ensure_ascii=False)
    full["steps"][1]["observation"]["results"][0]["content"] = text
    full["steps"][2]["message"] = text
    original = stored_document(full, tmp_path)
    output = tmp_path / "out"
    doc = stored_document(full, tmp_path, media_root=output)
    assert doc["steps"][2]["message"] == text
    result = doc["steps"][1]["observation"]["results"][0]
    assert encoded not in result["content"]
    assert "data:image" not in result["content"]
    assert len(result["extra"]["abb"]["media"]) == 3
    assert len(list((output / "media").iterdir())) == 2
    assert not (tmp_path / "media").exists()
    assert doc == stored_document(full, tmp_path, media_root=output)
    restored = deepcopy(doc)
    restore_media(restored, output)
    assert restored == original
    next((output / "media").glob("*.png")).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="integrity"):
        restore_media(doc, output)
    with pytest.raises(ValueError, match="digest"):
        stored_document(full, tmp_path, media_root=output)


def test_no_guessing_or_reading_external_paths(tmp_path):
    blocks = [{"mime_type": "image/png", "data": "bad%"},
              {"data": "YQ=="}, {"image_url": "file:///local.png"},
              {"mime_type": "image/png", "base64": "YQ=="}, {"text": "YQ=="}]
    doc = {"steps": [{"source": "user", "message": json.dumps(blocks)}]}
    before = deepcopy(doc)
    externalize_media(doc, tmp_path)
    assert doc == before and not list(tmp_path.iterdir())


def test_child_media_and_credential_guard(tmp_path):
    secret = b"secret-value"
    msg = "data:audio/wav;base64," + base64.b64encode(secret).decode()
    doc = {"subagent_trajectories": [{"steps": [{"source": "user", "message": msg}]}]}
    before = deepcopy(doc)
    externalize_media(doc, tmp_path, secrets=[])
    assert doc != before
    restore_media(doc, tmp_path)
    assert doc == before


def test_live_snapshot_and_final_share_media(tmp_path):
    from agentbench.capture.live.writer import LiveWriter
    from agentbench.trajectory.atif import generate_trajectory
    message = '  [{"type": "image", "mime_type": "image/png", "base64": "YQ=="}]'
    writer = LiveWriter(tmp_path, "run", "agent", {})
    try:
        writer.turn(1, message)
        writer.turn_end(1)
        snapshot = json.loads((tmp_path / "trajectory.live.atif.json").read_bytes())
        offline = generate_trajectory(writer._trace)
        assert offline["steps"][0]["message"] == message
        externalize_media(offline, tmp_path)
        assert snapshot["steps"] == offline["steps"]
        assert len(list((tmp_path / "media").glob("*.png"))) == 1
        restore_media(snapshot, tmp_path)
        assert snapshot["steps"][0]["message"] == message
    finally:
        writer.close()
