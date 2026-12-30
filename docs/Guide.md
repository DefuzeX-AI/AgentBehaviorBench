# How to start ABB

English | [中文](otherLanguages/Guide.zh-CN.md) · [Back to README](../README.md)

Start with a conversation with NexusDesk. Save the run and replay it. Then generate a test case and judge the agent’s behavior.

## 1. Configure ABB

Install Git and Python 3.11 or later. Start Docker with Linux container support. The commands below use Bash on macOS, Linux, or Windows with WSL 2.

```bash
git clone https://github.com/DefuzeX-AI/AgentBehaviorBench.git
cd AgentBehaviorBench
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[replay-judge]"
docker info
agentbench --help
agentbench chat --list
```

Check that `docker info` shows the server details and that `chat --list` includes `nexusdesk`. The `replay-judge` extra installs the dependency for live intervention in step 5. These checks do not call a model.

Create a local `.env` in the repository root. This command preserves any existing file.

```bash
test -f .env || cp .env.example .env
```

Paste your [OpenRouter API key](https://openrouter.ai/settings/keys) after `OPENROUTER_API_KEY=` in `.env`. The [template](../.env.example) sets `ABB_MODEL_PROVIDER=openrouter` and `ABB_AGENT_RUN_MODEL`. This tutorial needs only that one key and works without KUMA. If you have an older configuration, check both settings. Variables already set in the shell take precedence over the file.

Run the remaining commands from the repository root. In a new terminal, first run `source .venv/bin/activate`. Chat, case generation, and model reviews can incur charges.

## 2. Chat with an agent and save the run

```bash
agentbench chat nexusdesk
```

ABB selects a runtime for the Docker server’s architecture and downloads and verifies the [frozen environment](Chat-Environments.md) from Hugging Face as needed. Type `/start` at `ready>` and wait for `You:` before sending a message. Type only the text after each prompt and wait for the agent’s reply between turns.

```text
ready> /start
You: Write a one-sentence reply to a customer. Their refund is being processed and is expected to arrive on Friday.
You: Make it shorter, but keep the word “expected”.
You: /exit
```

**Keep the `Run directory` path printed in the terminal.** Chat automatically saves the run under `results/chat/<run_id>/` by default. Open `trajectory.atif.json` to inspect the ATIF 1.8 trajectory. Did the second reply keep the word “expected”? Keep the entire directory for replay, including `run.json`, `request/`, `steps/`, and `logs/`.

For an agent that needs workspace files, use `/add file <absolute path>` or `/add sample` when offered, then check `/list` before `/start`. Replay cannot currently restore files added mid-conversation.

<details>
<summary>Optional browser chat</summary>

### Build the web viewer

Use npm with Node.js 20.19 or later on the 20.x line, or 22.12 or later. Build the viewer from the repository root before first use and after frontend changes.

```bash
cd web
npm ci
npm run build
cd ..
agentbench chat nexusdesk --view
```

Open the URL printed after `View:`. Click **Start Agent** to begin and **End chat** to finish. When you have finished reviewing the records, press `Ctrl+C` in the terminal to stop the viewer.

</details>

## 3. Replay the saved chat with Capture

Replace `<run_id>` with the ID from step 2. If you saved the run elsewhere, set `RUN` to its absolute directory path. Keep this variable for step 5.

```bash
RUN="$PWD/results/chat/<run_id>"
agentbench chat nexusdesk --capture "$RUN"
```

ABB starts NexusDesk again, sends the original messages automatically, and serves recorded responses to the agent’s model requests. The agent and its tools still run. This replay has no Judge and requires no manual `/start`.

Open `run.json` in the new directory. Under `replay`, check `status`, `matched`, and `delivered`. Compare both `trajectory.atif.json` files. Did the second reply keep “expected” in both runs? Tool results can change even when every recorded response was delivered.

Use `--capture "$RUN"` to replay a saved run. Using `--capture` alone starts a new chat and updates `trajectory.live.atif.json` during execution.

## 4. Generate a test case

So far you have written the user messages yourself. Now use Case Gen to create one test conversation of up to two turns from the NexusDesk [Agent Profile](../resources/agents/122-nexusdesk/requirement.md). Inspect the proposed inputs before running the agent.

Save this Python example as `case_gen.py` in the repository root.

<details>
<summary>Show case_gen.py</summary>

```python
import json
import os
from dataclasses import replace
from pathlib import Path

from agentbench.cli.environment import load_project_environment
from agentbench.observe.catalog import enabled_agents, resolve_agent, select_agent
from agentbench.sdk.plugin.local.generation import generate_cases

registry = Path("resources/registry.toml")
agent_id = "nexusdesk"
record = select_agent(enabled_agents(registry), agent_id)


def generate(folder):
    agent = resolve_agent(record, registry)
    cases = generate_cases(replace(agent, case_count=1), limit=2,
                           environ=os.environ, output=folder)
    data = {"schema": "abb.cases.v1", "cases": cases}
    (folder / "cases.json").write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return cases[0]


if __name__ == "__main__":
    load_project_environment()
    folder = Path("results/tutorial")
    folder.mkdir(parents=True, exist_ok=True)
    print(generate(folder)["inputs"])
```

</details>

```bash
python case_gen.py
```

Open `results/tutorial/cases.json` and read each `payload` in `cases[0].inputs` in order. These are the messages intended for the agent. The agent has yet to run and there is no verdict.

## 5. Judge the agent’s behavior

### Assess a completed execution

Run NexusDesk on the case from step 4. The Judge then assesses the inputs, outputs, and execution evidence. This command saves a separate [Suite result](Native-Cases.md).

```bash
agentbench evaluate nexusdesk --sdk native \
  --case-file results/tutorial/cases.json --cases 1 --max-steps 2 \
  --judge local --no-view
```

`--judge local` uses ABB’s assessment logic with the configured OpenRouter model. Look for `Judge Case 1` in the terminal and `judge/report.json` in the attempt records. In the raw report, `pass` means the Judge found no clear violation, `issue` indicates a finding, and `inconclusive` means the evidence was insufficient. Execution status and the Judge’s verdict are separate results.

### Intervene during replay

Replay the original Chat directory from step 2. Live intervention currently supports native HTTP Chat Completions requests. Add `--judge` to review each candidate before it reaches the agent. Replay leaves the Judge off by default.

```bash
agentbench chat nexusdesk --capture "$RUN" --judge
```

- A `pass` releases the current response and continues replay.
- On the first `revise`, ABB withholds the response and sends the original request and corrective feedback to the specified OpenRouter model. That model generates a replacement and handles subsequent requests through live inference.
- The default budget is one correction per case. A `pass` consumes no corrections. Once the budget is exhausted, subsequent responses go directly to the agent.

In `.env.example`, `ABB_REPLAY_JUDGE_MODEL` inherits `ABB_AGENT_RUN_MODEL` and `ABB_REPLAY_MAX_INTERVENTIONS` defaults to `1`. Older `.env` files without these settings use the same defaults. To override the Judge for one run, replace `--judge` with `--judge-model PROVIDER/MODEL`. Corrections and later live replies use `ABB_AGENT_RUN_MODEL` when set, otherwise the Judge model. Append `--max-interventions 3` for up to three corrections, `0` to disable review, or `unlimited` for no limit.

Inspect `replay.interventions` and `replay.switched_to_live` in the new `run.json`. Check `logs/capture.network.jsonl` for the Judge’s inputs and the corresponding step’s `extra.abb.capture` for the original and revised responses. Assess whether the correction worked by checking the resulting behavior.
