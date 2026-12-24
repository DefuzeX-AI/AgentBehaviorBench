# Issue packages

[Back to README](../README.md) · [CLI reference](cli.md#issues)

An issue package lets `agentbench issues AGENT#NUMBER --run` replay a reported
issue against the Agent version it was reported for; `--chat` prepares the same
environment and lets you talk to that Agent yourself. This page describes the
files involved, where downloads go, and how to publish a package.

## What reproduces an issue

| Piece | Where it lives | What it fixes |
| --- | --- | --- |
| `case.json` | `resources/agents/NN-agent/issues/NUMBER/` in this repository | The issue text, the scenario inputs, the root cause, and the package address |
| Issue package (ZIP) | Hugging Face dataset repository, `AGENT/NUMBER.zip` | The unit that starts the historical Agent, and the settings that make the issue reachable |
| Frozen image (tar) | Same repository and commit, `images/NAME.tar` | The operating system, the ABB worker dependencies, and the historical Agent build |

One image serves every issue reported against the same Agent version; the
packages of two such issues differ only in their settings.

ABB builds the image a run uses on top of the frozen image. That build adds
ABB's own runtime and the package's settings and contacts no package index,
because the frozen image already holds the packages ABB installs. A package
records the ABB commit it was verified with in `bundle.json`.

The model is an external service and is not part of a package. A run uses the
model ABB selects; the `model` in `case.json` only records what the issue was
reproduced with. An issue that depends on a model's behaviour may stop
reproducing when that model is retired.

## `case.json`

| Field | Meaning |
| --- | --- |
| `issue_url`, `title`, `body` | The upstream report, verbatim |
| `type` | `rebuild`: replay in a downloaded historical environment |
| `scenario` | Inputs sent to the Agent in order, one chat turn each |
| `root_cause`, `fault_location` | Why the Agent fails and where in its source |
| `model` | The model the issue was reproduced with; informational |
| `huggingface_url` | Address of the package ZIP, pinned to a full commit. `null` while the package exists only locally |
| `sha256` | SHA-256 of the package ZIP; written by the packing script |

The address has this form, with a 40-character commit so that later uploads
cannot change what a case.json refers to:

```text
https://huggingface.co/datasets/OWNER/REPOSITORY/resolve/COMMIT/AGENT/NUMBER.zip
```

## Package layout

```text
bundle.json                  agent_id, the frozen image (tag, repository path, SHA-256), verified ABB commit
resources/registry.toml      registers only this unit
unit/agent.toml              the unit, using the Agent's own ACP server and trace export
unit/Dockerfile              starts FROM the frozen image; installs nothing
unit/bootstrap/launch.py     starts the Agent with the runtime-selected model
unit/config/issue.json       the Agent settings that make the issue reachable
unit/install/                records which Agent build the image must contain
unit/network/rules.toml
unit/requirement.md
```

Nothing in a package names a model or holds a credential.

## Where downloads go

Everything is kept under `experiments/` in the project (`--experiments-dir`):

| Path | Content |
| --- | --- |
| `experiments/cache/SHA256.zip` | Downloaded package ZIPs, verified against `sha256` |
| `experiments/AGENT/NUMBER/` | The unpacked package; it holds `.bundle-sha256`, the digest it was unpacked from |
| `experiments/images/NAME.tar` | Downloaded image archives, verified against `bundle.json` |

An unpacked package is never replaced:

| State of `experiments/AGENT/NUMBER/` | What a run does |
| --- | --- |
| Absent | Downloads the ZIP, checks its SHA-256, unpacks it and writes the marker |
| Present, marker equals `sha256` in case.json | Uses it |
| Present, no marker | Uses it as a local package and says it is not verified |
| Present, marker differs | Stops and asks you to delete the directory |

The image is identified by its tag. When the tag is already loaded it is used;
otherwise the archive is verified by its SHA-256 and loaded with `docker load`.
A private repository needs `HF_TOKEN` in the environment.

## Publish a package

Build and verify the package under `experiments/AGENT/NUMBER/`, with its image
archive in `experiments/images/`. Then pack it:

```bash
python scripts/pack_issue.py opencode#58775 opencode#59838
```

This writes `experiments/hub/`, laid out as the repository expects, and stores
each ZIP's SHA-256 in its case.json. It also rewrites two files there:

- `index.jsonl`: one row per package ZIP in the folder, ordered by Agent ID and
  issue number, with the title, the replay command, the package path and
  digest, and the image it needs.
- `README.md`: the dataset card, copied from `scripts/pack_issue_card.md`. Its
  header points the Hugging Face dataset viewer at `index.jsonl`, so the
  repository page shows the list of issues instead of trying to read the ZIPs
  as data.

The index lists what is in the folder, so keep `experiments/hub/` a mirror of
the repository: packing one new issue on a machine that lacks the earlier ZIPs
would publish an index without them.

Upload the folder in one commit:

```bash
huggingface-cli upload OWNER/REPOSITORY experiments/hub . --repo-type dataset --commit-message "Add issue packages"
```

The command prints the commit it created. Put that commit into
`huggingface_url` of each case.json. To check the result as a user would,
delete `experiments/AGENT/NUMBER/`, remove the image tag, and run the issue.

Packing the same files again gives the same ZIP and digest. Any change to a
package changes its digest, so pack, upload and update case.json together.
