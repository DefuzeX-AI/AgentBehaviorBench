"""Added files can be copied into a named folder of the added-files location."""
from types import SimpleNamespace

import pytest

from agentbench.observe.chat import ChatSession
from agentbench.observe.chat_view import ChatController
from agentbench.runtime.docker.copy_in import CopyInError, copy_into

from tests.test_chat_add import Container


def test_a_named_folder_is_created_with_every_missing_level(tmp_path):
    source = tmp_path / "data.csv"
    source.write_text("x\n1\n", encoding="utf-8")
    # Neither /opt/agent/home nor its dataset folder exists yet.
    container = Container(home=False)
    added = copy_into(container, "agent", source, directory="dataset")
    assert added.container_path == "/opt/agent/home/dataset/data.csv"
    assert container.target == "agent:/opt/agent"
    members = container.archive.getmembers()
    assert [member.name for member in members] == ["home", "home/dataset", "home/dataset/data.csv"]
    assert all((member.uid, member.gid) == (10001, 10002) for member in members)


def test_an_existing_home_only_gains_the_named_folder(tmp_path):
    source = tmp_path / "data.csv"
    source.write_text("x\n", encoding="utf-8")
    container = Container()
    assert copy_into(container, "agent", source, directory="dataset").container_path == "/opt/agent/home/dataset/data.csv"
    assert container.target == "agent:/opt/agent/home"
    assert [member.name for member in container.archive.getmembers()] == ["dataset", "dataset/data.csv"]


@pytest.mark.parametrize("directory", ["../x", "a/b", "..", ".hidden", "a b", "x" * 65])
def test_only_one_plain_folder_name_is_accepted(tmp_path, directory):
    source = tmp_path / "data.csv"
    source.write_text("x\n", encoding="utf-8")
    with pytest.raises(CopyInError, match="plain folder name"):
        copy_into(Container(), "agent", source, directory=directory)


class Session:
    returncode = None

    def __init__(self):
        self.calls = []

    def add_path(self, source, directory=None):
        self.calls.append((str(source), directory))
        return SimpleNamespace(as_dict=lambda: {"source": str(source), "kind": "file", "files": 1, "bytes": 1,
                                                "container_path": "/opt/agent/home/x"})


def chat(tmp_path):
    session = ChatSession(SimpleNamespace(path=tmp_path, agent_id="agent"), output=tmp_path, environ={})
    session.session, session.directory, session.run = Session(), tmp_path, {"turns": []}
    return session


def test_the_chat_session_passes_the_folder_through(tmp_path):
    session = chat(tmp_path)
    session.add_path("/host/data.csv", "dataset")
    session.add_path("/host/note.txt")
    assert session.session.calls == [("/host/data.csv", "dataset"), ("/host/note.txt", None)]
    assert len(session.run["attachments"]) == 2


def test_the_page_commit_passes_the_folder_through(tmp_path):
    session = chat(tmp_path)
    controller = ChatController(SimpleNamespace(path=tmp_path, agent_id="agent"), output=tmp_path, environ={},
                                session_factory=lambda *args, **kwargs: session)
    controller.phase = "ready"
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "data.csv").write_text("x\n", encoding="utf-8")
    controller._uploads["abcdef12"] = [staging, 2]
    controller.commit("abcdef12", "dataset")
    assert session.session.calls[0][1] == "dataset"
