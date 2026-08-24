"""Clock lookup shaped like an HTTP JSON API. Shared by both variants.

Second tool, different data shape. The SQL path returns tabular rows; this
returns a JSON object. Point of adding it: watch where that object lands.

  - DAG variant  -> a `clock` channel holding a real dict. msgpack keeps it a
    map. Ints stay ints, bools stay bools, null stays None.
  - Agent variant -> `ToolMessage.content`. LangChain `json.dumps` a non-str
    tool return, so the checkpoint stores the *text* of the JSON, not the JSON.

Payload mirrors `worldtimeapi.org/api/timezone/<zone>` field for field. Flat,
because that API is flat — nesting changes nothing, msgpack recurses. Built from
the system clock instead of fetched, so the scenario keeps its no-network,
no-key promise.

Swapping in the real call:

    import httpx
    def now(zone: str = "America/Los_Angeles") -> dict:
        return httpx.get(f"https://worldtimeapi.org/api/timezone/{zone}").json()

Needs `httpx`. Left out of the default path — every snippet here runs offline.
Nothing downstream changes; the checkpointer sees the same dict either way.

Two honest gaps vs the real endpoint: `client_ip` is omitted (no request was
made), and `dst_from`/`dst_until` stay None (zoneinfo does not hand out
transition boundaries cheaply).

Zone is a fixed IANA name, not the host's local zone. `datetime.now().astimezone()`
hands back a bare fixed offset — no zone name, `dst()` always None — which would
put a wrong `dst: false` next to a `PDT` abbreviation. A named zone also keeps
the captured output the same shape on every machine.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_ZONE = "America/Los_Angeles"


def now(zone: str = DEFAULT_ZONE) -> dict:
    """Current time as the API would report it.

    Wall clock, so the value moves every run. That is fine here — checkpoint
    ids and timestamps already move, and the point is the shape, not the value.
    """
    stamp = datetime.now(ZoneInfo(zone))
    offset = stamp.utcoffset() or timedelta(0)
    total = int(offset.total_seconds())
    sign = "-" if total < 0 else "+"
    hours, minutes = divmod(abs(total) // 60, 60)

    return {
        "abbreviation": stamp.tzname(),
        "datetime": stamp.isoformat(),
        "day_of_week": stamp.isoweekday() % 7,
        "day_of_year": stamp.timetuple().tm_yday,
        "dst": bool(stamp.dst()),
        "dst_from": None,
        "dst_offset": int((stamp.dst() or timedelta(0)).total_seconds()),
        "dst_until": None,
        "raw_offset": total - int((stamp.dst() or timedelta(0)).total_seconds()),
        "timezone": zone,
        "unixtime": int(stamp.timestamp()),
        "utc_datetime": stamp.astimezone(UTC).isoformat(),
        "utc_offset": f"{sign}{hours:02d}:{minutes:02d}",
        "week_number": int(stamp.strftime("%V")),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(now(), indent=2))
