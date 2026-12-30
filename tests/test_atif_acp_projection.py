"""A delivery of model text can span tool notifications and include client-only text."""
import pytest

from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.atif.reader import read_evidence
from agentbench.trajectory.atif.slim import stored_document
from tests.atif_fixtures import save
from tests.test_atif_acp_otel import attempt
from tests.test_atif_timeline import acp, moment, prompt, said, tool_report, wire


STATUS = "\nTask completed in 6145ms using 0 tools."


def archive(root, events, calls, agent="autodev"):
    attempt(root, [], scoped=False, sessions=([prompt(1), *events, acp("prompt_completed", 20)],))
    save(root / "run.json", {"run_id": "run-a", "agent_id": agent, "status": "succeeded"})
    wire(root, *((f"n{i}", t, text, ()) for i, (t, text) in enumerate(calls)))


def convert(root, **opts):
    result, bundle = build_export(read_evidence(root, include_network=False, **opts))
    stored = stored_document(result.document, root)
    assert result.validation["evidence_conserved"]
    assert sum(st.get("llm_call_count", 0) for st in stored["steps"]) == len(bundle.models)
    return stored["steps"]


@pytest.mark.parametrize("chunks", [["body", STATUS], ["body" + STATUS], ["bo", "dy", STATUS]])
def test_completion_footer_is_delivery_metadata_not_another_model_answer(tmp_path, chunks):
    archive(tmp_path, [said(i + 3, text) for i, text in enumerate(chunks)], [(2, "body")])
    user, answer = convert(tmp_path)
    assert user["source"] == "user"
    assert answer["message"] == "body"
    abb = answer["extra"]["abb"]
    assert abb["sources"] == ["network", "acp"]
    delivery, = abb["acp_deliveries"]
    assert delivery["status"] == STATUS and delivery["timestamp"] == moment(3)
    ref, = delivery["evidence"]
    assert ref["file"] == "steps/0001/acp-events.jsonl"
    assert ref.get("line_end", ref.get("line")) == len(chunks) + 1
    # Historical conversions remain reproducible.
    assert [s["message"] for s in convert(tmp_path, builder_version=35)] == ["hello", "body", "body" + STATUS]


def test_completion_of_prior_tool_splits_one_answer_then_another_follows(tmp_path):
    archive(tmp_path, [tool_report(1.5, "c", title="run"), said(3, "first "),
                       tool_report(5, "c", status="completed", rawOutput="result"),
                       said(6, "answer"), said(7, "another answer")],
            [(2, "first answer"), (4, "another answer")], agent="open-interpreter")
    steps = convert(tmp_path)
    first, second = [s for s in steps if s.get("llm_call_count")]
    assert [s["message"] for s in steps if s["message"]] == ["hello", "first answer", "another answer"]
    assert [ref["line"] for ref in first["extra"]["abb"]["acp_deliveries"][0]["evidence"]] == [3, 5]
    assert second["extra"]["abb"]["acp_deliveries"][0]["evidence"][0]["line"] == 6
    assert any(s.get("observation", {}).get("results", [{}])[0].get("content") == "result" for s in steps)


def test_keep_errors_and_commands_in_order(tmp_path):
    archive(tmp_path, [said(3, "tool failed\n"), said(4, "reply"), said(5, "\n$ ls\nfile.txt")], [(2, "reply")])
    user, model, error, output = convert(tmp_path)
    assert [s["message"] for s in (model, error, output)] == ["reply", "tool failed\n", "\n$ ls\nfile.txt"]
    assert [s["timestamp"] for s in (error, output)] == [moment(3), moment(5)]
    assert [s["extra"]["abb"]["evidence"][0]["line"] for s in (error, output)] == [2, 4]


def test_completed_item_echo_retains_both_delivery_events(tmp_path):
    archive(tmp_path, [said(3, "same "), said(4, "text"), tool_report(5, "c", title="cmd"),
                       said(6, "same text")], [(2, "same text")], agent="open-interpreter")
    steps = convert(tmp_path)
    answer, = [s for s in steps if s["message"] == "same text"]
    abb = answer["extra"]["abb"]
    echo, = abb["acp_deliveries"]
    assert echo["repeated"] and echo["timestamp"] == moment(6)
    assert echo["evidence"][0]["line"] == 5
    assert any(ref.get("line_start") == 2 and ref.get("line_end") == 3 for ref in abb["evidence"])


