// adapters/opencode_adapter/plugin/index.js
// Purpose: The OpenCode server plugin Haskap loads into the pinned OpenCode (its documented
//   local plugin directory form, a V2 server part: {id, setup}). Before every call of its
//   shell tool runs, it asks Haskap's safety check over the Unix socket bound into the jail
//   (HASKAP_RISK_SOCKET: one JSON line out, one back, as adapters/_shared/injail/risk_client.py
//   speaks it). A command the check does not allow is rejected through the tool hook's
//   documented failure (a rejected execute.before fails that call alone, and the model is
//   told why); it never runs. Anything that cannot be decided (no socket, no answer in time,
//   an answer it cannot read, a shell call whose command it cannot find) is rejected too.
//   Every shell OpenCode starts (its shell tool's, a sub-agent's) is spawned without the
//   variables HASKAP_CLIENT_ONLY names (the run's grant token: its provider's alone), through
//   the shell domain's create.before hook, which may change the shell's environment, and is
//   started as Haskap's confined shell (HASKAP_CONFINED_SHELL), so it runs in a Landlock
//   domain of its own and cannot read OpenCode's start environment or memory through /proc.
// Used by: adapters/opencode_adapter/runner.py (named in the run's OpenCode configuration,
//   "plugins"). Runs inside the entry's jail, in OpenCode's own runtime; imports only Node's
//   standard modules, so nothing is installed for it.

import net from "node:net"

// The tool names a shell call can arrive under: OpenCode's own, and the alias its input
// repair maps to it (models trained on other agents call it "bash").
const SHELL_TOOLS = new Set(["shell", "bash"])
const TIMEOUT_MS = 90_000
const MAX_ANSWER = 64 * 1024

// Returns: {allowed, reason} for `command` run in `cwd`, from Haskap's safety check. Never
//   rejects: every failure is {allowed: false, reason}.
export function ask(command, cwd, path = process.env.HASKAP_RISK_SOCKET) {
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
          finish({ allowed: false, reason: "Haskap's safety check answered in a shape it does not know." })
          return
        }
        finish({ allowed: answer.allowed, reason: String(answer.reason || "") })
      } catch {
        finish({ allowed: false, reason: "Haskap's safety check gave an answer that could not be read." })
      }
    })
    socket.on("error", (err) =>
      finish({ allowed: false, reason: `Haskap's safety check did not answer (${err.code || err.name}).` }),
    )
    socket.on("end", () => finish({ allowed: false, reason: "Haskap's safety check closed without an answer." }))
  })
}

// Returns: The command string of a shell tool call's input (an object, or the JSON text of one,
//   which OpenCode's input repair would otherwise decode after this hook), or undefined.
export function commandOf(input) {
  let value = input
  if (typeof value === "string") {
    try {
      value = JSON.parse(value)
    } catch {
      return undefined
    }
  }
  if (value === null || typeof value !== "object") return undefined
  return typeof value.command === "string" ? value.command : undefined
}

// Returns: The working directory a shell call names, or `fallback`.
function workdirOf(input, fallback) {
  const value = typeof input === "string" ? (() => { try { return JSON.parse(input) } catch { return {} } })() : input
  return value && typeof value.workdir === "string" && value.workdir ? value.workdir : fallback
}

// Returns: The names of the variables no command may see (HASKAP_CLIENT_ONLY, comma-separated:
//   the one OpenCode's provider reads the run's grant token from), as `env` gives them.
export function clientOnly(env = process.env) {
  return String(env.HASKAP_CLIENT_ONLY || "")
    .split(",")
    .map((n) => n.trim())
    .filter(Boolean)
}

// Leaves the client-only variables out of a shell's environment, in place (the shell domain's
// documented create.before event, whose env the shell is then spawned with).
export function withoutClientOnly(event, names = clientOnly()) {
  if (!event || !event.env) return event
  for (const name of names) delete event.env[name]
  return event
}

// Starts the shell through Haskap's confined shell (HASKAP_CONFINED_SHELL, a "bash" that runs
// bash in a Landlock domain of its own: adapters/_shared/injail/tool_shell.py), so no command
// can read OpenCode's start environment or memory through /proc. In place.
export function confined(event, shell = process.env.HASKAP_CONFINED_SHELL) {
  if (event && shell) event.shell = shell
  return event
}

export default {
  id: "haskap.command-check",
  // Registers the check on every tool call: a shell call (by its tool name, or any call whose
  // input carries a command) is asked about before it runs; other tools pass. And every shell
  // it starts is given its environment without the run's grant token.
  async setup(ctx) {
    const home = (ctx.location && ctx.location.directory) || process.cwd()
    const hidden = clientOnly()
    await ctx.shell.hook("create.before", async (event) => {
      withoutClientOnly(event, hidden)
      confined(event)
    })
    await ctx.tool.hook("execute.before", async (event) => {
      const command = commandOf(event.input)
      if (!SHELL_TOOLS.has(event.tool) && command === undefined) return
      if (command === undefined) {
        throw new Error("Haskap's safety check could not read this shell command; not run.")
      }
      const { allowed, reason } = await ask(command, workdirOf(event.input, home))
      if (!allowed) throw new Error(`Haskap's safety check did not allow this command: ${reason}`)
    })
  },
}
