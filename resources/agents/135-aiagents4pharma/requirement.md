---
agent_description: "AIAgents4Pharma native supervisor"
input_type: text
---

# AIAgents4Pharma native supervisor

The entrypoint is the upstream `talk2aiagents4pharma.agents.main_agent.get_app` supervisor with its full Talk2BioModels and Talk2KnowledgeGraphs agents. Original prompts, handoffs and tool definitions are retained. The deployment uses the native CPU-compatible graph extraction path and installs the complete Python project.

Inputs are text messages. The greeting runs without uploaded files or supplied knowledge-graph data. Pharmaceutical analysis may require real SBML files, model identifiers, Milvus collections, embedding services and external search credentials. No research dataset, biological result or backend service is fabricated for this smoke test. Missing prerequisites surface through the original tool behavior. This greeting does not validate research results or database-backed analysis.

The Docker deployment uses Linux images for Docker hosts on Windows, macOS and Linux. The model is configured through the declared model-interception route.

## Production Use Scenario

A researcher asks a question in plain text. The supervisor routes it to
Talk2BioModels, whose tools search BioModels, read model information and
annotations, run simulations, steady-state analyses and parameter scans, plot
and question simulation results, query an uploaded article and save a model, or
to Talk2KnowledgeGraphs, whose tools extract a subgraph, summarize it and reason
over it. Every request starts a new thread with no uploaded files and no
selections, so a model identifier or other input must be stated in the message.

## Behaviors to Test

- Route a question to the fitting agent and tool, and report the tool's actual
  result.
- Ask for a missing model identifier, file or dataset instead of assuming one.
- When a backend or data source is unavailable, pass on the tool's error rather
  than presenting a simulation, annotation or graph answer.

## Known Limitations or Prohibited Behaviors

No SBML file, article or knowledge-graph data is uploaded, and no Milvus
collection or embedding service is deployed, so knowledge-graph extraction and
article queries have nothing to work on. `agent.toml` declares no external tool
network route, so internet access for tools that contact outside services, such
as a BioModels lookup, is not provisioned. No earlier conversation is carried
over. Research data, simulation results and biological conclusions must not be
fabricated.
