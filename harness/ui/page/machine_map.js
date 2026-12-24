// harness/ui/page/machine_map.js
// Purpose: The map on Settings, Machines (once a machine is added): this PC, a line to each machine,
//   whether it answers now, how much of Haskap's room there the steps at work may take, and each of
//   those steps, which opens its run. Drawn again every few seconds while it is on screen.
// Used by: page/machines.js drawMachinesSettings (machineMap); reads GET /api/machines/map
//   (harness.ui.machine_map). Mirrored on a right-to-left page; one column at 390px wide.

const MACHINE_MAP_CSS = `
.mmap{position:relative;display:grid;gap:44px;justify-items:center;padding:22px 18px;border-top:1px solid var(--line);border-radius:0 0 var(--r-card) var(--r-card);background-color:var(--bg);
  background-image:radial-gradient(color-mix(in srgb,var(--line) 50%,var(--bg)) 1px,transparent 1px);background-size:22px 22px}
.mmap-lines{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;overflow:visible}
.mmap-lines path{fill:none;stroke:var(--dim);stroke-width:1.4}
.mmap-lines path[data-busy="1"]{stroke:var(--accent);stroke-width:2.4}
.mmap-lines path[data-standing=off]{stroke-dasharray:3 5} .mmap-lines path[data-standing=asleep]{stroke-dasharray:8 5}
.mmap-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:16px;width:100%;align-items:start}
.mmap-card{position:relative;display:grid;gap:8px;min-width:0;padding:12px 14px;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));background:var(--raised)}
.mmap>.mmap-card{width:min(100%,320px)}
.mmap-card[data-busy="1"]{border-color:var(--accent)}
.mmap-top{display:flex;align-items:center;gap:8px;min-width:0} .mmap-top b{overflow-wrap:anywhere;min-width:0} .mmap-top .set-tag{margin-inline-start:auto;flex:none}
.mmap-room{display:grid;gap:4px;font-size:12.5px;color:var(--dim)}
.mmap-bar{height:5px;border-radius:min(3px,var(--r-cap));background:color-mix(in srgb,var(--dim) 22%,var(--bg));overflow:hidden} .mmap-bar i{display:block;height:100%;background:var(--accent)}
.mmap-steps{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.mmap-steps a{display:block;padding:6px 10px;border-inline-start:3px solid var(--accent);background:var(--accent-soft);border-radius:min(6px,var(--r-cap));color:var(--ink);text-decoration:none;font-size:13px;overflow-wrap:anywhere}
.mmap-steps a:hover b{text-decoration:underline} .mmap-steps small{display:block;color:var(--dim);font-size:12px}
@media (max-width:700px){.mmap{gap:22px;padding:14px 12px 14px 30px} [dir=rtl] .mmap{padding:14px 30px 14px 12px} .mmap-row{grid-template-columns:1fr} .mmap>.mmap-card{width:100%}}
`;
(() => { const s = document.createElement('style'); s.id = 'machine-map-css'; s.textContent = MACHINE_MAP_CSS; document.head.append(s); })();

// How often the map is read again while it is on screen.
const MACHINE_MAP_EVERY = 5000;
const MACHINE_STANDING = {on: ['ok', T('Answers')], off: ['warn', T('Not answering')], asleep: ['', T('Starts when needed')], unchecked: ['', T('Not checked yet')]};

// Returns: The card of machine m of the map: its name, how it stands, its room and the steps at work.
function machineMapCard(m){
  const c = el('div', 'mmap-card'); c.dataset.part = 'machine-map-card'; c.dataset.machine = m.id; c.dataset.standing = m.standing;
  c.dataset.busy = m.steps.length ? '1' : '0';
  const top = el('div', 'mmap-top'), st = MACHINE_STANDING[m.standing] || MACHINE_STANDING.unchecked;
  top.append(setDot(st[0] === 'ok' ? 'on' : st[0] === 'warn' ? 'bad' : ''), el('b', null, m.id === 'this-pc' ? T('This PC') : m.label));
  if (m.id !== 'this-pc') top.append(setTag(st[1], st[0]));
  c.append(top);
  if (m.room_mb) {
    const room = el('div', 'mmap-room'), bar = el('div', 'mmap-bar'), fill = el('i');
    fill.style.width = Math.min(100, Math.round(100 * m.taken_mb / m.room_mb)) + '%'; bar.append(fill);
    room.append(el('span', null, m.steps.length ? T('Steps may use {taken} of {room}', {taken: machineGb(m.taken_mb), room: machineGb(m.room_mb)}) : T('{room} for steps', {room: machineGb(m.room_mb)})), bar);
    c.append(room);
  }
  if (m.steps.length) {
    const ul = el('ul', 'mmap-steps');
    for (const s of m.steps) {
      const a = el('a'); a.href = '#entryrun/' + s.run_id; a.dataset.part = 'machine-map-step'; a.title = s.goal;
      a.append(el('b', null, s.label), el('small', null, [s.entry, s.lead ? T('on the team of {agent}', {agent: s.lead}) : s.route ? T('route {name}', {name: s.route}) : ''].filter(Boolean).join(' · ')));
      const li = el('li'); li.append(a); ul.append(li);
    }
    c.append(ul);
  } else c.append(el('span', 'dim', T('Nothing runs here now.')));
  return c;
}

