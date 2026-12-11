// adapters/promptfoo_mcp_adapter/shim/haskap_node_preload.mjs
// (A copy of adapters/promptfoo_adapter/shim/haskap_node_preload.mjs, for promptfoo's MCP server.)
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
//     through, shim/haskap_codex), after the config's own settings so they win.
//   Everything else (promptfoo, each package's own code, the config's options) runs as it is.
// Used by: the promptfoo-mcp skill pack's MCP server (its manifest pack.mcp: node --import,
//   after shim/haskap_mcp_env.mjs).

import { spawn } from 'node:child_process';
import { registerHooks } from 'node:module';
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
const HOOK = !INJAIL ? '' : HELPER ? `${HELPER} ${INJAIL}/pretooluse_hook.py ${INJAIL}`
  : `/usr/bin/python3 -I ${INJAIL}/pretooluse_hook.py ${INJAIL}`;
// Seconds Haskap's check may take before a command (Claude Code's adapter gives the same).
const HOOK_TIMEOUT = 600;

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
    const child = spawn(HELPER || '/usr/bin/python3',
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
    hooks.PreToolUse = [{ matcher: 'Bash', hooks: [haskapPreToolUse], timeout: HOOK_TIMEOUT },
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
        given.codexPathOverride = wrapper;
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
        given.env = env;
      } else if (real) {
        process.env.HASKAP_CODEX_BIN = real;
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
          `command=${toml(HOOK)}, timeout=${HOOK_TIMEOUT}}]}]`,
      ];
      super(given);
    }
  };
}
