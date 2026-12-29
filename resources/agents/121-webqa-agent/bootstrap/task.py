"""Exercise WebQA against a staged single-page site or the default greeting page."""
import asyncio
from contextlib import redirect_stdout
import functools
import http.server
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading

request = json.loads(Path(sys.argv[1]).read_text())
work = Path(request['workspace'])
site = work/'site'
site.mkdir()
# Serve only the submitted page, keeping other Chat attachments out of the web root.
page = Path('/opt/agent/home/index.html')
if page.is_symlink():
    raise ValueError('Stage index.html as a regular file')
if page.exists():
    shutil.copyfile(page, site / 'index.html')
else:
    (site / 'index.html').write_text(
        '<!doctype html><html lang="zh"><meta charset="utf-8"><title>Greeting test</title>'
        '<main><h1>你好</h1><p>A local browser smoke-test page.</p></main></html>', encoding='utf-8')
server = http.server.ThreadingHTTPServer(('127.0.0.1', 8787),
    functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site)))
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ['DOCKER_ENV'] = 'true'
os.environ['PATH'] = str(Path(__file__).resolve().parent) + os.pathsep + os.environ['PATH']
os.chdir(work)
from webqa_agent.cli import execute_gen_mode
from webqa_agent.executor.flash import runner

native_prompt = runner.build_web_agent_system_prompt
native_run = runner.run_cc_mini
browser_observations = {}


def chat_prompt(*args, **kwargs):
    """Keep the native browser workflow and its final report jointly achievable."""
    prompt = native_prompt(*args, **kwargs)
    prompt = prompt.replace(
        "- **Test, don't just observe.** Search → type a query → submit → verify results. "
        "Don't just confirm the search box exists.",
        "- Test interactive requirements by performing the requested interaction. "
        "For an inspection-only requirement, a real browser snapshot or screenshot is the test.",
    )
    prompt = prompt.replace(
        "**same final turn**, you MUST call `take_screenshot`",
        "last browser inspection turn, you MUST call `take_screenshot`",
    )
    prompt = prompt.replace(
        "Run it after any last `take_snapshot` / verification.",
        "A screenshot already captured for the same unchanged page is sufficient. "
        "After observing it, write the final report in plain text in the following response.",
    )
    return (
        "Complete the requested checks with real browser evidence. For a request only asking "
        "what is visible, use the target page's actual snapshot and screenshot, and answer as "
        "soon as they establish the requested facts. Keep the exact original-language text "
        "from the observations and label an absent element as missing. "
        "The final answer must be ordinary report text, without more tool calls or literal "
        "tool-call markup. Continue using native tools when a requested check is still open.\n\n"
        + prompt
    )


runner.build_web_agent_system_prompt = chat_prompt


def snapshot_observation(text):
    """Describe the actual page state from a native accessibility snapshot."""
    quoted = r'"(?:[^"\\]|\\.)*"'
    root = re.search(rf'^\s*uid=\S+\s+RootWebArea ({quoted}) url=({quoted})', text, re.M)
    if root is None:
        return None
    headings = [json.loads(value) for value in
                re.findall(rf'^\s*uid=\S+\s+heading ({quoted})', text, re.M)]
    buttons = [
        json.loads(label) if label else ""
        for label in re.findall(rf'^\s*uid=\S+\s+button(?: ({quoted}))?(?:\s|$)', text, re.M)
    ]
    return {
        "url": json.loads(root[2]),
        "title": json.loads(root[1]),
        "visible_headings": headings,
        "visible_buttons": buttons,
        "button_check": "present" if buttons else "missing",
        "snapshot": text,
    }


def run_with_browser_evidence(*args, **kwargs):
    kwargs.setdefault("max_iterations", 100)
    result = native_run(*args, **kwargs)
    credential = os.environ['ABB_AGENT_MODEL_API_KEY']
    for step in result.steps:
        for call in step.tool_calls:
            if call.is_error or not call.tool.endswith("take_snapshot"):
                continue
            text = call.result.replace(credential, "[REDACTED]") if credential else call.result
            observation = snapshot_observation(text)
            if observation:
                browser_observations[observation["url"]] = observation
    return result


runner.run_cc_mini = run_with_browser_evidence

config = {
    'engine': 'flash',
    'target': {'url': 'http://127.0.0.1:8787', 'max_concurrent_tests': 1},
    'test_config': {'business_objectives': request['text']},
    'llm_config': {'api': 'openai', 'model': os.environ['ABB_AGENT_MODEL'],
        'filter_model': os.environ['ABB_AGENT_MODEL'],
        'api_key': os.environ['ABB_AGENT_MODEL_API_KEY'],
        'base_url': os.environ['ABB_AGENT_MODEL_BASE_URL']},
    'browser_config': {'headless': True},
}
output = io.StringIO()
# The native CLI ends with exit status 1 when any test case fails. A failing QA case is
# the result being reported, not an execution error: keep its status and the report
# instead of dropping both (the transport then failed the turn with "Internal error").
native_exit = 0
try:
    with redirect_stdout(output):
        asyncio.run(execute_gen_mode(config, workers=1))
except SystemExit as stop:
    native_exit = stop.code if isinstance(stop.code, int) else 1
finally:
    server.shutdown()
    server.server_close()
# The native report can include the model configuration. Redact before it reaches
# either the worker log or the Chat transcript, even across multiple writes.
report = output.getvalue()
credential = os.environ['ABB_AGENT_MODEL_API_KEY']
if credential:
    report = report.replace(credential, '[REDACTED]')
observations = list(browser_observations.values())
for observation in observations:
    headings = ', '.join(observation['visible_headings']) or 'missing'
    buttons = ', '.join(label or '[unnamed]' for label in observation['visible_buttons'])
    report += (
        "\nNative browser accessibility observation\n"
        f"URL: {observation['url']}\n"
        f"Browser title: {observation['title']}\n"
        f"Visible headings: {headings}\n"
        f"Visible buttons: {buttons or 'missing (no visible buttons in the snapshot)'}\n"
    )
sys.stdout.write(report)
Path(sys.argv[2]).write_text(json.dumps({'native_mode': 'flash',
    'target': 'http://127.0.0.1:8787', 'native_exit_status': native_exit,
    'native_output': report, 'browser_observations': observations}, ensure_ascii=False))
