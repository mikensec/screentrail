from __future__ import annotations

import re
import time
from datetime import datetime

_REL = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr|d|day|w|wk)s?$", re.I)
_MULT = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400, "day": 86400,
         "w": 604800, "wk": 604800}


def parse_time(value: str | float | int | None) -> float | None:
    """Accepts unix seconds, relative ('15m', '2h', '3d' = that long ago), 'now', 'today',
    'yesterday', or ISO-8601 ('2026-12-13', '2026-12-13 14:30', '2026-12-13T14:30:00')."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    v = value.strip()
    if v.lower() == "now":
        return time.time()
    if v.lower() in ("today", "yesterday"):
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return midnight - (86400 if v.lower() == "yesterday" else 0)
    m = _REL.match(v)
    if m:
        return time.time() - float(m.group(1)) * _MULT[m.group(2).lower()]
    try:
        return float(v)
    except ValueError:
        pass
    return datetime.fromisoformat(v).timestamp()


def fmt_ts(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"
