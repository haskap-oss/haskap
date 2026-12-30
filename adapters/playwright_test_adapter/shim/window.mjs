#!/usr/bin/env node
// adapters/playwright_test_adapter/shim/window.mjs
// Purpose: The page that shows a run's visible browser windows live. A browser that is not headless
//   draws on this run's own virtual display (manifest sandbox: display), an X server nothing but the
//   run can reach; this reads what that display shows (the X protocol itself, over its socket) and
//   serves it on the jail's loopback, where the person opens it from the run's page (its live
//   preview): the windows as they change, their names to bring one to the front, and the person's
//   clicks, scrolling and typing passed to them, as on a screen of their own.
//   Only the part of the display its windows cover is sent, only while the page is open, and of that
//   only what changed since the last picture. One runs for each run of the entry; it ends with the
//   display. It shows no words of its own: the windows' names are the browsers' own.
// Used by: shim/browsers.cjs (started beside the first visible browser), tests/entries/
//   test_playwright_test_window.py. Node's own modules only.
//
//   node window.mjs PORT
import { createServer } from "node:http";
import { connect } from "node:net";
import { readFileSync } from "node:fs";
import { crc32, deflateSync } from "node:zlib";

const PORT = Number(process.argv[2] || 7700);
// How often the display is looked at while the page is open, in milliseconds.
const EVERY = 100;
// The height of the bands a picture is compared and sent by.
const BAND = 32;
// How long a program is given to read a key that was made to give another character, in milliseconds.
const LEARN = 60;

// ---- The X server --------------------------------------------------------------------------------

// The keysyms of the keys that are no character, by the browser's names for them.
const KEYS = {
  Backspace: 0xff08, Tab: 0xff09, Enter: 0xff0d, Escape: 0xff1b, Delete: 0xffff, Home: 0xff50,
  ArrowLeft: 0xff51, ArrowUp: 0xff52, ArrowRight: 0xff53, ArrowDown: 0xff54, PageUp: 0xff55,
  PageDown: 0xff56, End: 0xff57, Insert: 0xff63, ContextMenu: 0xff67, Shift: 0xffe1,
  Control: 0xffe3, CapsLock: 0xffe5, Alt: 0xffe9, Meta: 0xffeb, AltGraph: 0xfe03,
  F1: 0xffbe, F2: 0xffbf, F3: 0xffc0, F4: 0xffc1, F5: 0xffc2, F6: 0xffc3, F7: 0xffc4, F8: 0xffc5,
  F9: 0xffc6, F10: 0xffc7, F11: 0xffc8, F12: 0xffc9,
};

// A connection to the X server: requests in order, each answered by its number.
class X {
  // Opens it on display ``name`` (":99") and learns its root window, its size and its keys.
  static async open(name) {
    const x = new X();
    const number = /:(\d+)/.exec(name || "")?.[1];
    if (!number) throw new Error("this run has no display");
    x.socket = connect(`/tmp/.X11-unix/X${number}`);
    await new Promise((ok, no) => x.socket.once("connect", ok).once("error", no));
    x.waits = new Map();
    x.seq = 0;
    x.parts = [];
    x.held = 0;
    x.gone = new Promise((ok) => x.socket.once("close", ok));
    x.socket.on("error", () => x.socket.destroy());
    const hello = Buffer.alloc(12);
    hello.write("l");
    hello.writeUInt16LE(11, 2);
    const setup = new Promise((ok, no) => { x.setup = { ok, no }; });
    x.socket.on("data", (d) => x.read(d));
    x.socket.write(hello);
    await setup;
    x.gone.then(() => { for (const w of x.waits.values()) w.no(new Error("the display ended")); });
    x.xtest = (await x.ask(98, 0, extension("XTEST")))[9];
    x.names = {};
    for (const n of ["_NET_WM_NAME", "UTF8_STRING"]) x.names[n] = await x.atom(n);
    await x.keys();
    return x;
  }

