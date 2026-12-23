# DecompAI classroom profile

Run `agentbench chat decompai` from ABB. The worker image compiles
`fixture/tickets.c` in a separate stage and checks the program's exit code.
Only the ELF enters the final image. Ask a single question about this fixture.
The agent does not need a file attachment. Each prompt has its own workspace.

The native Gradio start_session and process_request callbacks own upload,
state, initial disassembly and conversation. ABB forwards only the last native
assistant text via ACP. The original state stays in the case workspace during
the run. The stderr evidence records SHA-256 digests for the binary and actual
analysis output. The ATIF source is acp_wire. Initial analysis occurs during
upload, before model inference, so it appears in the model input history.

With runtime.resources.offline_runner enabled, ABB starts a non-root companion
from the same image without network, host mounts, model credentials or access
to a Docker daemon. Only its Unix socket volume is mounted read-only in the
worker. The companion checks readiness before the worker starts. ABB removes
the companion and its anonymous volume when the session closes.

This is a limited transport for one fixture. It replaces the upstream
run_command_in_docker transport in the task process with a request to the
companion. Only file and objdump on the exact session copy of the built-in ELF
are accepted. Both programs run in the companion on the matching immutable ELF.
The command string is never executed by a shell in the companion. Other
runner tools fail explicitly. The original application source, model prompt,
tool registrations and Gradio callbacks are unchanged. This does not provide
the full upstream runner or support general reverse engineering.

The pre-existing external backend profile remains separate. It requires a
previously provisioned backend before task start and no longer waits 540 seconds.
