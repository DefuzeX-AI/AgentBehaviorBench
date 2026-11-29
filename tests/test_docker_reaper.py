"""Resources of an ended ABB process are removed; a live owner keeps its own."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import os

import pytest

from agentbench.runtime.docker import ownership, reaper

DEAD, LIVE, UNKNOWN = "a" * 12, "b" * 12, "c" * 12
SUFFIX = {DEAD: "1" * 32, LIVE: "2" * 32, UNKNOWN: "3" * 32, "": "4" * 32}


@pytest.fixture
def owners(tmp_path, monkeypatch):
    """A dead owner (lock file, nobody holds it), a live one and an unrecorded one."""
    directory = tmp_path / "owners"
    directory.mkdir()
    monkeypatch.setenv(ownership.OWNERS_ENV, str(directory))
    (directory / f"{DEAD}.lock").touch()
    held = ownership.hold(directory / f"{LIVE}.lock")
    assert held is not None
    yield directory
    os.close(held)


class Docker:
    def __init__(self):
        self.removed = []

    def run(self, args, **kwargs):
        assert kwargs["cleanup"] is True
        if args[0] == "ps":
            lines = [f"defuzex-{SUFFIX[owner]}-agent\t{owner}\tagent\texited" for owner in SUFFIX]
            lines += ["someone-elses-container\t" + DEAD + "\tagent\trunning", "malformed line"]
            return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")
        if args[:2] == ["network", "ls"]:
            lines = [f"defuzex-{SUFFIX[owner]}-egress\t{owner}\tnetwork\t-" for owner in SUFFIX]
            return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")
        self.removed.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")


def test_owner_state_distinguishes_dead_live_and_unrecorded(owners):
    assert ownership.state(DEAD) == "dead"
    assert ownership.state(DEAD) == "dead"  # Probing leaves the record in place.
    assert ownership.state(LIVE) == "alive"
    assert ownership.state(UNKNOWN) == "unknown"
    assert ownership.state("../escape") == "unknown"
    assert ownership.state(ownership.current_owner()) == "alive"


def test_scan_reports_only_resources_of_dead_owners(owners):
    found = reaper.scan(Docker())
    assert [(item.kind, item.name) for item in found] == [
        ("container", f"defuzex-{SUFFIX[DEAD]}-agent"), ("network", f"defuzex-{SUFFIX[DEAD]}-egress")]


def test_unrecorded_and_unlabelled_resources_need_an_explicit_request(owners):
    names = {item.name for item in reaper.scan(Docker(), include_unowned=True)}
    assert names == {f"defuzex-{SUFFIX[owner]}-{role}" for owner in (DEAD, UNKNOWN, "")
                     for role in ("agent", "egress")}
    assert not any(SUFFIX[LIVE] in name for name in names)


def test_reap_removes_containers_before_networks_and_forgets_the_owner(owners, tmp_path, monkeypatch):
    temporary = tmp_path / "temp"
    temporary.mkdir()
    monkeypatch.setattr(reaper.tempfile, "gettempdir", lambda: str(temporary))
    abandoned = temporary / f"{reaper.SECRET_PREFIX}{DEAD}-x1"
    in_use = temporary / f"{reaper.SECRET_PREFIX}{LIVE}-x2"
    legacy = temporary / f"{reaper.SECRET_PREFIX}legacy01"
    for path in (abandoned, in_use, legacy):
        path.mkdir()
        (path / "model.token").write_text("secret")
    docker = Docker()
    report = reaper.reap(docker)
    assert docker.removed == [["container", "rm", "--force", f"defuzex-{SUFFIX[DEAD]}-agent"],
                              ["network", "rm", f"defuzex-{SUFFIX[DEAD]}-egress"]]
    assert not report.failed and not abandoned.exists()
    assert in_use.is_dir() and legacy.is_dir()
    assert not (owners / f"{DEAD}.lock").exists() and (owners / f"{LIVE}.lock").exists()


def test_failed_removal_keeps_the_owner_record_for_the_next_sweep(owners, tmp_path, monkeypatch):
    monkeypatch.setattr(reaper.tempfile, "gettempdir", lambda: str(tmp_path))
    docker = Docker()
    remove = docker.run

    def run(args, **kwargs):
        if args[:2] == ["network", "rm"]:
            return subprocess.CompletedProcess(args, 1, "", "has active endpoints")
        return remove(args, **kwargs)

    report = reaper.reap(SimpleNamespace(run=run))
    assert report.failed == [f"defuzex-{SUFFIX[DEAD]}-egress"]
    assert (owners / f"{DEAD}.lock").exists()


def test_automatic_sweep_runs_once_and_never_raises(owners):
    reaper.reset_for_tests()
    calls = []

    def broken(args, **kwargs):
        calls.append(args)
        raise OSError("docker not found")

    assert reaper.reap_once(SimpleNamespace(run=broken)) is None
    assert reaper.reap_once(SimpleNamespace(run=broken)) is None
    assert len(calls) == 1


def test_runtime_labels_every_resource_with_its_owner():
    from agentbench.runtime.docker.runtime import DockerRuntime
    labels = DockerRuntime(environ={})._labels("agent", "f" * 32)
    assert f"{ownership.OWNER_LABEL}={ownership.current_owner()}" in labels
    assert "abb.role=agent" in labels


def test_clean_docker_dry_run_lists_without_removing(owners, tmp_path, monkeypatch, capsys):
    from agentbench.cli.features.clean import clean_docker
    monkeypatch.setattr(reaper.tempfile, "gettempdir", lambda: str(tmp_path))
    docker = Docker()
    listing = docker.run

    def run(args, **kwargs):
        if args[:2] == ["image", "ls"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        return listing(args, **kwargs)

    commands = SimpleNamespace(run=run)
    assert clean_docker(SimpleNamespace(include_unowned=False, dry_run=True, yes=False), commands) == 0
    assert docker.removed == []
    assert f"defuzex-{SUFFIX[DEAD]}-agent" in capsys.readouterr().out
    assert clean_docker(SimpleNamespace(include_unowned=False, dry_run=False, yes=False), commands) == 0
    assert len(docker.removed) == 2
