// adapters/opencode_adapter/plugin/index.js
// Purpose: The OpenCode server plugin Haskap loads into the pinned OpenCode (its documented
//   local plugin directory form, a V2 server part: {id, setup}). Before every call of its
//   shell tool runs, it asks Haskap's safety check over the Unix socket bound into the jail
//   (HASKAP_RISK_SOCKET: one JSON line out, one back, as adapters/_shared/injail/risk_client.py
//   speaks it). A command the check does not allow is rejected through the tool hook's
//   documented failure (a rejected execute.before fails that call alone, and the model is
//   told why); it never runs. Anything that cannot be decided (no socket, no answer in time,
//   an answer it cannot read, a shell call whose command it cannot find) is rejected too.
//   Every shell OpenCode starts is checked too, in the shell domain's create.before hook (which
//   cannot fail, but may change the command): a shell its shell tool's call already had allowed
//   starts as it is; any other (its terminal's `!` shell mode) is asked about, and a refused one
//   becomes a command that only says so and fails. Every shell OpenCode starts (its shell tool's, a sub-agent's) is spawned without the
//   variables HASKAP_CLIENT_ONLY names (the run's grant token: its provider's alone), through
//   the shell domain's create.before hook, which may change the shell's environment, and is
//   started as Haskap's confined shell (HASKAP_CONFINED_SHELL), so it runs in a Landlock
//   domain of its own and cannot read OpenCode's start environment or memory through /proc.
//   A skill pack's MCP tool that runs code (HASKAP_CODE_TOOLS: {OpenCode's tool id: the argument
//   holding the code, or {arg, language}}) is asked about the same way first, its code shown as
//   the command it is (`python3 -c '<code>'`, or GDScript as Godot runs it), exactly as Claude
//   Code's hook shows it (adapters/_shared/injail/pretooluse_hook.py). A tool offered for some
//   of its ops alone (a spec with `ops`: Godot AI's client_manage, status only) is rejected for
//   any other op (its input's `op`) before anything is asked, as that hook rejects it.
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

// Returns: {tool id: spec} of the pack's MCP tools that run code, from HASKAP_CODE_TOOLS ({} when
//   unset or unreadable: then no tool is taken for one).
export function codeTools(env = process.env) {
  try {
    const parsed = JSON.parse(env.HASKAP_CODE_TOOLS || "{}")
    return parsed && typeof parsed === "object" ? parsed : {}
  } catch {
    return {}
  }
}

// Quotes `text` for a POSIX shell, as Python's shlex.quote does.
function shQuote(text) {
  if (text === "") return "''"
  return /^[A-Za-z0-9_@%+=:,./-]+$/.test(text) ? text : "'" + text.replace(/'/g, "'\"'\"'") + "'"
}

// Returns: The command line Haskap's check is shown for a code tool's call: its code as the
//   Python it is, or GDScript as Godot runs it (pretooluse_hook.py's _shown).
export function shownCode(spec, input) {
  let value = input
  if (typeof value === "string") {
    try { value = JSON.parse(value) } catch { value = {} }
  }
  const arg = typeof spec === "string" ? spec : spec.arg
  const language = typeof spec === "string" ? "python" : spec.language
  const code = value && typeof value === "object" ? value[arg] : undefined
  const text = typeof code === "string" ? code : JSON.stringify(code === undefined ? "" : code)
  if (language === "gdscript") return `godot --headless --script /dev/stdin <<'GDSCRIPT'\n${text}\nGDSCRIPT`
  return "python3 -c " + shQuote(typeof code === "string" ? code : (code === undefined ? "" : text))
}

// Returns: The op a call's input names (its "op"), or undefined.
export function opOf(input) {
  let value = input
  if (typeof value === "string") {
    try { value = JSON.parse(value) } catch { value = {} }
  }
  return value && typeof value === "object" ? value.op : undefined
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
// can read OpenCode's start environment or memory through /proc. On Windows that is Windows
// PowerShell itself, OpenCode's own process being closed to it (harness/runtime/windows_private.py). In
// place.
export function confined(event, shell = process.env.HASKAP_CONFINED_SHELL) {
  if (event && shell) event.shell = shell
  return event
}

// Returns: A shell command that runs nothing but says Haskap refused `reason` and fails (126),
//   in place of a command the check did not allow (the shell domain's create.before event
//   cannot fail, but its command may be changed before the shell starts). On Windows, as
//   PowerShell, its shell there, reads one.
export function refusedCommand(reason, windows = process.platform === "win32") {
  const said = `Haskap's safety check did not allow this command: ${reason}`
  if (windows) return `[Console]::Error.WriteLine('${said.replace(/['\u2018\u2019]/g, "$&$&")}'); exit 126`
  return `printf '%s\\n' '${said.replace(/'/g, "'\\''")}' >&2; exit 126`
}

// Checks one shell about to start (the shell domain's create.before event), in place: a
// command the tool hook already allowed (`allowed`, consumed) starts as it is; any other (the
// terminal's `!` shell mode, a shell started by anything else) is asked about first, and one
// the check does not allow is replaced by refusedCommand. Returns the event.
export async function checkShell(event, allowed, ask_ = ask) {
  if (!event || typeof event.command !== "string") return event
  if (allowed.has(event.command)) {
    allowed.delete(event.command)
    return event
  }
  const { allowed: ok, reason } = await ask_(event.command, event.cwd || process.cwd())
  if (!ok) event.command = refusedCommand(reason)
  return event
}

export default {
  id: "haskap.command-check",
  // Registers the check on every tool call: a shell call (by its tool name, or any call whose
  // input carries a command) is asked about before it runs; other tools pass. And every shell
  // it starts is checked again unless that call was (checkShell), and given its environment
  // without the run's grant token.
  async setup(ctx) {
    const home = (ctx.location && ctx.location.directory) || process.cwd()
    const hidden = clientOnly()
    const coded = codeTools()
    // The commands the tool hook allowed whose shell has not started yet.
    const allowedCommands = new Set()
    await ctx.shell.hook("create.before", async (event) => {
      await checkShell(event, allowedCommands)
      withoutClientOnly(event, hidden)
      confined(event)
    })
    await ctx.tool.hook("execute.before", async (event) => {
      if (Object.prototype.hasOwnProperty.call(coded, event.tool)) {
        const spec = coded[event.tool]
        if (spec && typeof spec === "object" && Array.isArray(spec.ops)) {
          const op = opOf(event.input)
          if (!spec.ops.includes(op)) {
            throw new Error(`Haskap offers ${event.tool} only for ${spec.ops.join(", ")}, not ${JSON.stringify(op ?? null)}; not run.`)
          }
          if (spec.arg === undefined) return
        }
        const { allowed, reason } = await ask(shownCode(spec, event.input), home)
        if (!allowed) throw new Error(`Haskap's safety check did not allow this code: ${reason}`)
        return
      }
      const command = commandOf(event.input)
      if (!SHELL_TOOLS.has(event.tool) && command === undefined) return
      if (command === undefined) {
        throw new Error("Haskap's safety check could not read this shell command; not run.")
      }
      const { allowed, reason } = await ask(command, workdirOf(event.input, home))
      if (!allowed) throw new Error(`Haskap's safety check did not allow this command: ${reason}`)
      allowedCommands.add(command)
    })
  },
}
