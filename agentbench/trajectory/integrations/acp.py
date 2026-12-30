"""ACP protocol conventions selected from frozen evidence."""
from collections.abc import Callable
from dataclasses import dataclass, field
import re

from . import sgr, whip
from .llxprt import history_alias_decoder
from .receipts import PROJECTIONS, receipt_decoder
from .tool_receipts import REPORTS, execution_decoder


def completion_footer(agent_id, text):
    """AutoDev appends this runtime status to its streamed answer."""
    if agent_id == "autodev":
        match = re.search(r"\r?\nTask completed in [0-9]+ms using [0-9]+ tools?\.(?:\r?\n)?\Z", text)
        if match:
            return match.group()
    return ""


@dataclass(frozen=True)
class ToolIdAdapter:
    """Propose model IDs. The association layer validates uniqueness and scope."""

    decode: Callable[[str], str | None] | None = None
    receipts: Callable[[list], set[str]] | None = None
    protocol: str | None = None
    identify_nested: Callable[[list, list], None] | None = None
    witnesses: dict = field(default_factory=dict, compare=False)
    split_invocations: bool = False
    executions: Callable[[list, list], list] | None = None
    verified_failures: set = field(default_factory=set, compare=False)

    def candidates(self, acp_id, events):
        # Pi metadata is explicit evidence on the event, including on older runs.
        metadata = (e["data"]["update"].get("_meta") for e in events)
        ids = {m["piToolCallId"] for m in metadata if isinstance(m, dict)
               and isinstance(m.get("piToolCallId"), str) and m["piToolCallId"]}
        if self.decode is not None:
            decoded = self.decode(acp_id)
            if decoded:
                ids.add(decoded)
        if self.receipts is not None:
            matches = self.receipts(events)
            return matches if not ids or matches == ids else set()
        return ids


def _kimi(acp_id):
    # packages/acp-server/src/events-map.ts: acpToolCallId(turnId, toolCallId)
    turn, sep, model_id = acp_id.partition(":")
    return model_id if sep and turn.isascii() and turn.isdecimal() else None


def _tau(acp_id):
    # The pinned Codex lane wraps its call ID in an Anthropic tool-use ID.
    prefix = "toolu_codex_"
    return acp_id[len(prefix):] if acp_id.startswith(prefix) else None


_FACTORIES = {
    "kimi": lambda network: ToolIdAdapter(_kimi),
    "tau": lambda network: ToolIdAdapter(_tau),
    "llxprt": lambda network: ToolIdAdapter(history_alias_decoder(network)),
}
_AGENT_PROTOCOLS = {"kimi-code": "kimi", "tau": "tau", "llxprt-code": "llxprt"}
_LEGACY_PROTOCOLS = {"kimi_acp": "kimi", "tau_acp": "tau"}


def create_tool_id_adapter(target, *, agent_id=None, source, network, version, native=(), tools=(), live=False):
    """Select the default protocol by Agent ID, preserving historical replay."""
    protocol = _AGENT_PROTOCOLS.get(agent_id)
    if version < 18:
        protocol = _LEGACY_PROTOCOLS.get(source)
    if version >= 14:
        frozen = (target.get("runtime") or {}).get("atif") or {}
        declared = frozen.get("tool_id_protocol")
        if declared is not None:
            if protocol is not None and declared != protocol:
                raise ValueError(f"{agent_id or source} requires tool_id_protocol={protocol!r}")
            protocol = declared
        if version < 18 and protocol is None and source == "acp_wire" and agent_id == "llxprt-code":
            protocol = "llxprt"
        if version >= 15 and protocol is None and (version >= 18 or source in ("acp_wire", "acp_otel")):
            if version >= 24 and source == "acp_otel" and agent_id in REPORTS:
                return ToolIdAdapter(executions=execution_decoder(agent_id, network, native, version=version, live=live))
            if agent_id == "sgr-agent-core" and (version >= 18 or source == "acp_otel"):
                return ToolIdAdapter(receipts=sgr.receipt_ids, protocol="sgr")
            if agent_id == "whip":
                return ToolIdAdapter(identify_nested=whip.identify_nested)
            if agent_id == "docker-agent" and version < 30:
                return ToolIdAdapter()
            project = PROJECTIONS.get(agent_id)
            if project:
                witnesses = {}
                failures = set()
                return ToolIdAdapter(receipts=receipt_decoder(network, native, project, witnesses,
                                                              tools=tools, live=live,
                                                              verified_failures=failures if version >= 32 else None),
                                     protocol=project.__name__, witnesses=witnesses, verified_failures=failures)
    if protocol is None:
        return ToolIdAdapter()
    if not isinstance(protocol, str) or protocol not in _FACTORIES:
        raise ValueError(f"Unknown ATIF tool ID protocol: {protocol!r}")
    return _FACTORIES[protocol](network)
