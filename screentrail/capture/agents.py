"""Watches running processes. Logs when AI agents (claude, codex, aider, ... configurable)
start and stop, and optionally the commands those agents spawn (any descendant process).

Backends for the spawned commands:
* kernel (Linux, root): process exec events pushed by the kernel; catches short commands.
* poll (everywhere): a process scan every `agents_interval` s; commands that start and
  finish between two scans are missed.
Agent start/stop itself is always tracked by the scan (agents are long-lived), and the
kernel backend also registers a new agent the moment it starts.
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
        self.me = os.getpid()
        self.lock = threading.RLock()
        self.kernel_active = False
        self.parents: dict[int, int] = {}     # from kernel fork events: child -> parent
        self.kernel_missed = 0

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
        with self.lock:
            self._tick(first)

    # ---------- kernel backend callbacks ----------
    def _ppid(self, pid: int) -> int | None:
        if pid in self.parents:
            return self.parents[pid]
        try:
            return psutil.Process(pid).ppid()
        except psutil.Error:
            return None

    def kernel_ancestor(self, pid: int) -> int | None:
        ppid, hops = self._ppid(pid), 0
        while ppid and hops < 64:
            if ppid in self.agents:
                return ppid
            ppid, hops = self._ppid(ppid), hops + 1
        return None

    def on_fork(self, parent: int, child: int) -> None:
        with self.lock:
            self.parents[child] = parent

    def on_exit(self, pid: int) -> None:
        with self.lock:
            self.parents.pop(pid, None)

    def on_exec(self, pid: int) -> None:
        try:
            info = _info(psutil.Process(pid))
        except psutil.Error:
            info = None
        with self.lock:
            if info is None:
                if self.kernel_ancestor(pid) is not None:
                    self.kernel_missed += 1   # exited before /proc could be read
                return
            if info["pid"] == self.me:
                return
            paused = self.cfg.is_paused()
            self.known[pid] = info["started"]
            if self.is_agent(info):
                if pid in self.agents:
                    return
                info["name"] = next((n for n in info["names"]
                                     if any(p.search(n) for p in self.patterns)), info["name"])
                self.agents[pid] = info
                if not paused:
                    self.db.insert("agent", info["cmd"], ts=info["started"], app=info["name"],
                                   title=info["cwd"],
                                   meta={"event": "start", "pid": pid, "cwd": info["cwd"],
                                         "user": info["user"], "started": info["started"],
                                         "source": "kernel"})
                return
            if not self.cfg.track_agent_children or paused:
                return
            anc = self.kernel_ancestor(pid)
            if anc is not None:
                a = self.agents[anc]
                self.db.insert("agent_cmd", info["cmd"], ts=info["started"], app=a["name"],
                               title=info["cwd"],
                               meta={"pid": pid, "agent_pid": anc, "agent": a["name"],
                                     "cwd": info["cwd"], "source": "kernel"})

    def start_kernel_backend(self) -> bool:
        from .procevents import ProcEventListener, supported
        if self.cfg.agents_backend == "poll" or not supported():
            return False
        listener = ProcEventListener(self.on_exec, self.on_fork, self.on_exit, self.stop)
        try:
            listener.open()
        except OSError as e:
            msg = "kernel process events unavailable (%s); using %.0fs polling, so " \
                  "very short agent commands can be missed. Run as root to fix."
            (log.warning if self.cfg.agents_backend == "kernel" else log.info)(
                msg, e, self.cfg.agents_interval)
            return False
        threading.Thread(target=listener.run, name="procevents", daemon=True).start()
        self.kernel_active = True
        log.info("agent commands: kernel process events (every exec is seen)")
        return True

    def _tick(self, first: bool = False) -> None:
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
            elif self.cfg.track_agent_children and not first and not self.kernel_active:
                anc = self.agent_ancestor(info, infos)
                if anc is not None and not paused:
                    a = self.agents[anc]
                    self.db.insert("agent_cmd", info["cmd"], ts=info["started"], app=a["name"],
                                   title=info["cwd"],
                                   meta={"pid": info["pid"], "agent_pid": anc, "agent": a["name"],
                                         "cwd": info["cwd"], "source": "poll"})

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
        for pid in [pid for pid in self.parents if pid not in infos and pid not in self.known]:
            self.parents.pop(pid, None)

    def run(self) -> None:
        log.info("agent watcher started (%d patterns)", len(self.patterns))
        self.start_kernel_backend()
        first = True
        while not self.stop.is_set():
            try:
                self.tick(first)
                first = False
            except Exception:
                log.exception("process scan failed")
            self.stop.wait(self.cfg.agents_interval)
