"""Files and folders added in a chat are copied into the Agent container, never as a turn."""

from __future__ import annotations

import http.client
import io
import json
import os
import subprocess
import tarfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentbench.observe import chat as host
from agentbench.observe.chat_view import ChatController, upload_parts
from agentbench.observe.choices import Choice
from agentbench.runtime.docker import copy_in
from agentbench.runtime.docker.copy_in import CopyInError, copy_into

from tests.test_chat_view import FakeChat, wait_for


def done(args, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, code, stdout, stderr)


class Container:
    """Answers the docker calls of one copy and keeps the archive it was sent."""

    def __init__(self, taken=(), running=True, cp_code=0, home=True):
        self.taken, self.running, self.cp_code, self.home = set(taken), running, cp_code, home
        self.calls, self.archive, self.target = [], None, None

    def run(self, args, **kwargs):
        self.calls.append(args[:2])
        if args[:2] == ["container", "inspect"]:
            return done(args, 0, "true\n" if self.running else "false\n")
        if args[0] == "exec" and args[2] == "id":
            return done(args, 0, "10001\n" if args[3] == "-u" else "10002\n")
        if args[0] == "exec" and args[2:4] == ["test", "-d"]:
            return done(args, 0 if self.home is True and args[4] == "/opt/agent/home" else 1)
        if args[0] == "exec" and args[2:4] == ["test", "-e"]:
            exists = args[4] in self.taken or (self.home == "file" and args[4] == "/opt/agent/home")
            return done(args, 0 if exists else 1)
        if args[0] == "cp":
            assert args[1:3] == ["-a", "-"]
            self.target = args[3]
            self.archive = tarfile.open(fileobj=io.BytesIO(kwargs["stdin"].read()))
            return done(args, self.cp_code, "", "" if not self.cp_code else "no space left")
        raise AssertionError(args)


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "my data"
    (root / "sub").mkdir(parents=True)
    (root / "note.txt").write_text("pineapple", encoding="utf-8")
    (root / "sub" / "run.sh").write_text("echo hi", encoding="utf-8")
    os.chmod(root / "sub" / "run.sh", 0o755)
    return root


def test_a_folder_is_copied_under_opt_agent_and_owned_by_the_container_user(folder):
    container = Container()
    added = copy_into(container, "agent", folder)
    assert added.as_dict() == {"source": str(folder.resolve()), "container_path": "/opt/agent/home/my data",
                               "kind": "folder", "files": 2, "bytes": 16}
    members = {member.name: member for member in container.archive.getmembers()}
    assert set(members) == {"my data", "my data/note.txt", "my data/sub", "my data/sub/run.sh"}
    assert {(member.uid, member.gid, member.uname) for member in members.values()} == {(10001, 10002, "")}
    assert members["my data"].mode == 0o755 and members["my data/note.txt"].mode == 0o644
    if os.name != "nt":  # Windows has no execute bit to keep.
        assert members["my data/sub/run.sh"].mode == 0o755
    assert container.calls[0] == ["container", "inspect"] and container.target == "agent:/opt/agent/home"


def test_an_image_without_the_home_folder_gets_one_owned_by_the_container_user(folder):
    container = Container(home=False)
    assert copy_into(container, "agent", folder).container_path == "/opt/agent/home/my data"
    assert container.target == "agent:/opt/agent"
    members = {member.name: member for member in container.archive.getmembers()}
    assert members["home"].isdir() and (members["home"].uid, members["home"].mode) == (10001, 0o755)
    assert "home/my data/note.txt" in members
    with pytest.raises(CopyInError, match="not a folder"):
        copy_into(Container(home="file"), "agent", folder)


def test_a_taken_name_gets_a_numbered_suffix_and_nothing_is_overwritten(folder):
    container = Container(taken={"/opt/agent/home/my data", "/opt/agent/home/my data-2"})
    assert copy_into(container, "agent", folder).container_path == "/opt/agent/home/my data-3"
    container = Container(taken={"/opt/agent/home/note.txt"})
    added = copy_into(container, "agent", folder / "note.txt")
    assert (added.container_path, added.kind) == ("/opt/agent/home/note-2.txt", "file")
    assert [member.name for member in container.archive.getmembers()] == ["note-2.txt"]


