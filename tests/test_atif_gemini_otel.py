"""Pinned Gemini CLI native span formats, including streamed Content fragments."""
import copy
import json
from agentbench.observe.tool_links import link_tools
from agentbench.trajectory.atif.export import build_export
from agentbench.trajectory.content import model_output
from agentbench.trajectory.evidence.otel import inference, operations
from agentbench.trajectory.integrations.gemini_cli import client_output as gemini_cli_output
from tests.atif_fixtures import event, lines
from tests.test_atif_acp_otel import attempt, exported_span


def gemini_span(output, ordinal=1):
    row = exported_span('llm_call', ordinal, **{
        'gen_ai.agent.name': 'gemini-cli', 'gen_ai.operation.name': 'llm_call',
        'gen_ai.request.model': 'gemini-3-flash-preview',
        'gen_ai.input.messages': [{'role': 'user', 'parts': [{'text': 'calculate'}]}],
        'gen_ai.output.messages': output})
    row['scope'] = {'name': 'gemini-cli', 'version': 'v1'}
    return row


def read(row):
    return next(operations([{'file': 'otel/spans.jsonl', 'line': 1, 'raw': row}]))


def test_gemini_unary_span_is_a_model_without_mutating_evidence():
    row = gemini_span({'role': 'model', 'parts': [{'text': 'Think', 'thought': True}, {'text': '391'}]})
    before = copy.deepcopy(row)
    item = read(row)
    assert item['kind'] == 'model'
    result = inference(item)
    assert result['output']['text'] == '391'
    assert result['output']['reasoning'] == 'Think'
    assert result['input']['messages'][0]['role'] == 'user'
    assert row == before


def test_gemini_stream_fragments_preserve_order_tool_id_and_arguments():
    row = gemini_span([{'role': 'model', 'parts': [{'text': 'First', 'thought': True}]},
                      {'role': 'model', 'parts': []},
                      {'role': 'model', 'parts': [{'text': 'Hello '}]},
                      {'role': 'model', 'parts': [{'text': 'world'}, {'functionCall': {
                          'id': 'run_shell_command__call_one', 'name': 'run_shell_command', 'args': {'command': 'pwd'}}}]}])
    result = inference(read(row))
    assert result['output']['text'] == 'Hello world'
    assert result['output']['tool_calls'] == [{'id': 'run_shell_command__call_one', 'name': 'run_shell_command', 'arguments': {'command': 'pwd'}}]


def test_other_exporters_and_truncated_gemini_messages_are_not_reinterpreted():
    row = gemini_span({'role': 'model', 'parts': [{'text': '391'}]})
    row['scope']['name'] = 'another-agent'
    assert read(row)['kind'] == 'span'
    broken = gemini_span('[{"role":"model"...[TRUNCATED: original length 20000]')
    assert inference(read(broken)) is None


def test_gemini_wire_trace_and_acp_share_one_execution(tmp_path):
    routing = {'role': 'model', 'parts': [{'text': 'decide', 'thought': True}, {'text': 'simple'}]}
    native_id = 'run_shell_command__call_one'
    call = {'id': native_id, 'name': 'run_shell_command', 'args': {'command': 'pwd'}}
    report = event('session_update', session_id='root-session', update={
        'sessionUpdate': 'tool_call', 'toolCallId': native_id, 'status': 'completed', 'rawOutput': 'ok'})
    attempt(tmp_path, [gemini_span(routing),
                       gemini_span([{'role': 'model', 'parts': [{'functionCall': call}]}], 2)],
            sessions=[[report]])
    def chunk(**fragment):
        return {'choices': [{'delta': {'tool_calls': [{'index': 0, **fragment}]}}]}
    stream = {'events': [chunk(id='call_one', function={'name': 'run_shell_'}),
                         chunk(function={'name': 'command', 'arguments': '{"command":"pwd"}'})]}
    meta = {'agent_id': 'gemini-cli', 'mode': 'replace'}
    lines(tmp_path / 'logs/network.jsonl', [
        event('llm_request', call_id='route', payload={}, **meta),
        event('llm_response', call_id='route', payload={'choices': [{'message': {'content': 'simple'}}]},
              client_payload={'candidates': [{'content': routing}]}, **meta),
        event('llm_request', call_id='tool', payload={}, **meta),
        event('llm_response', call_id='tool', payload=stream, **meta)])
    result, bundle = build_export(tmp_path)
    assert result.validation['issues'] == []
    assert [m['sources'] for m in bundle.models] == [['network', 'trace'], ['network', 'trace']]
    step, = [s for s in result.document.steps if s.tool_calls]
    assert step.tool_calls[0].tool_call_id == step.observation.results[0].source_call_id == native_id
    assert result.validation['observed_tools'] == 1


