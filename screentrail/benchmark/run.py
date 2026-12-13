"""`strail bench`: measure capture, OCR and search performance on this machine."""
from __future__ import annotations

import io
import os
import random
import resource
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

from ..ocr import OcrEngine, OcrWorker, tesseract_available
from .screens import STYLES, WORDS, edit_lines, make_screen, render, screen_lines, word_recall

STYLE_NAMES = list(STYLES)


def _cpu() -> float:
    """CPU seconds used by this process plus finished child processes (tesseract)."""
    s, c = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return s.ru_utime + s.ru_stime + c.ru_utime + c.ru_stime


def _row(*cells) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def bench_ocr_single(out: list[str]) -> None:
    out += ["", "### OCR per frame (1920x1080, cold cache)", "",
            _row("screen", "mode", "time", "CPU", "word recall"), _row(*["---"] * 5)]
    for style in STYLE_NAMES:
        img, truth = make_screen(style, seed=1)
        for mode, band in (("whole frame only", 0), ("screentrail default", 216)):
            eng = OcrEngine(band_height=band)
            c0, t0 = _cpu(), time.perf_counter()
            text, _ = eng.ocr(img)
            dt, cpu = time.perf_counter() - t0, _cpu() - c0
            out.append(_row(style, mode, f"{dt:.2f}s", f"{cpu:.2f}s", f"{word_recall(truth, text):.1%}"))


def bench_ocr_incremental(out: list[str]) -> None:
    out += ["", "### OCR when only 2 lines changed (typing), screentrail default", "",
            _row("screen", "time", "bands re-OCR'd", "word recall"), _row(*["---"] * 4)]
    for style in STYLE_NAMES:
        eng = OcrEngine()
        lines = screen_lines(style, seed=2)
        eng.ocr(render(style, lines))
        times, recalls, bands = [], [], []
        for i in range(5):
            lines = edit_lines(lines, seed=100 + i)
            img = render(style, lines)
            text, st = eng.ocr(img)
            times.append(st["seconds"]); bands.append(f"{st['ocr_bands']}/{st['bands']}")
            recalls.append(word_recall([w for line in lines for w in line], text))
        out.append(_row(style, f"{statistics.median(times):.2f}s", statistics.mode(bands),
                        f"{statistics.mean(recalls):.1%}"))


def bench_sustained(out: list[str], seconds: float, interval: float) -> None:
    """Feed frames to the real OcrWorker at the capture interval: mostly typing edits,
    with a full screen change (window switch) every 10th frame."""
    from ..db import DB
    with tempfile.TemporaryDirectory() as tmp:
        db = DB(Path(tmp) / "b.db")
        results = {}
        for label, band in (("whole frame only", 0), ("screentrail default", 216)):
            stop = threading.Event()
            worker = OcrWorker(OcrEngine(band_height=band), db, stop)
            worker.start()
            style_i, lines = 0, screen_lines(STYLE_NAMES[0], seed=3)
            frames = 0
            c0, t0 = _cpu(), time.time()
            while time.time() - t0 < seconds:
                frames += 1
                if frames % 10 == 0:
                    style_i += 1
                    lines = screen_lines(STYLE_NAMES[style_i % 3], seed=frames)
                else:
                    lines = edit_lines(lines, seed=frames)
                img = render(STYLE_NAMES[style_i % 3], lines)
                eid = db.insert("frame", "", meta={})
                worker.submit(eid, img, {})
                time.sleep(max(0, interval - (time.time() - t0) % interval))
            stop.set(); worker.join(60)
            wall, cpu = time.time() - t0, _cpu() - c0
            results[label] = (frames, worker.done, worker.skipped, cpu / wall * 100,
                              worker.busy_seconds / max(1, worker.done))
        out += ["", f"### Sustained recording: {seconds:.0f}s, a frame every {interval:g}s "
                "(typing edits + a full screen change every 10th frame)", "",
                _row("OCR mode", "frames", "OCR'd", "skipped", "avg CPU (1 core = 100%)",
                     "avg OCR time"), _row(*["---"] * 6)]
        for label, (f, d, s, cpu, avg) in results.items():
            out.append(_row(label, f, d, s, f"{cpu:.0f}%", f"{avg:.2f}s"))


