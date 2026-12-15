"""Read recorded evidence without pairing operations or deciding ATIF completeness."""
from dataclasses import asdict

from ..atif.contracts import EvidenceRef, stable_id

NETWORK, TRACE, ACP = "network", "trace", "acp"


def _data(record):
    value = (record or {}).get('raw', {}).get('data') if record else None
    return value if isinstance(value, dict) else {}


def _event(record):
    return (record or {}).get('raw', {}).get('event') if record else None


def references(records):
    return [asdict(EvidenceRef(r["file"], r["line"], stable_id(r["raw"]))) for r in records]
