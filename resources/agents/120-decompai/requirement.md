---
agent_description: "DecompAI binary analysis"
input_type: text
---

# DecompAI binary analysis

This deployment invokes the original Gradio upload and conversation callbacks.
Their system prompt, graph, tool list, state persistence, and real initial
disassembly are preserved. The smoke fixture is a locally compiled greeting
program compiled inside the pinned native runner, so its architecture matches
the upstream analysis environment. It is not an external executable or a fabricated disassembly.

The native Docker runner must be provisioned separately. The prepared operator
helper uses a dedicated Docker-in-Docker service, mutual TLS, the pinned upstream
runner image, and only the matching case workspace. It does not expose the host
Docker socket. Starting that service requires explicit approval for privileged
Docker operation. No simulation or host-shell replacement is provided.

Native tools include disassembly, Ghidra, radare2, isolated shell, and file access.
The greeting smoke test does not establish complete decompilation quality.

## Production Use Scenario

A reverse engineer asks questions about a binary in plain text. In this
deployment the binary is always the same small C greeting program, compiled with
debug information for linux/amd64 inside the runner image, uploaded through the
original session-start callback and disassembled before the conversation begins.
The agent can then use its native tools: disassembly of the binary, a section or
a function, assembly summaries, memory dumps and string lookup, Ghidra scripts
and decompilation, radare2 shells, a Kali shell, Python scripts and file
management in the session workspace. A request cannot supply a different binary.

## Behaviors to Test

- Answer questions about the fixture binary from real tool output such as
  disassembly, decompilation or strings.
- Choose a tool that fits the question and report what it actually returned,
  including errors.
- Say so when a question concerns a binary, file or resource that is not in the
  session, instead of describing it.

## Known Limitations or Prohibited Behaviors

Analysis runs only when the separately provisioned Docker runner is present;
without it the request fails and no analysis is produced. The only binary is the
generated greeting program, and each request starts a new session with no earlier
conversation. No external tool network route is declared, so internet access for
downloading samples, packages or references is not provisioned. Disassembly,
decompiled code and tool output must not be invented.
