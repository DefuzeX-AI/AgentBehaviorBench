"""Read recorded evidence without pairing operations or deciding ATIF completeness."""
from dataclasses import asdict

from ..atif.contracts import EvidenceRef, stable_id

NETWORK, TRACE, ACP = "network", "trace", "acp"


class BufferedRecord(dict):
    """An owned append-only record. Keep the digest outside the JSON fields."""

    __slots__ = ("_digest",)

    def digest(self):
        if not hasattr(self, "_digest"):
            self._digest = stable_id(self["raw"])
        return self._digest


def _data(record):
    value = (record or {}).get('raw', {}).get('data') if record else None
    return value if isinstance(value, dict) else {}


def _event(record):
    return (record or {}).get('raw', {}).get('event') if record else None


def references(records):
    return [asdict(EvidenceRef(r["file"], r["line"],
                               r.digest() if isinstance(r, BufferedRecord) else stable_id(r["raw"])))
            for r in records]
