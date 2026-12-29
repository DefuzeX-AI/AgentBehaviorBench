"""Issue #34: SDK classification is visible even without a network error."""
import json

import pytest

from agentbench.sdk.plugin.kuma.benchmark import read_result


@pytest.mark.parametrize('early,code', [(False, 'invalid_case_integrity'), (False, 'invalid_response'), (True, 'service_busy')])
def test_failed_container_exposes_sdk_error(tmp_path, early, code):
    directory = tmp_path/'host-run'
    (directory/'evaluation').mkdir(parents=True)
    (directory/'run.json').write_text(json.dumps({'run_id': directory.name, 'agent_id': 'agent', 'status': 'failed'}))
    error = {'type': 'ServiceError', 'code': code, 'message': 'SDK rejected the request', 'request_id': 'request'}
    file = 'error.json' if early else 'manifest.json'
    value = error if early else {'phase': 'judge', 'error': error}
    (directory/'evaluation'/file).write_text(json.dumps(value))
    with pytest.raises(RuntimeError, match=code):
        read_result(directory, 'agent')


def test_malformed_diagnostics_do_not_mask_original_failure(tmp_path):
    directory = tmp_path/'host-run'
    (directory/'evaluation').mkdir(parents=True)
    (directory/'run.json').write_text(json.dumps({'run_id': directory.name, 'agent_id': 'agent', 'status': 'failed'}))
    (directory/'evaluation/manifest.json').write_text('{broken')
    with pytest.raises(RuntimeError, match='Container evaluation did not complete'):
        read_result(directory, 'agent')


def test_symlink_diagnostics_are_not_read(tmp_path):
    from agentbench.sdk.plugin.kuma.diagnostics import read_diagnostic
    outside = tmp_path/'outside.json'
    outside.write_text('{"message":"untrusted outside file"}')
    root = tmp_path/'run'
    root.mkdir()
    (root/'error.json').symlink_to(outside)
    assert read_diagnostic(root, 'error.json') == {}
    assert read_diagnostic(root, '../outside.json') == {}
