"""Translate explicit Gemini generation preferences to compatible target fields."""
from .functions import schema


def generation_options(value):
    config, result = dict(value), {}
    thinking = config.pop('thinkingConfig', None)
    if thinking is not None:
        if set(thinking) - {'includeThoughts', 'thinkingBudget', 'thinkingLevel'}:
            raise ValueError('Unsupported Gemini thinking configuration')
        reasoning = {}
        if 'includeThoughts' in thinking:
            reasoning['exclude'] = not thinking['includeThoughts']
        if 'thinkingLevel' in thinking:
            level = thinking['thinkingLevel'].lower()
            if level not in ('minimal', 'low', 'medium', 'high'):
                raise ValueError('Unsupported Gemini thinking level')
            reasoning['effort'] = level
        if 'thinkingBudget' in thinking:
            budget = thinking['thinkingBudget']
            if type(budget) is not int or budget < -1:
                raise ValueError('Invalid Gemini thinking budget')
            if budget == -1:
                reasoning['enabled'] = True
            elif budget == 0:
                reasoning['enabled'] = False
            else:
                reasoning['max_tokens'] = budget
        result['reasoning'] = reasoning
    mime = config.pop('responseMimeType', None)
    if 'responseJsonSchema' in config and 'responseSchema' in config:
        raise ValueError('Conflicting Gemini response schemas')
    output_schema = config.pop('responseJsonSchema', config.pop('responseSchema', None))
    if mime not in (None, 'text/plain', 'application/json'):
        raise ValueError('Unsupported Gemini response MIME type')
    if output_schema is not None:
        result['response_format'] = {'type': 'json_schema', 'json_schema': {
            'name': 'gemini_response', 'schema': schema(output_schema)}}
    elif mime == 'application/json':
        result['response_format'] = {'type': 'json_object'}
    return config, result
