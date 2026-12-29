"""Store recorded tool inventories once per ATIF document, including its children."""
from copy import deepcopy
import json


class ToolSets:
    """Assign document-local references in first-use order, preserving list order."""

    def __init__(self):
        self.values = {}
        self._refs = {}

    def attach(self, holder, tools):
        # Absence conveys no inventory. An explicitly empty list is evidence.
        if not isinstance(tools, list):
            return
        key = json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        ref = self._refs.get(key)
        if ref is None:
            ref = f"T{len(self.values) + 1}"
            self._refs[key] = ref
            self.values[ref] = deepcopy(tools)
        holder["tools_ref"] = ref

    def attach_model(self, holder, model):
        if model.get("identity_conflicts") or (model.get("raw_request") or {}).get("truncated"):
            return
        self.attach(holder, model.get("wire_tools", model["input"].get("tools")))


def resolve_tools(document, holder):
    """Resolve a step's extra.abb (or supplemental call) against the root document."""
    if "tools_ref" not in holder:
        return None
    ref = holder["tools_ref"]
    sets = (document.get("extra") or {}).get("abb", {}).get("tool_sets", {})
    if not isinstance(ref, str) or not isinstance(sets, dict) or not isinstance(sets.get(ref), list):
        raise ValueError("Unresolved ATIF tools_ref")
    return deepcopy(sets[ref])


def check_tool_sets(document):
    """Reject dangling references and inventories with no recorded request."""
    def holders(node):
        for step in node.get("steps") or []:
            yield (step.get("extra") or {}).get("abb", {})
        abb = (node.get("extra") or {}).get("abb", {})
        yield from abb.get("pending_requests", [])
        yield from abb.get("failed_requests", [])
        yield from abb.get("unassigned_model_calls", [])
        yield from abb.get("failed_tool_requests", [])
        yield from abb.get("unassigned_records", [])
        for child in node.get("subagent_trajectories") or []:
            yield from holders(child)

    sets = (document.get("extra") or {}).get("abb", {}).get("tool_sets", {})
    if not isinstance(sets, dict) or any(not isinstance(items, list) for items in sets.values()):
        raise ValueError("Invalid ATIF tool_sets")
    used = set()
    for holder in holders(document):
        if "tools_ref" in holder:
            ref = holder["tools_ref"]
            if not isinstance(ref, str) or ref not in sets:
                raise ValueError("Unresolved ATIF tools_ref")
            used.add(ref)
    if used != set(sets):
        raise ValueError("Unused ATIF tool set")
