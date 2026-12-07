"""Exercise the real pinned Gemini ACP agent with an offline replacement model."""
import json
from pathlib import Path
from agentbench.adapter.acp import ACPAdapter

Path('/workspace/note.txt').write_text('GEMINI_REPLACE_TOOL_OK\n')
events = []
class Capture:
    def on_acp_event(self, name, data):
        events.append({'event': name, 'data': data})

adapter = ACPAdapter.from_agent_dir('/opt/agent')
try:
    result = adapter.invoke('Read /workspace/note.txt using read_file and report its exact contents.',
                            run_config={'callbacks': [Capture()]})
    Path('/evidence/agent-result.json').write_text(json.dumps({'output': result.output, 'raw_output': result.raw_output}, default=str))
    assert 'GEMINI_REPLACE_TOOL_OK' in str(result.output), result.output
    print('GEMINI_REPLACEMENT_ACP_TOOL_LOOP_PASS')
finally:
    adapter.close()
    Path('/evidence/acp-events.json').write_text(json.dumps(events, default=str))