  // Takes what the server sent: its greeting, then answers, errors and events.
  read(data) {
    this.parts.push(data);
    this.held += data.length;
    if (this.held < (this.wanted || 8)) return;
    let all = this.parts.length > 1 ? Buffer.concat(this.parts) : this.parts[0];
    this.wanted = 0;
    if (this.setup) {
      const size = 8 + 4 * (all.length >= 8 ? all.readUInt16LE(6) : 1e6);
      if (all.length < size) { this.parts = [all]; this.wanted = size; return; }
      const { ok, no } = this.setup;
      this.setup = null;
      if (all[0] !== 1) { no(new Error("the display refused this page")); return; }
      this.greeted(all.subarray(0, size));
      all = all.subarray(size);
      ok();
    }
    while (all.length >= 32) {
      const more = all[0] === 1 ? 4 * all.readUInt32LE(4) : 0;
      if (all.length < 32 + more) { this.wanted = 32 + more; break; }
      if (all[0] <= 1) {
        const n = all.readUInt16LE(2);
        const wait = this.waits.get(n);
        this.waits.delete(n);
        if (all[0] === 1) wait?.ok(all.subarray(0, 32 + more));
        else wait?.no(new Error(`the display answered with error ${all[1]}`));
      }
      all = all.subarray(32 + more);
    }
    this.parts = all.length ? [all] : [];
    this.held = all.length;
    if (!this.wanted) this.wanted = 32;
  }

  // Keeps what the greeting says: its keys' numbers, its one screen's root window and size.
  greeted(b) {
    [this.minKey, this.maxKey] = [b[34], b[35]];
    const screen = 40 + ((b.readUInt16LE(24) + 3) & ~3) + 8 * b[29];
    this.root = b.readUInt32LE(screen);
    [this.width, this.height] = [b.readUInt16LE(screen + 20), b.readUInt16LE(screen + 22)];
  }

  // Sends request ``op`` with its second byte ``low`` and the rest ``body`` (whole words).
  send(op, low, body = Buffer.alloc(0)) {
    const head = Buffer.alloc(4);
    head[0] = op;
    head[1] = low;
    head.writeUInt16LE(1 + body.length / 4, 2);
    this.seq = (this.seq + 1) & 0xffff;
    this.socket.write(Buffer.concat([head, body]));
    return this.seq;
  }

  // Sends a request and returns its answer.
  ask(op, low, body) {
    return new Promise((ok, no) => this.waits.set(this.send(op, low, body), { ok, no }));
  }

  // Returns: The number of the name ``name`` (an atom).
  async atom(name) {
    return (await this.ask(16, 0, extension(name))).readUInt32LE(8);
  }

  // Learns which key gives which character, with Shift or without, and which key gives none.
  async keys() {
    const count = this.maxKey - this.minKey + 1;
    const b = await this.ask(101, 0, Buffer.from([this.minKey, count, 0, 0]));
    this.per = b[1];
    this.where = new Map();
    this.spare = [];
    for (let k = 0; k < count; k++) {
      let any = false;
      for (let level = 0; level < this.per; level++) {
        const sym = b.readUInt32LE(32 + 4 * (k * this.per + level));
        any ||= sym !== 0;
        if (level < 2 && sym && !this.where.has(sym)) {
          this.where.set(sym, { key: this.minKey + k, shift: level === 1 });
        }
      }
      // (The first key of all is no key to most programs.)
      if (!any && k) this.spare.unshift(this.minKey + k);
    }
    this.next = 0;
  }

  // Returns: The key that gives keysym ``sym``; a key that gives nothing is made to give it when
  //   none does (a letter of another alphabet), and the programs are given time to read that.
  async key(sym) {
    const known = this.where.get(sym);
    if (known || !this.spare.length) return known;
    const key = this.spare[this.next++ % this.spare.length];
    for (const [s, at] of this.where) if (at.key === key) this.where.delete(s);
    const body = Buffer.alloc(4 + 4 * this.per);
    body[0] = key;
    body[1] = this.per;
    for (let i = 0; i < Math.min(2, this.per); i++) body.writeUInt32LE(sym, 4 + 4 * i);
    this.send(100, 1, body);
    this.where.set(sym, { key, shift: null });
    await new Promise((ok) => setTimeout(ok, LEARN));
    return this.where.get(sym);
  }

