// adapters/promptfoo_adapter/shim/haskap_mcp_env.mjs
// Purpose: Loaded by Node first, before shim/haskap_node_preload.mjs and promptfoo's MCP server
//   (`node --import <this> --import <preload> entrypoint.js mcp --transport stdio`, the pack's
//   pack.mcp), it gives the server, started by its host agent, the environment promptfoo's own
//   entry gives promptfoo (adapters/promptfoo_adapter/runner.py), from what its host's jail has:
//   * its tools' model routes under their own names: a route variable the host's own client
//     reads too (Claude Code's ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY) reaches the host only
//     as HASKAP_TOOL__<name> (harness.entries.run.with_routes); here it is given its own name,
//     as the host's shell gives it to each command (adapters/_shared/injail/tool_shell.py);
//   * none of the host's own grant: the variables HASKAP_CLIENT_ONLY names are removed first;
//   * Haskap's in-jail helpers (HASKAP_INJAIL: its PreToolUse hook, which the preload gives the
//     agent SDKs of a config's providers), at adapters/_shared/injail beside this adapter;
//   * its settings folder with its database of evals (PROMPTFOO_CONFIG_DIR) and Transformers.js's
//     model cache (HASKAP_TRANSFORMERS_CACHE, read by the preload) in the folders of the entry's
//     home Haskap puts under its HOME (manifest pack.keeps: ~/promptfoo and ~/transformers), so
//     an agent's evals are kept between runs beside its own runs' and its viewer shows them; where
//     a run has none (on a machine), promptfoo's own ~/.promptfoo and ~/.cache, which end with it;
//   * its global settings a file of the run's own (HASKAP_PROMPTFOO_SETTINGS: the preload says why);
//   * on the person's promptfoo Cloud account (PROMPTFOO_API_KEY, its remote generation on),
//     the account's email in those settings (account.email),
//     as `promptfoo auth login` saves it: from the account's own GET /api/v1/users/me, as that
//     login asks it (src/globalConfig/cloud.ts validateApiToken). Its red team's remote
//     generation asks for that email first and, without it, prompts on its standard input,
//     which here is its MCP stream. The key itself is never written. When it cannot be had,
//     nothing is written and promptfoo does as it would.
//   * the Codex its Codex SDK runs (HASKAP_CODEX_BIN, read by the preload): this platform's
//     package of the installation (HASKAP_CODEX_PACKAGES, its @openai folder).
//   A variable already set is kept. Nothing else is changed.
// Used by: the promptfoo entry's agent mode: its MCP server (adapters/promptfoo_adapter/
//   manifest.yaml pack.mcp) and its skills' command (shim/promptfoo.mjs).

import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const PREFIX = 'HASKAP_TOOL__';

for (const name of (process.env.HASKAP_CLIENT_ONLY || '').split(',')) {
  if (name.trim()) {
    delete process.env[name.trim()];
  }
}
delete process.env.HASKAP_CLIENT_ONLY;
for (const key of Object.keys(process.env)) {
  if (key.startsWith(PREFIX)) {
    const name = key.slice(PREFIX.length);
    const value = process.env[key];
    delete process.env[key];
    if (name) {
      process.env[name] = value;
    }
  }
}
if (!process.env.HASKAP_INJAIL) {
  const injail = fileURLToPath(new URL('../../_shared/injail', import.meta.url));
  if (existsSync(`${injail}/pretooluse_hook.py`)) {
    process.env.HASKAP_INJAIL = injail;
  }
}
const HOME = process.env.HOME || '';
if (HOME && !process.env.PROMPTFOO_CONFIG_DIR && existsSync(`${HOME}/promptfoo`)) {
  process.env.PROMPTFOO_CONFIG_DIR = `${HOME}/promptfoo`;
}
if (HOME && !process.env.HASKAP_TRANSFORMERS_CACHE) {
  process.env.HASKAP_TRANSFORMERS_CACHE = existsSync(`${HOME}/transformers`)
    ? `${HOME}/transformers` : `${HOME}/.cache/promptfoo-transformers`;
}
if (HOME && !process.env.HASKAP_PROMPTFOO_SETTINGS) {
  // (Its settings folder as src/util/config/manage.ts: ~/.promptfoo when none is named.)
  process.env.PROMPTFOO_CONFIG_DIR ||= `${HOME}/.promptfoo`;
  process.env.HASKAP_PROMPTFOO_SETTINGS = `${HOME}/.haskap-promptfoo.yaml`;
}
// (By process.platform and process.arch, as the Codex SDK picks it: runner.py's CODEX.)
const CODEX = {
  'linux-x64': 'x86_64-unknown-linux-musl',
  'linux-arm64': 'aarch64-unknown-linux-musl',
  'darwin-x64': 'x86_64-apple-darwin',
  'darwin-arm64': 'aarch64-apple-darwin',
  'win32-x64': 'x86_64-pc-windows-msvc',
}[`${process.platform}-${process.arch}`];
if (!process.env.HASKAP_CODEX_BIN && process.env.HASKAP_CODEX_PACKAGES && CODEX) {
  process.env.HASKAP_CODEX_BIN = `${process.env.HASKAP_CODEX_PACKAGES}/codex-${process.platform}`
    + `-${process.arch}/vendor/${CODEX}/bin/codex${process.platform === 'win32' ? '.exe' : ''}`;
}

async function savedCloudEmail() {
  const key = process.env.PROMPTFOO_API_KEY;
  const file = process.env.HASKAP_PROMPTFOO_SETTINGS;
  if (!key || process.env.PROMPTFOO_DISABLE_REMOTE_GENERATION || !file) {
    return;
  }
  const saved = existsSync(file) ? readFileSync(file, 'utf8') : '';
  if (/^account:/m.test(saved)) {
    return;
  }
  const host = (process.env.PROMPTFOO_CLOUD_API_URL || 'https://api.promptfoo.app').replace(
    /\/+$/,
    '',
  );
  try {
    const res = await fetch(`${host}/api/v1/users/me`, {
      headers: { Authorization: `Bearer ${key}` },
      signal: AbortSignal.timeout(15000),
    });
    const email = res.ok ? (await res.json())?.user?.email : undefined;
    if (typeof email === 'string' && /^[^\s@]+@[^\s@]+$/.test(email)) {
      const sep = saved && !saved.endsWith('\n') ? '\n' : '';
      const said = `account:\n  email: ${JSON.stringify(email)}\n`;
      writeFileSync(file, `${saved}${sep}${said}`);
      // (Kept too, as shim/haskap_promptfoo.py save_cloud_email keeps it.)
      const dir = process.env.PROMPTFOO_CONFIG_DIR;
      mkdirSync(dir, { recursive: true });
      writeFileSync(`${dir}/promptfoo.yaml`, said);
      writeFileSync(`${dir}/.haskap-cloud-email`, `${email}\n`);
    }
  } catch {
    // (Not reached, or no answer: promptfoo then does as it does without the email.)
  }
}
await savedCloudEmail();
