"""Provision the MedRAX read-only runtime cache from pinned upstream releases."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen


REPOS = {
    "StanfordAIMI/XraySigLIP__vit-l-16-siglip-384__webli": "f0edbf5d90dba44edb7f4f96d8663537cb0749bf",
    "IAMJB/chexpert-mimic-cxr-findings-baseline": "5bed2b551d7cadfe08f0757d29cc054dc1adb60d",
    "IAMJB/chexpert-mimic-cxr-impression-baseline": "dd9e8a79659426980e8197657c81d2b9d443ddd0",
    "StanfordAIMI/CheXagent-2-3b": "8f19b53a2eceda4c33b0acec6c81fbc293ad80d0",
}
XRV = {
    "nih-pc-chex-mimic_ch-google-openi-kaggle-densenet121-d121-tw-lr001-rot45-tr15-sc15-seed0-best.pt":
        "56524913dd16a906422e8d8b66a7a5c46be1d82eb7ac012d8103776f1aa68899",
    "pspnet_chestxray_best_model_4.pth": "019b167eac6b729fc1bb92bbbc185fc1730aaa65819f4e3fe718186cadc044fc",
}

SHARDS = {
    "XraySigLIP__vit-l-16-siglip-384__webli/model.safetensors":
        "cba8c0276015ab03dc0cf9689accbfd3d2eb453c6b316b41038e51dfc736b9c4",
    "chexpert-mimic-cxr-findings-baseline/model.safetensors":
        "99aac033cad7e158ad63bb4bcfc5736f7bc7c38eb65019c0781d6c6d4d7d1864",
    "chexpert-mimic-cxr-impression-baseline/model.safetensors":
        "75f68f7f4cc05d61d8fb68dff8c944c6ba89e6c35da8531963eebdd52c68407e",
    "CheXagent-2-3b/model-00001-of-00003.safetensors":
        "6af4eaa84402783b9bb8cd0ae6561c3f2779ea90f3ba21457d3e8e88ad70423b",
    "CheXagent-2-3b/model-00002-of-00003.safetensors":
        "44da1f0bb553286d694cd99936fc584e68277828aefc8bc454bd60abff3fcd55",
    "CheXagent-2-3b/model-00003-of-00003.safetensors":
        "96a409ffdd2e46b87d138871613e0b92430be8a77e1f75f756d58a9766526e4c",
}


def verify(path, expected):
    h = sha256()
    with path.open("rb") as f:
        while block := f.read(4 * 1024 * 1024):
            h.update(block)
    if h.hexdigest() != expected:
        raise ValueError(f"Checksum mismatch: {path.name}")


def prepare(root, verify_only=False, from_local=False):
    files = json.loads(Path(__file__).with_name("weights.lock.json").read_text(encoding="utf8"))
    if not verify_only:
        (root / ".ready").unlink(missing_ok=True)
    for filename, expected in XRV.items():
        path = root / "xrv" / filename
        if not (verify_only or from_local) and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            url = "https://github.com/mlmed/torchxrayvision/releases/download/v1/" + filename
            with tempfile.TemporaryDirectory(dir=path.parent) as temp:
                tmp = Path(temp) / filename
                with urlopen(url, timeout=120) as r, tmp.open("wb") as f:
                    while block := r.read(1024 * 1024):
                        f.write(block)
                verify(tmp, expected)
                tmp.replace(path)
        verify(path, expected)
    for repo, rev in REPOS.items():
        # Use the standard Hub snapshot layout, including on Windows without symlinks.
        local = root / repo.split("/")[-1]
        folder = root / ("models--" + repo.replace("/", "--"))
        snap = folder / "snapshots" / rev
        if not (verify_only or from_local):
            subprocess.run(["hf", "download", repo, "--revision", rev, "--local-dir", str(local),
                            "--exclude", "README.md", "--exclude", ".gitattributes", "--max-workers", "3"],
                           check=True, env={**os.environ, "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                                            "HF_HUB_DISABLE_XET": "1", "HF_HUB_DOWNLOAD_TIMEOUT": "120"})
        if not verify_only:
            snap.mkdir(parents=True, exist_ok=True)
        for name, expected in {**SHARDS, **files}.items():
            prefix, filename = name.split("/")
            if prefix == local.name:
                if not verify_only and not (snap / filename).exists():
                    os.link(local / filename, snap / filename)
                verify(snap / filename, expected)
        ref = folder / "refs/main"
        if not verify_only:
            ref.parent.mkdir(exist_ok=True)
            ref.write_text(rev, encoding="ascii")
        if ref.read_text(encoding="ascii") != rev:
            raise ValueError(f"Unexpected revision for {repo}")
        print("Verified", repo, rev, flush=True)
    if not verify_only:
        (root / ".ready").write_text("medrax-v1\n", encoding="ascii")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true")
    mode.add_argument("--from-local", action="store_true")
    parser.add_argument("--cache", type=Path, default=Path("cache/model-weights/medrax"))
    args = parser.parse_args()
    prepare(args.cache.resolve(), args.verify_only, args.from_local)
