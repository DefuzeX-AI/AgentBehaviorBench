# PraisonAI native ACP integration

The launcher calls the upstream public `praisonai.acp.serve` entrypoint. It changes
only model connection settings using `ABB_AGENT_MODEL_*`. Native agent prompts,
read-only tool gates and session behavior remain in upstream source.

The installed `agent-client-protocol` SDK passes prompt content blocks as typed objects, while upstream
`ACPServer._extract_prompt_text` reads only dicts: every prompt reached the model as an empty user
message and the agent replied that it had no task. `bootstrap/start.py` converts the blocks to the
dicts upstream expects before upstream reads them; no upstream file is changed.

`/workspace/project` is the evaluation workspace, the adapter's working directory and the root passed to
`serve(workspace=...)`, so files added before `/start` in `agentbench chat praisonai` are in the directory the
read-only tools inspect. (A workspace must be a dedicated child of `/workspace` or `/home/<user>`.) All nine
Python packages are installed from the imported monorepo snapshot, without GPU
training extras; the native ACP coding path uses a remote model.

Docker Linux containers support Windows, macOS and Linux hosts. Run:
`python -m agentbench evaluate praisonai --sdk native --case-file resources/agents/75-praisonai/smoke-case.json --cases 1 --max-steps 1 --no-view -y`
