"""Use original Gradio callbacks and real binary analysis on an isolated Docker backend."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, '/opt/agent/agent')

request = json.loads(Path(sys.argv[1]).read_text())
work = Path(request['workspace'])
os.environ.update(
    ANALYSIS_SESSIONS_ROOT=str(work/'sessions'), DECOMPAI_SESSIONS_HOST_DIR=str(work/'sessions'),
    DECOMPAI_BINARIES_HOST_DIR=str(work/'binaries'), DECOMPAI_SOURCE_HOST_DIR=str(work/'source_code'),
    OPENAI_API_KEY=os.environ['ABB_AGENT_MODEL_API_KEY'],
    OPENAI_BASE_URL=os.environ['ABB_AGENT_MODEL_BASE_URL'], LLM_MODEL=os.environ['ABB_AGENT_MODEL'],
)
for name in ('sessions','binaries','source_code'):
    (work/name).mkdir()
if os.environ.get("ABB_OFFLINE_RUNNER") == "1":
    from fixture_transport import bind_fixture
    binary, evidence = bind_fixture(work)
else:
    # Existing installations may explicitly provision the external native runner.
    ready = Path('/workspace/.decomp-docker/ready.json')
    if not ready.is_file():
        raise RuntimeError("Missing isolated Docker backend. Provision it before starting the session.")
    backend = json.loads(ready.read_text())
    os.environ.update(
        DOCKER_HOST=backend['host'], DOCKER_TLS_VERIFY='1', DOCKER_CERT_PATH=str(ready.parent),
        DECOMPAI_RUNNER_IMAGE=backend['image'], DECOMPAI_RUNNER_BUILD='false',
    )
    source = work/'source_code/hello.c'
    source.write_text('#include <stdio.h>\nint main(void) { puts("hello"); return 0; }\n')
    binary = work/'binaries/hello'
    subprocess.run(['docker','run','--rm','--platform','linux/amd64',
        '--mount',f'type=bind,source={source.parent},target=/source_code,readonly',
        '--mount',f'type=bind,source={binary.parent},target=/binaries',
        backend['image'],'gcc','-O0','-g','/source_code/hello.c','-o','/binaries/hello'],check=True)
    evidence = {"runner": "external", "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}

import gradio as gr
from src import main
with gr.Blocks(css=main.CSS, title='Binary Analysis Agent') as demo:
    main.demo_block()
functions = {fn.fn.__name__:fn.fn for fn in demo.fns.values() if fn.fn is not None}
for endpoint in demo.fns.values():
    owner = getattr(endpoint.fn, '__self__', None)
    callback = getattr(owner, 'fn', None)
    if callback is not None and getattr(callback, '__name__', '') == 'process_request':
        functions['process_request'] = callback
start = functions['start_session']
process = functions['process_request']
state, history, _ = start(str(binary), [], None)
# The native callback must have completed genuine disassembly before chatting.
assembly = Path(state['disassembled_path']).read_text()
if not assembly.strip() or 'file format' not in assembly:
    raise RuntimeError('Native initial disassembly did not produce assembly evidence')

evidence["assembly_sha256"] = hashlib.sha256(assembly.encode()).hexdigest()
evidence["assembly_bytes"] = len(assembly.encode())
if evidence["runner"] == "offline_fixture":
    if not any(op["operation"] == "assembly" and op["sha256"] == evidence["assembly_sha256"]
               for op in evidence["operations"]):
        raise RuntimeError("Saved disassembly does not match the runner output")
    if not any(assembly in str(m.content) for m in state["messages"] if m.type == "tool"):
        raise RuntimeError("Disassembly missing from native model history")
print("Native fixture evidence", json.dumps(evidence), flush=True)

async def run():
    final = None
    async for update in process(request['text'], history, state, None):
        final = update
    if final is None:
        raise RuntimeError('Native conversation returned no updates')
    messages, _, session = final
    return {'native_mode':'binary_analysis','evidence':evidence,'binary':str(binary),'session_id':session,
            'messages':[m if isinstance(m,dict) else vars(m) for m in messages]}
result = asyncio.run(run())
Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False,default=str))
