"""An Agent may declare its own container CPU, memory and process limits."""
from types import SimpleNamespace

import pytest

from agentbench.runtime.agentcontainer.config import (
    AgentContainerConfig, ContainerConfigurationError, ResourceLimits,
)
from agentbench.runtime.contracts.secrets import EnvironmentSecretResolver
from agentbench.runtime.docker.environment import describe_environment
from agentbench.runtime.docker.execution_policy import ControllerExecutionPolicy
from agentbench.runtime.docker.policy import DockerPolicy, EgressSettings, with_resource_limits


def agent_directory(tmp_path, resources=''):
    (tmp_path / 'Dockerfile').write_text('FROM scratch\n', encoding='utf-8')
    (tmp_path / 'agent.toml').write_text(
        'schema_version = "defuzex-bench.agent.v2"\nagent_id = "limits"\nframework = "langgraph"\n'
        '[runtime]\ntype = "docker"\n' + resources +
        '[build]\ncontext = "."\ndockerfile = "Dockerfile"\n[launch]\nargv = ["python"]\n', encoding='utf-8')
    return tmp_path


def load(directory):
    return AgentContainerConfig.from_agent_dir(
        directory, secret_resolver=EnvironmentSecretResolver({}), environ={}, resolve_model=False)


def test_undeclared_limits_leave_the_policy_arguments_unchanged(tmp_path):
    config = load(agent_directory(tmp_path))
    assert config.resources == ResourceLimits()
    arguments = DockerPolicy().run_arguments()
    assert with_resource_limits(arguments, config.resources) == arguments


def test_declared_limits_replace_only_their_own_arguments(tmp_path):
    config = load(agent_directory(
        tmp_path, '[runtime.resources]\ncpus = 2\nmemory = "4g"\npids_limit = 1024\n'))
    assert config.resources == ResourceLimits(cpus=2, memory='4g', pids_limit=1024)
    default = DockerPolicy().run_arguments()
    limited = with_resource_limits(default, config.resources)
    assert [a for a in limited if a.startswith(('--cpus=', '--memory=', '--pids-limit='))] == [
        '--pids-limit=1024', '--memory=4g', '--cpus=2']
    kept = lambda arguments: [a for a in arguments if not a.startswith(('--cpus=', '--memory=', '--pids-limit='))]
    assert kept(limited) == kept(default)
    assert '--cap-drop=ALL' in limited and '--security-opt=no-new-privileges' in limited


def test_a_partial_declaration_keeps_the_other_policy_limits():
    limited = with_resource_limits(DockerPolicy().run_arguments(), ResourceLimits(pids_limit=512))
    assert {'--pids-limit=512', '--memory=2g', '--cpus=1.0'} <= set(limited)


def test_limits_apply_to_the_evaluation_container_policy(tmp_path):
    policy = ControllerExecutionPolicy(tmp_path / 'storage', repository=tmp_path / 'repository')
    limited = with_resource_limits(policy.run_arguments(), ResourceLimits(memory='4g', pids_limit=1024))
    assert '--memory=4g' in limited and '--pids-limit=1024' in limited and '--cpus=1.0' in limited
    # Mount specifications that follow the policy flags are passed through untouched.
    assert [a for a in limited if a.startswith('type=bind')] == [
        a for a in policy.run_arguments() if a.startswith('type=bind')]


def test_execution_environment_records_the_effective_limits():
    arguments = with_resource_limits(DockerPolicy().run_arguments(),
                                     ResourceLimits(cpus=2, memory='4g', pids_limit=1024))
    environment = describe_environment(arguments, workdir='/opt/agent', timeout=600,
                                       egress=EgressSettings(), interception=SimpleNamespace())
    assert environment.as_dict()['limits'] == {
        'cpus': '2', 'memory': '4g', 'pids-limit': '1024', 'timeout_seconds': 600}


@pytest.mark.parametrize('table, field', [
    ({'cpus': 0.1}, 'cpus'), ({'cpus': 9}, 'cpus'), ({'cpus': True}, 'cpus'), ({'cpus': '2'}, 'cpus'),
    ({'cpus': float('inf')}, 'cpus'),
    ({'pids_limit': 63}, 'pids_limit'), ({'pids_limit': 4097}, 'pids_limit'),
    ({'pids_limit': 512.0}, 'pids_limit'), ({'pids_limit': True}, 'pids_limit'),
    ({'memory': '128m'}, 'memory'), ({'memory': '17g'}, 'memory'), ({'memory': '4G'}, 'memory'),
    ({'memory': '4gb'}, 'memory'), ({'memory': 4}, 'memory'), ({'memory': '-1g'}, 'memory'),
    ({'memory': 'g'}, 'memory'), ({'memory': '1.5g'}, 'memory'),
    ({'swap': '1g'}, 'swap'), ({'privileged': True}, 'privileged'),
])
def test_invalid_declarations_are_rejected(table, field):
    with pytest.raises(ContainerConfigurationError, match=field):
        ResourceLimits.from_table(table)


def test_resources_must_be_a_table(tmp_path):
    with pytest.raises(ContainerConfigurationError, match=r'\[runtime.resources\] must be a table'):
        ResourceLimits.from_table('4g')
    directory = agent_directory(tmp_path, '[runtime.resources]\nmemory = "1t"\n')
    with pytest.raises(ContainerConfigurationError, match='memory'):
        load(directory)


@pytest.mark.parametrize('memory', ['256m', '512m', '2g', '16g', '16384m'])
def test_memory_sizes_within_bounds_are_accepted(memory):
    assert ResourceLimits.from_table({'memory': memory}).memory == memory
