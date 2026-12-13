"""OCR with tesseract, tuned for continuous screen capture.

* Band cache: the frame is cut into overlapping horizontal bands; each band's text is
  cached by a hash of its pixels, so when only part of the screen changes (typing,
  scrolling a pane) only those bands are re-OCR'd. Bands overlap by more than a line of
  text so no line is lost at a cut. When most of the screen changed (window switch), the
  whole frame is OCR'd in one pass instead and the result is split into the band cache
  by text position, so a full change costs the same as plain whole-frame OCR.
* Background worker: OCR never blocks screenshots. It works on the newest frame only; if
  frames arrive faster than OCR finishes, the in-between frames are skipped (marked in
  meta.ocr = "skipped") instead of building a backlog.
* Low impact: tesseract runs single-threaded (measured as fast as multi-threaded for
  screen text) and with lowered priority (nice).
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time
from collections import OrderedDict

from PIL import Image

log = logging.getLogger(__name__)

# must be set before tesseract starts; 1 thread avoids OpenMP spin costs on every core
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def tesseract_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


class OcrEngine:
    def __init__(self, lang: str = "eng", band_height: int = 216, overlap: int = 40,
                 cache_size: int = 512, nice: int = 10, psm: int = 3,
                 whole_frame_above: float = 0.4):
        self.lang, self.band_height, self.overlap = lang, band_height, overlap
        self.nice, self.config = nice, f"--oem 1 --psm {psm}"
        self.cache: OrderedDict[str, str] = OrderedDict()
        self.cache_size = cache_size
        # if more than this share of bands changed, OCR the whole frame in one pass
        self.whole_frame_above = whole_frame_above

    def bands(self, img: Image.Image) -> list[tuple[int, int]]:
        if self.band_height <= 0 or img.height <= self.band_height:
            return [(0, img.height)]
        out, top = [], 0
        while top < img.height:
            bottom = min(img.height, top + self.band_height + self.overlap)
            out.append((top, bottom))
            if bottom == img.height:
                break
            top += self.band_height
        return out

    def _tesseract(self, img: Image.Image) -> str:
        import pytesseract
        return pytesseract.image_to_string(img, lang=self.lang, config=self.config,
                                           nice=self.nice)

    def _remember(self, key: str, text: str) -> None:
        self.cache[key] = text
        self.cache.move_to_end(key)
        while len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)

    def _whole_frame_by_band(self, gray: Image.Image, bands: list[tuple[int, int]]) -> list[str]:
        """One tesseract pass over the whole frame; each text line is assigned to the band
        whose own (non-overlap) rows contain the line's centre. Fills the band cache, and
        is cheaper than OCR'ing every band separately when most of the screen changed."""
        import pytesseract
        data = pytesseract.image_to_data(gray, lang=self.lang, config=self.config, nice=self.nice,
                                         output_type=pytesseract.Output.DICT)
        lines: dict[tuple, list] = {}
        for i, word in enumerate(data["text"]):
            if not word.strip():
                continue
            k = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            entry = lines.setdefault(k, [data["top"][i] + data["height"][i] / 2, []])
            entry[1].append((data["left"][i], word))
        per_band = [[] for _ in bands]
        for centre, words in sorted(lines.values(), key=lambda e: e[0]):
            idx = min(int(centre // self.band_height), len(bands) - 1) if self.band_height > 0 else 0
            per_band[idx].append(" ".join(w for _, w in sorted(words)))
        return ["\n".join(x) for x in per_band]

    def ocr(self, img: Image.Image) -> tuple[str, dict]:
        """Returns (text, stats). stats: bands, ocr_bands (bands not served from cache),
        mode ("cache", "bands" or "whole"), seconds."""
        t0 = time.perf_counter()
        gray = img.convert("L")
        bands = self.bands(gray)
        keys = [hashlib.blake2b(gray.crop((0, top, gray.width, bottom)).tobytes(),
                                digest_size=16).hexdigest() for top, bottom in bands]
        missing = [i for i, k in enumerate(keys) if k not in self.cache]
        mode = "cache"
        if len(bands) == 1 or len(missing) > self.whole_frame_above * len(bands):
            if missing:
                mode = "whole"
                if len(bands) == 1:
                    self._remember(keys[0], self._tesseract(gray))
                else:
                    for k, text in zip(keys, self._whole_frame_by_band(gray, bands)):
                        self._remember(k, text)
        else:
            if missing:
                mode = "bands"
            for i in missing:
                top, bottom = bands[i]
                self._remember(keys[i], self._tesseract(gray.crop((0, top, gray.width, bottom))))
        texts = [self.cache[k] for k in keys]
        for k in keys:
            self.cache.move_to_end(k)
        out: list[str] = []
        for text in texts:
            for line in text.splitlines():
                line = line.strip()
                # overlapping bands repeat a line; drop exact repeats of recent lines
                if line and line not in out[-8:]:
                    out.append(line)
        return "\n".join(out), {"bands": len(bands), "ocr_bands": len(missing), "mode": mode,
                                 "seconds": round(time.perf_counter() - t0, 3)}


class OcrWorker:
    """Single background thread; always OCRs the most recent submitted frame."""

    def __init__(self, engine: OcrEngine, db, stop: threading.Event):
        self.engine, self.db, self.stop = engine, db, stop
        self._pending: tuple[int, Image.Image, dict] | None = None
        self._cv = threading.Condition()
        self.done = self.skipped = 0
        self.busy_seconds = 0.0
        self.thread = threading.Thread(target=self._run, name="ocr", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def submit(self, event_id: int, img: Image.Image, meta: dict) -> None:
        with self._cv:
            if self._pending is not None:
                old_id, _, old_meta = self._pending
                self.skipped += 1
                self.db.update_meta(old_id, {**old_meta, "ocr": "skipped"})
            self._pending = (event_id, img, meta)
            self._cv.notify()

    def _run(self) -> None:
        while True:
            with self._cv:
                while self._pending is None and not self.stop.is_set():
                    self._cv.wait(0.5)
                if self._pending is None:
                    return
                event_id, img, meta = self._pending
                self._pending = None
            try:
                text, stats = self.engine.ocr(img)
                self.db.update_text_meta(event_id, text, {
                    **meta, "ocr": "done", "ocr_s": stats["seconds"], "ocr_bands": stats["ocr_bands"]})
                self.done += 1
                self.busy_seconds += stats["seconds"]
            except Exception as e:  # OCR must never kill recording
                log.debug("ocr failed: %s", e)

    def join(self, timeout: float = 10) -> None:
        self.thread.join(timeout)
