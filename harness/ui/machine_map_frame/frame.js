// harness/ui/machine_map_frame/frame.js
// Purpose: What Haskap puts beside Homelab Diagram's editor, whose own files stay as they are, to show the map of
//   the person's machines with it. It stands in for what the editor asks of a browser: its storage holds
//   nothing but the map posted, and its connection for an assistant says where a thing is drawn. It gives the
//   editor the person's language and theme. The map cannot be changed: a drag moves the view, a press on a
//   machine or on a step at work is told to the page. Each new state of the map is opened in the editor in
//   place, as a file is, its machines laid out for the room there is, large enough to be read.
// Used by: harness.ui.machine_map_frame, which serves it with COLOURS before it. The page's side is
//   harness/ui/page/machine_map.js.
//
// Posted in (haskapMap: ...): {open: {project, theme, language}}, {theme}, {room: [width, height]} (the most the
//   frame may have), {show: {project, links, at: the machine to start at, or ""}}, {zoom: -1, 0 or 1}.
// Posted out: {waiting} (for "open"), {size: [width, height]} (what the drawing takes of the room), {shown: how many
//   steps are on the map}, {run: id} and {machine: id} (pressed), {key: "Escape" or "Tab"}, {old} (this browser is
//   too old for the editor), {problem}.

(() => {
  const root = document.documentElement;
  const say = m => parent.postMessage({haskapMap: m}, '*');
  let opened;
  const start = new Promise(r => { opened = r; });

  // ------------------------------------------------------------ the browser the editor sees

  // Returns: a storage kept in memory, as localStorage is used.
  const memory = () => {
    const m = new Map();
    return {getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); },
      clear: () => m.clear(), key: i => [...m.keys()][i] ?? null, get length(){ return m.size; }};
  };
  const mine = (name, value) => Object.defineProperty(window, name, {value, configurable: true});
  const local = memory();
  mine('localStorage', local); mine('sessionStorage', memory());

  // Returns: an IndexedDB request answered with what work gives.
  const request = work => {
    const r = {};
    Promise.resolve().then(work).then(v => { r.result = v; if (r.onsuccess) r.onsuccess({target: r}); },
      e => { r.error = e; if (r.onerror) r.onerror({target: r}); });
    return r;
  };
  // The editor's autosave: what it reads at its start is the map posted, what it writes is not kept.
  const store = tx => ({
    get: k => request(async () => (k === 'autosave' ? JSON.stringify({Project: JSON.stringify((await start).project), FileName: null, Dirty: false}) : undefined)),
    put: () => request(() => { if (tx.oncomplete) tx.oncomplete(); }),
  });
  const base = {createObjectStore(){}, objectStoreNames: {contains: () => true}, close(){},
    transaction: () => { const tx = {objectStore: () => store(tx)}; return tx; }};
  mine('indexedDB', {open: () => request(() => base)});

  // The editor's own server: there is none but a connection for an assistant.
  const fetched = window.fetch.bind(window);
  window.fetch = (what, how) => (/(^|\/)api\/config$/.test(String(what.url || what))
    ? Promise.resolve(new Response(JSON.stringify({mode: 'local', mcp: true}), {headers: {'content-type': 'application/json'}}))
    : fetched(what, how));

  let line = null, calls = 0, joined;
  const waiting = new Map(), connected = new Promise(r => { joined = r; });
  // Stands in for the editor's connection to its server; only its assistant's line is used.
  mine('WebSocket', class {
    static OPEN = 1;
    constructor(url){
      this.readyState = 0;
      setTimeout(() => { this.readyState = 1; if (/ws\/mcp$/.test(url)) line = this; if (this.onopen) this.onopen(); });
    }
    send(text){
      const m = JSON.parse(text);
      if (m.type === 'hello') { this.onmessage({data: JSON.stringify({v: 1, type: 'welcome'})}); joined(); }
      const done = waiting.get(m.callId);
      if (done) { waiting.delete(m.callId); done(m); }
    }
    close(){}
  });
  // Calls a tool of the editor's assistant line. Returns: its answer's text. Errors: Error with what it said.
  const call = async (tool, args) => {
    await connected;
    const callId = 'c' + ++calls;
    const answer = new Promise(r => waiting.set(callId, r));
    line.onmessage({data: JSON.stringify({v: 1, type: 'call', callId, tool, args, client: 'Haskap'})});
    const m = await answer, said = (m.content || []).map(c => c.text || '').join('\n');
    if (m.type === 'error' || m.isError) throw new Error(m.message || said || m.code);
    return said;
  };

  // ------------------------------------------------------------ the person's theme

  let theme = null;
  // Returns: percent of colour a with the rest of b.
  const mix = (a, b, percent) => '#' + [1, 3, 5].map(i => Math.round((parseInt(a.slice(i, i + 2), 16) * percent + parseInt(b.slice(i, i + 2), 16) * (100 - percent)) / 100)
    .toString(16).padStart(2, '0')).join('');
  // Returns: colour c no lighter than most percent, its hue kept.
  const darker = (c, most) => {
    const [r, g, b] = [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16) / 255), hi = Math.max(r, g, b), lo = Math.min(r, g, b);
    const l = (hi + lo) / 2, want = most / 100;
    if (l <= want) return c;
    const s = hi === lo ? 0 : (hi - lo) / (1 - Math.abs(2 * l - 1)), span = s * (1 - Math.abs(2 * want - 1)), from = want - span / 2;
    return '#' + [r, g, b].map(x => Math.round(255 * (from + (hi === lo ? 0 : (x - lo) / (hi - lo)) * span)).toString(16).padStart(2, '0')).join('');
  };
  // Returns: what the project's colour c (#rrggbb, or with its transparency) is in the person's theme.
  const inTheme = c => {
    const plain = c.slice(0, 7).toLowerCase(), role = COLOURS.roles[plain];
    return (role ? mix(theme[role[0]], theme[role[2]], role[1]) : darker(plain, COLOURS.bright[theme.mode])) + c.slice(7);
  };
  const rules = document.createElement('style'), seen = new Set();
  // Gives each colour the drawing uses its colour in the theme, by a rule: the drawing itself is not touched.
  function recolour(){
    if (!theme) return;
    let more = '';
    for (const e of document.querySelectorAll('svg [fill^="#"], svg [stroke^="#"]')) for (const what of ['fill', 'stroke']) {
      const c = e.getAttribute(what);
      if (!c || c[0] !== '#' || c.length < 7 || seen.has(what + c)) continue;
      seen.add(what + c); more += `svg [${what}="${c}"]{${what}:${inTheme(c)}}\n`;
    }
    if (more) rules.append(more);
  }
  // Wears theme t: the six colours and light or dark.
  function wear(t){
    theme = t; root.dataset.haskapTheme = t.mode;
    for (const [k, v] of Object.entries(t)) if (k !== 'mode') root.style.setProperty('--haskap-' + k, v);
    seen.clear(); rules.textContent = ''; recolour();
  }
  // ------------------------------------------------------------ the map

  // The least size (1: as drawn) at which the drawing's small print (12.5 px, frame.css) is easily read; and what is left free around
  // the drawing, between its rows and between machines side by side (px).
  const READ = 0.86, EDGE = 20, ROW = 52, BESIDE = 40;
  // How the ids of a machine's card and of the box for its steps start (harness.ui.machine_map.CARD, ZONE).
  const CARD = 'machine-', ZONE = 'steps-';
  const here = document.createElement('style'), links = document.createElement('div'); links.id = links.className = 'haskap-links';
  let map = null, room = null, turn = Promise.resolve(), busy = 0;
  // Where the drawing is to be ([x, y, scale]), whether the person moved it there, and until when it is they who move it.
  let at = null, theirs = false, byHand = 0;
  const canvas = () => document.querySelector('svg.canvas');
  // Returns: what of the drawing itself (and not of a picture of it) selector ``what`` names.
  const drawn = what => [...canvas().querySelectorAll(what)];
  // Returns: where the drawing is in the frame, as [x, y, scale], or null before it is there.
  const view = () => {
    const g = canvas() && canvas().querySelector('.viewport'), t = g && /translate\(([-\d.e]+),([-\d.e]+)\) scale\(([-\d.e]+)\)/.exec(g.getAttribute('transform') || '');
    return t && t.slice(1).map(Number);
  };
  const far = (a, b) => Math.abs(a[0] - b[0]) > 0.5 || Math.abs(a[1] - b[1]) > 0.5 || Math.abs(a[2] - b[2]) > 0.001;
  // Moves the drawing to ``to`` (view()'s) by the wheel, as a person would.
  const move = to => {
    const svg = canvas(), r = svg.getBoundingClientRect(), now = view();
    const wheel = how => svg.dispatchEvent(new WheelEvent('wheel', {bubbles: true, cancelable: true, clientX: r.left, clientY: r.top, ...how}));
    const steps = 100 * Math.log(now[2] / to[2]), times = Math.ceil(Math.abs(steps) / 10);
    for (let i = 0; i < times; i++) wheel({ctrlKey: true, deltaY: steps / times});
    const moved = view();
    wheel({deltaX: moved[0] - to[0], deltaY: moved[1] - to[1]});
  };
  // Keeps the links on their boxes as the drawing is moved, and the drawing where it is to be: the editor fits it anew when it
  // opened something, the person moves it.
  const follow = () => {
    const now = view();
    if (!now) return;
    if (at && !busy && far(now, at)) { if (performance.now() < byHand) { at = now; theirs = true; } else { busy++; move(at); busy--; } }
    links.style.transform = `translate(${now[0]}px,${now[1]}px) scale(${now[2]})`;
  };

  const cards = p => p.nodes.filter(n => !n.parent);
  let picked = null, opens = 0;
  // Returns: where each card is drawn: {id: [x, y]}.
  const drawnAt = () => Object.fromEntries(drawn('.viewport > g[data-node]').map(g => [g.dataset.node, /translate\(([-\d.e]+),([-\d.e]+)\)/.exec(g.getAttribute('transform')).slice(1).map(Number)]));
  // Opens ``project``, whose cards all have a place, in the editor, as its "Open file" does with a file picked. Returns once it is drawn.
  const openHere = async project => {
    picked = new File([JSON.stringify(project)], `haskap-${++opens}.homelab.json`);
    const name = picked.name, want = cards(project).map(n => [n.id, n.x, n.y]);
    document.querySelectorAll('.toolbar .tool-group:has(.collapsible) button')[1].click();
    // Returns: whether it is all there: the file's name in the editor's bar, and each card in its place.
    const there = () => { const now = drawnAt(); return document.querySelector('.file-text').textContent === name && want.every(([id, x, y]) => now[id] && now[id][0] === x && now[id][1] === y); };
    for (const end = performance.now() + 10000; !there();) {
      if (performance.now() > end) throw new Error('the editor did not open the map');
      await new Promise(r => setTimeout(r, 10));
    }
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  };
  const inside = (p, id) => p.nodes.filter(n => n.parent === id);
  // Returns: project ``p`` with its cards at ``where`` ({id: [x, y]}).
  const putAt = (p, where) => ({...p, nodes: p.nodes.map(n => (where[n.id] ? {...n, x: where[n.id][0], y: where[n.id][1]} : n))});
  const known = new Map();
  // Returns: the size of each card of ``p`` as the editor draws it: {id: [width, height]}.
  const sizes = async p => {
    const key = JSON.stringify(p.nodes.map(n => ({...n, x: 0, y: 0})));
    if (!known.has(key)) {
      if (known.size > 40) known.clear();
      await openHere(putAt(p, Object.fromEntries(cards(p).map((n, i) => [n.id, [opens, i * 3000]]))));
      known.set(key, Object.fromEntries(drawn('.viewport > g[data-node]').map(g => { const b = g.getBBox(); return [g.dataset.node, [b.width, b.height]]; })));
    }
    return known.get(key);
  };
  // Returns: ``p`` with less of each machine: its hardware in one line, its steps in two columns, and in place of an empty box what
  // the box says, beside the machine's name.
  const brief = p => {
    const gone = new Set(), change = {};
    for (const z of p.nodes) {
      if (z.kind !== 'zone' || !z.id.startsWith(ZONE)) continue;
      const held = inside(p, z.id), m = p.nodes.find(n => n.id === z.parent), tiles = m.hardware || [];
      const line = tiles.map(t => (/^[CG]PU$/.test(t.label) ? t.value : `${t.value} ${t.label}`)).join(' · ');
      change[m.id] = {hardware: [], os: line || m.os, config: line ? m.os : null, w: 678};
      if (held.length) { change[z.id] = {columns: 2}; held.forEach((n, i) => { change[n.id] = {column: i % 2}; }); }
      else { gone.add(z.id); Object.assign(change[m.id], {type: z.note, role: 'other'}); }
    }
    return {...p, nodes: p.nodes.filter(n => !gone.has(n.id)).map(n => (change[n.id] ? {...n, ...change[n.id]} : n))};
  };
  // Returns: the first card on top and the others under it, ``per`` in a row: {where: {id: [x, y]}, w, h}.
  const rows = (ids, size, per) => {
    const lines = [ids.slice(0, 1)], where = {};
    for (let i = 1; i < ids.length; i += per) lines.push(ids.slice(i, i + per));
    const wide = lines.map(l => l.reduce((w, id) => w + size[id][0], BESIDE * (l.length - 1))), w = Math.max(...wide);
    let y = 0;
    lines.forEach((l, i) => {
      let x = (w - wide[i]) / 2;
      for (const id of l) { where[id] = [Math.round(x), Math.round(y)]; x += size[id][0] + BESIDE; }
      y += Math.max(...l.map(id => size[id][1])) + ROW;
    });
    return {where, w, h: y - ROW};
  };
  // Returns: ``p`` laid out for the room there is: the machines whole where that can be read, else with less of each, and as many in a row
  // as can be read; the largest that fits, or, when none does, one that is as wide as the room and goes on below it.
  const laidOut = async p => {
    const [w, h] = room.map(x => x - 2 * EDGE);
    let below = null;
    for (const q of [p, brief(p)]) {
      const size = await sizes(q), ids = cards(q).map(n => n.id);
      const ways = ids.slice(0, Math.max(1, ids.length - 1)).map((_, i) => rows(ids, size, i + 1));
      const fits = ways.map(way => [Math.min(1, w / way.w, h / way.h), way]).filter(([scale]) => scale >= READ);
      if (fits.length) return putAt(q, fits.sort((a, b) => b[0] - a[0] || a[1].h - b[1].h)[0][1].where);
      below = putAt(q, (ways.filter(way => w / way.w >= READ).pop() || ways[0]).where);
    }
    return below;
  };
  // Returns: where the drawing is to be in a frame of this ``width`` and ``height``: all of it when it can be read then, else at a size
  // that can, from the machine it was opened at or from its top and this PC's card; whether all of it is seen; and what it takes.
  const home = (width, height) => {
    const parts = drawn('.viewport > g[data-node], .viewport > .cables, .viewport > .cable-labels').map(g => {
      const b = g.getBBox(), t = /translate\(([-\d.e]+),([-\d.e]+)\)/.exec(g.getAttribute('transform') || '') || [0, 0, 0];
      return b.width || b.height ? {id: g.dataset.node, from: [b.x + +t[1], b.y + +t[2]], to: [b.x + b.width + +t[1], b.y + b.height + +t[2]]} : null;
    }).filter(Boolean);
    const from = [0, 1].map(i => Math.min(...parts.map(b => b.from[i]))), to = [0, 1].map(i => Math.max(...parts.map(b => b.to[i])));
    const frame = [width, height], free = frame.map(x => x - 2 * EDGE), long = [0, 1].map(i => to[i] - from[i]);
    const all = Math.min(1, free[0] / long[0], free[1] / long[1]), scale = all >= READ ? all : Math.max(READ, Math.min(1, free[0] / long[0]));
    const card = id => parts.find(b => b.id === CARD + id), start = map && map.at && card(map.at), first = card('this-pc');
    const place = [0, 1].map(i => {
      if (long[i] * scale <= free[i] + 1) return (frame[i] - long[i] * scale) / 2 - from[i] * scale;
      const wish = start ? frame[i] / 2 - (start.from[i] + start.to[i]) / 2 * scale : EDGE - (i || !first ? from : first.from)[i] * scale;
      return Math.min(EDGE - from[i] * scale, Math.max(frame[i] - EDGE - to[i] * scale, wish));
    });
    return {to: [...place, scale], whole: scale === all, size: long.map((x, i) => Math.min(frame[i], Math.ceil(x * scale) + 2 * EDGE))};
  };
  // Holds a picture of the drawing over it while work changes it in steps, so only the end is seen.
  const covered = async work => {
    const cover = document.createElement('div'), boxes = links.cloneNode(true); cover.id = 'haskap-cover'; boxes.removeAttribute('id');
    cover.append(canvas().cloneNode(true), boxes); document.body.append(cover); links.hidden = true; busy++;
    try { await work(); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); } finally { busy--; cover.remove(); links.hidden = false; }
  };
  // Returns: a ``tag`` over node ``id`` of the drawing, or null when it is not drawn.
  const over = async (tag, id) => {
    const box = /Drawn at: x (-?\d+), y (-?\d+), (\d+) × (\d+)/.exec(await call('get_node', {id}));
    if (!box) return null;
    const e = document.createElement(tag); e.style.cssText = `left:${box[1]}px;top:${box[2]}px;width:${box[3]}px;height:${box[4]}px`;
    return e;
  };
  // Shows the map posted last, laid out for the room there is, where the person left it when they moved it.
  const show = async () => {
    const now = map;
    await covered(async () => {
      await openHere(await laidOut(now.project));
      // The machine the map was opened at has an outline: its card its own, a VM (inside a card) one over it.
      here.textContent = now.at ? `.canvas [data-node=${JSON.stringify(CARD + now.at)}] path{stroke:var(--haskap-accent);stroke-width:4}` : '';
      const boxes = [];
      for (const n of now.project.nodes.filter(n => n.id.startsWith(CARD))) {
        const e = await over('div', n.id);
        if (e) { e.dataset.machine = n.id.slice(CARD.length); e.toggleAttribute('data-here', !!n.parent && e.dataset.machine === now.at); boxes.push(e); }
      }
      for (const l of now.links) {
        const b = await over('button', l.id);
        if (b) { b.type = 'button'; b.tabIndex = -1; b.title = l.label; b.onclick = () => say({run: l.run_id}); boxes.push(b); }
      }
      links.replaceChildren(...boxes);
      say({size: home(...room).size});
      settle();
    });
    settle(); follow();
    say({shown: now.links.length});
  };
  // Puts the drawing where it is to be in the frame as it is now, unless the person moved it.
  const settle = () => { if (!theirs) at = home(innerWidth, innerHeight).to; move(at); };
  // Makes the drawing smaller (-1) or larger (1), or shows all of it (0).
  const zoom = by => {
    const first = home(innerWidth, innerHeight), all = document.querySelector('.zoom-label');
    if (!by && first.whole) { at = first.to; theirs = false; follow(); return; }
    byHand = performance.now() + 600;
    (by < 0 ? all.previousElementSibling : by ? all.nextElementSibling : all).click();
  };

  // The map is held still: a drag moves the view and the wheel makes it larger or smaller; nothing else reaches the editor.
  const hold = () => {
    let from = null;
    // Tells the page the machine under the point pressed, the innermost one (a VM in this PC).
    const press = (x, y) => {
      const on = [...links.querySelectorAll('[data-machine]')].filter(d => { const r = d.getBoundingClientRect(); return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom; }).pop();
      if (on) say({machine: on.dataset.machine});
    };
    addEventListener('pointerdown', e => {
      const svg = canvas();
      if (!svg || !svg.contains(e.target) || !e.isTrusted) return;
      e.stopImmediatePropagation();
      if (e.button !== 0 && e.button !== 1) return;
      byHand = Infinity; from = e.button ? null : [e.clientX, e.clientY];
      svg.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 1, buttons: 4, pointerId: e.pointerId, pointerType: e.pointerType, clientX: e.clientX, clientY: e.clientY}));
    }, true);
    for (const what of ['pointerup', 'pointercancel']) addEventListener(what, e => {
      if (byHand === Infinity) byHand = performance.now() + 100;
      if (from && what === 'pointerup' && Math.hypot(e.clientX - from[0], e.clientY - from[1]) < 5) press(e.clientX, e.clientY);
      from = null;
    }, true);
    // (As Haskap's own graphs do: the plain wheel zooms too.)
    addEventListener('wheel', e => {
      if (!e.isTrusted) return;
      e.preventDefault(); e.stopImmediatePropagation(); byHand = performance.now() + 300;
      canvas().dispatchEvent(new WheelEvent('wheel', {bubbles: true, cancelable: true, ctrlKey: true, clientX: e.clientX, clientY: e.clientY, deltaY: e.deltaY * (e.ctrlKey ? 1 : 0.16)}));
    }, {capture: true, passive: false});
    addEventListener('keydown', e => { e.stopImmediatePropagation(); if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); say({key: e.key}); } }, true);
    for (const what of ['dblclick', 'contextmenu', 'dragover', 'drop', 'paste']) addEventListener(what, e => { e.stopImmediatePropagation(); }, true);
    addEventListener('resize', () => { if (at && !busy) settle(); });
    HTMLInputElement.prototype.click = function(){ Object.defineProperty(this, 'files', {value: [picked]}); this.onchange(); };
  };

  // ------------------------------------------------------------ the page's side

  // Does each thing the page asks, one after another. Errors are posted, never thrown.
  const later = work => { turn = turn.then(work).catch(e => say({problem: String(e && e.message || e)})); };
  let isReady; const ready = new Promise(r => { isReady = r; });
  addEventListener('message', e => {
    const m = e.source === parent && e.data && e.data.haskapMap;
    if (!m) return;
    if (m.open) {
      local.setItem('homelab-diagram.lang', m.open.language === 'vi' ? 'vi' : 'en');
      wear(m.open.theme); hold(); opened(m.open);
    }
    if (m.theme) wear(m.theme);
    // (In a window of another shape the machines are laid out again.)
    if (m.room) { if (room && map) { theirs = false; later(show); } room = m.room; }
    if (m.show) { map = m.show; later(async () => { await ready; await show(); }); }
    if (m.zoom != null && map) later(() => zoom(m.zoom));
  });

  new MutationObserver(() => {
    recolour(); follow();
    // The editor asks its user whether an assistant may use the drawing: here that is Haskap itself.
    const ask = document.querySelector('[role=alertdialog]:has(#confirm-title) .btn.primary'); if (ask) ask.click();
    if (document.querySelector('.boot-problem')) say({old: true});
    if (isReady && canvas() && document.querySelector('.zoom-label')) {
      const go = isReady; isReady = null;
      document.body.append(links);
      requestAnimationFrame(go);
    }
  }).observe(root, {childList: true, subtree: true, attributes: true, attributeFilter: ['fill', 'stroke', 'transform', 'href']});
  addEventListener('DOMContentLoaded', () => { document.head.append(rules, here); });
  say({waiting: true});
})();
