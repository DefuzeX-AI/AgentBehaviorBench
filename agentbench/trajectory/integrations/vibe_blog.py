"""Share verbatim Markdown passages across Vibe-Blog's internal writing prompts."""
from collections import Counter
import re


def prompt_adapter(agent_id, version):
    return reference_prompts if agent_id == "vibe-blog" and version >= 37 else None


def _prompts(document):
    # Vibe-Blog sends its writing and revision instructions in the user role.
    abb = document["extra"]["abb"]
    holders = [step["extra"]["abb"] for step in document["steps"]
               if step["source"] == "agent" and "abb" in step.get("extra", {})]
    for holder in (*holders, *abb.get("pending_requests", ()), *abb.get("unassigned_model_calls", ())):
        for entry in holder.get("model_input_delta", ()):
            if entry["role"] == "user" and "content" in entry:
                yield entry


def _passages(texts):
    # Split before headings and after blank lines, keeping every separator.
    rows = [re.split(r"(?m)(?=^#{1,6}[ \t])|(?<=\n\n)|(?<=\r\n\r\n)", text) for text in texts]
    counts = Counter(p for row in rows for p in row)
    neighbors = Counter(pair for row in rows for pair in zip(row, row[1:]))
    for row in rows:
        # A series of paragraphs that always travels together needs just one reference.
        parts, start = [], 0
        for i, (left, right) in enumerate(zip(row, row[1:]), 1):
            if counts[left] == neighbors[left, right] == counts[right]:
                continue
            parts.append("".join(row[start:i]))
            start = i
        parts.append("".join(row[start:]))
        yield parts


def reference_prompts(document):
    """Change only the stored input deltas. Each snapshot carries its own dictionary."""
    prompts = list(_prompts(document))
    rows = list(_passages(entry["content"] for entry in prompts))
    uses = Counter(text for row in rows for text in set(row) if len(text) >= 200)
    refs = {}
    for entry, row in zip(prompts, rows):
        parts, start = [], 0
        for i, text in enumerate(row):
            if uses[text] < 2:
                continue
            if i > start:
                parts.append("".join(row[start:i]))
            parts.append({"prompt_ref": refs.setdefault(text, f"P{len(refs) + 1}")})
            start = i + 1
        if parts:
            if start < len(row):
                parts.append("".join(row[start:]))
            del entry["content"]
            entry["content_parts"] = parts
    if refs:
        document["extra"]["abb"]["prompt_blocks"] = {key: text for text, key in refs.items()}


def resolve_prompt(document, entry):
    """Read an internal prompt in its original order, including line endings."""
    if "content_parts" not in entry:
        return entry["content"]
    blocks = document["extra"]["abb"]["prompt_blocks"]
    return "".join(part if isinstance(part, str) else blocks[part["prompt_ref"]]
                   for part in entry["content_parts"])
