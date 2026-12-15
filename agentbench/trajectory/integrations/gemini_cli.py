"""Gemini CLI replacement responses as reported by GeminiChat to OTel and ACP."""
from collections import Counter

from ..content import _objects, _tool_call, model_output


def _gemini_candidate(candidate, payload):
    content = candidate.get('content')
    parts = _objects(content.get('parts')) if isinstance(content, dict) else []
    text, thoughts, calls = [], [], []
    for part in parts:
        if isinstance(part.get('text'), str):
            (thoughts if part.get('thought') else text).append(part['text'])
        call = part.get('functionCall')
        if isinstance(call, dict):
            calls.append(_tool_call(call.get('id'), call.get('name'), call.get('args')))
    return {'text': ''.join(text), 'reasoning': ''.join(thoughts) or None, 'tool_calls': calls,
            'finish_reason': candidate.get('finishReason'), 'usage': payload.get('usageMetadata'),
            'model': payload.get('modelVersion')}


def _stream_names(payload):
    """The Gemini interceptor accumulates name fragments by tool index."""
    names = {}
    for event in _objects(payload.get('events')):
        for choice in _objects(event.get('choices')):
            delta = choice.get('delta')
            if not isinstance(delta, dict):
                continue
            for call in _objects(delta.get('tool_calls')):
                index = call.get('index', len(names))
                function = call.get('function')
                name = function.get('name') if isinstance(function, dict) else None
                names.setdefault(index, '')
                if isinstance(name, str):
                    names[index] += name
    return [names[index] for index in sorted(names)]


def client_output(response, output=None):
    """Return a separate client projection only for verified Gemini CLI replacements."""
    if response.get('agent_id') != 'gemini-cli' or response.get('mode') != 'replace':
        return None
    payload = response.get('client_payload')
    if payload is None:
        payload = response.get('payload')
    else:
        output = None
    candidates = _objects(payload.get('candidates')) if isinstance(payload, dict) else []
    if candidates:
        output = _gemini_candidate(candidates[0], payload)
    elif output is None:
        output = model_output(payload)
    names = _stream_names(payload) if isinstance(payload, dict) and output['tool_calls'] else []
    calls = []
    for index, call in enumerate(output['tool_calls']):
        if index < len(names) and names[index]:
            call = {**call, 'name': names[index]}
        name, identifier = call.get('name'), call.get('id')
        if isinstance(name, str) and name.strip() and isinstance(identifier, str) and identifier:
            prefix = name.strip() + '__'
            if not identifier.startswith(prefix):
                call = {**call, 'id': prefix + identifier}
        calls.append(call)
    return {**output, 'tool_calls': calls}


def tool_ids(client):
    """Different wire IDs may have the same spelling after GeminiChat prefixes them."""
    counts = Counter(c['id'] for c in client['tool_calls'] if isinstance(c.get('id'), str) and c['id'])
    return {'emitted_tool_ids': list(counts),
            'ambiguous_tool_ids': [identifier for identifier, count in counts.items() if count > 1]}
