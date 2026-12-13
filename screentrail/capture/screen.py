"""Periodic screenshots. Frames identical (or nearly) to the previous one are skipped."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from pathlib import Path

import mss
from PIL import Image, ImageChops

from ..config import Config
from ..db import DB
from ..ocr import OcrEngine, OcrWorker, tesseract_available
from .window import active_window

log = logging.getLogger(__name__)


def ocr_available(cfg: Config) -> bool:
    if cfg.ocr == "off":
        return False
    ok = tesseract_available()
    if not ok and cfg.ocr == "on":
        log.warning("ocr=on but tesseract is missing (pip install pytesseract + tesseract binary)")
    return ok


class ScreenRecorder:
    def __init__(self, cfg: Config, db: DB, stop: threading.Event):
        self.cfg, self.db, self.stop = cfg, db, stop
        self.prev_thumb: Image.Image | None = None
        self.use_ocr = ocr_available(cfg)
        self.ocr_worker = None
        if self.use_ocr:
            engine = OcrEngine(lang=cfg.ocr_lang, band_height=cfg.ocr_band_height)
            self.ocr_worker = OcrWorker(engine, db, stop)

    def grab(self, sct) -> Image.Image:
        mon = sct.monitors[self.cfg.screen_monitor] if self.cfg.screen_monitor < len(sct.monitors) \
            else sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.width > self.cfg.screen_max_width:
            h = round(img.height * self.cfg.screen_max_width / img.width)
            img = img.resize((self.cfg.screen_max_width, h), Image.BILINEAR)
        return img

    def changed(self, img: Image.Image) -> bool:
        # compare at 1/4 resolution: a one-word edit is ~0.02-0.03% of pixels there,
        # a blinking text cursor ~0.006%, so the default 0.01% threshold keeps edits only
        small = img.convert("L").reduce(4)
        prev, self.prev_thumb = self.prev_thumb, small
        if prev is None or prev.size != small.size:
            return True
        diff = ImageChops.difference(small, prev).point(lambda p: 255 if p > 24 else 0)
        changed_pct = 100.0 * diff.histogram()[255] / (small.width * small.height)
        return changed_pct >= self.cfg.screen_change_threshold

    def save(self, img: Image.Image, ts: float) -> Path:
        dt = datetime.fromtimestamp(ts)
        folder = self.cfg.frames_dir / dt.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{dt.strftime('%H%M%S')}_{int((ts % 1) * 1000):03d}.jpg"
        img.save(path, "JPEG", quality=self.cfg.screen_jpeg_quality)
        return path

    def run(self) -> None:
        log.info("screen recorder started (every %.1fs, ocr=%s)", self.cfg.screen_interval, self.use_ocr)
        if self.ocr_worker:
            self.ocr_worker.start()
        with mss.mss() as sct:
            while not self.stop.is_set():
                started = time.time()
                try:
                    self.tick(sct)
                except Exception:
                    log.exception("screen capture failed")
                self.stop.wait(max(0.1, self.cfg.screen_interval - (time.time() - started)))
        if self.ocr_worker:
            self.ocr_worker.join()
            log.info("ocr: %d frames done, %d skipped, %.1fs busy", self.ocr_worker.done,
                     self.ocr_worker.skipped, self.ocr_worker.busy_seconds)

    def tick(self, sct) -> int | None:
        if self.cfg.is_paused():
            return None
        app, title = active_window()
        if self.cfg.is_excluded(app, title):
            return None
        ts = time.time()
        img = self.grab(sct)
        if not self.changed(img):
            return None
        path = self.save(img, ts)
        meta = {"w": img.width, "h": img.height}
        if self.ocr_worker:
            meta["ocr"] = "pending"
        event_id = self.db.insert("frame", "", ts=ts, app=app, title=title, path=str(path), meta=meta)
        if self.ocr_worker:
            self.ocr_worker.submit(event_id, img, meta)
        return event_id
