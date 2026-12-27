#!/usr/bin/env node
// adapters/pm_claude_skills_adapter/shim/pm_claude_skills.mjs
// Purpose: The library's own CLI (bin/cli.mjs of its pinned source) as `pm-claude-skills` in a
//   run. Its model calls (run, chain, pipeline, mission, council, prove, test, generate, migrate)
//   go to the run's own routes to each provider (manifest pack.tool_routes: PM_CLI_*), never to a
//   provider with a key: its Anthropic client reads the address from its environment, and the fixed
//   addresses its council has are sent there here. Its downloads go out through the run's proxy.
//   Its schedules are kept by Haskap (schedules.mjs), its Nightwatch's shift is done by the agent
//   that starts it (agent_sdk.mjs), and its playground is built before it is served (serve.mjs).
// Used by: the pm-claude-skills pack (manifest pack.adapter_tools), shim/npx.mjs,
//   tests/entries/test_pm_claude_skills.py.
import { registerHooks } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

// Provider: [the host its CLI calls, the variable it reads the key from].
const PROVIDERS = {
  ANTHROPIC: ["api.anthropic.com", "ANTHROPIC_API_KEY"],
  OPENAI: ["api.openai.com", "OPENAI_API_KEY"],
  GEMINI: ["generativelanguage.googleapis.com", "GEMINI_API_KEY"],
};

const source = process.env.PM_SKILLS_SOURCE || "";
if (!source) {
  process.stderr.write("pm-claude-skills: its library is not in this run\n");
  process.exit(127);
}
if (process.env.HTTPS_PROXY && !process.env.NODE_USE_ENV_PROXY) {
  // (Read once, as Node starts, so it starts again with it.)
  const { spawnSync } = await import("node:child_process");
  const again = spawnSync(process.execPath, process.argv.slice(1),
    { stdio: "inherit", env: { ...process.env, NODE_USE_ENV_PROXY: "1" } });
  process.exit(again.status === null ? 1 : again.status);
}

// Host: the run's own route to it, for the providers this run has.
const routes = new Map();
for (const [name, [host, key]] of Object.entries(PROVIDERS)) {
  const base = process.env[`PM_CLI_${name}_BASE_URL`];
  const grant = process.env[`PM_CLI_${name}_API_KEY`];
  delete process.env[key];
  if (!base || !grant) continue;
  process.env[key] = grant;
  routes.set(host, base.replace(/\/+$/, ""));
}
if (routes.has("api.anthropic.com")) process.env.ANTHROPIC_BASE_URL = routes.get("api.anthropic.com");

const real = globalThis.fetch;
// Its requests to a provider's own address, sent to the run's route instead.
globalThis.fetch = (input, init) => {
  if (typeof input === "string") {
    const url = new URL(input);
    const base = routes.get(url.hostname);
    if (base) return real(base + url.pathname + url.search, init);
  }
  return real(input, init);
};

// What a run has for two of its modules, by the name they are imported by.
const OURS = { "./lib/scheduler.mjs": "schedules.mjs", "@anthropic-ai/claude-agent-sdk": "agent_sdk.mjs" };
registerHooks({
  resolve: (name, context, next) => OURS[name]
    ? { url: pathToFileURL(join(import.meta.dirname, OURS[name])).href, shortCircuit: true }
    : next(name, context),
});

const args = process.argv.slice(2);
if (args[0] === "nightwatch") {
  // (It asks for a key before it asks for its agent, which needs none here.)
  process.env.ANTHROPIC_API_KEY ||= "the-runs-own-agent";
}
if (args[0] === "serve" && !args.includes("--bundle")) {
  const { serve } = await import("./serve.mjs");
  serve(source, args.slice(1));
} else {
  const cli = join(source, "bin", "cli.mjs");
  process.argv[1] = cli;
  await import(pathToFileURL(cli).href);
}