@pytest.mark.parametrize("calls, chunks", [
    ([(2, "body"), (3, "body")], ["body", STATUS]),
    ([(2, "body")], ["body", "body", STATUS]),
    ([(2, "body")], ["quotation: body (updated)"]),
    ([(2, "body")], ["BODY", STATUS]),
    ([(2, "part"), (3, "part two")], ["part", " two", STATUS]),
    ([(9, "body")], ["body", STATUS]),
])
def test_ambiguous_repeated_altered_and_future_text_is_kept(tmp_path, calls, chunks):
    archive(tmp_path, [said(i + 4, text) for i, text in enumerate(chunks)], calls)
    steps = convert(tmp_path)
    assert [s["message"] for s in steps if s.get("llm_call_count")] == [value for _, value in calls]
    assert [s["message"] for s in steps if s["extra"]["abb"].get("kind") == "acp_reply"] == ["".join(chunks)]


def test_no_link_to_an_earlier_prompt(tmp_path):
    attempt(tmp_path, [], scoped=False, inputs=("first", "second"),
            sessions=([prompt(1), acp("prompt_completed", 4)],
                      [prompt(5), said(7, "body"), said(8, STATUS), acp("prompt_completed", 9)]))
    wire(tmp_path, ("n", 2, "body", ()))
    assert [s["message"] for s in convert(tmp_path)] == ["first", "body", "second", "body" + STATUS]


def test_same_body_in_two_turns_stays_two_calls_with_separate_delivery(tmp_path):
    attempt(tmp_path, [], scoped=False, inputs=("one", "two"),
            sessions=([prompt(1), said(3, "body"), said(4, STATUS), acp("prompt_completed", 5)],
                      [prompt(6), said(8, "body"), said(9, STATUS), acp("prompt_completed", 10)]))
    save(tmp_path / "run.json", {"run_id": "run-a", "agent_id": "autodev", "status": "succeeded"})
    wire(tmp_path, ("n1", 2, "body", ()), ("n2", 7, "body", ()))
    steps = convert(tmp_path)
    assert [s["message"] for s in steps] == ["one", "body", "two", "body"]
    for index, answer in enumerate(steps[1::2], 1):
        delivery, = answer["extra"]["abb"]["acp_deliveries"]
        assert delivery["evidence"][0]["file"] == f"steps/{index:04d}/acp-events.jsonl"


def test_footer_lookalike_from_another_client_is_still_visible(tmp_path):
    archive(tmp_path, [said(3, "body"), said(4, STATUS)], [(2, "body")], agent="other")
    _, model, notice = convert(tmp_path)
    assert model["message"] == "body" and notice["message"] == STATUS
    assert notice["extra"]["abb"]["kind"] == "acp_reply"


def test_conflicting_invocation_keeps_the_entire_display(tmp_path):
    begin = prompt(1)
    begin["data"]["invocation_id"] = "invocation-a"
    event = said(3, "body")
    event["data"]["invocation_id"] = "invocation-b"
    attempt(tmp_path, [], scoped=False, sessions=([begin, event, said(4, STATUS), acp("prompt_completed", 5)],))
    wire(tmp_path, ("n", 2, "body", ()))
    steps = convert(tmp_path)
    assert [s["message"] for s in steps] == ["hello", "body", "body" + STATUS]


def test_no_merge_across_an_already_claimed_segment(tmp_path):
    archive(tmp_path, [said(3, "left"), tool_report(4, "t", title="run"), said(6, "middle"),
                       tool_report(7, "t", status="completed"), said(8, "right")],
            [(2, "leftright"), (5, "middle")])
    assert [s["message"] for s in convert(tmp_path) if s["extra"]["abb"].get("kind") == "acp_reply"] == [
        "left", "right"]