def test_links_inside_a_folder_are_copied_as_links(folder, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("host secret", encoding="utf-8")
    try:
        (folder / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("Creating symbolic links needs a privilege on this host")
    container = Container()
    added = copy_into(container, "agent", folder)
    link = container.archive.getmember("my data/link.txt")
    assert link.issym() and added.files == 2


@pytest.mark.parametrize("make, message", [
    (lambda root: Path("relative/path"), "absolute path"),
    (lambda root: root / "missing", "No such file or folder"),
])
def test_bad_paths_are_refused_before_docker_is_called(folder, make, message):
    container = Container()
    with pytest.raises(CopyInError, match=message):
        copy_into(container, "agent", make(folder))
    assert container.calls == []


def test_the_size_limit_and_a_failed_copy_are_reported(folder):
    with pytest.raises(CopyInError, match="the limit is 10 bytes"):
        copy_into(Container(), "agent", folder, limit=10)
    with pytest.raises(CopyInError, match="no space left"):
        copy_into(Container(cp_code=1), "agent", folder)


def test_a_container_that_never_runs_is_reported():
    ticks = iter(range(100))
    with pytest.raises(CopyInError, match="not running"):
        copy_in.wait_running(Container(running=False), "agent", seconds=3, poll=0, clock=lambda: next(ticks))


# -- terminal chat ------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("/add file C:\\data\\my folder", "C:\\data\\my folder"),
    ('/add folder "/home/me/a b"', "/home/me/a b"),
    ("/add file", ""), ("/add something /x", ""), ("/add", ""),
    ("/added file x", None), ("hello /add file x", None),
])
def test_add_commands_are_recognized(text, expected):
    assert host.parse_add(text) == expected


class AddingChat:
    # Nothing is staged before /start.
    prestart_target, sample, needs_material, staged = "/opt/agent/home", None, False, ()

    def missing_material(self):
        return None

    def __init__(self, agent, **options):
        self.turns, self.sent, self.added, self.directory = [], [], [], Path("chat-run")

    def start(self):
        return self.directory

    def add_path(self, path):
        if path.endswith("missing"):
            raise CopyInError(f"No such file or folder: {path}")
        self.added.append(path)
        return {"kind": "folder", "container_path": "/opt/agent/home/data"}

    def send(self, text):
        self.sent.append(text)
        self.turns.append({"turn": len(self.turns) + 1, "status": "succeeded"})
        return {"status": "succeeded", "output": "ok"}

    def offered_choice(self, number):
        return Choice("Which?", ("A", "B")) if number == 1 else None

    def close(self, status, error):
        return {"status": status, "turns": self.turns, "atif": {"status": "skipped"}}


def test_adding_in_the_terminal_is_not_a_turn_and_keeps_offered_options(monkeypatch):
    from agentbench.cli.terminal_ui.choice_prompt import ask_choice
    monkeypatch.setattr(host, "record_paths", lambda directory: [])
    answers = iter(["/start", "start", "/add file /data", "/add file /missing", "/add file", "2", "/exit"])
    written, chats, labels = [], [], []

    def factory(agent, **options):
        chats.append(AddingChat(agent))
        return chats[0]

    import contextlib

    @contextlib.contextmanager
    def waiting(label):
        labels.append(label)
        yield

    host.run_chat(SimpleNamespace(agent_id="demo"), output=Path("."), environ={}, read=lambda prompt: next(answers),
                  write=written.append, session_factory=factory, choose=ask_choice, waiting=waiting)
    assert chats[0].added == ["/data"] and chats[0].sent == ["start", "B"]
    assert "Folder has been added: path: /opt/agent/home/data" in written
    assert "Could not add /missing: No such file or folder: /missing" in written
    assert host.ADD_USAGE in written
    assert labels.count("Adding") == 2  # The usage message needs no container call.


def test_a_chat_session_records_added_paths_in_run_json(tmp_path):
    session = host.ChatSession(SimpleNamespace(agent_id="demo", path=tmp_path), output=tmp_path, environ={})
    session.directory, session.run = tmp_path, {"run_id": "r", "turns": []}
    session.session = SimpleNamespace(add_path=lambda source: copy_in.AddedPath(
        str(source), "/opt/agent/home/x", "file", 1, 3))
    added = session.add_path("/host/x")
    saved = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert saved["attachments"] == [added] and added["container_path"] == "/opt/agent/home/x" and added["added_at"]
    assert session.turns == []


# -- chat page ----------------------------------------------------------------

class PageChat(FakeChat):
    def add_path(self, source):
        source = Path(source)
        files = sorted(path.relative_to(source.parent).as_posix() for path in source.rglob("*") if path.is_file())
        record = {"kind": "folder" if source.is_dir() else "file", "container_path": f"/opt/agent/home/{source.name}",
                  "files": files or [source.name], "added_at": "2026-11-29T10:00:00+00:00"}
        self.run.setdefault("attachments", []).append(record)
        return record


def page_controller(tmp_path):
    chat = ChatController(SimpleNamespace(agent_id="demo", path=tmp_path), output=tmp_path / "results", environ={},
                          session_factory=PageChat, preview=lambda directory, run: ({"steps": []}, {}))
    chat.start()
    return chat


