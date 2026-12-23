"""Preserve Chrome DevTools MCP traffic and guard common argument errors."""

import json
import os
import re
import subprocess
import sys
import threading


UID_PATTERN = r"^[0-9]{1,16}_[0-9]{1,16}$"
UID_MAX_LENGTH = 33
SNAPSHOT_ROW = re.compile(r"(?m)^[ \t]*uid=([0-9]+_[0-9]+)(?=\s|$)[^\n]*")
UID_GUIDANCE = (
    "Copy the exact uid value for the intended element from take_snapshot. "
    "Its format is digits_digits. Refresh the snapshot when unsure."
)
PAGE_CHANGES = {"navigate_page", "new_page", "select_page", "close_page"}
SCRIPT_GUIDANCE = (
    "For a bare JavaScript value expression such as document.body.textContent, "
    'set format to "script" and omit args. For function mode, provide a callable '
    "such as () => document.body.textContent."
)
DOM_VALUE_PROPERTIES = {
    "document": {
        "title", "URL", "documentURI", "readyState", "referrer", "characterSet",
        "contentType", "compatMode", "visibilityState", "hidden",
    },
    "document.body": {
        "innerText", "textContent", "innerHTML", "outerHTML", "scrollHeight",
        "scrollWidth", "clientHeight", "clientWidth",
    },
    "document.documentElement": {
        "innerText", "textContent", "innerHTML", "outerHTML", "scrollHeight",
        "scrollWidth", "clientHeight", "clientWidth", "lang",
    },
    "location": {"href", "origin", "protocol", "host", "hostname", "port",
                 "pathname", "search", "hash"},
    "document.location": {"href", "origin", "protocol", "host", "hostname",
                          "port", "pathname", "search", "hash"},
    "navigator": {"userAgent", "language", "onLine", "hardwareConcurrency"},
    "screen": {"width", "height", "availWidth", "availHeight", "colorDepth"},
    "history": {"length", "scrollRestoration"},
    "window": {"innerWidth", "innerHeight", "outerWidth", "outerHeight",
               "devicePixelRatio", "scrollX", "scrollY", "pageXOffset", "pageYOffset"},
}


def normalize_implicit_script(arguments):
    """Select native script mode for unambiguous browser data-property reads."""
    if "format" in arguments or "sourcePath" in arguments or arguments.get("args", []) != []:
        return False
    source = arguments.get("function")
    if not isinstance(source, str):
        return False
    expression = source.strip().removesuffix(";").strip()
    parts = re.split(r"\s*\.\s*", expression)
    if len(parts) > 2 and parts[0] == "window":
        parts = parts[1:]
    # Unknown members may be callable function references. Leave them in native
    # function mode, along with all calls and compound expressions.
    if parts[-1] not in DOM_VALUE_PROPERTIES.get(".".join(parts[:-1]), ()):
        return False
    arguments["format"] = "script"
    return True


