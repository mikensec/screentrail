"""Ingests the shell log written by the bash/zsh/PowerShell hooks into the database.

Line format (tab separated):
  unix_ts  shell  exit_code  duration_s  shell_pid  base64(cwd)  base64(command)
"""
from __future__ import annotations

import base64
import logging
import threading
from importlib import resources

from ..config import Config
from ..db import DB

log = logging.getLogger(__name__)
HOOK_FILES = {"bash": "bash.sh", "zsh": "zsh.sh", "powershell": "powershell.ps1"}


def hook_script(shell: str) -> str:
    return resources.files("screentrail.hooks").joinpath(HOOK_FILES[shell]).read_text()


def _b64(s: str) -> str:
    try:
        return base64.b64decode(s).decode("utf-8", "replace")
    except Exception:
        return ""


def parse_line(line: str) -> dict | None:
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) != 7:
        return None
    ts, shell, ec, dur, pid, cwd, cmd = parts
    cmd = _b64(cmd)
    if not cmd.strip() or cmd.startswith(" "):
        return None
    try:
        return {
            "ts": float(ts), "shell": shell, "exit": int(ec) if ec.lstrip("-").isdigit() else None,
            "duration": float(dur) if dur else None, "pid": int(pid) if pid.isdigit() else None,
            "cwd": _b64(cwd), "cmd": cmd,
        }
    except ValueError:
        return None


class ShellIngester:
    def __init__(self, cfg: Config, db: DB, stop: threading.Event):
        self.cfg, self.db, self.stop = cfg, db, stop

    def ingest_once(self) -> int:
        path = self.cfg.shell_log
        if not path.exists():
            return 0
        offset = int(self.db.get_state("shell_log_offset", "0"))
        size = path.stat().st_size
        if size < offset:  # file was truncated/rotated
            offset = 0
        if size == offset:
            return 0
        n = 0
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
        # only consume complete lines
        end = data.rfind(b"\n") + 1
        for raw in data[:end].splitlines():
            rec = parse_line(raw.decode("utf-8", "replace"))
            if rec is None:
                continue
            if self.cfg.is_paused():
                continue
            self.db.insert("cmd", rec["cmd"], ts=rec["ts"], app=rec["shell"], title=rec["cwd"],
                           meta={k: rec[k] for k in ("cwd", "exit", "duration", "pid", "shell")})
            n += 1
        self.db.set_state("shell_log_offset", str(offset + end))
        return n

    def run(self) -> None:
        log.info("shell ingester started (%s)", self.cfg.shell_log)
        while not self.stop.is_set():
            try:
                self.ingest_once()
            except Exception:
                log.exception("shell ingest failed")
            self.stop.wait(1.0)
        self.ingest_once()
