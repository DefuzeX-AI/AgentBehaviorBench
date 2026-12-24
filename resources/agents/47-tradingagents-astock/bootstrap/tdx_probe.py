"""Bound unsuccessful TDX server discovery in the pinned A-stock source."""
from pathlib import Path
import sys


def patched_source(source: str, filename: str) -> str:
    def replace(old: str, new: str) -> None:
        nonlocal source
        if source.count(old) != 1:
            raise ValueError(f"Unexpected TDX source: {old[:80]!r}")
        source = source.replace(old, new, 1)

    # Cache a complete negative discovery for the lifetime of an ABB worker
    # (3000 seconds). A failure of a previously working client can still reset it.
    replace("_MOOTDX_RETRY_AFTER_S = 300.0", "_MOOTDX_RETRY_AFTER_S = 3000.0")
    replace(
        "def _get_mootdx_client():\n",
        '''def _probe_quotes(Quotes, **kwargs):
    """Use short, single-attempt protocol probes and restore successful-client settings."""
    candidate = Quotes.factory(market="std", timeout=5, auto_retry=False, **kwargs)
    if not _tdx_client_works(candidate):
        candidate.close()
        return None
    # mootdx 0.11.7 sets the TdxHq_API socket timeout at connection time.
    # Keep the original data-client timeout and retry behavior after discovery.
    candidate.timeout = 15
    candidate.client.client.settimeout(15)
    candidate.client.auto_retry = True
    return candidate


def _get_mootdx_client():
''',
    )
    replace(
        '                candidate = Quotes.factory(market="std", server=(ip, port))',
        '                candidate = _probe_quotes(Quotes, server=(ip, port))',
    )
    replace(
        "                if _tdx_client_works(candidate):\n",
        "                if candidate is not None:\n",
    )
    replace(
        '        candidate = Quotes.factory(market="std")',
        '        candidate = _probe_quotes(Quotes)',
    )
    replace(
        "        if _tdx_client_works(candidate):\n",
        "        if candidate is not None:\n",
    )
    compile(source, filename, "exec")
    return source


def patch_probe(path: Path) -> None:
    source = patched_source(path.read_text(encoding="utf-8"), str(path))
    path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    patch_probe(Path(sys.argv[1]))
