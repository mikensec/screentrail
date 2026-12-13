# Performance

These are the results of `strail bench`, measured in a Linux VM with 4 vCPUs. Run `strail bench` (or `strail bench --quick`) to measure your own machine.

The OCR tests use synthetic, text-heavy 1920×1080 screens (a terminal, a code editor and a web page) with known text, so accuracy can be measured. "Word recall" is the share of on-screen words that OCR found, which is what matters for search.

## How OCR is kept cheap
- **Off the capture path:** OCR runs on its own background thread, so screenshots are never delayed. If OCR falls behind, it skips to the newest frame instead of building a backlog. Skipped frames are marked `meta.ocr = "skipped"`.
- **Band cache:** each frame is cut into 5 overlapping horizontal bands, and the text of each band is cached by a hash of its pixels. When you type in one area, only that band is read again.
- **Adaptive full pass:** when most of the screen changed, for example after switching windows, the whole frame is read in one pass. The text is then split into the band cache by position, so a full change costs no more than plain whole-frame OCR.
- **Light on the CPU:** tesseract runs on one thread (measured to be as fast as multi-threaded for screen text) and at low priority (`nice 10`).
- **No downscaling:** in testing, reducing frames to 0.75× scale lost up to 5% of words, and 0.5× lost 80–90%. Frames are OCR'd at capture resolution.

## Summary
| | whole-frame OCR | screentrail |
|---|---|---|
| CPU while recording with OCR (sustained, 1 core = 100%) | 87% | **44%** |
| OCR time after typing (2 lines changed) | 0.9–2.1 s | **0.3–0.7 s** |
| OCR time after a full screen change | 0.9–2.1 s | 0.9–2.4 s |
| Word recall | 96–100% | 96–100% |

Without OCR, a capture costs about 22 ms per frame (grab 13 ms + change detection 4 ms + JPEG encode 5 ms), which is around 1% of one core at a 2-second interval. Change detection compares frames at 1/4 resolution: deleting a single word (0.02–0.03% of pixels) counts as a change, while a blinking text cursor (about 0.006%) does not.

## Full results

CPU cores: 4 · Python 3.13.18 · linux · tesseract 5.3.4

### OCR per frame (1920x1080, cold cache)

| screen | mode | time | CPU | word recall |
| --- | --- | --- | --- | --- |
| terminal | whole frame only | 2.06s | 2.05s | 100.0% |
| terminal | screentrail default | 2.36s | 2.36s | 100.0% |
| editor | whole frame only | 1.80s | 1.80s | 100.0% |
| editor | screentrail default | 1.97s | 1.96s | 100.0% |
| webpage | whole frame only | 0.94s | 0.94s | 96.2% |
| webpage | screentrail default | 0.93s | 0.93s | 96.2% |

### OCR when only 2 lines changed (typing), screentrail default

| screen | time | bands re-OCR'd | word recall |
| --- | --- | --- | --- |
| terminal | 0.68s | 1/5 | 100.0% |
| editor | 0.57s | 1/5 | 100.0% |
| webpage | 0.31s | 1/5 | 97.3% |

### Sustained recording: 60s, a frame every 2s (typing edits + a full screen change every 10th frame)

| OCR mode | frames | OCR'd | skipped | avg CPU (1 core = 100%) | avg OCR time |
| --- | --- | --- | --- | --- | --- |
| whole frame only | 30 | 28 | 2 | 87% | 1.82s |
| screentrail default | 30 | 30 | 0 | 44% | 0.83s |

### Capture without OCR (per frame)

| step | cost |
| --- | --- |
| screen grab + resize | 13.1 ms |
| change detection | 4.1 ms |
| JPEG encode | 5.2 ms |
| JPEG size (text-heavy 1080p) | 204 KB |
| disk per 8h if the screen changes every capture (2s) | 2.8 GB |

### Search (200,000 events with OCR-sized text)

| metric | value |
| --- | --- |
| insert rate | 10,560 events/s |
| query p50 / p95 | 159.6 / 191.3 ms |
| query with kind + time filter | 241.8 ms |
| database size | 828 MB |

Notes:
- The search benchmark is a worst case: it uses a ~100-word vocabulary, so almost every record matches every query. Real data is far more selective.
- At a 2 s interval, 200,000 events is roughly two weeks of heavy use.
- Disk use is dominated by JPEGs. Idle screens produce no frames, so real use is usually well below the "changes every capture" figure.
