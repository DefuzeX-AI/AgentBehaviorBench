"""Generate a Hugging Face card and a JSONL catalog from the published chat registry."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen
import zipfile

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


DESCRIPTIONS = {
    **{name: "Verified via OpenRouter with ABB_MODEL_PROVIDER=openrouter and ABB_AGENT_RUN_MODEL=deepseek/deepseek-v4.1-flash-1017. Requires OPENROUTER_API_KEY."
       for name in ("aster", "octomind", "oh-my-pi", "deepagentsjs")},
    "redcell": "Draft chat only. The worker and execution tools are excluded.",
    "oasis": "Verified on a generated local Python greeting with ABB_MODEL_PROVIDER=openrouter and ABB_AGENT_RUN_MODEL=deepseek/deepseek-v4.1-flash-1017. Requires OPENROUTER_API_KEY.",
    "minimax-code": "Answers a Python question via the native MiniMax provider. Requires a MiniMax API key.",
    "kit": "Answers a direct Python question via ACP.",
    "gptme": "Explains Python lists and tuples in a chat turn.",
    "deer-flow": "Drafts a release checklist for a Python command-line package.",
    "agents": "Drafts a short library opening notice.",
    "vibe-blog": "Generates a practical article about organizing books. CC BY-NC-SA 4.0.",
    "wharttest": "Starts a boundary test design workflow and asks for user input.",
    "aiagents4pharma": "Explains graph nodes and edges with a library example. No research tools were tested.",
    "aurora": "Drafts a maintenance plan.",
    "chemgraph": "Counts the atoms in a water molecule without a simulation.",
    "curie": "Asks for missing parameters before a sorting experiment. The run stopped at clarification.",
    "datagen": "Pauses for the user's choice to regenerate a hypothesis or continue the research process.",
    "foam-agent": "Explains a cavity-flow tutorial.",
    "medrax": "Checks what input is needed before analysis.",
    "testzeus-hercules": "Checks the title of an example web page.",
    "vibesurf": "Checks a public page heading.",
    "gpt-home": "Calculates a grocery list from the requested number of lunches.",
    "aix-db": "Explains a SQL query in plain language.",
    "catwiki": "Reports unavailable search without inventing a policy. No knowledge base or embedding service is configured.",
    "chat-gun": "Summarizes an editorial note.",
    "docmind-ai-llm": "Checks which claims a short document supports.",
    "gaia": "Turns meeting notes into a concise summary.",
    "jar3d-meta-expert": "Clarifies requirements through an interview.",
    "nexusdesk": "Handles an order support question.",
    "obdiag": "Explains how to prepare a diagnostic session.",
    "onemancompany": "Prepares a shift handoff.",
    "ontocast": "Models museum information as a graph.",
    "optimizer": "Explains fund terminology. Upstream license: PolyForm Noncommercial 1.0.0.",
    "joysafeter": "Designs a customer feedback workflow without executing it.",
    "vibe-blog": "Drafts a short design post.",
    "langalpha": "Checks the percentage change in reported revenue.",
    "mate": "Explains a chess opening move in algebraic notation.",
    "row-bot": "Creates a local text inventory in a scratch directory.",
    "yuxi": "Edits a short note into a two-question FAQ.",
    "ai-optimizer": "Rewrites a maintenance announcement in plain language.",
    "evoscientist": "Designs an experiment to compare Python list and set lookups.",
    "giga-agent": "Summarizes weekly totals from supplied figures.",
    "gpt-researcher": "Researches accessibility guidance for data tables.",
    "lambchat": "Prioritizes incoming support requests.",
    "ra-aid": "Implements a small Python utility and runs its unit tests.",
    "mcp-client-cli": "Uses a local memory tool to store a user preference.",
    "tablegpt-agent": "Computes an overall return rate from tabular order data.",
    "ai-data-science-team": "Analyzes the bundled bicycle sales data with pandas.",
    "intentkit": "Explains code snippets and suggests fixes.",
    "open-deepthink": "Explores a decision from multiple perspectives and compares options.",
    "openbot": "Answers standalone text prompts without external tools.",
}


def fetch(url):
    with urlopen(url, timeout=60) as response:
        return response.read()


def catalog(repo, arch, registry_path=None):
    hub = f"https://huggingface.co/datasets/{repo}"
    metadata = json.loads(fetch(f"https://huggingface.co/api/datasets/{repo}?blobs=true"))
    files = {item["rfilename"]: item for item in metadata["siblings"]}
    registry = f"resources/registry-{arch}.toml"
    raw_registry = registry_path.read_bytes() if registry_path else fetch(f"{hub}/resolve/{metadata['sha']}/{registry}")
    data = tomllib.loads(raw_registry.decode("utf-8-sig"))
    platform = "linux/" + arch

    def verified_row(agent):
        name = agent["agent_id"]
        pin = agent["chat_bundle"]["platforms"][platform]
        url = pin["huggingface_url"]
        if not url.startswith(hub + "/resolve/") or not url.endswith(f"/chat/{name}.zip"):
            raise ValueError(f"Unexpected package URL for {name}")
        raw = fetch(url)
        if hashlib.sha256(raw).hexdigest() != pin["sha256"]:
            raise ValueError(f"Package mismatch for {name}")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            bundle = json.loads(archive.read("bundle.json"))
            unit = tomllib.loads(archive.read("unit/agent.toml").decode("utf-8-sig"))
        image = bundle["image"]
        path = image["archive"]
        if (bundle["agent_id"] != name or bundle["platform"] != platform
                or files[path]["lfs"]["sha256"] != image["archive_sha256"]):
            raise ValueError(f"Worker identity mismatch for {name}")
        # Existing deployment notes describe the amd64 validation runs only.
        description = unit.get("display_name", name)
        if arch == "amd64":
            description = DESCRIPTIONS.get(name, description)
        elif name == "curie":
            description = "Native Chat asked for clarification on the sorting task. No completed experiment."
        elif name == "foam-agent":
            description = ("LG44-115 used Qwen3-4B with constrained decoding. Native icoFoam completed 100 "
                           "steps on a 10x10x1 mesh and wrote velocity and pressure at five times. Partial ATIF.")
        elif name == "joysafeter":
            description = ("Workflow design only. Returned an editorial manager, two specialists and two edges. "
                           "The wider backend and a security prompt example are omitted.")
        elif name == "testzeus-hercules":
            description = ("Functional testing build without security or CAPTCHA tools. Chromium reported that "
                           "the example page was unreachable. The heading assertion did not pass.")
        elif name == "medrax":
            description = "CPU Chat verified on PNG size limits. Image tools require separately prepared weights and were not tested."
        return dict(agent=name, description=description,
                    framework=agent["framework"], platform=platform,
                    image_mb=round(files[path]["size"] / 1_000_000, 2),
                    atif_status=bundle["atif_status"],
                    command=f"agentbench chat {name} --registry {registry}",
                    upstream=agent["source"], source_revision=bundle["source_revision"],
                    package_url=url, image_url=url.rsplit("/chat/", 1)[0] + "/" + path)

    # Only fetch the small metadata packages. map preserves registry sort order.
    enabled = (agent for agent in data["agents"] if agent.get("enabled", True))
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(verified_row, sorted(enabled, key=lambda item: item["agent_id"])))
    if not rows or len({r["agent"] for r in rows}) != len(rows):
        raise ValueError("Empty or duplicate environment registrations")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=["amd64", "arm64"], default="amd64")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--registry", type=Path, help="Stage the catalog and registry in the same Hub commit")
    args = parser.parse_args()
    repo = "AgentBehaviorBench/agent-environments-" + args.arch
    rows = catalog(repo, args.arch, args.registry)
    table = "\n".join(
        f"| `{r['agent']}` | {r['description'].replace('|', '&#124;')} | {r['atif_status']} | {r['image_mb']:.2f} MB | "
        f"[ZIP]({r['package_url']}) · [TAR]({r['image_url']}) |" for r in rows)
    card = Path(__file__).with_name("chat_dataset_card.md").read_text(encoding="utf-8")
    card = card.replace("{{arch}}", args.arch).replace("{{repo}}", repo).replace("{{table}}", table)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (args.output / "README.md").write_text(card, encoding="utf-8")
    print(f"{repo}: {len(rows)} environments")


if __name__ == "__main__":
    main()
