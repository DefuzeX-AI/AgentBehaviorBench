"""Tau betaSessionTracing.ts exports reply text and incremental context only."""
from ..evidence import references
from . import decode_json
from .receipts import same

def matches(span, wire):
    attrs = span["attributes"]
    out = wire.get("client_output") or wire["output"]
    usage = out.get("usage") or {}
    text = attrs.get("response.model_output")
    counts = [attrs.get(key) for key in ("input_tokens", "cache_read_tokens", "cache_creation_tokens")]
    return (isinstance(text, str) and bool(text.strip() or out.get("tool_calls"))
            and not attrs.get("response.model_output_truncated")
            and attrs.get("success") is True and span["status"].get("code") != 2
            and attrs.get("model") and attrs["model"] == wire["input"].get("model")
            and text == out.get("text") and attrs.get("response.has_tool_call") is bool(out.get("tool_calls"))
            and all(type(value) is int and value >= 0 for value in counts)
            and sum(counts) == usage.get("input_tokens")
            and counts[1] == (usage.get("input_tokens_details") or {}).get("cached_tokens")
            and type(attrs.get("output_tokens")) is int and attrs["output_tokens"] == usage.get("output_tokens"))


def _witnesses(span, call, pairs, native):
    # src/lanes/codex/loop.ts uses toolu_codex_<call_id>. The next LLM
    # context identifies the result, while the Bash span holds the input.
    cid = call.get("id")
    session = span["attributes"].get("session.id")
    if not session or not cid or call.get("name") != "shell" or not isinstance(call.get("arguments"), dict):
        return
    prefix = f"[TOOL RESULT: toolu_codex_{cid}]\n"
    for follow, wire in pairs:
        a = follow["attributes"]
        context = a.get("new_context")
        if (a.get("session.id") != session or not isinstance(context, str) or not context.startswith(prefix)
                or a.get("new_context_truncated") or a.get("new_context_message_count") != 1):
            continue
        history = [x for x in wire["input"].get("input") or [] if isinstance(x, dict) and x.get("call_id") == cid]
        if (len(history) != 2 or history[0].get("type") != "function_call" or history[0].get("name") != "shell"
                or not same(decode_json(history[0].get("arguments")), call["arguments"])
                or history[1].get("type") != "function_call_output"):
            continue
        result = context[len(prefix):]
        for tool in native:
            t = tool["attributes"]
            value = t.get("tool_input")
            if (tool["name"] != "claude_code.tool" or t.get("tool_name") != "Bash"
                    or t.get("tool_input_truncated") or t.get("session.id") != session
                    or not isinstance(value, str) or not value.startswith("[TOOL INPUT: Bash]\n")
                    or not same(decode_json(value.split("\n", 1)[1]), call["arguments"])
                    or not tool.get("end_time_unix_nano") or not tool.get("start_time_unix_nano")
                    or not (int(span["end_time_unix_nano"]) <= int(tool["start_time_unix_nano"])
                            <= int(tool["end_time_unix_nano"]) <= int(follow["start_time_unix_nano"]))):
                continue
            children = [e for e in native if e["name"] == "claude_code.tool.execution"
                        and e["trace_id"] == tool["trace_id"] and e["parent_span_id"] == tool["span_id"]]
            if len(children) != 1 or not children[0].get("end_time_unix_nano"):
                continue
            ok = children[0]["attributes"].get("success")
            expected = result if ok else f"<tool_use_error>{result}</tool_use_error>"
            if type(ok) is bool and history[1].get("output") == expected:
                yield [*references([tool["ref"], children[0]["ref"], follow["ref"]]), wire["evidence"][0]]


def prepare(source, items):
    from .native_acp import bind, model_pairs

    native = [s for s in items if s["origin"] == "agent_native"
              and s["scope"].get("name") == "com.anthropic.claude_code.tracing"]
    spans = [s for s in native if s["name"] == "claude_code.llm_request" and s["kind"] == "span"]
    source.native_requests = len(spans)
    pairs = list(model_pairs(spans, source.network, matches))
    for span, wire in pairs:
        out = wire.get("client_output") or wire["output"]
        calls = out.get("tool_calls") or []
        if not calls:
            bind(span, wire, "reply_text")
        elif len(calls) == 1:
            witnesses = list(_witnesses(span, calls[0], pairs, native))
            if len(witnesses) == 1:
                wire["evidence"].extend(witnesses[0])
                bind(span, wire, "reply_with_tool" if out["text"].strip() else "tool_call")
