---
license: other
pretty_name: AgentBehaviorBench | Linux {{arch}} environments
tags:
- agentbehaviorbench
- docker
- reproducibility
configs:
- config_name: default
  data_files:
  - split: train
    path: index.jsonl
---

# AgentBehaviorBench environments for Linux {{arch}}

Each row describes a frozen Docker worker for an AgentBehaviorBench (ABB) chat session.
The viewer reads a small catalog. Browsing it downloads no Docker images.
The `train` split groups the catalog entries for display. It contains no training conversations.

Licenses vary by worker. Check the [per-agent notices](https://huggingface.co/datasets/{{repo}}/tree/main/licenses)
and upstream terms before reuse or redistribution.

## Start a chat

Follow the [ABB setup guide](https://github.com/DefuzeX-AI/AgentBehaviorBench/blob/main/docs/Guide.md)
and [configure a model provider](https://github.com/DefuzeX-AI/AgentBehaviorBench/blob/main/docs/Model-Selection.md).
The default ABB model provider is `defuze_server`. To select another shared provider,
set `ABB_MODEL_PROVIDER` (for example `openrouter`), its API key and its model in `.env`.
Agents with a pinned provider require that provider's settings.

Run the following command from the ABB project root. The Docker server must report
`linux/{{arch}}` for this dataset.

```sh
docker version --format '{{.Server.Os}}/{{.Server.Arch}}'
```

Save the current
[registry](https://huggingface.co/datasets/{{repo}}/resolve/main/resources/registry-{{arch}}.toml)
as `resources/registry-{{arch}}.toml` in the project. List the available workers
and open a terminal chat with one of them.

```sh
agentbench chat --registry resources/registry-{{arch}}.toml --list
agentbench chat openbot --registry resources/registry-{{arch}}.toml
```

Look for `Using frozen worker`. At the terminal prompt, enter `/start`, send
your question, then enter `/exit` to close the session. For an Agent that
requires files, enter `/add sample` when offered or `/add file /absolute/path`
before `/start`.

For web chat, install npm and Node.js 20.19+ on 20.x or 22.12+, then build the viewer once from the project root.

```sh
npm --prefix web ci
npm --prefix web run build
agentbench chat openbot --registry resources/registry-{{arch}}.toml --view
```

In the browser, add any required files and select **Start Agent**.
ABB versions with automatic platform selection can also use `agentbench chat openbot`
or `agentbench chat openbot --view` once the platform registry is in place.

Replace `openbot` with the Agent ID in any row. ABB downloads the pinned configuration ZIP
and image archive as needed. Subsequent sessions reuse the local worker.
The model runs separately and may incur provider charges.

## Available workers

Each published worker completed a chat case and was restored from its exported image.
`partial` means some trace evidence was missing. Check the trace coverage before
using the run for analysis.

| Agent | Deployment | ATIF | Download size | Files |
| --- | --- | --- | ---: | --- |
{{table}}

## What the catalog records

Each ZIP includes the worker manifest and host configuration. The TAR contains the frozen
worker and its dependencies. Both links in a row refer to the same repository commit.
Sizes use decimal megabytes. The source revision identifies the recorded upstream commit.

`atif_status` describes the trajectory captured in the validation run. A complete record
means ABB found no gaps under the checks used for that run. It does not guarantee the
same model output or coverage of every tool and task.

The [license directory](https://huggingface.co/datasets/{{repo}}/tree/main/licenses)
contains ABB and upstream notices by Agent. Third-party components retain their own licenses.
