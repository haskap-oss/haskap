// adapters/pi_adapter/extension/haskap.js
// Purpose: The pi extension Haskap loads into the pinned pi (its documented extension form: a
//   module whose default export is given pi's ExtensionAPI; loaded with `-e`, every other
//   extension's discovery off). Before every call of its shell tools (bash, powershell) runs,
//   it asks Haskap's safety check over the Unix socket bound into the jail (HASKAP_RISK_SOCKET:
//   one JSON line out, one back, as adapters/_shared/injail/risk_client.py speaks it); a
//   command the check does not allow is blocked through the tool_call event's documented
//   result ({block: true, reason}: the call fails and the model is told why); it never runs.
//   The terminal's `!` and `!!` commands (its user_bash event) are asked about the same way: a
//   refused one is answered without running, an allowed one runs on pi's own local backend in
//   Haskap's confined shell without the grant. Anything that cannot be decided (no
//   socket, no answer in time, an answer it cannot read, a shell call with no command) is
//   refused too, and an error in a tool_call handler blocks the call (pi's own rule).
//   Its bash tool is replaced by pi's own (createBashTool) with a spawn hook that leaves the
//   variables HASKAP_CLIENT_ONLY names (the run's grant token: its provider's alone) out of
//   every command's environment; the shell it runs commands in is Haskap's confined shell,
//   named in its settings (shellPath, by adapters/pi_adapter/runner.py).
//   On Windows, where Node reaches no Unix socket (its `path` is a named pipe there), the check
//   is asked through the system Python and Haskap's own client of it (HASKAP_PYTHON running
//   risk_client.py from HASKAP_INJAIL), the same question and answer; refused when that fails.
//   There its provider's address is the one in HASKAP_PI_BASE_URL (registerProvider, baseUrl
//   alone): the jail rewrites the proxy's port in its environment, as in no file (models.json).
//   For an orchestrator's agent, HASKAP_PI_WEB names a file saying how Haskap's web tools are
//   offered (search and fetch, on the run's grant): each registered as a tool of pi's, a call of
//   one answered by Haskap's own web server (injail/haskap_web_mcp.py), started for that call.
// Used by: adapters/pi_adapter/runner.py (`pi -e <this file>`), adapters/_shared/host_agents.py
//   (its wrapper keeps it), tests/entries/test_pi_adapter.py. Runs inside the entry's jail in
//   pi's own runtime; imports only Node's standard modules and pi's own package.

import { execFile, spawn } from "node:child_process"
import { readFileSync } from "node:fs"
import net from "node:net"
import { createBashTool, createLocalBashOperations } from "@earendil-works/pi-coding-agent"

const SHELL_TOOLS = new Set(["bash", "powershell"])
const TIMEOUT_MS = 90_000
const MAX_ANSWER = 64 * 1024

// What the system Python runs on Windows to ask Haskap's check (risk_client.ask): its arguments
// the in-jail helpers' folder, the command, its folder and the socket; one JSON line out.
const ASK_PY = [
  "import json, sys",
  "sys.path.insert(0, sys.argv[1])",
  "import risk_client",
  "ok, why = risk_client.ask(sys.argv[2], sys.argv[3], path=sys.argv[4])",
  "print(json.dumps({'allowed': ok, 'reason': why}))",
].join("\n")

// Returns: {allowed, reason} for `command` run in `cwd`, from Haskap's safety check at `path`
//   through the system Python (Windows). Never rejects.
function askByPython(command, cwd, path, env = process.env) {
  return new Promise((resolve) => {
    const python = env.HASKAP_PYTHON
    const injail = env.HASKAP_INJAIL
    if (!python || !injail) {
      resolve({ allowed: false, reason: "Haskap's safety check is not reachable from this sandbox." })
      return
    }
    execFile(python, ["-I", "-c", ASK_PY, injail, command, cwd || "", path],
      { timeout: TIMEOUT_MS + 5000, windowsHide: true, maxBuffer: MAX_ANSWER },
      (error, stdout) => {
        try {
          const answer = JSON.parse(String(stdout || "").trim().split("\n").pop() || "{}")
          if (answer && typeof answer.allowed === "boolean") {
            resolve({ allowed: answer.allowed, reason: String(answer.reason || "") })
            return
          }
        } catch {}
        resolve({ allowed: false, reason: error
          ? "Haskap's safety check is not reachable from this sandbox."
          : "Haskap's safety check gave no answer it could read." })
      })
  })
}

// Returns: {allowed, reason} for `command` run in `cwd`, from Haskap's safety check. Never
//   rejects: every failure is {allowed: false, reason}.
export function ask(command, cwd, path = process.env.HASKAP_RISK_SOCKET) {
  if (path && process.platform === "win32") return askByPython(command, cwd, path)
  return new Promise((resolve) => {
    if (!path) {
      resolve({ allowed: false, reason: "Haskap's safety check is not reachable from this sandbox." })
      return
    }
    let data = ""
    let done = false
    const finish = (answer) => {
      if (done) return
      done = true
      clearTimeout(timer)
      socket.destroy()
      resolve(answer)
    }
    const socket = net.createConnection({ path })
    const timer = setTimeout(
      () => finish({ allowed: false, reason: "Haskap's safety check did not answer in time." }),
      TIMEOUT_MS,
    )
    socket.setEncoding("utf8")
    socket.on("connect", () => socket.write(JSON.stringify({ command, cwd }) + "\n"))
    socket.on("data", (chunk) => {
      data += chunk
      if (!data.includes("\n") && data.length < MAX_ANSWER) return
      try {
        const answer = JSON.parse(data.split("\n", 1)[0] || "{}")
        if (answer === null || typeof answer !== "object" || typeof answer.allowed !== "boolean") {
          finish({ allowed: false, reason: "Haskap's safety check gave no answer it could read." })
          return
        }
        finish({ allowed: answer.allowed, reason: String(answer.reason || "") })
      } catch {
        finish({ allowed: false, reason: "Haskap's safety check gave no answer it could read." })
      }
    })
    socket.on("error", () =>
      finish({ allowed: false, reason: "Haskap's safety check is not reachable from this sandbox." }),
    )
    socket.on("end", () =>
      finish({ allowed: false, reason: "Haskap's safety check closed without an answer." }),
    )
  })
}

