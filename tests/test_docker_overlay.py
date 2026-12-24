"""ABB dependency layers stay cached across ABB source edits when that is safe."""

from __future__ import annotations

from agentbench.runtime.docker.overlay import add_dependency_layers

LAYERS = ["USER root", "RUN python -m pip install dependency"]
UNIT = """FROM node:24
ENV PATH=/opt/venv/bin:$PATH
COPY agent/ ./agent/
RUN cd agent && npm ci \\
    && useradd agent
COPY .abb-runtime/ /opt/abb-runtime/
COPY agent.toml ./
USER agent
"""


def _order(text, *needles):
    positions = [text.index(needle) for needle in needles]
    return positions == sorted(positions)


def test_layers_go_before_the_runtime_copy_and_the_image_user_is_unchanged():
    staged = add_dependency_layers(UNIT, LAYERS, "agent")
    assert _order(staged, "npm ci", "RUN python -m pip install dependency", "USER root\nCOPY .abb-runtime/",
                  "COPY agent.toml", "USER agent")
    assert staged.rstrip().endswith("USER agent")
    assert staged.count("COPY .abb-runtime/") == 1


def test_repeated_additions_keep_their_order_before_the_runtime_copy():
    staged = add_dependency_layers(UNIT, ["USER root", "RUN first"], "agent")
    staged = add_dependency_layers(staged, ["USER root", "COPY .abb-runtime/agentbench/x.txt /x.txt", "RUN second"], "agent")
    staged = add_dependency_layers(staged, ["USER root", "RUN third"], "agent")
    assert _order(staged, "RUN first", "RUN second", "RUN third", "COPY .abb-runtime/ /opt/abb-runtime/")


def test_an_earlier_user_is_restored_after_the_inserted_layers():
    source = UNIT.replace("COPY agent/ ./agent/", "USER builder\nCOPY agent/ ./agent/").replace(
        "COPY agent.toml ./", "WORKDIR /srv")
    staged = add_dependency_layers(source, LAYERS, "agent")
    assert "RUN python -m pip install dependency\nUSER builder\nCOPY .abb-runtime/" in staged


def _appended(source):
    staged = add_dependency_layers(source, LAYERS, "agent")
    assert staged == source + "\nUSER root\nRUN python -m pip install dependency\nUSER agent\n"


def test_layers_are_appended_when_a_later_instruction_could_change_the_result():
    # A later RUN or ENV may create the interpreter the install has to target.
    _appended(UNIT.replace("COPY agent.toml ./", "RUN python -m venv /opt/venv"))
    _appended(UNIT.replace("COPY agent.toml ./", "ENV PATH=/opt/other/bin:$PATH"))
    # With no earlier USER, a WORKDIR would be created by an unknown user.
    _appended(UNIT.replace("COPY agent.toml ./", "WORKDIR /srv"))


def test_layers_are_appended_without_a_runtime_copy_in_the_final_stage():
    _appended("FROM scratch\nUSER agent\n")
    _appended("FROM python AS build\nCOPY .abb-runtime/ /opt/abb-runtime/\nFROM python\nCOPY --from=build /x /x\nUSER agent\n")


def test_layers_are_appended_when_the_dockerfile_uses_a_here_document():
    _appended(UNIT.replace("COPY agent.toml ./", "COPY <<EOF /etc/motd\nRUN not-an-instruction\nEOF"))


def test_worker_and_evaluation_layers_precede_the_runtime_copy(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from agentbench.runtime.docker import evaluation_image, worker_build
    unit = tmp_path / "unit"
    (unit / "agent").mkdir(parents=True)
    (unit / "Dockerfile").write_text(UNIT)
    (unit / "agent.toml").write_text('agent_id = "example"\n[launch]\nargv = ["python", "worker.py"]\n')
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("sdk==1\n")
    monkeypatch.setattr(worker_build, "stage_adapter_dependencies", lambda *args: None)
    agent = SimpleNamespace(path=unit, agent_id="example", framework="acp")
    with evaluation_image.evaluation_image(agent, requirements=requirements, worker_module="sdk.worker",
                                           image_environment=("SDK_FLAG=1",)) as staged:
        config = SimpleNamespace(agent_root=staged.path, build_context=staged.path,
                                 dockerfile=staged.path / "Dockerfile")
        with worker_build.worker_build_context(config) as (context, dockerfile):
            text = dockerfile.read_text(encoding="utf-8")
    assert _order(text, "ENV SDK_FLAG=1", "/opt/abb-sdk/requirements.txt", "/opt/abb-runtime-deps/requirements.txt\n",
                  "COPY .abb-runtime/ /opt/abb-runtime/", "COPY .abb-runtime/ /opt/abb-sdk-runtime/")
    assert text.rstrip().endswith("USER agent")
