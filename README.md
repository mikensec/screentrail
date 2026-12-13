# screentrail

A local recorder for a single workstation. It captures:

- **Screen**: a screenshot every 2 s. A frame is skipped if the screen hasn't changed. Optional OCR makes on-screen text searchable.
- **Keystrokes**: typed text, grouped per focused window. Backspaces are applied, and shortcuts are logged as `[ctrl+c]`.
- **Shell commands**: from bash, zsh and PowerShell hooks, with the cwd, exit code and duration.
- **Background agents**: when Claude Code, Codex, aider, Gemini CLI, etc. start and stop, plus the commands they spawn.

- **Notes**: timestamped milestones and findings, added with `strail note` or by an agent.

Then it lets you **search** all of it, **export MP4s** of the screen, export **activity logs** (Markdown, CSV or JSONL), and query everything from an AI agent through an **MCP server**.

Red teams: see **[docs/RED_TEAM.md](docs/RED_TEAM.md)** for using it for attribution, deconfliction and report writing.

Everything stays on disk under `~/.screentrail/` (or `$SCREENTRAIL_HOME`). It has no GUI, no accounts, no audio and no models.

## Install

```bash
pip install -e .            # or: pipx install .
pip install -e '.[ocr]'     # optional OCR; also needs the tesseract binary:
                            #   apt install tesseract-ocr | brew install tesseract | choco install tesseract
```
`ffmpeg` must be on your PATH for MP4 export. If it isn't, run `pip install -e '.[ffmpeg]'` instead.

### Platform permissions
| OS | Notes |
|---|---|
| Linux | Needs **X11**: Wayland blocks global screen and key capture. |
| macOS | Grant your terminal **Screen Recording** and **Input Monitoring / Accessibility** in System Settings → Privacy & Security. |
| Windows | Works as a normal user. Use the PowerShell hook. |

## Use

```bash
strail hook --install          # adds the shell hook to ~/.bashrc or ~/.zshrc (open a new shell)
strail record                  # start recording (Ctrl+C to stop)
strail record --no-keys        # turn off any capturer: --no-screen --no-keys --no-shell --no-agents

strail status
strail search docker                     # full-text, newest first
strail search -k cmd --since 2h deploy   # kinds: frame keys cmd agent agent_cmd
strail search -k agent -k agent_cmd --since today --asc
strail search --app "VS Code" --since 30m
strail export --since 1h -o lasthour.mp4 --speed 30   # 1 hour -> 2 minutes

strail note -t milestone "initial access on WS-14"     # add a marker to the timeline
strail log --since today -f md -o activity.md          # chronological log: cmd, agent, agent_cmd, note
strail log --since 2h -k cmd -f csv                    # pick kinds and format (md, csv, jsonl)

strail pause / strail resume   # stop capturing everything instantly
strail prune --days 7          # delete old data (also runs hourly with retention_days)
strail config                  # writes ~/.screentrail/config.json with all settings
strail bench                   # measure capture, OCR and search performance on this machine
```

Run it in the background with `nohup strail record &`, a systemd user service, launchd, or Task Scheduler.

## MCP server

`strail mcp` runs an MCP server over stdio. It offers these tools: `search`, `timeline`, `shell_history`, `agent_activity`, `get_frame` (returns the screenshot image), `export_video`, `activity_log`, `add_note` and `status`.

Claude Code:
```bash
claude mcp add screentrail -- strail mcp
```
Claude Desktop / other clients (`mcpServers` config):
```json
{ "mcpServers": { "screentrail": { "command": "strail", "args": ["mcp"] } } }
```
Then ask things like *"what was I working on around 3pm?"*, *"which commands failed today?"*, *"what did the claude agent run in the last hour?"* or *"make a video of the last 20 minutes"*.

## Performance
When OCR is on, it runs on a background thread. A band cache re-reads only the parts of the screen that changed, so OCR uses about **44% of one core** while recording, against 87% for naive whole-frame OCR, with the same accuracy. Without OCR, capture uses about 1% of a core. Full numbers and methodology are in **[docs/PERFORMANCE.md](docs/PERFORMANCE.md)**.

OCR settings in config.json:
- `ocr`: `auto`, `on` or `off`
- `ocr_lang`: e.g. `eng+spa`
- `ocr_band_height`: `0` disables the band cache

## Privacy controls
- `strail pause` / `strail resume`, or delete `~/.screentrail/PAUSED`.
- `excluded_apps` in config.json: nothing is captured while one of these is focused. Password managers are excluded by default.
- Shell commands that start with a **space** are not logged.
- `retention_days` (default 30) deletes old data automatically.
- The data is plain files plus SQLite and is **not encrypted**. Keystroke logs can contain passwords typed outside excluded apps.

> Only record machines and people who know about and have agreed to it. Keystroke and screen recording of other people without consent is illegal in many places.

## How it works
```
screentrail/
  recorder.py          starts one thread per capturer
  capture/screen.py    mss screenshot -> skip if unchanged -> JPEG in frames/YYYY-MM-DD/ (+OCR)
  capture/keys.py      pynput listener -> KeyBuffer -> one "keys" event per window/line/idle
  capture/shell.py     tails ~/.screentrail/shell.log written by hooks/*.sh|ps1
  capture/agents.py    psutil poll; agents matched by program name (agent_patterns)
  capture/window.py    focused app + title (X11 / macOS / Windows)
  ocr.py               tesseract OCR: background worker, band cache, adaptive full pass
  export.py            activity log export (md/csv/jsonl)
  benchmark/           `strail bench`
  db.py                SQLite: one `events` table + FTS5 index
  video.py             ffmpeg concat -> H.264 MP4 at real timing / speed
  mcp_server.py        MCP tools
  cli.py               `strail`
```
Event kinds are `frame`, `keys`, `cmd`, `agent` (start/stop/running), `agent_cmd` and `note`.

**Known limits:**
- Agent child processes are found by polling every 2 s, so very short commands an agent runs (such as a quick `ls`) can be missed. Agents' own shell usage often also appears in `cmd`.

## Ideas for next features
- Capture an agent's exact commands (Claude Code hooks / wrapping the agent's shell) instead of polling.
- Per-app capture rules and regex redaction (API keys, card numbers).
- A local web timeline viewer.
- Encryption at rest.
- Clipboard capture.
- Run as a service via `strail service install`.
