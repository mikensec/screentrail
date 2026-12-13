"""`strail-hook claude`: the command Claude Code runs on hook events.

It appends the event JSON (one line) to <home>/agent_hooks.log and exits 0 with no output,
so it can never block, slow down noticeably, or change what the agent does. The recorder
ingests the log. Imports are kept minimal for fast startup.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    try:
        source = sys.argv[1] if len(sys.argv) > 1 else "claude"
        home = Path(os.environ.get("SCREENTRAIL_HOME", Path.home() / ".screentrail")).expanduser()
        if (home / "PAUSED").exists():
            return
        raw = sys.stdin.read()
        event = json.loads(raw) if raw.strip() else {}
        event = {"_ts": time.time(), "_source": source, "_pid": os.getppid(), **event}
        home.mkdir(parents=True, exist_ok=True)
        with open(home / "agent_hooks.log", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, separators=(",", ":"), default=str) + "\n")
    except Exception:
        pass  # a logging hook must never fail the agent's tool call
    finally:
        sys.exit(0)


if __name__ == "__main__":
    main()
