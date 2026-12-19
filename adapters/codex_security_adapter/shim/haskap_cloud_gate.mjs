// adapters/codex_security_adapter/shim/haskap_cloud_gate.mjs
// Purpose: Holds each upload Codex Security makes to Codex Security Cloud until the person
//   says yes. Loaded before its CLI (node --import), it stands in front of the one fetch its
//   Cloud publishers call (cli.ts cloudFetch, cloud-publish.ts, external-findings-publish.ts,
//   private-finding-import.ts: all globalThis.fetch). A request to its Cloud API
//   (CODEX_SECURITY_CLOUD_BASE_URL, Haskap's proxy) that writes (anything but GET and HEAD) is
//   recorded with its whole body, shown to the person through Haskap's ask socket
//   (HASKAP_ASK_SOCKET) with what it uploads (the scan, the findings with their severity,
//   title and place, the destination repository, the report file), and sent only on their
//   "Upload it" (or an earlier "Upload it and the rest"); a "Don't upload", no answer or no
//   way to ask refuses it and every later upload of the run, answered 403 as a refusing Cloud
//   would be, so nothing is sent. Reads (its repository lookups, its readbacks) go as they
//   are. Every other request is untouched.
// Used by: adapters/codex_security_adapter/runner.py (its Cloud commands:
//   node --import <this> codex-security.mjs ...).
//
// Files written to HASKAP_CLOUD_OUT (the run's outputs, cloud/): uploads.json
//   ({"uploads": [{"n", "method", "path", "what", "decision" (uploaded, declined, stopped,
//   unanswered), "status", "file"}]}), kept current after each upload, and upload-<n>.json
//   (or upload-<n>-<field>.<ext> for a form's file), each upload's body as it would be sent.

import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { connect } from "node:net";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const BASE = (process.env.CODEX_SECURITY_CLOUD_BASE_URL ?? "").replace(/\/+$/u, "");
const OUT = process.env.HASKAP_CLOUD_OUT ?? "";
// Haskap's questions are at most 4000 characters (harness.entries.ask_person.MAX_QUESTION).
const MAX_QUESTION = 3800;
const UPLOAD = "Upload it", ALL = "Upload it and the rest", NONE = "Don't upload";
// How long each upload may take once the person said yes (upstream's own budgets: 30 s for a
// scan's findings, 60 s for its imports), the person's thinking time apart.
const TIMEOUT_MS = { "/cli/findings": 30_000 };
const original = globalThis.fetch;
const uploads = [];
// "" while each upload is asked about; "all" after "Upload it and the rest"; else why every
// later upload is refused.
let mode = "";

function save() {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, "uploads.json"), JSON.stringify({ uploads }, null, 1));
}

function keep(name, data) {
  if (!OUT) return "";
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, name), data);
  return name;
}

// What sends one line to Haskap's ask socket and prints the one it answers, on Windows, where
// Node connects to named pipes alone and not to a Unix socket (adapters/_shared/injail/
// unix_client.py does): its own folder, the socket.
const ASK_BY_PYTHON = `
import sys
sys.path.insert(0, sys.argv[1])
import unix_client
with unix_client.connect(sys.argv[2]) as s:
    s.sendall(sys.stdin.buffer.readline())
    data = b""
    while b"\\n" not in data:
        chunk = s.recv(1 << 16)
        if not chunk:
            break
        data += chunk
sys.stdout.buffer.write(data)
`;