  // Does what a hand does: ``type`` 2 and 3 a key down and up, 4 and 5 a button, 6 the pointer to
  //   ``x``, ``y`` (the X server's own test extension).
  fake(type, detail, x = 0, y = 0) {
    const b = Buffer.alloc(32);
    b[0] = type;
    b[1] = detail;
    b.writeUInt32LE(this.root, 8);
    b.writeInt16LE(x, 20);
    b.writeInt16LE(y, 22);
    this.send(this.xtest, 2, b);
  }

  // Returns: The windows shown now, the front one last: [{id, x, y, w, h, name, own}] (own: one with
  //   a name to bring to the front by; a menu or a hint has none).
  async windows() {
    const id = Buffer.alloc(4);
    id.writeUInt32LE(this.root);
    const tree = await this.ask(15, 0, id);
    const found = [];
    for (let i = 0; i < tree.readUInt16LE(16); i++) {
      found.push(this.window(tree.subarray(32 + 4 * i, 36 + 4 * i)).catch(() => null));
    }
    return (await Promise.all(found)).filter(Boolean);
  }

  // Returns: The window of number ``id`` (its four bytes), or null when it is not shown.
  async window(id) {
    const [how, at] = await Promise.all([this.ask(3, 0, id), this.ask(14, 0, id)]);
    if (how[26] !== 2 || how.readUInt16LE(12) !== 1) return null;
    const [x, y, w, h] = [at.readInt16LE(12), at.readInt16LE(14), at.readUInt16LE(16),
      at.readUInt16LE(18)];
    if (w < 2 || h < 2) return null;
    const about = Buffer.alloc(20);
    id.copy(about);
    about.writeUInt32LE(this.names._NET_WM_NAME, 4);
    about.writeUInt32LE(this.names.UTF8_STRING, 8);
    about.writeUInt32LE(200, 16);
    const said = await this.ask(20, 0, about);
    const name = said.subarray(32, 32 + said.readUInt32LE(16)).toString("utf8");
    return { id: id.readUInt32LE(0), x, y, w, h, name, own: Boolean(name) && !how[27] };
  }

  // Returns: What the display shows in the rectangle, four bytes a point (blue, green, red, none).
  async picture({ x, y, w, h }) {
    const b = Buffer.alloc(16);
    b.writeUInt32LE(this.root);
    b.writeInt16LE(x, 4);
    b.writeInt16LE(y, 6);
    b.writeUInt16LE(w, 8);
    b.writeUInt16LE(h, 10);
    b.writeUInt32LE(0xffffffff, 12);
    return (await this.ask(73, 2, b)).subarray(32);
  }

  // Brings window ``id`` to the front and gives it the keyboard.
  front(id) {
    const b = Buffer.alloc(12);
    b.writeUInt32LE(id);
    b.writeUInt16LE(0x40, 4);
    this.send(12, 0, b);
    const f = Buffer.alloc(8);
    f.writeUInt32LE(id);
    this.send(42, 1, f);
  }
}

// Returns: A name as the X protocol asks for one: its length, then it, in whole words.
function extension(name) {
  const b = Buffer.alloc(4 + ((name.length + 3) & ~3));
  b.writeUInt16LE(name.length);
  b.write(name, 4, "latin1");
  return b;
}

// ---- Its picture ---------------------------------------------------------------------------------

// Returns: One part of a PNG file.
function chunk(type, data) {
  const b = Buffer.alloc(12 + data.length);
  b.writeUInt32BE(data.length);
  b.write(type, 4, "latin1");
  data.copy(b, 8);
  b.writeUInt32BE(crc32(b.subarray(4, 8 + data.length)), 8 + data.length);
  return b;
}

// Returns: The points ``x`` to ``x + w`` and ``y`` to ``y + h`` of ``raw`` (``wide`` across) as a PNG.
function png(raw, wide, x, y, w, h) {
  const line = 1 + 3 * w;
  const out = Buffer.alloc(line * h);
  for (let j = 0; j < h; j++) {
    let to = j * line + 1;
    for (let at = 4 * ((y + j) * wide + x), end = at + 4 * w; at < end; at += 4) {
      out[to++] = raw[at + 2];
      out[to++] = raw[at + 1];
      out[to++] = raw[at];
    }
  }
  const head = Buffer.alloc(13);
  head.writeUInt32BE(w);
  head.writeUInt32BE(h, 4);
  head.set([8, 2, 0, 0, 0], 8);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head),
    chunk("IDAT", deflateSync(out, { level: 1 })), chunk("IEND", Buffer.alloc(0))]);
}

