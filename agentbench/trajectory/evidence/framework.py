"""Select recorded framework callbacks and their tool results."""
from ..content import exit_status
from . import _data, _event


def framework_calls(index):
    return [row for row in index.rows if row['kind'] == 'callback' and _data(row.get('_request')).get('kind') == 'llm']


def tool_rows(index):
    return [row for row in index.rows if row['kind'] == 'tool']


def tool_log(index, row):
    """One tool execution: latest arguments, final outcome and terminal exit status."""
    records = index.groups.get(row['id'], [])
    start = _data(row.get('_request'))
    arguments = start.get('input')
    for record in records:
        if _event(record) in ('span_start', 'span_update') and 'input' in _data(record):
            arguments = _data(record)['input']
    end = next((r for r in reversed(records) if _event(r) == 'span_end'), None)
    error = next((r for r in reversed(records) if _event(r) == 'span_error'), None)
    control = next((r for r in reversed(records) if _event(r) == 'span_control'), None)
    outputs = _data(end).get('output') if end else None
    if error is not None:
        status, outputs = 'error', _data(error).get('error') if outputs is None else outputs
    elif end is None:
        status = 'not_observed'
    elif _data(end).get('tool_status') == 'error' or row.get('status') == 'failed':
        status = 'error'
    else:
        status = 'succeeded'
    log = {'tool_call_id': row.get('tool_call_id'), 'tool_name': start.get('name') or row.get('title'),
           'input_arguments': arguments, 'outputs': outputs, 'execution_status': status,
           'exit_status': exit_status(outputs), 'link': 'none',
           'started_at': row.get('timestamp'), 'ended_at': row.get('ended'),
           'evidence': {'interaction_id': row['id'], 'framework_span_id': row.get('framework_span_id')}}
    if control is not None:
        log['control'] = _data(control).get('control')
    return log
