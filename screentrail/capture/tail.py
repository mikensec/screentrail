"""Shared logic for ingesting append-only log files written by hooks."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from ..config import Config
from ..db import DB

log = logging.getLogger(__name__)


class TailIngester:
    state_key = ""
    name = ""

    def __init__(self, cfg: Config, db: DB, stop: threading.Event | None):
        self.cfg, self.db, self.stop = cfg, db, stop

    @property
    def path(self) -> Path:
        raise NotImplementedError

    def handle(self, line: str) -> bool:
        """Process one complete line; return True if an event was stored."""
        raise NotImplementedError

    def ingest_once(self) -> int:
        path = self.path
        if not path.exists():
            return 0
        offset = int(self.db.get_state(self.state_key, "0"))
        size = path.stat().st_size
        if size < offset:  # truncated or rotated
            offset = 0
        if size == offset:
            return 0
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
        end = data.rfind(b"\n") + 1  # only complete lines
        n = 0
        for raw in data[:end].splitlines():
            if self.cfg.is_paused():
                continue
            try:
                n += bool(self.handle(raw.decode("utf-8", "replace")))
            except Exception:
                log.exception("%s: bad line skipped", self.name)
        self.db.set_state(self.state_key, str(offset + end))
        return n

    def run(self) -> None:
        log.info("%s ingester started (%s)", self.name, self.path)
        while not self.stop.is_set():
            try:
                self.ingest_once()
            except Exception:
                log.exception("%s ingest failed", self.name)
            self.stop.wait(1.0)
        self.ingest_once()
