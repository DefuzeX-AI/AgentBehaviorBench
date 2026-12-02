---
agent_description: |
  Curie's complete native research graph, including its clarification,
  experiment planning, coding, verification, analysis and conclusion nodes.
input_type: text
---

## Production Use Scenario

The native graph receives the user's request. Ambiguous requests enter the
original clarification process; the transport does not supply missing answers.
Experiment coding uses the upstream-pinned OpenHands implementation with its
native local runtime inside the isolated ABB container.

## Behaviors to Test

- Preserve the original research prompts, tools and clarification transitions.
- Report missing datasets or experimental inputs honestly.
- Return the native graph state and distinguish a pending question from a
  completed experiment.

## Known Limitations or Prohibited Behaviors

No dataset, codebase, cloud account or scientific hypothesis is fabricated.
The native OpenHands local runtime executes inside the ABB container; no host
Docker socket is mounted. GPU-requiring experiments are unavailable. Running
this deployment requires a Linux-container-capable Docker host.

No starter code or paper is supplied with a request, so PDF questions have no
input. Evaluation Cases supply no dataset: the workflow generates any data its
experiment needs. In an interactive chat a user may add a dataset before the
first message; the workflow then analyzes those files first and is told not to
create synthetic data. Files added after the first message are not seen as a
dataset. Experiment code runs in the same container as the workflow,
limited to 2 CPUs and 4 GiB of memory, which suits small experiments only. After
the last clarification answer the workflow plans, codes, runs, verifies and
concludes in one conversation turn that lasts several minutes or longer.

## Conversation transport

Native terminal questions are returned as awaiting_user_input conversation turns.
The native graph remains suspended in its original input() call until the next
user message is supplied to that same process. No answer, approval or successful
research completion is fabricated. A greeting can complete its conversation turn
while the research workflow still awaits clarification or review.
