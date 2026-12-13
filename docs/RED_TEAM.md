# screentrail for red teams

## What it is

screentrail is an **operator activity recorder**: an operator log that writes itself. It runs on the red team operator's own workstation or attack box. It records a timestamped, searchable trail of what the operator and their AI agents did during an engagement:

| Captured | Why it matters on an engagement |
|---|---|
| Every shell command, with folder, exit code and duration | The core of the operator log: what was run, from where, and whether it worked |
| AI agents (Claude Code, opencode, pi, Codex, aider, …): sessions, the prompts they were given, every tool call with result and exit code (Claude Code, opencode and pi integrations), and every process they spawned | Accountability for autonomous tooling: what the agent actually did, not just what you asked it to do |
| Screenshots (with optional OCR) | Evidence of GUI work, consoles, C2 dashboards and web apps that leave no shell history |
| Keystrokes per window | Reconstructs work typed into GUIs, RDP sessions and web consoles |
| Operator notes (`strail note`) | Milestones, findings and decisions, timestamped inline with the activity |

Everything stays local in SQLite and JPEG files. There's no cloud and no telemetry. You can search it from the command line, export it as an activity log or MP4, and query it from an AI assistant over MCP.

> **Scope:** screentrail is for recording **your own team's operator machines**, with the operators' knowledge. It is not an implant and has no stealth features. Don't install it on client or target systems, or on anyone's machine without their informed consent.

## Why record operator activity

### 1. Attribution and deconfliction
When the blue team or SOC sees something during an engagement, the first question is *"was that you?"* Answering fast and precisely stops a real incident from being dismissed as red team activity, and stops red team activity from triggering a real incident response.

```bash
# SOC: "suspicious LDAP queries against DC01 at 14:30-14:40"
strail search --since "2026-12-13 14:25" --until "2026-12-13 14:45" --asc -k cmd -k agent_cmd
strail search ldap --since today
strail log --since "2026-12-13 14:25" --until "2026-12-13 14:45" -o deconfliction-1430.md
```
If nothing in the recorded trail matches the reported activity, that is evidence it was **not** the red team. Escalate it as a potential real-world incident.

### 2. Report writing
Findings need reproducible steps, accurate timestamps and evidence. You don't have to reconstruct those from memory and scattered screenshots at the end of the engagement:

```bash
strail note -t milestone "Initial access: phishing payload executed on WS-14"
strail note -t finding "Kerberoastable svc_sql account, cracked in 20 min"

strail log --since 2026-12-01 --until 2026-12-12 -f md  -o activity-log.md    # appendix
strail log --since 2026-12-01 --until 2026-12-12 -f csv -o activity-log.csv   # spreadsheet / client
strail search --paths -k frame --app "Cobalt" --since 3h                      # find evidence screenshots
```

With the MCP server connected, an assistant can draft report sections from the record itself:
- *"Using screentrail, build the attack-path narrative for Dec 3 between initial access and domain admin. Cite event ids."*
- *"List every command run against 10.10.20.0/24 with timestamps and exit codes, as a table for the appendix."*
- *"Find the screenshot that shows the BloodHound path to DA and add a note tagging it as evidence."*

### 3. Debriefs and purple teaming
Replay what happened instead of describing it:
```bash
strail export --since "2026-12-03 13:00" --until "2026-12-03 15:00" --speed 20 -o lateral-movement.mp4
```
Pair the video with `strail log` for the same window, so defenders can match each action against their telemetry and detections.

### 4. AI agent accountability
When agents run tooling during an engagement, the operator is still responsible for what they do. With `strail agent-hook install all` (Claude Code, opencode, pi) and recording as root on Linux, screentrail captures:
- the prompt each agent session was given (`agent_prompt`)
- every tool call: the exact command, files written, URLs fetched, and status, exit code, duration and an output excerpt (`agent_tool`)
- every process the agent or its children executed, from kernel events, including commands that last milliseconds (`agent_cmd`)

```bash
strail search -k agent_prompt -k agent_tool --since today --asc   # what was asked, what was done
strail search 10.10.20 -k agent_tool -k agent_cmd                 # everything an agent ran against a subnet
strail log --since today -k agent_prompt -k agent_tool -k agent_cmd -o agent-actions.md
```
That record lets you show that agent activity stayed in scope, and explain any unexpected action.

### 5. Proof of scope and rules of engagement
A complete, timestamped trail protects the team. It shows what was **and was not** touched, when testing stopped, and that out-of-scope systems were left alone.

## Suggested engagement workflow

```bash
# one data folder per engagement keeps client data separate
export SCREENTRAIL_HOME=~/engagements/ACME-2026-12/screentrail
strail config                                   # edit retention_days, excluded_apps, ocr
strail hook --install
strail agent-hook install all                   # Claude Code, opencode, pi: log every tool call
sudo -E nohup strail record > /dev/null 2>&1 &  # root on Linux: kernel events for agent commands

strail note -t start "Engagement start, ROE v1.2, scope 10.10.0.0/16"
# ... work ...
strail pause                                    # e.g. while handling client credentials or personal tasks
strail resume
strail note -t stop "Testing window closed"

# wrap-up
strail log --since 2026-12-01 -o activity-log.md
sha256sum activity-log.md > activity-log.md.sha256   # integrity for the deliverable
```

## Handling the data
The recording **will** contain sensitive client data, such as hostnames, credentials, hashes and screenshots of client systems. Treat it as engagement data:
- Keep it on an encrypted disk. screentrail doesn't encrypt at rest yet.
- Set `retention_days` to match your contract's data-destruction terms. Delete the engagement folder at closeout.
- Add password managers, vaults and personal apps to `excluded_apps`. Use `strail pause` around anything that shouldn't be kept.
- Start a shell command with a space to keep it out of the log.

## Known gaps (current version)
- **Agent commands without root:** without root, or on macOS and Windows, spawned processes are polled every 2 s and short commands can be missed. Agent integrations still record every tool call for Claude Code, opencode and pi. Commands from your own shells are always captured through the shell hook.
- **Agents without hooks:** for agents that have no hook integration yet, only spawned processes are recorded, not file edits or web requests.
- **Network sessions aren't recorded:** commands typed inside SSH or RDP sessions are captured only as keystrokes and screenshots on the operator machine, not by a shell hook on the remote host.
- **Timestamps:** these come from the operator machine's clock. Keep it NTP-synced, and record the time zone in your report, so the log lines up with defender telemetry.
