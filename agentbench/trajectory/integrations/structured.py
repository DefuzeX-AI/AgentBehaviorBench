"""Response schemas explicitly bound by a frozen Agent integration."""
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable


# Defaults for Agents that consume the named call as a structured response.
_SCHEMAS = {
    # GAIA follow_up_actions_node.ainvoke_structured
    "gaia": ("FollowUpActions",),
    # TradingAgents bind_structured, upstream and A-share variant
    "tradingagents": ("SentimentReport", "ResearchPlan", "TraderProposal", "PortfolioDecision"),
    "tradingagents-astock": ("ResearchPlan", "TraderProposal", "PortfolioDecision"),
    # Atom response_model and Searchat toolStrategy
    "atom": ("RouteClassification", "TaskAnalysis", "RecruitmentPlan", "ReActStep"),
    "searchat": ("extract-1", "extract-2"),
    # Session title, intent decoder and session proposal
    "minimax-code": ("submit_session_title",),
    "open-code-review": ("submit_intent",),
    "redcell": ("propose_session",),
}


def declared_schemas(target, agent_id, *, version=0):
    config = (target.get("runtime") or {}).get("atif") or {}
    if "structured_outputs" in config:
        names = config["structured_outputs"]
        if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError("[atif] structured_outputs must be a list of schema names")
        return names
    if version >= 31 and agent_id == "fx":
        # The permission model returns a decision to the runtime.
        return ("permission_decision",)
    return _SCHEMAS.get(agent_id, ())


def matches_schema(tools, call, declared):
    """Only a sole declared response schema with valid arguments qualifies."""
    if call.get("name") not in declared or not isinstance(tools, list) or len(tools) != 1:
        return False
    tool = tools[0]
    definition = tool.get("function", tool) if isinstance(tool, dict) else None
    if not isinstance(definition, dict) or definition.get("name") != call["name"]:
        return False
    schema = definition.get("parameters") or definition.get("input_schema")
    if not isinstance(schema, dict) or not schema.get("properties"):
        return False
    try:
        # An empty registry prevents network retrieval of external references.
        Draft202012Validator.check_schema(schema)
        return Draft202012Validator(schema, registry=Registry()).is_valid(call["arguments"])
    except (SchemaError, Unresolvable, RecursionError):
        return False
