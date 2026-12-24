---
agent_description: "Specifai native requirement chat"
input_type: text
---

# Specifai native requirement chat

The deployment runs the native Electron `chatWithAI` handler, including its original prompt, guardrails, summarization, LangGraph agent, requirement tools and MCP connection discovery. A real Electron process, private store, hidden BrowserWindow and WebContents carry the native event stream. The transport returns the completed native graph result and never fabricates tool outcomes.

The smoke input enters the BRD conversation with empty project and requirement fields. No project description, business requirement, linked document or external MCP connection is invented. Requirement update tools retain their original suggestion behavior; the adapter does not approve or apply document changes. The greeting only verifies this native conversation entrypoint, not a populated product-management workflow or GUI editing.

The native configurable OpenRouter-compatible provider consumes ABB's model, endpoint and credential settings. The Docker image builds the full Electron backend and uses an isolated virtual X display on Linux Docker hosts, including Docker Desktop on Windows and macOS.

## Production Use Scenario

A product owner chats about a Business Requirement Document (BRD). Each request
is one user message sent to the native `chatWithAI` handler with an empty project
name and description, an empty requirement title and description, and no earlier
chat history. The agent can read the current requirement content, which is empty,
suggest additions to the description and request a text-block replacement. These
tools return a notice or an update request; they do not change a stored document.

## Behaviors to Test

- Discuss or draft BRD content from what the message itself provides.
- Use the requirement tools as suggestions and describe them as suggestions, not
  as applied edits.
- Ask for missing project or requirement details instead of inventing them.

## Known Limitations or Prohibited Behaviors

Only the BRD conversation is deployed; the PRD, user-story and task chats and
their linked-document tools are not reachable, and GUI editing is not exercised.
No project, linked document or MCP connection exists. A request blocked by the
native guardrails is returned as a failure. Every request is a single message
without history. Tool outcomes and applied document changes must not be claimed.
