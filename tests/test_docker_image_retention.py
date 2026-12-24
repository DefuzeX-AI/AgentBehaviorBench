"""Superseded image tags are removed; images in use and Suite images stay."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from agentbench.runtime.docker import ownership
from agentbench.runtime.docker.image_builder import DockerImageBuilder
from agentbench.runtime.docker.image_retention import prune_repository, repositories


class Images:
    def __init__(self, tags, *, in_container=()):
        self.tags, self.in_container, self.removed, self.built = list(tags), set(in_container), [], []

    def run(self, args, **kwargs):
        if args[:2] == ["image", "ls"] and "--filter" in args:
            return subprocess.CompletedProcess(args, 0, "defuzex-agentbench/agent\nother/agent\n", "")
        if args[:2] == ["image", "ls"]:
            return subprocess.CompletedProcess(args, 0, "\n".join(self.tags) + "\n<none>\n", "")
        if args[:2] == ["image", "rm"]:
            assert "--force" not in args and kwargs["cleanup"] is True
            tag = args[2].rpartition(":")[2]
            if tag in self.in_container:
                return subprocess.CompletedProcess(args, 1, "", "image is being used by a container")
            self.removed.append(tag)
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0] == "build":
            self.built.append(args[args.index("--tag") + 1])
            self.tags.insert(0, self.built[-1].rpartition(":")[2])
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)


def test_only_the_newest_tags_of_a_repository_are_kept():
    images = Images(["newest", "previous", "old", "older"])
    removed = prune_repository(images, "defuzex-agentbench/agent")
    assert images.removed == ["old", "older"]
    assert removed == ["defuzex-agentbench/agent:old", "defuzex-agentbench/agent:older"]


def test_images_used_by_a_container_or_a_live_process_are_left_alone():
    ownership.claim_image("defuzex-agentbench/agent:claimed")
    images = Images(["newest", "previous", "claimed", "running", "protected", "old"], in_container={"running"})
    prune_repository(images, "defuzex-agentbench/agent", protected=("defuzex-agentbench/agent:protected",))
    assert images.removed == ["old"]


def test_only_abb_repositories_are_listed_for_pruning():
    assert repositories(Images([])) == ["defuzex-agentbench/agent"]


def test_building_a_new_tag_removes_the_superseded_ones(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    images = Images(["previous", "old"])
    tag = DockerImageBuilder(command_runner=images).build(
        context=tmp_path, dockerfile=tmp_path / "Dockerfile", repository="agent")
    assert images.built == [tag] and images.removed == ["old"]
    assert tag in ownership.claimed_images()


def test_a_cached_image_is_reused_without_building_or_pruning(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    calls = []

    def run(args, **kwargs):
        calls.append(args[:2])
        digest = args[-1].rpartition(":")[2]
        return subprocess.CompletedProcess(args, 0, digest, "")

    DockerImageBuilder(command_runner=SimpleNamespace(run=run)).build(
        context=tmp_path, dockerfile=tmp_path / "Dockerfile", repository="agent")
    assert calls == [["image", "inspect"]]