// Returns: What Haskap's ask socket ``path`` answers to ``line``, as text, asked by the run's
//   Python (PYTHON). Rejects when it could not be asked.
function askByPython(path, line) {
  return new Promise((resolve, reject) => {
    const shared = fileURLToPath(new URL("../../_shared/injail/", import.meta.url));
    const p = spawn(process.env.PYTHON || "python", ["-I", "-c", ASK_BY_PYTHON, shared, path],
                    { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    let data = "", said = "";
    p.stdout.setEncoding("utf8").on("data", (chunk) => { data += chunk; });
    p.stderr.setEncoding("utf8").on("data", (chunk) => { said += chunk; });
    p.stdin.on("error", () => {});
    p.on("error", reject);
    p.on("close", (code) => (code === 0 ? resolve(data)
      : reject(new Error(said.trim().split("\n").pop() || `exit code ${code}`))));
    p.stdin.end(line);
  });
}

// Returns: The person's answer ({"answered", "choice", ...}) to ``question`` through
//   Haskap's ask socket, or {"answered": false, "why"} when the run cannot ask.
function ask(question, choices) {
  const path = process.env.HASKAP_ASK_SOCKET ?? "";
  if (!path) return Promise.resolve({ answered: false, why: "this run has no way to ask" });
  const line = JSON.stringify({ op: "ask", question: question.slice(0, MAX_QUESTION),
                                choices, other: false }) + "\n";
  if (process.platform === "win32") {
    return askByPython(path, line).then((data) => {
      const got = JSON.parse(data.split("\n", 1)[0] || "{}");
      return got && typeof got === "object" ? got : { answered: false, why: "no answer" };
    }).catch((err) => ({ answered: false, why: `Haskap could not be asked (${err.message})` }));
  }
  return new Promise((resolve) => {
    let data = "";
    const sock = connect(path);
    sock.setEncoding("utf8");
    sock.on("connect", () => {
      sock.write(line);
    });
    sock.on("data", (chunk) => {
      data += chunk;
      if (data.includes("\n")) sock.end();
    });
    sock.on("error", (err) =>
      resolve({ answered: false, why: `Haskap could not be asked (${err.message})` }));
    sock.on("close", () => {
      try {
        const got = JSON.parse(data.split("\n", 1)[0] || "{}");
        resolve(got && typeof got === "object" ? got : { answered: false, why: "no answer" });
      } catch {
        resolve({ answered: false, why: "no answer" });
      }
    });
  });
}

function where(location) {
  if (!location || typeof location !== "object") return "";
  const line = location.startLine ?? location.start_line ?? location.line;
  return location.path ? ` (${location.path}${line ? `:${line}` : ""})` : "";
}

function findingLines(findings, severity, title, place) {
  return findings.map((f) => `- [${severity(f) ?? "?"}] ${title(f) ?? "(untitled)"}${place(f)}`);
}

// Returns: {what, lines} for an upload: what it is in words, and the lines that show it.
async function describe(path, body) {
  if (body instanceof FormData) {
    const lines = [];
    for (const [field, value] of body.entries()) {
      if (typeof value === "string") lines.push(`${field}: ${value}`);
      else lines.push(`${field}: the file ${value.name || "(unnamed)"}, ${value.size} bytes`);
    }
    return { what: "a findings report file for its private import inbox", lines };
  }
  let doc;
  try {
    doc = JSON.parse(typeof body === "string" ? body : "");
  } catch {
    return { what: `a request to ${path}`, lines: [] };
  }
  if (path === "/cli/findings") {
    const scan = doc.scan ?? {};
    const target = scan.target?.displayName ?? scan.target?.targetId ?? "";
    const findings = Array.isArray(doc.findings) ? doc.findings : [];
    return {
      what: `scan ${scan.id ?? "(unnamed)"}${target ? ` of ${target}` : ""} with ` +
        `${findings.length} finding${findings.length === 1 ? "" : "s"}`,
      lines: findingLines(findings, (f) => f.severity?.level, (f) => f.title,
                          (f) => where(f.locations?.[0])),
    };
  }
  if (/\/finding_imports$/u.test(path)) {
    const items = Array.isArray(doc.items) ? doc.items : [];
    const repo = doc.repository ?? {};
    return {
      what: `${items.length} imported finding${items.length === 1 ? "" : "s"} from ` +
        `${doc.source?.provider ?? "a scanner"} (${doc.source?.source_key ?? ""}) for ` +
        `repository ${repo.id ?? "?"} (environment ${repo.environment_id ?? "?"})`,
      lines: findingLines(items, (i) => i.evidence?.severity, (i) => i.evidence?.title,
                          (i) => where(i.evidence?.locations?.[0])),
    };
  }
  if (path === "/finding-imports/jobs") {
    const target = (doc.default_targets ?? [])[0] ?? {};
    return {
      what: `starting the import of its uploaded report (${doc.input?.format ?? "?"}) from ` +
        `${doc.source?.provider ?? "a scanner"} (${doc.source?.source_key ?? ""}) into ` +
        `repository ${target.repo_id ?? "?"}`,
      lines: [],
    };
  }
  return { what: `a request to ${path}`, lines: [] };
}

// Returns: The file(s) an upload's body is kept in, named for upload ``n``.
async function keepBody(n, body) {
  if (body instanceof FormData) {
    const names = [];
    for (const [field, value] of body.entries()) {
      if (typeof value !== "string") {
        const ext = (value.name || "").split(".").pop() || "bin";
        names.push(keep(`upload-${n}-${field}.${ext}`, Buffer.from(await value.arrayBuffer())));
      }
    }
    return names.join(", ");
  }
  return keep(`upload-${n}.json`, typeof body === "string" ? body : String(body ?? ""));
}

function refused(why) {
  return new Response(JSON.stringify({ error: { code: "haskap_not_approved", message:
    `Haskap: not uploaded (${why}); nothing was sent to Codex Security Cloud` } }),
    { status: 403, headers: { "Content-Type": "application/json" } });
}

globalThis.fetch = async function haskapCloudGate(input, init = {}) {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input?.url;
  const method = String(init?.method ?? (input instanceof Request ? input.method : "GET"))
    .toUpperCase();
  if (!BASE || typeof url !== "string" || !url.startsWith(BASE + "/") || method === "GET" ||
      method === "HEAD") {
    return original(input, init);
  }
  const path = url.slice(BASE.length).split("?", 1)[0];
  const body = init?.body;
  const { what, lines } = await describe(path, body);
  const u = { n: uploads.length + 1, method, path, what, decision: "", status: null, file: "" };
  uploads.push(u);
  u.file = await keepBody(u.n, body);
  if (mode && mode !== "all") {
    u.decision = mode;
  } else if (mode === "all") {
    u.decision = "uploaded";
  } else {
    const head = `Codex Security would upload this to Codex Security Cloud on your ChatGPT ` +
      `account (chatgpt.com):\n\n${what[0].toUpperCase()}${what.slice(1)}.\n\n`;
    const tail = `\n\nUpload it? Nothing goes to Codex Security Cloud unless you say so; ` +
      `all it would upload is in the run's outputs (cloud/${u.file || "uploads.json"}).`;
    let shown = lines.join("\n");
    const room = Math.max(200, MAX_QUESTION - head.length - tail.length - 20);
    if (shown.length > room) shown = shown.slice(0, room).trimEnd() + "\n[...]";
    const got = await ask(head + shown + tail, [
      { label: UPLOAD, detail: "Send this to Codex Security Cloud now." },
      { label: ALL, detail: "Send this and every later upload of this command without asking." },
      { label: NONE, detail: "Keep this and everything else it would upload back." },
    ]);
    const choice = got?.answered ? got.choice : null;
    if (choice === 0 || choice === 1) {
      u.decision = "uploaded";
      if (choice === 1) mode = "all";
    } else {
      u.decision = got?.answered ? "declined" : "unanswered";
      mode = u.decision === "declined" ? "stopped" : "unanswered";
    }
  }
  save();
  if (u.decision !== "uploaded") {
    process.stderr.write(`haskap: not uploaded to Codex Security Cloud (${what}): ` +
      `${u.decision === "unanswered" ? "no answer came" : "you said no"}\n`);
    return refused(u.decision === "unanswered" ? "no answer came" : "the person said no");
  }
  // The person's time to answer is not the upload's: its own deadline starts now. (A stop of
  // the run still ends it: Haskap stops the process.)
  const sent = { ...init, signal: AbortSignal.timeout(TIMEOUT_MS[path] ?? 60_000) };
  try {
    const resp = await original(input, sent);
    u.status = resp.status;
    return resp;
  } finally {
    save();
  }
};
