"""Configure only the model endpoint, then execute the native ACP CLI."""
import os

os.environ["OPENAI_API_KEY"] = os.environ["ABB_AGENT_MODEL_API_KEY"]
os.environ["OPENAI_BASE_URL"] = os.environ["ABB_AGENT_MODEL_BASE_URL"]
hooks = []
if os.environ.get("ABB_OTEL_PROFILE") == "node-auto" and os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") == "true":
    hooks = ["--import", "/opt/agent/bootstrap/langchain.mjs"]
os.execvp("node", ["node", *hooks, "/opt/agent/agent/libs/acp/dist/cli.js",
    "--model", "openai:" + os.environ["ABB_AGENT_MODEL"], "--workspace", "/workspace"])
