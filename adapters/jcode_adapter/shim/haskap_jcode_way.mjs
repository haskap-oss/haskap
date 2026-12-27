// adapters/jcode_adapter/shim/haskap_jcode_way.mjs
// Purpose: Starts jcode with the services the person connected answered by Haskap:
//   * Google's mail and calendar addresses: jcode's own tools speak to them as ever, through a
//     proxy of this program on the jail's loopback, which stands in for those two hosts (with
//     certificates made for this run alone, trusted only in it) and hands each request to
//     Haskap's sender on this computer (google_account.py): there the person's sign-in is added,
//     and what changes or sends something is asked of them first. Every other connection goes on
//     to the run's one way out;
//   * its voice's services and its Jev decisions (haskap_jcode_door.mjs).
// Used by: adapters/jcode_adapter/runner.py, for a run whose person connected one of those.
//
//   node haskap_jcode_way.mjs -- <jcode's command>
//   HASKAP_JCODE_CERTS: the certificates' folder, for Google; HASKAP_JCODE_WAY_PORT: the port it
//   stands on (any free one without it)
//   HASKAP_JCODE_DOOR_PORT: the port its other services stand on (0: any free one, named to jcode
//   as JCODE_LAYA_BASE_URL); HASKAP_JCODE_KEYS: the variables jcode reads its keys for them from,
//   each given the screen's word (HASKAP_JCODE_VOICE); HASKAP_JCODE_BUS, NIRI_SOCKET: Unix sockets it answers on besides

import {spawn} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import path from 'node:path';
import process from 'node:process';
import tls from 'node:tls';

import {listen, session, windows} from './haskap_jcode_door.mjs';
import {send} from './haskap_send.mjs';

const CERTS = process.env.HASKAP_JCODE_CERTS;
const OUT = process.env.HTTPS_PROXY || '';
const HOSTS = CERTS ? ['gmail.googleapis.com', 'www.googleapis.com'] : [];
const command = process.argv.slice(process.argv.indexOf('--') + 1);

// Answers one of jcode's requests to a host stood in for with what the sender says of it.
const google = http.createServer(async (req, res) => {
  const parts = [];
  for await (const d of req) parts.push(d);
  let got;
  // (What its step is seen by: the kind of request, never what is in it.)
  console.error(`Google: ${req.method === 'GET' ? 'reads' : 'asks to change'} ${
    req.socket.haskapHost === HOSTS[0] ? 'mail' : 'the calendar'}`);
  try {
    const said = await send('jcode-google', {method: req.method,
      url: `https://${req.socket.haskapHost}${req.url}`, body: Buffer.concat(parts).toString('utf8')});
    try { got = JSON.parse(said.text); } catch { throw new Error(said.text); }
  } catch (e) {
    got = {status: 503, type: 'application/json',
      body: Buffer.from(JSON.stringify({error: {code: 503, message: e.message}})).toString('base64')};
  }
  const body = Buffer.from(got.body, 'base64');
  res.writeHead(got.status, {'content-type': got.type || 'application/json', 'content-length': body.length});
  res.end(body);
});
// (The person may take their time.)
google.requestTimeout = 0;
google.timeout = 0;

const contexts = new Map(HOSTS.map((h) => {
  const pem = fs.readFileSync(path.join(CERTS, `host-${h}.pem`));
  return [h, tls.createSecureContext({cert: pem, key: pem})];
}));

// Hands ``conn`` on to the run's way out, asking it for ``target``.
function passOn(conn, target, head) {
  const out = OUT ? new URL(OUT) : null;
  if (!out) { conn.end('HTTP/1.1 502 Bad Gateway\r\n\r\n'); return; }
  const up = net.connect(Number(out.port), out.hostname, () => {
    up.write(`CONNECT ${target} HTTP/1.1\r\nHost: ${target}\r\n\r\n`);
    if (head.length) up.write(head);
    up.pipe(conn);
    conn.pipe(up);
  });
  up.on('error', () => conn.destroy());
  conn.on('error', () => up.destroy());
  conn.on('close', () => up.destroy());
}

const way = http.createServer((_req, res) => { res.writeHead(405); res.end(); });
way.on('connect', (req, conn, head) => {
  const [host, port] = req.url.split(':');
  if (port !== '443' || !contexts.has(host)) { passOn(conn, req.url, head); return; }
  conn.write('HTTP/1.1 200 Connection established\r\n\r\n');
  if (head.length) conn.unshift(head);
  const secure = new tls.TLSSocket(conn, {isServer: true, secureContext: contexts.get(host),
    ALPNProtocols: ['http/1.1']});
  secure.haskapHost = host;
  secure.on('error', () => conn.destroy());
  conn.on('error', () => secure.destroy());
  google.emit('connection', secure);
});

// Starts jcode with ``more`` in its environment, and ends as it does.
function start(more) {
  const child = spawn(command[0], command.slice(1), {stdio: 'inherit', env: {...process.env, ...more}});
  for (const s of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(s, () => child.kill(s));
  child.on('error', (e) => { console.error(`jcode could not be started: ${e.message}`); process.exit(127); });
  child.on('exit', (code, signal) => {
    if (signal) process.exit(128 + ({SIGTERM: 15, SIGINT: 2, SIGKILL: 9, SIGHUP: 1}[signal] || 1));
    process.exit(code);
  });
}

const more = {};
if (CERTS) {
  await new Promise((done) => {
    way.listen(Number(process.env.HASKAP_JCODE_WAY_PORT || 0), '127.0.0.1', done);
  });
  const at = `http://127.0.0.1:${way.address().port}`;
  Object.assign(more, {HTTPS_PROXY: at, https_proxy: at, NO_PROXY: '127.0.0.1,localhost',
    no_proxy: '127.0.0.1,localhost', SSL_CERT_FILE: path.join(CERTS, 'bundle.pem')});
}
if (process.env.HASKAP_JCODE_DOOR_PORT) {
  more.JCODE_LAYA_BASE_URL = `http://127.0.0.1:${await listen(Number(process.env.HASKAP_JCODE_DOOR_PORT))}`;
  for (const name of (process.env.HASKAP_JCODE_KEYS || '').split(',').filter(Boolean)) {
    more[name] = process.env.HASKAP_JCODE_VOICE;
  }
}
if (process.env.HASKAP_JCODE_BUS) {
  await session(process.env.HASKAP_JCODE_BUS);
  more.DBUS_SYSTEM_BUS_ADDRESS = `unix:path=${process.env.HASKAP_JCODE_BUS}`;
}
if (process.env.NIRI_SOCKET) windows(process.env.NIRI_SOCKET);
start(more);
