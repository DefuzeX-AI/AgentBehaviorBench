"""Forward only Aster's persisted assistant messages, without reading wire traffic."""
import json
import os
import subprocess


def watch(child, home):
    offsets = {}
    while True:
        try:
            child.wait(timeout=0.05)
            ended = True
        except subprocess.TimeoutExpired:
            ended = False
        for path in (home / ".local/share/aster/sessions").glob("*/*.jsonl"):
            if path.is_symlink() or not path.resolve().is_relative_to(home):
                continue
            try:
                with path.open("rb") as stream:
                    stream.seek(offsets.get(path, 0))
                    while line := stream.readline():
                        if not line.endswith(b"\n"):
                            break
                        offsets[path] = stream.tell()
                        try:
                            item = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(item, dict) and item.get("type") == "message" and item.get("role") == "assistant":
                            record = {key: item.get(key) for key in ("ts", "content", "tool_calls", "usage")}
                            record["session"] = path.stem
                            os.write(2, ("\nABB_ASTER_MESSAGE " + json.dumps(record) + "\n").encode())
            except OSError:
                continue
        if ended:
            return child.returncode
