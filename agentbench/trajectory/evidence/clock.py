"""Timeline clocks shared by the network and ACP readers."""
from datetime import datetime, timedelta, timezone

# The interceptor sees a request about this long after the Agent starts the
# span of the same call (median of recorded pairs).
NETWORK_LEAD = timedelta(milliseconds=140)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def clock(timestamp, lead=timedelta(0)):
    """A recorded ISO timestamp as a timeline position, or None when it is not one."""
    if not isinstance(timestamp, str):
        return None
    try:
        moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    moment -= lead
    elapsed = moment - _EPOCH
    micros = (elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
    return {"start_time": moment.isoformat(), "unix_nano": micros * 1000}


def started(record):
    """Timeline position of a record: its exported span, else its own clock."""
    spans = [ref for ref in record.get("agent_otel", []) if ref.get("start_time") and ref.get("unix_nano")]
    if len(spans) == 1:
        return {**spans[0], "unix_nano": int(spans[0]["unix_nano"])}
    return record.get("clock")
