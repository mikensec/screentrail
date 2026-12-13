import base64
import time

import pytest
from PIL import Image

from screentrail.capture.agents import program_names
from screentrail.capture.keys import KeyBuffer
from screentrail.capture.screen import ScreenRecorder
from screentrail.capture.shell import ShellIngester, parse_line
from screentrail.config import Config, load_config
from screentrail.db import DB
from screentrail.timeutil import parse_time


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENTRAIL_HOME", str(tmp_path))
    cfg = load_config()
    return cfg, DB(cfg.db_path)


def b64(s):
    return base64.b64encode(s.encode()).decode()


def test_search_fts_and_filters(env):
    cfg, db = env
    db.insert("cmd", "git commit -m 'fix login bug'", app="bash")
    db.insert("keys", "hello world", app="code", title="main.py - VS Code")
    db.insert("frame", "Login page OCR text", app="firefox")
    assert {r["kind"] for r in db.search("login")} == {"cmd", "frame"}
    assert [r["kind"] for r in db.search("login", kinds=["cmd"])] == ["cmd"]
    assert db.search("hel")[0]["text"] == "hello world"          # prefix match
    assert db.search(None, app="vs code")[0]["kind"] == "keys"
    assert db.search("weird (chars) :*") == []                    # bad FTS syntax never raises


def test_keybuffer_backspace_enter_window_switch(env):
    cfg, db = env
    kb = KeyBuffer(cfg, db)
    w1, w2 = ("term", "bash"), ("code", "editor")
    for c in "helo":
        kb.press(c, w1)
    kb.press("backspace", w1); kb.press("l", w1); kb.press("o", w1)
    kb.press("enter", w1)
    kb.press("ctrl_l", w2); kb.press("c", w2); kb.release("ctrl_l"); kb.press("x", w2)
    kb.flush()
    rows = db.search(None, kinds=["keys"], order="asc")
    assert [r["text"] for r in rows] == ["hello", "[ctrl+c]x"]
    assert rows[1]["app"] == "code"


def test_keybuffer_excluded_and_paused(env):
    cfg, db = env
    kb = KeyBuffer(cfg, db)
    for c in "secret":
        kb.press(c, ("1Password", "vault"))
    cfg.pause_file.touch()
    for c in "paused":
        kb.press(c, ("term", "x"))
    cfg.pause_file.unlink()
    kb.flush()
    assert db.search(None, kinds=["keys"]) == []


def test_shell_parse_and_ingest(env):
    cfg, db = env
    lines = [
        f"1700000000\tbash\t0\t\t42\t{b64('/home/me')}\t{b64('ls -la')}",
        f"1700000001\tzsh\t2\t1.500\t43\t{b64('/tmp')}\t{b64('make test')}",
        f"1700000002\tzsh\t0\t0.1\t43\t{b64('/tmp')}\t{b64(' echo hidden')}",
        "garbage",
    ]
    assert parse_line(lines[1])["duration"] == 1.5
    cfg.shell_log.write_text("\n".join(lines) + "\n" + "partial-line-no-newline")
    ing = ShellIngester(cfg, db, None)
    assert ing.ingest_once() == 2
    assert ing.ingest_once() == 0                                  # offset remembered
    r = db.search("make", kinds=["cmd"])[0]
    assert r["meta"]["exit"] == 2 and r["meta"]["cwd"] == "/tmp"


def test_screen_change_detection(env):
    cfg, db = env
    rec = ScreenRecorder(cfg, db, None)
    a = Image.new("RGB", (640, 360), "white")
    b = a.copy(); b.paste((0, 0, 0), (0, 0, 200, 200))
    assert rec.changed(a) is True
    assert rec.changed(a.copy()) is False
    assert rec.changed(b) is True
    # a one-word edit in a terminal must count as a change
    from screentrail.benchmark.screens import render, screen_lines
    lines = screen_lines("terminal", seed=1)
    assert rec.changed(render("terminal", lines)) is True
    edited = [list(x) for x in lines]; edited[10] = edited[10][:-1]
    assert rec.changed(render("terminal", edited)) is True
    assert rec.changed(render("terminal", edited)) is False


def test_program_names():
    assert "claude" in program_names("node", ["node", "/usr/lib/node_modules/.bin/claude", "-p"])
    assert "aider" in program_names("python3", ["python3", "-m", "aider"])
    assert program_names("bash", ["bash", "-c", "echo claude"]) == ["bash"]
    assert "codex" in program_names("codex.exe", ["C:\\bin\\codex.exe"])


def test_parse_time():
    now = time.time()
    assert abs(parse_time("2h") - (now - 7200)) < 2
    assert parse_time("1700000000") == 1700000000.0
    assert parse_time("") is None


def test_notes_and_activity_log(env):
    from screentrail.export import activity_log
    cfg, db = env
    db.insert("cmd", "nmap -sV 10.0.0.5", ts=1000, app="bash",
              meta={"cwd": "/eng", "exit": 0, "shell": "bash", "duration": 12.0})
    db.insert("note", "initial access | WS-14", ts=1001, title="milestone",
              meta={"tag": "milestone", "by": "operator"})
    db.insert("keys", "password123", ts=1002)
    md = activity_log(db, 0, 2000)
    assert "nmap -sV 10.0.0.5" in md and "initial access \\| WS-14" in md
    assert "password123" not in md                       # keystrokes excluded by default
    csv_out = activity_log(db, 0, 2000, fmt="csv")
    assert csv_out.splitlines()[0].startswith("id,time_local,unix_ts,kind,actor")


@pytest.mark.skipif(not __import__("screentrail.ocr", fromlist=["x"]).tesseract_available(),
                    reason="tesseract not installed")
def test_ocr_band_cache():
    from screentrail.benchmark.screens import edit_lines, render, screen_lines, word_recall
    from screentrail.ocr import OcrEngine
    eng = OcrEngine()
    lines = screen_lines("webpage", seed=1)
    text, st = eng.ocr(render("webpage", lines))
    assert st["mode"] == "whole" and word_recall([w for l in lines for w in l], text) > 0.9
    _, st = eng.ocr(render("webpage", lines))
    assert st["mode"] == "cache" and st["ocr_bands"] == 0
    lines = edit_lines(lines, seed=7)
    text, st = eng.ocr(render("webpage", lines))
    assert st["mode"] == "bands" and st["ocr_bands"] <= 2
    assert word_recall([w for l in lines for w in l], text) > 0.9
