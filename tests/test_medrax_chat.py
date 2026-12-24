"""Test the MedRAX Chat boundary without model downloads or a paid request."""
import base64
import importlib.util
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from agentbench.runtime.agentcontainer.config import ContainerConfigurationError, ResourceLimits
from agentbench.runtime.docker.environment import describe_environment
from agentbench.runtime.docker.policy import DockerPolicy, EgressSettings, with_resource_limits
from agentbench.runtime.docker.runtime import DockerRuntime, DockerRuntimeError, _model_cache_mount


@pytest.fixture
def bridge(tmp_path):
    path = Path(__file__).resolve().parents[1] / "resources/agents/90-medrax/bindings/bridge.py"
    spec = importlib.util.spec_from_file_location("medrax_bridge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ADDED = tmp_path / "added"
    module.ADDED.mkdir()
    return module


def test_gpu_is_opt_in_and_recorded():
    default = DockerPolicy().run_arguments()
    assert with_resource_limits(default, ResourceLimits()) == default
    limits = ResourceLimits.from_table({"gpus": 1, "memory": "16g", "model_cache": True})
    arguments = with_resource_limits(default, limits)
    assert limits.model_cache and arguments.count("--gpus=1") == 1
    assert "--cap-drop=ALL" in arguments and "--security-opt=no-new-privileges" in arguments
    env = describe_environment(arguments, workdir="/opt/agent", egress=EgressSettings(),
                               interception=None, timeout=3000)
    assert env.as_dict()["limits"]["gpus"] == "1"


@pytest.mark.parametrize("code,devices,expected", [
    (0, "cdi nvidia.com/gpu=0\ncdi nvidia.com/gpu=all\n", "--device=nvidia.com/gpu=0"),
    (0, "cdi nvidia.com/gpu=all\n", "--gpus=1"),
    (1, "", "--gpus=1"),
])
def test_single_gpu_discovery_and_environment(monkeypatch, code, devices, expected):
    runtime = DockerRuntime()
    monkeypatch.setattr(runtime, "_run_quiet", lambda *args, **kw: CompletedProcess(args, code, devices))
    cdi = runtime._has_nvidia_cdi(None)
    default = DockerPolicy().run_arguments()
    assert with_resource_limits(default, ResourceLimits(), nvidia_cdi=cdi) == default
    arguments = with_resource_limits(default, ResourceLimits.from_table({"gpus": 1}), nvidia_cdi=cdi)
    assert arguments == (*default, expected)
    env = describe_environment(arguments, workdir="/opt/agent", egress=EgressSettings(),
                               interception=None, timeout=3000)
    assert env.as_dict()["limits"]["gpus"] == "1"


@pytest.mark.parametrize("table", [{"gpus": True}, {"gpus": -1}, {"gpus": 2},
                                    {"gpus": "all"}, {"model_cache": "/private"}])
def test_reject_unsafe_runtime_arguments(table):
    with pytest.raises(ContainerConfigurationError):
        ResourceLimits.from_table(table)


def test_cache_source_is_fixed_and_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ABB_PROJECT_ROOT", str(tmp_path))
    for name in ("../outside", "x,readonly", "missing"):
        with pytest.raises(DockerRuntimeError):
            _model_cache_mount(name)
    root = tmp_path / "cache/model-weights/sample"
    root.mkdir(parents=True)
    assert _model_cache_mount("sample") == f"type=bind,source={root.resolve()},target=/model-weights,readonly"


def test_optional_cache_is_absent_or_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ABB_PROJECT_ROOT", str(tmp_path))
    assert _model_cache_mount("sample", optional=True) is None
    root = tmp_path / "cache/model-weights/sample"
    root.parent.mkdir(parents=True)
    root.symlink_to(tmp_path / "missing")
    with pytest.raises(DockerRuntimeError):
        _model_cache_mount("sample", optional=True)
    root.unlink()
    root.mkdir()
    assert _model_cache_mount("sample", optional=True) == _model_cache_mount("sample")


def test_plain_chat_does_not_auto_attach_files(bridge):
    (bridge.ADDED / "secret.png").write_bytes(b"private")
    for value in ("hello", {"message": "hello"}):
        assert bridge.state_from_input(value) == {"messages": [{"role": "user", "content": "hello"}]}


@pytest.mark.parametrize("bad", [{"image_path": "x"}, {"message": "x", "image_path": None},
                                 {"message": "x", "extra": "x"}, "image_path: test.jpg",
                                 "image_path:\nquestion", " "])
def test_invalid_input(bridge, bad):
    with pytest.raises(ValueError):
        bridge.state_from_input(bad)


def test_cannot_select_unstaged_files(bridge, tmp_path):
    private = tmp_path / "private.jpg"
    private.write_bytes(b"private")
    for name in (str(private), "../private.jpg", "."):
        with pytest.raises(ValueError):
            bridge.state_from_input({"message": "question", "image_path": name})


def test_chat_and_mapping_share_the_native_three_messages(bridge, monkeypatch):
    sample = bridge.ADDED / "example.jpg"
    sample.touch()
    monkeypatch.setattr(bridge, "_image_url", lambda p: "image-content" if p == sample.resolve() else None)
    for value in ({"image_path": "example.jpg", "message": "question"},
                  {"message": f"image_path: {sample}\nquestion"}):
        path, image, text = bridge.state_from_input(value)["messages"]
        assert path["content"] == f"image_path: {sample.resolve()}"
        assert image["content"] == [{"type": "image_url", "image_url": {"url": "image-content"}}]
        assert text["content"] == [{"type": "text", "text": "question"}]


def test_dicom_routes_original_to_tools_and_preview_to_vision(bridge, monkeypatch):
    src = bridge.ADDED / "example.dcm"
    src.touch()
    preview = bridge.ADDED / "preview.png"
    monkeypatch.setattr(bridge, "_image_url", lambda p: "preview" if p == preview else None)

    class Converter:
        def invoke(self, args):
            assert args == {"dicom_path": str(src.resolve())}
            return {"image_path": str(preview)}, {"PatientID": "omit-me"}

    state = bridge.state_from_input("image_path: example.dcm\nquestion", Converter())
    assert str(src.resolve()) in state["messages"][0]["content"]
    assert "preview" in str(state) and "omit-me" not in str(state)


def test_real_png_and_invalid_bytes(bridge):
    pytest.importorskip("PIL.Image", reason="Pillow is a worker dependency")
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")
    path = bridge.ADDED / "sample.jpg"
    path.write_bytes(png)
    assert bridge._image_url(path) == "data:image/png;base64," + base64.b64encode(png).decode()
    path.write_bytes(b"bad")
    with pytest.raises(OSError):
        bridge._image_url(path)
