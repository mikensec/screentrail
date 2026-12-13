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


def _hook(env_home, event, source="claude"):
    import json, os, subprocess, sys
    subprocess.run([sys.executable, "-m", "screentrail.agenthook", source], input=json.dumps(event),
                   text=True, check=True, env={**os.environ, "SCREENTRAIL_HOME": str(env_home)},
                   capture_output=True)


def test_agent_hooks_end_to_end(env):
    from screentrail.capture.agenthooks import AgentHookIngester
    cfg, db = env
    base = {"session_id": "s1", "cwd": "/eng", "transcript_path": "/t.jsonl"}
    events = [
        {**base, "hook_event_name": "SessionStart", "source": "startup", "model": "m"},
        {**base, "hook_event_name": "UserPromptSubmit", "prompt": "enumerate the SMB shares"},
        {**base, "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t1",
         "tool_input": {"command": "smbclient -L //10.0.0.5 -N", "description": "list"}},
        {**base, "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "t1",
         "tool_input": {"command": "smbclient -L //10.0.0.5 -N"}, "duration_ms": 812,
         "tool_response": {"stdout": "ADMIN$ Disk", "stderr": "", "interrupted": False}},
        {**base, "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t2",
         "tool_input": {"command": "nmap -p445 10.0.0.9"}},
        {**base, "hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "tool_use_id": "t2",
         "tool_input": {"command": "nmap -p445 10.0.0.9"}, "error": "Exit code 1\nfailed"},
        {**base, "hook_event_name": "PreToolUse", "tool_name": "Write", "tool_use_id": "t3",
         "tool_input": {"file_path": "/eng/notes.md", "content": "x"}},
        {**base, "hook_event_name": "SessionEnd", "reason": "prompt_input_exit"},
    ]
    for e in events:
        _hook(cfg.home, e)
    assert AgentHookIngester(cfg, db, None).ingest_once() == len(events)
    tools = {r["text"]: r["meta"] for r in db.search(None, kinds=["agent_tool"])}
    ok = tools["smbclient -L //10.0.0.5 -N"]
    assert ok["status"] == "ok" and ok["exit"] == 0 and ok["stdout"] == "ADMIN$ Disk"
    assert ok["duration_ms"] == 812 and ok["session_id"] == "s1"
    assert tools["nmap -p445 10.0.0.9"]["status"] == "failed" and tools["nmap -p445 10.0.0.9"]["exit"] == 1
    assert tools["/eng/notes.md"]["status"] == "started"
    assert db.search("SMB shares", kinds=["agent_prompt"])
    assert [r["meta"]["event"] for r in db.search(None, kinds=["agent"], order="asc")] == ["start", "stop"]
    # pausing stops the hook from writing at all
    cfg.pause_file.touch()
    _hook(cfg.home, {**base, "hook_event_name": "UserPromptSubmit", "prompt": "secret"})
    cfg.pause_file.unlink()
    assert AgentHookIngester(cfg, db, None).ingest_once() == 0


def test_hook_never_fails_on_garbage(env, tmp_path):
    import os, subprocess, sys
    r = subprocess.run([sys.executable, "-m", "screentrail.agenthook"], input="{not json",
                       text=True, capture_output=True,
                       env={**os.environ, "SCREENTRAIL_HOME": str(tmp_path / "x")})
    assert r.returncode == 0 and r.stdout == ""


def test_install_claude_settings_merges(tmp_path):
    import json
    from screentrail.capture.agenthooks import HOOK_EVENTS, install_claude
    p = tmp_path / "settings.json"
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]}
    p.write_text(json.dumps({"model": "x", "hooks": {"PreToolUse": [mine]}}))
    install_claude(p); install_claude(p)                       # idempotent
    d = json.loads(p.read_text())
    assert d["model"] == "x" and set(HOOK_EVENTS) <= set(d["hooks"])
    assert mine in d["hooks"]["PreToolUse"] and len(d["hooks"]["PreToolUse"]) == 2
    assert d["hooks"]["PostToolUse"][0]["matcher"] == "*"
    install_claude(p, uninstall=True)
    d = json.loads(p.read_text())
    assert d["hooks"] == {"PreToolUse": [mine]} and (tmp_path / "settings.json.bak").exists()


FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.mark.parametrize("agent,events", [("pi", 7), ("opencode", 6)])
def test_real_agent_hook_logs(env, agent, events):
    """Logs recorded from real pi 0.73 and opencode 1.19.6 runs (bash ok + bash failing)."""
    import shutil
    from screentrail.capture.agenthooks import AgentHookIngester
    cfg, db = env
    shutil.copy(FIXTURES / f"{agent}_hooks.jsonl", cfg.home / "agent_hooks.log")
    assert AgentHookIngester(cfg, db, None).ingest_once() == events
    tools = {r["text"]: r["meta"] for r in db.search(None, kinds=["agent_tool"])}
    ok = tools["echo screentrail-e2e-ok"]
    bad = tools["ls /nonexistent-screentrail-dir"]
    assert ok["status"] == "ok" and ok["exit"] == 0 and "screentrail-e2e-ok" in str(ok.get("output"))
    assert bad["status"] == "failed" and bad["exit"] == 2
    assert all(r["app"] == agent for r in db.search(None, kinds=["agent_tool", "agent_prompt"]))
    assert db.search("test commands", kinds=["agent_prompt"])
    assert db.search(None, kinds=["agent"])[-1]["meta"]["event"] == "start"


def test_install_file_integrations(tmp_path, monkeypatch):
    from screentrail.capture.agenthooks import install_file_integration
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    oc = install_file_integration("opencode", None)
    assert oc.endswith(".config/opencode/plugins/screentrail.js")
    assert "export default" in open(oc).read()
    pi = install_file_integration("pi", str(tmp_path / "proj"))
    assert pi.endswith("proj/.pi/extensions/screentrail.ts")
    install_file_integration("pi", str(tmp_path / "proj"), uninstall=True)
    assert not __import__("os").path.exists(pi)


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="node not installed")
def test_opencode_plugin_v2_api(env):
    import os, subprocess
    from pathlib import Path
    from screentrail.capture.agenthooks import AgentHookIngester
    cfg, db = env
    root = Path(__file__).parent.parent
    subprocess.run(["node", str(root / "tests/js/opencode_v2_harness.mjs"),
                    str(root / "screentrail/integrations/opencode.js")], check=True,
                   env={**os.environ, "SCREENTRAIL_HOME": str(cfg.home)}, capture_output=True)
    assert AgentHookIngester(cfg, db, None).ingest_once() == 6
    tools = {r["text"]: r["meta"] for r in db.search(None, kinds=["agent_tool"])}
    assert tools["nmap -sn 10.0.0.0/24"]["status"] == "ok"
    assert tools["https://example.com"]["status"] == "failed"
    assert db.search("subnet", kinds=["agent_prompt"])
