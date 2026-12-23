"""The frozen image of an issue package: reuse the tag, else load a verified archive."""
import hashlib
from types import SimpleNamespace

import pytest

from agentbench.experiment_setup.issues import image

URL = "https://huggingface.co/datasets/owner/repo/resolve/" + "a" * 40 + "/demo/7.zip"
DATA = b"image-archive"
DIGEST = hashlib.sha256(DATA).hexdigest()
BUNDLE = {"image": {"tag": "abb-issue/demo:1", "archive": "images/demo-1.tar", "archive_sha256": DIGEST}}


class Docker:
    """Records docker commands; the tag exists from the start or once an archive is loaded."""

    def __init__(self, present=False, load_code=0, provides_tag=True):
        self.present, self.load_code, self.provides_tag = present, load_code, provides_tag
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            return SimpleNamespace(returncode=0 if self.present else 1, stdout="sha256:x", stderr="")
        assert command[:3] == ["docker", "load", "--input"]
        if self.load_code == 0 and self.provides_tag:
            self.present = True
        return SimpleNamespace(returncode=self.load_code, stdout="", stderr="broken archive")

    def loaded(self):
        return [command[3] for command in self.commands if command[1] == "load"]


def quiet(text):
    pass


def test_present_tag_is_used_without_touching_the_archive(tmp_path):
    docker = Docker(present=True)
    assert image.ensure_image(BUNDLE, URL, tmp_path, run=docker, fetch=None, write=quiet) == "present"
    assert docker.loaded() == []


def test_verified_local_archive_is_loaded_without_download(tmp_path):
    (tmp_path / "demo-1.tar").write_bytes(DATA)
    docker = Docker()
    assert image.ensure_image(BUNDLE, URL, tmp_path, run=docker, fetch=None, write=quiet) == "archive"
    assert docker.loaded() == [str(tmp_path / "demo-1.tar")]


def test_missing_archive_is_downloaded_from_the_package_repository_then_loaded(tmp_path):
    fetched = []

    def fetch(url, digest, target):
        fetched.append((url, digest))
        target.write_bytes(DATA)

    docker = Docker()
    assert image.ensure_image(BUNDLE, URL, tmp_path, run=docker, fetch=fetch, write=quiet) == "downloaded"
    assert fetched == [("https://huggingface.co/datasets/owner/repo/resolve/" + "a" * 40 + "/images/demo-1.tar",
                        DIGEST)]
    assert docker.loaded() == [str(tmp_path / "demo-1.tar")]


def test_local_archive_with_another_digest_is_not_loaded_but_downloaded_again(tmp_path):
    (tmp_path / "demo-1.tar").write_bytes(b"stale")
    fetched = []
    image.ensure_image(BUNDLE, URL, tmp_path, run=Docker(),
                       fetch=lambda url, digest, target: fetched.append(url) or target.write_bytes(DATA),
                       write=quiet)
    assert len(fetched) == 1 and (tmp_path / "demo-1.tar").read_bytes() == DATA


def test_no_tag_no_archive_and_no_address_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="no huggingface_url"):
        image.ensure_image(BUNDLE, None, tmp_path, run=Docker(), fetch=None, write=quiet)


def test_failed_load_reports_docker_output(tmp_path):
    (tmp_path / "demo-1.tar").write_bytes(DATA)
    with pytest.raises(RuntimeError, match="docker load failed: broken archive"):
        image.ensure_image(BUNDLE, URL, tmp_path, run=Docker(load_code=1), fetch=None, write=quiet)


def test_archive_that_does_not_provide_the_tag_is_an_error(tmp_path):
    (tmp_path / "demo-1.tar").write_bytes(DATA)
    with pytest.raises(RuntimeError, match="does not provide the tag abb-issue/demo:1"):
        image.ensure_image(BUNDLE, URL, tmp_path, run=Docker(provides_tag=False), fetch=None, write=quiet)


@pytest.mark.parametrize("change, message", [
    ({"tag": "Demo:1"}, "image.tag"),
    ({"tag": "demo"}, "image.tag"),
    ({"archive": "../demo.tar"}, "image.archive"),
    ({"archive": "/abs/demo.tar"}, "image.archive"),
    ({"archive_sha256": "abc"}, "image.archive_sha256"),
])
def test_image_description_is_validated(change, message):
    with pytest.raises(ValueError, match=message):
        image.image_spec({"image": {**BUNDLE["image"], **change}})


def test_bundle_without_an_image_is_rejected():
    with pytest.raises(ValueError, match="image must be an object"):
        image.image_spec({})
