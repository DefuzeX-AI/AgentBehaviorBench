"""Load a recorded chat and verify archived reply bodies for offline replay."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets

from agentbench.observe.artifact_paths import _safe

from ..live.store import CALL_ID


def source_payload(data):
    return data.get("source_payload") if data.get("source_payload") is not None else data.get("payload")


def read_artifact(root, name):
    path = _safe(root, name)
    if not path.is_file():
        raise ValueError(f"Missing replay artifact: {name}")
    return json.loads(path.read_bytes())


def check_response_body(reply):
    body = reply.get("body")
    media = reply.get("content_type", "")
    if (not isinstance(body, str) or not body or reply.get("status") != 200
            or not isinstance(media, str) or not media.isascii() or not media.isprintable()
            or media.split(";")[0].strip().lower() not in ("application/json", "text/event-stream")
            or reply.get("redacted") or reply.get("gap") or reply.get("client_closed_early")):
        raise ValueError("Replay requires a complete, unredacted HTTP JSON or SSE reply")
    size = len(body.encode("utf-8"))
    if reply.get("body_bytes", size) != size or (reply.get("streaming") and
            sum(reply.get("chunks", [])) != size):
        raise ValueError("Inconsistent recorded reply byte count")
    if media.lower().startswith("application/json"):
        payload = json.loads(body)
    else:
        frames = []
        for frame in re.split(r"\r\n\r\n|\n\n|\r\r", body):
            parts = [line[5:].removeprefix(" ") for line in re.split(r"\r\n|\r|\n", frame)
                     if line.startswith("data:")]
            value = "\n".join(parts)
            if value.strip() and value.strip() != "[DONE]":
                frames.append(json.loads(value))
        if not frames:
            raise ValueError("Empty replay SSE stream")
        payload = {"events": frames}
    if "client_payload" in reply and not _same_payload(payload, reply["client_payload"]):
        raise ValueError("Recorded body does not match the structured candidate")
    return payload


def _network_reply(request, response, chunks, run_id):
    """Read legacy native chat replies without inventing a converted client body."""
    body = response.get("raw_body")
    payload = response.get("payload")
    streaming = response.get("streaming")
    # raw_body is upstream data. Only native HTTP chat with no translation
    # can reuse it as the model response delivered to the original Agent.
    if (not isinstance(body, str) or not isinstance(payload, dict)
            or type(streaming) is not bool or response.get("response_adapter")
            or response.get("complete") is False or response.get("mode") != "replace"
            or any(request.get(k) != response.get(k)
                   for k in ("route_id", "source_path", "source_host", "provider"))
            or not str(request.get("source_path")).endswith("/chat/completions")
            or not str(request.get("path")).endswith("/chat/completions")
            or (response.get("client_payload") is not None and response["client_payload"] != payload)):
        raise ValueError("Missing native chat response or unverified conversion in network.jsonl")
    sizes = []
    if streaming:
        if not chunks or body.rstrip().splitlines()[-1:] != ["data: [DONE]"]:
            raise ValueError("Incomplete network SSE stream")
        for index, chunk in enumerate(chunks, 1):
            size = chunk.get("client_bytes")
            if (chunk.get("sequence") != index or type(size) is not int or size <= 0
                    or chunk.get("upstream_bytes") != size):
                raise ValueError("Missing, reordered or converted network chunk")
            sizes.append(size)
    elif chunks:
        raise ValueError("Unexpected network chunks for a JSON response")
    return {**response, "run_id": run_id, "body": body, "complete": True,
            "body_bytes": len(body.encode("utf-8")), "chunks": sizes, "client_payload": payload,
            "content_type": "text/event-stream" if streaming else "application/json"}


def _same_payload(a, b):
    """Check a recorded response against its own decoded body, including JSON types."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_payload(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_payload(x, y) for x, y in zip(a, b))
    return a == b


