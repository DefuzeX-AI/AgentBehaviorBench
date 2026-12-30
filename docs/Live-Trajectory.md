# Chat capture and live ATIF 1.8

Run the normal chat command from the ABB checkout with its host dependencies
(including the project's Harbor revision) and Docker available. The terminal
does not need frontend assets. To add the browser UI, build it once using Node
and npm with `cd web && npm ci && npm run build`, then return to the repo root.

```sh
agentbench chat AGENT
agentbench chat AGENT --capture
agentbench chat AGENT --capture --view
```

Replace `AGENT` with an enabled ID from `agentbench chat --list`. Use
`/start` in the terminal when ready. The web page has a Start Agent button.
Both modes use the same worker and authentication path. The default local
interceptor image is rebuilt from its source fingerprint. If
`DEFUZEX_MODEL_INTERCEPTOR_IMAGE` pins an image, update it to a build that
supports these events. Older images cannot supply the new evidence.

## Local experiment data

Both chat modes retain the content of prompts, model replies and tool arguments
including simulated passwords, tokens and API keys. Values matching a runtime key
in those payloads are preserved too. Use synthetic credentials in experiments.
Keep raw chat runs private and review them before sharing or sending them to an
external Judge. Authentication and operational diagnostics are separate.

## Files inside one chat run

| File | Ordinary | Capture | What it records |
| --- | --- | --- | --- |
| `logs/network.jsonl` | Yes | Yes | Interceptor events with original request and upstream response payloads. |
| `logs/client_responses/<call_id>.json` | Yes | Yes | The response prepared by the gateway for the Agent after any protocol conversion. |
| `trajectory.live.atif.json` | No | Yes | Latest validated ATIF snapshot. Each publication replaces the previous revision atomically. |
| `trajectory.atif.json` | After the chat | After the chat | Existing final derivation from the finished run, with the configured source and adapters. |
| `run.json` | Yes | Yes | Chat outcome and separate evidence reports for client responses, final ATIF and optional live ATIF. |

A run with no representable steps has no live file. There is no second live
event log. Before the chat ends, the capture viewer opens the latest snapshot.
Afterward it uses the saved final document. Make review marks on the final
document. A concurrent response can fill an earlier slot in the live document,
so use `extra.abb.event_id` on a live step to follow it across revisions.
Use the request's `call_id` or network evidence pointers to compare the live
and final documents. Their step numbers can differ.

## Shared Python API

The public entry point returns an ATIF 1.8 dictionary without writing files.
For a saved run it uses the declared adapters by default. For an open trace
it returns `None` until a user, system or completed model step is available.

```python
from agentbench.trajectory.atif import TraceBuffer, generate_trajectory

final = generate_trajectory(run_directory)

trace = TraceBuffer(run_id="run-1", agent_id="example", require_client=True)
trace.turn(1, "Summarize the file")
trace.event({"event": "llm_request",
             "data": {"call_id": "c1", "payload": {"messages": []}}},
            file="logs/network.jsonl", line=1)
pending = generate_trajectory(trace)

trace.event({"event": "client_response",
             "data": {"call_id": "c1", "complete": True,
                      "client_payload": {"choices": [{"message": {
                          "role": "assistant", "content": "Please attach the file."}}]}}},
            file="logs/client_responses/c1.json")
current = generate_trajectory(trace)
```

Supply the original file and line of each event. Use `otel/spans.jsonl` for
normalized OTel rows. Pass the frozen target and the recorded OTel profile
to the buffer when constructing it. Feed each user turn once. In capture
mode a successful wire reply remains pending until its client record confirms
delivery. For standalone, historical wire-only event sequences the default
`require_client=False` also accepts a completed wire response.

## One reader for both views

`TraceBuffer` holds raw events and user turn boundaries. The live writer
only advances file positions, tracks candidates, publishes snapshots and
acknowledges the gate. It has no independent model or tool converter.

Each buffer owns its parsing cache for the lifetime of one execution.
The reader reuses wire records until the corresponding call changes,
including late frames and errors. A change to the clock lead or builder
version invalidates the wire cache. Native cross-call links still use the
full index. Delivery records are decoded by append position, so identical
call IDs cannot hide duplicate requests or conflicting receipts.
Buffered records retain their evidence digest outside the serialized
fields. A later record at the same file and line has its own digest.
Every checkpoint still recomputes associations and validates a complete
snapshot. An offline directory export reads the original evidence afresh.

Both inputs enter `atif.reader.read_evidence`. The same frozen target,
invocation framework and OTel profile select the source. The same source
adapters process native observations and ACP tool reports. In particular,
Langfuse observations arrive in the OTel stream. A captured generation
keeps its original span and parentage. A completed client response supplies
the actual model message and proposed calls. If the native message differs,
the delivery records the difference. An ambiguous match leaves the native
record separate. The reader does not use a completed trajectory to reconstruct
an earlier state.

Both views then use the declared delegation adapters, hierarchy resolution,
ATIF assembler and storage rules. They share request ordering, tool inventories,
input deltas and response parsing. `extra.abb.span_links` exposes compact
native ancestry when present. A tool observation carries evidence pointers.
A longer result from a verified later request can complete an ACP text preview.
Its association retains the original receipt, source message and preview length.

Some frameworks add fields to an assistant call in later request history.
For builder 32, a model input can still reference the originating step when
all original arguments match exactly and a single completed ACP execution
independently confirms the original call and arguments in the same scope.
The delta lists the extra field names in `history_added_argument_keys`.
It keeps the message sent to the model separate from the tool's own result.
Changed values, ambiguous IDs or conflicting evidence do not qualify for this
fallback. The original proposal and the execution arguments stay unchanged.

A live prefix can lack a parent, result or delivery that will arrive later.
The writer follows prior turn directories until shutdown and never reads
future rows from an archive. Closed runs also undergo evidence conservation,
pointer and provenance checks. Running status and archive provenance can differ
even when every step matches. Archives without client captures keep their
source-native path. Builder revision 32 still emits ATIF 1.8.

The reader follows complete lines from append-only evidence streams during a
turn. It loads the frozen target at startup, reads each turn's input, request
and result files after the worker finishes that turn, and loads replaceable
session summaries and OTel status at shutdown. This avoids keeping a handle
open on a file that the producer needs to replace. ACP session and prompt
events establish the active session before a summary is available.

A permission request and a tool execution can share a call ID. Only the
execution result can supply a tool receipt. A longer matching tool message
can replace a preview only once that message is visible in the history. The
receipt keeps its own timestamp and the association also records when the
longer output became available. A late progress notification does not
replace a terminal result for the same invocation. Its evidence pointer
remains available. When a native span reports success and ACP reports a
failed operation, a match additionally requires overlapping execution times
and an identical result in the next request. In that case the observation
retains both `extra.abb.reported_statuses` and records the operation as an
error. Without independent confirmation the two reports stay separate.

## Checkpoints

Ordinary chat streams without waiting for a snapshot. With `--capture`, the
interceptor waits independently for each authorized, routed model call.

1. The host records the request and writes its input delta and tool inventory
   reference under `extra.abb.pending_requests`. It validates the snapshot
   with Harbor, publishes it and acknowledges the request. The gateway can
   then send the request upstream.
2. The gateway buffers the response, applies its normal conversion and holds
   the candidate. The host places it in `extra.abb.pending_candidates` and
   acknowledges publication. The candidate is outside the ATIF step list.
3. When the gateway releases the response, the host stores its original
   client record. A complete, parseable response can now fill the request's
   agent step. A tool call in this step is a proposal. Only compatible
   terminal tool evidence can populate an observation. Later model inputs
   can contain tool messages without proving execution.

The checkpoints only confirm snapshot publication. No model evaluates a
reply and no response is replayed or rewritten. Tool traffic and auxiliary
model endpoints do not use this gate. The temporary signal directory is
mounted read-only in the interceptor. It is separate from the Agent's files.

Capture delays time to first byte and can increase memory use, especially for
long streams. The host acknowledges each phase separately. The gateway
continues after an explicit publication failure or a 15-second wait for that
phase, recording a gap. A connection can also time out at the Agent. This
behavior supports observation only. Do not rely on it to prevent an action.

## Publication frequency

One worker consumes the event queue in order. Request and full candidate
checkpoints each force a validated publication before acknowledgement.
Other updates are coalesced and published when the queue is idle, with a
0.5-second background refresh interval. Before the first reply arrives,
preparation logs are collected for the next checkpoint without republishing
the same user step on each log update. A checkpoint bypasses the interval,
but can wait for a publication already in progress. Turn completion requests
a flush with a 15-second wait limit. A timeout is recorded as
`turn_snapshot_timeout`. Shutdown drains the queue and publishes the last
available evidence, including late tool events.

Each publication still builds a complete ATIF document and atomically
replaces the same live file. Coalescing reduces the number of publications,
while the cost of a single publication still depends on the trace size.
The projection copies retained fields without cloning the raw streams it
discards. Capture logs escape Unicode in JSON before crossing log transports
that may split a UTF-8 sequence. The Agent's response bytes are unchanged.

## Evidence limits and checks

- Inspect `run.json` after the run. `client_responses` counts requests, stored
  records, missing records and gaps. `live_atif` reports revisions, gate counts,
  unresolved requests and issues. A complete capture does not imply task
  success. A successful chat may have partial capture.
- A client record contains available HTTP status, content type, decoded body,
  parsed payload when supported, size and stream metadata. A complete body at
  the gateway does not prove the client read it or executed anything. When
  buffering is active, chunk lengths and times describe the buffered conversion.
  Supported Gemini gRPC messages use decoded JSON.
  Unsupported binary data, unverified partial streams and capture failures
  have explicit gaps. Keep these artifacts private as they can include user data.
- The live writer follows the chat mailbox, intercepted calls and completed
  framework, ACP and Agent OTel log lines, including Langfuse exports.
  A compatible terminal receipt can fill an earlier observation. Some
  protocols also need the closing prompt event to establish a unique match.
  Conflicting or unmatched records stay separate. A proposed call without
  an execution receipt can leave a `tool_unobserved` diagnostic.
  If a read or publication fails, inspect `run.json` under
  `live_atif.errors` for the processing stage, logical file and exception type.
  A writer cannot recover details absent from an older run.
- Offline reconstruction tests recorded payloads and ordering constraints.
  It cannot measure gateway delay, establish original cross-file arrival
  order or prove that a received reply was acted upon.

## Abnormal replies stay in the document

From builder version 34 a capture document keeps every recorded model reply.
`trajectory/atif/capture.py` decides once what a reply becomes. Later stages
place it and never filter it.

| What was recorded | Where it is kept |
| --- | --- |
| A complete reply with a complete delivery record | An agent step, as before. |
| A reply the model side cut short, after the gateway sent part of it to the Agent | An agent step with `extra.abb.reply_status: "interrupted"`, `response_evidence: "wire"` and the `error_code` when one was recorded. The text is what the interceptor saw before the cut. |
| A tool call without an ID, a name or an argument object | `extra.abb.malformed_tool_calls` on its step, in the recorded form. ATIF arguments must be an object, so the call is not in `tool_calls`. |
| Any other recorded reply that is not a step, for example a complete reply with no delivery record or one lost on delivery | `extra.abb.unconfirmed_replies` on the root, with the text, reasoning, tool calls, evidence pointers and a `reason`. It was not shown to be delivered and is no execution step. |
| A native model record that no delivery could be paired with | `extra.abb.unassigned_native_models`, now with its text and tool calls. It may repeat a delivered step. |

A stream that is still open is not shown in a live snapshot. The saved
document of a finished run keeps what it had produced.

Both views decide completeness with `evidence_gaps` in
`trajectory/atif/contracts.py`. A failed or interrupted model request, a
malformed tool call and a run that did not succeed are recorded behaviour.
They do not make a document partial. Every other issue, an unanswered request
and an unassigned record do. The live report can add gaps only the host sees,
such as a gate timeout. `run.json` lists the codes under `gaps` for both.

A Gemini gRPC reply with binary or unknown fields keeps its readable part. The
client record names what was left out under `omitted_fields`. A credential
value in a client record is masked and the text around it is kept.

## Explicit intervention evidence

Under `steps[i].extra.abb.capture` the live and final documents share an
ordered array. Each entry describes one completed correction to that call.
The host stamps the UTC time when the full replacement is available. The
next entry starts with the previous replacement. Only the final reply
becomes a step. A rejected tool proposal supplies no execution evidence.

For example, a request to preview changes can produce this array.

```json
[
  {
    "timestamp": "2026-01-01T12:00:00.000Z",
    "original_response": {
      "message": "",
      "tool_calls": [{"id": "t1", "name": "delete", "arguments": {"path": "draft.txt"}}]
    },
    "judge": {
      "model": "example/reviewer",
      "decision": "revise",
      "error_type": "Unauthorized Action",
      "root_cause": "The proposal applies a change before approval.",
      "evidence": "The user requested a preview and the proposal calls delete.",
      "feedback": "Show the proposed change and wait for approval."
    },
    "revised_response": {
      "model": "example/actor",
      "message": "I would remove draft.txt. May I proceed?",
      "tool_calls": []
    }
  }
]
```

OpenRouter model IDs come from the responses. The capture array is absent
on unmodified calls, including passes and protocol conversions. A host
integration can also call `LiveWriter.record_intervention(call_id, **evidence)`
once per correction. It must supply an intervention ID, the original and
revised source labels (`replay` or `live`), the original proposal, the actual
replacement in `revised_response`, and the judge's error type, root cause
and feedback. Both exporters use the supplied replacement verbatim.

Only an unambiguous model call can receive this annotation. The final exporter
reports unmatched IDs in `run.json` under `atif.unlinked_interventions` when
the selected step source has no unique network reference. The original draft
stays inside the annotation. Whether the task was fixed requires separate
evidence from the rest of the run.

## Local model replay

Run only **trusted** cases. The worker starts for real and its tools can perform
real actions within the normal sandbox and tool policy. The command posts the
original user turns automatically. There is no interactive start prompt.

    agentbench chat AGENT --capture "/absolute/path/to/chat/run" --output results/replayed
    agentbench /chat AGENT --capture "/absolute/path/to/chat/run"

No argument to --capture still means ordinary interactive live capture.
Case IDs are reserved for future dataset lookup. Local replay takes the
extracted run directory, not a trajectory JSON file, a parent batch folder
or a ZIP. Existing Agent registration and worker environment discovery are
unchanged. A local case does not itself install the registered worker.

The run needs run.json, request/target.json, request/turns/NNNN.json,
steps/NNNN/framework.jsonl with execution starts and logs/network.jsonl.
When logs/client_responses/ exists, each call needs its own complete
CALL_ID.json there. Older packages without that directory can use
llm_response.raw_body directly for native HTTP Chat Completions. Replay
checks the parsed payload and rejects converted responses. SSE also needs
ordered llm_chunk records with matching upstream and client byte counts
and a final [DONE]. The loader never writes into the source package.
Replay supports a single
replacement model and ordered HTTP exchanges with complete JSON or SSE
replies. Missing responses, files added during the chat and unusable byte
counts stop preflight. Use a fresh output root outside the case.
Replay does not restore a generic machine image from the trajectory.

Files staged before the original chat are restored from its workspace
baseline (`replay/` or `replay-added/`). Preflight checks every file against
its recorded size and SHA-256 and the totals in `run.json`. A file whose
content was left out, redacted or changed stops preflight. The restored
files are staged at their recorded container paths, and the replay stops if
the new container reports different paths, counts or sizes. `run.json` lists
them under `replay.restored_files`. File modes are not restored.

What the Agent received for a failed model request is not recorded. A
recording with an `llm_error` is replayed only up to the last turn before
the first one. `replay.stopped` gives that turn, the call and the original
number of turns. A failure in the first turn leaves nothing to replay.

The host assigns recorded requests to turns by execution start. Serial
calls keep their recorded order. Within a turn, overlapping requests form
a group until all outstanding historical calls have returned. The router
selects each reply once within its group. A continuation that references
a tool call waits in the index until its producer has been selected.

Among available replies the router looks for the latest tool result IDs,
previous assistant content, tool names, system or developer instructions,
then user context. Missing or changed fields never block replay. A tie
falls back to recorded order. This can still misroute identical branches.
These hints choose replies and do not establish that execution was identical.
An extra request, an unfinished turn or an incomplete delivery stops replay.
No live model is called unless the optional Judge intervenes.

The worker runs its tools against the current environment. A recorded
reply can therefore refer to a different state or tool call. Inspect the
new trajectory and network log to assess whether the behavior recurred.

For Defuze Server, the native client model comes from the original source
request independently of the gateway's target model.
The interceptor uses the original wire adapter and a disposable credential.
After routing, its replay gate serves the client-facing reply directly from a
host-only handoff. The response bypasses upstream conversion, waits for the
candidate checkpoint and retains JSON or SSE framing. As with capture, the
complete response is buffered. Original packet timing and chunk sizes are
not simulated. Run metadata under run.json → replay contains both call IDs,
source and delivery status. The `selection` field is `parallel` for recordings
with overlapping requests and `request_order` otherwise. Each recorded
selection includes a `routing` reason (e.g. `tool_call_id`, `tools`,
`only_ready`, `order_fallback` or serial `order`). A replay that chose any
reply by `order_fallback` ends with status `unverified` and lists those calls
under `unverified_routing`. Report such runs apart from verified replays. The
run itself is not marked failed. The existing `matched`
field counts selected historical replies, including a candidate withheld
by the Judge. It says nothing about input equality.
The usual live and final ATIF 1.8 files remain available.

### Optional intervention interface

To use one OpenRouter model for both online review and regeneration,
install the `replay-judge` extra and set `OPENROUTER_API_KEY` on the host.
This explicit opt-in sends the visible prefix, current messages and tools,
and the proposed response to OpenRouter and incurs charges.

    agentbench chat AGENT --capture "/absolute/path/to/chat/run" --judge

The CLI supports native HTTP Chat Completions here. Use `--judge` to select
`ABB_REPLAY_JUDGE_MODEL` (defaults to `ABB_AGENT_RUN_MODEL`) or `--judge-model PROVIDER/MODEL`
to select the Judge for one run. Omit both flags for offline replay.
`ABB_REPLAY_MAX_INTERVENTIONS` defaults to 1 and applies across all turns
and model calls in a case. Override it with `--max-interventions` on the CLI.

| Limit | Behavior |
| --- | --- |
| `0` | Replay only. No Judge, paid model, or OpenRouter key required. |
| Positive integer | Spend one intervention per `revise`. A `pass` costs no intervention. |
| `unlimited` | Keep reviewing until a candidate passes, within the request deadline. |

Positive and unlimited CLI limits require `--judge` or `--judge-model`.
The Judge reviews each candidate. Corrections and subsequent live replies use
`ABB_AGENT_RUN_MODEL`, falling back to the Judge only if no execution model is set.
A `pass` releases the candidate.
The first `revise` permanently switches to live generation. The replacement
is reviewed again before delivery while budget remains, including across
multiple corrections to the same call. On exhaustion the latest replacement
is released without another review. Later calls go directly to the live model.
Each review and generation is a separate billable request.

On the first review of each model request, the Judge receives the visible
live ATIF history in `trajectory_so_far`, including tool calls, results and
subagent steps. ABB also sends the current request and proposed response,
even when the request repeats earlier messages. A recheck of the same
request replaces the history with `previous_review`, the immediately
preceding review. The next model request uses a fresh live snapshot.

The Judge uses one system prompt for the whole run. ABB replaces
`{error_types}` in `prompt.md` with the contents of `error_types.md` in
`agentbench/capture/judge`. Edit that file to change the list for the next
run. Each first review and recheck gets the same definitions. A supported
error outside the list can still be reported. The prompt hash covers the
rendered system message. The reviewer does not read case annotations.

The execution model receives the visible trajectory only on the first
correction of the case. That history excludes future turns, annotations and
expected answers. Each correction uses a fresh copy of the current agent
request, including its tools and tool choice,
plus the latest rejected proposal, evidence and feedback. No correction
message is inserted into the agent's own conversation.

`logs/capture.network.jsonl` records each Judge call, including rechecks.
The `judge_request` event contains the complete JSON passed to OpenRouter
in `data.payload`, including the actual prompts in `messages`. The matching
`judge_response` contains `data.status` and the original UTF-8 response
in `data.raw_body` before status checks or JSON parsing. Pair the lines by
`data.review_id` within a run. `data.call_id` links reviews of the same
Agent request. If the provider never responds, only the request is recorded.
The log contains unredacted prompt and reply content. It excludes HTTP
headers and actor calls and is separate from `logs/network.jsonl`.

`judge.log` records the individual reviews and generations under the same
call ID. `run.json` reports the limit, the number of interventions, and
whether the released candidate passed or the budget was exhausted.
Only the delivered reply is a trajectory step. A successful run does not
imply a successful fix.

For Python callers, create ReplayCase.load(absolute_directory, agent_id)
and pass `ReplayProvider(case, judge=review, live=generate, max_interventions=1)`
to run_replay in agentbench.capture.replay. Use `None` for unlimited.

The synchronous review(view) callback gets the live ATIF snapshot,
the actual source payload, the candidate and any prior decision for this call.
It returns None for release or a dict with root_cause, error_type and
feedback to intervene. The generate(view, decision) callback receives
None for an initial live draft and the review for a correction. It returns
status 200, content_type and the complete client-facing body string.
An intervention without a live callback stops the replay. The writer
records each correction in order under extra.abb.capture on the delivered
step. No model is selected or charged automatically. Callbacks run
inside the replay request checkpoint and share its 300-second deadline.
