// adapters/promptfoo_adapter/shim/haskap_node_preload.mjs
// Purpose: Loaded by Node before promptfoo (`node --import <this> entrypoint.js`, set by
//   haskap_promptfoo.py), unchanged otherwise: when promptfoo imports one of three of its
//   optional packages from the entry's installation, it is given that package whole, with only
//   what its jail needs changed, through Node's own module hooks (module.registerHooks):
//   * @huggingface/transformers (its transformers: providers): its file cache, by default the
//     .cache folder inside the installed package (read-only in the jail), is the folder
//     HASKAP_TRANSFORMERS_CACHE names (in the entry's home, kept across runs, as upstream keeps
//     it across runs in its package); a provider's own cacheDir still wins, as upstream;
//   * @anthropic-ai/claude-agent-sdk (its anthropic:claude-agent-sdk provider): every query its
//     agent runs has Haskap's PreToolUse hook first, before the config's own: each Bash command
//     the agent would run is shown to Haskap's command check (adapters/_shared/injail/
//     pretooluse_hook.py, the hook Claude Code is given), and a refused one is denied with its
//     reason, which the agent shows its model;
//   * @openai/codex-sdk (its openai:codex-sdk provider): each Codex it starts reaches its model
//     at the run's OpenAI route (OPENAI_BASE_URL, unless the config names its own base_url),
//     with its analytics and update check off, its web search off unless the config asks for
//     it (OpenAI's hosted tool, refused for this entry), and has Haskap's PreToolUse hook on its shell
//     commands (Codex's own hooks, trusted for this invocation by the program it is started
//     through, shim/haskap_codex), after the config's own settings so they win. On Windows,
//     where Node cannot start that POSIX script, the real Codex is started itself, given the
//     wrapper's flag that trusts the hooks (inserted where Node starts exactly that program's
//     `exec`: codexArgs) and danger-full-access for each thread,
//     with the folder of programs it ships first on its PATH, and the hook in the PowerShell
//     form Codex runs it by there (HASKAP_CODEX_HOOK, set by the runner).
//     Its home there is the run's (CODEX_HOME: HOME/.codex), as HOME makes it elsewhere: Codex
//     finds this user's own profile on Windows whatever USERPROFILE says.
//   On Windows the Claude Agent SDK's agent's shell is its PowerShell tool (the runner turns it
//   on; Git Bash cannot run in Windows' sandbox), checked by the same hook as Bash.
//   The hook's Python is the system's (/usr/bin/python3), or HASKAP_PYTHON where the runner
//   names another (Windows: Haskap's own interpreter, which its jail grants).
//   On Windows `modelaudit` (scan-model's scanner, which promptfoo starts by that name) is its
//     pinned Python on its packages (HASKAP_MODELAUDIT), as shim/bin/modelaudit is elsewhere:
//     Node starts no script there. Its `modelaudit --version`, asked through a shell, finds
//     shim/bin/modelaudit.cmd.
//   Its global settings (promptfoo.yaml: the account and the server its evals are shared to, the
//     key it is signed in with) are the run's own file (HASKAP_PROMPTFOO_SETTINGS), not the one
//     in its settings folder, which every run on any project writes and which counts before the
//     person's connected account; only the email its account has is kept there, and all else is taken out of it as a
//     run starts: a promptfoo that opened it in a way this does not see would find no more.
//   Everything else (promptfoo, each package's own code, the config's options) runs as it is.
// Used by: adapters/promptfoo_adapter/shim/haskap_promptfoo.py (node --import).

import childProcess, { spawn } from 'node:child_process';
import fs, { existsSync, mkdirSync } from 'node:fs';
import { delimiter, dirname, join } from 'node:path';
import { registerHooks, syncBuiltinESMExports } from 'node:module';
import { fileURLToPath } from 'node:url';

const PREFIX = 'haskap-wrap:';
const SELF = import.meta.url;
// The entry files promptfoo imports each package by (its esm.ts importModule: by path).
const WRAPPED = [
  ['transformers', '/node_modules/@huggingface/transformers/dist/transformers.node.mjs'],
  ['claude', '/node_modules/@anthropic-ai/claude-agent-sdk/sdk.mjs'],
  ['codex', '/node_modules/@openai/codex-sdk/dist/index.js'],
];
// Haskap's hook: the shared PreToolUse hook program, run by its native form where the run
// names it (HASKAP_HELPER_BIN: adapters/_shared/injail/helper_bin.py), else the system Python.
const INJAIL = process.env.HASKAP_INJAIL || '';
const HELPER = process.env.HASKAP_HELPER_BIN || '';
const PYTHON = process.env.HASKAP_PYTHON || '/usr/bin/python3';
const HOOK = !INJAIL ? '' : HELPER ? `${HELPER} ${INJAIL}/pretooluse_hook.py ${INJAIL}`
  : `${PYTHON} -I ${INJAIL}/pretooluse_hook.py ${INJAIL}`;