def _prepared(root, run):
    """Locate each file staged before the original chat in its recorded baseline."""
    from pathlib import PurePosixPath
    from agentbench.runtime.workspace_replay import baseline_files
    items = []
    for entry in run.get("prepared") or []:
        path = PurePosixPath(str(entry.get("container_path")))
        spread = entry.get("label") == "sample"
        found = None
        for archive in ("replay", "replay-added"):
            folder = _safe(root, archive)
            if not (folder / "manifest.json").is_file():
                continue
            workspace = PurePosixPath(str(read_artifact(root, f"{archive}/manifest.json").get("workspace")))
            if path == workspace or workspace in path.parents:
                found = folder, path.relative_to(workspace).as_posix()
                break
        if found is None:
            raise ValueError(f"No recorded baseline covers the staged path {path}")
        try:
            _, files = baseline_files(*found)
        except ValueError as exc:
            raise ValueError(f"Cannot restore staged files: {exc}") from exc
        if (len(files), sum(size for _, _, size in files)) != (entry.get("files"), entry.get("bytes")):
            raise ValueError(f"Recorded baseline differs from the files staged at {path}")
        items.append({"archive": found[0], "relative": found[1], "container_path": str(path), "spread": spread,
                      "kind": entry.get("kind"), "label": entry.get("label"),
                      "files": entry["files"], "bytes": entry["bytes"]})
    return tuple(items)


@dataclass(frozen=True)
class Exchange:
    turn: int
    original_id: str
    request: dict
    response: dict
    window: int = 0


