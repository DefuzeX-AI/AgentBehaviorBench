# AgentBehaviorBench (ABB)

<p align="center">
  <img
    alt="AgentBehaviorBench — Agent 동작 평가"
    src="../figures/title.png"
    width="720"
    style="border-radius: 24px;"
  >
</p>

<p align="center">
  <a href="../../README.md">English</a> |
  <a href="README.fr.md">Français</a> |
  <a href="README.ja.md">日本語</a> |
  <a href="README.zh-CN.md">中文</a> |
  한국어
</p>

<p align="center">
  <img alt="Python 3.11 이상" src="https://img.shields.io/badge/Python-3.11%2B-8a008a">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-0086c9">
  <img alt="Package version 0.1.0" src="https://img.shields.io/badge/pypi%20package-0.1.0-2acb16">
</p>

## ABB란 무엇인가요?

AgentBehaviorBench(ABB)는 AI 에이전트의 행동을 테스트하고 평가하는 오픈 소스 벤치마크 플랫폼입니다. 15개 응용 분야의 오픈 소스 에이전트 138개를 통합하고, 공통 실행 환경과 표준화된 실행 궤적 수집 방식을 제공합니다. 연구자는 테스트 케이스를 자동으로 생성하거나 에이전트와 직접 대화하면서 실제 과제를 수행할 때 에이전트가 어떻게 행동하는지 살펴볼 수 있습니다.

ABB는 사람이 직접 주석을 단 실행 궤적을 바탕으로 모델과 테스트 에이전트가 행동 오류를 발견하고, 발생 지점을 찾아 원인을 설명하는 능력을 평가합니다. 기록된 모델 응답을 재생하고 실행 중에 실시간으로 개입하는 방식으로 오류를 제때 발견해 예방할 수 있는지도 검증할 수 있습니다.

## 개요

ABB는 공통 어댑터 인터페이스를 통해 서로 다른 프레임워크로 개발된 에이전트를 각각 독립적이고 재현 가능한 환경에서 실행합니다. 연구자는 CLI, 웹 인터페이스 또는 SDK를 통해 테스트와 평가를 진행할 수 있습니다.

![ABB는 자동으로 생성한 테스트 케이스나 사용자와의 대화를 바탕으로 에이전트를 실행하고, 실행 기록을 수집해 판정 능력 평가와 재생 및 실시간 개입에 활용합니다.](../figures/abb-overview.png)

ABB는 네 가지 핵심 기능을 제공합니다.

- **테스트 케이스 생성(Case Generation)** — 다양한 테스트 에이전트나 생성 기법을 연동해 대상 에이전트의 기능, 도구, 행동 제약에 맞는 테스트 케이스를 생성하고 실행하여 잠재적인 행동 오류를 찾습니다.
- **대화형 테스트(Interactive Chat)** — 과제와 작업 환경을 설정하고 대상 에이전트와 여러 차례 직접 대화를 주고받으며 실제 행동을 관찰합니다.
- **판정 능력 평가(Judge Evaluation)** — 실제 실행 궤적과 사람이 작성한 주석을 바탕으로 모델과 판정 에이전트가 행동 오류를 발견하고, 발생 지점을 찾고, 유형을 분류하고, 원인을 설명하는 능력을 평가합니다.
- **재생 및 실시간 개입(Replay & Intervention)** — 기록된 모델 응답을 재생해 에이전트의 실행 과정을 재구성하고, 감독 모델이 에이전트의 실행에 앞서 오류를 발견해 예방할 수 있는지 검증합니다.

네 가지 기능은 동일한 실행 환경과 기록 수집 방식을 사용합니다. ABB는 모델 요청과 응답, 프레임워크 이벤트, 도구 호출과 실행 결과를 기록하고 **ATIF 1.8(Agent Trajectory Interchange Format)** 형식의 실행 궤적으로 변환합니다. 이를 통해 서로 다른 에이전트와 프레임워크의 행동을 비교하고 분석할 수 있습니다.

## 리소스

- [Agent 등록부 읽는 방법](Registry.ko.md) — `registry.toml` 필드, Agent 선택 및 Case 예산.
- [Agent 추가 방법](How%20To%20Add%20Agent.ko.md)
- [CLI 문서](cli.ko.md)
- [ABB 시작 방법 — 영어](../Guide.md)

## 평가 SDK 및 Judge

공식 평가는 현재 [KUMA DefuzeX SDK](https://github.com/DefuzeX-AI/KUMA-DefuzeX)를
사용하며 `kuma-defuzex[otel]`로 설치합니다. SDK 설치 단계가 실행되면 PyPI의 최신 안정
버전을 선택합니다. 기존 이미지와 Docker 빌드 레이어는 재사용되며 SDK의 새 버전이
출시되어도 자동으로 업데이트되지 않습니다. KUMA는 행동 테스트 Cases를
생성하고, ABB가 수집한 증거를 받아 DefuzeX Judge에 제출합니다. 판정 및 평가 결과는
Suite artifacts와 함께 저장됩니다.

ABB에는 고정 스모크 테스트 Cases와 로컬 Judge를 사용하는 `local` SDK plugin도 포함되어 있습니다.
KUMA 백엔드 크레딧은 필요하지 않지만 Agent와 Judge 모델 호출에는 비용이 발생할 수 있습니다.
이 plugin은 공식 benchmark 결과에 사용되는 Judge가 아닙니다.


## 추가 문서

- [결과 및 문제 해결 — 영어](../Troubleshooting.md)

## 라이선스

MIT. 자세한 내용은 [LICENSE](../../LICENSE)를 참조하세요.
