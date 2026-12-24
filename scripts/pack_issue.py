#!/usr/bin/env python3
"""Pack local issue packages into the folder that is uploaded to Hugging Face.

For every target ``<agent_id>#<number>`` this writes
``<output>/<agent_id>/<number>.zip`` from ``<experiments>/<agent_id>/<number>/``,
places the image archive the package names at its repository path under
``<output>``, and records the ZIP's SHA-256 in the issue's case.json.

It then rewrites ``<output>/index.jsonl``, one row per package ZIP found under
``<output>``, and copies the dataset card to ``<output>/README.md``. The card
tells the Hugging Face dataset viewer to show that index. Keep ``<output>`` a
mirror of the repository, so the index lists every published issue.

Run from the repository root:

    python scripts/pack_issue.py opencode#58775 opencode#59838
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentbench.experiment_setup.hugingface.bundle import MARKER, REQUIRED, file_sha256  # noqa: E402
from agentbench.experiment_setup.issues.case import parse_target, unit_directory  # noqa: E402
from agentbench.experiment_setup.issues.image import image_spec  # noqa: E402

# ABB regenerates unit/agent/ from unit/install/; caches and credentials never ship.
EXCLUDED_DIRECTORIES = {"__pycache__", ".git"}
EXCLUDED_NAMES = {MARKER, ".env"}
# A fixed timestamp keeps the ZIP, and therefore its digest, the same for the same files.
TIMESTAMP = (1980, 1, 1, 0, 0, 0)
INDEX = "index.jsonl"
CARD = Path(__file__).with_name("pack_issue_card.md")


def package_files(package):
    """Relative POSIX paths of the files that belong in the ZIP, sorted."""
    files = []
    for path in sorted(package.rglob("*")):
        relative = path.relative_to(package)
        parts = relative.parts
        if not path.is_file() or path.is_symlink():
            continue
        if parts[:2] == ("unit", "agent") or EXCLUDED_DIRECTORIES.intersection(parts):
            continue
        if path.name in EXCLUDED_NAMES or path.name.startswith(".env.") or path.suffix == ".pyc":
            continue
        files.append(relative.as_posix())
    return files


def write_zip(package, target):
    files = package_files(package)
    missing = [name for name in REQUIRED if name not in files]
    if missing:
        raise ValueError(f"{package}: missing " + ", ".join(missing))
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in files:
            info = zipfile.ZipInfo(name, date_time=TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, (package / name).read_bytes())
    return files


def place_image(bundle, experiments, output):
    """Put the package's image archive at its repository path under ``output``."""
    tag, archive, digest = image_spec(bundle)
    source = experiments / "images" / Path(archive).name
    if not source.is_file():
        raise FileNotFoundError(f"Image archive for {tag} is missing: {source}")
    target = output / archive
    if target.is_file() and file_sha256(target) == digest:
        return target
    if file_sha256(source) != digest:
        raise ValueError(f"{source} does not match image.archive_sha256 in bundle.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    try:
        os.link(source, target)  # same volume: no second copy of a large archive
    except OSError:
        shutil.copyfile(source, target)
    return target


def record_digest(case_path, digest):
    """Store the ZIP digest in case.json, next to the download address."""
    case = json.loads(case_path.read_text(encoding="utf-8-sig"))
    case["sha256"] = digest
    case_path.write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pack(target, *, registry, experiments, output, write=print):
    agent_id, number = parse_target(target)
    case_path = unit_directory(registry, agent_id) / "issues" / number / "case.json"
    if not case_path.is_file():
        raise FileNotFoundError(f"No case.json for {target}: {case_path}")
    package = experiments / agent_id / number
    if not package.is_dir():
        raise FileNotFoundError(f"No local package for {target}: {package}")
    bundle = json.loads((package / "bundle.json").read_text(encoding="utf-8"))
    archive = output / agent_id / f"{number}.zip"
    files = write_zip(package, archive)
    digest = file_sha256(archive)
    image = place_image(bundle, experiments, output)
    record_digest(case_path, digest)
    write(f"{target}: {archive.relative_to(output).as_posix()}  {len(files)} files  "
          f"{archive.stat().st_size} bytes  sha256 {digest}")
    write(f"{target}: image {image.relative_to(output).as_posix()}  {image.stat().st_size} bytes")
    return archive, digest


def index_rows(output, registry):
    """One row per package ZIP under ``output``, ordered by Agent ID then issue number."""
    rows = []
    for archive in output.glob("*/*.zip"):
        agent_id, number = archive.parent.name, archive.stem
        if not number.isdecimal():
            continue
        with zipfile.ZipFile(archive) as packed:
            bundle = json.loads(packed.read("bundle.json"))
        tag, image, _ = image_spec(bundle)
        try:
            case = json.loads((unit_directory(registry, agent_id) / "issues" / number / "case.json")
                              .read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            case = {}  # published from another checkout; the package columns are still exact
        rows.append({
            "agent": agent_id,
            "issue": int(number),
            "title": case.get("title"),
            "issue_url": case.get("issue_url") or bundle.get("issue"),
            "type": case.get("type"),
            "reproduced_with_model": case.get("model"),
            "command": f"agentbench issues {agent_id}#{number} --run",
            "package": f"{agent_id}/{number}.zip",
            "package_sha256": file_sha256(archive),
            "image": image,
            "image_tag": tag,
        })
    return sorted(rows, key=lambda row: (row["agent"], row["issue"]))


def write_index(output, registry):
    rows = index_rows(output, registry)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    (output / INDEX).write_text(text, encoding="utf-8", newline="\n")
    if CARD.is_file():
        shutil.copyfile(CARD, output / "README.md")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("issues", nargs="+", metavar="AGENT#NUMBER")
    parser.add_argument("--registry", type=Path, default=ROOT / "resources" / "registry.toml")
    parser.add_argument("--experiments-dir", type=Path, default=ROOT / "experiments")
    parser.add_argument("--output", type=Path, help="Upload folder; defaults to <experiments-dir>/hub")
    args = parser.parse_args(argv)
    experiments = args.experiments_dir.resolve()
    output = (args.output or experiments / "hub").resolve()
    try:
        for target in args.issues:
            pack(target, registry=args.registry, experiments=experiments, output=output)
        rows = write_index(output, args.registry)
    except (OSError, ValueError) as exc:
        print(f"Packing failed: {exc}")
        return 1
    print(f"{INDEX}: {len(rows)} issues: " + ", ".join(f"{row['agent']}#{row['issue']}" for row in rows))
    print(f"Upload folder: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
