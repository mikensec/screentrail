# screentrail

[![tests](https://github.com/mikensec/screentrail/actions/workflows/tests.yml/badge.svg)](https://github.com/mikensec/screentrail/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A local recorder for a single workstation. It records what the operator and their AI agents do:

- **Screen**: a screenshot every 2 s. A frame is skipped if the screen hasn't changed. Optional OCR makes on-screen text searchable.
- **Keystrokes**: typed text, grouped per focused window. Backspaces are applied, and shortcuts are logged as `[ctrl+c]`.
- **Shell commands**: from bash, zsh and PowerShell hooks, with the cwd, exit code and duration.
- **AI agents**:
  - Agent sessions starting and stopping.
  - **Every process an agent spawns.** As root on Linux this comes from kernel process events, so even millisecond-long commands are seen.
  - **Every tool call** made by Claude Code, opencode or pi, through their hook and plugin systems: the exact command, the files edited, the URLs fetched, status and exit code, duration and an output excerpt.
  - The **prompts** agents were given.
- **Notes**: timestamped milestones and findings, added with `strail note` or by an agent.

Then you can **search** everything, **export MP4s** of the screen, export **activity logs** (Markdown, CSV or JSONL), and query it all from an AI agent through an **MCP server**.

Everything stays on disk under `~/.screentrail/` (or `$SCREENTRAIL_HOME`). It has no GUI, no accounts, no cloud, no audio and no models.

**Red teams:** see **[docs/RED_TEAM.md](docs/RED_TEAM.md)** for attribution, deconfliction and report writing.

## Install

```bash
git clone https://github.com/mikensec/screentrail && cd screentrail
pip install -e .            # or: pipx install .
pip install -e '.[ocr]'     # optional OCR; also needs the tesseract binary:
                            #   apt install tesseract-ocr | brew install tesseract | choco install tesseract
```
`ffmpeg` must be on your PATH for MP4 export. If it isn't, run `pip install -e '.[ffmpeg]'` instead. Requires Python 3.10+.

### Platform notes
| OS | Notes |
|---|---|
| Linux | Needs **X11**: Wayland blocks global screen and key capture. Run as **root** (or with CAP_NET_ADMIN) to use kernel process events for agent commands; otherwise it falls back to polling. |
| macOS | Grant your terminal **Screen Recording** and **Input Monitoring / Accessibility** in System Settings → Privacy & Security. Agent commands are polled. |
| Windows | Works as a normal user. Use the PowerShell hook. Agent commands are polled. |

## Quick start

```bash
strail hook --install          # shell hook in ~/.bashrc or ~/.zshrc (open a new shell)
strail agent-hook install all  # log agent tool calls: Claude Code, opencode and pi (optional)
strail record                  # start recording (Ctrl+C to stop)
```

## Commands

```bash
strail record                  # all capturers; turn any off: --no-screen --no-keys --no-shell --no-agents
strail status

strail search docker                          # full-text search, newest first
strail search -k cmd --since 2h deploy        # filter by kind and time
strail search -k agent_tool --since today     # every tool call your agents made today
strail search --app "VS Code" --since 30m

strail note -t milestone "initial access on WS-14"   # marker in the timeline
strail log --since today -o activity.md              # chronological log (md | csv | jsonl)
strail export --since 1h -o lasthour.mp4 --speed 30  # 1 hour -> 2 minutes of video

strail pause / strail resume   # stop / restart all capture instantly (also stops agent hooks)
strail prune --days 7          # delete old data (also runs hourly with retention_days)
strail config                  # writes ~/.screentrail/config.json with all settings
strail bench                   # measure capture, OCR and search performance on this machine
```

Times accept `30m`, `2h`, `3d`, `today`, `yesterday`, or ISO times like `2026-12-13 14:30`.

Event kinds:

| kind | what it is |
|---|---|
| `frame` | a screenshot, plus OCR text |
| `keys` | typed text |
| `cmd` | a shell command you ran |
| `agent` | an agent process or session starting or stopping |
| `agent_cmd` | a process an agent spawned |
| `agent_tool` | an agent tool call (from hooks) |
| `agent_prompt` | a prompt given to an agent |
| `note` | an operator or agent note |

Run it in the background with `nohup strail record &`, a systemd user service, launchd, or Task Scheduler.

## Recording AI agents

screentrail has three layers. Use the ones that fit your setup.

| Layer | What it records | Works with | Gaps |
|---|---|---|---|
| **Process watcher** | Agent start and stop, and every process the agent spawns, with command line and cwd | Any agent whose program name matches `agent_patterns` | Polling mode (non-root, macOS, Windows) can miss commands shorter than 2 s |
| **Kernel process events** (Linux, root) | Every exec by an agent or its descendants, the instant it happens (measured: 50 of 50 millisecond-long commands, against 0 of 50 when polling) | Any agent | Linux only. A process that exits before its details can be read is counted but not recorded |
| **Agent integrations** | Every tool call with exact input, status, exit code, duration and output excerpt, plus prompts and session start/end. This includes tools that start no process (file edits, web fetches, MCP calls) | Claude Code, opencode, pi (`strail agent-hook install …`) | Needs an agent with a hook or plugin system |

Set `agents_backend` in config.json to `auto` (the default: kernel events when allowed, otherwise polling), `kernel` or `poll`.

`agent_patterns` are regexes matched against each process's *program name*: the executable, or the script an interpreter runs, so `node /usr/bin/claude` and `python -m aider` match. The defaults cover claude, codex, aider, gemini, cursor-agent, opencode, goose, amp, copilot and pi. Add your own in config.json.

### Agent integrations

```bash
strail agent-hook install claude      # Claude Code: hooks in ~/.claude/settings.json
strail agent-hook install opencode    # opencode:    plugin  ~/.config/opencode/plugins/screentrail.js
strail agent-hook install pi          # pi:          extension ~/.pi/agent/extensions/screentrail.ts
strail agent-hook install all         # all three
strail agent-hook install pi --project ~/work/acme   # one project only
strail agent-hook install opencode --uninstall
```

| Agent | How | Tested with |
|---|---|---|
| Claude Code | Command hooks (`strail-hook`) merged into your settings, leaving your other hooks untouched | the documented hook format |
| opencode | One plugin file covering both the V1 plugin API (opencode ≥ 1.18.29) and the V2 API | real opencode 1.19.6 run. The V2 API was tested through a harness, because no V2 release was available on npm |
| pi | Extension using `session_start`, `input`, `tool_execution_start/end` and `user_bash` (your own `!` commands) | real pi 0.73 run |

The opencode and pi integrations append straight to screentrail's log file, with no extra process per tool call. They honour `strail pause` and never block or change a tool call. The real runs used a fake model server; the logs they produced are in `tests/fixtures/`.

### Other agents (VS Code, Cursor, Codex, …)
- **Process watcher, screen, keys and shell capture** work with any agent. CLI agents are matched by program name. For editor-based agents (VS Code Copilot, Cline, Cursor), commands they run in the editor's terminal are captured by the shell hook, if that terminal loads your `~/.bashrc` / `~/.zshrc`. Matching the editor itself (e.g. `^code$`) would also attribute your own terminal commands to the "agent", so that isn't a default.
- **MCP server**: any MCP-capable client (VS Code, Cursor, Claude Desktop, …) can use `strail mcp`.
- **Write your own integration**: append one JSON object per line to `~/.screentrail/agent_hooks.log`, or pipe it to `strail-hook <agent-name>`:
  ```json
  {"_source": "myagent", "hook_event_name": "PreToolUse", "session_id": "…", "cwd": "/path",
   "tool_name": "bash", "tool_use_id": "id-1", "tool_input": {"command": "ls -la"}}
  ```
  `hook_event_name` is one of:
  - `SessionStart`
  - `UserPromptSubmit`, with `prompt`
  - `PreToolUse`
  - `PostToolUse`, with `tool_response`, `duration_ms` and optional `exit_code`
  - `PostToolUseFailure`, with `error` and `is_interrupt`
  - `SessionEnd`

  `screentrail/integrations/` has working examples.

## MCP server

`strail mcp` runs an MCP server over stdio. It offers these tools:

| tool | what it does |
|---|---|
| `search` | full-text search over everything recorded |
| `timeline` | events in a time window, in order |
| `shell_history` | your shell commands, filterable |
| `agent_activity` | sessions, prompts, tool calls and spawned commands |
| `get_frame` | returns a screenshot image |
| `export_video` | renders an MP4 |
| `activity_log` | exports Markdown, CSV or JSONL |
| `add_note` | writes a note into the timeline |
| `status` | recorder state and event counts |

```bash
claude mcp add screentrail -- strail mcp          # Claude Code
```
```json
{ "mcpServers": { "screentrail": { "command": "strail", "args": ["mcp"] } } }
```
Then ask things like *"what was I working on around 3pm?"*, *"which commands failed today?"*, *"what did the agent run in the last hour and did any of it fail?"* or *"make a video of the last 20 minutes"*.

## Performance
When OCR is on, it runs on a background thread. A band cache re-reads only the parts of the screen that changed, so OCR uses about **44% of one core** while recording, against 87% for naive whole-frame OCR, with the same accuracy. Without OCR, capture uses about 1% of a core. An agent hook call takes about 25 ms. Full numbers and methodology are in **[docs/PERFORMANCE.md](docs/PERFORMANCE.md)**.

OCR settings in config.json:
- `ocr`: `auto`, `on` or `off`
- `ocr_lang`: e.g. `eng+spa`
- `ocr_band_height`: `0` disables the band cache

## Privacy and safety
- `strail pause` / `strail resume`: nothing is captured while paused, including agent hooks.
- `excluded_apps`: nothing is captured while one of these apps is focused. Password managers are excluded by default.
- Shell commands that start with a **space** are not logged.
- `agent_hook_output_chars` (default 2000) caps how much tool output is kept. Set it to `0` to keep none.
- `retention_days` (default 30) deletes old data automatically.
- The data is plain files plus SQLite and is **not encrypted**. Recordings can contain passwords, keys and other sensitive data. Keep them on an encrypted disk.

> Only record machines and people who know about and have agreed to it. Recording other people's screens or keystrokes without consent is illegal in many places. screentrail has no stealth features and isn't meant to be hidden.

## How it works
```
screentrail/
  recorder.py            starts one thread per capturer
  capture/screen.py      mss screenshot -> skip if unchanged (1/4-res diff) -> JPEG in frames/YYYY-MM-DD/
  capture/keys.py        pynput listener -> KeyBuffer -> one "keys" event per window/line/idle
  capture/shell.py       ingests shell.log written by hooks/*.sh|ps1
  capture/agents.py      agent detection by program name; spawned processes via kernel events or polling
  capture/procevents.py  Linux netlink proc connector (fork/exec/exit events)
  capture/agenthooks.py  ingests agent_hooks.log; Claude Code settings installer
  agenthook.py           `strail-hook`: the tiny command agents call on every hook event
  integrations/          opencode plugin (opencode.js) and pi extension (pi.ts)
  capture/window.py      focused app + title (X11 / macOS / Windows)
  ocr.py                 tesseract OCR: background worker, band cache, adaptive full pass
  db.py                  SQLite: one `events` table + FTS5 index
  video.py               ffmpeg concat -> H.264 MP4
  export.py              activity log (md/csv/jsonl)
  mcp_server.py          MCP tools
  cli.py                 `strail`
  benchmark/             `strail bench`
```

## Development
```bash
pip install -e '.[ocr,dev]'
pytest -q
```

## Roadmap
- More agent integrations (Codex, Gemini CLI, aider, …).
- Kernel-level process events on macOS (Endpoint Security) and Windows (ETW).
- Regex redaction (API keys, card numbers) and per-app capture rules.
- A local web timeline viewer.
- Encryption at rest.
- Clipboard capture.
- `strail service install` (systemd / launchd / Task Scheduler).

## License
[MIT](LICENSE)