def test_upload_paths_must_stay_inside_their_batch():
    assert upload_parts("my data/sub/a b.txt") == ["my data", "sub", "a b.txt"]
    for unsafe in ("../x", "a//b", "/abs", "a/./b", "c:x", "a\\b", "", "a\x00b"):
        with pytest.raises(ValueError):
            upload_parts(unsafe)


def test_a_page_upload_is_staged_then_copied_and_the_staging_copy_removed(tmp_path, monkeypatch):
    import tempfile
    created = []
    original = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: created.append(original(**kwargs)) or created[-1])
    chat = page_controller(tmp_path)
    for relative, body in (("data/a.txt", b"one"), ("data/sub/b.txt", b"two")):
        chat.upload("abcdef12", relative, io.BytesIO(body), len(body))
    staging = chat._uploads["abcdef12"][0]
    added = chat.commit("abcdef12")
    assert added["files"] == ["data/a.txt", "data/sub/b.txt"] and added["container_path"] == "/opt/agent/home/data"
    assert not staging.exists() and chat.state()["attachments"] == [added]
    assert len(created) == 1  # One staging directory per batch, not per file.
    assert chat.state()["turns"] == []
    with pytest.raises(KeyError):
        chat.commit("abcdef12")


def test_page_uploads_are_refused_when_unsafe_too_large_or_after_the_end(tmp_path, monkeypatch):
    chat = page_controller(tmp_path)
    with pytest.raises(ValueError, match="upload ID"):
        chat.upload("../x", "a.txt", io.BytesIO(b"x"), 1)
    with pytest.raises(ValueError, match="ended early"):
        chat.upload("abcdef12", "a.txt", io.BytesIO(b"x"), 5)
    monkeypatch.setattr(copy_in, "MAX_ADD_BYTES", 4)
    with pytest.raises(ValueError, match="at most 4 bytes"):
        chat.upload("abcdef34", "b.txt", io.BytesIO(b"12345"), 5)
    chat.upload("abcdef56", "c.txt", io.BytesIO(b"1"), 1)
    staged = [directory for directory, _ in chat._uploads.values()]
    chat.chat.release.set()
    chat.end(wait=True)
    assert not any(directory.exists() for directory in staged)  # Ending drops unfinished uploads.
    with pytest.raises(RuntimeError, match="ended"):
        chat.upload("abcdef78", "d.txt", io.BytesIO(b"1"), 1)


def test_two_files_in_one_batch_are_refused_at_commit(tmp_path):
    chat = page_controller(tmp_path)
    chat.upload("abcdef12", "a.txt", io.BytesIO(b"1"), 1)
    chat.upload("abcdef12", "b.txt", io.BytesIO(b"2"), 1)
    with pytest.raises(ValueError, match="exactly one"):
        chat.commit("abcdef12")


@pytest.fixture
def page(tmp_path, monkeypatch):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    from agentbench.cli.viewer import chat as viewer
    from agentbench.cli.viewer.server import ViewerHTTPServer
    monkeypatch.setattr(viewer, "WEB_ROOT", web)
    chat = page_controller(tmp_path)
    instance = ViewerHTTPServer(("127.0.0.1", 0), viewer.build_chat_handler(chat, "secret-token"))
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    yield instance.server_port, chat
    instance.shutdown()
    instance.server_close()


def post(port, path, body, content_type, token="secret-token"):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("POST", path, body=body, headers={
        "Content-Type": content_type, "Content-Length": str(len(body)),
        "Origin": f"http://127.0.0.1:{port}", "X-ABB-Control-Token": token})
    response = connection.getresponse()
    payload = json.loads(response.read().decode("utf-8") or "{}")
    connection.close()
    return response.status, payload


def test_the_page_uploads_raw_files_and_commits_them_with_the_token(page):
    port, chat = page
    upload = "/api/chat/uploads?upload=abcdef12&path="
    assert post(port, upload + "pics%2Fcat.png", b"PNG", "application/octet-stream", token="wrong")[0] == 403
    assert post(port, upload + "pics%2Fcat.png", b"PNG", "application/json")[0] == 400
    assert post(port, upload + "..%2Fcat.png", b"PNG", "application/octet-stream")[0] == 400
    assert post(port, upload + "pics%2Fcat.png", b"PNG", "application/octet-stream")[0] == 201
    status, added = post(port, "/api/chat/uploads/commit", b'{"upload": "abcdef12"}', "application/json")
    assert status == 201 and added["files"] == ["pics/cat.png"]
    assert post(port, "/api/chat/uploads/commit", b'{"upload": "abcdef12"}', "application/json")[0] == 404
    wait_for(lambda: chat.state()["attachments"] == [added])
