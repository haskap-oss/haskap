// adapters/vane_adapter/ask.mjs
// Purpose: Asks Vane one question inside its jail, headless: starts its own standalone server
//   (the installation's .next/standalone/server.js, unmodified) on loopback, waits until it
//   answers, posts the question to its documented API (POST /api/search, docs/API/SEARCH.md at
//   v1.12.1), writes the answer and its sources to the outputs folder, and stops the server.
//   Its search provider is a SearxNG URL (config.json, written by runner.py); that URL is a
//   small relay here, on loopback, that passes each search to Haskap's search in SearxNG's
//   shape (harness.entries.search_service.SEARXNG_PATH, with the run's search grant, which
//   Vane never sees) and notes what each search returned (HASKAP_SEARCH_NOTES), so the runner
//   can check the answer cites what was found.
// Used by: adapters/vane_adapter/runner.py (argv: the pinned Node, this file). Node's own
//   modules only.
//
// Environment (all set by the runner): VANE_SERVER (server.js), VANE_DATA (its DATA_DIR),
// VANE_PORT, RELAY_PORT, HASKAP_SEARXNG (Haskap's SearxNG-shaped search, its grant in the
// path), HASKAP_SEARCH_NOTES, VANE_QUESTION (a file), VANE_HISTORY (a file, optional),
// VANE_MODEL, VANE_MODE, VANE_SOURCES (comma-separated), VANE_INSTRUCTIONS (optional), OUTPUTS.
//
// Writes OUTPUTS/answer.json {question, answer, sources: [{n, title, url, snippet}]} and
// OUTPUTS/answer.md (the answer, then its numbered sources). Exits 0 when Vane answered, 1
// otherwise (the reason on stderr).

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const env = process.env;
const STARTUP_MS = 90_000;
const ANSWER_MS = 540_000;

function note(row) {
  if (!env.HASKAP_SEARCH_NOTES) return;
  try { fs.appendFileSync(env.HASKAP_SEARCH_NOTES, JSON.stringify(row) + '\n'); } catch { /* noted best-effort */ }
}

// The relay Vane's SearxNG URL points at: /search?q=... passed on to Haskap's search.
function relay() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (req.method !== 'GET' || url.pathname !== '/search') { res.writeHead(404).end(); return; }
    const target = new URL(env.HASKAP_SEARXNG.replace(/\/$/, '') + '/search');
    url.searchParams.forEach((v, k) => target.searchParams.append(k, v));
    const q = url.searchParams.get('q') || '';
    const out = http.get(target, { timeout: 300_000 }, (up) => {
      const chunks = [];
      up.on('data', (c) => chunks.push(c));
      up.on('end', () => {
        const body = Buffer.concat(chunks);
        let urls = [];
        try { urls = (JSON.parse(body.toString('utf8')).results || []).map((r) => r.url).filter((u) => typeof u === 'string'); } catch { urls = []; }
        note({ query: q, status: up.statusCode, results: urls });
        res.writeHead(up.statusCode || 502, { 'Content-Type': 'application/json' });
        res.end(body);
      });
    });
    out.on('error', (e) => {
      note({ query: q, status: 0, results: [], error: String(e.message || e).slice(0, 300) });
      res.writeHead(502, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ query: q, results: [], suggestions: [] }));
    });
  });
  return new Promise((resolve) => server.listen(Number(env.RELAY_PORT), '127.0.0.1', () => resolve(server)));
}

function request(method, port, p, body, timeout) {
  return new Promise((resolve, reject) => {
    const data = body ? Buffer.from(JSON.stringify(body)) : null;
    const req = http.request({ host: '127.0.0.1', port, path: p, method, timeout,
      headers: data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {} }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString('utf8') }));
    });
    req.on('timeout', () => req.destroy(new Error('timed out')));
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitUp(port, child) {
  const end = Date.now() + STARTUP_MS;
  while (Date.now() < end) {
    if (child.exitCode !== null) throw new Error(`Vane's server stopped as it started (status ${child.exitCode})`);
    try {
      const r = await request('GET', port, '/api/providers', null, 5000);
      if (r.status === 200) return;
    } catch { /* not up yet */ }
    await sleep(300);
  }
  throw new Error("Vane's server did not start in time");
}

function markdown(question, answer, sources) {
  const lines = [answer.trim(), ''];
  if (sources.length) {
    lines.push('## Sources', '');
    for (const s of sources) lines.push(`${s.n}. [${s.title || s.url}](${s.url})`);
  }
  return lines.join('\n') + '\n';
}

async function main() {
  const question = fs.readFileSync(env.VANE_QUESTION, 'utf8').trim();
  let history = [];
  if (env.VANE_HISTORY) {
    try {
      const h = JSON.parse(fs.readFileSync(env.VANE_HISTORY, 'utf8'));
      history = (Array.isArray(h) ? h : []).filter((x) => Array.isArray(x) && x.length === 2
        && ['human', 'assistant'].includes(x[0]) && typeof x[1] === 'string').slice(-12);
    } catch { history = []; }
  }
  const searx = await relay();
  const port = Number(env.VANE_PORT);
  const child = spawn(process.execPath, [env.VANE_SERVER], {
    cwd: path.dirname(env.VANE_SERVER),
    env: { PATH: '/usr/bin:/bin', HOME: env.HOME, TMPDIR: env.TMPDIR, LANG: 'C.UTF-8',
      NODE_ENV: 'production', PORT: String(port), HOSTNAME: '127.0.0.1', DATA_DIR: env.VANE_DATA,
      NEXT_TELEMETRY_DISABLED: '1', DO_NOT_TRACK: '1' },
    stdio: ['ignore', 'inherit', 'inherit'],
  });
  try {
    await waitUp(port, child);
    const r = await request('POST', port, '/api/search', {
      chatModel: { providerId: 'haskap', key: env.VANE_MODEL },
      embeddingModel: { providerId: 'haskap', key: env.VANE_MODEL },
      optimizationMode: env.VANE_MODE || 'speed',
      sources: (env.VANE_SOURCES || 'web').split(',').filter(Boolean), query: question, history,
      stream: false,
      ...(env.VANE_INSTRUCTIONS ? { systemInstructions: env.VANE_INSTRUCTIONS } : {}),
    }, ANSWER_MS);
    if (r.status !== 200) throw new Error(`Vane answered ${r.status}: ${r.text.slice(0, 400)}`);
    const doc = JSON.parse(r.text);
    const answer = String(doc.message || '');
    const sources = (Array.isArray(doc.sources) ? doc.sources : []).map((s, i) => ({
      n: i + 1, title: String((s.metadata || {}).title || ''), url: String((s.metadata || {}).url || ''),
      snippet: String(s.content || '').slice(0, 600) }));
    fs.writeFileSync(path.join(env.OUTPUTS, 'answer.json'), JSON.stringify({ question, answer, sources }, null, 1) + '\n');
    fs.writeFileSync(path.join(env.OUTPUTS, 'answer.md'), markdown(question, answer, sources));
    if (!answer.trim()) throw new Error('Vane gave no answer');
  } finally {
    child.kill('SIGTERM');
    searx.close();
  }
}

main().then(() => process.exit(0), (e) => { process.stderr.write(`ask.mjs: ${e && e.message ? e.message : e}\n`); process.exit(1); });
