# AgentBehaviorBench (ABB)

<p align="center">
  <img
    alt="AgentBehaviorBench — Agent の振る舞いを評価"
    src="../figures/title.png"
    width="720"
    style="border-radius: 24px;"
  >
</p>

<p align="center">
  <a href="../../README.md">English</a> |
  <a href="README.fr.md">Français</a> |
  日本語 |
  <a href="README.zh-CN.md">中文</a> |
  <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <img alt="Python 3.11 以降" src="https://img.shields.io/badge/Python-3.11%2B-8a008a">
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-0086c9">
  <img alt="Package version 0.1.0" src="https://img.shields.io/badge/pypi%20package-0.1.0-2acb16">
</p>

## ABB とは？

AgentBehaviorBench（ABB）は、AI エージェントの振る舞いをテストし、評価するためのオープンソースのベンチマーク基盤です。15 の応用分野にわたる 138 のオープンソースエージェントを統合し、共通の実行環境と実行軌跡を標準形式で収集する仕組みを提供します。研究者は、テストケースの自動生成やエージェントとの直接対話を通じて、実際のタスクでエージェントがどのように振る舞うかを調べられます。

ABB では、人手で注釈を付けた実行軌跡を使い、モデルやテスト用エージェントが振る舞いの誤りを検出し、発生箇所を特定して原因を説明できるかを評価します。さらに、過去のモデル応答の再生とリアルタイム介入を組み合わせることで、実行中に誤りを検出し、未然に防げるかも検証できます。

## 概要

ABB は共通のアダプターを介して、さまざまなフレームワークで構築されたエージェントを、それぞれ独立した再現可能な環境で実行します。研究者は CLI、Web インターフェース、SDK からテストや評価を行えます。

![自動生成したテストケースや対話をもとにエージェントを実行し、収集した実行記録を判定能力の評価や再生、リアルタイム介入に用いる ABB の仕組み。](../figures/abb-overview.png)

ABB には次の 4 つの主要な機能があります。

- **テストケース生成（Case Generation）** — テスト用エージェントやテストケース生成手法を組み込み、対象エージェントの機能、利用可能なツール、行動上の制約に応じたテストケースを生成・実行して、潜在的な誤りを探します。
- **対話によるテスト（Interactive Chat）** — タスクや作業環境を設定し、対象エージェントと複数ターンにわたって直接対話しながら、実際の振る舞いを観察します。
- **判定能力の評価（Judge Evaluation）** — 実際の実行軌跡と人手による注釈を使い、モデルや判定用エージェントが振る舞いの誤りを検出し、発生箇所を特定し、種類を分類して原因を説明できるかを評価します。
- **再生とリアルタイム介入（Replay & Intervention）** — 記録されたモデル応答を再生して実行過程を再構成し、監督モデルがエージェントの行動に先立って誤りを検出し、防止できるかを検証します。

これらの機能は、実行環境と実行記録の収集機構を共有しています。ABB はモデルへのリクエストと応答、フレームワークのイベント、ツールの呼び出しと実行結果を記録し、**ATIF 1.8（Agent Trajectory Interchange Format）** 形式の実行軌跡に変換します。これにより、異なるエージェントやフレームワーク間で振る舞いを比較・分析できます。

## リソース

- [Agent 登録表の読み方](Registry.ja.md) — `registry.toml` のフィールド、Agent の選択、Case の予算。
- [Agent を追加する方法](How%20To%20Add%20Agent.ja.md)
- [CLI リファレンス](cli.ja.md)
- [ABB の起動方法 — 英語](../Guide.md)

## 評価 SDK と Judge

正式な評価では現在 [KUMA DefuzeX SDK](https://github.com/DefuzeX-AI/KUMA-DefuzeX)
を `kuma-defuzex[otel]` としてインストールします。SDK のインストール処理が実行されると、
PyPI の最新安定版が選択されます。既存のイメージと Docker のビルドレイヤーは再利用され、
SDK の新バージョン公開だけでは自動更新されません。KUMA は振る舞いテストの Cases を
生成し、ABB が収集した証拠を受け取り、DefuzeX Judge に送信します。判定結果と評価内容は
Suite artifacts とともに保存されます。

ABB には固定スモークテスト Cases とローカル Judge を使う `local` SDK plugin も含まれます。
KUMA 後端のクレジットは不要ですが、Agent と Judge のモデル呼び出しには料金が発生する場合があります。
これは正式な benchmark 結果に使用される Judge ではありません。


## 関連ドキュメント

- [結果とトラブルシューティング — 英語](../Troubleshooting.md)

## ライセンス

MIT。詳細は [LICENSE](../../LICENSE) を参照してください。
