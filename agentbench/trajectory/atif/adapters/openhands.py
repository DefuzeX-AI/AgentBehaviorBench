"""Link an explicitly instrumented OpenHands subprocess to its parent tool."""
from agentbench.observe.tool_links import compatible
from ..contracts import DelegationEvidence, DelegationLink, EvidenceIssue, execution_key, ExecutionNode


class OpenHandsAdapter:
    def identify(self, evidence):
        result = DelegationEvidence()
        for span in evidence.spans.values():
            if (span["kind"] != "chain" or span.get("name") != "OpenHands"
                    or span["metadata"].get("runtime") != "openhands.core.main"):
                continue
            parent = evidence.spans.get(span["parent"])
            if (not parent or parent["kind"] != "tool" or not parent.get("tool_call_id")
                    or not compatible(parent, span)):
                result.issues.append(EvidenceIssue("unconfirmed_openhands_parent",
                    "Missing or inconsistent launching tool", [span["id"]]))
                continue
            if span["status"] != "complete" or not span["input"]:
                result.issues.append(EvidenceIssue("incomplete_openhands",
                    "OpenHands dispatch missing its task or terminal evidence", [span["id"]]))
            key = execution_key(evidence, parent.get("invocation_id"), "framework", span["native_id"],
                                source_file=span["source_file"])
            result.nodes.append(ExecutionNode(key, span["name"], boundary_id=span["id"],
                input=span["input"], evidence=span["evidence"], status=span["status"]))
            result.links.append(DelegationLink(None, key.id, parent["row_id"], parent["evidence"] + span["evidence"]))
        return result
