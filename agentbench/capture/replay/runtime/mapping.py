"""Bind replayed resource references to the current runtime declarations and tool receipts."""
import ast
from collections import defaultdict
from copy import deepcopy
import json
from ntpath import isabs, splitdrive
import re


# Match resource fields, never every changing scalar (prices, times, counts).
_REFERENCE = re.compile(r"(?:^|[_-]|(?<=[a-z])(?=[A-Z]))(?i:id|uuid|handle|ref|reference|key)s?$")
_PATH = re.compile(r"(?:^|[_-]|(?<=[a-z])(?=[A-Z]))(?i:path|file|dir|directory)$")
_SEPS = ("/", "\\")


def _absolute(path):
    return isinstance(path, str) and isabs(path) and bool(splitdrive(path)[1].strip("/\\"))


def _messages(payload):
    """Some clients send the LangChain message list as a single repr."""
    for msg in (payload or {}).get("messages") or ():
        if not isinstance(msg, dict):
            continue
        role, text = msg.get("role"), msg.get("content")
        if role == "user" and isinstance(text, str) and text.startswith("[") and "ToolMessage(" in text:
            try:
                nodes = ast.parse(text, mode="eval").body
            except (SyntaxError, ValueError, RecursionError):
                nodes = None
            if isinstance(nodes, ast.List):
                # Read only top-level literal fields. Never execute the serialized calls.
                for node in nodes.elts:
                    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                        continue
                    fields = {k.arg: k.value.value for k in node.keywords if isinstance(k.value, ast.Constant)}
                    if node.func.id == "ToolMessage":
                        yield "tool", fields.get("tool_call_id"), fields.get("content")
                    elif node.func.id == "HumanMessage":
                        yield "user", None, fields.get("content")
                continue
        yield role, msg.get("tool_call_id"), text


def _context(payload):
    results, dirs, users = {}, defaultdict(set), []
    for role, cid, content in _messages(payload):
        if role == "tool" and cid:
            results[cid] = content if cid not in results else None
        if role not in ("system", "developer", "user"):
            continue
        if isinstance(content, list):
            content = "\n".join(b.get("text") or "" for b in content if isinstance(b, dict))
        if not isinstance(content, str):
            continue
        if role == "user":
            users.append(content)
            continue
        for tag, attrs in re.findall(r"<([\w:.-]+)\s+([^<>]+)>", content):
            for key, path in re.findall(r"""([\w:.-]+)\s*=\s*["']([^"']+)["']""", attrs):
                if path.endswith(_SEPS) and _absolute(path):
                    dirs[tag, key].add(path)
    return results, {k: next(iter(v)) for k, v in dirs.items() if len(v) == 1}, "\n".join(users)


def _pairs(before, after):
    if not isinstance(before, dict) or not isinstance(after, dict):
        return
    for key in before.keys() & after.keys():
        old, new = before[key], after[key]
        if isinstance(old, dict):
            yield from _pairs(old, new)
        elif _PATH.search(key) and old != new and _absolute(old) and _absolute(new):
            yield old, new
        elif _REFERENCE.search(key) and type(old) in (str, int) and type(new) is type(old):
            if old != new and "" not in (old, new):
                yield old, new


def _bindings(recorded, current, receipts):
    """Reuse a known receipt after context trimming, scoped by its original tool call."""
    prior, old_dirs, old_user = _context(recorded)
    live, new_dirs, new_user = _context(current)
    forward, reverse = defaultdict(set), defaultdict(set)
    for key in old_dirs.keys() & new_dirs.keys():
        old, new = old_dirs[key], new_dirs[key]
        if old != new:
            forward[old].add(new)
            reverse[new].add(old)
    for cid, before in prior.items():
        if cid in live and cid not in receipts:
            after = live[cid]
            try:
                a = json.loads(before) if isinstance(before, str) else before
                b = json.loads(after) if isinstance(after, str) else after
                receipts[cid] = tuple(_pairs(a, b))
            except ValueError:
                receipts[cid] = ()
        for old, new in receipts.get(cid, ()):
            forward[old].add(new)
            reverse[new].add(old)
    return {old: new for old, values in forward.items() if len(values) == 1
            for new in values if len(reverse[new]) == 1
            if not (_absolute(old) and (old in old_user or old in new_user))}


# Tool names and argument values may arrive in separate streaming deltas.
def _fields(events):
    groups = defaultdict(list)
    for event in events:
        for i, choice in enumerate(event.get("choices") or ()):
            index = choice.get("index", i)
            msg = choice.get("message") or choice.get("delta") or {}
            if isinstance(msg.get("content"), str):
                groups[index, "content"].append(msg)
            for j, tool in enumerate(msg.get("tool_calls") or ()):
                groups[index, "arguments", tool.get("index", j)].append(tool.get("function") or {})
    for group, parts in groups.items():
        key = group[1]
        name = "".join(p.get("name") or "" for p in parts) if key == "arguments" else ""
        fragments = [p for p in parts if isinstance(p.get(key), str)]
        if fragments:
            yield key, fragments, name