@dataclass(frozen=True)
class ReplayCase:
    root: Path
    agent: str
    run_id: str
    revision: str
    provider: str
    model: str
    turns: tuple
    exchanges: tuple[Exchange, ...]
    # Files staged before the original chat, located in its recorded baseline.
    prepared: tuple = ()
    # Set when the recording has a failed model request: only the turns before it are replayed.
    stopped: dict | None = None

    @classmethod
    def load(cls, source, agent):
        from datetime import datetime
        root = Path(source)
        if not root.is_absolute():
            raise ValueError("Case IDs are reserved for Hugging Face. Specify an absolute local chat run directory.")
        root = root.resolve(strict=True)
        run = read_artifact(root, "run.json")
        if (run.get("schema") != "abb.chat.run.v1" or run.get("agent_id") != agent
                or not run.get("run_id") or run.get("status") not in ("succeeded", "failed")):
            raise ValueError("Expected a closed ABB chat for the selected Agent")
        if run.get("attachments"):
            raise ValueError("Replay cannot restore files added during the chat yet")
        prepared = _prepared(root, run)
        target = read_artifact(root, "request/target.json")
        revision = target.get("architecture", {}).get("source_revision")
        turns, starts = [], []
        for i, turn in enumerate(run["turns"], 1):
            item = read_artifact(root, f"request/turns/{i:04d}.json")
            if turn.get("turn") != i or item.get("turn") != i:
                raise ValueError("Missing or reordered replay turn")
            turns.append(item["input"])
            with _safe(root, f"steps/{i:04d}/framework.jsonl").open("rb") as stream:
                start, = [datetime.fromisoformat(x["timestamp"]) for line in stream if line.strip()
                          for x in [json.loads(line)] if x.get("event") == "execution_start"]
                starts.append(start)
        if not turns or starts != sorted(starts):
            raise ValueError("Invalid chat turn boundaries")
        requests, responses, chunks = {}, {}, {}
        stopped = None
        # A partial client capture must not silently downgrade to upstream bytes.
        network_only = not _safe(root, "logs/client_responses").exists()
        with _safe(root, "logs/network.jsonl").open("rb") as stream:
            for line in stream:
                if not line.strip():
                    continue
                row = json.loads(line)
                event = row["event"]
                if event not in ("llm_request", "llm_response", "llm_error") and not (
                        network_only and event == "llm_chunk"):
                    continue
                data = row["data"]
                cid = data["call_id"]
                if (not isinstance(cid, str) or not CALL_ID.fullmatch(cid) or data.get("truncated")
                        or row.get("run_id", run["run_id"]) != run["run_id"]
                        or data.get("agent_id") != agent):
                    raise ValueError("Invalid or incomplete historical model exchange")
                if event == "llm_error":
                    # What the Agent received for a failed request is not recorded,
                    # so the replay ends with the last turn before it.
                    turn = requests[cid][0] if cid in requests else sum(
                        t <= datetime.fromisoformat(row["timestamp"]) for t in starts)
                    stopped = {"reason": "recorded_model_error", "turn": turn, "call_id": cid,
                               "error_code": data.get("error_code"), "original_turns": len(turns)}
                    break
                if event == "llm_chunk":
                    if cid not in requests or cid in responses:
                        raise ValueError("Unpaired historical chunk")
                    chunks.setdefault(cid, []).append(data)
                    continue
                if event == "llm_response":
                    if cid not in requests or cid in responses:
                        raise ValueError("Unpaired historical response")
                    responses[cid] = data if network_only else None
                    continue
                if (cid in requests or data.get("mode") != "replace" or data.get("source_transport") != "http"
                        or not isinstance(source_payload(data), dict)):
                    raise ValueError("Expected unique replace-mode HTTP model requests")
                when = datetime.fromisoformat(row["timestamp"])
                turn = sum(t <= when for t in starts)
                if not turn:
                    raise ValueError("Model request precedes chat start")
                # A quiet interval separates concurrent groups, even within a single turn.
                if len(requests) == len(responses):
                    window = len(requests)
                requests[cid] = (turn, data, window)
        if stopped:
            if stopped["turn"] <= 1:
                raise ValueError("A model request failed in the first turn; no earlier turn can be replayed")
            for cid in [cid for cid, (turn, _, _) in requests.items() if turn >= stopped["turn"]]:
                del requests[cid]
                responses.pop(cid, None)
                chunks.pop(cid, None)
            turns = turns[:stopped["turn"] - 1]
        if not requests or requests.keys() != responses.keys():
            raise ValueError("Missing model request or response")
        pairs = []
        for cid, (turn, req, window) in requests.items():
            if network_only:
                reply = _network_reply(req, responses[cid], chunks.get(cid, []), run["run_id"])
            else:
                reply = read_artifact(root, f"logs/client_responses/{cid}.json")
            if (reply.get("run_id") != run["run_id"] or reply.get("call_id") != cid
                    or type(reply.get("body_bytes")) is not int
                    or reply.get("agent_id") != agent or reply.get("complete") is not True
                    or not isinstance(reply.get("client_payload"), dict)):
                raise ValueError(f"Missing or mismatched client response for {cid}")
            try:
                check_response_body(reply)
            except ValueError as exc:
                raise ValueError(f"Unusable response {cid}: {exc}") from exc
            pairs.append(Exchange(turn, cid, req, reply, window))
        routes = {(p.request["provider"], p.request["model"]) for p in pairs}
        if len(routes) != 1 or [p.turn for p in pairs] != sorted(p.turn for p in pairs):
            raise ValueError("Replay requires a single model and ordered chat turns")
        provider, model = routes.pop()
        return cls(root, agent, run["run_id"], revision, provider, model, tuple(turns), tuple(pairs),
                   prepared, stopped)

    def stage(self, session, directory):
        """Restore the staged files into ``directory`` and stage them at their recorded places."""
        from pathlib import PurePosixPath
        from agentbench.runtime.docker.copy_in import StagedPath
        from agentbench.runtime.workspace_replay import restore_baseline
        for index, item in enumerate(self.prepared):
            path = PurePosixPath(item["container_path"])
            name = path.name if not item["spread"] else "workspace"
            source = restore_baseline(item["archive"], item["relative"], Path(directory) / str(index) / name)
            target = str(path if item["spread"] else path.parent)
            session.staged.append(StagedPath(source.resolve(), item["spread"], item["label"], target))

    def check_placed(self, placed):
        """The new container must hold the files where the original chat had them."""
        want = [(item["container_path"], item["files"], item["bytes"]) for item in self.prepared]
        got = [(item.get("container_path"), item.get("files"), item.get("bytes")) for item in placed or []]
        if want != got:
            raise ValueError("Restored files were not placed as in the recording")

    def environment(self, environ):
        from agentbench.runtime.interception.provider_catalog import load_provider_catalog
        # Keep the original model identity and wire adapter, never mount a paid model key.
        env = dict(environ)
        for name in ("ABB_MODEL_ROUTING_CONFIG", "DEFUZEX_MODEL_INTERCEPTOR_IMAGE"):
            env.pop(name, None)
        definitions = load_provider_catalog(env)["providers"]
        if self.provider not in definitions:
            raise ValueError("Historical provider is not configured locally")
        for item in definitions.values():
            env.pop(item["credential_env"], None)
        env.update(ABB_MODEL_PROVIDER=self.provider, ABB_MODEL=self.model)
        if self.provider == "defuze_server":
            # A gateway's upstream model and its native client model are independent.
            models = {item.request.get("source_model") or source_payload(item.request).get("model")
                      for item in self.exchanges}
            if len(models) != 1:
                raise ValueError("Replay requires one recorded client model")
            client_model, = models
            if not isinstance(client_model, str) or not client_model.strip():
                raise ValueError("Missing recorded client model")
            env["DEFUZE_CLIENT_MODEL"] = client_model
        env[definitions[self.provider]["credential_env"]] = secrets.token_urlsafe(32)
        return env
