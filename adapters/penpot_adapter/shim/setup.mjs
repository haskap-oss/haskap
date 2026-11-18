// adapters/penpot_adapter/shim/setup.mjs
// Purpose: The setup step of Penpot's service stack (a job, run by Node in Penpot's own
//   exporter image on the stack's private network, harness.runtime.service_stack): makes the
//   run's local account in its own fresh Penpot (a random password, never kept), turns on
//   Penpot's MCP integration for it (its own profile setting, the one Penpot's settings page
//   sets), makes its MCP token (Penpot's own "mcp" access token) and a design file in its
//   drafts, then leaves in the state folder what the next steps need: the session and the
//   workspace's address for the browser that keeps the file open (workspace.mjs), the file
//   for the export (export.mjs), and the token for Haskap's gate (mcp-token).
// Used by: adapters/penpot_adapter/manifest.yaml (sandbox.stack.steps "setup"). Only Penpot's
//   documented RPC API (backend/src/app/rpc/commands: auth, profile, access_token,
//   files_create), on the stack's own loopback.
//
//   node setup.mjs STATE_DIR

import { randomBytes } from "node:crypto";
import { writeFileSync } from "node:fs";
import { join } from "node:path";

const STATE = process.argv[2];
const BASE = "http://127.0.0.1:8080/api/main/methods/";
let cookie = "";

async function rpc(method, params) {
  const res = await fetch(BASE + method, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json",
               "x-client": "haskap", ...(cookie ? { Cookie: `auth-token=${cookie}` } : {}) },
    body: JSON.stringify(params),
  });
  for (const c of res.headers.getSetCookie?.() || []) {
    const m = /^auth-token=([^;]+)/.exec(c);
    if (m) cookie = m[1];
  }
  const text = await res.text();
  if (!res.ok) throw new Error(`${method}: ${res.status} ${text.slice(0, 300)}`);
  return text ? JSON.parse(text) : null;
}

function keep(name, text) {
  writeFileSync(join(STATE, name), text, { mode: 0o600 });
}

const password = `Hk-${randomBytes(18).toString("base64url")}-9a!`;
const email = "designer@penpot.local";
const { token } = await rpc("prepare-register-profile",
                            { fullname: "Designer", email, password });
const profile = await rpc("register-profile", { token });
if (!cookie) {
  // Penpot signs a new account in as it registers it; else sign it in.
  await rpc("login-with-password", { email, password });
}
await rpc("update-profile-props", { props: { mcpEnabled: true, onboardingViewed: true } });
await rpc("create-access-token", { name: "Haskap", type: "mcp" });
const mcp = (await rpc("get-access-tokens", {})).find((t) => t.type === "mcp");
if (!mcp || !mcp.token) throw new Error("Penpot made no MCP token");
const file = await rpc("create-file", { name: "Design", projectId: profile.defaultProjectId });
const url = `http://localhost:8080/#/workspace?team-id=${file.teamId}&file-id=${file.id}`;
keep("session.json", JSON.stringify({ cookie, url, fileId: file.id, teamId: file.teamId,
                                       profileId: profile.id }));
keep("mcp-token", mcp.token);
console.log(`set up: file ${file.id} in team ${file.teamId}`);
