"""The recording daemon: runs every enabled capturer in its own thread."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from pathlib import Path

from .config import Config
from .db import DB

log = logging.getLogger(__name__)


def pid_file(cfg: Config) -> Path:
    return cfg.home / "recorder.pid"


def running_pid(cfg: Config) -> int | None:
    import psutil
    try:
        pid = int(pid_file(cfg).read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if psutil.pid_exists(pid) and pid != os.getpid() else None


def prune(cfg: Config, db: DB) -> int:
    if cfg.retention_days <= 0:
        return 0
    paths = db.prune(time.time() - cfg.retention_days * 86400)
    for p in paths:
        Path(p).unlink(missing_ok=True)
    for d in cfg.frames_dir.iterdir():
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return len(paths)


def record(cfg: Config, *, screen: bool = True, keys: bool = True, shell: bool = True,
           agents: bool = True) -> None:
    other = running_pid(cfg)
    if other:
        raise SystemExit(f"recorder already running (pid {other})")
    pid_file(cfg).write_text(str(os.getpid()))
    db = DB(cfg.db_path)
    stop = threading.Event()

    workers = []
    if screen and cfg.screen_enabled:
        from .capture.screen import ScreenRecorder
        workers.append(("screen", ScreenRecorder(cfg, db, stop).run))
    if keys and cfg.keys_enabled:
        from .capture.keys import KeyRecorder
        workers.append(("keys", KeyRecorder(cfg, db, stop).run))
    if shell and cfg.shell_enabled:
        from .capture.shell import ShellIngester
        workers.append(("shell", ShellIngester(cfg, db, stop).run))
    if agents and cfg.agent_hooks_enabled:
        from .capture.agenthooks import AgentHookIngester
        workers.append(("agent_hooks", AgentHookIngester(cfg, db, stop).run))
    if agents and cfg.agents_enabled:
        from .capture.agents import AgentWatcher
        workers.append(("agents", AgentWatcher(cfg, db, stop).run))

    def _stop(*_):
        stop.set()
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    threads = [threading.Thread(target=fn, name=name, daemon=True) for name, fn in workers]
    for t in threads:
        t.start()
    log.info("recording to %s  (pause: `strail pause`, stop: Ctrl+C)", cfg.home)
    last_prune = 0.0
    try:
        while not stop.is_set():
            if time.time() - last_prune > 3600:
                n = prune(cfg, db)
                if n:
                    log.info("pruned %d old frames", n)
                last_prune = time.time()
            stop.wait(1.0)
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=5)
        pid_file(cfg).unlink(missing_ok=True)
        log.info("recorder stopped")
