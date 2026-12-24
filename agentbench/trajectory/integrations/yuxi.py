"""Yuxi exports LangChain text and reasoning as typed content blocks."""


def generation_adapter(agent_id, version):
    return split_content if version >= 21 and agent_id == "yuxi" else None


def split_content(output):
    blocks = output.get("text")
    if not isinstance(blocks, list) or not blocks:
        return output
    visible, reasoning = [], []
    for block in blocks:
        if not isinstance(block, dict):
            return output
        kind = block.get("type")
        if kind not in ("text", "reasoning") or not isinstance(block.get(kind), str):
            return output
        (visible if kind == "text" else reasoning).append(block[kind])
    thought = "".join(reasoning)
    if thought and output.get("reasoning") and thought != output["reasoning"]:
        return output
    return {**output, "text": "".join(visible), "reasoning": thought or output.get("reasoning")}
