"""Build an MP4 from recorded frames with ffmpeg."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from .db import DB


def ffmpeg_bin() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise RuntimeError("ffmpeg not found: install ffmpeg or `pip install imageio-ffmpeg`")


def export_mp4(db: DB, output: str | Path, since: float | None = None, until: float | None = None,
               speed: float = 1.0, fps: int = 10, max_gap: float = 10.0, width: int | None = None) -> dict:
    """Write frames between since/until to an MP4.

    Each frame stays on screen for the real time until the next frame (capped at max_gap
    seconds), divided by `speed`. speed=1 is real time, speed=60 turns 1 hour into 1 minute.
    """
    frames = [f for f in db.frames_between(since, until) if Path(f["path"]).exists()]
    if not frames:
        raise ValueError("no frames in that time range")
    output = Path(output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    w = width or max(f["meta"].get("w", 0) for f in frames) or 1920
    h = max(f["meta"].get("h", 0) for f in frames) or 1080
    if width:
        ratio = width / max(f["meta"].get("w", width) for f in frames)
        h = round(h * ratio)
    w, h = w - w % 2, h - h % 2

    min_dur = 1.0 / fps
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as lst:
        for i, f in enumerate(frames):
            nxt = frames[i + 1]["ts"] if i + 1 < len(frames) else f["ts"] + 1.0
            dur = max(min_dur, min(nxt - f["ts"], max_gap) / speed)
            path = str(Path(f["path"]).resolve()).replace("'", "'\\''")
            lst.write(f"file '{path}'\nduration {dur:.4f}\n")
        lst.write(f"file '{path}'\n")  # concat demuxer needs the last file repeated
        list_path = lst.name

    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps},format=yuv420p")
    cmd = [ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", list_path,
           "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
           "-movflags", "+faststart", str(output)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        Path(list_path).unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.strip()[-2000:]}")
    return {"output": str(output), "frames": len(frames), "start_ts": frames[0]["ts"],
            "end_ts": frames[-1]["ts"], "size_bytes": output.stat().st_size}
