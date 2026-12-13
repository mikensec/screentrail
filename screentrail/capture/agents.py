"""Watches running processes. Logs when AI agents (claude, codex, aider, ... configurable)
start and stop, and optionally the commands those agents spawn (any descendant process).

Note: this polls, so processes that live shorter than `agents_interval` may be missed.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time

import psutil

from ..config import Config
from ..db import DB

log = logging.getLogger(__name__)


INTERPRETERS = re.compile(
    r"^(node|nodejs|deno|bun|python\d*(\.\d+)?|pythonw|bash|sh|zsh|dash|npx|pnpx|bunx|uv|uvx|"
    r"pipx|ruby|perl|pwsh|powershell|cmd)$", re.I)
_EXT = re.compile(r"\.(exe|js|mjs|cjs|py|sh|cmd|bat|ps1)$", re.I)


def _base(arg: str) -> str:
    return _EXT.sub("", re.split(r"[/\\]", arg)[-1])


def program_names(name: str, cmdline: list[str]) -> list[str]:
    """Names that identify what a process *is*: exe basename, plus the script/module an
    interpreter runs (`node /usr/bin/claude`, `python -m aider`, `npx codex`, `uvx goose`)."""
    names = [_base(name)]
    if cmdline:
        first = _base(cmdline[0])
        names.append(first)
        if INTERPRETERS.match(first) or INTERPRETERS.match(_base(name)):
            args = cmdline[1:]
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-m", "run", "exec", "x", "tool", "dlx"):
                    if i + 1 < len(args):
                        names.append(_base(args[i + 1]))
                    break
                if a in ("-c", "-e", "--eval", "-Command"):
                    break  # inline code, not a program
                if not a.startswith("-"):
                    names.append(_base(a))
                    break
                i += 1
    return [n for n in dict.fromkeys(names) if n]


def _info(p: psutil.Process) -> dict | None:
    try:
        with p.oneshot():
            cmdline = p.cmdline()
            return {
                "pid": p.pid, "ppid": p.ppid(), "name": p.name(),
                "cmd": " ".join(cmdline) if cmdline else p.name(),
                "names": program_names(p.name(), cmdline),
                "cwd": _safe(p.cwd), "user": _safe(p.username),
                "started": p.create_time(),
            }
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None


def _safe(fn):
    try:
        return fn()
    except Exception:
        return ""


class AgentWatcher:
    def __init__(self, cfg: Config, db: DB, stop: threading.Event):
        self.cfg, self.db, self.stop = cfg, db, stop
        self.patterns = [re.compile(p, re.I) for p in cfg.agent_patterns]
        self.known: dict[int, float] = {}     # pid -> create_time for all seen processes
        self.agents: dict[int, dict] = {}     # pid -> info for live agent processes
        self.children: set[tuple[int, float]] = set()
        self.me = os.getpid()

    def is_agent(self, info: dict) -> bool:
        if info["pid"] == self.me:
            return False
        return any(p.search(n) for p in self.patterns for n in info["names"])

    def agent_ancestor(self, info: dict, infos: dict[int, dict]) -> int | None:
        ppid, hops = info["ppid"], 0
        while ppid and hops < 32:
            if ppid in self.agents:
                return ppid
            parent = infos.get(ppid)
            if not parent:
                return None
            ppid, hops = parent["ppid"], hops + 1
        return None

    def tick(self, first: bool = False) -> None:
        infos: dict[int, dict] = {}
        for p in psutil.process_iter():
            if p.pid in self.known and self.known[p.pid] == _safe(p.create_time) \
                    and p.pid not in self.agents:
                # already seen; we only need cheap parent info for ancestry checks
                try:
                    infos[p.pid] = {"pid": p.pid, "ppid": p.ppid(), "_old": True}
                except psutil.Error:
                    pass
                continue
            info = _info(p)
            if info:
                infos[info["pid"]] = info

        paused = self.cfg.is_paused()
        # new processes
        new = [i for i in infos.values() if not i.get("_old") and i["pid"] not in self.agents
               and self.known.get(i["pid"]) != i["started"]]
        for info in sorted(new, key=lambda i: i["started"]):
            self.known[info["pid"]] = info["started"]
            if self.is_agent(info):
                info["name"] = next((n for n in info["names"]
                                     if any(p.search(n) for p in self.patterns)), info["name"])
                self.agents[info["pid"]] = info
                if not paused:
                    self.db.insert("agent", info["cmd"], ts=info["started"] if not first else time.time(),
                                   app=info["name"], title=info["cwd"],
                                   meta={"event": "start" if not first else "running",
                                         "pid": info["pid"], "cwd": info["cwd"], "user": info["user"],
                                         "started": info["started"]})
            elif self.cfg.track_agent_children and not first:
                anc = self.agent_ancestor(info, infos)
                if anc is not None and not paused:
                    a = self.agents[anc]
                    self.db.insert("agent_cmd", info["cmd"], ts=info["started"], app=a["name"],
                                   title=info["cwd"],
                                   meta={"pid": info["pid"], "agent_pid": anc, "agent": a["name"],
                                         "cwd": info["cwd"]})

        # exited agents
        for pid in [pid for pid in self.agents if pid not in infos]:
            info = self.agents.pop(pid)
            if not paused:
                now = time.time()
                self.db.insert("agent", info["cmd"], ts=now, app=info["name"], title=info["cwd"],
                               meta={"event": "stop", "pid": pid, "cwd": info["cwd"],
                                     "started": info["started"],
                                     "duration": round(now - info["started"], 1)})
        # forget dead pids
        for pid in [pid for pid in self.known if pid not in infos]:
            del self.known[pid]

    def run(self) -> None:
        log.info("agent watcher started (%d patterns)", len(self.patterns))
        first = True
        while not self.stop.is_set():
            try:
                self.tick(first)
                first = False
            except Exception:
                log.exception("process scan failed")
            self.stop.wait(self.cfg.agents_interval)