const WINDOWS = process.platform === 'win32';
// The hook as Codex runs it: on Windows in PowerShell's form (the runner's HASKAP_CODEX_HOOK).
const CODEX_HOOK = !INJAIL ? '' : (WINDOWS && process.env.HASKAP_CODEX_HOOK) || HOOK;
// The Claude Agent SDK's shell tools Haskap's hook checks: on Windows its PowerShell tool too.
const SHELL_MATCHER = WINDOWS ? 'Bash|PowerShell' : 'Bash';
// Seconds Haskap's check may take before a command (Claude Code's adapter gives the same).
const HOOK_TIMEOUT = 600;

// Its global settings: the run's own file ``OWN`` in place of ``SHARED``, the one in its settings
// folder; the email of its account there is put in the first and kept in the second, but the one
// Haskap saved from the promptfoo Cloud account (MARK: haskap_promptfoo.py) without that account.
const SHARED = process.env.PROMPTFOO_CONFIG_DIR
  ? join(process.env.PROMPTFOO_CONFIG_DIR, 'promptfoo.yaml') : '';
const OWN = process.env.HASKAP_PROMPTFOO_SETTINGS || '';
const MARK = '.haskap-cloud-email';

// Returns: The account's email in the global settings file ``path``, "" for none.
function emailIn(path) {
  try {
    const said = /^account:[ \t]*\n(?:[ \t]+.*\n)*?[ \t]+email:[ \t]*(.*)$/m.exec(readText(path));
    return /^(['"]?)([^\s@'"\\]+@[^\s@'"\\]+)\1$/.exec(said ? said[1].trim() : '')?.[2] || '';
  } catch {
    return '';
  }
}

const readText = ((read) => (path) => read(path, 'utf8'))(fs.readFileSync);
if (SHARED && OWN) {
  const { existsSync: exists, writeFileSync: write, rmSync: remove } = fs;
  const withEmail = (email) => `account:\n  email: ${JSON.stringify(email)}\n`;
  const setEmail = (path, email) => write(path, withEmail(email));
  const theirs = emailIn(SHARED);
  if (exists(SHARED) && (!theirs || readText(SHARED) !== withEmail(theirs))) {
    if (theirs) {
      setEmail(SHARED, theirs);
    } else {
      remove(SHARED, { force: true, recursive: true });
    }
  }
  if (!exists(OWN) && theirs) {
    let saved = '';
    try {
      saved = readText(join(dirname(SHARED), MARK)).trim();
    } catch {
      // (None was saved.)
    }
    if (process.env.PROMPTFOO_API_KEY || theirs !== saved) {
      setEmail(OWN, theirs);
    }
  }
  for (const name of ['existsSync', 'readFileSync', 'writeFileSync']) {
    const own = fs[name];
    fs[name] = function haskapSettings(path, ...more) {
      if (path !== SHARED) {
        return own.call(this, path, ...more);
      }
      const got = own.call(this, OWN, ...more);
      if (name === 'writeFileSync' && !process.env.PROMPTFOO_API_KEY) {
        const email = emailIn(OWN);
        if (email && email !== emailIn(SHARED)) {
          setEmail(SHARED, email);
        }
      }
      return got;
    };
  }
  syncBuiltinESMExports();
}

// Returns: The source of the module given in place of package ``kind`` at ``real``.
function source(kind, real) {
  const r = JSON.stringify(real);
  const self = JSON.stringify(SELF);
  if (kind === 'transformers') {
    return `import * as T from ${r};\nexport * from ${r};\n` +
      `if (process.env.HASKAP_TRANSFORMERS_CACHE && T.env) ` +
      `T.env.cacheDir = process.env.HASKAP_TRANSFORMERS_CACHE;\n`;
  }
  if (kind === 'claude') {
    return `import * as S from ${r};\nimport { checkedQuery } from ${self};\n` +
      `export * from ${r};\nexport const query = checkedQuery(S.query);\n`;
  }
  return `import * as S from ${r};\nimport { checkedCodex } from ${self};\n` +
    `export * from ${r};\nexport const Codex = checkedCodex(S.Codex);\n`;
}

if (typeof registerHooks === 'function') {
  registerHooks({
    resolve(specifier, context, nextResolve) {
      const got = nextResolve(specifier, context);
      if ((context.parentURL || '').startsWith(PREFIX) || !got.url.startsWith('file:')) {
        return got;
      }
      const hit = WRAPPED.find(([, tail]) => got.url.endsWith(tail));
      return hit ? { url: `${PREFIX}${hit[0]}:${got.url}`, format: 'module', shortCircuit: true }
        : got;
    },
    load(url, context, nextLoad) {
      if (!url.startsWith(PREFIX)) {
        return nextLoad(url, context);
      }
      const rest = url.slice(PREFIX.length);
      const at = rest.indexOf(':');
      return { format: 'module', shortCircuit: true,
               source: source(rest.slice(0, at), rest.slice(at + 1)) };
    },
  });
}

