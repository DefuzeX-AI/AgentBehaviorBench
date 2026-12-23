"""Resolve fan-out by the native task index and the child's recorded question."""
from agentbench.observe.tool_links import compatible
from ..contracts import DelegationEvidence, DelegationLink, EvidenceIssue, execution_key, ExecutionNode


class ResearchSubtopicAdapter:
    def identify(self, evidence):
        result = DelegationEvidence()
        seen = set()
        for span in evidence.spans.values():
            parent = evidence.spans.get(span["parent"])
            if (span["kind"] != "chain" or not parent or parent["kind"] != "tool"
                    or parent["name"] != "research_subtopic"):
                continue
            index = span["metadata"].get("abb_subtopic_index")
            topics = parent["input"].get("subtopics") if isinstance(parent["input"], dict) else None
            messages = span["input"].get("messages") if isinstance(span["input"], dict) else None
            if (not compatible(parent, span) or not parent.get("tool_call_id")
                    or not isinstance(topics, list) or type(index) is not int or not 0 <= index < len(topics)
                    or (parent["id"], index) in seen
                    or messages != [{"role": "user", "content": topics[index]}]):
                result.issues.append(EvidenceIssue("unconfirmed_subtopic",
                    "Subtopic does not match the launching call and index", [span["id"]]))
                continue
            seen.add((parent["id"], index))
            key = execution_key(evidence, parent.get("invocation_id"), "framework", span["native_id"],
                                source_file=span["source_file"])
            result.nodes.append(ExecutionNode(key, span["name"], boundary_id=span["id"], input=topics[index],
                                               evidence=span["evidence"], status=span["status"]))
            result.links.append(DelegationLink(None, key.id, parent["row_id"], parent["evidence"] + span["evidence"]))
        return result