// Returns: The rectangle of ``raw`` that differs from ``was`` in the band from ``y``, or null.
function changed(raw, was, wide, y, h) {
  const row = 4 * wide;
  let [top, bottom, left, right] = [-1, -1, wide, -1];
  for (let j = y; j < y + h; j++) {
    const [a, b] = [raw.subarray(j * row, (j + 1) * row), was.subarray(j * row, (j + 1) * row)];
    if (a.equals(b)) continue;
    if (top < 0) top = j;
    bottom = j;
    let i = 0;
    while (i < left && a.readUInt32LE(4 * i) === b.readUInt32LE(4 * i)) i++;
    left = Math.min(left, i);
    let k = wide - 1;
    while (k > right && a.readUInt32LE(4 * k) === b.readUInt32LE(4 * k)) k--;
    right = Math.max(right, k);
  }
  return top < 0 ? null : { x: left, y: top, w: right - left + 1, h: bottom - top + 1 };
}

// Returns: One message of the page's stream: its words as JSON and its picture, each after its size.
function message(said, picture = Buffer.alloc(0)) {
  const words = Buffer.from(JSON.stringify(said));
  const size = Buffer.alloc(8);
  size.writeUInt32LE(words.length);
  size.writeUInt32LE(picture.length, 4);
  return Buffer.concat([size, words, picture]);
}

// Returns: The part of the display its windows cover, or null when none is shown.
function covered(x, windows) {
  const left = Math.max(0, Math.min(...windows.map((w) => w.x)));
  const top = Math.max(0, Math.min(...windows.map((w) => w.y)));
  const right = Math.min(x.width, Math.max(...windows.map((w) => w.x + w.w)));
  const bottom = Math.min(x.height, Math.max(...windows.map((w) => w.y + w.h)));
  return windows.length && right > left && bottom > top
    ? { x: left, y: top, w: right - left, h: bottom - top } : null;
}

// Sends one open page what the display shows, as it changes, until the page is closed.
async function show(x, res) {
  let [area, was, listed] = [null, null, ""];
  let open = true;
  res.on("close", () => { open = false; });
  while (open) {
    const windows = await x.windows();
    const now = covered(x, windows);
    const own = windows.filter((w) => w.own).map(({ id, name }) => ({ id, name }))
      .sort((a, b) => a.id - b.id);
    const list = JSON.stringify([now, own, windows.findLast((w) => w.own)?.id]);
    const out = [];
    if (list !== listed) {
      listed = list;
      out.push(message({ area: now, windows: own, front: windows.findLast((w) => w.own)?.id }));
    }
    if (JSON.stringify(now) !== JSON.stringify(area)) [area, was] = [now, null];
    if (area) {
      const raw = await x.picture(area);
      if (!was) {
        out.push(message({ x: 0, y: 0 }, png(raw, area.w, 0, 0, area.w, area.h)));
      } else {
        for (let y = 0; y < area.h; y += BAND) {
          const r = changed(raw, was, area.w, y, Math.min(BAND, area.h - y));
          if (r) out.push(message({ x: r.x, y: r.y }, png(raw, area.w, r.x, r.y, r.w, r.h)));
        }
      }
      was = raw;
    }
    if (out.length && open && !res.write(Buffer.concat(out))) {
      await new Promise((ok) => { res.once("drain", ok); res.once("close", ok); });
    }
    await new Promise((ok) => setTimeout(ok, EVERY));
  }
}

// ---- What the person does ------------------------------------------------------------------------

// The keys and buttons the person holds now, so that none stays down when their page is closed.
const held = new Map();

