// adapters/jcode_adapter/shim/haskap_jcode_door.mjs
// Purpose: The services jcode's voice speaks to, on the jail's own loopback: Nari Labs (a WebSocket that
//   turns speech into words), the person's speech service, and TypeSafe's Jev (which decides what was
//   meant for jcode, which memories matter, and its browser hand-off's steps). Each goes on to
//   Haskap on this computer (voice.py), which adds the person's key. For always-on listening it is also
//   the login service jcode asks whether the computer is locked, and, for its window titles, the Niri
//   desktop's own socket. It answers jcode alone: each request carries the run's word, which no
//   command of its model's can read.
// Used by: haskap_jcode_way.mjs.

import {createHash} from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import path from 'node:path';
import process from 'node:process';

import {send} from './haskap_send.mjs';

const WORD = process.env.HASKAP_JCODE_VOICE || '';
const SOCKET = process.env.HASKAP_JCODE_VOICE_SOCKET || '';
const POSTS = {'/v1/systemone': 'jev', '/speech': 'speech'};

// Returns: Whether request ``req`` is jcode's own.
const mine = (req) => {
  const sum = (s) => createHash('sha256').update(s).digest('hex');
  return WORD !== '' && sum(req.headers.authorization || '') === sum(`Bearer ${WORD}`);
};

// Returns: A connection to Haskap that is ``what``, or null when it is not to be had.
async function open(what) {
  const got = await send('jcode-voice', {what, word: WORD});
  if (!got.sent) return null;
  // (By its folder's descriptor: a Unix socket's path is capped at 108 bytes.)
  const folder = fs.openSync(path.dirname(SOCKET), fs.constants.O_RDONLY | fs.constants.O_DIRECTORY);
  const conn = net.connect(`/proc/self/fd/${folder}/${path.basename(SOCKET)}`);
  conn.on('connect', () => fs.closeSync(folder));
  conn.on('error', () => conn.destroy());
  conn.write(`${got.text}\n`);
  return conn;
}

// Joins ``a`` and ``b`` until either ends.
function join(a, b) {
  a.pipe(b);
  b.pipe(a);
  for (const [x, y] of [[a, b], [b, a]]) {
    x.on('error', () => y.destroy());
    x.on('close', () => y.destroy());
  }
}

// Answers on ``port`` of the loopback (any free one for 0). Returns: The port, once it listens.
export function listen(port) {
  const door = http.createServer(async (req, res) => {
    const what = req.method === 'POST' && POSTS[req.url];
    if (!what || !mine(req)) { res.writeHead(what ? 401 : 404); res.end(); return; }
    const parts = [];
    for await (const d of req) parts.push(d);
    let got;
    try {
      const said = await send('jcode-voice', {what, word: WORD,
        body: Buffer.concat(parts).toString('utf8')});
      if (!said.sent) throw new Error(said.text);
      got = JSON.parse(said.text);
    } catch (e) {
      got = {status: 502, type: 'text/plain', body: Buffer.from(e.message).toString('base64')};
    }
    const body = Buffer.from(got.body, 'base64');
    res.writeHead(got.status, {'content-type': got.type || 'text/plain', 'content-length': body.length});
    res.end(body);
  });
  door.on('upgrade', async (req, conn, head) => {
    conn.on('error', () => conn.destroy());
    const up = mine(req) && req.url.startsWith('/v1/realtime') ? await open('nari').catch(() => null)
      : null;
    if (!up) { conn.end('HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n'); return; }
    up.write(`${req.headers['sec-websocket-key']}\n`);
    if (head.length) up.write(head);
    join(conn, up);
  });
  return new Promise((done) => {
    door.listen(port, '127.0.0.1', () => done(door.address().port));
  });
}

// Answers on the Unix socket ``at`` as the Niri desktop does, for what jcode reads of it.
export function windows(at) {
  net.createServer(async (conn) => {
    conn.on('error', () => conn.destroy());
    const up = await open('windows').catch(() => null);
    if (up) join(conn, up); else conn.destroy();
  }).listen(at);
}

// ---- the login service (org.freedesktop.login1), as far as jcode asks it ----

// One D-Bus message being written: its bytes, aligned as each value of ``add`` asks.
class Words {
  bytes = [];

  pad(n) { while (this.bytes.length % n) this.bytes.push(0); return this; }

  u32(v) { this.pad(4); this.bytes.push(v & 255, (v >> 8) & 255, (v >> 16) & 255, (v >>> 24) & 255); return this; }

  // A string or an object path; a signature has a shorter length of its own.
  str(s) { const b = Buffer.from(s); this.u32(b.length); this.bytes.push(...b, 0); return this; }

  sig(s) { const b = Buffer.from(s); this.bytes.push(b.length, ...b, 0); return this; }
}

// How many messages were written: each has a number.
let serial = 0;

