"""Ingests the shell log written by the bash/zsh/PowerShell hooks into the database.

Line format (tab separated):
  unix_ts  shell  exit_code  duration_s  shell_pid  base64(cwd)  base64(command)
"""
from __future__ import annotations

import base64
import logging
from importlib import resources

from .tail import TailIngester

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


class ShellIngester(TailIngester):
    state_key, name = "shell_log_offset", "shell"

    @property
    def path(self):
        return self.cfg.shell_log

    def handle(self, line: str) -> bool:
        rec = parse_line(line)
        if rec is None:
            return False
        self.db.insert("cmd", rec["cmd"], ts=rec["ts"], app=rec["shell"], title=rec["cwd"],
                       meta={k: rec[k] for k in ("cwd", "exit", "duration", "pid", "shell")})
        return True
