"""SQLite storage. One `events` table for everything, plus an FTS5 index for search.

kind values:
  frame      screenshot   (path = jpeg, text = OCR text if any)
  keys       typed text   (text = what was typed in that window)
  cmd        shell command (text = command line, meta: cwd, exit, shell, duration)
  agent      agent process started/stopped (text = command line, meta: pid, event, cwd)
  agent_cmd  a process spawned by an agent (text = command line, meta: pid, agent_pid)
  agent_tool   a tool call made by an agent, from its hooks (text = command / file / url,
               meta: tool, status, exit, duration_ms, stdout/stderr excerpt, session_id)
  agent_prompt a prompt given to an agent (from its hooks)
  note       a marker written by the operator or an agent (`strail note`, MCP add_note)
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

KINDS = ("frame", "keys", "cmd", "agent", "agent_cmd", "agent_tool", "agent_prompt", "note")

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY,
    ts     REAL NOT NULL,
    kind   TEXT NOT NULL,
    app    TEXT DEFAULT '',
    title  TEXT DEFAULT '',
    text   TEXT DEFAULT '',
    path   TEXT DEFAULT '',
    meta   TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    text, title, app, content='events', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, text, title, app) VALUES (new.id, new.text, new.title, new.app);
END;
CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, text, title, app)
    VALUES ('delete', old.id, old.text, old.title, old.app);
END;
CREATE TRIGGER IF NOT EXISTS events_au AFTER UPDATE OF text, title, app ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, text, title, app)
    VALUES ('delete', old.id, old.text, old.title, old.app);
    INSERT INTO events_fts(rowid, text, title, app) VALUES (new.id, new.text, new.title, new.app);
END;
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)

    # ---------- writes ----------
    def insert(self, kind: str, text: str = "", *, ts: float | None = None, app: str = "",
               title: str = "", path: str = "", meta: dict | None = None) -> int:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO events(ts, kind, app, title, text, path, meta) VALUES (?,?,?,?,?,?,?)",
                (ts or time.time(), kind, app or "", title or "", text or "", path or "",
                 json.dumps(meta or {})),
            )
            self.conn.commit()
            return cur.lastrowid

    def update_text(self, event_id: int, text: str) -> None:
        with self.lock:
            self.conn.execute("UPDATE events SET text=? WHERE id=?", (text, event_id))
            self.conn.commit()

    def update_meta(self, event_id: int, meta: dict) -> None:
        with self.lock:
            self.conn.execute("UPDATE events SET meta=? WHERE id=?", (json.dumps(meta), event_id))
            self.conn.commit()

    def update_text_meta(self, event_id: int, text: str, meta: dict) -> None:
        with self.lock:
            self.conn.execute("UPDATE events SET text=?, meta=? WHERE id=?",
                              (text, json.dumps(meta), event_id))
            self.conn.commit()

    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self.lock:
            row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_state(self, key: str, value: str) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO state(key, value) VALUES (?,?)", (key, value))
            self.conn.commit()

    def prune(self, before_ts: float) -> list[str]:
        """Delete events older than before_ts; returns frame paths to remove from disk."""
        with self.lock:
            paths = [r[0] for r in self.conn.execute(
                "SELECT path FROM events WHERE ts < ? AND path != ''", (before_ts,))]
            self.conn.execute("DELETE FROM events WHERE ts < ?", (before_ts,))
            self.conn.commit()
        return paths

    # ---------- reads ----------
    def search(self, query: str | None = None, *, kinds: Iterable[str] | None = None,
               since: float | None = None, until: float | None = None, app: str | None = None,
               limit: int = 50, offset: int = 0, order: str = "desc") -> list[dict[str, Any]]:
        where, params = [], []
        if query:
            sql = ("SELECT e.*, snippet(events_fts, 0, '[', ']', '…', 12) AS snippet "
                   "FROM events_fts JOIN events e ON e.id = events_fts.rowid ")
            where.append("events_fts MATCH ?")
            params.append(fts_query(query))
        else:
            sql = "SELECT e.*, substr(e.text, 1, 200) AS snippet FROM events e "
        if kinds:
            kinds = list(kinds)
            where.append(f"e.kind IN ({','.join('?' * len(kinds))})")
            params += kinds
        if since is not None:
            where.append("e.ts >= ?"); params.append(since)
        if until is not None:
            where.append("e.ts <= ?"); params.append(until)
        if app:
            where.append("(e.app LIKE ? OR e.title LIKE ?)"); params += [f"%{app}%"] * 2
        if where:
            sql += "WHERE " + " AND ".join(where) + " "
        sql += f"ORDER BY e.ts {'ASC' if order == 'asc' else 'DESC'} LIMIT ? OFFSET ?"
        params += [limit, offset]
        try:
            with self.lock:
                rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            if not query:
                raise
            params[0] = fts_query(query, raw=False)  # invalid FTS syntax: search as plain words
            with self.lock:
                rows = self.conn.execute(sql, params).fetchall()
        return [row_to_dict(r) for r in rows]

    def get(self, event_id: int) -> dict[str, Any] | None:
        with self.lock:
            r = self.conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return row_to_dict(r) if r else None

    def frames_between(self, since: float | None, until: float | None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM events WHERE kind='frame' AND path != ''", []
        if since is not None:
            sql += " AND ts >= ?"; params.append(since)
        if until is not None:
            sql += " AND ts <= ?"; params.append(until)
        sql += " ORDER BY ts ASC"
        with self.lock:
            return [row_to_dict(r) for r in self.conn.execute(sql, params)]

    def find_by_meta(self, kind: str, key: str, value) -> dict[str, Any] | None:
        with self.lock:
            r = self.conn.execute(
                "SELECT * FROM events WHERE kind=? AND json_extract(meta, ?) = ? "
                "ORDER BY id DESC LIMIT 1", (kind, f"$.{key}", value)).fetchone()
        return row_to_dict(r) if r else None

    def nearest_frame(self, ts: float) -> dict[str, Any] | None:
        with self.lock:
            r = self.conn.execute(
                "SELECT * FROM events WHERE kind='frame' AND path != '' "
                "ORDER BY abs(ts - ?) LIMIT 1", (ts,)).fetchone()
        return row_to_dict(r) if r else None

    def stats(self) -> dict[str, Any]:
        with self.lock:
            counts = {r[0]: r[1] for r in self.conn.execute(
                "SELECT kind, count(*) FROM events GROUP BY kind")}
            first, last = self.conn.execute("SELECT min(ts), max(ts) FROM events").fetchone()
        return {"counts": counts, "first_ts": first, "last_ts": last}


def row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    try:
        d["meta"] = json.loads(d.get("meta") or "{}")
    except json.JSONDecodeError:
        d["meta"] = {}
    return d


def fts_query(q: str, raw: bool = True) -> str:
    """Turn free text into a safe FTS5 query (AND of prefix terms) unless it already
    looks like FTS syntax (quotes, AND/OR/NOT, NEAR, column filters)."""
    if raw and any(tok in q for tok in ('"', " OR ", " AND ", " NOT ", "NEAR(", "*")):
        return q
    terms = [t for t in "".join(c if c.isalnum() or c in "_-./" else " " for c in q).split() if t]
    return " ".join(f'"{t}"*' for t in terms) or '""'