def _reference_field(key, schema):
    if _REFERENCE.search(key) or schema.get("format") == "uuid":
        return True
    # A tool may label a parameter as an ID without naming it *Id.
    return any(re.search(r"\b(?:ids?|uuids?|identifiers?|references?|handles?)\.?$", schema.get(k) or "", re.I)
               for k in ("title", "description"))


_JSON_TOKEN = re.compile(r'("(?:[^"\\]|\\.)*")(\s*:)?|-?\d[\d.eE+-]*|[][{}]')


def _rewrite_arguments(text, schema, mapping, paths, replace):
    # Only change the referenced scalar. Preserve whitespace, escapes and number
    # precision everywhere else, including inside arrays and nested objects.
    try:
        json.loads(text)
    except ValueError:
        return text
    stack = []
    key = ""

    def rewrite(match):
        nonlocal key, schema
        token = match[0]
        if match[2]:  # object member name
            key = json.loads(match[1])
            schema = stack[-1][1].get("properties", {}).get(key, {})
            if not isinstance(schema, dict):
                schema = {}
        elif token in "[{":
            stack.append((key, schema))
            if token == "[" and isinstance(schema.get("items"), dict):
                schema = schema["items"]
        elif token in "]}":
            key, schema = stack.pop()
        else:
            value = json.loads(token)
            if (type(value) in (str, int) and value in mapping and not _absolute(value)
                    and _reference_field(key, schema)):
                return _encode(replace(value))
            if isinstance(value, str) and _PATH.search(key):
                for old in paths:
                    if value == old or (old.endswith(_SEPS) and value.startswith(old)):
                        return _encode(replace(old) + value[len(old):])
        return token

    return _JSON_TOKEN.sub(rewrite, text)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _stream_body(body, before, after):
    # Keep non-data lines, event separators, [DONE] and untouched events verbatim.
    frames = re.split(r"(\r\n\r\n|\n\n|\r\r)", body)
    events = iter(zip(before, after))
    for i in range(0, len(frames), 2):
        lines = list(re.finditer(r"(?:^|(?<=[\r\n]))data:([^\r\n]*)", frames[i]))
        if "".join(line[1] for line in lines).strip() in ("", "[DONE]"):
            continue
        old, new = next(events)
        if old != new:
            for line in reversed(lines):
                value = "data: " + _encode(new) if line is lines[0] else "data:"
                frames[i] = frames[i][:line.start()] + value + frames[i][line.end():]
    return "".join(frames)


def map_replay_ids(recorded, current, reply, receipts):
    mapping = _bindings(recorded, current, receipts)
    if not mapping:
        return reply, {}
    used = {}

    def replace(value):
        new = mapping[value]
        used[str(value)] = new
        return new

    paths = sorted((v for v in mapping if _absolute(v)), key=len, reverse=True)
    tools = (t.get("function") or {} for t in (current or {}).get("tools") or () if isinstance(t, dict))
    schemas = {fn["name"]: fn.get("parameters") or {} for fn in tools if fn.get("name")}

    # A directory prefix may have children. A file must end at a path boundary.
    names = [r"(?<![\w/\\-])" + re.escape(v) + ("" if v.endswith(_SEPS) else r"(?![\w/\\-]|\.\w)")
             for v in paths]
    names.extend(r"(?<![\w-])" + re.escape(v) + r"(?![\w-])" for v in mapping
                 if isinstance(v, str) and not _absolute(v) and not v.isdecimal() and not v.isalpha())
    payload = deepcopy(reply["client_payload"])
    stream = reply["content_type"].lower().startswith("text/event-stream")
    for key, parts, name in _fields(payload["events"] if stream else [payload]):
        text = "".join(part[key] for part in parts)
        if key == "arguments":
            updated = _rewrite_arguments(text, schemas.get(name, {}), mapping, paths, replace)
        elif text.strip().startswith(("{", "[")) and text.strip().endswith(("}", "]")):
            updated = _rewrite_arguments(text, {}, mapping, paths, replace)
        elif names:
            updated = re.sub("|".join(names), lambda m: replace(m[0]), text)
        else:
            continue
        if updated != text:
            for part in parts[:-1]:
                length = len(part[key])
                part[key], updated = updated[:length], updated[length:]
            parts[-1][key] = updated
    if not used:
        return reply, {}
    body = (_stream_body(reply["body"], reply["client_payload"]["events"], payload["events"])
            if stream else _encode(payload))
    size = len(body.encode("utf-8"))
    candidate = dict(reply, body=body, body_bytes=size, client_payload=payload)
    if stream:
        candidate["chunks"] = [size]
    return candidate, used
