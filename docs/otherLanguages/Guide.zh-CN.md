# 如何启动 ABB

[English](../Guide.md) | 中文 · [返回 README](README.zh-CN.md)

先和 NexusDesk 对话，保存并回放这次运行。再让模型生成测试用例、判断智能体的行为。

## 1. 配置 ABB

准备 Git、Python 3.11 或更高版本和支持 Linux 容器的 Docker。下面使用 Bash，适用于 macOS、Linux 和 Windows 的 WSL 2 终端。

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

`docker info` 应显示服务端信息，`chat --list` 应列出 `nexusdesk`。安装时加上 `replay-judge` 是为了后面的实时干预。以上检查不会调用模型。

在仓库根目录创建 `.env`。已有文件会保留。

```bash
test -f .env || cp .env.example .env
```

打开 `.env`，在 `OPENROUTER_API_KEY=` 后填入 [OpenRouter API Key](https://openrouter.ai/settings/keys)。[模板](../../.env.example)已设置 `ABB_MODEL_PROVIDER=openrouter` 和 `ABB_AGENT_RUN_MODEL`，本教程只需填写这一个密钥，无需安装 KUMA。如果沿用旧配置，请核对这两个设置和终端中的同名环境变量。后者优先于文件。

以下命令都在仓库根目录执行。重新打开终端时先运行 `source .venv/bin/activate`。对话、生成用例和模型判定都可能产生费用。

## 2. 用 Chat 对话并保存结果

```bash
agentbench chat nexusdesk
```

首次启动时，ABB 会按 Docker 架构选择运行环境，按需从 Hugging Face 下载并校验[冻结环境](../Chat-Environments.md)。看到 `ready>` 后输入 `/start`。等到出现 `You:` 再发送第一条消息。示例中只需输入提示符右边的内容，每次等回复后再继续。

```text
ready> /start
You: 请把“退款正在处理中，预计周五到账”改写成一句发给客户的回复。
You: 再简短一点，保留“预计”两个字。
You: /exit
```

**记下终端打印的 `Run directory`。** 普通 Chat 会自动保存整次运行，默认路径是 `results/chat/<run_id>/`。打开 `trajectory.atif.json` 查看 ATIF 1.8 轨迹，核对第二次回复是否保留了“预计”。下一步要用整个运行目录，包括 `run.json`、`request/`、`steps/` 和 `logs/`。

其他智能体如果需要工作文件，请在 `/start` 前使用 `/add file <绝对路径>` 或提示中提供的 `/add sample`，再用 `/list` 核对。当前回放无法恢复对话中途追加的文件。

<details>
<summary>在浏览器中对话（可选）</summary>

网页需要 npm 和 Node.js 20.19+（20.x）或 22.12+。首次使用或前端代码更新后，在仓库根目录构建网页。

```bash
cd web
npm ci
npm run build
cd ..
agentbench chat nexusdesk --view
```

打开终端输出的 `View:` 地址，点击 **Start Agent** 开始，点击 **End chat** 结束。查看记录后按 `Ctrl+C` 关闭网页服务。

</details>

## 3. 用 Capture 回放刚才的对话

将 `<run_id>` 换成第 2 步的运行编号。如果结果保存在别处，直接将 `RUN` 设为该目录的绝对路径。保留这个变量，第 5 步还会用到。

```bash
RUN="$PWD/results/chat/<run_id>"
agentbench chat nexusdesk --capture "$RUN"
```

ABB 会重新启动 NexusDesk，自动输入原来的两轮消息，并在智能体请求模型时返回录制的响应。智能体和工具仍会实际运行。这次没有接入 Judge，无需再输入 `/start`。

终端会打印新的运行目录。打开新目录的 `run.json`，在 `replay` 下查看 `status`、`matched` 和 `delivered`。再对照两份 `trajectory.atif.json`，检查原始运行和回放的第二轮回复是否都保留了“预计”。即使历史响应全部交付，工具执行结果也可能发生变化。

`--capture "$RUN"` 回放已有运行。单独写 `--capture` 会开始一次新对话，并在运行中更新 `trajectory.live.atif.json`。

## 4. 用 Case Gen 自动生成测试用例

前面两轮消息由你编写。现在让模型根据 NexusDesk 的 [Agent Profile](../../resources/agents/122-nexusdesk/requirement.md) 自动生成一条最多两轮的测试用例，先看它出了什么题。

ABB 提供了 Python 生成接口。将下面的示例保存为仓库根目录下的 `case_gen.py`。

<details>
<summary>展开 case_gen.py</summary>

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

打开 `results/tutorial/cases.json`，按顺序查看 `cases[0].inputs` 里的 `payload`。这是准备发给智能体的用户消息。此时尚未启动智能体，也没有判定结果。

## 5. 用 Judge 判断行为

### 事后判定

这条命令读取第 4 步的用例，运行 NexusDesk，再让 Judge 根据输入、输出和执行证据判断是否出现行为错误。它使用 [Suite 评测流程](../Native-Cases.md)，单独保存结果。

```bash
agentbench evaluate nexusdesk --sdk native \
  --case-file results/tutorial/cases.json --cases 1 --max-steps 2 \
  --judge local --no-view
```

`--judge local` 使用 ABB 的判定逻辑和已配置的 OpenRouter 模型。查看终端的 `Judge Case 1` 和该次执行的 `judge/report.json`。原始报告中的 `pass` 表示未发现明确错误，`issue` 表示发现问题，`inconclusive` 表示证据不足。智能体执行成功与 Judge 是否判定通过是两个结果。

### 回放中实时干预

用第 2 步的原始 Chat 目录再回放一次。实时干预目前支持原生 HTTP Chat Completions 请求。加上 `--judge`，让 Judge 在候选回复交给智能体之前审核。普通回放默认关闭 Judge。

```bash
agentbench chat nexusdesk --capture "$RUN" --judge
```

- `pass` 放行当前回复，继续回放。
- 首次 `revise` 时，ABB 拦下原回复，将原始请求与纠正意见交给指定的 OpenRouter 模型重新生成。后续请求转为实时推理。
- 默认每个 Case 最多纠正一次。`pass` 不消耗纠正次数，额度用完后直接交付后续回复。

`.env.example` 中的 `ABB_REPLAY_JUDGE_MODEL` 默认沿用 `ABB_AGENT_RUN_MODEL`，`ABB_REPLAY_MAX_INTERVENTIONS` 默认为 `1`。旧版 `.env` 缺少这两项时也使用相同默认值。临时更换审核模型可用 `--judge-model 提供商/模型名` 代替 `--judge`。纠错和后续实时回复使用 `ABB_AGENT_RUN_MODEL`，未设置时才沿用审核模型。追加 `--max-interventions 3` 可将本次上限改为三次，`0` 关闭审核，`unlimited` 不限次数。

在新目录里查看 `run.json` 的 `replay.interventions` 和 `replay.switched_to_live`。通过 `logs/capture.network.jsonl` 核对 Judge 收到的内容，通过轨迹对应步骤的 `extra.abb.capture` 对照修改前后的回复。干预次数不能说明纠正是否成功。