def test_gemini_prefix_is_scoped_idempotent_and_preserves_raw_ids():
    calls = [{'functionCall': {'id': cid, 'name': name, 'args': {}}} for cid, name in
             [('call_1', 'read'), ('read__call_2', 'read'), ('read__call_3', 'write'), (None, 'read')]]
    response = {'agent_id': 'gemini-cli', 'mode': 'replace',
                'client_payload': {'candidates': [{'content': {'parts': calls}}]}}
    before = copy.deepcopy(response)
    assert [c['id'] for c in gemini_cli_output(response)['tool_calls']] == [
        'read__call_1', 'read__call_2', 'write__read__call_3', None]
    assert response == before
    assert gemini_cli_output({**response, 'agent_id': 'another-agent'}) is None
    assert gemini_cli_output({**response, 'mode': 'observe'}) is None


def test_live_gemini_links_reject_wrong_names_and_colliding_parallel_ids():
    def relation(*ids):
        calls = [{'id': cid, 'function': {'name': 'read', 'arguments': '{}'}} for cid in ids]
        data = {'agent_id': 'gemini-cli', 'mode': 'replace',
                'payload': {'choices': [{'message': {'tool_calls': calls}}]}}
        model = {'kind': 'chat', 'id': 'model', '_response': {'raw': {'data': data}}}
        tool = {'kind': 'tool', 'id': 'tool', 'tool_call_id': 'read__one', '_context': 'first'}
        link_tools([model, tool], {})
        return model['tool_relations'][0]['status']

    assert relation('one') == 'exact'
    assert relation('write__one') == 'unobserved'
    assert relation('one', 'read__one') == 'ambiguous'


def test_only_gemini_replacement_assembles_parallel_name_fragments():
    def part(index, name):
        return {'index': index, 'id': f'call_{index}', 'function': {'name': name}}

    payload = {'events': [
        {'choices': [{'delta': {'tool_calls': [part(1, 'wr'), part(0, 're')]}}]},
        {'choices': [{'delta': {'tool_calls': [part(0, 'ad'), part(1, 'ite')]}}]}]}
    raw = copy.deepcopy(payload)
    wire = model_output(payload)
    data = {'agent_id': 'gemini-cli', 'mode': 'replace', 'payload': payload}
    projected = gemini_cli_output(data, wire)
    assert [(c['name'], c['id']) for c in projected['tool_calls']] == [
        ('read', 'read__call_0'), ('write', 'write__call_1')]
    assert [c['name'] for c in wire['tool_calls']] == ['ad', 'ite']
    assert payload == raw
    assert gemini_cli_output({**data, 'agent_id': 'other'}, wire) is None
    assert gemini_cli_output({**data, 'mode': 'observe'}, wire) is None


def test_gemini_collision_remains_ambiguous_after_pairing_with_native_span(tmp_path):
    native = {'functionCall': {'id': 'read__one', 'name': 'read', 'args': {}}}
    report = event('session_update', session_id='root-session', update={
        'sessionUpdate': 'tool_call', 'toolCallId': 'read__one', 'status': 'completed', 'rawOutput': 'ok'})
    attempt(tmp_path, [gemini_span({'role': 'model', 'parts': [native, native]})], sessions=[[report]])
    calls = [{'id': cid, 'function': {'name': 'read', 'arguments': '{}'}} for cid in ('one', 'read__one')]
    meta = {'agent_id': 'gemini-cli', 'mode': 'replace', 'call_id': 'wire'}
    lines(tmp_path / 'logs/network.jsonl', [
        event('llm_request', payload={}, **meta),
        event('llm_response', payload={'choices': [{'message': {'tool_calls': calls}}]}, **meta)])
    result, bundle = build_export(tmp_path)
    assert [m['sources'] for m in bundle.models] == [['network', 'trace']]
    assert any(issue['code'] == 'tool_ambiguous' for issue in result.validation['issues'])
