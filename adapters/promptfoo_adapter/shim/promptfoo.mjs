#!/usr/bin/env node
// adapters/promptfoo_adapter/shim/promptfoo.mjs
// Purpose: The `promptfoo` and `npx promptfoo` commands of its agent mode's skills, in the host's
//   shell: the pinned promptfoo's own command line, unmodified, on the pinned Node, with the two
//   preloads and the settings its MCP server has there (manifest pack.mcp), so a config's
//   providers, its history of evals and its switches are the same by both. With the person's
//   promptfoo Cloud account connected (PROMPTFOO_API_KEY), sharing and remote generation are its
//   own defaults again.
// Used by: the promptfoo entry's agent mode (manifest pack.adapter_tools; shim/npx.mjs),
//   tests/entries/test_promptfoo_skills.py.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

// The installation this Node is in: <install>/node/bin/node, on Windows <install>/node/node.exe.
const at = dirname(process.execPath);
const install = process.platform === "win32" ? dirname(at) : dirname(dirname(at));
const program = join(install, "node_modules", "promptfoo", "dist", "src", "entrypoint.js");
if (!existsSync(program)) {
  process.stderr.write("promptfoo: it is not in this installation\n");
  process.exit(127);
}
const cloud = process.env.PROMPTFOO_API_KEY ? {} : {
  PROMPTFOO_DISABLE_SHARING: "1",
  PROMPTFOO_DISABLE_REMOTE_GENERATION: "1",
  PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION: "1",
};
const env = {
  ...process.env,
  PROMPTFOO_DISABLE_TELEMETRY: "1",
  PROMPTFOO_DISABLE_UPDATE: "1",
  ...cloud,
  DO_NOT_TRACK: "1",
  PLAYWRIGHT_BROWSERS_PATH: join(install, "browsers"),
  PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD: "1",
  NODE_USE_ENV_PROXY: "1",
  DISABLE_AUTOUPDATER: "1",
  CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
  HASKAP_CODEX_BIN: join(install, "node_modules", "@openai", "codex-linux-x64", "vendor",
    "x86_64-unknown-linux-musl", "bin", "codex"),
};
// Returns: Node's arguments that load ``file`` of this folder first.
const first = (file) => ["--import", pathToFileURL(join(import.meta.dirname, file)).href];
const r = spawnSync(process.execPath, [...first("haskap_mcp_env.mjs"),
  ...first("haskap_node_preload.mjs"), program, ...process.argv.slice(2)],
{ stdio: "inherit", env });
process.exit(r.status === null ? 1 : r.status);
