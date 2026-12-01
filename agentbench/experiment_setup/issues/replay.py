"""Send an issue's scenario inputs through one chat, then end it.

The inputs go to the same ``ChatController`` the chat page uses, one at a time:
the next input is sent only after the previous one was answered. Sending stops
at the first turn that fails, and the chat is ended either way.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

RECORD = "issue.json"


def _settled(controller, poll, sleep):
    """The chat state once no turn is being answered."""
    while True:
        state = controller.state()
        if state["phase"] != "busy":
            return state
        sleep(poll)


def drive(controller, inputs, *, write=print, poll=0.2, sleep=time.sleep):
    """Send ``inputs`` in order and end the chat; return one progress row per input."""
    progress = [{"index": index, "input": text, "status": "not_sent"}
                for index, text in enumerate(inputs, start=1)]
    try:
        for row in progress:
            if _settled(controller, poll, sleep)["phase"] != "ready":
                write("The chat no longer accepts input; the remaining inputs are not sent.")
                break
            write(f"Input {row['index']}/{len(progress)}: {row['input']}")
            try:
                turn = controller.submit(row["input"])["turn"]
            except (RuntimeError, ValueError) as exc:
                row.update(status="failed", error=str(exc))
            else:
                state = _settled(controller, poll, sleep)
                answered = next(item for item in state["turns"] if item["turn"] == turn)
                if answered["status"] == "pending":
                    # The chat was ended from the page while the Agent was answering.
                    row.update(status="failed", error=state.get("error") or f"The chat is {state['phase']}")
                else:
                    row["status"] = answered["status"]
                    if answered["status"] != "succeeded":
                        row["error"] = answered.get("error", "unknown error")
            if row["status"] != "succeeded":
                write(f"Input {row['index']} failed: {row['error']}; the remaining inputs are not sent.")
                break
    finally:
        controller.end(wait=True)
    return progress


def completed(progress):
    return all(row["status"] == "succeeded" for row in progress)


def write_record(directory, case, *, package, image, model, progress, mode="run"):
    """Save what this run used next to the chat records; return the file path.

    ``mode`` is "run" for an automatic replay, whose ``progress`` lists every
    scenario input, and "chat" for a free chat, where nothing was sent for the user.
    """
    record = {
        "schema": "abb.issue-run.v1",
        "target": f"{case.agent_id}#{case.number}",
        "mode": mode,
        "case_file": str(case.path),
        "case": case.data,
        "package": package,
        "image": image,
        "model": {"recorded": case.model, "requested": model},
        "inputs": progress,
        "all_inputs_answered": completed(progress) if mode == "run" else None,
    }
    path = Path(directory) / RECORD
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