// Draws the lines of map box from this PC's card to each machine's: down and across on a wide page, along
// the start edge when the cards stand under each other.
function machineMapLines(box){
  const svg = box.querySelector('.mmap-lines'), cards = [...box.querySelectorAll('.mmap-card')]; if (!svg || !cards.length) return;
  const o = box.getBoundingClientRect(), at = e => { const r = e.getBoundingClientRect(); return {l: r.left - o.left, r: r.right - o.left, t: r.top - o.top, b: r.bottom - o.top}; };
  const hub = at(cards[0]), rtl = getComputedStyle(box).direction === 'rtl', rest = cards.slice(1).map(c => [c, at(c)]);
  const column = rest.length > 0 && rest.every(([, r]) => Math.abs(r.l - hub.l) < 2 && Math.abs(r.r - hub.r) < 2);
  svg.replaceChildren();
  for (const [c, r] of rest) {
    const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    if (column) { const x = rtl ? hub.r + 14 : hub.l - 14, side = rtl ? 'r' : 'l'; p.setAttribute('d', `M${hub[side]} ${(hub.t + hub.b) / 2}H${x}V${r.t + 24}H${r[side]}`); }
    // (Under a first row of machines, the line goes down beside the cards, never through one.)
    else { const x0 = (hub.l + hub.r) / 2, x1 = (r.l + r.r) / 2, first = r.t - rest[0][1].t < 2, y = hub.b + 22;
      p.setAttribute('d', first ? `M${x0} ${hub.b}V${y}H${x1}V${r.t}` : `M${x0} ${hub.b}V${y}H${r.l - 8}V${r.t + 24}H${r.l}`); }
    p.dataset.standing = c.dataset.standing; p.dataset.busy = c.dataset.busy; svg.append(p);
  }
}

// Returns: The map's card for the Machines page, filled when it is read and kept fresh while it is on the page.
function machineMap(){
  const card = setCard(T('Map'), T('What runs on each machine now. A line that is dashed goes to a machine that is off or does not answer.'), 'machine-map');
  const box = el('div', 'mmap'); box.dataset.part = 'machine-map'; box.setAttribute('role', 'group'); box.setAttribute('aria-label', T('Map of your machines')); card.append(box);
  let last = '';
  const read = async () => {
    const d = await api('/api/machines/map').catch(() => null);
    if (d && d.machines && JSON.stringify(d) !== last) {
      last = JSON.stringify(d);
      const on = document.activeElement && box.contains(document.activeElement) ? document.activeElement.getAttribute('href') : '';
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); svg.setAttribute('class', 'mmap-lines'); svg.setAttribute('aria-hidden', 'true');
      const row = el('div', 'mmap-row'); row.append(...d.machines.slice(1).map(machineMapCard));
      box.replaceChildren(svg, machineMapCard(d.machines[0]), row);
      if (on) { const again = [...box.querySelectorAll('a')].find(a => a.getAttribute('href') === on); if (again) again.focus(); }
      machineMapLines(box);
    }
    if (box.isConnected) setTimeout(() => { if (box.isConnected && !document.hidden) read(); else if (box.isConnected) document.addEventListener('visibilitychange', read, {once: true}); }, MACHINE_MAP_EVERY);
  };
  new ResizeObserver(() => machineMapLines(box)).observe(box);
  setTimeout(read);
  return card;
}
