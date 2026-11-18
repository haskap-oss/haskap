// adapters/penpot_adapter/shim/export.mjs
// Purpose: The last step of Penpot's service stack (a job run before the stack is torn down,
//   by Node in Penpot's own exporter image on the stack's private network): exports what the
//   run designed, with Penpot's own exporter, into the run's outputs folder:
//   * every board at the top of every page of the run's design file, each as a PNG, an SVG and
//     a PDF (Penpot's export-shapes, as its Export menu asks for it);
//   * the whole file as a .penpot file (Penpot's own export-binfile), to open in any Penpot and
//     keep editing.
//   It waits first until the file has stopped changing, so the workspace's last edits are
//   saved.
// Used by: adapters/penpot_adapter/manifest.yaml (sandbox.stack.end "export"). Only Penpot's
//   documented APIs (backend/src/app/rpc/commands: files, binfile; exporter/src/app/handlers:
//   export-shapes), on the stack's own loopback.
//
//   node export.mjs STATE_DIR OUT_DIR

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const [STATE, OUT] = process.argv.slice(2);
const HERE = "http://127.0.0.1:8080";
const session = JSON.parse(readFileSync(join(STATE, "session.json"), "utf8"));
const headers = { Cookie: `auth-token=${session.cookie}`, "x-client": "haskap" };
const ROOT = "00000000-0000-0000-0000-000000000000";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function rpc(method, params, accept = "application/json") {
  const res = await fetch(`${HERE}/api/main/methods/${method}`, {
    method: "POST", body: JSON.stringify(params),
    headers: { ...headers, "Content-Type": "application/json", Accept: accept } });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method}: ${res.status} ${text.slice(0, 300)}`);
  return text;
}

// The address of what Penpot made, on the stack's own loopback.
function here(uri) {
  const u = new URL(uri);
  return `${HERE}${u.pathname}${u.search}`;
}

async function fetchTo(uri, path) {
  const res = await fetch(here(uri), { headers });
  if (!res.ok) throw new Error(`${uri}: ${res.status}`);
  writeFileSync(path, Buffer.from(await res.arrayBuffer()));
}

// Waits until the file's revision has stayed the same for a few seconds (at most a minute).
async function settled() {
  let last = -1;
  let same = 0;
  for (let i = 0; i < 30 && same < 2; i++) {
    const file = JSON.parse(await rpc("get-file", { id: session.fileId }));
    same = file.revn === last ? same + 1 : 0;
    last = file.revn;
    if (same < 2) await sleep(2000);
  }
  return JSON.parse(await rpc("get-file", { id: session.fileId }));
}

const used = new Set();
function nameFor(text) {
  const base = (text || "design").replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").trim().slice(0, 80)
    || "design";
  let name = base;
  for (let i = 2; used.has(name.toLowerCase()); i++) name = `${base}-${i}`;
  used.add(name.toLowerCase());
  return name;
}

async function exportShape(pageId, objectId, type, name) {
  const t = (k, v) => [`~:${k}`, v];
  const one = ["^ ", ...t("file-id", `~u${session.fileId}`), ...t("page-id", `~u${pageId}`),
    ...t("object-id", `~u${objectId}`), ...t("type", `~:${type}`), ...t("suffix", ""),
    ...t("scale", 1), ...t("name", name)];
  const body = ["^ ", ...t("cmd", "~:export-shapes"), ...t("wait", true),
    ...t("profile-id", `~u${session.profileId}`), ...t("exports", [one])];
  const res = await fetch(`${HERE}/api/export`, {
    method: "POST", body: JSON.stringify(body),
    headers: { ...headers, "Content-Type": "application/transit+json",
               Accept: "application/transit+json" } });
  const text = await res.text();
  if (!res.ok) throw new Error(`export ${name}.${type}: ${res.status} ${text.slice(0, 300)}`);
  // Its answer is the exported resource, its address a transit URI ({"~#uri": "http://..."}).
  const uri = (/(?:~r|"~#uri":")(https?:\/\/[^"\s]+)/.exec(text) || [])[1];
  if (!uri) throw new Error(`export ${name}.${type}: no file came back: ${text.slice(0, 300)}`);
  return uri;
}

mkdirSync(OUT, { recursive: true });
const file = await settled();
const data = file.data;
let made = 0;
const problems = [];
for (const pageId of data.pages) {
  const page = data.pagesIndex[pageId];
  const boards = Object.values(page.objects).filter(
    (o) => o.type === "frame" && o.id !== ROOT && o.parentId === ROOT);
  for (const board of boards) {
    const name = nameFor(data.pages.length > 1 ? `${page.name} - ${board.name}` : board.name);
    for (const type of ["png", "svg", "pdf"]) {
      try {
        await fetchTo(await exportShape(pageId, board.id, type, name), join(OUT, `${name}.${type}`));
        made++;
      } catch (e) {
        problems.push(String(e.message || e));
        console.log(`not exported: ${problems.at(-1)}`);
      }
    }
  }
}
// The whole file, to keep editing in Penpot (its Export as .penpot).
const sse = await rpc("export-binfile", { fileId: session.fileId }, "text/event-stream");
const end = sse.split(/\n\n/).find((b) => /^event: end$/m.test(b));
// Its last event names where the file is, as a transit URI ("~rhttp://...") somewhere in it.
const said = end ? end.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5))
  .join("\n") : "";
const uri = (/(?:~r|"~#uri":")(https?:\/\/[^"\s]+)/.exec(said)
             || /(https?:\/\/[^"\s]+)/.exec(said) || [])[1];
if (!uri) throw new Error(`Penpot did not export the .penpot file: ${sse.slice(-300)}`);
await fetchTo(uri, join(OUT, `${nameFor(file.name)}.penpot`));
console.log(`exported ${made} files and the .penpot file`);
if (!made) {
  console.log("no board at the top of any page to export");
  process.exit(3);
}