// Returns: The names of the variables no command may see (HASKAP_CLIENT_ONLY, comma-separated).
export function clientOnly(env = process.env) {
  return String(env.HASKAP_CLIENT_ONLY || "")
    .split(",")
    .map((n) => n.trim())
    .filter(Boolean)
}

// Returns: `env` without the client-only variables (a new object).
export function withoutClientOnly(env, names = clientOnly()) {
  const out = { ...(env || {}) }
  for (const name of names) delete out[name]
  return out
}

// Returns: The tool_call result for a call of `toolName` with `input` in `cwd`: undefined to let
//   it run, or {block: true, reason} for a shell call the check did not allow (or whose command
//   it cannot read).
export async function decide(toolName, input, cwd, ask_ = ask) {
  if (!SHELL_TOOLS.has(toolName)) return undefined
  const command = input && typeof input.command === "string" ? input.command : undefined
  if (command === undefined) {
    return { block: true, reason: "Haskap's safety check could not read this shell command; not run." }
  }
  const { allowed, reason } = await ask_(command, cwd)
  if (!allowed) return { block: true, reason: `Haskap's safety check did not allow this command: ${reason}` }
  return undefined
}

// Returns: {text, failed}: the answer of Haskap's web server `web` ({command, args}) to a call of
//   its tool `name` with `args`, made in `cwd`. Its addresses (the variables `web.pass` names) and
//   its grant (`web.token`, `web.held` here) are this process's. Never rejects but when `signal` ends the call.
export function webCall(web, name, args, cwd, signal) {
  return new Promise((resolve, reject) => {
    const child = spawn(web.command, web.args, {
      cwd, signal, windowsHide: true, stdio: ["pipe", "pipe", "ignore"],
      env: { ...Object.fromEntries(web.pass.map((k) => [k, process.env[k] || ""])), PATH: process.env.PATH || "", LANG: "C.UTF-8",
        ...(process.env.SystemRoot ? { SystemRoot: process.env.SystemRoot } : {}),
        [web.token]: process.env[web.held] || "" },
    })
    let out = ""
    child.stdout.setEncoding("utf8")
    child.stdout.on("data", (part) => { out += part })
    child.stdin.on("error", () => {})
    child.on("error", (error) => {
      if (signal?.aborted) reject(error)
      else resolve({ text: "Haskap's web tools could not be started.", failed: true })
    })
    child.on("close", () => {
      try {
        const { result } = JSON.parse(out.trim().split("\n").pop() || "{}")
        resolve({ text: String(result.content[0].text), failed: Boolean(result.isError) })
      } catch {
        resolve({ text: "Haskap's web tools gave no answer.", failed: true })
      }
    })
    child.stdin.end(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name, arguments: args || {} } }) + "\n")
  })
}

// Gives pi Haskap's web tools (HASKAP_PI_WEB's file: {command, args, pass, held, token, tools}),
// working in `cwd`.
function withWeb(pi, cwd) {
  const web = JSON.parse(readFileSync(process.env.HASKAP_PI_WEB, "utf8"))
  for (const tool of web.tools) {
    pi.registerTool({
      name: tool.name, label: tool.title, description: tool.description,
      promptSnippet: tool.title, parameters: tool.inputSchema,
      async execute(_id, params, signal) {
        const { text, failed } = await webCall(web, tool.name, params, cwd, signal)
        // (A tool of pi's that fails throws: its words reach the model as the error.)
        if (failed) throw new Error(text)
        return { content: [{ type: "text", text }], details: {} }
      },
    })
  }
}

export default function haskap(pi) {
  const hidden = clientOnly()
  const cwd = process.cwd()
  // (Windows: the provider's address as the jail gives it, over models.json's.)
  if (process.env.HASKAP_PI_BASE_URL) {
    pi.registerProvider(process.env.HASKAP_PI_PROVIDER || "haskap", { baseUrl: process.env.HASKAP_PI_BASE_URL })
  }
  // Its own bash tool, each command started without the run's grant token.
  pi.registerTool({
    ...createBashTool(cwd, {
      // Haskap's confined shell (its settings' shellPath is the built-in tool's alone).
      shellPath: process.env.HASKAP_CONFINED_SHELL || undefined,
      spawnHook: ({ command, cwd: where, env }) => ({ command, cwd: where, env: withoutClientOnly(env, hidden) }),
    }),
  })
  if (process.env.HASKAP_PI_WEB) withWeb(pi, cwd)
  pi.on("tool_call", async (event) => decide(event.toolName, event.input, cwd))
  pi.on("user_bash", async (event) => {
    const { allowed, reason } = await ask(String(event.command || ""), event.cwd || cwd)
    if (allowed) {
      // Run by pi's own local backend, in Haskap's confined shell, without the grant.
      const local = createLocalBashOperations({ shellPath: process.env.HASKAP_CONFINED_SHELL })
      return {
        operations: {
          exec: (command, where, options) =>
            local.exec(command, where, { ...options, env: withoutClientOnly(options?.env || process.env, hidden) }),
        },
      }
    }
    return {
      result: {
        output: `Haskap's safety check did not allow this command: ${reason}\n`,
        exitCode: 126,
        cancelled: false,
        truncated: false,
      },
    }
  })
}
