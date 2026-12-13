// screentrail plugin for opencode: logs sessions, prompts and every tool call
// (input, status, duration, output excerpt) to screentrail's agent hook log.
// Works with the V1 plugin API (opencode >= 1.18.29) and the V2 API.
// Installed by: strail agent-hook install opencode
// It only appends to a local file; it never blocks, modifies or fails a tool call.
import { appendFileSync, existsSync, mkdirSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const HOME = process.env.SCREENTRAIL_HOME || join(homedir(), ".screentrail")
const LOG = join(HOME, "agent_hooks.log")
const MAX = 4000

function write(event) {
  try {
    if (existsSync(join(HOME, "PAUSED"))) return
    mkdirSync(HOME, { recursive: true })
    const line = JSON.stringify({ _ts: Date.now() / 1000, _source: "opencode", _pid: process.pid, ...event })
    appendFileSync(LOG, line + "\n")
  } catch {}
}

const text = (v) => {
  if (v == null) return ""
  if (typeof v === "string") return v.slice(0, MAX)
  try { return JSON.stringify(v).slice(0, MAX) } catch { return String(v).slice(0, MAX) }
}

const exitCode = (meta) => {
  const v = meta && (meta.exit ?? meta.exitCode ?? meta.exit_code)
  return typeof v === "number" ? v : undefined
}

const starts = new Map() // callID -> start time (ms), to compute durations
const finished = new Set()

function before(sessionID, callID, tool, input, cwd, agent) {
  starts.set(callID, Date.now())
  write({ hook_event_name: "PreToolUse", session_id: sessionID, cwd, tool_name: tool,
          tool_use_id: callID, tool_input: input, agent_name: agent })
}

function after(sessionID, callID, tool, input, cwd, ok, output, error, meta, durationMs) {
  if (finished.has(callID)) return
  finished.add(callID)
  if (finished.size > 5000) finished.clear()
  const start = starts.get(callID)
  starts.delete(callID)
  const duration_ms = durationMs ?? (start ? Date.now() - start : undefined)
  const base = { session_id: sessionID, cwd, tool_name: tool, tool_use_id: callID, tool_input: input,
                 duration_ms, exit_code: exitCode(meta) }
  if (ok) write({ hook_event_name: "PostToolUse", ...base, tool_response: { output: text(output) } })
  else write({ hook_event_name: "PostToolUseFailure", ...base, error: text(error) })
}

function sessionEvent(type, info, cwd) {
  if (!info) return
  if (type === "session.created")
    write({ hook_event_name: "SessionStart", session_id: info.id, cwd: info.directory || cwd,
            source: info.parentID ? "subagent" : "startup", session_title: info.title })
  else if (type === "session.deleted")
    write({ hook_event_name: "SessionEnd", session_id: info.id, cwd: info.directory || cwd, reason: "deleted" })
}

const promptText = (parts) =>
  (parts || []).filter((p) => p && p.type === "text" && !p.synthetic).map((p) => p.text).join("\n")

export default {
  id: "screentrail",

  // ---------- V2 API ----------
  async setup(ctx) {
    const cwd = (ctx.location && ctx.location.directory) || process.cwd()
    await ctx.tool.hook("execute.before", (e) => {
      try { before(e.sessionID, e.id, e.tool, e.input, cwd, e.agent) } catch {}
    })
    await ctx.tool.hook("execute.after", (e) => {
      try {
        const r = e.result || {}
        after(e.sessionID, e.id, e.tool, e.input, cwd, e.status === "completed",
              r.output ?? r, e.error && (e.error.message ?? e.error), r.metadata)
      } catch {}
    })
    await ctx.session.hook("prompt", (e) => {
      try {
        write({ hook_event_name: "UserPromptSubmit", session_id: e.sessionID, cwd,
                prompt: (e.prompt && e.prompt.text) || "" })
      } catch {}
    })
    const controller = new AbortController()
    void (async () => {
      try {
        for await (const ev of ctx.event.subscribe({ signal: controller.signal })) {
          const p = ev.properties || ev.data || {}
          sessionEvent(ev.type, p.info || p.session, cwd)
        }
      } catch {}
    })()
    return () => controller.abort()
  },

  // ---------- V1 API ----------
  async server({ directory }) {
    const cwd = directory || process.cwd()
    return {
      "tool.execute.before": async (input, output) => {
        try { before(input.sessionID, input.callID, input.tool, output.args, cwd) } catch {}
      },
      // completed and failed calls both arrive as tool parts on the event stream
      event: async ({ event }) => {
        try {
          const p = event.properties || {}
          if (event.type === "message.part.updated" && p.part && p.part.type === "tool") {
            const part = p.part, st = part.state || {}
            if (st.status === "completed" || st.status === "error") {
              const t = st.time || {}
              after(part.sessionID, part.callID, part.tool, st.input, cwd, st.status === "completed",
                    st.output, st.error, st.metadata, t.end && t.start ? t.end - t.start : undefined)
            }
          } else sessionEvent(event.type, p.info, cwd)
        } catch {}
      },
      "chat.message": async (input, output) => {
        try {
          const prompt = promptText(output && output.parts)
          if (prompt) write({ hook_event_name: "UserPromptSubmit", session_id: input.sessionID, cwd, prompt })
        } catch {}
      },
    }
  },
}
