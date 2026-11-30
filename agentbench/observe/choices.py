"""Options an Agent offered the user, read from the chat trajectory.

An Agent offers a choice by calling a clarification tool with a question and a
list of option strings. The terminal chat and the chat page read the same ATIF
steps with the same rule; ``web/src/chat/chatModel.js`` holds the page's copy,
and a test keeps both tool lists equal.

To support another Agent, add the name of its clarification tool to
``CLARIFICATION_TOOLS`` here and in ``chatModel.js``. The call must carry
``question`` (text) and ``options`` (a list of text); a call with ``fields``
asks for a form, which neither interface renders as options. The chat page can
render such forms through an Agent-specific adapter under ``web/src/chat/ui/``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CLARIFICATION_TOOLS = ("ask_clarification",)

_TURN_EVIDENCE = re.compile(r"^steps/(\d+)/(?:input|request)\.json$")


@dataclass(frozen=True, slots=True)
class Choice:
    question: str
    options: tuple[str, ...]
    context: str = ""


def mailbox_turn(step):
    """The chat turn a user step belongs to, from its recorded mailbox file."""
    evidence = ((step.get("extra") or {}).get("abb") or {}).get("evidence") or ()
    for reference in evidence:
        match = _TURN_EVIDENCE.match(str((reference or {}).get("file") or ""))
        if match:
            return int(match.group(1))
    return None


def _offered(step):
    calls = step.get("tool_calls") or []
    if len(calls) != 1 or calls[0].get("function_name") not in CLARIFICATION_TOOLS:
        return None
    args = calls[0].get("arguments")
    if not isinstance(args, dict):
        return None
    question, options = args.get("question"), args.get("options")
    if not isinstance(question, str) or not question.strip() or args.get("fields"):
        return None
    if not isinstance(options, list) or not options:
        return None
    if not all(isinstance(option, str) and option.strip() for option in options):
        return None
    context = args.get("context")
    return Choice(question, tuple(dict.fromkeys(options)), context if isinstance(context, str) else "")


def _model_steps(document):
    """Yield (turn, step) for every model call that follows a mailbox turn."""
    turn = None
    for step in (document or {}).get("steps") or ():
        if step.get("source") == "user":
            turn = mailbox_turn(step)
        elif turn and step.get("source") == "agent" and step.get("llm_call_count"):
            yield turn, step


def clarification_choices(document):
    """Map each turn whose last model call asked the user to choose to its options."""
    choices = {}
    for turn, step in _model_steps(document):
        choices.pop(turn, None)
        choice = _offered(step)
        if choice is not None:
            choices[turn] = choice
    return choices


def turn_settled(document, turn):
    """Whether the trajectory already shows how ``turn`` ended.

    Trace batches can reach the host after the turn's result. The turn's last
    model call is known once it either answers without a tool call or offers
    options; a pending tool call means more of the trace is still on its way.
    """
    last = None
    for number, step in _model_steps(document):
        if number == turn:
            last = step
    return last is not None and (not last.get("tool_calls") or _offered(last) is not None)
