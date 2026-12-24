"""Gemini function declarations and history mapped to Chat Completions."""
import json


def schema(value):
    """Normalize schema keywords without rewriting property names or literal data."""
    import copy
    if not isinstance(value, dict):
        return value
    result = copy.deepcopy(value)
    result.pop('propertyOrdering', None)
    for key in ('properties', 'patternProperties', '$defs', 'definitions'):
        if key in result:
            result[key] = {name: schema(item) for name, item in result[key].items()}
    for key in ('items', 'additionalProperties', 'contains', 'propertyNames', 'not', 'if', 'then', 'else'):
        if key in result:
            result[key] = schema(result[key])
    for key in ('anyOf', 'oneOf', 'allOf', 'prefixItems'):
        if key in result:
            result[key] = [schema(item) for item in result[key]]
    if isinstance(result.get('type'), str):
        result['type'] = result['type'].lower()
    if result.pop('nullable', False) and isinstance(result.get('type'), str):
        result['type'] = [result['type'], 'null']
    return result


def declarations(payload):
    result = []
    for group in payload.get('tools', []):
        if set(group) != {'functionDeclarations'}:
            raise ValueError('Only Gemini function declarations can cross providers')
        for function in group['functionDeclarations']:
            if set(function) - {'name', 'description', 'parameters', 'parametersJsonSchema'}:
                raise ValueError('Unsupported Gemini function declaration')
            if 'parameters' in function and 'parametersJsonSchema' in function:
                raise ValueError('Conflicting Gemini parameter schemas')
            item = {'name': function['name']}
            if 'description' in function:
                item['description'] = function['description']
            item['parameters'] = schema(function.get('parametersJsonSchema', function.get('parameters', {'type': 'object', 'properties': {}})))
            result.append({'type': 'function', 'function': item})
    output = {'tools': result} if result else {}
    config = payload.get('toolConfig', {})
    if set(config) - {'functionCallingConfig'}:
        raise ValueError('Unsupported Gemini toolConfig')
    calling = config.get('functionCallingConfig', {})
    if set(calling) - {'mode', 'allowedFunctionNames'}:
        raise ValueError('Unsupported Gemini functionCallingConfig')
    mode = calling.get('mode', 'AUTO')
    if mode not in ('AUTO', 'ANY', 'NONE', 'MODE_UNSPECIFIED'):
        raise ValueError('Unsupported Gemini function calling mode')
    names = calling.get('allowedFunctionNames', [])
    if names:
        if mode != 'ANY' or len(names) != 1:
            raise ValueError('Only a single forced Gemini function is supported')
        if names[0] not in [item['function']['name'] for item in result]:
            raise ValueError('Forced Gemini function is not declared')
        output['tool_choice'] = {'type': 'function', 'function': {'name': names[0]}}
    elif calling:
        output['tool_choice'] = {'AUTO': 'auto', 'ANY': 'required', 'NONE': 'none', 'MODE_UNSPECIFIED': 'auto'}[mode]
    return output


def history(contents, convert_content):
    messages, pending = [], []
    sequence = 0
    for content in contents:
        if set(content) - {'parts', 'role'} or content.get('role', 'user') not in ('user', 'model'):
            raise ValueError('Unsupported Gemini content role or fields')
        role = 'assistant' if content.get('role') == 'model' else 'user'
        ordinary, calls, responses, thoughts = [], [], [], []
        for part in content['parts']:
            part = dict(part)
            signature = part.pop('thoughtSignature', None)
            if signature not in (None, 'skip_thought_signature_validator'):
                raise ValueError('Native Google thought signatures cannot cross providers')
            if part.get('thought') is True:
                if role != 'assistant' or set(part) != {'text', 'thought'} or not isinstance(part['text'], str):
                    raise ValueError('Unsupported Gemini thought part')
                thoughts.append(part['text'])
                continue
            if part.get('thought') is False:
                part.pop('thought')
            if 'functionCall' in part:
                if role != 'assistant' or set(part) != {'functionCall'}:
                    raise ValueError('Unsupported Gemini function call part')
                call = part['functionCall']
                if set(call) - {'id', 'name', 'args'} or not isinstance(call.get('args', {}), dict):
                    raise ValueError('Unsupported Gemini function call')
                sequence += 1
                identifier = call.get('id') or f'gemini_call_{sequence}'
                calls.append({'id': identifier, 'type': 'function', 'function': {
                    'name': call['name'], 'arguments': json.dumps(call.get('args', {}))}})
                pending.append((identifier, call['name']))
            elif 'functionResponse' in part:
                if role != 'user' or set(part) != {'functionResponse'}:
                    raise ValueError('Unsupported Gemini function response part')
                response = part['functionResponse']
                if set(response) - {'id', 'name', 'response'}:
                    raise ValueError('Unsupported Gemini function response')
                match = next((item for item in pending if item[1] == response['name']
                              and (not response.get('id') or item[0] == response['id'])), None)
                if match is None:
                    raise ValueError('Gemini function response has no matching call')
                pending.remove(match)
                responses.append({'role': 'tool', 'tool_call_id': match[0], 'content': json.dumps(response['response'])})
            else:
                ordinary.append(part)
        messages.extend(responses)
        if ordinary or calls or thoughts:
            message = {'role': role, 'content': convert_content(ordinary) if ordinary else None}
            if thoughts:
                message['reasoning_content'] = ''.join(thoughts)
            if calls:
                message['tool_calls'] = calls
            messages.append(message)
    if pending:
        raise ValueError('Gemini history contains unanswered function calls')
    return messages


def call_part(call):
    if call.get('type', 'function') != 'function':
        raise ValueError('Unsupported upstream tool call type')
    function = call['function']
    args = json.loads(function.get('arguments') or '{}')
    if not isinstance(args, dict):
        raise ValueError('Tool arguments must be a JSON object')
    result = {'name': function['name'], 'args': args}
    if call.get('id'):
        result['id'] = call['id']
    return {'functionCall': result}


def merge_stream_calls(event, calls):
    """Emit complete tool arguments only once, after the choice finishes."""
    import copy
    event = copy.deepcopy(event)
    for choice in event.get('choices', []):
        delta = choice.get('delta', {})
        index = choice.get('index', 0)
        pending = calls.setdefault(index, {})
        for fragment in delta.pop('tool_calls', []):
            key = fragment.get('index', 0)
            call = pending.setdefault(key, {'type': 'function', 'function': {'name': '', 'arguments': ''}})
            if 'id' in fragment:
                call['id'] = fragment['id']
            if fragment.get('type', 'function') != 'function':
                raise ValueError('Unsupported streaming tool type')
            for field in ('name', 'arguments'):
                call['function'][field] += fragment.get('function', {}).get(field, '')
            if sum(len(item['function']['arguments']) for item in pending.values()) > 16 * 1024 * 1024:
                raise ValueError('Gemini streaming tool arguments exceed supported size')
        if choice.get('finish_reason') and pending:
            if choice['finish_reason'] != 'tool_calls':
                raise ValueError('Upstream function call did not complete successfully')
            delta['tool_calls'] = [pending[key] for key in sorted(pending)]
            pending.clear()
    return event
