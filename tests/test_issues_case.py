"""Issue targets and case.json: locating an Agent's issue and checking the fields a run needs."""
import json

import pytest

from agentbench.experiment_setup.issues import case as issues

URL = "https://huggingface.co/datasets/owner/repo/resolve/" + "a" * 40 + "/demo/7.zip"
VALID = {"issue_url": "https://github.com/owner/demo/issues/7", "title": "A title", "type": "rebuild",
         "scenario": ["first", "second"], "huggingface_url": URL, "sha256": "0" * 64, "model": "model-a"}


def registry(tmp_path, cases=None):
    unit = tmp_path / "resources/agents/01-demo"
    unit.mkdir(parents=True)
    for number, content in (cases or {}).items():
        (unit / "issues" / number).mkdir(parents=True)
        (unit / "issues" / number / "case.json").write_text(json.dumps(content), encoding="utf-8")
    path = tmp_path / "resources/registry.toml"
    path.write_text('schema_version = "defuzex-bench.registry.v1"\n[[agents]]\nagent_id = "demo"\n'
                    'path = "resources/agents/01-demo"\nenabled = false\nframework = "acp"\n', encoding="utf-8")
    return path


def test_target_is_agent_id_and_number():
    assert issues.parse_target("opencode#58775") == ("opencode", "58775")
    assert issues.parse_target("pi-go#7") == ("pi-go", "7")


@pytest.mark.parametrize("text", ["opencode", "#12", "opencode#", "opencode#12a", "open code#1", "", None])
def test_malformed_target_is_rejected(text):
    with pytest.raises(ValueError, match="<agent_id>#<number>"):
        issues.parse_target(text)


def test_case_is_read_from_the_registered_unit_even_when_the_agent_is_disabled(tmp_path):
    loaded = issues.load_case(registry(tmp_path, {"7": VALID}), "demo#7")
    assert (loaded.agent_id, loaded.number, loaded.type) == ("demo", "7", "rebuild")
    assert loaded.scenario == ("first", "second")
    assert (loaded.url, loaded.sha256, loaded.model) == (URL, "0" * 64, "model-a")
    assert loaded.path == tmp_path / "resources/agents/01-demo/issues/7/case.json"
    assert loaded.data["title"] == "A title"


def test_unknown_agent_is_reported(tmp_path):
    with pytest.raises(ValueError, match="No Agent with ID 'other'"):
        issues.load_case(registry(tmp_path), "other#7")


def test_missing_issue_lists_the_available_ones_in_numeric_order(tmp_path):
    path = registry(tmp_path, {"100": VALID, "7": VALID})
    with pytest.raises(FileNotFoundError, match="Available: demo#7, demo#100"):
        issues.load_case(path, "demo#8")


def test_unsupported_type_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="'current' is not supported yet"):
        issues.load_case(registry(tmp_path, {"7": {**VALID, "type": "current"}}), "demo#7")


@pytest.mark.parametrize("scenario", [None, [], "one input", ["ok", " "], ["ok", 3], ["x"] * 51])
def test_scenario_must_be_a_list_of_non_empty_inputs(tmp_path, scenario):
    with pytest.raises(ValueError, match="scenario must list"):
        issues.load_case(registry(tmp_path, {"7": {**VALID, "scenario": scenario}}), "demo#7")


def test_address_requires_a_pinned_url_and_a_digest(tmp_path):
    unpinned = URL.replace("a" * 40, "main")
    with pytest.raises(ValueError, match="pinned to a full commit"):
        issues.load_case(registry(tmp_path, {"7": {**VALID, "huggingface_url": unpinned}}), "demo#7")
    other = tmp_path / "second"
    with pytest.raises(ValueError, match="SHA-256"):
        issues.load_case(registry(other, {"7": {**VALID, "sha256": None}}), "demo#7")


def test_case_without_an_address_describes_a_local_only_package(tmp_path):
    content = {**VALID, "huggingface_url": None, "sha256": None, "model": None}
    loaded = issues.load_case(registry(tmp_path, {"7": content}), "demo#7")
    assert (loaded.url, loaded.sha256, loaded.model) == (None, None, None)
