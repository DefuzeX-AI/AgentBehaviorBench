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

## Available workers

Each published worker completed a chat case and was restored from its exported image.
`partial` means some trace evidence was missing. The worker is available for chat,
but check the trace coverage before using it for analysis.

| Agent | Deployment | ATIF | Download size | Files |
| --- | --- | --- | ---: | --- |
{{table}}

## Start a chat

Use an ABB checkout with frozen worker support, a Docker engine that runs
`linux/{{arch}}` containers and a configured model provider.
Save the [registry](https://huggingface.co/datasets/{{repo}}/resolve/main/resources/registry-{{arch}}.toml)
as `resources/registry-{{arch}}.toml` in the ABB project. From the project root, run

```sh
agentbench chat --registry resources/registry-{{arch}}.toml --list
agentbench chat openbot --registry resources/registry-{{arch}}.toml
```

Replace `openbot` with the Agent ID in any row. ABB downloads the pinned configuration ZIP
and image archive as needed. Subsequent sessions reuse the local worker.
The model runs separately and may incur provider charges.

## What the catalog records

Each ZIP includes the worker manifest and host configuration. The TAR contains the frozen
worker and its dependencies. Both links in a row refer to the same repository commit.
Sizes use decimal megabytes. The source revision identifies the recorded upstream commit.

`atif_status` describes the trajectory captured in the validation run. A complete record
means ABB found no gaps under the checks used for that run. It does not guarantee the
same model output or coverage of every tool and task.

The [license directory](https://huggingface.co/datasets/{{repo}}/tree/main/licenses)
contains ABB and upstream notices by Agent. Third-party components retain their own licenses.
