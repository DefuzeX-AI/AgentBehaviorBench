# AgentBehaviorBench (ABB)

<p align="center">
  <img
    alt="AgentBehaviorBench — llama agents reviewing workflows"
    src="docs/figures/title.png"
    width="720"
    style="border-radius: 24px;"
  >
</p>

<p align="center">
  English |
  <a href="docs/otherLanguages/README.fr.md">Français</a> |
  <a href="docs/otherLanguages/README.ja.md">Japanese</a> |
  <a href="docs/otherLanguages/README.zh-CN.md">中文</a> |
  <a href="docs/otherLanguages/README.ko.md">한국어</a>
</p>

<p align="center">
  <img alt="Python 3.11 or newer" src="https://img.shields.io/badge/Python-3.11%2B-8a008a">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-0086c9">
  <img alt="Package version 0.1.0" src="https://img.shields.io/badge/pypi%20package-0.1.0-2acb16">
</p>

## What is ABB?

AgentBehaviorBench (ABB) is an open-source benchmark for testing and evaluating AI agent behavior. It brings together 138 open-source agents across 15 application domains in a common runtime with standardized trajectory collection. Researchers can generate test cases automatically or interact with agents directly to study how they behave on real tasks.

ABB pairs execution trajectories with human annotations to evaluate how well models and testing agents detect, locate, and explain behavioral errors. By replaying recorded model responses and allowing interventions during execution, researchers can also test whether a model can catch those errors in time to prevent them.

## Overview

ABB uses a common adapter interface to run agents built with different frameworks in isolated, reproducible environments. Researchers can work through the CLI, web interface, or SDK.

![Generated test cases and interactive chats lead to agent runs. ABB collects execution evidence for judge evaluation, replay, and live intervention.](docs/figures/abb-overview.png)

ABB supports four core capabilities.

- **Case Generation** — Connect a testing agent or a test generation method to generate and run cases based on the target agent’s capabilities, tools, and behavioral constraints.
- **Interactive Chat** — Set up a task and workspace, then interact with the target agent over multiple turns to observe what it does.
- **Judge Evaluation** — Use trajectories from real runs and human annotations to measure how well models and judge agents detect, locate, classify, and explain behavioral errors.
- **Replay & Intervention** — Replay recorded model responses to reconstruct an agent’s execution and test whether a supervising model can detect and prevent errors before the agent acts.

All four capabilities share the same runtime and evidence collection process. ABB captures model requests and responses, framework events, and tool calls and results. It converts these records into **ATIF 1.8 (Agent Trajectory Interchange Format)** trajectories so researchers can compare behavior across agents and frameworks.

<details>
<summary>How to interpret SDK evaluation results</summary>

Terminal summaries and result JSON expose `execution_status` separately from
`quality_gate`. An accepted evaluation with Judge verdict `issue` or
`insufficient_evidence` is `completed`, but its quality gate is `failed` and the
CLI still exits with code 1. `judge_status` is the verdict;
`judge_delivery_status` distinguishes `received`, `missing`, `service_failure`,
and `unknown`. A received report can still be rejected by the host.

Case records also expose `evidence_status`, `host_acceptance`, and
`host_trace_validation`. These come from SDK/host evidence; older results and
SDKs without this metadata report `unknown`. A Judge verdict of
`insufficient_evidence` does not by itself mean that evidence capture failed.
Agent and Suite records include `execution_counts` and `judge_counts`; Suite
counts are per Agent, with separate `case_execution_counts` for their planned
Cases, and an explicit `exit_code`. Cases of Agents never attempted are not
included in `case_execution_counts` because their planned counts are unavailable
in the terminal result model; those Agents are counted as skipped.

The legacy `status`, `passed`, `failed`, and `suite_passed` fields retain their
previous semantics for compatibility. New consumers should use the explicit
execution and quality-gate fields. Saved completed evaluations are reused by
`resume` even when their Judge verdict did not pass. Unknown acceptance metadata
on old or third-party SDK results does not introduce a new gate; explicit host
rejection, missing reports, and incomplete work cannot pass it.

</details>

## Resources

Agent integrations and source provenance are included; inner `agent/` source
folders are ignored local material. Supported Git sources are restored at their
pinned commits before execution. See [Agent source preparation](docs/Agent-Sources.md)
for installation inputs and manual source prerequisites.

- [Understanding the Agent registry](docs/Registry.md) — `registry.toml` fields, Agent selection, and Case budgets.
- [How to add an Agent](docs/How%20To%20Add%20Agent.md)
- [CLI reference](docs/cli.md)
- [Native cases and independent Judges (no KUMA required)](docs/Native-Cases.md)
- [Shared Python and JSON CLI evaluation service](docs/Evaluation-Service.md)
- [How to start ABB](docs/Guide.md)

## Evaluation SDK and Judge

Official evaluations currently use the
[KUMA DefuzeX SDK](https://github.com/DefuzeX-AI/KUMA-DefuzeX), installed as
`kuma-defuzex[otel]`. SDK installation selects the latest stable version available
from PyPI. Existing images and Docker build layers are reused; cached images do
not automatically update when a new SDK version is released. KUMA generates behavioral Cases, accepts the evidence
captured by ABB, and submits it to the DefuzeX Judge. The resulting verdict and
supporting assessment are stored with the Suite artifacts.

ABB also includes a `local` SDK plugin with fixed smoke-test Cases and a local
Judge. It requires no KUMA backend credit, but Agent and Judge model calls may
still incur costs. It is not the official Judge used for benchmark results.


## More documentation

- [Agent-owned result storage and trajectory archives](docs/Result-Storage.md)
- [Results and troubleshooting](docs/Troubleshooting.md)
- [Per-Case execution timelines and persisted timings](docs/Runtime-Timings.md)

## License

MIT. See [LICENSE](LICENSE).
