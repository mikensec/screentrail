"""Ingests agent hook events (Claude Code) written by `strail-hook` into the database.

Event mapping:
  SessionStart / SessionEnd   -> kind "agent" (event start/stop, source "hook")
  UserPromptSubmit            -> kind "agent_prompt" (the prompt the agent was given)
  PreToolUse                  -> kind "agent_tool" (status "started")
  PostToolUse                 -> same event updated: status "ok", duration, output excerpt
  PostToolUseFailure          -> same event updated: status "failed"/"interrupted", exit code
  SubagentStop                -> kind "agent" (event "subagent_stop")
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .tail import TailIngester

HOOK_EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
               "PostToolUseFailure", "SubagentStop", "SessionEnd"]
TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
_EXIT = re.compile(r"exit(?:ed with)?(?: status| code)[:\s]+(-?\d+)", re.I)
INTEGRATIONS = ("claude", "opencode", "pi")


def summarize_tool(tool: str, inp: dict) -> str:
    """One searchable line describing what the tool call did (works across agents:
    Claude Code uses file_path, opencode filePath, pi path)."""
    if not isinstance(inp, dict):
        return str(inp)[:2000]
    if isinstance(inp.get("command"), str):
        return inp["command"]
    for key in ("file_path", "filePath", "notebook_path", "path"):
        if isinstance(inp.get(key), str) and not inp.get("pattern"):
            return inp[key]
    if inp.get("pattern"):
        return " ".join(str(x) for x in (inp.get("pattern"), inp.get("path")) if x)
    if inp.get("url"):
        return inp["url"] + (f"  ({str(inp['prompt'])[:200]})" if inp.get("prompt") else "")
    if inp.get("query"):
        return str(inp["query"])
    if tool.lower() in ("agent", "task"):
        return f"{inp.get('description', '')}: {str(inp.get('prompt', ''))[:500]}"
    return json.dumps(inp, ensure_ascii=False, default=str)[:2000]


def _output_excerpt(resp, limit: int) -> dict:
    if limit <= 0 or resp is None:
        return {}
    if isinstance(resp, dict):
        out = {k: str(resp[k])[:limit] for k in ("stdout", "stderr") if resp.get(k)}
        if resp.get("interrupted"):
            out["interrupted"] = True
        if out or "stdout" in resp:
            return out
    text = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False, default=str)
    return {"output": text[:limit]}


class AgentHookIngester(TailIngester):
    state_key, name = "agent_hooks_offset", "agent hooks"

    @property
    def path(self) -> Path:
        return self.cfg.home / "agent_hooks.log"

    def handle(self, line: str) -> bool:
        ev = json.loads(line)
        name = ev.get("hook_event_name", "")
        agent = ev.get("_source", "agent")
        ts, cwd, session = ev.get("_ts"), ev.get("cwd", ""), ev.get("session_id", "")
        base = {"source": "hook", "session_id": session, "cwd": cwd, "agent": agent,
                "agent_pid": ev.get("_pid")}
        limit = int(getattr(self.cfg, "agent_hook_output_chars", 2000))

        if name in TOOL_EVENTS:
            tool = ev.get("tool_name", "")
            tool_id = ev.get("tool_use_id", "")
            text = summarize_tool(tool, ev.get("tool_input", {}))
            existing = self.db.find_by_meta("agent_tool", "tool_use_id", tool_id) if tool_id else None
            if existing and existing["meta"].get("session_id") not in ("", session, None):
                existing = None   # same id from a different session: not the same call
            meta = existing["meta"] if existing else {**base, "tool": tool, "tool_use_id": tool_id,
                                                      "status": "started"}
            if ev.get("mcp_server"):
                meta["mcp_server"] = ev["mcp_server"]
            if name == "PostToolUse":
                meta["status"] = "ok"
                meta.update(_output_excerpt(ev.get("tool_response"), limit))
            elif name == "PostToolUseFailure":
                err = str(ev.get("error", ""))
                meta["status"] = "interrupted" if ev.get("is_interrupt") else "failed"
                meta["error"] = err[:limit]
                m = _EXIT.search(err)
                if m:
                    meta["exit"] = int(m.group(1))
            if ev.get("duration_ms") is not None:
                meta["duration_ms"] = ev["duration_ms"]
            if ev.get("agent_name"):
                meta["agent_name"] = ev["agent_name"]
            if isinstance(ev.get("exit_code"), int):
                meta["exit"] = ev["exit_code"]
            if name != "PreToolUse" and tool.lower() == "bash" and meta.get("exit") is None:
                meta["exit"] = 0 if meta["status"] == "ok" else None
            if meta.get("status") == "ok" and meta.get("exit") not in (0, None):
                meta["status"] = "failed"   # e.g. opencode reports a non-zero bash exit as completed
            if existing:
                self.db.update_meta(existing["id"], meta)
            else:
                self.db.insert("agent_tool", text, ts=ts, app=agent, title=tool, meta=meta)
            return True
        if name == "UserPromptSubmit":
            self.db.insert("agent_prompt", ev.get("prompt", ""), ts=ts, app=agent,
                           title=ev.get("session_title", "") or cwd, meta=base)
            return True
        if name in ("SessionStart", "SessionEnd", "SubagentStop"):
            event = {"SessionStart": "start", "SessionEnd": "stop",
                     "SubagentStop": "subagent_stop"}[name]
            meta = {**base, "event": event}
            for k in ("source", "reason", "model", "agent_type", "agent_id", "session_title"):
                if ev.get(k):
                    meta["session_" + k if k == "source" else k] = ev[k]
            text = f"{agent} session {event}" + (f" ({ev.get('reason') or ev.get('source')})"
                                                 if ev.get("reason") or ev.get("source") else "")
            if name == "SubagentStop":
                text = f"subagent {ev.get('agent_type', '')} finished: " \
                       f"{str(ev.get('last_assistant_message', ''))[:1000]}"
            self.db.insert("agent", text, ts=ts, app=agent, title=cwd, meta=meta)
            return True
        return False


# ---------- installing integrations ----------

def _integration_source(name: str) -> str:
    from importlib import resources
    return resources.files("screentrail.integrations").joinpath(name).read_text()


def install_file_integration(agent: str, project: str | None, uninstall: bool = False) -> str:
    """opencode: a plugin file in ~/.config/opencode/plugins/ (or <project>/.opencode/plugins/).
    pi: an extension file in ~/.pi/agent/extensions/ (or <project>/.pi/extensions/)."""
    import os
    if agent == "opencode":
        if project:
            folder = Path(project).expanduser() / ".opencode" / "plugins"
        else:
            base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
            folder = base / "opencode" / "plugins"
        src, dest = "opencode.js", folder / "screentrail.js"
    elif agent == "pi":
        folder = (Path(project).expanduser() / ".pi" / "extensions") if project \
            else Path.home() / ".pi" / "agent" / "extensions"
        src, dest = "pi.ts", folder / "screentrail.ts"
    else:
        raise ValueError(f"unknown agent: {agent}")
    if uninstall:
        dest.unlink(missing_ok=True)
        return str(dest)
    folder.mkdir(parents=True, exist_ok=True)
    dest.write_text(_integration_source(src))
    return str(dest)


# ---------- Claude Code settings ----------

def hook_command() -> str:
    exe = shutil.which("strail-hook")
    return f'"{exe}" claude' if exe else "strail-hook claude"


def _is_ours(handler: dict) -> bool:
    return "strail-hook" in str(handler.get("command", ""))


def install_claude(settings_path: Path, uninstall: bool = False) -> str:
    settings_path = settings_path.expanduser()
    data = json.loads(settings_path.read_text()) if settings_path.exists() and \
        settings_path.read_text().strip() else {}
    if settings_path.exists():
        shutil.copy2(settings_path, settings_path.with_name(settings_path.name + ".bak"))
    hooks = data.setdefault("hooks", {})
    # remove previous screentrail handlers, keep everything else untouched
    for event in list(hooks):
        groups = []
        for group in hooks[event]:
            kept = [h for h in group.get("hooks", []) if not _is_ours(h)]
            if kept:
                groups.append({**group, "hooks": kept})
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not uninstall:
        cmd = hook_command()
        for event in HOOK_EVENTS:
            group = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
            if event in TOOL_EVENTS:
                group = {"matcher": "*", **group}
            hooks.setdefault(event, []).append(group)
    if not hooks:
        data.pop("hooks")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2) + "\n")
    return str(settings_path)
