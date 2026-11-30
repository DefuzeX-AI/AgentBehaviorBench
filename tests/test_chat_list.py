import argparse

from agentbench.cli.features import chat


REGISTRY = '''schema_version = "defuzex-bench.registry.v1"

[[agents]]
agent_id = "deer-flow"
path = "resources/agents/01-deer-flow"
enabled = true
status = "ready"
framework = "langgraph"
source = "https://github.com/bytedance/deer-flow"

[[agents]]
agent_id = "hidden-agent"
path = "resources/agents/02-hidden-agent"
enabled = false
status = "ready"
framework = "acp"
source = "https://github.com/example/hidden-agent"

[[agents]]
agent_id = "local-only"
path = "resources/agents/03-local-only"
enabled = true
status = "adapting"
framework = "acp"
'''


def parse(argv):
    parser = argparse.ArgumentParser()
    chat.configure_parser(parser)
    return parser.parse_args(argv)


def registry(tmp_path):
    path = tmp_path / "resources" / "registry.toml"
    path.parent.mkdir()
    path.write_text(REGISTRY, encoding="utf-8")
    return path


def test_list_needs_no_agent_and_prints_enabled_ids_with_sources(tmp_path, capsys):
    args = parse(["--list", "--registry", str(registry(tmp_path))])
    assert args.agent is None
    assert chat.execute(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["Agent", "ID", "Source"]
    assert lines[2].split() == ["deer-flow", "https://github.com/bytedance/deer-flow"]
    assert lines[3].split() == ["local-only", "-"]
    assert len(lines) == 4  # disabled Agents are not listed


def test_list_columns_are_aligned(tmp_path, capsys):
    chat.execute(parse(["--list", "--registry", str(registry(tmp_path))]))
    lines = capsys.readouterr().out.splitlines()
    column = lines[2].index("https://")
    assert lines[0].index("Source") == column
    assert lines[3].index("-", len("local-only")) == column


def test_chat_without_an_agent_points_to_list(tmp_path, capsys):
    assert chat.execute(parse(["--registry", str(registry(tmp_path))])) == 1
    assert "agentbench chat --list" in capsys.readouterr().out
