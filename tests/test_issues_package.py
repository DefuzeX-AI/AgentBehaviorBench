"""Issue packages: pinned download, digest check, safe unpacking, the local copy rules and packing."""
import hashlib
import json
import zipfile

import pytest

from agentbench.experiment_setup.hugingface import bundle
from scripts import pack_issue

COMMIT = "a" * 40
URL = f"https://huggingface.co/datasets/owner/repo/resolve/{COMMIT}/demo/7.zip"
FILES = {"bundle.json": "{}", "resources/registry.toml": "x", "unit/agent.toml": "y", "unit/config/issue.json": "{}"}


def make_zip(path, files=FILES):
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path.read_bytes()


def digest_of(data):
    return hashlib.sha256(data).hexdigest()


def fetcher(data, calls):
    def fetch(url, stream):
        calls.append(url)
        stream.write(data)
    return fetch


@pytest.mark.parametrize("url", [
    "https://huggingface.co/datasets/owner/repo/resolve/main/demo/7.zip",
    f"http://huggingface.co/datasets/owner/repo/resolve/{COMMIT}/demo/7.zip",
    f"https://example.com/datasets/owner/repo/resolve/{COMMIT}/demo/7.zip",
    f"{URL}?download=true",
    None,
])
def test_source_must_be_pinned_to_a_full_commit(url):
    with pytest.raises(ValueError, match="pinned to a full commit"):
        bundle.check_source(url, "0" * 64)


def test_source_needs_a_lowercase_digest():
    with pytest.raises(ValueError, match="SHA-256"):
        bundle.check_source(URL, "ABC")


def test_sibling_url_keeps_repository_and_commit():
    assert bundle.sibling_url(URL, "images/demo.tar") == (
        f"https://huggingface.co/datasets/owner/repo/resolve/{COMMIT}/images/demo.tar")
    with pytest.raises(ValueError):
        bundle.sibling_url(URL, "../outside.tar")


def test_verified_download_is_cached_and_not_fetched_again(tmp_path):
    data = make_zip(tmp_path / "source.zip")
    calls = []
    first = bundle.cached_zip(URL, digest_of(data), tmp_path / "cache", fetch=fetcher(data, calls))
    second = bundle.cached_zip(URL, digest_of(data), tmp_path / "cache", fetch=fetcher(data, calls))
    assert first == second == tmp_path / "cache" / (digest_of(data) + ".zip")
    assert first.read_bytes() == data and calls == [URL]


