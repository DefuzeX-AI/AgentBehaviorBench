"""QwenPaw opens one Langfuse observation with a fresh trace ID per turn."""
from collections import Counter


def prepare(source, items):
    # agent_trace_scope supplies trace_id only. Langfuse creates a random
    # NonRecordingSpan above that observation. as_root alone is also present
    # on the LLM and tool spans, so it cannot establish a root boundary.
    keys = {(s["trace_id"], s["span_id"]) for s in items}
    roots = [s for s in items if s["attributes"].get("langfuse.internal.is_app_root") is True]
    counts = Counter(s["trace_id"] for s in roots)
    for span in roots:
        attrs = span["attributes"]
        trace, parent = span["trace_id"], span["parent_span_id"]
        if (counts[trace] == 1 and parent and (trace, parent) not in keys
                and span["origin"] == "agent_native" and span["scope"].get("name") == "langfuse-sdk"
                and span["name"] == "qwenpaw.agent.react_loop" and span.get("end_time")
                and attrs.get("langfuse.observation.type") == "span"
                and attrs.get("langfuse.internal.as_root") is True):
            source.non_recording_parents[trace, span["span_id"]] = parent