def bench_capture(out: list[str]) -> None:
    from ..capture.screen import ScreenRecorder
    from ..config import Config
    cfg = Config()
    rec = ScreenRecorder.__new__(ScreenRecorder)
    rec.cfg, rec.prev_thumb = cfg, None
    imgs = [make_screen(s, seed=i)[0] for i, s in enumerate(STYLE_NAMES * 3)]
    t0 = time.perf_counter()
    for im in imgs:
        rec.changed(im)
    diff_ms = (time.perf_counter() - t0) / len(imgs) * 1000
    sizes, t0 = [], time.perf_counter()
    for im in imgs:
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=cfg.screen_jpeg_quality); sizes.append(buf.tell())
    jpg_ms = (time.perf_counter() - t0) / len(imgs) * 1000
    grab = "n/a (no display)"
    try:
        import mss
        with mss.mss() as sct:
            t0 = time.perf_counter()
            for _ in range(10):
                rec.grab(sct)
            grab = f"{(time.perf_counter() - t0) * 100:.1f} ms"
    except Exception:
        pass
    kb = statistics.mean(sizes) / 1024
    out += ["", "### Capture without OCR (per frame)", "", _row("step", "cost"), _row("---", "---"),
            _row("screen grab + resize", grab), _row("change detection", f"{diff_ms:.1f} ms"),
            _row("JPEG encode", f"{jpg_ms:.1f} ms"), _row("JPEG size (text-heavy 1080p)", f"{kb:.0f} KB"),
            _row("disk per 8h if the screen changes every capture (2s)", f"{kb * 14400 / 1024 / 1024:.1f} GB")]


def bench_search(out: list[str], n: int) -> None:
    from ..db import DB
    rnd = random.Random(0)
    with tempfile.TemporaryDirectory() as tmp:
        db = DB(Path(tmp) / "s.db")
        t0, now = time.perf_counter(), time.time()
        with db.lock:
            db.conn.executemany(
                "INSERT INTO events(ts, kind, app, title, text) VALUES (?,?,?,?,?)",
                [(now - i, rnd.choice(["frame", "keys", "cmd"]), "app", "title",
                  " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(20, 300)))) for i in range(n)])
            db.conn.commit()
        ins = time.perf_counter() - t0
        lat = []
        for q in ["deploy", "kubernetes timeout", "pay", "invoice customer failed", "zzznotfound"] * 4:
            t0 = time.perf_counter(); db.search(q, limit=50); lat.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter(); db.search("deploy", kinds=["cmd"], since=now - 3600, limit=50)
        filt = (time.perf_counter() - t0) * 1000
        size = sum(f.stat().st_size for f in Path(tmp).iterdir()) / 1e6
    lat.sort()
    out += ["", f"### Search ({n:,} events with OCR-sized text)", "", _row("metric", "value"),
            _row("---", "---"), _row("insert rate", f"{n / ins:,.0f} events/s"),
            _row("query p50 / p95", f"{statistics.median(lat):.1f} / {lat[int(len(lat) * .95) - 1]:.1f} ms"),
            _row("query with kind + time filter", f"{filt:.1f} ms"), _row("database size", f"{size:.0f} MB")]


def main(quick: bool = False) -> str:
    out = [f"## screentrail benchmark", "",
           f"CPU cores: {os.cpu_count()} · Python {sys.version.split()[0]} · {sys.platform}"]
    if tesseract_available():
        import pytesseract
        out[-1] += f" · tesseract {pytesseract.get_tesseract_version()}"
        print("OCR: single frames…", file=sys.stderr); bench_ocr_single(out)
        print("OCR: incremental…", file=sys.stderr); bench_ocr_incremental(out)
        secs = 20 if quick else 60
        print(f"OCR: sustained {2 * secs}s…", file=sys.stderr); bench_sustained(out, secs, 2.0)
    else:
        out.append("\n(OCR not installed: skipped OCR benchmarks)")
    print("capture…", file=sys.stderr); bench_capture(out)
    print("search…", file=sys.stderr); bench_search(out, 20_000 if quick else 200_000)
    return "\n".join(out)
