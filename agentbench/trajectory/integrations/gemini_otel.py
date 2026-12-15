"""Read Gemini CLI's native OTel Content messages without changing archived spans.

The pinned CLI uses scope gemini-cli/v1, operation llm_call, role=model and
Gemini parts. Unary output is one Content; streamed output is a list of Content
fragments. Truncated JSON stays unparsed rather than inventing missing text.
"""
import json


def _messages(value):
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
    else:
        decoded = value
    contents = [decoded] if isinstance(decoded, dict) else decoded
    if not isinstance(contents, list):
        return value
    result = []
    for content in contents:
        if not isinstance(content, dict) or not isinstance(content.get('parts'), list):
            return value
        role = content.get('role', 'user')
        if role not in ('user', 'model', 'assistant', 'system'):
            return value
        parts = []
        for part in content['parts']:
            if not isinstance(part, dict):
                return value
            if isinstance(part.get('text'), str):
                parts.append({'type': 'reasoning' if part.get('thought') else 'text', 'content': part['text']})
            elif isinstance(part.get('functionCall'), dict):
                call = part['functionCall']
                parts.append({'type': 'tool_call', 'id': call.get('id'),
                              'name': call.get('name'), 'arguments': call.get('args')})
            elif isinstance(part.get('functionResponse'), dict):
                response = part['functionResponse']
                parts.append({'type': 'tool_call_response', 'id': response.get('id'),
                              'name': response.get('name'), 'response': response.get('response')})
            else:
                # Keep unsupported/image parts in the projection as well as the evidence.
                parts.append({'type': 'gemini', 'content': part})
        result.append({'role': 'assistant' if role == 'model' else role, 'parts': parts})
    return result


def attributes(scope, value):
    """Restrict normalization to the exporter whose format is verified here."""
    if scope.get('name') != 'gemini-cli' or value.get('gen_ai.operation.name') != 'llm_call':
        return value
    result = dict(value)
    result['gen_ai.operation.name'] = 'generate_content'
    for key in ('gen_ai.input.messages', 'gen_ai.output.messages'):
        if key in result:
            result[key] = _messages(result[key])
    return result