// Returns: The message answering message ``to`` with ``body`` of signature ``sig``; ``error``: its name.
function reply(to, sig, body, error = '') {
  const w = new Words();
  w.bytes.push(108, error ? 3 : 2, 1, 1);
  w.u32(body.length).u32(++serial);
  const fields = new Words();
  const field = (code, kind, put) => {
    fields.pad(8).bytes.push(code);
    fields.sig(kind);
    put();
  };
  // (Its fields begin on a multiple of 8 in the message, as here.)
  field(5, 'u', () => fields.u32(to));
  field(6, 's', () => fields.str(':1.7'));
  field(7, 's', () => fields.str(':1.2'));
  if (error) field(4, 's', () => fields.str(error));
  if (sig) field(8, 'g', () => fields.sig(sig));
  w.u32(fields.bytes.length);
  w.bytes.push(...fields.bytes);
  w.pad(8);
  return Buffer.from([...w.bytes, ...body]);
}

const PATH = '/org/freedesktop/login1/session/haskap';

// Returns: The answer to message ``serial`` calling ``member`` with ``body`` (its strings), when the
// person is at the computer (``here``) or not.
function answer(id, member, strings, here) {
  if (member === 'Hello') return reply(id, 's', new Words().str(':1.7').bytes);
  if (member === 'GetSessionByPID' || member === 'GetSession') {
    return reply(id, 'o', new Words().str(PATH).bytes);
  }
  const value = {Active: ['b', here ? 1 : 0], LockedHint: ['b', here ? 0 : 1], Remote: ['b', 0],
    Type: ['s', 'wayland'], User: ['(uo)', process.getuid()]}[strings[1]];
  if (member === 'Get' && value) {
    const w = new Words().sig(value[0]);
    if (value[0] === 'b') w.u32(value[1]);
    else if (value[0] === 's') w.str(value[1]);
    else w.pad(8).u32(value[1]).str('/org/freedesktop/login1/user/haskap');
    return reply(id, 'v', w.bytes);
  }
  if (member === 'AddMatch' || member === 'RemoveMatch') return reply(id, '', []);
  return reply(id, 's', new Words().str('Haskap answers only whether the computer is locked').bytes,
    'org.freedesktop.DBus.Error.UnknownMethod');
}

// Reads the message at the start of ``b`` (little-endian). Returns: {size, id, kind, member, strings:
// those of its body}, or null while more of it is to come.
function read(b) {
  if (b.length < 16) return null;
  if (b[0] !== 108) throw new Error('not a message');
  const fields = b.readUInt32LE(12);
  const start = (16 + fields + 7) & ~7;
  const size = start + b.readUInt32LE(4);
  if (size > 65536) throw new Error('too long');
  if (b.length < size) return null;
  let member = '';
  let sig = '';
  for (let at = 16; at < 16 + fields;) {
    at = (at + 7) & ~7;
    const code = b[at];
    const kind = b.toString('latin1', at + 2, at + 2 + b[at + 1]);
    at += 3 + b[at + 1];
    if (kind === 'g') { if (code === 8) sig = b.toString('latin1', at + 1, at + 1 + b[at]); at += b[at] + 2; continue; }
    at = (at + 3) & ~3;
    const n = b.readUInt32LE(at);
    at += 4;
    if (kind === 'u') continue;
    if (code === 3) member = b.toString('utf8', at, at + n);
    at += n + 1;
  }
  const strings = [];
  for (let at = start, i = 0; sig[i] === 's'; i++) {
    at = (at + 3) & ~3;
    const n = b.readUInt32LE(at);
    strings.push(b.toString('utf8', at + 4, at + 4 + n));
    at += 5 + n;
  }
  return {size, id: b.readUInt32LE(8), kind: b[1], member, strings};
}

// Answers on the Unix socket ``at`` as the system's D-Bus does, for what jcode asks of the login service.
export async function session(at) {
  let here = false;
  const watch = await open('session').catch(() => null);
  if (watch) {
    watch.on('data', (d) => { here = d.toString('latin1').trimEnd().endsWith('1'); });
    watch.on('close', () => { here = false; });
  }
  net.createServer((conn) => {
    let held = Buffer.alloc(0);
    let begun = false;
    conn.on('error', () => conn.destroy());
    conn.on('data', (d) => {
      held = Buffer.concat([held, d]);
      while (!begun) {
        const end = held.indexOf('\r\n');
        if (end < 0) return;
        const line = held.toString('latin1', 0, end).replace(/^\0/, '');
        held = held.subarray(end + 2);
        if (line.startsWith('AUTH')) conn.write('OK 686173686b61702d6c6f67696e2d6275\r\n');
        else if (line === 'BEGIN') begun = true;
        else conn.write('ERROR\r\n');
      }
      try {
        for (let m; (m = read(held)); held = held.subarray(m.size)) {
          if (m.kind === 1) conn.write(answer(m.id, m.member, m.strings, here));
        }
      } catch { conn.destroy(); }
    });
  }).listen(at);
}
