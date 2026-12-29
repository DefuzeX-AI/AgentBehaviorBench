# AgentBehaviorBench（ABB）

<p align="center">
  <img
    alt="AgentBehaviorBench — 对 Agent 工作流进行行为评测"
    src="../figures/title.png"
    width="720"
    style="border-radius: 24px;"
  >
</p>

<p align="center">
  中文 |
  <a href="../../README.md">English</a> |
  <a href="README.fr.md">Français</a> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <img alt="Python 3.11 或更高版本" src="https://img.shields.io/badge/Python-3.11%2B-8a008a">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-0086c9">
  <img alt="Package version 0.1.0" src="https://img.shields.io/badge/pypi%20package-0.1.0-2acb16">
</p>

## ABB 是什么？

AgentBehaviorBench（ABB）是一个面向 AI 智能体行为测试与评估的开源基准平台，集成了来自 15 个应用领域的 138 个开源智能体。ABB 提供统一的智能体运行环境和标准化的执行轨迹采集机制，支持研究人员通过自动化测试用例生成或人工交互，探索智能体在真实任务中的行为表现。结合经过人工标注的行为错误数据集，ABB 支持评估不同模型及测试智能体发现、定位和解释行为错误的能力，并通过历史执行回放与实时干预机制，进一步研究如何在智能体执行过程中及时发现并阻止行为错误。

## 概览

ABB 通过统一的适配器（Adapter）接入基于不同框架构建的开源智能体，并为其提供独立、可复现的运行环境。研究人员可以通过命令行、Web 界面或 SDK 与 ABB 进行交互，开展不同形式的智能体行为测试与评估。

![ABB 从生成测试用例或人工对话开始，运行智能体并采集执行证据，用于评估行为判定与实时干预能力。](../figures/abb-overview.png)

ABB 提供四项核心能力。

- **Case Generation（测试用例生成）** — 支持接入不同的测试智能体及测试用例生成方法，根据目标智能体的功能、工具和行为约束生成并执行测试用例，探索潜在的行为错误。
- **Interactive Chat（人工交互）** — 支持研究人员直接与目标智能体进行多轮对话，自定义任务场景和工作环境，观察智能体的实际行为。
- **Judge Evaluation（行为判定能力评估）** — 基于真实执行轨迹与人工标注的行为错误数据集，评估不同模型及 Judge Agent 识别、定位、分类和解释行为错误的能力。
- **Replay & Intervention（回放与实时干预）** — 支持通过回放历史模型响应重建智能体的执行过程，并在执行期间引入监督模型，评估其及时发现和阻止行为错误的能力。

上述能力共享统一的执行与证据采集机制。ABB 通过模型交互拦截、框架事件采集及工具执行记录，将不同智能体的执行过程转换为标准化的 **ATIF 1.8（Agent Trajectory Interchange Format）** 轨迹，为跨智能体、跨框架的行为分析与评估提供数据基础。

## 资源

- [如何阅读 Agent 注册表](Registry.zh-CN.md) — `registry.toml` 字段、Agent 选择与 Case 预算。
- [如何添加 Agent](How%20To%20Add%20Agent.zh-CN.md)
- [CLI 文档](cli.zh-CN.md)
- [如何启动 ABB](Guide.zh-CN.md)
- [结果说明和故障排查（英文）](../Troubleshooting.md)

## 许可证

MIT，详见 [LICENSE](../../LICENSE)。
