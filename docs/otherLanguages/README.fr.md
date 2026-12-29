# AgentBehaviorBench (ABB)

<p align="center">
  <img
    alt="AgentBehaviorBench — évaluation du comportement des Agents"
    src="../figures/title.png"
    width="720"
    style="border-radius: 24px;"
  >
</p>

<p align="center">
  <a href="../../README.md">English</a> |
  Français |
  <a href="README.ja.md">日本語</a> |
  <a href="README.zh-CN.md">中文</a> |
  <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <img alt="Python 3.11 ou version ultérieure" src="https://img.shields.io/badge/Python-3.11%2B-8a008a">
  <img alt="Licence MIT" src="https://img.shields.io/badge/License-MIT-0086c9">
  <img alt="Version du package 0.1.0" src="https://img.shields.io/badge/pypi%20package-0.1.0-2acb16">
</p>

## Qu’est-ce qu’ABB ?

AgentBehaviorBench (ABB) est une plateforme de référence open source pour tester et évaluer le comportement des agents d’IA. Elle réunit 138 agents open source issus de 15 domaines d’application et propose un environnement d’exécution commun ainsi qu’un format standardisé de collecte des trajectoires. Pour étudier le comportement des agents sur des tâches réelles, les chercheurs peuvent générer automatiquement des cas de test ou dialoguer directement avec les agents.

À partir de trajectoires d’exécution annotées manuellement, ABB permet d’évaluer la capacité des modèles et des agents de test à détecter, à localiser et à expliquer les erreurs de comportement. En rejouant les réponses enregistrées du modèle et en autorisant des interventions en cours d’exécution, les chercheurs peuvent aussi déterminer si un modèle repère ces erreurs à temps pour les éviter.

## Vue d’ensemble

Grâce à une interface commune d’adaptation, ABB exécute des agents issus de différents frameworks dans des environnements isolés et reproductibles. Les chercheurs peuvent utiliser la ligne de commande, l’interface web ou le SDK.

![ABB exécute les agents à partir de cas de test générés ou de dialogues interactifs et recueille les traces nécessaires à l’évaluation des juges, au rejeu et à l’intervention en temps réel.](../figures/abb-overview.png)

ABB propose quatre fonctionnalités principales.

- **Génération de cas de test (Case Generation)** — Intégrer un agent de test ou une méthode de génération pour créer et exécuter des cas adaptés aux capacités, aux outils et aux contraintes de comportement de l’agent cible.
- **Dialogue interactif (Interactive Chat)** — Définir la tâche et l’espace de travail, puis dialoguer avec l’agent cible sur plusieurs tours pour observer ses actions.
- **Évaluation des juges (Judge Evaluation)** — Mesurer, à partir de trajectoires réelles et d’annotations humaines, la capacité des modèles et des agents juges à détecter, à localiser, à classer et à expliquer les erreurs de comportement.
- **Rejeu et intervention en temps réel (Replay & Intervention)** — Rejouer les réponses enregistrées du modèle pour reconstituer le déroulement d’une tâche et vérifier si un modèle de supervision peut détecter et prévenir une erreur avant que l’agent n’agisse.

Ces quatre fonctionnalités reposent sur le même système d’exécution et de collecte de données. ABB enregistre les requêtes et les réponses des modèles, les événements des frameworks ainsi que les appels d’outils et leurs résultats. ABB convertit ces données en trajectoires au format **ATIF 1.8 (Agent Trajectory Interchange Format)** pour comparer les comportements d’un agent ou d’un framework à l’autre.

## Ressources

- [Comprendre le registre des Agents](Registry.fr.md) — Champs de `registry.toml`, sélection des Agents et budgets de Cases.
- [Ajouter un Agent](How%20To%20Add%20Agent.fr.md)
- [Référence CLI](cli.fr.md)
- [Démarrer ABB — anglais](../Guide.md)

## SDK d’évaluation et Judge

Les évaluations officielles utilisent actuellement le
[SDK KUMA DefuzeX](https://github.com/DefuzeX-AI/KUMA-DefuzeX), installé via
`kuma-defuzex[otel]`. L’installation du SDK sélectionne la dernière version stable
sur PyPI. Les images et couches Docker existantes sont réutilisées et ne sont pas
actualisées automatiquement à chaque nouvelle version du SDK. KUMA génère les Cases comportementaux, reçoit les
preuves collectées par ABB et les transmet au Judge DefuzeX. Le verdict et son
évaluation sont enregistrés avec les artifacts de la Suite.

ABB inclut également un plugin SDK `local` avec des Cases de contrôle fixes et un
Judge local. Aucun crédit backend KUMA n’est requis, mais les appels modèle de
l’Agent et du Judge peuvent être payants. Ce plugin n’est pas le Judge officiel des benchmarks.


## Documentation complémentaire

- [Résultats et dépannage — anglais](../Troubleshooting.md)

## Licence

MIT. Voir [LICENSE](../../LICENSE).
