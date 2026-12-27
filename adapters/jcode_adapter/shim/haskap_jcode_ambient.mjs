// adapters/jcode_adapter/shim/haskap_jcode_ambient.mjs
// Purpose: Runs one cycle of jcode's ambient mode in its jail. jcode's own background server
//   (`jcode serve`, ambient mode switched on in its config.toml) begins a cycle when it starts, as
//   ever; this waits until that cycle is over and ends the server, which on a computer of its own
//   would stay for the next one: here Haskap starts that at its time (ambient.py). Meanwhile:
//   * what the agent tells the person (its send_message tool and jcode's own summary of the cycle)
//     goes through the one of jcode's channels whose address can be chosen, its relay, which is
//     this program here, and from here to Haskap (sender jcode-message);
//   * what it asks permission for (its request_permission tool, which writes it into a file and goes
//     on) is asked of the person at once (sender jcode-permission). Their answer reaches the agent
//     as jcode's own replies to its messages do: as a directive, first in its next cycle, which
//     follows right away;
//   * what the person writes to it meanwhile in Telegram, in Discord or by email (``--replies``, which is
//     off: replies.py) reaches it the same way (sender jcode-replies).
// Used by: adapters/jcode_adapter/runner.py, for the entry point ``ambient``.
//
//   node haskap_jcode_ambient.mjs [--replies] -- <jcode's command>

import {spawn} from 'node:child_process';
import {randomBytes} from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import process from 'node:process';

import {send} from './haskap_send.mjs';

const HOME = process.env.JCODE_HOME;
const AMBIENT = path.join(HOME, 'ambient');
const command = process.argv.slice(process.argv.indexOf('--') + 1);
const replies = process.argv.slice(2, process.argv.indexOf('--')).includes('--replies');
let looked = 0;
const word = randomBytes(16).toString('hex');
const asked = new Set();
let telling = Promise.resolve();
let server = null;
let stopped = false;

// Returns: The JSON in ``file``, or ``other`` when there is none that can be read.
function read(file, other) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return other; }
}

// Writes ``doc`` into ``file``, whole or not at all.
function write(file, doc) {
  fs.mkdirSync(path.dirname(file), {recursive: true});
  fs.writeFileSync(`${file}.haskap`, JSON.stringify(doc));
  fs.renameSync(`${file}.haskap`, file);
}

const wait = (ms) => new Promise((done) => { setTimeout(done, ms); });
const cycles = () => {
  try { return fs.readdirSync(path.join(AMBIENT, 'transcripts')).sort(); } catch { return []; }
};

// jcode's relay: each message it posts there is told the person, one after the other.
const relay = http.createServer(async (req, res) => {
  const parts = [];
  for await (const d of req) parts.push(d);
  if (req.headers.authorization !== `Bearer ${word}`) { res.writeHead(401); res.end(); return; }
  let text = '';
  try { text = String(JSON.parse(Buffer.concat(parts).toString('utf8')).text || ''); } catch { /* none */ }
  if (text) {
    console.log(`Message: ${text}\n`);
    const said = telling.then(() => send('jcode-message', {text}));
    telling = said.catch(() => {});
    try {
      const got = await said;
      if (!got.sent) throw new Error(got.text);
    } catch (e) {
      res.writeHead(502);
      res.end(e.message);
      return;
    }
  }
  res.writeHead(200, {'content-type': 'application/json'});
  res.end('{"events":[],"next_after":0}');
});

// Gives its agent what the person wrote to it meanwhile, asked for every five seconds, or ``now``.
async function written(now = false) {
  if (!replies || (!now && Date.now() - looked < 5000)) return;
  looked = Date.now();
  const got = await send('jcode-replies', {}).catch(() => ({sent: false}));
  if (!got.sent) return;
  let more = [];
  try { more = JSON.parse(got.text); } catch { /* none */ }
  if (!more.length) return;
  for (const d of more) console.log(`You wrote: ${d.text}\n`);
  const file = path.join(AMBIENT, 'directives.json');
  write(file, [...read(file, []), ...more]);
}

// Asks the person each thing its agent newly asks permission for, and gives it their answers.
async function permissions() {
  for (const r of read(path.join(HOME, 'safety', 'queue.json'), [])) {
    if (!r?.id || asked.has(r.id)) continue;
    asked.add(r.id);
    console.log(`Asks: ${r.action}: ${r.description}\n`);
    const got = await send('jcode-permission', {request: r}).catch((e) => ({text: e.message}));
    const file = path.join(AMBIENT, 'directives.json');
    write(file, [...read(file, []), {id: `dir_${randomBytes(4).toString('hex')}`,
      text: `Your permission request ${r.id} (${r.action}: ${r.description}) was answered. ${got.text}`,
      received_at: new Date().toISOString(), in_reply_to_cycle: r.id, consumed: false}]);
  }
}

// Ends its server, and waits until it has.
async function end() {
  if (server.exitCode !== null || server.signalCode !== null) return;
  const over = new Promise((done) => { server.once('exit', done); });
  server.kill('SIGTERM');
  const kill = setTimeout(() => server.kill('SIGKILL'), 5000);
  await over;
  clearTimeout(kill);
}

// Does one cycle. Returns: Whether jcode wrote down how it went.
async function cycle() {
  const before = new Set(cycles());
  const state = path.join(AMBIENT, 'state.json');
  write(state, {last_run: null, last_summary: null, last_compactions: null,
    last_memories_modified: null, total_cycles: 0, ...read(state, {}), status: 'Idle'});
  // (One of its temporary servers, which ends with this program: one that stays ends itself after
  // five minutes without a window of the person's, however much its agent still has to do.)
  server = spawn(command[0], [...command.slice(1), '--temporary-server', '--owner-pid',
    String(process.pid), '--temp-idle-timeout-secs', '1000000000'], {stdio: ['ignore', 'ignore', 'inherit']});
  server.on('error', (e) => { console.error(`jcode could not be started: ${e.message}`); process.exit(127); });
  let fresh = [];
  while (!fresh.length && server.exitCode === null && server.signalCode === null) {
    await wait(300);
    await permissions();
    await written();
    fresh = cycles().filter((n) => n.endsWith('.json') && !before.has(n)
      && read(path.join(AMBIENT, 'transcripts', n), null));
  }
  await permissions();
  if (!fresh.length) return false;
  // (It says when it means to wake next, and tells how the cycle went, right after.)
  for (let n = 0; n < 30 && typeof read(state, {}).status === 'string'; n += 1) await wait(100);
  await wait(500);
  await telling;
  await end();
  const how = read(path.join(AMBIENT, 'transcripts', fresh.at(-1)), {});
  console.log(`${how.conversation || ''}\n\nCycle: ${how.summary || how.status}\n`);
  return true;
}

for (const s of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
  process.on(s, () => { stopped = true; if (server) server.kill(s); setTimeout(() => process.exit(143), 3000); });
}
await new Promise((done) => { relay.listen(0, '127.0.0.1', done); });
fs.appendFileSync(path.join(HOME, 'config.toml'), ['[safety]', 'desktop_notifications = false',
  'jade_relay_enabled = true', `jade_relay_api_base = "http://127.0.0.1:${relay.address().port}/"`,
  `jade_relay_token = "${word}"`, 'jade_relay_session_id = "haskap"', ''].join('\n'));
let well = await cycle();
await written(true);
while (well && !stopped
  && read(path.join(AMBIENT, 'directives.json'), []).some((d) => !d.consumed)) {
  well = await cycle();
  await written(true);
}
process.exit(well ? 0 : 1);
