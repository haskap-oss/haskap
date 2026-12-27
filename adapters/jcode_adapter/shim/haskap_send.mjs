// adapters/jcode_adapter/shim/haskap_send.mjs
// Purpose: Asks one of jcode's senders on this computer (adapters/jcode_adapter/sender.py) for what
//   Haskap does outside the jail: a line to the run's ask socket (harness.entries.ask_person), or
//   several when it is too long for one.
// Used by: haskap_jcode_browser.mjs, haskap_jcode_way.mjs, haskap_jcode_tools.mjs,
//   haskap_jcode_selfdev.mjs.

import {randomBytes} from 'node:crypto';
import net from 'node:net';
import process from 'node:process';

// The longest request sent in one line, in bytes (harness.entries.ask_person.MAX_REQUEST, with room
// for the line's other words).
const LONGEST = 60000;

// Returns: What sender ``sender`` says to ``request`` ({sent, text}). It may be long in coming: the
// person is asked meanwhile, and the run is held.
export async function send(sender, request) {
  const at = process.env.HASKAP_ASK_SOCKET;
  if (!at) return {sent: false, text: 'nobody can be asked in this run'};
  const words = JSON.stringify(request);
  if (Buffer.byteLength(words) <= LONGEST) return say(at, {...request, op: 'send', sender});
  const id = randomBytes(8).toString('hex');
  for (let from = 0; ;) {
    let text = words.slice(from, from + LONGEST - 1000);
    while (Buffer.byteLength(JSON.stringify(text)) > LONGEST) text = text.slice(0, text.length / 2);
    from += text.length;
    const last = from >= words.length;
    const got = await say(at, {op: 'send', sender, part: {id, last, text}});
    if (last || !got.sent) return got;
  }
}

// Returns: The answer of the run's ask socket ``at`` to one line.
function say(at, doc) {
  return new Promise((done, failed) => {
    const conn = net.connect(at);
    const parts = [];
    conn.on('connect', () => conn.write(`${JSON.stringify(doc)}\n`));
    conn.on('data', (d) => parts.push(d));
    conn.on('error', failed);
    conn.on('close', () => {
      try { done(JSON.parse(Buffer.concat(parts).toString('utf8'))); } catch {
        failed(new Error('Haskap gave no answer'));
      }
    });
  });
}
