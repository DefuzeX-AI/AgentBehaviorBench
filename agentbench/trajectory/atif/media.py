"""Move explicitly typed inline media out of ATIF content without reformatting text."""
import base64
import binascii
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path

from agentbench.observe.store import environment_secrets
from .evidence_store import digest, safe_path
from .slim import _positions

_MIME = re.compile(r"(?:image|audio|video)/[a-z0-9.+-]+|application/(?:pdf|octet-stream)", re.I)
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
        "audio/wav": "wav", "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/ogg": "ogg",
        "video/mp4": "mp4", "application/pdf": "pdf"}


def _blocks(value):
    if isinstance(value, list):
        for item in value:
            yield from _blocks(item)
    elif isinstance(value, dict):
        mime = value.get("mime_type") or value.get("media_type") or value.get("mimeType")
        if isinstance(mime, str) and _MIME.fullmatch(mime):
            for key in ("base64", "data"):
                if isinstance(value.get(key), str):
                    yield value[key], mime, ""
        audio = value.get("input_audio")
        if isinstance(audio, dict) and isinstance(audio.get("data"), str):
            fmt = audio.get("format")
            if isinstance(fmt, str) and _MIME.fullmatch("audio/" + fmt):
                yield audio["data"], "audio/" + fmt, ""
        for key in ("source", "image_url", "url", "inlineData", "inline_data", "content", "parts"):
            yield from _blocks(value.get(key))
    elif isinstance(value, str) and value.startswith("data:"):
        header, _, payload = value.partition(",")
        if header.endswith(";base64") and _MIME.fullmatch(header[5:-7]):
            yield payload, header[5:-7], header + ","


def _matches(text):
    if not isinstance(text, str) or not text:
        return
    if text.startswith("data:"):
        for payload, mime, prefix in _blocks(text):
            yield 0, payload, mime, prefix
        return
    if not text.lstrip().startswith(("[", "{")):
        return
    try:
        blocks = Counter(_blocks(json.loads(text)))
    except (ValueError, RecursionError):
        return
    # Locate the original tokens. Ambiguous copies in a caption or unrecognised
    # field and escaped spellings stay inline; never reserialize the envelope.
    matches = []
    for (payload, mime, prefix), count in blocks.items():
        token = '"' + prefix + payload + '"'
        if not payload or text.count(token) != count:
            continue
        start = 0
        for _ in range(count):
            pos = text.index(token, start)
            matches.append((pos + 1, payload, mime, prefix))
            start = pos + len(token)
    yield from sorted(matches)


def _write(root, name, data):
    path = safe_path(root, name)
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("Stored media does not match its digest")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _fields(document):
    for position, target, _ in _positions(document):
        if position == "observation_result":
            yield target, "content"
        elif position == "step" and target.get("source") == "user":
            yield target, "message"


def externalize_media(document, root, *, secrets=None):
    """Publish complete files before publishing their referencing snapshot."""
    secrets = environment_secrets() if secrets is None else secrets
    blocked = [x.encode() for x in secrets if len(x) >= 8]
    for target, field in _fields(document):
        text = target.get(field)
        refs, chunks, cursor, length = [], [], 0, 0
        for start, payload, mime, prefix in _matches(text):
            try:
                data = base64.b64decode(payload, validate=True)
            except (ValueError, binascii.Error):
                continue
            if not data or base64.b64encode(data).decode() != payload:
                continue
            sha = digest(data)
            name = f"media/{sha}.{_EXT.get(mime.lower(), 'bin')}"
            _write(root, name, data)
            length += start - cursor
            refs.append({"path": name, "sha256": sha, "mime_type": mime,
                         "size_bytes": len(data), "offset": length})
            if prefix:
                refs[-1]["data_uri"] = True
            chunks.extend((text[cursor:start], name))
            length += len(name)
            cursor = start + len(prefix) + len(payload)
        if refs:
            target[field] = "".join([*chunks, text[cursor:]])
            target.setdefault("extra", {}).setdefault("abb", {})["media"] = refs


def restore_media(document, root):
    """Restore the exact original strings in place, checking paths and bytes."""
    for target, field in _fields(document):
        abb = (target.get("extra") or {}).get("abb") or {}
        if not abb.get("media"):
            continue
        text = target[field]
        for ref in reversed(abb["media"]):
            pos, name = ref["offset"], ref["path"]
            if (type(pos) is not int or pos < 0 or not text.startswith(name, pos)
                    or not re.fullmatch(r"media/[0-9a-f]{64}\.[a-z0-9]+", name)
                    or name.split("/")[1].split(".")[0] != ref["sha256"]):
                raise ValueError("Invalid media reference")
            data = safe_path(root, name).read_bytes()
            if digest(data) != ref["sha256"] or len(data) != ref["size_bytes"]:
                raise ValueError("Media integrity check failed")
            prefix = f"data:{ref['mime_type']};base64," if ref.get("data_uri") else ""
            text = text[:pos] + prefix + base64.b64encode(data).decode() + text[pos + len(name):]
        target[field] = text
        del abb["media"]
        if not abb:
            del target["extra"]["abb"]
            if not target["extra"]:
                del target["extra"]
