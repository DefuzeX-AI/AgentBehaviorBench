import json
from copy import deepcopy
from dataclasses import replace

import pytest

from agentbench.capture.replay import ReplayCase, ReplayProvider
from agentbench.cli.main import build_parser


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) + "\n", encoding="utf8")


def bundle(root, *, network_only=False):
    turns = [{"turn": 1}, {"turn": 2}]
    save(root/"run.json", dict(schema="abb.chat.run.v1", status="succeeded", turns=turns, run_id="orig", agent_id="demo"))
    save(root/"request/target.json", {"architecture": {"source_revision": "r1"}})
    (root/"logs").mkdir(exist_ok=True)
    rows = []
    for i in (1, 2):
        ts = f"2026-01-01T00:00:0{i}+00:00"
        save(root/f"request/turns/{i:04d}.json", dict(turn=i, input=f"user {i}"))
        save(root/f"steps/{i:04d}/framework.jsonl", dict(event="execution_start", timestamp=ts))
        data = dict(agent_id="demo", call_id=f"old{i}", source_transport="http", mode="replace",
                    provider="openrouter", model="demo", source_path="/chat/completions", method="POST",
                    source_host="example.org", source_payload={"messages": [{"role": "user", "content": f"user {i}"}]})
        if network_only:
            data["source_payload"].update(stream=i == 1, reasoning_effort="none", model="original-client")
            data.update(path="/v1/chat/completions", source_model="original-client",
                        route_id="shared-openai-chat", provider="defuze_server")
            part = "delta" if i == 1 else "message"
            msg = {"choices": [{part: {"content": f"reply {i} 中文"}}]}
            body = json.dumps(msg, ensure_ascii=False)
            def emit(event, **fields):
                rows.append(json.dumps(dict(event=event, timestamp=ts, data={**data, **fields})))
            emit("llm_request")
            if i == 1:
                body = f"data: {body}\r\n\r\ndata: [DONE]\r\n\r\n"
                msg = {"events": [msg]}
                for j, size in enumerate((8, len(body.encode()) - 8), 1):
                    emit("llm_chunk", sequence=j, client_bytes=size, upstream_bytes=size)
            emit("llm_response", raw_body=body, status=200, streaming=i == 1, payload=msg)
            continue
        for event in ("llm_request", "llm_response"):
            rows.append(json.dumps(dict(event=event, timestamp=ts, data=data)))
        reply = {"choices": [{"message": {"content": f"hello {i}"}}]}
        body = json.dumps(reply)
        save(root/f"logs/client_responses/old{i}.json",
             dict(agent_id="demo", run_id="orig", call_id=f"old{i}", client_payload=reply, complete=True,
                  status=200, body=body, body_bytes=len(body.encode()), content_type="application/json"))
    (root/"logs/network.jsonl").write_text("\n".join(rows)+"\n", encoding="utf8")
    return ReplayCase.load(root, "demo")


def test_native_network_replay_without_client_files(tmp_path):
    case = bundle(tmp_path, network_only=True)
    provider = ReplayProvider(case)
    assert case.environment({"DEFUZE_CLIENT_MODEL": "other"})["DEFUZE_CLIENT_MODEL"] == "original-client"
    rows = [json.loads(line) for line in (tmp_path/"logs/network.jsonl").read_bytes().splitlines()]
    responses = [r["data"]["raw_body"] for r in rows if r["event"] == "llm_response"]
    for item, raw, media in zip(case.exchanges, responses, ["text/event-stream", "application/json"], strict=True):
        provider.turn = item.turn
        reply, change = provider.select(item.request, tmp_path)
        assert reply == dict(body=raw, content_type=media, status=200) and change is None
        provider.delivered(dict(reply, call_id=item.original_id, complete=True))
        provider.end_turn()
    assert provider.summary()["status"] == "complete" and not provider.switched
    assert not (tmp_path/"logs/client_responses").exists()


@pytest.mark.parametrize("index,change", [
    (1, {"sequence": 2}), (1, {"client_bytes": 7}), (2, {"client_bytes": 7, "upstream_bytes": 7}),
    (3, {"raw_body": "data: {}\n\n"}), (3, {"payload": {"events": []}}),
    (3, {"response_adapter": "translated"}), (3, {"truncated": True}), (3, {"redacted": True}),
    (3, {"client_payload": {"events": []}}), (3, {"status": 500}), (3, {"source_path": "/messages"}),
    (5, {"raw_body": None}), (5, {"client_closed_early": True}),
])
def test_network_rejects_incomplete_delivery(tmp_path, index, change):
    bundle(tmp_path, network_only=True)
    path = tmp_path/"logs/network.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    rows[index]["data"].update(change)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    with pytest.raises(ValueError):
        ReplayCase.load(tmp_path, "demo")


def test_chat_forms():
    parser = build_parser()
    assert parser.parse_args(["chat", "demo"]).capture is False
    assert parser.parse_args(["chat", "demo", "--capture"]).capture is True
    assert parser.parse_args(["/chat", "demo", "--capture", "case-id"]).capture == "case-id"
    assert parser.parse_args(["chat", "demo", "--capture", "/dir"]).judge_model is None
    assert parser.parse_args(["chat", "demo", "--capture", "/dir", "--judge-model", "a/b"]).judge_model == "a/b"
    with pytest.raises(ValueError, match="Hugging Face"):
        ReplayCase.load("case-id", "demo")


@pytest.mark.parametrize("options,settings,model,limit", [
    (["--judge-model", "test/flash"], "", "test/flash", 1),
    (["--judge-model", "test/flash", "--max-interventions", "0"], "", None, 0),
    (["--judge-model", "test/flash", "--max-interventions", "10"], "", "test/flash", 10),
    (["--judge-model", "test/flash", "--max-interventions", "unlimited"], "", "test/flash", None),
    ([], "ABB_REPLAY_JUDGE_MODEL=test/reviewer\nABB_REPLAY_MAX_INTERVENTIONS=10", None, 0),
    (["--judge"], "", "test/agent", 1),
    (["--judge"], "ABB_REPLAY_JUDGE_MODEL=${ABB_AGENT_RUN_MODEL}\nABB_REPLAY_MAX_INTERVENTIONS=1", "test/agent", 1),
    (["--judge"], "ABB_REPLAY_JUDGE_MODEL=test/reviewer\nABB_REPLAY_MAX_INTERVENTIONS=unlimited",
     "test/reviewer", None),
    (["--judge"], "ABB_REPLAY_MAX_INTERVENTIONS=0", None, 0),
    (["--judge-model", "test/override", "--max-interventions", "3"],
     "ABB_REPLAY_JUDGE_MODEL=test/reviewer\nABB_REPLAY_MAX_INTERVENTIONS=0", "test/override", 3),
])
def test_intervention_cli_dispatch(tmp_path, monkeypatch, options, settings, model, limit):
    from contextlib import nullcontext
    from agentbench.cli.features import chat
    from agentbench.capture import replay
    from agentbench.experiment_setup import chat as setup
    from agentbench.observe import catalog

    bundle(tmp_path)
    monkeypatch.setattr(chat, "use_utf8_for_redirected_io", lambda: None)
    env_file = tmp_path / "review.env"
    env_file.write_text("ABB_AGENT_RUN_MODEL=test/agent\n" + settings, encoding="utf-8")
    monkeypatch.setattr(chat.os, "environ", {} if limit == 0 else {"OPENROUTER_API_KEY": "test-only"})
    monkeypatch.setattr(catalog, "enabled_agents", lambda _: [])
    monkeypatch.setattr(catalog, "select_agent", lambda *args: None)
    monkeypatch.setattr(setup, "chat_agent", lambda *args, **kwargs: nullcontext(None))
    selected = []
    def offline(agent, provider, **kwargs):
        selected.append(provider)
        return {"status": "succeeded"}
    monkeypatch.setattr(replay, "run_replay", offline)
    argv = ["/chat", "demo", "--capture", str(tmp_path), "--env-file", str(env_file), *options]
    assert chat.execute(build_parser().parse_args(argv)) == 0
    assert selected[0].max_interventions == limit
    assert (selected[0].judge is None) == (limit == 0)
    assert getattr(selected[0], "model", None) == model
    assert getattr(selected[0], "actor_model", None) == ("test/agent" if model else None)


