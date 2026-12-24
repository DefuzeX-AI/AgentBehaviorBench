"""SGR's file-agent binding carries both IDs on the original ACP cards."""


def receipt_ids(events):
    if len(events) != 2:
        return set()
    first, last = (event["data"] for event in events)
    if any(not first.get(k) or first[k] != last.get(k) for k in ("session_id", "input_id", "invocation_id")):
        return set()
    start, end = first["update"], last["update"]
    if (start.get("sessionUpdate") != "tool_call" or end.get("sessionUpdate") != "tool_call_update"
            or start.get("toolCallId") != end.get("toolCallId") or end.get("status") not in ("completed", "failed")
            or not isinstance(start.get("rawInput"), dict) or end.get("rawOutput") is None):
        return set()
    meta = start.get("_meta")
    if not isinstance(meta, dict) or meta != end.get("_meta") or not meta.get("abb.sgr.phase"):
        return set()
    cid = meta.get("abb.sgr.modelCallId")
    return {cid} if isinstance(cid, str) and cid else set()