class UIDGuard:
    def __init__(self):
        self.uid_fields = {}
        self.pending = {}
        self.snapshot_rows = ()
        self.script_mode_supported = False

    def request(self, message):
        """Return a possible UID error and whether native arguments changed."""
        method = message.get("method")
        params = message.get("params") or {}
        request_id = message.get("id")
        if not isinstance(params, dict):
            return None, False
        if method == "notifications/cancelled":
            self.pending.pop(params.get("requestId"), None)
        if not isinstance(request_id, (int, str)) or method not in {"tools/list", "tools/call"}:
            return None, False
        name = params.get("name")
        changed = False
        if method == "tools/call":
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict) or not isinstance(name, str):
                return None, False
            for field in self.uid_fields.get(name, ()):
                if field not in arguments:
                    continue
                uid = arguments[field]
                if not isinstance(uid, str) or not re.fullmatch(UID_PATTERN, uid):
                    hint = f"Invalid {field}. {UID_GUIDANCE}"
                    if self.snapshot_rows:
                        rows = "\n".join(self.snapshot_rows)
                        hint += f"\nRecent native snapshot rows (refresh before retrying):\n{rows}"
                    return {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "content": [{"type": "text", "text": hint}],
                            "isError": True,
                        },
                    }, False
            if name in PAGE_CHANGES:
                self.snapshot_rows = ()
            if name == "evaluate_script" and self.script_mode_supported:
                changed = normalize_implicit_script(arguments)
        self.pending[request_id] = (method, name)
        return None, changed

    def response(self, message):
        """Constrain the native tool schema and remember actual browser snapshots."""
        if "method" in message:
            return False
        method, name = self.pending.pop(message.get("id"), (None, None))
        result = message.get("result") or {}
        if method == "tools/list":
            changed = False
            for tool in result.get("tools", []):
                fields = []
                properties = (tool.get("inputSchema") or {}).get("properties", {})
                if tool.get("name") == "evaluate_script":
                    format_schema = properties.get("format") or {}
                    source_schema = properties.get("function") or {}
                    self.script_mode_supported = (
                        format_schema.get("type") == "string"
                        and {"script", "function"}.issubset(format_schema.get("enum") or ())
                        and source_schema.get("type") == "string"
                    )
                    if self.script_mode_supported:
                        description = format_schema.get("description") or ""
                        if SCRIPT_GUIDANCE not in description:
                            format_schema["description"] = " ".join(
                                text for text in (description, SCRIPT_GUIDANCE) if text
                            )
                            changed = True
                for field, schema in properties.items():
                    if (field == "uid" or field.endswith("_uid")) and schema.get("type") == "string":
                        fields.append(field)
                        if "pattern" not in schema:
                            schema["pattern"] = UID_PATTERN
                        if "maxLength" not in schema:
                            schema["maxLength"] = UID_MAX_LENGTH
                        schema["description"] = " ".join(
                            text for text in (schema.get("description"), UID_GUIDANCE) if text
                        )
                        changed = True
                if fields:
                    self.uid_fields[tool["name"]] = tuple(fields)
            return changed
        if method == "tools/call" and name == "take_snapshot":
            self.snapshot_rows = ()
            if not result.get("isError"):
                rows = []
                for block in result.get("content", []):
                    if block.get("type") == "text":
                        rows.extend(match.group(0).strip()[:200]
                                    for match in SNAPSHOT_ROW.finditer(block.get("text", "")))
                self.snapshot_rows = tuple(dict.fromkeys(rows))[:40]
        return False


def decode(line):
    try:
        message = json.loads(line)
    except (ValueError, UnicodeError):
        return None
    return message if isinstance(message, dict) else None


def encode(message):
    return (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")


def client_lines():
    """Read raw stdin so native exit can end the proxy even if the client stays open."""
    pending = b""
    while chunk := os.read(sys.stdin.fileno(), 65536):
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for line in lines:
            yield line + b"\n"
    if pending:
        yield pending


def proxy(command):
    guard = UIDGuard()
    state_lock = threading.Lock()
    output_lock = threading.Lock()
    native = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def send_client(line):
        with output_lock:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    def client_to_native():
        try:
            for line in client_lines():
                message = decode(line)
                with state_lock:
                    error, changed = guard.request(message) if message is not None else (None, False)
                if error is not None:
                    send_client(encode(error))
                else:
                    native.stdin.write(encode(message) if changed else line)
                    native.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            try:
                native.stdin.close()
            except BrokenPipeError:
                pass

    threading.Thread(target=client_to_native, daemon=True).start()
    try:
        for line in native.stdout:
            message = decode(line)
            with state_lock:
                changed = guard.response(message) if message is not None else False
            send_client(encode(message) if changed else line)
        return native.wait()
    finally:
        native.stdout.close()
        if native.poll() is None:
            native.terminate()
            try:
                native.wait(timeout=3)
            except subprocess.TimeoutExpired:
                native.kill()
                native.wait()


if __name__ == "__main__":
    raise SystemExit(proxy(sys.argv[1:]))