def test_invalid_intervention_flags_do_not_start_replay(monkeypatch):
    from agentbench.cli.features import chat
    monkeypatch.setattr(chat, "use_utf8_for_redirected_io", lambda: None)
    parser = build_parser()
    args = ["chat", "demo", "--capture", "/dir", "--max-interventions"]
    for value in ("-1", "1.5", "other"):
        with pytest.raises(SystemExit):
            parser.parse_args(args + [value])
    for value in ("10", "unlimited"):
        assert chat.execute(parser.parse_args(args + [value])) == 1


def test_judge_includes_error_types_file_in_every_review(tmp_path):
    from hashlib import sha256
    from pathlib import Path
    from agentbench.capture.judge import ReviewedReplay, reviewer
    from agentbench.capture.replay import Review

    catalog = Path(reviewer.__file__).with_name("error_types.md").read_text(encoding="utf-8").strip()
    p = ReviewedReplay(bundle(tmp_path, network_only=True), "test/flash", "placeholder")
    item = p.case.exchanges[0]
    view = Review({"steps": []}, item.request["source_payload"], item.response["client_payload"])
    first = p.reviewer.request(view)["messages"]
    recheck = p.reviewer.request(replace(view, previous_decision={"feedback": "check again"}))["messages"]
    assert first[0] == recheck[0]
    prompt = first[0]["content"]
    assert prompt.count(catalog) == 1
    assert "{error_types}" not in prompt
    assert p.reviewer.prompt_hash == sha256(prompt.encode("utf-8")).hexdigest()
    assert set(json.loads(first[1]["content"])) == {"current_request", "proposed_response", "trajectory_so_far"}
    assert set(json.loads(recheck[1]["content"])) == {"current_request", "proposed_response", "previous_review"}


@pytest.mark.parametrize("limit", ["max_tokens", "max_completion_tokens", "max_output_tokens"])
@pytest.mark.parametrize("body,finish", [(None, "length"), ("partial text", "length"), ("done", "stop")])
def test_judge_sees_actual_generation_limits_and_stop_evidence_on_every_review(limit, body, finish):
    from agentbench.capture.judge.reviewer import Reviewer
    from agentbench.capture.replay import Review

    usage = {"completion_tokens": 31, "completion_tokens_details": {"reasoning_tokens": 27}}
    payload = {"messages": [{"role": "user", "content": "test"}], limit: 31}
    candidate = {"choices": [{"message": {"content": body}, "finish_reason": finish}], "usage": usage}
    reviewer = Reviewer("provider/model")
    for prior in [None, {"decision": "revise", "feedback": "check"}]:
        request = reviewer.request(Review({"steps": []}, payload, candidate, prior))
        evidence = json.loads(request["messages"][-1]["content"])
        assert evidence["current_request"] == payload, "Dropped or changed actor output budget"
        assert evidence["proposed_response"] == {
            "content": body, "tool_calls": [], "finish_reason": finish, "usage": usage,
        }, "Judge must receive the original completion state, including empty and truncated replies"


@pytest.mark.parametrize("stream", [False, True])
def test_judge_omits_only_usage_billing_on_initial_review_and_recheck(stream):
    from agentbench.capture.judge.reviewer import Reviewer
    from agentbench.capture.replay import Review

    tokens = {"prompt_tokens": 23, "completion_tokens": 9, "total_tokens": 32,
              "prompt_tokens_details": {"cached_tokens": 8},
              "completion_tokens_details": {"reasoning_tokens": 2}}
    tokens.update(prompt_cache_hit_tokens=8, prompt_cache_miss_tokens=15)
    usage = dict(tokens, cost=0.02, is_byok=False, cost_details={"upstream_inference_cost": 0.02},
                 cost_source="provider", tariff="plan", tariff_period="off-peak", boundary_discount=False)
    text = '{"cost": 162, "cost_details": "proofreading"}'
    message = {"content": text}
    if stream:
        candidate = {"events": [{"choices": [{"delta": message, "finish_reason": "stop"}]},
                                {"choices": [], "usage": usage}]}
    else:
        candidate = {"choices": [{"message": message, "finish_reason": "stop"}], "usage": usage}
    original = deepcopy(candidate)
    reviewer = Reviewer("provider/model")
    request = {"messages": [{"role": "user", "content": text}], "max_completion_tokens": 128}
    for prior in (None, {"decision": "revise", "feedback": "check the cost"}):
        body = reviewer.request(Review({"steps": []}, request, candidate, prior))
        evidence = json.loads(body["messages"][-1]["content"])
        assert evidence["current_request"] == request
        assert evidence["proposed_response"] == {
            "content": text, "tool_calls": [], "finish_reason": "stop", "usage": tokens,
        }
        assert candidate == original


