import stat
import zipfile

import pytest

from scripts import prepare_chat_source as source


def link(archive, name, target):
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive.writestr(entry, target)


@pytest.fixture
def unit(tmp_path, monkeypatch):
    monkeypatch.setattr(source, "ROOT", tmp_path)
    archive = tmp_path / "upstream.zip"
    monkeypatch.setattr(source, "source_archive", lambda *args: archive)

    def create(agent):
        root = tmp_path / "resources/agents" / source.UNITS[agent]
        root.mkdir(parents=True)
        root.joinpath("agent.toml").write_text(
            '[source]\nrepository="https://example.org/upstream"\nrevision="' + "a" * 40 + '"\n'
        )
        return archive, root / "agent"

    return create


def test_readany_materializes_only_verified_image_link(unit):
    archive, destination = unit("readany")
    with zipfile.ZipFile(archive, "w") as upstream:
        upstream.writestr("assets/logo.png", b"logo")
        link(upstream, source.IMAGES, "../../assets")
    source.prepare("readany")
    assert not (destination / source.IMAGES).is_symlink()
    assert (destination / source.IMAGES / "logo.png").read_bytes() == b"logo"


def test_aix_omits_embedding_but_rejects_unexpected_lfs(unit):
    archive, destination = unit("aix-db")
    pointer = b"version https://git-lfs.github.com/spec/v1\n"
    with zipfile.ZipFile(archive, "w") as upstream:
        upstream.writestr(source.EMBEDDING + "blobs/model", pointer)
        upstream.writestr("model/db.py", b"application model")
    source.prepare("aix-db")
    assert not (destination / source.EMBEDDING).exists()
    assert (destination / "model/db.py").is_file()
    destination.rename(destination.with_name("first-preparation"))
    with zipfile.ZipFile(archive, "a") as upstream:
        upstream.writestr("another/model", pointer)
    with pytest.raises(ValueError, match="Git LFS"):
        source.prepare("aix-db")
    assert not destination.exists()
