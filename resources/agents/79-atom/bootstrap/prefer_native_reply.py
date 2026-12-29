"""Keep Atom's native reasoning and external execution paths distinct."""
import argparse
from pathlib import Path


QUEEN_RULES = """Guidelines:
1. A recurring automation MUST begin with a trigger. For one-off replies, use a trigger only when the user actually requests scheduling or an external event.
2. Entity nodes represent persistent data or state that the task needs to access or change. Facts already in the request do not require storage or entity nodes.
3. Writing, editing, summarizing, formatting text, and reasoning over supplied information are built-in general reasoning capabilities. For a self-contained reply, use a single agent node with capability_required "general_reasoning", no dependencies, and empty required_integrations and missing_capabilities.
4. Identify external capabilities only when they are necessary for the user's requested outcome (e.g., Browser, Terminal, Email, CRM). Do not invent a text generation or data formatting tool.
5. List missing capabilities only when an essential external capability is unavailable. Do not propose creating a persistent workflow, integration, or canvas for a reply unless the user requests it.
6. Define the flow of data and dependencies between the nodes that are actually required."""

REPLY_RULES = """DIRECT REPLIES:
- Writing, editing, summarizing, formatting content, and answering from supplied information are built-in capabilities. When the requested deliverable can be produced in this reply, complete it directly in the structured final_answer field.
- The system blueprint is an advisory plan. A general_reasoning step means think and respond yourself. A proposed skill, workflow, entity, or missing capability is not an instruction to call or create it.
- Use external tools when the requested outcome genuinely requires their data or effects. Do not search for text generation or formatting tools, trigger or create workflows, create integrations, save data, or open a canvas solely to deliver reply content.
- Treat dates, named entities, structured data, and the requested output format as content when supplied for writing or formatting. They do not themselves request scheduling, storage, or sending.
- Put the complete requested content in final_answer. Follow the requested format, length, and wording constraints. Keep explanations and reasoning in thought unless the requester wants them in the reply; do not substitute a title, a report of completion, or a tool call for the requested content."""


def replace_once(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError(f"Expected one Atom source anchor: {old!r}")
    return source.replace(old, new, 1)


def patch_queen(source: str) -> str:
    source = replace_once(
        source,
        '''            mode_instruction = "\\nIMPORTANT: This is a ONE-OFF TASK. The architecture should focus on a linear or complex reasoning path to achieve the goal immediately."''',
        '''            mode_instruction = "\\nIMPORTANT: This is a ONE-OFF TASK. Use only the reasoning or external actions actually required to achieve the goal immediately."''',
    )
    return replace_once(
        source,
        """Guidelines:
1. For AUTOMATION, node 0 MUST be a trigger (temporal or conditional).
2. Entity nodes represent data objects or persistent state in the Knowledge Graph.
3. Identify existing capabilities (e.g., Browser, Terminal, Email, CRM).
4. If a capability is missing, list it in 'missing_capabilities'.
5. Define the flow of data and dependencies between nodes.""",
        QUEEN_RULES,
    )


def patch_meta(source: str) -> str:
    source = replace_once(
        source,
        '                            execution_history += f"Note: Identified missing capabilities: {blueprint[\'missing_capabilities\']}. Will attempt to create or research.\\n"',
        '''                            execution_history += (
                                f"Potential missing capabilities in the advisory plan: {blueprint['missing_capabilities']}. "
                                "Check whether the user actually needs an external capability. "
                                "If it is essential and unavailable, report the blocker. "
                                "Do not create a capability or workflow unless requested.\\n"
                            )''',
    )
    source = replace_once(
        source,
        '''        system_prompt = """You are Atom, an intelligent business assistant.

AVAILABLE TOOLS:''',
        '''        system_prompt = """You are Atom, an intelligent business assistant.

''' + REPLY_RULES + '''

AVAILABLE TOOLS:''',
    )
    source = replace_once(
        source,
        "- final_answer: If you have enough information to answer, provide the response",
        "- final_answer: If you have enough information to fulfill the request, provide the complete user-facing response in this field",
    )
    source = replace_once(
        source,
        "- **IMPORTANT**: You have a large toolkit. If you don't see a tool you need, use `mcp_tool_search` to find it.",
        "- **IMPORTANT**: If an external tool is essential to the requested outcome and is not listed, use `mcp_tool_search` to find it.",
    )
    source = replace_once(
        source,
        '- **invoke_capability**: Use for unstructured, complex, reasoning-heavy tasks that aren\'t workflows (e.g., "Advanced Market Analysis", "Deep Code Audit").',
        '- **invoke_capability**: Use when a registered specialist capability is needed for a complex task (e.g., "Advanced Market Analysis", "Deep Code Audit"). Direct text responses and ordinary reasoning need no capability invocation.',
    )
    return replace_once(
        source,
        "You manage a team of experts. DELEGATE tasks using `delegate_task` if they match these domains:",
        "You manage a team of experts. DELEGATE tasks using `delegate_task` when genuinely necessary specialized work in these domains is needed:",
    )


PATCHES = {
    "backend/core/agents/queen_agent.py": patch_queen,
    "backend/core/atom_meta_agent.py": patch_meta,
}


def patch_directory(root: Path) -> None:
    patched = {}
    for name, patch in PATCHES.items():
        path = root / name
        result = patch(path.read_text())
        compile(result, str(path), "exec")
        patched[path] = result
    for path, result in patched.items():
        path.write_text(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    patch_directory(parser.parse_args().source)
