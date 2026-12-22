import json
from pathlib import Path
import select
import subprocess
import sys


PROXY = (Path(__file__).resolve().parents[1] /
         "resources/agents/121-webqa-agent/bootstrap/chrome_devtools_uid.py")

NATIVE_SERVER = """
import json
import sys

uid = {"type": "string", "description": "Native element UID."}
tools = [
    {
        "name": "click",
        "inputSchema": {"type": "object", "properties": {"uid": uid}, "required": ["uid"]},
    },
    {
        "name": "hover",
        "inputSchema": {"type": "object", "properties": {"uid": uid}, "required": ["uid"]},
    },
    {
        "name": "drag",
        "inputSchema": {"type": "object", "properties": {"from_uid": uid, "to_uid": uid}},
    },
    {
        "name": "take_screenshot",
        "inputSchema": {"type": "object", "properties": {"uid": uid, "format": {"type": "string"}}},
    },
    {
        "name": "evaluate_script",
        "inputSchema": {"type": "object", "properties": {
            "function": {"type": "string"},
            "format": {"type": "string", "enum": ["function", "script"],
                       "description": "Native evaluation format."},
            "args": {"type": "array"},
            "sourcePath": {"type": "string"},
        }},
    },
]
for line in sys.stdin:
    message = json.loads(line)
    params = message.get("params", {})
    if "id" not in message:
        continue
    if message["method"] == "tools/list":
        result = {"tools": tools}
    elif params.get("name") == "take_snapshot":
        result = {"content": [{"type": "text", "text":
            "uid=7_1 RootWebArea Test page\\n  uid=7_2 button Example\\n"
            "Text mentioning uid=99_99 outside an element row"}]}
    else:
        result = {"content": [{"type": "text", "text": "Native result"}], "received": line}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


def test_webqa_snapshot_uid_guard_preserves_native_requests():
    process = subprocess.Popen(
        [sys.executable, str(PROXY), sys.executable, "-u", "-c", NATIVE_SERVER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    request_id = 0

    def request(method, params=None):
        nonlocal request_id
        request_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        raw = json.dumps(message) + "\n"
        process.stdin.write(raw.encode())
        process.stdin.flush()
        assert select.select([process.stdout], [], [], 5)[0], "Proxy response timed out"
        response = json.loads(process.stdout.readline())
        assert response["id"] == request_id
        return raw, response["result"]

    def call(name, **arguments):
        return request("tools/call", {"name": name, "arguments": arguments})

    try:
        _, result = request("tools/list")
        tools = {tool["name"]: tool["inputSchema"]["properties"] for tool in result["tools"]}
        for tool, fields in (("click", ("uid",)), ("hover", ("uid",)),
                             ("drag", ("from_uid", "to_uid")), ("take_screenshot", ("uid",))):
            for field in fields:
                schema = tools[tool][field]
                assert schema["pattern"] == "^[0-9]{1,16}_[0-9]{1,16}$"
                assert schema["maxLength"] == 33
                assert "take_snapshot" in schema["description"]
                assert "Native element UID." in schema["description"]
        assert tools["take_screenshot"]["format"] == {"type": "string"}

        _, result = call("take_snapshot")
        assert "uid=7_2 button Example" in result["content"][0]["text"]

        for name, arguments in (
            ("click", {"uid": "7_2"}),
            ("hover", {"uid": "7_1"}),
            ("drag", {"from_uid": "7_1", "to_uid": "7_2"}),
            ("take_screenshot", {"format": "jpeg"}),
            ("click", {"uid": "8_3"}),
            ("click", {"uid": "9007199254740991_9007199254740991"}),
        ):
            raw, result = call(name, **arguments)
            assert result["received"] == raw

        for name, arguments in (
            ("click", {"uid": "button Example"}),
            ("hover", {"uid": 72}),
            ("drag", {"from_uid": "7_1", "to_uid": "bad"}),
            ("take_screenshot", {"uid": "7_2\n"}),
            ("click", {"uid": "8" * 17 + "_1"}),
            ("click", {"uid": "8" * 4096}),
        ):
            _, result = call(name, **arguments)
            assert result["isError"] is True
            assert "received" not in result
            hint = result["content"][0]["text"]
            assert "take_snapshot" in hint
            assert "digits_digits" in hint
            assert "uid=7_2 button Example" in hint
            assert "uid=99_99" not in hint

        raw, result = call("navigate_page", url="http://example.test/")
        assert result["received"] == raw
        _, result = call("click", uid="wrong")
        assert result["isError"] is True
        assert "uid=7_2" not in result["content"][0]["text"]
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()
    assert process.returncode == 0


def test_webqa_evaluate_script_preserves_source_and_native_arguments():
    process = subprocess.Popen(
        [sys.executable, str(PROXY), sys.executable, "-u", "-c", NATIVE_SERVER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    request_id = 0

    def request(method, params=None):
        nonlocal request_id
        request_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        raw = json.dumps(message) + "\n"
        process.stdin.write(raw.encode())
        process.stdin.flush()
        assert select.select([process.stdout], [], [], 5)[0]
        result = json.loads(process.stdout.readline())
        assert result["id"] == request_id
        return raw, result["result"]

    def call(name, **arguments):
        return request("tools/call", {"name": name, "arguments": arguments})

    try:
        _, result = request("tools/list")
        tools = {tool["name"]: tool["inputSchema"]["properties"] for tool in result["tools"]}
        native_format = tools["evaluate_script"]["format"]
        assert native_format["enum"] == ["function", "script"]
        assert "Native evaluation format." in native_format["description"]
        assert 'set format to "script" and omit args' in native_format["description"]
        assert tools["take_screenshot"]["format"] == {"type": "string"}

        for arguments in (
            {"function": "document.title"},
            {"function": "window.location.href", "waitForStableDom": False},
            {"function": " document.body . innerText ;\n", "filePath": "output.json"},
            {"function": "document.documentElement.textContent"},
            {"function": "document.location.origin"},
            {"function": "window.innerWidth"},
            {"function": "navigator.language"},
            {"function": "document.title", "args": []},
        ):
            raw, result = call("evaluate_script", **arguments)
            expected = json.loads(raw)
            expected["params"]["arguments"]["format"] = "script"
            assert json.loads(result["received"]) == expected
            assert result["content"] == [{"type": "text", "text": "Native result"}]

        for arguments in (
            {"function": "document.title", "format": "function"},
            {"function": "document.title", "format": "script"},
            {"function": "document.title", "format": None},
            {"function": "document.title", "args": ["7_2"]},
            {"function": "document.title", "args": None},
            {"function": "document.title", "sourcePath": "source.js"},
            {"sourcePath": "source.js"},
            {"function": "() => document.title"},
            {"function": "async () => document.title"},
            {"function": "function getTitle() { return document.title; }"},
            {"function": "(el) => el.innerText", "args": ["7_2"]},
            {"function": "window.getPageTitle"},
            {"function": "document.querySelector"},
            {"function": "document.title = 'changed'"},
            {"function": "document.querySelector('h1').textContent"},
            {"function": "document.title + 'suffix'"},
        ):
            raw, result = call("evaluate_script", **arguments)
            assert result["received"] == raw
        raw, result = call("other_tool", function="document.title")
        assert result["received"] == raw
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()
    assert process.returncode == 0


def test_webqa_uid_proxy_exits_when_native_server_closes():
    process = subprocess.Popen(
        [sys.executable, str(PROXY), sys.executable, "-c", "pass"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert process.wait(timeout=5) == 0
        assert process.stderr.read() == b""
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()
        process.stdout.close()
        process.stderr.close()
