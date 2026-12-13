"""MCP server (stdio) exposing the recorded activity to an AI agent."""
from __future__ import annotations

from typing import Literal

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import Image, MCPServer as _Server
except ImportError:  # 1.x
    from mcp.server.fastmcp import FastMCP as _Server, Image

from .config import load_config
from .db import DB, KINDS
from .timeutil import fmt_ts, parse_time

cfg = load_config()
db = DB(cfg.db_path)

mcp = _Server(
    "screentrail",
    instructions=(
        "Search and review what happened on this computer: screenshots (with OCR text when "
        "enabled), typed text, shell commands, AI agent processes and operator notes. "
        "Times accept relative "
        "values like '30m', '2h', '1d', or ISO dates. Use get_frame to look at a screenshot."
    ),
)

Kind = Literal["frame", "keys", "cmd", "agent", "agent_cmd", "agent_tool", "agent_prompt", "note"]


def _fmt(e: dict, max_text: int = 500) -> dict:
    out = {"id": e["id"], "time": fmt_ts(e["ts"]), "kind": e["kind"]}
    if e.get("app"):
        out["app"] = e["app"]
    if e.get("title"):
        out["title" if e["kind"] in ("frame", "keys") else "cwd"] = e["title"]
    text = e.get("snippet") or e.get("text") or ""
    if text:
        out["text"] = text[:max_text] + ("…" if len(text) > max_text else "")
    meta = {k: v for k, v in (e.get("meta") or {}).items() if k not in ("cwd", "w", "h")}
    if meta:
        out["meta"] = meta
    return out


@mcp.tool()
def search(query: str = "", kinds: list[Kind] | None = None, since: str = "", until: str = "",
           app: str = "", limit: int = 30) -> list[dict]:
    """Full-text search over recorded activity, newest first.

    query: words to find (prefix match, all must appear); empty returns everything.
    kinds: filter to some of frame (screenshots/OCR), keys (typed text), cmd (shell commands),
           agent (agent start/stop), agent_cmd (processes agents spawned), agent_tool (agent
           tool calls with status/output, from hooks), agent_prompt (prompts given to agents),
           note (operator/agent notes).
    since/until: '15m', '2h', '3d', 'today', or ISO time. app: substring of app or window title.
    """
    rows = db.search(query or None, kinds=kinds, since=parse_time(since), until=parse_time(until),
                     app=app or None, limit=min(limit, 200))
    return [_fmt(r) for r in rows]


@mcp.tool()
def timeline(since: str = "15m", until: str = "", kinds: list[Kind] | None = None,
             limit: int = 100) -> list[dict]:
    """Chronological activity (oldest first) in a time window. Good for 'what was I doing'."""
    rows = db.search(None, kinds=kinds, since=parse_time(since), until=parse_time(until),
                     limit=min(limit, 500), order="asc")
    return [_fmt(r, 300) for r in rows]


@mcp.tool()
def shell_history(query: str = "", since: str = "1d", failed_only: bool = False,
                  limit: int = 50) -> list[dict]:
    """Shell commands the operator ran (with cwd, exit code, duration), newest first."""
    rows = db.search(query or None, kinds=["cmd"], since=parse_time(since), limit=min(limit, 500) * 4)
    if failed_only:
        rows = [r for r in rows if r["meta"].get("exit") not in (0, None)]
    return [_fmt(r) | {"cwd": r["meta"].get("cwd", "")} for r in rows[:limit]]


@mcp.tool()
def agent_activity(since: str = "1d", include_commands: bool = True, limit: int = 100) -> list[dict]:
    """AI agent sessions/processes that started/stopped, the prompts they were given, and
    (optionally) every tool call (from agent hooks) and process they spawned."""
    kinds = ["agent", "agent_prompt", "agent_tool", "agent_cmd"] if include_commands \
        else ["agent", "agent_prompt"]
    rows = db.search(None, kinds=kinds, since=parse_time(since), limit=min(limit, 500), order="asc")
    return [_fmt(r) for r in rows]


@mcp.tool()
def get_frame(frame_id: int = 0, at: str = "") -> list:
    """Return a screenshot image plus its metadata, by frame id or nearest to a time `at`."""
    frame = db.get(frame_id) if frame_id else (db.nearest_frame(parse_time(at)) if at else None)
    if not frame or frame["kind"] != "frame":
        return ["no matching frame"]
    info = _fmt(frame, 2000)
    return [str(info), Image(path=frame["path"])]


@mcp.tool()
def export_video(since: str, until: str = "now", output: str = "", speed: float = 1.0) -> dict:
    """Render recorded screenshots between since and until into an MP4 file; returns its path.
    speed: playback speed-up (e.g. 30 turns 30 minutes into 1 minute)."""
    from datetime import datetime
    from .video import export_mp4
    out = output or str(cfg.home / "exports" / f"screentrail_{datetime.now():%Y%m%d_%H%M%S}.mp4")
    res = export_mp4(db, out, since=parse_time(since), until=parse_time(until), speed=speed)
    res["start"], res["end"] = fmt_ts(res.pop("start_ts")), fmt_ts(res.pop("end_ts"))
    return res


@mcp.tool()
def add_note(text: str, tag: str = "") -> dict:
    """Write a timestamped note into the activity timeline (e.g. a milestone, finding, or
    why something was done). tag: optional short label like 'finding' or 'milestone'."""
    eid = db.insert("note", text, app="agent", title=tag, meta={"tag": tag, "by": "mcp"})
    return {"id": eid, "time": fmt_ts(db.get(eid)["ts"])}


@mcp.tool()
def activity_log(since: str, until: str = "now", kinds: list[Kind] | None = None,
                 fmt: Literal["md", "csv", "jsonl"] = "md") -> str:
    """Export a chronological activity log for a time window (default: everything except
    screenshots and keystrokes) as Markdown, CSV or JSONL — for reports and deconfliction."""
    from .export import activity_log as build
    return build(db, parse_time(since), parse_time(until), kinds=kinds, fmt=fmt)


@mcp.tool()
def status() -> dict:
    """Recording status: event counts, time range covered, paused or not."""
    from .recorder import running_pid
    s = db.stats()
    return {"recording": bool(running_pid(cfg)), "paused": cfg.is_paused(),
            "counts": s["counts"], "first": fmt_ts(s["first_ts"]), "last": fmt_ts(s["last_ts"]),
            "data_dir": str(cfg.home), "kinds": list(KINDS)}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
