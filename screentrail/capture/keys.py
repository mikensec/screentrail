"""Keystroke logging. Typed text is grouped into chunks per focused window and saved
when you press Enter, switch windows, or stop typing for `keys_idle_flush` seconds."""
from __future__ import annotations

import logging
import threading
import time

from ..config import Config
from ..db import DB
from .window import active_window

log = logging.getLogger(__name__)

SPECIAL = {
    "tab": "\t", "space": " ",
}
NOTED = {"esc", "up", "down", "left", "right", "delete", "home", "end", "page_up", "page_down"}
MODIFIERS = {"ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "alt_gr", "cmd", "cmd_l",
             "cmd_r", "shift", "shift_l", "shift_r"}


class KeyBuffer:
    """Pure logic (no OS hooks) so it can be unit tested."""

    def __init__(self, cfg: Config, db: DB):
        self.cfg, self.db = cfg, db
        self.chars: list[str] = []
        self.window: tuple[str, str] = ("", "")
        self.started = 0.0
        self.last = 0.0
        self.mods: set[str] = set()
        self.lock = threading.Lock()

    def press(self, key: str, window: tuple[str, str] | None = None, now: float | None = None) -> None:
        """key: a single character, or a special key name like 'enter', 'backspace', 'ctrl_l'."""
        now = now or time.time()
        window = window if window is not None else active_window()
        with self.lock:
            if self.cfg.is_paused() or self.cfg.is_excluded(*window):
                self._flush_locked()
                return
            if window != self.window:
                self._flush_locked()
                self.window = window
            if key in MODIFIERS:
                self.mods.add(key.split("_")[0])
                return
            if not self.chars:
                self.started = now
            self.last = now
            combo = self.mods - {"shift"}
            if combo and len(key) == 1:
                self.chars.append(f"[{'+'.join(sorted(combo))}+{key.lower()}]")
            elif len(key) == 1:
                self.chars.append(key)
            elif key == "backspace":
                if self.chars and len(self.chars[-1]) == 1:
                    self.chars.pop()
                else:
                    self.chars.append("[bs]")
            elif key == "enter":
                self.chars.append("\n")
                self._flush_locked()
            elif key in SPECIAL:
                self.chars.append(SPECIAL[key])
            elif key in NOTED:
                self.chars.append(f"[{key}]")

    def release(self, key: str) -> None:
        if key in MODIFIERS:
            with self.lock:
                self.mods.discard(key.split("_")[0])

    def maybe_flush(self, now: float | None = None) -> None:
        now = now or time.time()
        with self.lock:
            if self.chars and now - self.last >= self.cfg.keys_idle_flush:
                self._flush_locked()

    def flush(self) -> None:
        with self.lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        text = "".join(self.chars).strip("\n")
        self.chars = []
        if text.strip():
            app, title = self.window
            self.db.insert("keys", text, ts=self.started or time.time(), app=app, title=title,
                           meta={"end_ts": self.last})


def _key_name(key) -> str | None:
    char = getattr(key, "char", None)
    if char is not None:
        return char
    name = getattr(key, "name", None)
    return name


class KeyRecorder:
    def __init__(self, cfg: Config, db: DB, stop: threading.Event):
        self.cfg, self.stop = cfg, stop
        self.buf = KeyBuffer(cfg, db)

    def run(self) -> None:
        try:
            from pynput import keyboard
        except Exception as e:
            log.error("keyboard capture unavailable: %s", e)
            return

        def on_press(key):
            name = _key_name(key)
            if name:
                self.buf.press(name)

        def on_release(key):
            name = _key_name(key)
            if name:
                self.buf.release(name)

        try:
            listener = keyboard.Listener(on_press=on_press, on_release=on_release)
            listener.start()
        except Exception as e:
            log.error("keyboard capture unavailable: %s", e)
            return
        log.info("keyboard recorder started")
        while not self.stop.is_set():
            self.stop.wait(1.0)
            self.buf.maybe_flush()
        listener.stop()
        self.buf.flush()