// Returns: Haskap's answer to the PreToolUse payload ``input`` (Claude Code's: tool_name,
//   tool_input, cwd), from its hook program: {} to let the tool run (with its note, if any), or
//   a deny with the check's reason. Anything that cannot be decided denies.
export function haskapPreToolUse(input) {
  return new Promise((resolve) => {
    const deny = (why) => resolve({ hookSpecificOutput: {
      hookEventName: 'PreToolUse', permissionDecision: 'deny',
      permissionDecisionReason: why || "Haskap's safety check did not allow this command." } });
    if (!HOOK) {
      deny("Haskap's safety check is not reachable in this run.");
      return;
    }
    const child = spawn(HELPER || PYTHON,
                        [...(HELPER ? [] : ['-I']), `${INJAIL}/pretooluse_hook.py`, INJAIL],
                        { stdio: ['pipe', 'pipe', 'pipe'], env: process.env });
    let out = '';
    let err = '';
    const timer = setTimeout(() => child.kill('SIGKILL'), HOOK_TIMEOUT * 1000);
    child.stdout.on('data', (d) => { out += d; });
    child.stderr.on('data', (d) => { err += d; });
    child.on('error', (e) => { clearTimeout(timer); deny(String(e)); });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (code !== 0) {
        deny(err.trim());
        return;
      }
      try {
        const said = out.trim() ? JSON.parse(out) : {};
        resolve(said && typeof said === 'object' ? said : {});
      } catch {
        resolve({});
      }
    });
    child.stdin.end(JSON.stringify(input));
  });
}

// Returns: The SDK's ``query`` with Haskap's PreToolUse hook on Bash before the options' own.
export function checkedQuery(query) {
  if (typeof query !== 'function') {
    return query;
  }
  return function haskapQuery(params = {}) {
    const options = { ...(params.options || {}) };
    const hooks = { ...(options.hooks || {}) };
    hooks.PreToolUse = [{ matcher: SHELL_MATCHER, hooks: [haskapPreToolUse],
                          timeout: HOOK_TIMEOUT },
                        ...(hooks.PreToolUse || [])];
    options.hooks = hooks;
    return query({ ...params, options });
  };
}

// Returns: ``value`` as a TOML value (a string, number, boolean or array of strings).
function toml(value) {
  return JSON.stringify(value);
}

// Returns: The SDK's ``Codex`` class, each one made with Haskap's settings (above).
export function checkedCodex(Codex) {
  if (typeof Codex !== 'function') {
    return Codex;
  }
  return class HaskapCodex extends Codex {
    constructor(options = {}) {
      const given = { ...options };
      const env = given.env ? { ...given.env } : undefined;
      // Its model at the run's OpenAI route, unless the config names its own.
      if (!given.baseUrl && process.env.OPENAI_BASE_URL) {
        given.baseUrl = process.env.OPENAI_BASE_URL;
      }
      // Started through Haskap's program, which trusts the one hook (Haskap's) for this
      // invocation; the real Codex is the one the SDK would run, unless the config names one.
      const real = given.codexPathOverride || process.env.HASKAP_CODEX_BIN || '';
      const wrapper = fileURLToPath(new URL('./haskap_codex', SELF));
      if (real) {
        // (On Windows the real Codex itself: Node cannot start the POSIX wrapper there.)
        given.codexPathOverride = WINDOWS ? real : wrapper;
        if (WINDOWS && real === process.env.HASKAP_CODEX_BIN) {
          // (The pinned Codex alone, never one a config names.)
          trustHooksOf(real);
        }
      }
      if (env) {
        // Its own environment (promptfoo gives it a small one): what Haskap's hook and program
        // need too.
        for (const k of ['HASKAP_RISK_SOCKET', 'HASKAP_INJAIL', 'PATH']) {
          if (process.env[k] && env[k] === undefined) {
            env[k] = process.env[k];
          }
        }
        if (real) {
          env.HASKAP_CODEX_BIN = real;
        }
        if (WINDOWS && real) {
          shipped(env, real);
          ownHome(env);
        }
        given.env = env;
      } else if (real) {
        process.env.HASKAP_CODEX_BIN = real;
        if (WINDOWS) {
          shipped(process.env, real);
          ownHome(process.env);
        }
      }
      given.configOverrides = [
        // Its web search (OpenAI's hosted tool, which Haskap's proxy refuses for this entry)
        // off unless the config's own web_search_mode or web_search_enabled asks for it (the
        // SDK gives a thread's after these, so they win), as Haskap's own Codex has it.
        'web_search="disabled"',
        ...(given.configOverrides || []),
        'check_for_update_on_startup=false', 'analytics.enabled=false',
        'features.hooks=true',
        `hooks.PreToolUse=[{matcher=${toml('^Bash$')}, hooks=[{type="command", ` +
          `command=${toml(CODEX_HOOK)}, timeout=${HOOK_TIMEOUT}}]}]`,
        // (On Windows what the wrapper's --sandbox says elsewhere: its sandbox Haskap's jail.)
        ...(WINDOWS ? ['sandbox_mode="danger-full-access"'] : []),
      ];
      super(given);
    }

    // Returns: The SDK's thread, on Windows in danger-full-access whatever ``options`` asks
    //   (the wrapper's --sandbox elsewhere: Haskap's jail is its sandbox).
    startThread(options = {}) {
      return super.startThread(WINDOWS ? { ...options, sandboxMode: 'danger-full-access' }
        : options);
    }

    // Returns: The SDK's resumed thread ``id``, as startThread.
    resumeThread(id, options = {}) {
      return super.resumeThread(id, WINDOWS ? { ...options, sandboxMode: 'danger-full-access' }
        : options);
    }
  };
}