def test_judge_receives_streamed_tool_call_with_separate_final_usage():
    from agentbench.capture.judge.reviewer import Reviewer
    from agentbench.capture.replay import Review

    call = {"index": 0, "id": "t1", "function": {"name": "read", "arguments": '{"token":0}'}}
    usage = {"completion_tokens": 12, "prompt_tokens": 70}
    candidate = {"events": [
        {"choices": [{"delta": {"tool_calls": [call]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": usage},
    ]}
    request = Reviewer("provider/model").request(Review({"steps": []}, {"messages": []}, candidate))
    evidence = json.loads(request["messages"][-1]["content"])
    assert evidence["current_request"] == {"messages": []}
    assert evidence["proposed_response"] == {
        "content": "", "tool_calls": [{"id": "t1", "name": "read", "arguments": {"token": 0}}],
        "finish_reason": "tool_calls", "usage": usage,
    }


@pytest.mark.parametrize("status,raw", [(429, b'{"error": "token = 0"}\n'), (200, b'data: {"missing":"end"}\n\n')])
def test_actor_failure_keeps_exact_body_before_validation(tmp_path, monkeypatch, status, raw):
    import httpx
    from agentbench.capture.judge import ReviewedReplay

    case = bundle(tmp_path, network_only=True)
    p = ReviewedReplay(case, "test/flash", "placeholder", max_interventions=2)
    p.turn = 1
    save(tmp_path/"trajectory.live.atif.json", {"steps": []})
    p.judge = lambda _: dict(decision="revise", feedback="fix", error_type="type", root_cause="why", evidence="what")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(
        status, content=raw, headers={"content-type": "text/event-stream"}))
    with pytest.raises(ValueError, match="OpenRouter status|Incomplete live stream"):
        p.select(case.exchanges[0].request, tmp_path)
    capture = tmp_path/"logs/capture.network.jsonl"
    assert capture.exists(), "Actor failure must leave evidence before parsing the response"
    req, res = [json.loads(line) for line in capture.read_bytes().splitlines()]
    assert (req["event"], res["event"]) == ("actor_request", "actor_response")
    assert res["data"]["status"] == status
    assert res["data"]["raw_body"].encode() == raw


@pytest.mark.parametrize("draft", [None, "working on the last sentence"])
def test_truncated_actor_body_survives_rejection_and_reaches_reviewer(tmp_path, monkeypatch, draft):
    """Exercise the actual replay loop, including a rejected, never-delivered actor response."""
    import httpx
    from agentbench.capture.judge import ReviewedReplay

    provider = ReviewedReplay(bundle(tmp_path), "test/flash", "placeholder", max_interventions=3)
    provider.turn = 1
    save(tmp_path/"trajectory.live.atif.json", {"steps": []})
    request = deepcopy(provider.case.exchanges[0].request)
    request["source_payload"]["max_completion_tokens"] = 41
    usage = {"completion_tokens": 41, "completion_tokens_details": {"reasoning_tokens": 41 if draft is None else 34}}
    revise = dict(decision="revise", evidence="seen", root_cause="cause", error_type="type", feedback="fix")
    verdicts = iter([revise, revise, {"decision": "pass"}])
    drafts = iter([(draft, "length", usage), ("complete", "stop", {"completion_tokens": 9})])
    sent, received = [], []

    def post(url, **kwargs):
        sent.append(kwargs["content"])
        if "response_format" in json.loads(sent[-1]):
            content, finish, counts = json.dumps(next(verdicts)), "stop", {"completion_tokens": 17}
        else:
            content, finish, counts = next(drafts)
        raw = json.dumps(dict(model=provider.model, usage=dict(counts, cost=0.01, is_byok=True), choices=[
            dict(message={"content": content}, finish_reason=finish)
        ]), indent=2).encode() + b"\r\n"
        received.append(raw)
        return httpx.Response(200, content=raw, headers={"content-type": "application/json"})

    monkeypatch.setattr(httpx, "post", post)
    final, edits = provider.select(request, tmp_path)
    assert len(edits) == 2 and final["body"].encode() == received[-2]
    events = [json.loads(line) for line in (tmp_path/"logs/capture.network.jsonl").read_bytes().splitlines()]
    assert [e["source"] for e in events[::2]] == ["judge", "actor", "judge", "actor", "judge"]
    assert [e["data"]["raw_body"].encode() for e in events[::2]] == sent
    assert [e["data"]["raw_body"].encode() for e in events[1::2]] == received
    for i in (2, 6):
        actor_req, actor_res, review = (e["data"] for e in events[i:i+3])
        assert actor_req["actor_id"] == actor_res["actor_id"] == review["actor_id"]
        assert actor_req["review_id"] == events[i-2]["data"]["review_id"]
        body = json.loads(actor_res["raw_body"])
        assert body["usage"].pop("cost") == 0.01 and body["usage"].pop("is_byok") is True
        evidence = json.loads(review["payload"]["messages"][-1]["content"])
        assert evidence["current_request"]["max_completion_tokens"] == actor_req["payload"]["max_completion_tokens"] == 41
        assert evidence["proposed_response"] == {
            "content": body["choices"][0]["message"]["content"], "tool_calls": [],
            "finish_reason": body["choices"][0]["finish_reason"], "usage": body["usage"],
        }, f"Actor {actor_req['actor_id']} lost evidence before recheck"


def test_binary_review_decisions():
    from agentbench.capture.judge.reviewer import Reviewer
    def parse(decision):
        msg = {"content": json.dumps({"decision": decision})}
        return Reviewer.decision({"choices": [{"message": msg}]})
    assert parse("pass")["decision"] == "pass"
    with pytest.raises(ValueError, match="intervention evidence"):
        parse("revise")
    with pytest.raises(ValueError, match="pass or revise"):
        parse("other")


@pytest.mark.parametrize("limit", [2, 10, None])
def test_review_loop_rechecks_stream_and_preserves_current_tools(tmp_path, monkeypatch, limit):
    import httpx
    from agentbench.observe.store import summarize
    from agentbench.capture.judge import ReviewedReplay

    case = bundle(tmp_path / "original", network_only=True)
    output = tmp_path / "run"
    (output / "logs").mkdir(parents=True)
    p = ReviewedReplay(case, "test/pro", "placeholder", actor_model="test/flash", max_interventions=limit)
    snapshot = {
        "steps": [{"step_id": 1, "source": "user", "message": "history-marker"},
                  {"step_id": 2, "source": "agent", "extra": {"abb": {"marks": ["answer-key"]}},
                   "tool_calls": [{"tool_call_id": "t1", "function_name": "previous_tool", "arguments": {}}],
                   "observation": {"results": [{"source_call_id": "t1", "content": "receipt-marker"}]}}],
        "extra": {"abb": {"tool_sets": {"old": ["obsolete-schema"]}}},
        "subagent_trajectories": [{"steps": [{"source": "user", "message": "child-marker"}]}]}
    reviews, actors = [], []
    decisions = iter(["revise", "revise", "pass", "revise", "pass"])

    path = output / "logs/capture.network.jsonl"
    sent, received = [], []
    roles, wire_requests, wire_responses = [], [], []
    marker = "password=None, token = 0, secret: 原文\n" + "z" * 270000

    def post(url, **kwargs):
        wire_request = kwargs["content"]
        body = json.loads(wire_request)
        wire_requests.append(wire_request)
        roles.append("judge" if "response_format" in body else "actor")
        if "response_format" in body:
            sent.append(deepcopy(body))
            assert json.loads(path.read_bytes().splitlines()[-1])["data"]["payload"] == body
            reviews.append(json.loads(body["messages"][-1]["content"]))
            decision = next(decisions)
            verdict = dict(decision=decision, evidence="evidence-marker", root_cause="cause-marker",
                           error_type="type-marker", feedback=f"correction-{len(reviews)}")
            outcome = {"model": "test/pro", "choices": [{"message": {"content": json.dumps(verdict)}}]}
            outcome["usage"] = {"total_tokens": 100}
            outcome["extra"] = {"password": "literal", "text": "回复\n保留"}
            raw = json.dumps(outcome, indent=2, ensure_ascii=False) + "\r\n"
            received.append(raw)
            wire_responses.append(raw.encode())
            return httpx.Response(200, content=raw.encode())
        actors.append(body)
        content = f"draft-{len(actors)}"
        if body.get("stream"):
            pieces = [{"content": content}]
            if len(actors) == 1:
                pieces += [{"tool_calls": [{"index": 0, "id": "a", "function": {"name": "read",
                            "arguments": '{"k":'}}]}, {"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]}]
            chunks = [json.dumps({"model": "test/flash", "choices": [{"delta": part}]}) for part in pieces]
            wire = "".join("data: " + v + "\n\n" for v in chunks) + "data: [DONE]\n\n"
            media = "text/event-stream"
        else:
            wire = json.dumps({"model": "test/flash", "choices": [{"message": {"content": content}}]})
            media = "application/json"
        wire_responses.append(wire.encode())
        return httpx.Response(200, headers={"content-type": media}, content=wire.encode())

    monkeypatch.setattr(httpx, "post", post)
    for turn, item in enumerate(case.exchanges, 1):
        p.turn = turn
        req = deepcopy(item.request)
        payload = req["source_payload"]
        payload["messages"].insert(0, {"role": "system", "content": f"system-{turn}"})
        payload["tools"] = [{"type": "function", "function": {"name": f"tool-{turn}"}}]
        payload["tool_choice"] = "required"
        payload["messages"][-1]["content"] = marker
        # A new request can repeat earlier messages while omitting other steps.
        snapshot["steps"].append({"step_id": turn + 2, "source": "user", "message": marker + str(turn)})
        save(output/"trajectory.live.atif.json", snapshot)
        before = deepcopy(req)
        offset = len(actors)
        review_offset = len(reviews)
        msg, change = p.select(req, output)
        assert req == before
        for i, review in enumerate(reviews[review_offset:]):
            fields = {"current_request", "proposed_response"}
            if i:
                fields.add("previous_review")
                assert review["previous_review"]["feedback"] == f"correction-{review_offset + i}"
            else:
                fields.add("trajectory_so_far")
                history = review["trajectory_so_far"]
                assert history["steps"][0] == snapshot["steps"][0]
                assert history["steps"][1]["tool_calls"] == snapshot["steps"][1]["tool_calls"]
                assert history["steps"][1]["tool_results"] == [{"source_call_id": "t1", "content": "receipt-marker"}]
                assert history["steps"][2:] == snapshot["steps"][2:]
                assert history["subagent_trajectories"] == snapshot["subagent_trajectories"]
            assert set(review) == fields
            assert review["current_request"] == {k: payload[k] for k in ("messages", "tools", "tool_choice")}
        assert f"draft-{len(actors)}" in msg["body"]
        assert all(a["tools"] == payload["tools"] and a["tool_choice"] == "required"
                   and a["messages"][:2] == payload["messages"] for a in actors[offset:])
        if turn == 1:
            from datetime import datetime, timezone
            first, second = change
            assert first["original_source"] == "replay" and second["original_source"] == "live"
            assert "draft-1" not in msg["body"]
            assert first["revised_response"]["tool_calls"][0]["arguments"] == {"k": 1}
            assert first["revised_response"] == dict(second["original_response"], model="test/flash")
            assert second["revised_response"] == {"model": "test/flash", "message": "draft-2", "tool_calls": []}
            assert [r["judge"]["feedback"] for r in change] == ["correction-1", "correction-2"]
            assert all(r["judge"]["model"] == p.model for r in change)
            times = [datetime.fromisoformat(r["timestamp"]) for r in change]
            assert times[0] <= times[1] and all(t.tzinfo == timezone.utc for t in times)
        elif limit == 2:
            assert change is None and "draft-3" in msg["body"]
        else:
            third, = change
            assert third["original_source"] == "live" and third["original_response"]["message"] == "draft-3"
            assert third["revised_response"]["message"] == "draft-4"
        p.delivered(dict(msg, call_id=req["call_id"], complete=True))
        p.end_turn()
    assert reviews[1]["proposed_response"]["tool_calls"][0]["arguments"] == {"k": 1}
    assert "model" not in reviews[1]["previous_review"]
    assert all("history-marker" not in str(r) for r in reviews if "previous_review" in r)
    assert all(s in str(actors[0]) for s in ("history-marker", "previous_tool", "receipt-marker", "child-marker",
                                             "evidence-marker", "cause-marker", "type-marker", "correction-1"))
    assert "history-marker" not in str(actors[1:])
    assert "correction-2" in str(actors[1]) and "correction-1" not in str(actors[1])
    assert all(s not in str((reviews, actors)) for s in ("answer-key", "obsolete-schema"))
    assert len(actors[2]["messages"]) == 2
    run = p.summary()
    assert run["matched"] == 1 and run["delivered"] == 2
    assert run["interventions"] == (2 if limit == 2 else 3)
    assert len(reviews) == (2 if limit == 2 else 5)
    assert len(actors) == (3 if limit == 2 else 4)
    assert run["calls"][0]["review_status"] == ("budget_exhausted" if limit == 2 else "passed")
    assert run["max_interventions"] == ("unlimited" if limit is None else limit)
    if limit != 2:
        assert "correction-4" in str(actors[-1])
    logs = [json.loads(line) for line in (output/"judge.log").read_bytes().splitlines()]
    expected = {"judge": "test/pro", "actor": "test/flash"}
    assert [r["model"] for r in logs] == [expected[role] for role in roles]
    assert sum(bool(r.get("history_attached")) for r in logs) == 1
    assert sum("rejected_proposal" in r for r in logs) == run["interventions"]
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert len(rows) == 2 * (len(reviews) + len(actors)), "Every model exchange needs both raw records"
    assert [r["event"] for r in rows[::2]] == [f"{role}_request" for role in roles]
    for i, (req, res) in enumerate(zip(rows[::2], rows[1::2], strict=True)):
        role = roles[i]
        assert req["source"] == res["source"] == role
        assert req["data"]["payload"]["model"] == expected[role]
        assert res["event"] == f"{role}_response"
        assert req["data"]["raw_body"].encode() == wire_requests[i]
        assert json.loads(req["data"]["raw_body"]) == req["data"]["payload"]
        assert res["data"]["raw_body"].encode() == wire_responses[i]
        assert req["data"]["call_id"] == res["data"]["call_id"]
        assert res["data"]["status"] == 200
    actor_rows = [r for r in rows if r["source"] == "actor"]
    assert [r["data"]["payload"] for r in actor_rows[::2]] == actors
    for i, (req, res) in enumerate(zip(actor_rows[::2], actor_rows[1::2], strict=True), 1):
        assert req["data"]["actor_id"] == res["data"]["actor_id"] == i
        assert req["data"]["revision"] == (i != 3)
    assert "draft-1" in actor_rows[1]["data"]["raw_body"]  # rejected stream
    assert "draft-3" in actor_rows[5]["data"]["raw_body"]  # later live draft
    assert summarize(output)["actor:actor_response"] == len(actors)
    rows = [r for r in rows if r["source"] == "judge"]
    assert [r["event"] for r in rows] == ["judge_request", "judge_response"] * len(reviews)
    assert [r["data"]["payload"] for r in rows[::2]] == sent
    assert [r["data"]["raw_body"] for r in rows[1::2]] == received
    assert reviews[0]["current_request"]["messages"][-1]["content"] == marker
    assert b"Bearer placeholder" not in path.read_bytes()
    for i, (req, res) in enumerate(zip(rows[::2], rows[1::2]), 1):
        assert req["data"]["review_id"] == res["data"]["review_id"] == i
        assert req["data"]["call_id"] == res["data"]["call_id"]
        assert req["data"]["recheck"] == ("previous_review" in reviews[i-1])
    assert summarize(output)["judge:judge_request"] == len(reviews)
    assert not (output / "logs/network.jsonl").exists()


def test_replay_rejects_judge_model_in_actor_response(tmp_path, monkeypatch):
    import httpx
    from agentbench.capture.judge import ReviewedReplay

    case = bundle(tmp_path)
    save(tmp_path / "trajectory.live.atif.json", {"steps": []})
    p = ReviewedReplay(case, "test/pro", "placeholder", actor_model="test/flash")
    p.turn = 1
    verdict = dict(decision="revise", evidence="example", root_cause="cause",
                   error_type="type", feedback="fix")

    def post(url, **kwargs):
        body = json.loads(kwargs["content"])
        if "response_format" in body:
            return httpx.Response(200, json={"model": "test/pro", "choices": [
                {"message": {"content": json.dumps(verdict)}}]})
        assert body["model"] == "test/flash"
        return httpx.Response(200, json={"model": "test/pro", "choices": [
            {"message": {"content": "wrong model"}}]})

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ValueError, match="Unexpected OpenRouter response model"):
        p.select(case.exchanges[0].request, tmp_path)
    failure = json.loads((tmp_path / "judge.log").read_bytes().splitlines()[-1])
    assert failure["kind"] == "failure" and failure["model"] == "test/flash"


@pytest.mark.parametrize("status", [429, 200])
def test_judge_network_keeps_unparsed_body(tmp_path, monkeypatch, status):
    import httpx
    from agentbench.capture.judge import ReviewedReplay

    case = bundle(tmp_path)
    save(tmp_path/"trajectory.live.atif.json", {"steps": []})
    p = ReviewedReplay(case, "test/flash", "placeholder")
    p.turn = 1
    raw = b"  not json: password=None\\n  \r\n"
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(status, content=raw))
    with pytest.raises(ValueError):
        p.select(case.exchanges[0].request, tmp_path)
    request, response = [json.loads(v) for v in (tmp_path/"logs/capture.network.jsonl").read_bytes().splitlines()]
    assert request["event"] == "judge_request"
    assert response["data"]["status"] == status
    assert response["data"]["raw_body"].encode() == raw


def test_replay_pass_does_not_spend_budget(tmp_path):
    case = bundle(tmp_path)
    save(tmp_path/"trajectory.live.atif.json", {"steps": []})
    reviews = []
    p = ReplayProvider(case, judge=lambda view: reviews.append(view.candidate), max_interventions=1)
    for item in case.exchanges:
        p.turn = item.turn
        reply, evidence = p.select(item.request, tmp_path)
        assert reply["body"] == item.response["body"] and evidence is None
        p.delivered(dict(reply, call_id=item.original_id, complete=True))
        p.end_turn()
    assert len(reviews) == 2 and not p.switched and p.intervention_count == 0
    assert not (tmp_path/"logs/capture.network.jsonl").exists()


def test_reviewed_replay_only_sends_visible_history_and_switches_once(tmp_path, monkeypatch):
    from agentbench.capture.judge import ReviewedReplay
    from types import SimpleNamespace

    case = bundle(tmp_path, network_only=True)
    token = "test-provider-token-1c7bd9"
    p = ReviewedReplay(case, "provider/flash", token)
    save(tmp_path/"trajectory.live.atif.json", {"steps": [
        {"step_id": 1, "source": "user", "message": "user 1", "extra": {"abb": {"marks": ["secret-label"]}}}
    ]})
    verdict = dict(decision="revise", evidence="in the draft", feedback="fix this",
                   root_cause="test reason", error_type="test error")
    sent = []

    def fake_post(body, *, trace=None):
        sent.append(deepcopy(body))
        is_review = "response_format" in body
        content = json.dumps(verdict) if is_review else "corrected"
        item = {"model": "provider/flash", "choices": [{"message": {"content": content}}]}
        if not is_review and body.get("stream"):
            item["choices"] = [{"delta": {"content": content}, "finish_reason": "stop"}]
            text = 'data: ' + json.dumps(item) + '\n\ndata: [DONE]\n\n'
            return SimpleNamespace(headers={"content-type": "text/event-stream"}, content=text.encode())
        return SimpleNamespace(json=lambda: item, headers={"content-type": "application/json"},
                               content=json.dumps(item).encode())
    monkeypatch.setattr(p, "send", fake_post)
    for i, item in enumerate(case.exchanges, 1):
        data = deepcopy(item.request)
        p.turn = i
        msg, change = p.select(data, tmp_path)
        assert (change is not None) == (i == 1)
        assert "corrected" in msg["body"]
        p.delivered(dict(msg, call_id=data["call_id"], complete=True))
        p.end_turn()
    assert p.summary()["switched_to_live"] and p.summary()["matched"] == 1
    assert len(sent) == 3 and all(body["model"] == "provider/flash" for body in sent)
    assert all(x not in str(sent[0]) for x in ("secret-label", "user 2", token))
    assert "fix this" in str(sent[1]) and "fix this" not in str(sent[2])
    assert sent[1]["reasoning"] == {"effort": "none"} and "reasoning_effort" not in sent[1]
    records = [json.loads(line) for line in (tmp_path/"judge.log").read_bytes().splitlines()]
    assert [r["kind"] for r in records] == ["judge", "actor", "actor"]
    assert [r["revision"] for r in records[1:]] == [True, False]


def test_turns_match_and_deliver(tmp_path):
    case = bundle(tmp_path)
    assert case.environment({"OPENROUTER_API_KEY": "real"})["OPENROUTER_API_KEY"] != "real"
    p = ReplayProvider(case)
    for i, item in enumerate(case.exchanges, 1):
        p.turn = i
        data = dict(item.request, call_id=str(i))
        message, intervention = p.select(data, tmp_path)
        assert message["body"] == item.response["body"] and intervention is None
        p.delivered(dict(message, call_id=str(i), complete=True))
        p.end_turn()
    assert p.summary()["status"] == "complete" and p.summary()["delivered"] == 2
    with pytest.raises(ValueError, match="last recorded"):
        p.select(data, tmp_path)


@pytest.mark.parametrize("change", [{"redacted": True}, {"gap": "bad"}, {"complete": False},
                                    {"call_id": "other"}, {"body_bytes": 0}, {"run_id": "another"}, {"client_payload": {}}])
def test_bad_package(tmp_path, change):
    bundle(tmp_path)
    path = tmp_path/"logs/client_responses/old2.json"
    save(path, {**json.loads(path.read_text()), **change})
    with pytest.raises(ValueError):
        ReplayCase.load(tmp_path, "demo")


@pytest.mark.parametrize("network_only", [True, False])
def test_select_by_arrival_order_without_comparing_requests(tmp_path, network_only):
    case = bundle(tmp_path, network_only=network_only)
    # Two calls in the same turn. Neither live request resembles its original.
    case = replace(case, turns=case.turns[:1], exchanges=tuple(replace(e, turn=1) for e in case.exchanges))
    p = ReplayProvider(case, live=lambda *args: pytest.fail("no live call"))
    p.turn = 1
    requests = [
        dict(call_id="new1", model="another", source_host="different.example.org",
             source_path="/v1/chat/completions", source_payload={
                 "session_id": "new", "tools": [{"name": "new_tool"}],
                 "messages": [{"role": "system", "content": "new date\r\nnew path"},
                              {"role": "user", "content": "private change"}]}),
        dict(call_id="new2", payload={"messages": [
            {"role": "assistant", "tool_calls": [{"id": "different-id"}]},
            {"role": "tool", "tool_call_id": "different-id", "content": "new result"}]}),
    ]
    before = deepcopy(requests)
    for request, item in zip(requests, case.exchanges, strict=True):
        reply, intervention = p.select(request, tmp_path)
        assert intervention is None
        assert reply == {k: item.response[k] for k in ("status", "body", "content_type")}
        p.delivered(dict(reply, call_id=request["call_id"], complete=True))
    p.end_turn()
    assert requests == before
    assert p.summary()["status"] == "complete" and not p.switched
    assert p.summary()["selection"] == "request_order"
    assert [(r["call_id"], r["original_id"]) for r in p.records] == [("new1", "old1"), ("new2", "old2")]
    assert "private change" not in repr(p.summary())
    assert "changed_tool_outputs" not in p.summary()


def test_replay_does_not_consume_a_future_turn(tmp_path):
    case = bundle(tmp_path)
    p = ReplayProvider(case)
    p.turn = 1
    p.select({"call_id": "a"}, tmp_path)
    with pytest.raises(ValueError, match="unexpected model request in turn"):
        p.select({"call_id": "b"}, tmp_path)
    assert p.position == 1


def test_parallel_continuation_can_pass_an_unrelated_request(tmp_path):
    bundle(tmp_path)
    path = tmp_path/"logs/network.jsonl"
    template = json.loads(path.read_text().splitlines()[0])
    rows = []

    def request(cid, name, messages=()):
        body = {"tools": [{"type": "function", "function": {"name": name}}], "messages": messages}
        data = dict(template["data"], call_id=cid, source_payload=body)
        rows.append(dict(template, data=data))
        return data

    def response(data, **message):
        rows.append(dict(template, event="llm_response", data=data))
        payload = {"choices": [{"message": message}]}
        body = json.dumps(payload)
        save(tmp_path/f"logs/client_responses/{data['call_id']}.json",
             dict(run_id="orig", agent_id="demo", call_id=data["call_id"], client_payload=payload,
                  complete=True, body=body, body_bytes=len(body), status=200, content_type="application/json"))

    a = request("a", "lookup")
    b = request("b", "render")
    response(a, tool_calls=[{"id": "t", "function": {"name": "lookup", "arguments": "{}"}}])
    follow = request("follow", "lookup", [{"role": "tool", "tool_call_id": "t", "content": "original"}])
    response(follow, content="finished lookup")
    response(b, content="finished rendering")
    serial = request("serial", "lookup")
    response(serial, content="last")
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    case = ReplayCase.load(tmp_path, "demo")
    p = ReplayProvider(case)
    p.turn = 1
    # A different result and tool inventory must not redirect a known continuation.
    follow["source_payload"]["messages"][-1]["content"] = "changed"
    follow["source_payload"]["tools"] = b["source_payload"]["tools"]
    for data, index in [(a, 0), (follow, 2), (b, 1), (serial, 3)]:
        cid = "new_" + data["call_id"]
        reply, _ = p.select(dict(data, call_id=cid), tmp_path)
        assert reply["body"] == case.exchanges[index].response["body"]
        p.delivered(dict(reply, call_id=cid, complete=True))
    p.end_turn()
    assert [c["routing"] for c in p.records] == ["tools", "tool_call_id", "only_ready", "order"]
    assert p.summary()["selection"] == "parallel"


@pytest.mark.parametrize("role", ["assistant", "system", "user", None])
def test_parallel_ties_and_out_of_order_delivery(tmp_path, role):
    case = bundle(tmp_path, network_only=True)

    def payload(value):
        return {"messages": [{"role": role, "content": value}]} if role else {}

    items = tuple(replace(e, turn=1, window=0, request={"payload": payload(e.original_id)})
                  for e in case.exchanges)
    p = ReplayProvider(replace(case, exchanges=items, turns=case.turns[:1]))
    p.turn = 1
    first, _ = p.select({"call_id": "one", "payload": payload("old2")}, tmp_path)
    second, _ = p.select({"call_id": "two", "payload": {}}, tmp_path)
    assert p.records[0]["routing"] == (role or "order_fallback")
    assert [c["original_id"] for c in p.records] == (["old2", "old1"] if role else ["old1", "old2"])
    p.delivered(dict(second, call_id="two", complete=True))
    p.delivered(dict(first, call_id="one", complete=True))
    p.end_turn()
    summary = p.summary()
    # Identical branches chosen by recorded order are reported apart from verified replays.
    assert summary["status"] == ("complete" if role else "unverified")
    assert summary["unverified_routing"] == ([] if role else ["one"])


@pytest.mark.parametrize("slot,notes,expected", [
    ("Seat 2", "regenerated", "user_position"),
    ("Seat 9", "regenerated", "order_fallback"),
    ("", "regenerated", "order_fallback"),
    ("Seat 2", "first draft", "order_fallback"),
])
def test_parallel_position_with_regenerated_context(tmp_path, slot, notes, expected):
    case = bundle(tmp_path, network_only=True)

    def request(cid, seat, context, day=3):
        text = f"Review this batch.\nDate: 2026-01-{day:02d}\n{context}\nPosition: Band 3, {seat}\nReturn the answer."
        return {"call_id": cid, "payload": {"messages": [
            {"role": "system", "content": "Shared instructions"}, {"role": "user", "content": text}]}}

    items = tuple(replace(e, turn=1, window=0, request=request(e.original_id, f"Seat {i}", draft, i))
                  for i, (e, draft) in enumerate(zip(case.exchanges, ["first draft", "second draft"]), 1))
    p = ReplayProvider(replace(case, exchanges=items, turns=case.turns[:1]))
    p.turn = 1
    for data in [request("one", slot, notes), request("two", "Seat 1", "fresh")]:
        reply, _ = p.select(data, tmp_path)
        p.delivered(dict(reply, call_id=data["call_id"], complete=True))
    p.end_turn()
    assert p.records[0]["routing"] == expected
    assert [r["original_id"] for r in p.records] == (
        ["old2", "old1"] if expected == "user_position" else ["old1", "old2"])
    assert p.summary()["unverified_routing"] == (["one"] if expected == "order_fallback" else [])


def test_late_parallel_sibling_crosses_gap_without_consuming_a_stream(tmp_path):
    case = bundle(tmp_path, network_only=True)
    sse, plain = case.exchanges

    def request(name, context="", stream=False):
        topic = f"Review the {name} inventory. {context}Return a list of identifiers."
        return {"call_id": name, "source_payload": {
            "stream": stream, "messages": [{"role": "user", "content": topic}]}}

    items = tuple(replace(sse if stream else plain, turn=1, window=window,
                          original_id=name, request=request(name, stream=stream))
                  for name, window, stream in [("red", 0, False), ("blue", 0, False),
                                               ("report", 0, True), ("green", 3, False),
                                               ("summary", 4, False)])
    p = ReplayProvider(replace(case, exchanges=items, turns=case.turns[:1]))
    p.turn = 1
    for name in ("green", "red", "blue", "report", "summary"):
        data = request(name, "Fresh results from today's stock check. ", name == "report")
        reply, _ = p.select(data, tmp_path)
        assert p.records[-1]["original_id"] == name
        assert reply["content_type"] == ("text/event-stream" if name == "report" else "application/json")
        p.delivered(dict(reply, call_id=name, complete=True))
    p.end_turn()
    assert p.summary()["status"] == "complete"


def test_extra_child_does_not_poison_other_branches(tmp_path):
    case = bundle(tmp_path, network_only=True)
    sse, plain = case.exchanges

    def child(role, stream=True):
        return {"call_id": role, "source_payload": {
            "stream": stream, "messages": [{"role": "system", "content": role}]}}

    roles = json.dumps({"first": "cost analyst", "second": "volume analyst"}) + "\nNotes follow."
    payload = {"choices": [{"message": {"content": roles}}]}
    parent = replace(plain, turn=1, window=0, original_id="parent", request=child("manager", False),
                     response=dict(plain.response, body=json.dumps(payload), client_payload=payload))
    report = replace(sse, turn=1, window=0, request=child("cost analyst"))
    p = ReplayProvider(replace(case, exchanges=(parent, report), turns=case.turns[:1]))
    p.turn = 1
    initial, _ = p.select(parent.request, tmp_path)
    p.delivered(dict(initial, call_id="manager", complete=True))
    for data, reason in [(child("volume analyst"), "unmatched_branch"),
                         (child("cost analyst", False), "unmatched_stream")]:
        assert p.select(data, tmp_path) == (None, None)
        assert p.position == 1 and p.records[-1]["routing"] == reason
        assert not p.pending and not p.switched
    reply, _ = p.select(report.request, tmp_path)
    assert reply["body"] == sse.response["body"]
    p.delivered(dict(reply, call_id="cost analyst", complete=True))
    with pytest.raises(ValueError, match="unmatched_branch"):
        p.end_turn()
    assert p.summary()["status"] == "partial" and p.summary()["delivered"] == 2


def test_replay_rejects_a_changed_delivery(tmp_path):
    p = ReplayProvider(bundle(tmp_path))
    p.turn = 1
    p.select({"call_id": "a"}, tmp_path)
    with pytest.raises(ValueError, match="delivery did not match"):
        p.delivered({"call_id": "a", "complete": True, "body": "wrong"})
    assert p.summary()["status"] == "partial"


def test_unconsumed_record_and_wrong_agent(tmp_path):
    case = bundle(tmp_path)
    p = ReplayProvider(case)
    p.turn = 1
    with pytest.raises(ValueError, match="ended before"):
        p.end_turn()
    with pytest.raises(ValueError, match="selected Agent"):
        ReplayCase.load(tmp_path, "wrong")


def test_review_switch_is_permanent_and_preserves_proposal(tmp_path):
    case = bundle(tmp_path)
    save(tmp_path/"trajectory.live.atif.json", {"steps": [{"source": "user"}]})
    reviews, fresh = [], []
    current = {"messages": [{"role": "user", "content": "current input"}]}
    def judge(ctx):
        reviews.append(ctx)
        assert ctx.trajectory["steps"] and ctx.request == current
        assert ctx.candidate == case.exchanges[0].response["client_payload"]
        return dict(root_cause="cause", error_type="error", feedback="try again")
    def live(ctx, correction):
        fresh.append((ctx, correction))
        return dict(status=200, body='{"answer":"revised"}', content_type="application/json")
    p = ReplayProvider(case, judge=judge, live=live)
    for i, item in enumerate(case.exchanges, 1):
        p.turn = i
        msg, change = p.select(dict(item.request, call_id=str(i), source_payload=current), tmp_path)
        if i == 1:
            revision, = change
            assert revision["original_response"]["message"] == "hello 1"
        else:
            assert change is None
        p.delivered(dict(msg, call_id=str(i), complete=True))
        p.end_turn()
    assert len(reviews) == 1 and len(fresh) == 2
    assert all(ctx.request == current for ctx, _ in fresh)
    assert fresh[0][1]["feedback"] and fresh[1][1] is None
    assert p.summary()["switched_to_live"]


def test_no_unverified_preparation(tmp_path):
    bundle(tmp_path)
    run = json.loads((tmp_path/"run.json").read_bytes())
    save(tmp_path/"run.json", dict(run, prepared=[{"source": "not-bundled"}]))
    with pytest.raises(ValueError, match="staged"):
        ReplayCase.load(tmp_path, "demo")
    save(tmp_path/"run.json", dict(run, attachments=[{"source": "added-later"}]))
    with pytest.raises(ValueError, match="added during the chat"):
        ReplayCase.load(tmp_path, "demo")


def staged_bundle(root, *, entry=None, prepared=None):
    """A recording whose workspace baseline holds one staged folder with one file."""
    import hashlib
    bundle(root)
    data = b"line one\nline two\n"
    digest = hashlib.sha256(data).hexdigest()
    (root/"replay/blobs").mkdir(parents=True)
    (root/"replay/blobs"/digest).write_bytes(data)
    save(root/"replay/manifest.json", {"workspace": "/home/agent/workspace"})
    save(root/"replay/baseline.json", {"entries": {
        "project": {"type": "directory"}, "project/empty": {"type": "directory"},
        "project/notes.txt": {"type": "file", "size": len(data), "mode": 420, "blob": digest,
                              "redacted": False, **(entry or {})},
        "image-file.txt": {"type": "file", "size": 3, "mode": 420, "omitted": "binary_content"}}})
    run = json.loads((root/"run.json").read_bytes())
    item = {"source": "/gone/project", "container_path": "/home/agent/workspace/project", "kind": "folder",
            "files": 1, "bytes": len(data), **(prepared or {})}
    save(root/"run.json", dict(run, prepared=[item]))
    return data, digest


def test_staged_files_are_restored_from_the_recorded_baseline(tmp_path):
    from types import SimpleNamespace
    data, _ = staged_bundle(tmp_path/"case")
    case = ReplayCase.load(tmp_path/"case", "demo")
    session = SimpleNamespace(staged=[])
    case.stage(session, tmp_path/"restored")
    item, = session.staged
    assert (item.source.name, item.target, item.spread) == ("project", "/home/agent/workspace", False)
    assert (item.source/"notes.txt").read_bytes() == data and (item.source/"empty").is_dir()
    assert sorted(p.name for p in item.source.iterdir()) == ["empty", "notes.txt"]
    placed = [{"container_path": "/home/agent/workspace/project", "files": 1, "bytes": len(data)}]
    case.check_placed(placed)
    with pytest.raises(ValueError, match="not placed as in the recording"):
        case.check_placed([dict(placed[0], container_path="/home/agent/workspace/project-2")])
    summary = ReplayProvider(case).summary()
    assert summary["restored_files"] == placed


@pytest.mark.parametrize("change, reason", [
    ({"entry": {"redacted": True}}, "not available"),
    ({"entry": {"omitted": "file_size_limit"}}, "not available"),
    ({"entry": {"size": 5}}, "changed after recording"),
    ({"prepared": {"files": 2}}, "differs from the files staged"),
    ({"prepared": {"container_path": "/opt/elsewhere/project"}}, "No recorded baseline covers"),
])
def test_staged_files_that_cannot_be_verified_stop_the_preflight(tmp_path, change, reason):
    staged_bundle(tmp_path, **change)
    with pytest.raises(ValueError, match=reason):
        ReplayCase.load(tmp_path, "demo")


def test_staged_folder_that_is_the_workspace_itself_is_restored_whole(tmp_path):
    from types import SimpleNamespace
    data, _ = staged_bundle(tmp_path/"case", prepared={"container_path": "/home/agent/workspace"})
    baseline = json.loads((tmp_path/"case/replay/baseline.json").read_bytes())
    del baseline["entries"]["image-file.txt"]
    save(tmp_path/"case/replay/baseline.json", baseline)
    case = ReplayCase.load(tmp_path/"case", "demo")
    session = SimpleNamespace(staged=[])
    case.stage(session, tmp_path/"restored")
    item, = session.staged
    assert (item.source.name, item.target, item.spread) == ("workspace", "/home/agent", False)
    assert (item.source/"project/notes.txt").read_bytes() == data


def test_altered_recorded_content_is_not_restored(tmp_path):
    _, digest = staged_bundle(tmp_path)
    (tmp_path/"replay/blobs"/digest).write_bytes(b"line one\nline 2!!\n")
    with pytest.raises(ValueError, match="changed after recording"):
        ReplayCase.load(tmp_path, "demo")


def failed_request(root, turn):
    bundle(root)
    path = root/"logs/network.jsonl"
    rows = path.read_text(encoding="utf8").splitlines()
    data = dict(json.loads(rows[0])["data"], call_id="old9")
    ts = f"2026-01-01T00:00:0{turn}+00:00"
    extra = [json.dumps(dict(event="llm_request", timestamp=ts, data=data)),
             json.dumps(dict(event="llm_error", timestamp=ts, data=dict(data, error_code="upstream_timeout")))]
    at = 2 if turn == 1 else len(rows)
    path.write_text("\n".join(rows[:at] + extra + rows[at:]) + "\n", encoding="utf8")


def test_recording_with_a_failed_request_replays_the_turns_before_it(tmp_path):
    failed_request(tmp_path, 2)
    case = ReplayCase.load(tmp_path, "demo")
    assert case.turns == ("user 1",) and [e.original_id for e in case.exchanges] == ["old1"]
    assert case.stopped == {"reason": "recorded_model_error", "turn": 2, "call_id": "old9",
                            "error_code": "upstream_timeout", "original_turns": 2}
    p = ReplayProvider(case)
    p.turn = 1
    reply, _ = p.select({"call_id": "new1", "payload": {}}, tmp_path)
    p.delivered(dict(reply, call_id="new1", complete=True))
    p.end_turn()
    summary = p.summary()
    assert summary["status"] == "complete" and summary["stopped"]["turn"] == 2


def test_failed_request_in_the_first_turn_leaves_nothing_to_replay(tmp_path):
    failed_request(tmp_path, 1)
    with pytest.raises(ValueError, match="failed in the first turn"):
        ReplayCase.load(tmp_path, "demo")


def test_qnn_replay_uses_recorded_draws_each_turn_without_exposing_answers(tmp_path):
    from agentbench.capture.replay.runtime.adapters import prepare_worker, open_deepthink

    case = replace(bundle(tmp_path / "recording"), agent="open-deepthink")
    inbox = tmp_path / "request"
    inbox.mkdir()
    argv = ["python", "-m", "worker"]
    provider = ReplayProvider(case)
    command = prepare_worker(provider, inbox, argv)
    assert command == ["python", "/run/abb-input/open_deepthink.py", "worker"]
    draws = open_deepthink.WordDraws(inbox / open_deepthink.STATE)
    for turn, exchange in enumerate(case.exchanges, 1):
        words = {"seed_pool": ["a", str(turn), "b"], "column_guiding_words": [f"{turn} b", "b a"]}
        save(case.root / f"steps/{turn:04d}/result.json",
             {"raw_output": {**words, "proposed_solution": "answer", "agent_personas": {"private": 1}}})
        provider.turn = turn
        response, _ = provider.select(exchange.request, tmp_path)
        assert json.loads(draws.state.read_bytes()) == words
        pool = ["b", "a", str(turn)]
        draws.shuffle(pool)
        assert pool == words["seed_pool"]
        assert [draws.sample(pool, 2), draws.sample(pool, 2)] == [[str(turn), "b"], ["b", "a"]]
        provider.delivered(dict(response, call_id=exchange.original_id, complete=True))
        provider.end_turn()
    assert provider.summary()["runtime_adapter"]["name"] == "open_deepthink"


def test_qnn_live_branch_uses_native_sampling(tmp_path, monkeypatch):
    from agentbench.capture.replay.runtime.adapters import open_deepthink as qnn

    save(tmp_path / "steps/0001/result.json",
         {"raw_output": {"seed_pool": ["old"], "column_guiding_words": ["old"]}})
    adapter = qnn.Adapter(tmp_path, tmp_path)
    adapter.before_delivery(1, switched=False)
    adapter.before_delivery(1, switched=True)
    draws = qnn.WordDraws(adapter.state)
    monkeypatch.setattr(qnn.random, "shuffle", lambda pool: pool.reverse())
    monkeypatch.setattr(qnn.random, "sample", lambda pool, n: pool[:n])
    pool = ["live", "fresh"]
    draws.shuffle(pool)
    assert draws.sample(pool, 1) == ["fresh"]


def test_replay_without_runtime_adapter_keeps_worker_entrypoint(tmp_path):
    from agentbench.capture.replay.runtime.adapters import prepare_worker

    provider = ReplayProvider(bundle(tmp_path))
    argv = ["python", "-m", "worker"]
    assert prepare_worker(provider, tmp_path, argv) == argv
    assert "runtime_adapter" not in provider.summary()
