"""Verify LLxprt ACP aliases and display transforms against recorded messages."""
import re

from agentbench.observe.tool_links import compatible
from ..evidence import ACP
from ..evidence.network import history_matches


# packages/core/src/filters/EmojiFilter.ts, auto mode. Only the wire side
# is transformed. Both the original reply and the delivered text are retained.
_EMOJI = re.compile(r"[\U0001f300-\U0001faff\U0001f170-\U0001f1ff\u2600-\u27bf\u23e9-\u23ff\u2328]")
_DECORATION = re.compile("[\ufe0e\ufe0f\u200d\u20e3]")
_CONVERSIONS = {
    "✅": "[OK]", "✓": "[OK]", "⚠️": "WARNING:", "❌": "[ERROR]", "⚡": "[ACTION]",
    "🪄": "[MAGIC]", "🆙": "[UP]", "⭐": "[STAR]", "🪨": "[ROCK]", "🩸": "[BLOOD]",
    "🪐": "[PLANET]", "🫐": "[BLUEBERRIES]", "🫒": "[OLIVE]", "🫑": "[BELL_PEPPER]",
    "🫖": "[TEAPOT]", "🫘": "[BEANS]", "🫙": "[JAR]",
}


def display(text):
    if not _EMOJI.search(text) and not re.search("[#*0-9][\ufe0e\ufe0f]?\u20e3", text):
        return text
    for emoji, replacement in _CONVERSIONS.items():
        text = text.replace(emoji, replacement)
    return _DECORATION.sub("", _EMOJI.sub("", text))


def confirm_delivery(exchanges, delivery, reply):
    """Verify the complete ordered turn, keeping transformed ACP replies separate."""
    if not reply or "".join(part["text"] for part in delivery) != reply:
        return False
    visible = []
    for model in exchanges:
        text = (model.get("client_output") or model["output"]).get("text")
        if isinstance(text, str) and text.strip():
            visible.append((model, text))
    if not visible or visible[-1][0] is not exchanges[-1] or len(visible) != len(delivery):
        return False
    changed = []
    for (model, text), part in zip(visible, delivery):
        if (not part["evidence"] or not part["text"].strip() or display(text) != part["text"]
                or not compatible(model, {"native_session_id": part["session"]})
                or model["status"] != "complete" or model["raw_response"].get("truncated")
                or (ACP in model["sources"] and part["evidence"][0] not in model["evidence"])):
            return False
        if text != part["text"]:
            changed.append(model)
        elif ACP not in model["sources"]:
            return False
    for model in changed:
        model["delivery_transform"] = "llxprt_emoji_filter"
    return bool(changed)


def history_alias_decoder(network):
    """Only translate an ACP alias corroborated by a later assistant/tool exchange."""
    acp_prefix, history_prefix = "hist_tool_", "call_"
    emitted, verified, conflicts = {}, set(), set()
    for model in network:
        messages = model["input"].get("messages") or []
        for position, message in enumerate(messages):
            if not isinstance(message, dict) or message.get("role") != "tool":
                continue
            key = message.get("tool_call_id")
            if not isinstance(key, str) or not key.startswith(history_prefix):
                continue
            cid = key[len(history_prefix):]
            if (cid not in emitted or model["raw_request"].get("truncated")
                    or not history_matches(messages, position, emitted[cid])):
                conflicts.add(cid)
            else:
                verified.add(cid)
        for call in (model.get("client_output") or model["output"]).get("tool_calls") or []:
            cid = call.get("id")
            if isinstance(cid, str) and cid:
                if cid in emitted or model["raw_response"].get("truncated"):
                    conflicts.add(cid)
                emitted[cid] = {**call, "id": history_prefix + cid}
    return {acp_prefix + cid: cid for cid in verified - conflicts}.get
