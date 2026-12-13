"""Activity log export (Markdown / CSV / JSONL) for reports and deconfliction."""
from __future__ import annotations

import csv
import io
import json

from .db import DB
from .timeutil import fmt_ts

DEFAULT_LOG_KINDS = ["cmd", "agent", "agent_cmd", "agent_tool", "agent_prompt", "note"]


def _row(e: dict) -> dict:
    m = e.get("meta") or {}
    where = {
        "cmd": m.get("cwd", ""), "agent": m.get("cwd", ""), "agent_cmd": m.get("cwd", ""),
        "agent_tool": m.get("cwd", ""), "agent_prompt": m.get("cwd", ""),
    }.get(e["kind"], e.get("title", ""))
    actor = {"cmd": f"operator ({m.get('shell', e.get('app', ''))})",
             "agent": f"agent {e.get('app', '')} pid {m.get('pid', '')}",
             "agent_cmd": f"agent {m.get('agent', e.get('app', ''))} pid {m.get('agent_pid', '')}",
             "agent_tool": f"agent {e.get('app', '')} tool {m.get('tool', '')}",
             "agent_prompt": f"prompt to {e.get('app', '')}",
             "keys": f"operator keys ({e.get('app', '')})",
             "frame": f"screen ({e.get('app', '')})",
             "note": f"note ({m.get('by', 'operator')})"}.get(e["kind"], e["kind"])
    detail = ""
    if e["kind"] == "cmd":
        detail = f"exit {m.get('exit')}" + (f", {m['duration']:.1f}s" if m.get("duration") else "")
    elif e["kind"] == "agent":
        detail = m.get("event", "") + (f", ran {m['duration']}s" if m.get("duration") else "")
    elif e["kind"] == "agent_tool":
        detail = m.get("status", "") + (f", exit {m['exit']}" if m.get("exit") is not None else "") \
            + (f", {m['duration_ms'] / 1000:.1f}s" if m.get("duration_ms") else "")
    elif e["kind"] == "frame":
        detail = e.get("path", "")
    elif e["kind"] == "note" and m.get("tag"):
        detail = m["tag"]
    return {"id": e["id"], "time_local": fmt_ts(e["ts"]), "unix_ts": round(e["ts"], 3),
            "kind": e["kind"], "actor": actor, "where": where, "activity": e.get("text", ""),
            "detail": detail}


def activity_log(db: DB, since: float | None, until: float | None, kinds=None, fmt: str = "md",
                 limit: int = 100_000) -> str:
    rows = [_row(e) for e in db.search(None, kinds=kinds or DEFAULT_LOG_KINDS, since=since,
                                       until=until, limit=limit, order="asc")]
    if fmt == "jsonl":
        return "\n".join(json.dumps(r) for r in rows)
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(_row({"id": 0, "ts": 0, "kind": "note"}).keys()))
        w.writeheader(); w.writerows(rows)
        return buf.getvalue()
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", "<br>")
    lines = [f"# Activity log: {fmt_ts(since)} → {fmt_ts(until)}", "",
             f"{len(rows)} events · kinds: {', '.join(kinds or DEFAULT_LOG_KINDS)}", "",
             "| # | time | actor | where | activity | detail |", "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['time_local']} | {esc(r['actor'])} | {esc(r['where'])} | "
                     f"`{esc(r['activity'])}` | {esc(r['detail'])} |")
    return "\n".join(lines) + "\n"
