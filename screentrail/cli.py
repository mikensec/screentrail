"""strail — command line interface."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from .config import load_config, write_default_config
from .db import DB, KINDS
from .timeutil import fmt_ts, parse_time

RC_FILES = {"bash": "~/.bashrc", "zsh": "~/.zshrc"}


def cmd_record(args, cfg):
    from .recorder import record
    record(cfg, screen=not args.no_screen, keys=not args.no_keys, shell=not args.no_shell,
           agents=not args.no_agents)


def cmd_search(args, cfg):
    db = DB(cfg.db_path)
    rows = db.search(" ".join(args.query) or None, kinds=args.kind, since=parse_time(args.since),
                     until=parse_time(args.until), app=args.app, limit=args.limit,
                     order="asc" if args.asc else "desc")
    if args.json:
        print(json.dumps(rows, indent=2, default=str))
        return
    for r in rows:
        text = (r.get("snippet") or r.get("text") or "").replace("\n", " ⏎ ")
        extra = ""
        m = r["meta"]
        if r["kind"] == "cmd":
            extra = f" (exit {m.get('exit')}, {m.get('cwd')})"
        elif r["kind"] == "agent":
            extra = f" [{m.get('event')}]"
        elif r["kind"] == "agent_tool":
            extra = f" [{m.get('tool')}: {m.get('status')}" + \
                (f", exit {m['exit']}" if m.get("exit") is not None else "") + "]"
        where = r["app"] or ""
        if r["kind"] in ("frame", "keys") and r["title"]:
            where += f" — {r['title'][:50]}"
        print(f"#{r['id']:<7} {fmt_ts(r['ts'])}  {r['kind']:<12} {where[:60]:<60} {text[:140]}{extra}")
        if r["kind"] == "frame" and args.paths:
            print(f"         {r['path']}")
    if not rows:
        print("no results")


def cmd_export(args, cfg):
    from .video import export_mp4
    out = args.output or f"screentrail_{datetime.now():%Y%m%d_%H%M%S}.mp4"
    res = export_mp4(DB(cfg.db_path), out, since=parse_time(args.since), until=parse_time(args.until),
                     speed=args.speed, fps=args.fps, width=args.width)
    print(f"wrote {res['output']}  ({res['frames']} frames, {fmt_ts(res['start_ts'])} → "
          f"{fmt_ts(res['end_ts'])}, {res['size_bytes'] / 1e6:.1f} MB)")


def cmd_status(args, cfg):
    from .recorder import running_pid
    s = DB(cfg.db_path).stats()
    pid = running_pid(cfg)
    print(f"recorder : {'running (pid %d)' % pid if pid else 'stopped'}"
          f"{'  [PAUSED]' if cfg.is_paused() else ''}")
    print(f"data dir : {cfg.home}")
    print(f"range    : {fmt_ts(s['first_ts'])} → {fmt_ts(s['last_ts'])}")
    for k in KINDS:
        print(f"  {k:<12}: {s['counts'].get(k, 0)}")


def cmd_pause(args, cfg):
    cfg.pause_file.touch()
    print("paused (nothing is captured until `strail resume`)")


def cmd_resume(args, cfg):
    cfg.pause_file.unlink(missing_ok=True)
    print("resumed")


def cmd_hook(args, cfg):
    from .capture.shell import hook_script
    shell = args.shell or Path(os.environ.get("SHELL", "bash")).name
    if shell in ("pwsh", "powershell"):
        shell = "powershell"
    if shell not in ("bash", "zsh", "powershell"):
        sys.exit(f"unsupported shell: {shell} (bash, zsh, powershell)")
    if not args.install:
        print(hook_script(shell))
        return
    if shell == "powershell":
        sys.exit("for PowerShell add this line to $PROFILE:  strail hook powershell | Out-String | Invoke-Expression")
    rc = Path(RC_FILES[shell]).expanduser()
    line = f'eval "$(strail hook {shell})"  # screentrail'
    if rc.exists() and "# screentrail" in rc.read_text():
        print(f"already installed in {rc}")
        return
    with open(rc, "a") as f:
        f.write(f"\n{line}\n")
    print(f"added to {rc}; open a new shell (or `source {RC_FILES[shell]}`)")


def cmd_agent_hook(args, cfg):
    from .capture.agenthooks import install_claude, install_file_integration
    agents = ["claude", "opencode", "pi"] if args.agent == "all" else [args.agent]
    for agent in agents:
        if agent == "claude":
            target = Path(args.project).expanduser() / ".claude" / "settings.local.json" \
                if args.project else Path("~/.claude/settings.json")
            path = install_claude(target, uninstall=args.uninstall)
        else:
            path = install_file_integration(agent, args.project, uninstall=args.uninstall)
        if args.uninstall:
            print(f"{agent}: removed screentrail integration from {path}")
        else:
            print(f"{agent}: installed {path}")
    if not args.uninstall:
        print("New agent sessions now log every tool call, prompt and session start/end.")


def cmd_mcp(args, cfg):
    from .mcp_server import main
    main()


def cmd_prune(args, cfg):
    from .recorder import prune
    if args.days is not None:
        cfg.retention_days = args.days
    print(f"removed {prune(cfg, DB(cfg.db_path))} frames older than {cfg.retention_days} days")


def cmd_note(args, cfg):
    text = " ".join(args.text)
    eid = DB(cfg.db_path).insert("note", text, app="operator", title=args.tag or "",
                                 meta={"tag": args.tag or "", "by": "operator"})
    print(f"note #{eid} saved")


def cmd_log(args, cfg):
    from .export import activity_log
    text = activity_log(DB(cfg.db_path), parse_time(args.since), parse_time(args.until),
                        kinds=args.kind, fmt=args.format)
    if args.output:
        Path(args.output).write_text(text)
        print(f"wrote {args.output}")
    else:
        print(text)


def cmd_bench(args, cfg):
    from .benchmark.run import main as bench
    print(bench(quick=args.quick))


def cmd_config(args, cfg):
    print(write_default_config())


def main(argv=None):
    p = argparse.ArgumentParser(prog="strail", description="Record screen, keys, shell and agents.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="start recording (foreground; Ctrl+C to stop)")
    for x in ("screen", "keys", "shell", "agents"):
        r.add_argument(f"--no-{x}", action="store_true", help=f"don't record {x}")
    r.set_defaults(fn=cmd_record)

    s = sub.add_parser("search", help="search recorded activity")
    s.add_argument("query", nargs="*")
    s.add_argument("-k", "--kind", action="append", choices=KINDS)
    s.add_argument("--since", help="e.g. 30m, 2h, 1d, today, 2026-12-13T09:00")
    s.add_argument("--until")
    s.add_argument("--app", help="app name or window title contains")
    s.add_argument("-n", "--limit", type=int, default=30)
    s.add_argument("--asc", action="store_true", help="oldest first")
    s.add_argument("--paths", action="store_true", help="show screenshot file paths")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)

    e = sub.add_parser("export", help="render screenshots to an MP4")
    e.add_argument("--since", required=True)
    e.add_argument("--until", default="now")
    e.add_argument("-o", "--output")
    e.add_argument("--speed", type=float, default=1.0, help="playback speed-up (default 1 = real time)")
    e.add_argument("--fps", type=int, default=10)
    e.add_argument("--width", type=int, help="output width in px")
    e.set_defaults(fn=cmd_export)

    sub.add_parser("status", help="show what has been recorded").set_defaults(fn=cmd_status)
    sub.add_parser("pause", help="pause all capture").set_defaults(fn=cmd_pause)
    sub.add_parser("resume", help="resume capture").set_defaults(fn=cmd_resume)

    h = sub.add_parser("hook", help="print (or --install) the shell hook")
    h.add_argument("shell", nargs="?", choices=["bash", "zsh", "powershell", "pwsh"])
    h.add_argument("--install", action="store_true", help="append to ~/.bashrc or ~/.zshrc")
    h.set_defaults(fn=cmd_hook)

    ah = sub.add_parser("agent-hook", help="log every tool call an agent makes "
                                           "(Claude Code, opencode, pi)")
    ah.add_argument("action", choices=["install"])
    ah.add_argument("agent", nargs="?", default="claude", choices=["claude", "opencode", "pi", "all"])
    ah.add_argument("--project", help="install into one project directory instead of globally")
    ah.add_argument("--uninstall", action="store_true")
    ah.set_defaults(fn=cmd_agent_hook)

    sub.add_parser("mcp", help="run the MCP server on stdio").set_defaults(fn=cmd_mcp)

    pr = sub.add_parser("prune", help="delete data older than retention_days")
    pr.add_argument("--days", type=int)
    pr.set_defaults(fn=cmd_prune)

    n = sub.add_parser("note", help="add a timestamped note/milestone to the timeline")
    n.add_argument("text", nargs="+")
    n.add_argument("-t", "--tag", help="short label, e.g. milestone, finding, deconfliction")
    n.set_defaults(fn=cmd_note)

    lg = sub.add_parser("log", help="export a chronological activity log (md/csv/jsonl)")
    lg.add_argument("--since", required=True)
    lg.add_argument("--until", default="now")
    lg.add_argument("-k", "--kind", action="append", choices=KINDS,
                    help="default: cmd, agent, agent_cmd, note")
    lg.add_argument("-f", "--format", choices=["md", "csv", "jsonl"], default="md")
    lg.add_argument("-o", "--output")
    lg.set_defaults(fn=cmd_log)

    b = sub.add_parser("bench", help="measure capture/OCR/search performance on this machine")
    b.add_argument("--quick", action="store_true", help="shorter run")
    b.set_defaults(fn=cmd_bench)

    sub.add_parser("config", help="write default config.json and print its path").set_defaults(fn=cmd_config)

    args = p.parse_args(argv)
    if args.cmd != "mcp":  # stdout belongs to the MCP protocol
        logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        args.fn(args, load_config())
    except (ValueError, RuntimeError) as ex:
        sys.exit(f"error: {ex}")


if __name__ == "__main__":
    main()
