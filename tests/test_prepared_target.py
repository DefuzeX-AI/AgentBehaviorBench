"""Historical execution targets keep commit identity separate from registration."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from agentbench.harness.registry import AgentRegistration, tomllib
from agentbench.evaluation.targets import prepare_target
from tests.test_runtime_source import unit, git


def registration(root):
    return AgentRegistration('test', root, True, 'ready', 'langgraph', 'test')


def test_claurst_pinned_release_keeps_both_architectures(tmp_path):
    from tests.registered_agents import registrations
    reg = next(agent for agent in registrations() if agent.agent_id == 'claurst')
    revision = tomllib.loads((reg.path / 'agent.toml').read_text())['source']['revision']
    target = prepare_target(reg, revision, cache_dir=tmp_path / 'prepared')
    target.validate()
    for name, arch in [('distribution.json', 'x86_64'), ('distribution-arm64.json', 'aarch64')]:
        release = json.loads((target.registration.path / 'agent' / name).read_text())
        assert release['commit'] == revision
        assert release['platform'] == arch + '-unknown-linux-gnu'
        assert release['url'].endswith(f'/claurst-linux-{arch}.tar.gz')


def test_two_commits_have_isolated_sources_and_reuse_verified_cache(unit, tmp_path):
    root, first, fetched = unit
    second = git(tmp_path / 'upstream', 'rev-parse', 'HEAD')
    original = (root / 'agent.toml').read_bytes()
    # Dirty default source must neither be copied nor changed.
    (root / 'agent').mkdir()
    (root / 'agent/app.py').write_text('local edits')
    reg = registration(root)
    cache = tmp_path / 'prepared'
    one = prepare_target(reg, first, cache_dir=cache)
    two = prepare_target(reg, second, cache_dir=cache)
    assert one.registration.path != two.registration.path
    assert (one.registration.path / 'agent/app.py').read_text() == 'version = 1\n'
    assert (two.registration.path / 'agent/app.py').read_text() == 'version = 2\n'
    assert (root / 'agent/app.py').read_text() == 'local edits'
    assert (root / 'agent.toml').read_bytes() == original
    assert prepare_target(reg, first, cache_dir=cache) == one
    assert fetched == [first, second]
    (root / 'Dockerfile').write_text('FROM python:3.13\nUSER agent\n')
    changed = prepare_target(reg, first, cache_dir=cache)
    assert changed.fingerprint != one.fingerprint
    assert fetched == [first, second]
    (one.registration.path / 'agent/app.py').write_text('tampered')
    with pytest.raises(ValueError, match='modified'):
        one.validate()


def test_install_uses_declared_source_recipe_and_not_current_package_lock(unit, tmp_path):
    root, first, _ = unit
    manifest = root / 'agent.toml'
    manifest.write_text(manifest.read_text().replace('method = "git"', 'method = "install"'))
    with pytest.raises(ValueError, match='Install Agent needs'):
        prepare_target(registration(root), first, cache_dir=tmp_path / 'prepared')
    manifest.write_text(manifest.read_text() + '\n[historical]\nstrategy="source"\ndockerfile="history/Dockerfile"\n')
    (root / 'history').mkdir()
    (root / 'history/Dockerfile').write_text('FROM python:3.12\nUSER agent\n')
    (root / 'install').mkdir()
    (root / 'install/package.json').write_text('{"version":"wrong"}')
    target = prepare_target(registration(root), first, cache_dir=tmp_path / 'prepared')
    path = target.registration.path
    actual = tomllib.loads((path / 'agent.toml').read_text())
    assert actual['source']['revision'] == first
    assert actual['source']['method'] == 'git'
    assert actual['build']['dockerfile'] == 'history/Dockerfile'
    assert not (path / 'agent/package.json').exists()
    assert not (path / 'install').exists()
    assert json.loads((path / 'provenance.json').read_text())['original_method'] == 'install'


def test_concurrent_preparation_publishes_one_target(unit, tmp_path):
    root, first, fetched = unit
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(prepare_target, registration(root), first, cache_dir=tmp_path / 'prepared')
                for _ in range(2)]
        a, b = [j.result() for j in jobs]
    assert a == b
    assert fetched == [first]


def test_failed_fetch_is_not_published(unit, tmp_path, monkeypatch):
    root, first, _ = unit
    def fail(*args, **kwargs):
        raise RuntimeError('offline')
    monkeypatch.setattr('agentbench.evaluation.targets.source_archive', fail)
    with pytest.raises(RuntimeError, match='offline'):
        prepare_target(registration(root), first, cache_dir=tmp_path / 'prepared')
    assert not [p for p in (tmp_path / 'prepared').iterdir() if p.is_dir()]
