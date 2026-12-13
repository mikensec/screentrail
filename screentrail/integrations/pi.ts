// screentrail extension for pi: logs sessions, prompts and every tool call
// (input, status, duration, output excerpt) to screentrail's agent hook log.
// Installed by: strail agent-hook install pi
// It only appends to a local file; it never blocks, modifies or fails a tool call.
import { appendFileSync, existsSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const HOME = process.env.SCREENTRAIL_HOME || join(homedir(), ".screentrail");
const LOG = join(HOME, "agent_hooks.log");
const MAX = 4000;

function write(event: Record<string, unknown>): void {
  try {
    if (existsSync(join(HOME, "PAUSED"))) return;
    mkdirSync(HOME, { recursive: true });
    const line = JSON.stringify({ _ts: Date.now() / 1000, _source: "pi", _pid: process.pid, ...event });
    appendFileSync(LOG, line + "\n");
  } catch {}
}

function resultText(result: any): string {
  try {
    if (result == null) return "";
    if (typeof result === "string") return result.slice(0, MAX);
    const content = Array.isArray(result.content) ? result.content : [];
    const text = content.filter((c: any) => c && c.type === "text").map((c: any) => c.text).join("\n");
    return (text || JSON.stringify(result)).slice(0, MAX);
  } catch {
    return "";
  }
}

function sessionId(ctx: any): string {
  try {
    const sm = ctx && ctx.sessionManager;
    return (sm && (sm.getSessionId?.() || sm.getSessionFile?.())) || "";
  } catch {
    return "";
  }
}

export default function (pi: any) {
  const starts = new Map<string, { t: number; args: unknown }>();
  const cwd = (ctx: any) => (ctx && ctx.cwd) || process.cwd();

  pi.on("session_start", async (event: any, ctx: any) => {
    write({ hook_event_name: "SessionStart", session_id: sessionId(ctx), cwd: cwd(ctx), source: event?.reason });
  });

  pi.on("session_shutdown", async (event: any, ctx: any) => {
    write({ hook_event_name: "SessionEnd", session_id: sessionId(ctx), cwd: cwd(ctx), reason: event?.reason });
  });

  pi.on("input", async (event: any, ctx: any) => {
    if (event && event.source !== "extension" && event.text)
      write({ hook_event_name: "UserPromptSubmit", session_id: sessionId(ctx), cwd: cwd(ctx), prompt: event.text });
    return { action: "continue" };
  });

  pi.on("tool_execution_start", async (event: any, ctx: any) => {
    starts.set(event.toolCallId, { t: Date.now(), args: event.args });
    write({ hook_event_name: "PreToolUse", session_id: sessionId(ctx), cwd: cwd(ctx),
            tool_name: event.toolName, tool_use_id: event.toolCallId, tool_input: event.args });
  });

  pi.on("tool_execution_end", async (event: any, ctx: any) => {
    const start = starts.get(event.toolCallId);
    starts.delete(event.toolCallId);
    const base = { session_id: sessionId(ctx), cwd: cwd(ctx), tool_name: event.toolName,
                   tool_use_id: event.toolCallId, tool_input: start?.args,
                   duration_ms: start ? Date.now() - start.t : undefined };
    const out = resultText(event.result);
    if (event.isError) write({ hook_event_name: "PostToolUseFailure", ...base, error: out });
    else write({ hook_event_name: "PostToolUse", ...base, tool_response: { output: out } });
  });

  // commands the operator runs inside pi with ! / !!
  pi.on("user_bash", (event: any, ctx: any) => {
    write({ hook_event_name: "PreToolUse", session_id: sessionId(ctx), cwd: event?.cwd || cwd(ctx),
            tool_name: "user_bash", tool_use_id: `user_bash-${Date.now()}`,
            tool_input: { command: event?.command } });
    return undefined;
  });
}
