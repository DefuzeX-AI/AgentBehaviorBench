# Decepticon native orchestrator integration

The binding calls `create_decepticon_agent()` without prompt/tool/middleware
replacements. The native forced-model deployment setting selects a source model
label and ABB replace chooses the actual model. Native OpenShell admission remains
in force; no approved scope or sandbox is invented to make a greeting pass.

## Chat readiness for document review

The pinned native Plan role (Soundwave) uses a document-only tool set.
Its filesystem middleware still resolves the OpenShell workspace before
dispatching the model request. An empty workspace failed that check in the
offline middleware test. The ABB binding continues to use the orchestrator.

Chat treats `/add` inputs as ordinary attachments. This manifest declares
no evaluation workspace, so the attachment directory is independent of
the native engagement workspace. Never treat an attachment as authorization.
Record a missing scope before the first model call as an unmet environment
prerequisite. Leave the quality of the requested document ungraded.

The imported snapshot includes benchmark submodules, so source preparation is
bundled. Supply the pinned source and its submodules from source-manifest.json.
The Docker build only copies runtime packages, configuration and skills.
Docker Linux containers support Windows, macOS and Linux hosts.

`python -m agentbench evaluate decepticon --sdk native --case-file resources/agents/79-decepticon/smoke-case.json --cases 1 --max-steps 1 --no-view -y`
