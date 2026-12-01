---
license: mit
pretty_name: AgentBehaviorBench issue bundles
configs:
- config_name: default
  data_files:
  - split: train
    path: index.jsonl
---

# AgentBehaviorBench issue bundles

Reproduction packages for issues reported against AI coding agents. Each
package lets AgentBehaviorBench (ABB) start the agent version the issue was
reported for, replay the inputs that trigger it, and record the trajectory.

The table above lists every published issue. Files are organized by agent,
then by issue number:

```text
index.jsonl                 one row per issue; shown in the dataset viewer
images/<agent>-<version>.tar frozen Docker image: system, ABB worker dependencies and the agent build
<agent>/<issue number>.zip   the ABB unit for one issue: launcher and the settings that make the issue reachable
```

One image serves every issue reported against the same agent version, so a
second issue of that version downloads only a few kilobytes.

## Run an issue

With ABB installed, Docker running and a model provider configured:

```bash
agentbench issues opencode#58775 --run
```

ABB reads the issue's `case.json` from its own repository, downloads the
package and the image named there, checks their SHA-256 digests, starts the
agent in the chat page, sends the scenario inputs in order and saves the
trajectory. Add `--no-view` to run without the page.

Files are addressed by a URL pinned to a full commit of this repository, so a
later upload never changes what an existing `case.json` refers to.

## Columns of the index

| Column | Meaning |
| --- | --- |
| `agent`, `issue` | Agent ID in ABB and the upstream issue number |
| `title`, `issue_url` | The upstream report |
| `type` | `rebuild`: replayed in the downloaded historical environment |
| `reproduced_with_model` | The model the issue was reproduced with; a run uses whichever model ABB selects |
| `command` | The ABB command that replays the issue |
| `package`, `package_sha256` | Path of the package ZIP in this repository and its digest |
| `image`, `image_tag` | Path of the frozen image archive and the Docker tag it provides |

## What a package does not contain

- A model. The model is an external service chosen when the issue is run. An
  issue that depends on a model's behaviour may stop reproducing when that
  model is retired.
- Credentials. Nothing in a package or an image names a model or holds a key.
- A verdict. A run records what happened; whether the issue appeared is read
  from the trajectory.

## Licenses

The packaging files in this repository are released under the MIT license.
Each image contains third-party software, including the agent build and a
Debian system, which remain under their own licenses.
