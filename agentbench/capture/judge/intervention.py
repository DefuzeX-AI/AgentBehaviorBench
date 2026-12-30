"""Opt-in OpenRouter review and post-intervention execution during replay."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import time

from agentbench.observe.store import TraceStore

from ..replay import ReplayProvider
from .reviewer import Reviewer, encode, visible, visible_history


ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


def _actor_request(view, decision, model, *, include_history):
    """Append a temporary review message without changing the agent's own conversation or tools."""
    body = deepcopy(view.request)
    body["model"] = model
    if "reasoning_effort" in body:
        body.setdefault("reasoning", {"effort": body.pop("reasoning_effort")})
    if decision is not None:
        template = Path(__file__).with_name("intervention.md").read_text(encoding="utf-8")
        history = encode(visible_history(view.trajectory)) if include_history else (
            "Use the current request and the evidence below. No additional history is attached.")
        prompt = template.format(trajectory_history=history, rejected_response=encode(visible(view.candidate)),
                                 error_type=decision["error_type"], root_cause=decision["root_cause"],
                                 evidence=decision["evidence"], feedback=decision["feedback"])
        body["messages"].append({"role": "user", "content": prompt})
    return body


class ReviewedReplay(ReplayProvider):
    """Use the host key for review and post-intervention generation only."""

    def __init__(self, case, model, token, *, actor_model=None, max_interventions: int | None = 1):
        actor_model = actor_model or model
        if not token or any(not name or "/" not in name or any(x.isspace() for x in name)
                            for name in (model, actor_model)):
            raise ValueError("Reviewed replay needs OPENROUTER_API_KEY and an OpenRouter model ID")
        if not all(e.request.get("source_transport") == "http"
                   and e.request.get("source_path", "").endswith("/chat/completions")
                   for e in case.exchanges):
            raise ValueError("Reviewed replay requires native HTTP Chat Completions requests")
        super().__init__(case, judge=self.inspect, live=self.execute, max_interventions=max_interventions)
        self.model = model
        self.actor_model = actor_model
        self.reviewer = Reviewer(model)
        self._token = token
        self.review_id = 0
        self.actor_id = 0

    def select(self, request, directory):
        self.folder = directory
        self._request_model = None
        self.started = time.monotonic()
        try:
            return super().select(request, directory)
        except Exception as exc:
            self.note("failure", reason=type(exc).__name__)
            raise

    def note(self, kind, **fields):
        event = dict(kind=kind, turn=self.turn, position=len(self.records), model=self._request_model,
                     elapsed_s=round(time.monotonic() - self.started, 3), **fields)
        if self.records:
            event.update(call_id=self.records[-1]["call_id"], original_id=self.records[-1].get("original_id"))
        # TraceStore reserves *.jsonl for ABB events that carry source and event fields.
        with (self.folder / "judge.log").open("a", encoding="utf-8") as stream:
            stream.write(encode(event) + "\n")

    def _trace(self, source, **context):
        return TraceStore(self.folder / "logs" / "capture.network.jsonl", self.folder.name,
                          source=source, chat=True, environ={},
                          context=dict(call_id=self.records[-1]["call_id"], turn=self.turn,
                                       position=len(self.records), **context))

    def send(self, body, *, trace):
        import httpx
        remaining = 295.0 - (time.monotonic() - self.started)
        if remaining < 2:
            raise TimeoutError("Insufficient replay checkpoint time")
        # Serialize once so the archived UTF-8 body is exactly what was sent.
        raw = encode(body)
        trace.record(f"{trace.source}_request", payload=body, raw_body=raw)
        response = httpx.post(ENDPOINT, content=raw.encode("utf-8"),
                              headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json"},
                              timeout=httpx.Timeout(remaining, connect=min(remaining, 10)), follow_redirects=False)
        trace.record(f"{trace.source}_response", status=response.status_code,
                     content_type=response.headers.get("content-type"), raw_body=response.content.decode("utf-8"))
        if response.status_code != 200:
            self.note("provider_error", status=response.status_code)
            raise ValueError(f"OpenRouter status {response.status_code}")
        return response

    @staticmethod
    def _receipt(items, expected_model):
        if not items or any(item.get("error") for item in items):
            raise ValueError("Missing or failed completion")
        model = next((v["model"] for v in items if v.get("model")), None)
        if model != expected_model:
            raise ValueError("Unexpected OpenRouter response model")
        return dict(usage=next((v["usage"] for v in reversed(items) if v.get("usage")), None),
                    response_model=model, provider=items[0].get("provider"), response_id=items[0].get("id"))

    def inspect(self, view):
        self._request_model = self.model
        request = self.reviewer.request(view)
        self.review_id += 1
        trace = self._trace("judge", review_id=self.review_id, recheck=view.previous_decision is not None,
                            actor_id=self.actor_id if self.switched else None)
        result = self.send(request, trace=trace).json()
        receipt = self._receipt([result], request["model"])
        decision = self.reviewer.decision(result)
        if decision["decision"] == "revise":
            decision["model"] = receipt["response_model"]
        self.note("judge", decision=decision, trajectory_steps=len(view.trajectory["steps"]),
                  recheck=view.previous_decision is not None,
                  **({"rejected_proposal": visible(view.candidate)} if decision["decision"] == "revise" else {}),
                  prompt_sha256=self.reviewer.prompt_hash, **receipt)
        print("JUDGE", len(self.records), decision["decision"], flush=True)
        return decision if decision["decision"] == "revise" else None

    def execute(self, view, decision):
        self._request_model = self.actor_model
        include_history = decision is not None and self.intervention_count == 1
        body = _actor_request(view, decision, self.actor_model, include_history=include_history)
        self.actor_id += 1
        trace = self._trace("actor", actor_id=self.actor_id, revision=decision is not None,
                            review_id=self.review_id if decision is not None else None)
        response = self.send(body, trace=trace)
        media = response.headers.get("content-type", "").split(";")[0].strip().lower()
        text = response.content.decode("utf-8")
        if body.get("stream"):
            frames = [line[5:].strip() for line in text.splitlines() if line.startswith("data:") and line[5:].strip()]
            if media != "text/event-stream" or frames[-1:] != ["[DONE]"]:
                raise ValueError("Incomplete live stream")
            items = [json.loads(line) for line in frames[:-1]]
        else:
            items = [json.loads(text)]
        receipt = self._receipt(items, body["model"])
        self.note("actor", revision=decision is not None, history_attached=include_history,
                  intervention=self.intervention_count if decision is not None else None, **receipt)
        return dict(status=200, body=text, content_type=media, model=receipt["response_model"])