def test_download_with_another_digest_is_rejected_and_not_kept(tmp_path):
    data = make_zip(tmp_path / "source.zip")
    with pytest.raises(ValueError, match="SHA-256 verification"):
        bundle.cached_zip(URL, "0" * 64, tmp_path / "cache", fetch=fetcher(data, []))
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize("name", ["../evil.txt", "unit/../../evil.txt", "unit/a:b", "unit/trailing."])
def test_unpack_refuses_unsafe_member_paths(tmp_path, name):
    make_zip(tmp_path / "bad.zip", {**FILES, name: "x"})
    with pytest.raises(ValueError, match="Invalid archive path"):
        bundle.unpack(tmp_path / "bad.zip", tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_unpack_names_the_missing_required_files(tmp_path):
    make_zip(tmp_path / "partial.zip", {"unit/agent.toml": "y"})
    with pytest.raises(ValueError, match="bundle.json, resources/registry.toml"):
        bundle.unpack(tmp_path / "partial.zip", tmp_path / "out")


def test_absent_package_is_downloaded_unpacked_and_marked(tmp_path):
    data = make_zip(tmp_path / "source.zip")
    calls, said = [], []
    directory = bundle.local_package(tmp_path / "exp/demo/7", URL, digest_of(data), tmp_path / "exp/cache",
                                     fetch=fetcher(data, calls), write=said.append)
    assert (directory / "unit/agent.toml").read_text() == "y"
    assert (directory / bundle.MARKER).read_text().strip() == digest_of(data)
    assert calls == [URL]
    # No unpacking leftovers beside the package.
    assert sorted(path.name for path in (tmp_path / "exp/demo").iterdir()) == ["7"]


def test_marked_package_with_the_same_digest_is_reused_without_download(tmp_path):
    data = make_zip(tmp_path / "source.zip")
    target = tmp_path / "exp/demo/7"
    bundle.local_package(target, URL, digest_of(data), tmp_path / "exp/cache", fetch=fetcher(data, []),
                         write=lambda text: None)
    (target / "note.txt").write_text("kept")
    calls, said = [], []
    assert bundle.local_package(target, URL, digest_of(data), tmp_path / "exp/cache",
                                fetch=fetcher(data, calls), write=said.append) == target
    assert calls == [] and (target / "note.txt").read_text() == "kept"
    assert "verified package" in said[0]


def test_unmarked_directory_is_used_as_a_local_package(tmp_path):
    target = tmp_path / "exp/demo/7"
    target.mkdir(parents=True)
    said, calls = [], []
    assert bundle.local_package(target, URL, "0" * 64, tmp_path / "cache", fetch=fetcher(b"", calls),
                                write=said.append) == target
    assert calls == [] and "not verified" in said[0]


def test_package_marked_with_another_digest_is_refused_and_left_alone(tmp_path):
    target = tmp_path / "exp/demo/7"
    target.mkdir(parents=True)
    (target / bundle.MARKER).write_text("1" * 64)
    with pytest.raises(ValueError, match="Delete that directory"):
        bundle.local_package(target, URL, "2" * 64, tmp_path / "cache", fetch=fetcher(b"", []))
    assert (target / bundle.MARKER).read_text() == "1" * 64


def test_absent_package_without_an_address_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="no huggingface_url"):
        bundle.local_package(tmp_path / "exp/demo/7", None, None, tmp_path / "cache")


# -- packing ---------------------------------------------------------------

def workspace(tmp_path):
    """A registry with one unit and case.json, plus its local package and image archive."""
    unit = tmp_path / "resources/agents/01-demo"
    (unit / "issues/7").mkdir(parents=True)
    (tmp_path / "resources/registry.toml").write_text(
        'schema_version = "defuzex-bench.registry.v1"\n[[agents]]\nagent_id = "demo"\n'
        'path = "resources/agents/01-demo"\nframework = "acp"\n', encoding="utf-8")
    case = unit / "issues/7/case.json"
    case.write_text(json.dumps({"type": "rebuild", "scenario": ["hi"], "huggingface_url": None}), encoding="utf-8")
    experiments = tmp_path / "experiments"
    image = experiments / "images/demo-1.tar"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image-bytes")
    package = experiments / "demo/7"
    for name, text in FILES.items():
        (package / name).parent.mkdir(parents=True, exist_ok=True)
        (package / name).write_text(text, encoding="utf-8")
    (package / "bundle.json").write_text(json.dumps({"agent_id": "demo-7", "image": {
        "tag": "abb-issue/demo:1", "archive": "images/demo-1.tar",
        "archive_sha256": digest_of(b"image-bytes")}}), encoding="utf-8")
    return case, experiments, package


def test_pack_writes_zip_places_image_and_records_digest(tmp_path):
    case, experiments, package = workspace(tmp_path)
    # Generated or private files that must not ship.
    (package / "unit/agent").mkdir()
    (package / "unit/agent/big.bin").write_text("generated")
    (package / bundle.MARKER).write_text("0" * 64)
    (package / "unit/.env").write_text("SECRET=1")
    output = experiments / "hub"
    archive, digest = pack_issue.pack("demo#7", registry=tmp_path / "resources/registry.toml",
                                      experiments=experiments, output=output, write=lambda text: None)
    assert archive == output / "demo/7.zip" and digest == bundle.file_sha256(archive)
    with zipfile.ZipFile(archive) as packed:
        assert sorted(packed.namelist()) == sorted(FILES)
    assert (output / "images/demo-1.tar").read_bytes() == b"image-bytes"
    saved = json.loads(case.read_text(encoding="utf-8"))
    assert saved["sha256"] == digest and saved["scenario"] == ["hi"]
    # The packed ZIP is exactly what the downloader accepts.
    bundle.unpack(archive, tmp_path / "roundtrip")
    assert (tmp_path / "roundtrip/unit/config/issue.json").is_file()


