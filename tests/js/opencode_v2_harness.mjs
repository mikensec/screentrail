// Drives the opencode plugin through the V2 plugin API (setup(ctx)) with a fake context.
const mod = await import(process.argv[2])
const plugin = mod.default
const hooks = {}, sessionHooks = {}
let push
const events = { async *[Symbol.asyncIterator]() {} }
const ctx = {
  location: { directory: "/proj" },
  tool: { hook: async (name, cb) => { hooks[name] = cb } },
  session: { hook: async (name, cb) => { sessionHooks[name] = cb } },
  event: { subscribe: ({ signal }) => ({ async *[Symbol.asyncIterator]() {
    yield { type: "session.created", properties: { info: { id: "ses_v2", directory: "/proj", title: "t" } } }
  } }) },
}
const cleanup = await plugin.setup(ctx)
await sessionHooks.prompt({ sessionID: "ses_v2", messageID: "m1", prompt: { text: "scan the subnet" }, delivery: "steer" })
await hooks["execute.before"]({ tool: "bash", sessionID: "ses_v2", agent: "build", messageID: "m1", id: "c1", codemode: false, input: { command: "nmap -sn 10.0.0.0/24" } })
await hooks["execute.after"]({ tool: "bash", sessionID: "ses_v2", agent: "build", messageID: "m1", id: "c1", codemode: false, input: { command: "nmap -sn 10.0.0.0/24" }, status: "completed", result: { output: "Host is up", metadata: { exit: 0 } } })
await hooks["execute.before"]({ tool: "webfetch", sessionID: "ses_v2", agent: "build", messageID: "m1", id: "c2", codemode: false, input: { url: "https://example.com" } })
await hooks["execute.after"]({ tool: "webfetch", sessionID: "ses_v2", agent: "build", messageID: "m1", id: "c2", codemode: false, input: { url: "https://example.com" }, status: "error", error: { message: "fetch failed" } })
await new Promise((r) => setTimeout(r, 50))
cleanup && cleanup()
console.log("v2 harness ok")
