"""Synthetic, text-heavy 1920x1080 screens with known text, for OCR benchmarks."""
from __future__ import annotations

import random

from PIL import Image, ImageDraw, ImageFont

WORDS = ("deploy server config request response timeout database migration container "
         "kubernetes function return import export module package version release branch "
         "commit merge rebase pipeline build test coverage error warning failed success "
         "connection network socket buffer memory process thread schedule invoice customer "
         "account payment order shipping address meeting calendar project roadmap budget "
         "quarter revenue analysis report dashboard metrics latency throughput cluster node "
         "storage backup restore security password token session cookie header payload "
         "parser compiler runtime library framework template component interface service").split()

FONT_DIRS = {
    "mono": "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "jb": "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf",
    "sans": "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
}

STYLES = {
    # name: (font, size px, background, foreground, line height)
    "terminal": ("mono", 15, (24, 24, 24), (220, 220, 220), 20),
    "editor": ("jb", 14, (40, 44, 52), (171, 178, 191), 21),
    "webpage": ("sans", 16, (255, 255, 255), (30, 30, 30), 24),
}


def _font(key: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONT_DIRS[key], size)
    except OSError:
        return ImageFont.load_default(size)


def screen_lines(style: str, seed: int = 0, h: int = 1080) -> list[list[str]]:
    rnd = random.Random(seed)
    lh = STYLES[style][4]
    return [[rnd.choice(WORDS) for _ in range(rnd.randint(4, 14))]
            for _ in range((h - 48 - lh) // lh + 1)]


def render(style: str, lines: list[list[str]], w: int = 1920, h: int = 1080) -> Image.Image:
    font_key, size, bg, fg, lh = STYLES[style]
    font = _font(font_key, size)
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w, 32), fill=tuple(max(0, c - 15) for c in bg))
    left = 260 if style != "terminal" else 20
    if style != "terminal":
        d.rectangle((0, 32, 240, h), fill=tuple(min(255, c + 12) for c in bg))
    for i, line in enumerate(lines):
        y = 48 + i * lh
        if y >= h - lh:
            break
        indent = (32 * (i % 3)) if style == "editor" else 0
        d.text((left + indent, y), " ".join(line), font=font, fill=fg)
    return img


def make_screen(style: str, seed: int = 0, w: int = 1920, h: int = 1080) -> tuple[Image.Image, list[str]]:
    lines = screen_lines(style, seed, h)
    img = render(style, lines, w, h)
    return img, [word for line in lines for word in line]


def edit_lines(lines: list[list[str]], seed: int, count: int = 2) -> list[list[str]]:
    """Simulate typing: replace `count` consecutive lines with new text."""
    rnd = random.Random(seed)
    out = [list(x) for x in lines]
    start = rnd.randrange(0, len(out) - count)
    for i in range(start, start + count):
        out[i] = [rnd.choice(WORDS) for _ in range(rnd.randint(4, 14))]
    return out


def word_recall(truth: list[str], ocr_text: str) -> float:
    """Share of ground-truth words that OCR found (by count), case-insensitive."""
    from collections import Counter
    found = Counter(t.strip(".,:;()[]{}'\"").lower() for t in ocr_text.split())
    need = Counter(w.lower() for w in truth)
    hit = sum(min(c, found[w]) for w, c in need.items())
    return hit / max(1, sum(need.values()))