def test_packing_the_same_files_twice_gives_the_same_digest(tmp_path):
    _, experiments, _ = workspace(tmp_path)
    arguments = dict(registry=tmp_path / "resources/registry.toml", experiments=experiments,
                     write=lambda text: None)
    _, first = pack_issue.pack("demo#7", output=tmp_path / "one", **arguments)
    _, second = pack_issue.pack("demo#7", output=tmp_path / "two", **arguments)
    assert first == second


def test_pack_refuses_an_image_archive_that_differs_from_the_bundle(tmp_path):
    _, experiments, _ = workspace(tmp_path)
    (experiments / "images/demo-1.tar").write_bytes(b"other-bytes")
    with pytest.raises(ValueError, match="archive_sha256"):
        pack_issue.pack("demo#7", registry=tmp_path / "resources/registry.toml", experiments=experiments,
                        output=tmp_path / "hub", write=lambda text: None)


def test_index_lists_every_packed_issue_by_agent_then_number(tmp_path):
    case, experiments, package = workspace(tmp_path)
    registry_path = tmp_path / "resources/registry.toml"
    output = experiments / "hub"
    # A second issue of the same Agent with a smaller number, packed later.
    other_case = case.parent.parent / "3/case.json"
    other_case.parent.mkdir()
    other_case.write_text(json.dumps({"title": "Third", "issue_url": "https://example.test/3", "type": "rebuild",
                                      "model": "model-a", "scenario": ["hi"]}), encoding="utf-8")
    other = experiments / "demo/3"
    for name in FILES:
        (other / name).parent.mkdir(parents=True, exist_ok=True)
        (other / name).write_bytes((package / name).read_bytes())
    for target in ("demo#7", "demo#3"):
        pack_issue.pack(target, registry=registry_path, experiments=experiments, output=output,
                        write=lambda text: None)
    rows = pack_issue.write_index(output, registry_path)
    assert [(row["agent"], row["issue"]) for row in rows] == [("demo", 3), ("demo", 7)]
    saved = [json.loads(line) for line in (output / "index.jsonl").read_text(encoding="utf-8").splitlines()]
    assert saved == rows
    third = saved[0]
    assert third["title"] == "Third" and third["reproduced_with_model"] == "model-a"
    assert third["command"] == "agentbench issues demo#3 --run"
    assert third["package"] == "demo/3.zip"
    assert third["package_sha256"] == bundle.file_sha256(output / "demo/3.zip")
    assert (third["image"], third["image_tag"]) == ("images/demo-1.tar", "abb-issue/demo:1")
    # The dataset card that points the viewer at the index ships with it.
    card = (output / "README.md").read_text(encoding="utf-8")
    assert "path: index.jsonl" in card and card.startswith("---\n")


def test_index_keeps_a_package_whose_case_is_not_in_this_checkout(tmp_path):
    case, experiments, _ = workspace(tmp_path)
    registry_path = tmp_path / "resources/registry.toml"
    output = experiments / "hub"
    pack_issue.pack("demo#7", registry=registry_path, experiments=experiments, output=output,
                    write=lambda text: None)
    case.unlink()
    (row,) = pack_issue.index_rows(output, registry_path)
    assert (row["agent"], row["issue"], row["title"]) == ("demo", 7, None)
    assert row["package_sha256"] == bundle.file_sha256(output / "demo/7.zip")