// The Codex programs (their real paths) started with the wrapper's flag that trusts the enabled
// hooks for that invocation (Windows: trustHooksOf).
const TRUSTED = new Set();
const TRUST_FLAG = '--dangerously-bypass-hook-trust';

// Returns: The arguments Node starts ``command`` with: for one of the Codex programs TRUSTED
//   running `exec`, the wrapper's flag that trusts the enabled hooks (Haskap's) after `exec`, as
//   shim/haskap_codex gives it elsewhere; else ``args`` as given.
export function codexArgs(command, args) {
  if (TRUSTED.has(command) && Array.isArray(args) && args[0] === 'exec'
      && !args.includes(TRUST_FLAG)) {
    return ['exec', TRUST_FLAG, ...args.slice(1)];
  }
  return args;
}

// Has every `exec` of the Codex program ``real`` that Node starts given the flag that trusts the
// enabled hooks (codexArgs): on Windows, where the Codex SDK starts that program itself (no
// wrapper), through child_process.spawn, the one way it starts it.
function trustHooksOf(real) {
  if (!TRUSTED.size) {
    const before = childProcess.spawn;
    childProcess.spawn = function haskapSpawn(command, args, ...rest) {
      return before.call(this, command, codexArgs(command, args), ...rest);
    };
    syncBuiltinESMExports();
  }
  TRUSTED.add(real);
}

// Returns: [program, arguments, environment] of ``modelaudit`` with ``args`` and ``env`` on
//   Windows: the set at ``home`` (HASKAP_MODELAUDIT), as shim/bin/modelaudit starts it elsewhere.
export function modelAudit(home, args, env) {
  return [join(home, 'python', 'python.exe'),
    ['-c', "import sys; sys.argv[0] = 'modelaudit'; from modelaudit.__main__ import _run; _run()",
      ...args],
    { ...env, PYTHONPATH: join(home, 'site'), PYTHONNOUSERSITE: '1', PYTHONSAFEPATH: '1' }];
}

if (WINDOWS && process.env.HASKAP_MODELAUDIT) {
  const before = childProcess.spawn;
  childProcess.spawn = function haskapModelAudit(command, args, options, ...rest) {
    if (command !== 'modelaudit' || !Array.isArray(args)) {
      return before.call(this, command, args, options, ...rest);
    }
    const [program, words, env] = modelAudit(
      process.env.HASKAP_MODELAUDIT, args, options?.env || process.env);
    return before.call(this, program, words, { ...options, env }, ...rest);
  };
  syncBuiltinESMExports();
}

// Gives ``env`` a Codex home of the run's own (CODEX_HOME: HOME/.codex, made if missing) when it
// names none and this process has a HOME: on Windows Codex finds this user's own profile
// (C:\Users\<name>\.codex, which its jail may not read) whatever USERPROFILE says.
function ownHome(env) {
  const home = env.CODEX_HOME || process.env.CODEX_HOME
    || (process.env.HOME ? join(process.env.HOME, '.codex') : '');
  if (!home) {
    return;
  }
  mkdirSync(home, { recursive: true });
  env.CODEX_HOME = home;
}

// Puts the folder of programs the Codex at ``real`` ships beside it (codex-path: its ripgrep)
// first on the PATH of ``env``, as the wrapper does elsewhere, under the name ``env`` gives it
// (Windows' Path or PATH).
function shipped(env, real) {
  const tools = join(dirname(dirname(real)), 'codex-path');
  if (!existsSync(tools)) {
    return;
  }
  const name = Object.keys(env).find((k) => k.toUpperCase() === 'PATH') || 'PATH';
  env[name] = env[name] ? `${tools}${delimiter}${env[name]}` : tools;
}
