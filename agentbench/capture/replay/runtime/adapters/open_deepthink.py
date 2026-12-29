"""Restore QNN word draws while the seed response is still replayed."""
import json
from pathlib import Path
import random


STATE = "replay-words.json"


class Adapter:
    """Publish just the two sampling fields before releasing a reply."""

    def __init__(self, source, inputs):
        self.source = source
        self.state = inputs / STATE
        self.previous = None

    def before_delivery(self, turn, switched):
        from agentbench.capture.replay.case import read_artifact
        from agentbench.runtime.agentcontainer import mailbox

        if self.previous == (turn, switched):
            return
        words = None
        result = f"steps/{mailbox.turn_name(turn)}/result.json"
        if not switched and (self.source / result).is_file():
            raw = read_artifact(self.source, result).get("raw_output")
            if isinstance(raw, dict) and raw.get("seed_pool") and raw.get("column_guiding_words"):
                words = {key: raw[key] for key in ("seed_pool", "column_guiding_words")}
        mailbox.post(self.state, words)
        self.previous = (turn, switched)


class WordDraws:
    """Local replacement for the QNN pipeline's two random operations."""

    def __init__(self, state):
        self.state = state
        self.groups = None

    def shuffle(self, pool):
        # The seed model call completes before the native pipeline shuffles.
        recorded = json.loads(self.state.read_bytes())
        if recorded is None:
            self.groups = None
            return random.shuffle(pool)
        pool[:] = recorded["seed_pool"]
        self.groups = iter(recorded["column_guiding_words"])

    def sample(self, pool, size):
        if self.groups is None:
            return random.sample(pool, size)
        return next(self.groups).split()


if __name__ == "__main__":
    import runpy
    import sys
    from deepthink.qnn import pipeline

    # Only this module in this worker uses the replay draws. Keep Python's
    # random module and the upstream files intact.
    pipeline.random = WordDraws(Path(__file__).with_name(STATE))
    runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)
