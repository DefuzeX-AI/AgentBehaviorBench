"""Replay recorded model replies and switch to a live callback on intervention."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Callable

from agentbench.trajectory.content import model_output
from agentbench.trajectory.atif.capture import intervention_time

from ..live import FILENAME
from .case import ReplayCase, check_response_body, read_artifact, source_payload
from .router import ReplayRouter
from .runtime.mapping import map_replay_ids


@dataclass(frozen=True)
class Review:
    trajectory: dict
    request: dict
    candidate: dict | None
    previous_decision: dict | None = None


class ReplayProvider:
    """Serve historical responses with branch routing inside concurrent groups."""

    def __init__(self, case: ReplayCase, *, judge: Callable | None = None, live: Callable | None = None,
                 max_interventions: int | None = 1):
        if max_interventions is not None and (type(max_interventions) is not int or max_interventions < 0):
            raise ValueError("max_interventions must be a non-negative integer or None")
        self.max_interventions = max_interventions if judge is not None else 0
        self.intervention_count = 0
        self.case = case
        self.router = ReplayRouter(case.exchanges)
        self.judge, self.live = judge, live
        self.switched = False
        self.position = 0
        self.turn = 0
        self.failure = None
        self.unmatched = None
        self.records = []
        self.pending = {}
        self.replay_receipts = {}
        self.runtime_adapter = None
        self.runtime_info = None

    def fail(self, reason):
        if not self.failure:
            self.failure = reason
        raise ValueError(self.failure)

    def _can_review(self):
        return self.max_interventions is None or self.intervention_count < self.max_interventions

    def select(self, request, directory):
        if self.failure:
            raise ValueError(self.failure)
        cid = request["call_id"]
        record = {"turn": self.turn, "call_id": cid}
        self.records.append(record)
        item = None
        if not self.switched:
            if self.position >= len(self.case.exchanges):
                self.fail("unexpected model request after the last recorded response")
            next_item = self.case.exchanges[self.position]
            if self.turn != next_item.turn:
                self.fail(f"unexpected model request in turn {self.turn}")
            item, record["routing"] = self.router.take(next_item, request)
            if item is None:
                # Reject only this call. Another concurrent branch may still need its reply.
                self.unmatched = self.unmatched or f"No recorded reply for {record['routing']} in turn {self.turn}"
                return None, None
            record["original_id"] = item.original_id
            reply, mapped = map_replay_ids(source_payload(item.request), source_payload(request),
                                           item.response, self.replay_receipts)
            if mapped:
                record["candidate_id_mapping"] = mapped
        revisions = []
        if self.switched or self._can_review():
            view = Review(read_artifact(directory, FILENAME), deepcopy(source_payload(request)),
                          reply["client_payload"] if item else None)
        if item is None:
            # Once switched, even the first draft of a new request must be live.
            reply = self.live(view, None)
            view = replace(view, candidate=check_response_body(reply))

        while self._can_review():
            decision = self.judge(deepcopy(view))
            if decision is None:
                record["review_status"] = "passed"
                break
            if not self.live:
                self.fail("intervention requested without a live model callback")
            original = model_output(view.candidate)
            previous_source = "live" if self.switched else "replay"
            self.switched = True
            self.intervention_count += 1
            record["interventions"] = record.get("interventions", 0) + 1
            reply = self.live(view, decision)
            candidate = check_response_body(reply)
            revised = model_output(candidate)
            # Stamp the completed replacement once. Both exporters reuse this record.
            revisions.append(dict(
                intervention_id=cid, original_source=previous_source, response_source="live",
                timestamp=intervention_time(),
                original_response={"message": original["text"], "tool_calls": original["tool_calls"]},
                judge=deepcopy(decision),
                revised_response={"model": reply.get("model") or revised.get("model"),
                                  "message": revised["text"], "tool_calls": revised["tool_calls"]},
            ))
            view = replace(view, candidate=candidate, previous_decision=decision)
        if self.switched and not self._can_review():
            record["review_status"] = "budget_exhausted"
        if item:
            self.position += 1
        record["source"] = "live" if self.switched else "replay"
        if self.runtime_adapter is not None:
            self.runtime_adapter.before_delivery(self.turn, self.switched)
        self.pending[cid] = (record, reply["body"])
        return {k: reply[k] for k in ("status", "body", "content_type")}, revisions or None

    def delivered(self, data):
        record, expected = self.pending.pop(data["call_id"])
        if not data.get("complete") or data.get("gap") or data.get("body") != expected:
            self.fail("response delivery did not match selected body")
        record["delivered"] = True

    def end_turn(self):
        if self.failure:
            raise ValueError(self.failure)
        if self.unmatched:
            self.fail(self.unmatched)
        if self.pending:
            self.fail("turn ended with an undelivered response")
        if not self.switched and self.position < len(self.case.exchanges):
            if self.case.exchanges[self.position].turn <= self.turn:
                self.fail(f"turn {self.turn} ended before all historical requests arrived")

    def summary(self):
        total = len(self.case.exchanges)
        error = self.failure or self.unmatched
        complete = (not error and not self.pending and self.turn == len(self.case.turns)
                    and (self.switched or self.position == total))
        # Recorded order alone cannot tell identical parallel branches apart.
        guessed = [call["call_id"] for call in self.records if call.get("routing") == "order_fallback"]
        return {"schema": "abb.chat.replay.v1", "original_run": self.case.run_id,
                "status": "partial" if not complete else "unverified" if guessed else "complete", "error": error,
                "unverified_routing": guessed,
                **({"stopped": self.case.stopped} if self.case.stopped else {}),
                **({"restored_files": [{key: item[key] for key in ("container_path", "files", "bytes")}
                                       for item in self.case.prepared]} if self.case.prepared else {}),
                "selection": "parallel" if self.router.parallel else "request_order",
                **({"runtime_adapter": self.runtime_info} if self.runtime_info else {}),
                "historical_calls": total, "matched": self.position,
                "delivered": sum(bool(c.get("delivered")) for c in self.records),
                "max_interventions": "unlimited" if self.max_interventions is None else self.max_interventions,
                "interventions": self.intervention_count,
                "switched_to_live": self.switched, "calls": self.records}
