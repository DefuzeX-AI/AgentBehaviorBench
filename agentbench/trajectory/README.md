# Trajectory

[Chat capture and live ATIF](../../docs/Live-Trajectory.md) describes how
the same evidence reader consumes frozen directories and event prefixes.
The client response confirms gateway delivery, while a tool receipt records
execution. See `atif/reader.py` for source selection, `atif/capture.py` for
delivery reconciliation and `../capture/live/` for publication and signalling.

`trajectory.atif.json` is the trajectory of one attempt: an
[ATIF-v1.8](https://docs.harborframework.com/agents/atif) document derived from
the raw records of the attempt directory and saved beside them. A chat with
`--capture` also publishes `trajectory.live.atif.json` as evidence arrives.
The earlier `trajectory.json` (`abb.agent-trajectory.v1`) is no longer produced
or read.

The raw records (`steps/NNNN/framework.jsonl`, `steps/NNNN/acp-events.jsonl`,
`logs/network.jsonl`, `logs/client_responses/*.json`, `otel/spans.jsonl`, file evidence) remain the source of
truth. The document holds the official ATIF steps and, under `extra.abb`,
pointers into those records instead of copies of them.

## When it is written

`sdk/integration/execution.py` and `observe/service.py` call
`atif.attempt.write` after the container stops and host trace validation ran.
The status is recorded as `atif` in `run.json`: `complete`, `partial`,
`failed` or `unavailable` (Harbor not installed). None of these changes the
execution outcome. Native Judge requests attach the file (`sdk/judges.py`).

## Pipeline

| Module | Responsibility |
| --- | --- |
| `metadata.py` | Freezes the Agent unit into `request/target.json` before execution. |
| `evidence/` | Reads framework, network, ACP and OTel evidence. Retains file and line references and extracts clocks. |
| `integrations/`, `content.py` | Decodes protocol-specific fields and normalizes message content. |
| `association.py` | Correlates spans with recorded calls, binds sessions and merges ACP, network and trace records. |
| `atif/reader.py` | Reads what every source shares: Inputs, ACP events, raw records and Agent-exported OTel. |
| `atif/sources/` | The `langfuse` source reads LangGraph generation and tool spans from the SDK's OTLP export. The `langgraph` source reads legacy callback evidence. The `acp_otel` source reads ACP Agent exports and interceptor evidence. |
| `atif/hierarchy.py`, `atif/adapters/` | Resolves the root execution and explicitly declared delegation adapters. |
| `atif/call_evidence.py` | Checks unresolved calls against declared schemas and later model requests. |
| `atif/assembler.py`, `atif/replies.py` | Builds official Harbor `Step` objects and places them in turns. |
| `atif/validation.py` | Validates the complete document: schema, record conservation, ownership. |
| `atif/slim.py` | Reduces the validated document to the stored form and checks every pointer. |
| `atif/attempt.py` | Run-flow entry point; saves the file and returns the `run.json` status. |

Put new instrumentation formats in `integrations/`. A change to which records
count as steps belongs in `atif/sources/`. An Agent's delegation rules belong
in `atif/adapters/`. The frozen target selects both policies.

Span correlation uses compatible scopes and unique identifiers. The ACP merge
also pairs model outputs by emitted tool IDs or, when absent, stripped text.
For repeated outputs, builders since v13 pair candidates in clock and evidence order.
Such pairings cannot prove a unique identity. The export manifest fingerprints
the Python modules under `trajectory/`, including the shared readers and decoders.

See [Automatic derivation](../../docs/ATIF-Experiment.md#automatic-derivation)
and [Stored form](../../docs/ATIF-Experiment.md#stored-form).

## Vibe-Blog prompt references in builder v37

Vibe-Blog passes drafts to several writing and review calls. Its adapter
in `integrations/vibe_blog.py` runs in the shared stored projection for
live snapshots and offline exports. It processes user-role text in the
model input deltas of Agent steps, pending requests and unattributed
calls. Recorded user turns, responses, tool arguments and results keep
their existing representation.

The adapter splits Markdown at headings and paragraph boundaries and
groups passages that always occur together. A passage of at least 200
characters shared by two or more prompts appears once in
`extra.abb.prompt_blocks`. The corresponding delta has `content_parts`
in reading order. Concatenate the literal strings and look up each
`{"prompt_ref":"P1"}` in that snapshot's table, or call
`resolve_prompt(document, entry)`. Unshared prompts keep `content`.
References are local to each snapshot. The live Judge's original
request and candidate response are unchanged.

## ACP reply presentation in builder v36

On the merged root timeline, a single model answer can span several ACP
notifications, and a client can add its own output to the same stream.
After ownership resolution, `atif/sources/acp_replies.py` checks unclaimed
text inside one prompt and session. It links a unique, verbatim model
message at chunk boundaries to its existing step. The original model text,
call count, tools and raw events are unchanged. Ambiguous or edited text
stays visible. This projection does not establish model or tool success.

For these links, `extra.abb.acp_deliveries` holds the delivery time and
evidence pointers. AutoDev's completion footer is stored verbatim as
`status`. Open Interpreter's completed-item echo is marked `repeated`.
Other client-only text, including command output and errors, keeps its
own timestamped ACP step. Older builder versions retain the earlier
projection. When reconverting annotated runs, remap marks using source
evidence because step numbers can change.

## WebQA execution receipts in builder v35

Match the tool name against the sending request's inventory when available.
Correlate the emitted call, the runner's stderr call and result or error
previews, and the next request's assistant/tool pair by call ID. Repeated tool
names must have unambiguous argument previews. The same rules apply to open
live prompts and completed prompts.

Store the first observed result verbatim, including errors. Later history
may compact snapshots or remove consumed images. Check those transformations
against the preceding content. A placeholder on first sight or a preview
alone cannot establish a full result. Explicit exports with earlier builder
versions retain their historical rules.

## Tool inventories in builder v29

The ATIF v1.8 root stores each distinct recorded tool list once under
`extra.abb.tool_sets`. Each model step uses `extra.abb.tools_ref` to select
a list in that root, including steps in embedded trajectories. Unassigned
records and supplemental wire calls can carry the same `tools_ref` directly.
The reference records availability, independent of which tools were called.

Rejected requests with a recorded tool list and a unique HTTP error pair
in the supplementary log appear in `extra.abb.failed_tool_requests`. They
carry a reference and HTTP status and do not create model steps.

The first occurrence gets T1. List order, names, descriptions and complete
schemas matter. A reference to an empty list records an explicit empty list.
A missing reference means no list was established for this particular request.
Never reuse the previous step's list by default.

Prefer the paired network request when its declarations differ in shape from
the native span. An anonymous tool-message suffix can be treated as declarations
only when corroborated by a complete inventory from the run. Identified tool
returns remain messages. To resolve a step against the stored JSON document:

```python
from agentbench.trajectory.atif.tool_sets import resolve_tools

tools = resolve_tools(document, step.get("extra", {}).get("abb", {}))
```

## Evidence rules in builder v28

The stored schema remains ATIF v1.8. For presentation use native span starts,
ACP prompt starts and, for wire-only model calls, the recorded request time.
The interceptor lead estimate used during association cannot move a displayed
wire request before its prompt. The step's `extra.abb.timing` identifies the
request clock when it replaces an estimate. Ordering is local to a trajectory.
A timestamp alone never establishes a tool association or branch ownership.

`step.extra.abb.model_input_delta` keeps the first occurrence of each distinct
role, tool call ID and visible text in an execution, including changed context
and compacted variants. A user role in model history may be framework input.
Only recorded user steps define turns. The delta omits inline media and repeated
text and cannot reconstruct the complete request. Message positions are zero
based. A matching earlier call can refer to the receiving step through
`tool_calls[].extra.abb.model_result_refs`. If the content already appears in
the original observation, `observation_index` points into its results.
An input message alone does not establish a tool execution or a successful run.

`extra.abb.unassigned_model_calls` holds uniquely paired, same-run wire
requests and responses that Langfuse coverage could not account for. These
supplemental records have no attributed step, token totals or execution owner.
Their text is deduplicated separately in request order. Check raw evidence
before sharing because model-visible text may include private data.

## Evidence rules in builder v27

For MedRAX LangGraph runs, the native execute node invokes each tool with
its arguments and wraps the result in a ToolMessage carrying the model call
ID. The tool callback itself can lack that ID. The medrax_execute adapter
requires the original model message on the execute node, a unique direct
child with matching name and arguments, and a returned ToolMessage matching
the ID, name, arguments and full recorded output. The process and execute
nodes must share a graph, input and invocation. Incomplete or ambiguous
matches stay unlinked. The observation points to both the child and the
enclosing execute callbacks. Original callback records remain unchanged.

Rebuild historical runs into a separate export directory. Replaying with
builder v26 or earlier preserves the previous association behavior.

## Evidence rules in builder v26

Kilo's `LLM.run` and Aster's `model_request` spans contain request metadata.
To associate a response, require a unique request window and matching reply
content from a native Kilo session step, an Aster transcript, or Aster's
ACP reply or title channel. Store the independent source pointers in
`extra.abb.reply_evidence` with `span_content=request_metadata_only`.
Ambiguous matches remain unlinked.

DotCraft reports nested dispatch results with their own IDs and the enclosing
`CodeMode` call ID. A verified child keeps its arguments and result under the
parent observation. Count only the calls actually emitted by the model in
the model tool inventory. TAKT may report a dispatcher and an AI SDK receipt
for the same call. Retain both spans and use the SDK receipt once when the
trace, call ID and tool name agree and the SDK span contains a result.

## Evidence rules in builder v25

For Goose's official ACP release, identify the two-message internal model
requests by their recorded roles and prompt signatures. Store the request
kind in `extra.abb.context_operation` as `tool_summary` or
`context_compaction`. A wire-only step uses the actual request timestamp.
Only a corresponding exported inference can contribute a trace reference.
A matching main reply or ACP delivery cannot take the place of that inference.

For tool summaries, `reply_evidence` can reference the exact ordered batch
appended after the turn context in a later network request. The earlier
native-input check remains a fallback. For compaction, `context_update`
points to the next request's summary message when the continuation marker is
present. Goose can format a structured reply as Markdown before reuse.
Keep the model output and the subsequent input distinct. A terminal stream
error stays on the step in either case. No missing output is invented.

## Evidence rules in builder v24

For sources reading the wire, a stream can finish emitting a tool call
before the transport fails. Require contiguous frames, a single choice,
consistent IDs, a tool finish marker, a recorded terminal error and an
exact later assistant/tool pair. This supports only `result_observed`.
The model status and OTel coverage do not change.

Three ACP/OTel adapters can additionally establish execution. Require a
unique emitter, one prompt and session, agreement with the next request,
and no existing receipt or conflicting history. The stored observation
points to the independent report and to the request supplying its output.

* Agentao's `todo_write` requires the full ordered ACP plan and matching
  completion counts. Only the time of the plan report is known.
* Panwatch emits SSE start/result pairs on stderr. Check the ID, arguments,
  success, summary, sources and tool observation time, allowing stderr to
  flush after the result has been sent to the model.
* WebQA-Agent logs browser calls and result previews on stderr. Match the
  runner's formatting for new pages, snapshots and screenshots. Preserve the
  original arguments and record the verified screenshot defaults separately.

## Evidence rules in builder v23

Evidence of a request, later reuse, and delivery are distinct from a model
span containing the reply. These annotations leave the original terminal
status and the acceptance rules unchanged.

* Synergy can close an AI SDK chat span before the client finishes. For a
  recorded failure, compare the model, messages, structured calls and tool
  definitions within the span interval. A unique match on both sides adds
  `native_observation: request_only`. Exclude this from reply coverage.
  A later assistant input can corroborate a tool ID, name and arguments
  without establishing the original reply text or the tool's execution.
* Goose appends consecutive summaries of tool calls to a later prompt.
  Require an exact ordered batch after the turn context in a later native
  provider span. `reply_evidence` points to that input and records zero-based
  message and batch indices.
* Searchat can deliver text from outside the instrumented LangChain graph.
  A unique verbatim, scope-compatible successful result is referenced in
  `reply_evidence`. Neither this pointer nor Goose's adds an inference span.

## Evidence rules in builder v21

The frozen Agent ID selects three offline decoders. Older builders keep their
original interpretation of the same evidence.

* Bub can lose the operation attribute when a chat span exceeds its attribute
  limit. Recover the span only for a unique provider response ID on both
  sides, compatible scope, matching model and matching reply.
* WHIP embeds OpenAI assistant messages in GenAI attributes. Decode their text
  and tool calls and use the recorded request time for parallel session naming.
* For ordinary Bub and WHIP model spans, require a unique match in both
  directions by scope, time window, model, visible reply and structured calls.
  The wire supplies the full prompt, reasoning and terminal errors. An empty
  reply with usage alone cannot establish a match.
* Yuxi stores LangChain text and reasoning blocks together in Langfuse. Split
  recognized blocks into ATIF fields. Leave unknown or conflicting blocks intact.

## Evidence rules in builder v20

QwenPaw's Langfuse hook starts a fresh trace without a parent observation.
The SDK supplies a non-recording parent above the application root. Only a
unique, closed native `qwenpaw.agent.react_loop` marked as both an application
root and a Langfuse root can establish this boundary. Coverage retains the
original trace and span IDs in `non_recording_parents`. Missing intermediate
ancestors still make the export incomplete. No synthetic span is added.

## Evidence rules in builder v19

These four offline adapters use the run's Agent ID. They do not change
collection or the criteria for missing model and parent spans.

* Home Generative Agent returns a LangChain ToolMessage from its action
  node. Match one input call, its arguments and the terminal message to
  the wire exchange and the later result. Reuse a matching TOOL child
  once. The message status records tool errors even if the node succeeded.
* Takt's OpenCode Tool.execute supplies an execution ID and terminal status.
  The result comes from a subsequent request and retains its network pointer.
* LLxprt Code can append a TODO instruction and filter emoji. Verify the
  exact suffix and compare each displayed segment in turn order. Preserve
  both the original model text and the separate transformed ACP delivery.
* Dotcraft needs the exact title request and the subsequent task request
  containing the original text and ACP channel reminder. Keep both calls.
  Independent CodeMode events still require evidence of their own.

The stored model step records any verified transformation in
`extra.abb.prompt_transform` or `extra.abb.delivery_transform`.

## Adapter selection in builder v18

Automatic Agent-specific decoding uses the exact `agent_id` in `run.json`.
An upstream commit change does not disable a decoder. Missing or unknown IDs
use the generic rules. The configured evidence source still determines which
records are read, and explicit protocol and schema declarations still apply.

The source revision remains part of provenance. Only explicit replay of older
builders uses the historical revision map in `integrations/identity.py`.
Register new decoders by Agent ID only. A matching ID selects a decoder,
but every association must still pass the evidence checks below.

## Evidence rules in builder v17

`integrations/native_acp.py` selects a decoder by frozen source and revision.
The network step retains its original request, response and call ID. The
`native_observation` field identifies what the referenced native span supports.
No adapter creates a span. Builders through v16 bypass these decoders.

* Tau's beta traces record reply text and context deltas. Match untruncated
  replies, model, tool flag and token accounting one-to-one. For shell calls
  also require the Bash input, execution child and identified output in a
  later native context and Responses request. A whitespace-only answer
  cannot establish a match by itself. All native requests and all network
  exchanges must be covered to satisfy the inference requirement.
* Pi-Go's ADK spans supply usage and ancestry only (`usage_only`). They do
  not satisfy the message requirement. Decode the native tool arguments
  and results. Scope ACP counter IDs to the invocation, then match unique
  argument/result pairs within the same session and parent operation.
* Bitterbot's terminal tool span supplies the execution status. Require
  agreement on ID, name, arguments and a consistent later tool result.
  Keep the result's network pointer and reject approval placeholders.

## Evidence rules in builder v16

ACP model steps exclude historical ABB transport observations from
`abb.instrumentation.model_relay` and `abb.instrumentation.microcoder.curl`.
The original spans remain available as supporting evidence. The interceptor
still supplies the wire calls. A transport copy cannot satisfy a requirement
for Agent inference spans. Native and in-process SDK observations remain
eligible. Explicit replays through v15 retain the historical interpretation.

## Evidence rules in builder v15

The stored schema stays at ATIF v1.8. These additional decoders require a
reviewed source revision in the frozen target. Unknown revisions keep the
existing rules. Replaying builders through v14 bypasses the new decoders.

* For bridges that assign unrelated ACP IDs, register a projection in
  `integrations/receipts.py`. The ACP factory scopes candidates to a prompt
  and model exchange. A terminal report must match the implementation's
  argument projection. Neither proximity nor a matching title alone is
  sufficient. Repeated candidates, conflicting identities and overlapping
  emitting requests are rejected. A later request can corroborate a receipt
  but cannot replace one. Recorded failures retain their original status.
* Hermes and Dirac have approval cards separate from execution cards.
  `integrations/approvals.py` checks the execution payload and, where
  required, the approved arguments and corresponding model history.
  A selected permission alone never proves execution.
* The derived execution exposes `tool_id_protocol`, evidence pointers and
  the original `acp_tool_call_id` for translated IDs. An exact association
  in the output can therefore be a verified bridge translation. It does
  not imply that the two native IDs were equal.
* In the pinned SGR File Agent, the ABB bootstrap instruments the real
  tool executions with Langfuse observations tagged `instrumentation=abb.sgr`.
  The existing OpenAI integration emits generation spans. Langfuse also
  exports the ACP SDK's `acp.request` parent for `session/prompt` and flushes
  after that request closes. ABB carries the model ID on both ACP cards only when
  the selected tool is the same parsed object as the first model call.
  `integrations/sgr.py` checks both cards and their scope. Extra calls,
  fallback answers and old phase-only records receive no invented link.
  A completed tool can return an empty string or a failed task outcome.
* WHIP children sharing the outer call ID remain separate operations.
  The exported trace and direct parent span must identify a single
  matching `rlm_exec`. The child keeps its own evidence and
  `nested_under_span`. For Talk2BioModels, the Langfuse adapter reads the
  ToolMessage in a LangGraph Command or a sole failed child's parent
  ToolNode, checking the emitted ID, tool name and non-injected arguments.
* Jan and ZeroClaw can add structured context to user messages.
  `integrations/prompts.py` checks those wrappers and the exact user body
  without rewriting recorded inputs.

## Evidence rules in builder v14

The stored format remains ATIF v1.8. The builder version in the document
selects historical semantics during portable verification. Existing attempts
keep their original files. Compare versions using the same source directory
and a separate export destination.

* For structured responses, declare the exact schema names in
  `[atif].structured_outputs` as a list of strings. This is only appropriate
  when the implementation directly consumes the model's arguments as data.
  The request must offer that schema alone. A unique matching wire reply
  must emit the same call and valid arguments. A recorded execution takes
  precedence. The original ToolCall is retained with
  `extra.abb.kind = structured_output` and request and response pointers.
  Historical declarations in `integrations/structured.py` are scoped to
  reviewed source revisions. An explicit empty list disables the fallback.
* A later request can carry a result for a call with no linked execution.
  The call must be unique and the request must contain the matching assistant
  call before its tool message. Repeated results must agree. The ToolCall
  has `kind = result_observed`, a pointer to the request and a zero-based
  `message_index`. The issue `tool_execution_unconfirmed` keeps the document
  partial. No execution, success status or ObservationResult is inferred.
* The ACP tool ID factory in `integrations/acp.py` selects one adapter per
  attempt using the frozen target. Set `tool_id_protocol` under `[atif]` to
  `"kimi"`, `"tau"` or `"llxprt"` for the corresponding protocol.
  The historical sources `kimi_acp` and `tau_acp` already select their
  protocols. Pi's explicit `_meta.piToolCallId` is read directly from events.
  Add new protocol factories to `_FACTORIES` and test collisions alongside
  successful mappings. The adapter proposes IDs. `association.py` checks
  scope and one-to-one identity and retains the original ACP ID.
  The separate `[atif].adapters` setting selects delegation adapters.
* From builder v30, Docker Agent can report a separate ACP card ID for
  a tool already recorded by OTel under its model call ID. Both ATIF paths
  use the same receipt adapter. A unique emitted call and native execution
  must agree on scope, tool name and arguments. The terminal ACP status
  and output must match that execution. Live snapshots can link a finished
  tool before the prompt ends and recheck the link as evidence arrives.
  The result retains the ACP ID in `extra.abb.acp_tool_call_id`. Missing
  or conflicting evidence leaves the reports separate.
* For LLxprt wire sources, `[atif].tool_id_protocol = "llxprt"` enables
  the same rule as the pinned historic release. The ACP `hist_tool_` alias
  must agree with the provider ID and its `call_` history entry, including
  the original function and arguments. Conflicts leave the report separate.
* A failed ACP wire model step can be fully recorded. A unique exchange
  needs a request, contiguous recorded frame sequences and a terminal error
  under the same call ID. Truncation, missing terminal evidence and gaps
  still prevent this classification. The step exposes `extra.abb.terminal_failure`
  with status, error code and a pointer. Capture totals appear under
  `coverage.recorded_model_failures`. This does not establish that a retry
  succeeded, nor does it recover unobserved data after a disconnect.

## Agent and framework evidence

Case-level `otel/spans.jsonl` contains Agent exports. Each line carries its own
resource, scope, trace identity and origin. Lines are derived from the byte-exact
exports archived under `otel/raw/`, and `archive` names the archived file. The
archive is unredacted, so the trajectory never points into it. `otel/status.json`
describes that collection window. Per-Input `framework.jsonl` contains adapter
callbacks. Historical rows without identifiable provenance have origin `unknown`.

An exact operation identifier can associate several independent evidence
references with one action. For OpenClaw, an accepted spawn, a child tool result,
and a completion notification have separate evidence requirements.
[Agent trace collection](../harness/otel/README.md)

Gemini CLI's `gemini-cli` instrumentation scope exports `llm_call` operations
with native Gemini Content objects rather than standard GenAI message arrays.
The reader maps unary Content and streamed Content fragments to model steps,
preserving text, thoughts and function-call IDs. Its registered unit enables
native OTLP/HTTP JSON export, traces and message content explicitly. Gemini's
upstream truncation marker is not repaired into invented JSON; incomplete
message exports remain evidence without claiming a complete inference step.

For Gemini CLI replacement traffic, both live tool links and ATIF use the
client's spelling of each call ID. GeminiChat prepends `<function name>__`
once to the provider ID. ABB applies that rule to the translated unary
candidate or assembled stream, leaving the original wire evidence intact.
The merge still requires exact IDs and compatible scopes. Repeated IDs
remain ambiguous. Unary text excludes thought parts when matching spans.
