"""Regression checks for trajectory decoding, association and provenance."""
import hashlib
from copy import deepcopy
from pathlib import Path

from agentbench.trajectory import association
from agentbench.trajectory.atif.provenance import converter_sources
from agentbench.trajectory.evidence import acp
from agentbench.trajectory.integrations import decode_json, decode_value


def test_message_text_and_serialized_attributes_have_distinct_scalar_rules():
    assert decode_json("null") == "null"
    assert decode_value("null") is None
    for decode in (decode_json, decode_value):
        assert decode(' {"result": true}') == {"result": True}
        assert decode('{"result":') == '{"result":'


def test_conflicting_sessions_preserve_original_acp_reports():
    events = [
        {"event": "session_update", "data": {"session_id": session,
         "update": {"sessionUpdate": "tool_call", "toolCallId": "reused"}}}
        for session in ("a", "b")
    ]
    original = deepcopy(events)
    reports = acp.acp_tool_reports(events)
    tool = {"tool_call_id": "reused"}
    association.bind_sessions([tool], events)
    assert tool == {"tool_call_id": "reused", "identity_conflicts": ["native_session_id"]}
    assert events == original
    assert reports == {("a", "reused"): original[:1], ("b", "reused"): original[1:]}


def test_converter_digests_cover_atif_and_shared_layers():
    digests = converter_sources()
    root = Path(association.__file__).parent
    for key in ("reader.py", "sources/acp_otel.py", "trajectory/integrations/gemini_cli.py",
                "trajectory/evidence/otel.py", "trajectory/integrations/openinference.py",
                "trajectory/association.py"):
        path = root.parent / key if key.startswith("trajectory/") else root / "atif" / key
        assert digests[key] == hashlib.sha256(path.read_bytes()).hexdigest()
