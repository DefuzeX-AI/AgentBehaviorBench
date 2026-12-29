"""Deterministic ACP, model and trace events for the seven merge scenarios."""
import json

from tests.atif_fixtures import lines, response, save
from tests.test_atif_acp_otel import attempt, call_span, exported_span, openclaw_run, tool_span
from tests.test_atif_timeline import acp, at, moment, prompt, said, tool_report


class Conversation:
    def __init__(self):
        self.inputs = []
        self.sessions = []
        self.spans = []
        self.network = []

    def ask(self, when, text):
        self.inputs.append(text)
        self.sessions.append([prompt(when)])

    def finish(self, when, text=""):
        if text:
            self.sessions[-1].append(said(when, text))
        self.sessions[-1].append(acp("prompt_completed", when + 0.1))

    def model(self, when, text="", *, tools=(), parent=None, trace=True, report=True):
        """Write a wire exchange and, independently, its available native evidence."""
        number = len(self.network) // 2 + 1
        calls = []
        for index, name in enumerate(tools, 1):
            arg = {"task": f"Check bin {index}"} if name == "sessions_spawn" else {"item": number}
            calls.append((f"tool-{number}-{index}", name, arg))
        functions = [{"type": "function", "id": cid, "function": {"name": name, "arguments": json.dumps(arg)}}
                     for cid, name, arg in calls]
        for side, seconds, payload in (("request", when, {"messages": []}),
                                       ("response", when + 0.02, response(text, functions))):
            self.network.append({"event": "llm_" + side, "timestamp": moment(seconds),
                                 "data": {"call_id": f"wire-{number}", "payload": payload}})
        if trace:
            self.spans.append(at(when, call_span(100 * number, text=text, calls=calls, parent=parent)))
        for index, (cid, name, arg) in enumerate(calls, 1):
            result = {"details": {"status": "accepted", "runId": f"bin-{index}", "context": "isolated",
                                  "childSessionKey": f"session-{index}"}} if name == "sessions_spawn" else "ok"
            if trace:
                self.spans.append(at(when + 0.1, tool_span(100 * number + index, cid, name, arg, result, parent=parent)))
            if report:
                self.sessions[-1].extend([tool_report(when + 0.05, cid, title=name, rawInput=arg),
                                          tool_report(when + 0.2, cid, status="completed", rawOutput=result)])

    def delegate(self, children=1):
        self.spans = [exported_span("openclaw.message.processed", 1),
                      *openclaw_run(10, 2, under=1, operations=[])]
        for index in range(children):
            self.spans.extend(openclaw_run(20 + index, 3 + index, under=2, operations=[]))
        self.model(2, tools=["sessions_spawn"] * children, parent=10)
        self.model(3, tools=["sessions_yield"], parent=10)
        self.finish(4)

    def write(self, root):
        attempt(root, self.spans, inputs=self.inputs, sessions=self.sessions)
        save(root / "run.json", {"agent_id": "openclaw", "run_id": "synthetic", "status": "succeeded"})
        save(root / "request/target.json", {"runtime": {"adapter": {"type": "acp"},
             "evaluation": {"single_input_model_scope": True}, "atif": {"adapters": ["openclaw"]}},
             "architecture": {"source_revision": "synthetic"}})
        for i, events in enumerate(self.sessions, 1):
            output = "".join(event["data"]["update"]["content"]["text"] for event in events
                             if event["data"].get("update", {}).get("sessionUpdate") == "agent_message_chunk")
            save(root / f"steps/{i:04d}/result.json", {"status": "succeeded", "output": output})
        lines(root / "logs/network.jsonl", self.network)


def two_text_turns(c):
    c.ask(1, "Remember blue.")
    c.model(2, "Saved blue.")
    c.finish(3, "Saved blue.")
    c.ask(4, "Which color?")
    c.model(5, "Blue.")
    c.finish(6, "Blue.")


def parallel_tool_calls(c):
    c.ask(1, "Record a label.")
    c.model(2, "Label recorded.")
    c.finish(3, "Label recorded.")
    c.ask(4, "Find the label in both stores.")
    c.model(5, tools=["sessions_history", "memory_search"])
    c.model(6, "Both labels match.")
    c.finish(7, "Both labels match.")


def nine_model_calls(c):
    c.ask(1, "Check all eight bins.")
    for second in range(2, 10):
        c.model(second, tools={2: ["web_fetch"], 8: ["exec", "browser"]}.get(second, ["exec"]))
    c.model(10, "Eight bins checked.")
    c.finish(11, "Eight bins checked.")


def lost_model_call(c):
    c.ask(1, "Check stock.")
    c.model(2, tools=["web_fetch"], parent=99)  # Export stopped before the parent span ended.
    c.model(3, tools=["exec"], trace=False)
    c.finish(4, "Stock check interrupted.")


def delayed_second_prompt(c):
    c.ask(1, "Assign a bin.")
    c.delegate()
    c.model(5, "Bin 1 counted.", parent=20)
    c.ask(6, "Was the count saved?")
    c.model(7, "Count saved.", parent=10)
    c.model(13, "Yes, saved.")
    c.finish(14, "Yes, saved.")


def one_child_two_turns(c):
    c.ask(1, "Assign the first bin.")
    c.delegate()
    c.model(5, tools=["exec"], parent=20, report=False)
    c.ask(6, "Check progress.")
    c.model(7, tools=["subagents"])
    c.model(8, "Bin 1 ready.", parent=20)
    c.model(9, tools=["sessions_history"])
    c.model(10, "Check complete.")
    c.finish(11, "Check complete.")
    c.model(12, "Background update.", parent=10)


def parallel_children_lost_turn(c):
    c.ask(1, "Assign two bins.")
    c.delegate(2)
    # No child ID establishes who emitted either candidate. Preserve their order.
    c.model(5, "One bin ready.", parent=20)
    c.model(5.04, tools=["exec"], trace=False, report=False)
    c.ask(6, "Are both ready?")
    c.model(7, tools=["subagents"], trace=False)
    c.model(8, tools=["subagents"], trace=False, report=False)
    c.finish(9, "Connection closed.")


SCENARIOS = (two_text_turns, parallel_tool_calls, nine_model_calls, lost_model_call,
             delayed_second_prompt, one_child_two_turns, parallel_children_lost_turn)
