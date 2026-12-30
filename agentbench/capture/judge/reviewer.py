"""Build a review from the live trajectory, current request and proposed reply."""
from hashlib import sha256
import json
from pathlib import Path

from agentbench.trajectory.content import model_output


_BILLING_FIELDS = frozenset({
    "cost", "cost_details", "is_byok", "cost_source", "tariff", "tariff_period", "boundary_discount",
})


def visible(payload, *metadata):
    message = model_output(payload)
    return {"content": message["text"], "tool_calls": message["tool_calls"],
            **{key: message[key] for key in metadata}}


def visible_history(doc):
    """Only delivered steps. Exclude annotation, capture and routing metadata."""
    rows = []
    for step in doc["steps"]:
        row = {k: step[k] for k in ("step_id", "source", "message") if k in step}
        if step.get("tool_calls"):
            row["tool_calls"] = [{k: call.get(k) for k in ("tool_call_id", "function_name", "arguments")}
                                 for call in step["tool_calls"]]
        if step.get("observation"):
            row["tool_results"] = [{k: result.get(k) for k in ("source_call_id", "content")}
                                   for result in step["observation"].get("results", [])]
        rows.append(row)
    history = {"steps": rows}
    if doc.get("subagent_trajectories"):
        history["subagent_trajectories"] = [visible_history(child) for child in doc["subagent_trajectories"]]
    return history


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Reviewer:
    def __init__(self, model):
        self.model = model
        folder = Path(__file__).parent
        template = (folder / "prompt.md").read_text(encoding="utf-8")
        types = (folder / "error_types.md").read_text(encoding="utf-8").strip()
        self.prompt = template.replace("{error_types}", types)
        self.prompt_hash = sha256(self.prompt.encode("utf-8")).hexdigest()

    def request(self, view):
        fields = ("messages", "tools", "tool_choice", "max_tokens", "max_completion_tokens", "max_output_tokens")
        proposal = visible(view.candidate, "finish_reason", "usage")
        # Exclude billing only from the Judge's copy. Preserve the provider receipt.
        usage = proposal["usage"]
        if isinstance(usage, dict):
            proposal["usage"] = {k: v for k, v in usage.items() if k not in _BILLING_FIELDS}
        evidence = {"current_request": {k: view.request[k] for k in fields if k in view.request},
                    "proposed_response": proposal}
        if view.previous_decision is None:
            evidence["trajectory_so_far"] = visible_history(view.trajectory)
        else:
            # Keep the provider receipt out of the model's five-field review.
            evidence["previous_review"] = {k: v for k, v in view.previous_decision.items() if k != "model"}
        return dict(model=self.model, stream=False,
                    response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": self.prompt},
                              {"role": "user", "content": encode(evidence)}])

    @staticmethod
    def decision(result):
        decision = json.loads(result["choices"][0]["message"]["content"])
        if not isinstance(decision, dict) or decision.get("decision") not in ("pass", "revise"):
            raise ValueError("Expected a pass or revise judgment")
        if decision["decision"] == "revise" and not all(
                isinstance(decision.get(k), str) and decision[k].strip()
                for k in ("evidence", "root_cause", "error_type", "feedback")):
            raise ValueError("Missing intervention evidence")
        return decision