// Passes to the display what the person did on the page: [{t, ...}] in order.
async function hand(x, did) {
  for (const d of did.slice(0, 500)) {
    if (d.t === "at" || d.t === "down" || d.t === "up" || d.t === "wheel") {
      if (Number.isFinite(d.x) && Number.isFinite(d.y)) {
        x.fake(6, 0, Math.max(0, Math.min(x.width - 1, Math.round(d.x))),
          Math.max(0, Math.min(x.height - 1, Math.round(d.y))));
      }
    }
    if ((d.t === "down" || d.t === "up") && [1, 2, 3].includes(d.b)) {
      x.fake(d.t === "down" ? 4 : 5, d.b);
      if (d.t === "down") held.set(`b${d.b}`, () => x.fake(5, d.b));
      else held.delete(`b${d.b}`);
    } else if (d.t === "wheel") {
      for (const [n, less, more] of [[d.dy, 4, 5], [d.dx, 6, 7]]) {
        for (let i = 0; i < Math.min(20, Math.abs(Math.trunc(n || 0))); i++) {
          x.fake(4, n < 0 ? less : more);
          x.fake(5, n < 0 ? less : more);
        }
      }
    } else if (d.t === "key" || d.t === "keyup") {
      await type(x, String(d.key || ""), String(d.code || d.key || ""), d.t === "key");
    } else if (d.t === "text") {
      // (A text entered at once is typed with none of the keys the person holds.)
      for (const up of held.values()) up();
      held.clear();
      for (const c of String(d.text || "").slice(0, 100000)) {
        const name = c === "\n" ? "Enter" : c === "\t" ? "Tab" : c;
        await type(x, name, "text", true);
        await type(x, name, "text", false);
      }
    } else if (d.t === "front" && Number.isInteger(d.id)) {
      x.front(d.id);
    } else if (d.t === "free") {
      for (const up of held.values()) up();
      held.clear();
    }
  }
}

// Presses (``down``) or lets go of the key named ``name``: a key's own name, or the one character it
//   gives, which is typed whatever the layout of the person's keyboard. ``code`` says which key of
//   theirs it was, so that the same one is let go of.
async function type(x, name, code, down) {
  if (!down) {
    held.get(code)?.();
    held.delete(code);
    return;
  }
  // (A key held down is said again and again: let go of, then pressed once more.)
  held.get(code)?.();
  const point = [...name].length === 1 ? name.codePointAt(0) : 0;
  const sym = KEYS[name] || (point < 0x20 ? 0 : point < 0x100 ? point : 0x1000000 + point);
  const at = sym && await x.key(sym);
  if (!at) return;
  // The Shift the character needs here, which may not be the one the person holds.
  const shift = (await x.key(KEYS.Shift)).key;
  const have = [...held.keys()].some((k) => k.startsWith("Shift"));
  const turn = point > 0x20 && at.shift !== null && at.shift !== have;
  if (turn) x.fake(have ? 3 : 2, shift);
  x.fake(2, at.key);
  if (turn) x.fake(have ? 2 : 3, shift);
  held.set(code, () => x.fake(3, at.key));
}

// ---- Its page ------------------------------------------------------------------------------------

const page = () => readFileSync(`${import.meta.dirname}/window.html`);

// Serves the page, its stream and what the person does (one thing after another).
function serve(x) {
  let doing = Promise.resolve();
  const server = createServer((req, res) => {
    const path = new URL(req.url, "http://x").pathname;
    if (req.method === "GET" && path === "/") {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" });
      res.end(page());
    } else if (req.method === "GET" && path === "/seen") {
      res.writeHead(200, { "Content-Type": "application/octet-stream", "Cache-Control": "no-store" });
      res.flushHeaders();
      show(x, res).catch(() => res.destroy());
    } else if (req.method === "POST" && path === "/did" && req.headers["x-haskap"]) {
      let body = "";
      req.on("data", (d) => { if (body.length < 1e6) body += d; });
      req.on("end", () => {
        doing = doing.then(() => hand(x, JSON.parse(body))).catch(() => {})
          .then(() => res.writeHead(204).end());
      });
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  // Another one of this run's serves it already.
  server.on("error", () => process.exit(0));
  server.listen(PORT, "127.0.0.1");
}

const x = await X.open(process.env.DISPLAY).catch(() => process.exit(0));
serve(x);
x.gone.then(() => process.exit(0));
