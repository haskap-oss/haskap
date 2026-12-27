// adapters/slidev_adapter/shim/slidev_mcp.mjs
// Purpose: Slidev's own MCP server (`slidev mcp <deck>`, over stdio) as its host's tools from the
//   start of a run. Upstream's server takes one deck's file when it starts and ends when that file is
//   not there yet, while a host starts its servers before the deck is written. So this passes the
//   host's messages on to upstream's own server: one started for each deck as a tool first names it
//   (the `deck` this adds to each tool, slides.md when it is left out), its tools and words read from
//   one started on an empty deck of its own. slidev-goto-slide, which upstream gives only on a deck's
//   running dev server, is asked of that server (`port`, 3030 when left out).
//   Usage: slidev_mcp.mjs <slidev.mjs>
// Used by: the slidev entry (manifest pack.mcp), tests/entries/test_slidev_pack.py.
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

const SLIDEV = process.argv[2];
const DECK = { type: "string", description: "The deck's Markdown file (default: slides.md)." };
// Upstream's own words for the tool its dev server adds (packages/slidev/node/mcp/server.ts).
const GOTO = {
  name: "slidev-goto-slide", title: "Go to slide",
  description: "Navigate the live presentation (all connected browsers) to a given slide, e.g. to visually "
    + "verify a slide after editing it. Only while the deck's dev server runs.",
  inputSchema: { type: "object", required: ["no"], properties: {
    no: { type: "integer", minimum: 1, description: "Slide number (1-based, as displayed in the presentation)" },
    clicks: { type: "integer", minimum: 0, description: "Click animation step to reveal (defaults to 0)" },
    port: { type: "integer", description: "The dev server's port (default: 3030)." } } },
  annotations: { idempotentHint: true },
};
const servers = new Map();
let hello = { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "haskap", version: "1" } };

// Upstream's server for one deck: ``ask`` sends it a request and gives its answer.
class Server {
  constructor(deck) {
    this.waiting = new Map();
    this.next = 1;
    this.said = "";
    this.ended = false;
    this.child = spawn(process.execPath, [SLIDEV, "mcp", deck], { stdio: ["pipe", "pipe", "pipe"] });
    this.child.stderr.on("data", (d) => { this.said = (this.said + d).slice(-2000); });
    this.child.stdin.on("error", () => {});
    this.child.on("error", (e) => this.end(e.message));
    this.child.on("exit", () => this.end(this.said.trim() || "it ended"));
    createInterface({ input: this.child.stdout }).on("line", (line) => {
      let m;
      try { m = JSON.parse(line); } catch { return; }
      const done = this.waiting.get(m.id);
      if (done) { this.waiting.delete(m.id); done(m); }
    });
    this.hello = this.ask("initialize", hello).then((m) => {
      this.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
      return m;
    });
  }

  // Answers everything still waiting with why the server ended.
  end(why) {
    this.ended = true;
    for (const done of this.waiting.values()) {
      done({ error: { code: -32000, message: `Slidev's MCP server ended: ${why}` } });
    }
    this.waiting.clear();
  }

  ask(method, params) {
    if (this.ended) return Promise.resolve({ error: { code: -32000, message: "Slidev's MCP server ended" } });
    const id = this.next++;
    return new Promise((done) => {
      this.waiting.set(id, done);
      this.child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
    });
  }
}

// Returns: The running server of ``deck``, started when there is none.
function server(deck) {
  const had = servers.get(deck);
  if (had && !had.ended) return had;
  const made = new Server(deck);
  servers.set(deck, made);
  return made;
}

// The empty deck whose server says which tools there are.
const own = mkdtempSync(join(tmpdir(), "slidev-mcp-"));
writeFileSync(join(own, "slides.md"), "# Slides\n");
const first = () => server(join(own, "slides.md"));

const failed = (why) => ({ content: [{ type: "text", text: why }], isError: true });

// Returns: The dev server's answer to slidev-goto-slide, asked at its own /__mcp.
async function goto({ port = 3030, ...args }) {
  try {
    const r = await fetch(`http://localhost:${Number(port)}/__mcp`, { method: "POST",
      headers: { "content-type": "application/json", accept: "application/json, text/event-stream" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call",
        params: { name: GOTO.name, arguments: args } }) });
    const text = await r.text();
    const data = text.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5)).join("") || text;
    const m = JSON.parse(data);
    return m.result || failed(m.error?.message || text);
  } catch (e) {
    return failed(`No dev server answers on port ${port} (${e.cause?.code || e.message}): start it with `
      + "`slidev <deck>` first.");
  }
}

// Returns: What is answered to the host's request ``m`` ({result} or {error}).
async function answer(m) {
  if (m.method === "initialize") {
    hello = m.params || hello;
    const { result, error } = await first().hello;
    return error ? { error } : { result };
  }
  if (m.method === "ping") return { result: {} };
  if (m.method === "tools/list") {
    const { result, error } = await first().ask("tools/list", {});
    if (error) return { error };
    const tools = result.tools.map((t) => ({ ...t, inputSchema: { ...t.inputSchema, type: "object",
      properties: { ...t.inputSchema?.properties, deck: DECK } } }));
    return { result: { ...result, tools: [...tools, GOTO] } };
  }
  if (m.method === "tools/call") {
    const { deck = "slides.md", ...args } = m.params?.arguments || {};
    if (m.params?.name === GOTO.name) return { result: await goto(args) };
    const file = resolve(String(deck));
    if (!existsSync(file)) return { result: failed(`There is no deck at ${file} yet: write it first.`) };
    const { result, error } = await server(file).ask("tools/call", { ...m.params, arguments: args });
    return error ? { error } : { result };
  }
  return { error: { code: -32601, message: `Method not found: ${m.method}` } };
}

function close() {
  for (const s of servers.values()) s.child.kill();
  rmSync(own, { recursive: true, force: true });
  process.exit(0);
}

process.on("SIGTERM", close);
let open = 0;
let over = false;
createInterface({ input: process.stdin }).on("line", async (line) => {
  let m;
  try { m = JSON.parse(line); } catch { return; }
  if (m.id === undefined || !m.method) return;
  open++;
  const said = await answer(m).catch((e) => ({ error: { code: -32603, message: String(e.message || e) } }));
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: m.id, ...said }) + "\n");
  if (--open === 0 && over) close();
}).on("close", () => { over = true; if (open === 0) close(); });
