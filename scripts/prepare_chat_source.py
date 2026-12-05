"""Prepare the pinned bundled source for the ReadAny and Aix-DB chat integrations."""
import argparse
from pathlib import Path
import shutil
import stat
import tempfile
import tomllib
import zipfile

from agentbench.runtime.source.cache import source_archive
from agentbench.runtime.source.config import git_source_spec
from agentbench.runtime.source.inventory import extract_source

ROOT = Path(__file__).resolve().parents[1]
UNITS = {"readany": "83-readany", "aix-db": "87-aix-db"}
IMAGES = "website/public/images"
EMBEDDING = "models/models--shibing624--text2vec-base-chinese/"


def prepare(agent):
    unit = ROOT / "resources" / "agents" / UNITS[agent]
    source = tomllib.loads((unit / "agent.toml").read_text())["source"]
    spec = git_source_spec(source["repository"], source["revision"])
    destination = unit / "agent"
    if destination.is_symlink() or destination.exists():
        raise SystemExit(f"Existing source preserved at {destination}")
    archive = source_archive(spec, ROOT / "cache/sources", lambda: None, print)
    with tempfile.TemporaryDirectory(dir=unit) as directory:
        temporary = Path(directory)
        filtered = temporary / "chat.zip"
        with zipfile.ZipFile(archive) as original, zipfile.ZipFile(filtered, "w") as output:
            if agent == "readany":
                link = original.getinfo(IMAGES)
                if not stat.S_ISLNK(link.external_attr >> 16) or original.read(link) != b"../../assets":
                    raise ValueError("Unexpected ReadAny website image link")
            for entry in original.infolist():
                if agent == "readany" and entry.filename == IMAGES:
                    continue
                if agent == "aix-db" and entry.filename.startswith(EMBEDDING):
                    continue
                with original.open(entry) as src, output.open(entry, "w") as dst:
                    shutil.copyfileobj(src, dst)
        staged = temporary / "agent"
        extract_source(filtered, staged, lambda: None)
        if agent == "readany":
            shutil.copytree(staged / "assets", staged / IMAGES)
        staged.rename(destination)
    print(f"Prepared {agent} at {spec.revision} in {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent", choices=UNITS)
    prepare(parser.parse_args().agent)
