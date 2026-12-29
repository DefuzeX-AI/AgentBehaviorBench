"""Read only already-posted chat turns and complete evidence rows."""
import json
from pathlib import Path

from agentbench.observe.artifact_paths import SESSION_OUTPUT, artifact_file

_STARTUP = ("request/target.json", "run.json")
_TURN_FILES = ("input.json", "request.json", "result.json")


class EvidenceTail:
    def __init__(self, directory):
        self.root = Path(directory)
        self.positions = {}
        self.signatures = {}
        self.folders = {SESSION_OUTPUT}
        self.completed = set()

    def turn(self, number):
        self.folders.add(f"steps/{number:04d}")
        self.signatures.pop("run.json", None)

    def turn_end(self, number):
        """The worker has acknowledged this turn and closed its request and result."""
        folder = f"steps/{number:04d}"
        if folder in self.folders:
            self.completed.add(folder)

    def metadata(self, trace, failure, *, final=False):
        # Opening a file during atomic replacement can block the producer.
        # Only consume stable turn records here. Session summaries and status
        # may still change after a turn ends and must wait for worker shutdown.
        changed = False
        if final:
            names = [*_STARTUP, "otel/status.json"]
            names.extend(f"{folder}/acp-summary.json" for folder in sorted(self.folders))
            folders = self.folders - {SESSION_OUTPUT}
        elif self.folders == {SESSION_OUTPUT}:
            names = [name for name in _STARTUP if name not in self.signatures]
            folders = ()
        else:
            names = []
            folders = self.completed
        for folder in sorted(folders):
            names.extend(f"{folder}/{file}" for file in _TURN_FILES)
        self.completed.clear()
        for name in names:
            if name == "request/target.json" and name in self.signatures:
                continue  # The first published target is frozen for this run.
            try:
                path = artifact_file(self.root, name)
                stat = path.stat()
                signature = stat.st_ino, stat.st_mtime_ns, stat.st_size
                if self.signatures.get(name) == signature:
                    continue
                value = json.loads(path.read_bytes())
                if not isinstance(value, dict):
                    raise ValueError("Invalid evidence object")
                if name == "request/target.json":
                    trace.target = value
                elif name == "otel/status.json":
                    trace.profile = value.get("profile")
                elif name == "run.json":
                    if (value.get("run_id") not in (None, trace.run_id)
                            or value.get("agent_id") not in (None, trace.agent_id)):
                        raise ValueError("Mismatched run identity")
                    if "turns" in value:
                        value["turns"] = [item for item in value["turns"] if isinstance(item, dict)
                                          and type(item.get("turn")) is int
                                          and f"steps/{item['turn']:04d}" in self.folders]
                    trace.run = {**value, "run_id": trace.run_id, "agent_id": trace.agent_id}
                else:
                    trace.artifacts[name] = value
                self.signatures[name] = signature
                changed = True
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError) as exc:
                failure(exc, "read_metadata", name)
        return changed

    def poll(self, trace, failure, *, final=False):
        changed = self.metadata(trace, failure, final=final)
        # ACP notifications and framework callbacks can arrive after the next
        # mailbox post. Keep every posted folder active until the worker exits.
        names = [f"{folder}/{filename}" for folder in sorted(self.folders)
                 for filename in ("framework.jsonl", "acp-events.jsonl")]
        for name in [*names, "otel/spans.jsonl"]:
            offset, line = self.positions.get(name, (0, 0))
            try:
                path = artifact_file(self.root, name)
                with path.open("rb") as stream:
                    stream.seek(offset)
                    while raw := stream.readline():
                        if not raw.endswith(b"\n") and not final:
                            break
                        line += 1
                        self.positions[name] = (stream.tell(), line)
                        if not raw.strip():
                            continue
                        try:
                            row = json.loads(raw)
                            if not isinstance(row, dict):
                                raise ValueError("Invalid event")
                            if trace.event(row, file=name, line=line) is not False:
                                changed = True
                        except (ValueError, TypeError, KeyError, AttributeError) as exc:
                            failure(exc, "read_event", name)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                failure(exc, "read_evidence", name)
        return changed
