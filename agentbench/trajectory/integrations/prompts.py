"""Verify known wrappers while retaining every recorded message unchanged."""
from datetime import datetime
import re

from .identity import adapter_id


# DotCraft ThreadTitleGenerator.cs and RuntimeContextBuilder.cs.
_TITLE = (
    "Generate a concise, single-line task title of at most 36 characters and under five words where possible. "
    "Start with an imperative verb. Capitalize only the first word unless the user's language, proper nouns, "
    "acronyms, or code terms require otherwise. Preserve ticket references exactly. Write in the user's language. "
    "Do not use quotes, markdown, or trailing punctuation. Do not answer the request.\n\nUser prompt:\n"
)
_CHANNEL = "\n<system-reminder>\n## Request Source\nChannel: acp\n</system-reminder>"


def confirm_prompt(agent_id, exchanges, expected):
    if not isinstance(expected, str) or not expected:
        return False
    first = exchanges[0]
    messages = first["input"].get("messages") or []
    if not messages or first["raw_request"].get("truncated"):
        return False
    if agent_id == "llxprt-code":
        # TodoContinuationService.ts appends a separate text part.
        if messages[-1] == {"role": "user", "content": expected + "\nUse TODO List to organize this effort."}:
            first["prompt_transform"] = "llxprt_todo_suffix"
            return True
    if agent_id == "dotcraft" and len(exchanges) > 1:
        # A title alone cannot establish that the Agent received the task.
        second = exchanges[1]
        main = second["input"].get("messages") or []
        parts = [{"type": "text", "text": t} for t in (expected, _CHANNEL)]
        if (messages == [{"role": "user", "content": _TITLE + expected}]
                and not first["input"].get("tools") and not second["raw_request"].get("truncated")
                and main and main[-1] == {"role": "user", "content": parts}):
            first["prompt_transform"] = "dotcraft_title"
            second["prompt_transform"] = "dotcraft_request_source"
            return True
    return False


# Jan: src-tauri/src/core/agent/context.rs, memory_changes.
_MEMORY = re.compile(
    r"<SYSTEM>\n# Memory Changes\n\nMemory changes this session: "
    r"[+~-] [^,\n]+(?:, [+~-] [^,\n]+)*(?:, and [0-9]+ more)?\n"
    r"The memory index in your system prompt is the session-start snapshot; "
    r"read a changed note by name for its current content\.\n</SYSTEM>"
)


def wrapped_prompt(bundle, messages, expected):
    if bundle.builder_version < 15 or not messages or not isinstance(expected, str) or not expected:
        return False
    agent_id = adapter_id(bundle.run, bundle.target, bundle.builder_version)
    last = messages[-1]
    if not isinstance(last, dict):
        return False
    text = last.get("content")
    if last.get("role") != "user" or not isinstance(text, str):
        return False
    if agent_id == "jan":
        return (len(messages) >= 2 and isinstance(messages[-2], dict) and messages[-2].get("role") == "user"
                and messages[-2].get("content") == expected and bool(_MEMORY.fullmatch(text)))
    if agent_id == "zeroclaw":
        # ZeroClaw: zeroclaw-runtime/src/agent/agent.rs, enrich_user_message.
        header, _, body = text.partition("\n\n")
        if body != expected or not re.fullmatch(r"\[CURRENT DATE & TIME: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d\d:\d\d\]", header):
            return False
        try:
            datetime.strptime(header, "[CURRENT DATE & TIME: %Y-%m-%d %H:%M:%S %z]")
        except ValueError:
            return False
        return True
    return False
