// harness/ui/page/machine_map.js
// Purpose: The map of the machines, a pop-up (Settings, Machines, "Open map"; a run with steps on another
//   machine opens it there): this PC, its Linux VM, each machine added and how it is reached, and the steps
//   at work on each now, drawn by Homelab Diagram's own editor in a sealed frame
//   (harness.ui.machine_map_frame) in the person's theme and kept fresh while it is open. A press on a step
//   opens its run, one on a machine its details. On a phone, in a browser too old for the editor and while it
//   is not installed (it is then downloaded, with Retry when that fails), a list of the machines and what runs
//   on each takes its place; a screen reader always has that list. As it opens, what the machines have is read
//   again in the background, and a link beside the title leads to the computers the person's SSH settings name.
// Used by: page/machines.js drawMachinesSettings, page/conversation_run.js crRun (openMachineMap). Reads GET
//   /api/machines/map and posts to /api/machines/map/install and /fresh (harness.ui.machine_map); its side of the frame
//   is harness/ui/machine_map_frame/frame.js.

const MACHINE_MAP_CSS = `
/* (One size, whatever it shows: the view moves in it, the window never does.) */
.modal.set-pop.mmap-pop .sheet{width:min(1400px,100%);height:min(920px,100%);max-height:100%}
.modal.set-pop.mmap-pop .set-pop-head{padding-block-end:14px;border-bottom:1px solid var(--line)}
.modal.set-pop.mmap-pop .sheet>.body{padding:0;flex:1;min-height:0;overflow:hidden}
.mmap{position:relative;flex:1;min-height:0;background:var(--bg);overflow:hidden}
.mmap[data-drawn="0"]{overflow:auto;background:none}
.mmap iframe{position:absolute;inset:0;width:100%;height:100%;border:0;opacity:0}
.mmap iframe[data-ready="1"]{opacity:1}
.mmap-zoom{display:flex;flex:none;border:1px solid var(--line);border-radius:min(9px,var(--r-cap));overflow:hidden} .mmap-zoom[hidden]{display:none}
.mmap-zoom button{border:0;border-radius:0;background:transparent;color:var(--ink);min-width:34px;min-height:32px;padding:0 9px;font-size:13px;cursor:pointer}
.mmap-zoom button+button{border-inline-start:1px solid var(--line)}
.mmap-zoom button:hover{background:color-mix(in srgb,var(--ink) 7%,transparent)}
.mmap-found{flex:none} .mmap-found[hidden]{display:none}
@media(max-width:700px){.modal.set-pop.mmap-pop .set-pop-head{flex-wrap:wrap} .mmap-found{order:1;flex-basis:100%;justify-content:flex-start;text-align:start}}
.mmap-say{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:0;padding:14px 22px;font-size:13px;color:var(--dim)}
.mmap-say:empty{display:none}
.mmap[data-drawn="1"] .mmap-say{position:absolute;inset:0;justify-content:center;pointer-events:none}
.mmap-list{list-style:none;margin:0;padding:2px 22px 10px}
.mmap-list>li{padding:12px 0;border-top:1px solid var(--line-soft)} .mmap-list>li:first-child{border-top:0}
.mmap-list .mmap-list{padding-inline-end:0} .mmap-list .mmap-list>li{padding:8px 0;border-top:0}
.mmap-top{display:flex;align-items:center;gap:8px;min-width:0} .mmap-top b{overflow-wrap:anywhere;min-width:0} .mmap-top .set-tag{margin-inline-start:auto;flex:none}
.mmap-list small{display:block;color:var(--dim);font-size:12.5px;margin-top:3px;overflow-wrap:anywhere}
.mmap-steps{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:6px}
.mmap-steps a{display:block;padding:7px 10px;border-inline-start:3px solid var(--accent);background:var(--accent-soft);border-radius:min(6px,var(--r-cap));color:var(--ink);text-decoration:none;font-size:13px;overflow-wrap:anywhere}
.mmap-steps a:hover b{text-decoration:underline}
.mmap[data-drawn="1"] .mmap-list:not(:focus-within){position:absolute;width:1px;height:1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.mmap[data-drawn="1"] .mmap-list:focus-within{position:absolute;inset:0;overflow:auto;background:var(--raised);z-index:1}
`;
(() => { const s = document.createElement('style'); s.id = 'machine-map-css'; s.textContent = MACHINE_MAP_CSS; document.head.append(s); })();

// How often the map is read again while it is open; how long the editor may take to start.
const MACHINE_MAP_EVERY = 5000, MACHINE_MAP_STARTS = 25000;
const MACHINE_STANDING = {on: ['ok', T('Answers')], off: ['warn', T('Not answering')], asleep: ['', T('Starts when needed')], unchecked: ['', T('Not checked yet')]};

// Returns: machine m of the list: its name, how it stands, its room and the steps at work; this PC's Linux VM (vms) inside it.
function machineMapItem(m, vms = []){
  const li = el('li'); li.dataset.part = 'machine-map-card'; li.dataset.machine = m.id; li.dataset.standing = m.standing;
  const top = el('div', 'mmap-top'), st = MACHINE_STANDING[m.standing] || MACHINE_STANDING.unchecked, here = m.id === 'this-pc';
  top.append(setDot(st[0] === 'ok' ? 'on' : st[0] === 'warn' ? 'bad' : ''), el('b', null, here ? T('This PC') : m.label));
  if (!here) top.append(setTag(st[1], st[0]));
  li.append(top);
  if (m.address && !m.vm) li.append(el('small', null, `${m.how} · ${m.address}`));
  if (m.room_mb) li.append(el('small', null, m.steps.length ? T('Steps may use {taken} of {room}', {taken: machineGb(m.taken_mb), room: machineGb(m.room_mb)}) : T('{room} for steps', {room: machineGb(m.room_mb)})));
  if (m.steps.length) {
    const ul = el('ul', 'mmap-steps');
    for (const s of m.steps) {
      const a = el('a'); a.href = '#entryrun/' + s.run_id; a.dataset.part = 'machine-map-step'; a.title = s.goal;
      a.append(el('b', null, s.label), el('small', null, [s.entry, s.lead ? T('on the team of {agent}', {agent: s.lead}) : s.route ? T('route {name}', {name: s.route}) : ''].filter(Boolean).join(' · ')));
      const at = el('li'); at.append(a); ul.append(at);
    }
    li.append(ul);
  } else li.append(el('small', null, T('Nothing runs here now.')));
  if (vms.length) { const ul = el('ul', 'mmap-list'); ul.append(...vms.map(v => machineMapItem(v))); li.append(ul); }
  return li;
}

// Returns: a frame with the editor for ``project``, given the theme and the language when it asks, and the theme again whenever that
// changes. on(message) gets what it posts. Its send(message) posts to it, its end() takes it away.
function machineMapFrame(project, on){
  const f = el('iframe'); f.title = T('Map of your machines'); f.setAttribute('sandbox', 'allow-scripts');
  const tell = m => { if (f.contentWindow) f.contentWindow.postMessage({haskapMap: m}, '*'); };
  let early = [];
  // (What is sent before it listens is kept until it does.)
  f.send = m => { if (early) early.push(m); else tell(m); };
  // Hears the frame until it leaves the page.
  const hear = e => {
    if (e.source !== f.contentWindow || !e.data || !e.data.haskapMap) return;
    if (e.data.haskapMap.waiting) {
      tell({open: {project, theme: window.HaskapAppearance.inUse(), language: document.documentElement.lang}});
      const kept = early || []; early = null; kept.forEach(tell);
    }
    else on(e.data.haskapMap);
  };
  const wear = () => tell({theme: window.HaskapAppearance.inUse()});
  addEventListener('message', hear); document.addEventListener('haskap-theme', wear);
  f.end = () => { removeEventListener('message', hear); document.removeEventListener('haskap-theme', wear); f.remove(); };
  f.src = '/map-frame/';
  return f;
}

// Opens the map of the machines, at machine ``at`` (its id) when one is given, and keeps it fresh until it is closed.
function openMachineMap(at = ''){
  const s = setPop(T('Map of your machines'), {part: 'machine-map', cls: 'mmap-pop'});
  const box = el('div', 'mmap'), say = el('p', 'mmap-say'), list = el('ul', 'mmap-list'), zoom = el('div', 'mmap-zoom');
  say.setAttribute('role', 'status'); list.dataset.part = 'machine-map-list'; zoom.dataset.part = 'machine-map-zoom'; zoom.hidden = true;
  for (const [n, sign, name] of [[-1, '−', T('Zoom out')], [0, T('Fit'), T('Fit')], [1, '+', T('Zoom in')]]) {
    const b = el('button', null, sign); b.type = 'button'; b.setAttribute('aria-label', name); b.onclick = () => frame && frame.send({zoom: n}); zoom.append(b); }
  const more = setLink('', 'mmap-found'); more.dataset.part = 'machine-map-found'; more.setAttribute('aria-haspopup', 'dialog'); more.hidden = true;
  s.x.before(more, zoom); box.append(say, list); s.body.append(box); s.x.focus();
  const small = matchMedia('(max-width:700px)');
  let frame = null, sent = null, data = null, drawing = null, listed = '', broken = '', old = false, timer = 0, starts = 0;
  // Returns: the room the drawing has, which is the window's: [width, height].
  const room = () => [box.clientWidth, box.clientHeight];
  // Lays the machines out again for a window of another size.
  const resized = () => { if (frame) frame.send({room: room()}); };
  // Shows Haskap's loading animation in the middle of the window (words: what it waits for, when that says more than "Loading").
  const wait = words => { if (say.dataset.wait !== (words || '1')) { say.dataset.wait = words || '1'; say.replaceChildren(uiInStep(uiLogoLoader(words))); } };
  // Says ``what`` in its place (nothing: it is all there).
  const tell = (...what) => { delete say.dataset.wait; say.replaceChildren(...what); };
  // Takes the drawing away: the list is the map then.
  const undraw = () => { if (frame) frame.end(); frame = null; sent = null; clearTimeout(starts); };
  // Puts the machines on the list; the focus stays on the step it was on.
  const fillList = () => {
    const now = JSON.stringify(data.machines); if (now === listed) return;
    const on = list.contains(document.activeElement) ? document.activeElement.getAttribute('href') : '';
    const vms = data.machines.filter(m => m.vm), rest = data.machines.filter(m => !m.vm);
    list.replaceChildren(...rest.map((m, i) => machineMapItem(m, i ? [] : vms)));
    const again = on && [...list.querySelectorAll('a')].find(a => a.getAttribute('href') === on); if (again) again.focus();
    const start = !listed && at && [...list.querySelectorAll('[data-machine]')].find(li => li.dataset.machine === at); listed = now;
    if (start && small.matches) start.scrollIntoView();
  };
  // Opens the run of a step.
  const go = run => { s.close(); location.hash = '#entryrun/' + run; };
  list.addEventListener('click', e => { if (e.target.closest('a')) s.close(); });
  // Shows machine ``id``'s details, as the list of the machines does.
  const details = async id => {
    const got = await api('/api/machines').catch(() => null), m = got && got.machines && got.machines.find(x => x.id === id);
    if (m && box.isConnected) machineDetails(m, changed);
  };
  // The machines were changed from here: Settings behind the map, the map and what is offered are read again.
  const changed = () => { if (view.kind === 'settings' && view.id === 'machines') render(); read(); offer(); };
  // Puts the link to the computers of the person's SSH settings beside the title, when there are some.
  const offer = async () => {
    const found = await foundMachines();
    more.hidden = !found.length; more.textContent = T('From your SSH settings ({n})', {n: found.length});
    more.onclick = () => {
      const p = setPop(T('From your SSH settings'), {part: 'machine-map-offers', cls: 'mach-dialog'});
      p.body.append(...foundMachineList(found, m => { p.close(); addMachineDialog(changed, m); }));
    };
  };
  // Opens the drawing's frame.
  const open = () => {
    frame = machineMapFrame(drawing.project, m => {
      if (m.shown != null) { clearTimeout(starts); frame.dataset.ready = '1'; frame.dataset.steps = m.shown; tell(); }
      if (m.run && drawing.links.some(l => l.run_id === m.run)) go(m.run);
      if (m.machine) details(m.machine);
      if (m.key === 'Escape') s.close();
      if (m.key === 'Tab') s.x.focus();
      if (m.problem) { console.error('The map:', m.problem); broken = T('The map could not be drawn here.'); redraw(); }
      if (m.old) { old = true; broken = T('This browser is too old to draw the map.'); redraw(); }
    });
    frame.setAttribute('aria-hidden', 'true'); frame.tabIndex = -1; frame.dataset.part = 'machine-map-frame';
    wait(); box.append(frame); frame.send({room: room()});
    starts = setTimeout(() => { broken = T('The map could not be drawn here.'); redraw(); }, MACHINE_MAP_STARTS);
  };
  // Shows what was read: the drawing where it can be, else the list with why.
  const redraw = () => {
    if (!data || !box.isConnected) return;
    const drawn = data.app.state === 'ready' && !small.matches && !broken;
    const coming = !drawn && !small.matches && !broken && data.app.state !== 'failed';
    box.dataset.drawn = drawn || coming ? '1' : '0'; zoom.hidden = !drawn; fillList();
    if (drawn) {
      if (!frame) open();
      if (sent !== drawing) { sent = drawing; frame.send({show: {...drawing, at}}); }
      return;
    }
    undraw();
    if (coming) { wait(T('Getting the map ({pct}%)…', {pct: Math.round(100 * data.app.done / (data.app.total || 1))})); return; }
    tell();
    if (small.matches) return;
    const again = setLink(T('Retry')); again.dataset.part = 'machine-map-retry';
    if (broken) { again.onclick = () => { broken = ''; redraw(); }; tell(broken, ...(old ? [] : [again])); }
    else { again.onclick = install; tell(T('The map could not be downloaded. {why}', {why: data.app.error}), again); }
  };
  // Starts getting the program that draws the map.
  const install = async () => { const r = await post('/api/machines/map/install', {}).catch(() => null); if (r && r.app) { data.app = r.app; redraw(); } next(1000); };
  // Reads the map; while its program is on its way, again every second. Once the map is closed it ends.
  const read = async () => {
    clearTimeout(timer);
    const d = box.isConnected && await api('/api/machines/map?mark=' + ((drawing && drawing.mark) || '')).catch(() => null);
    if (!box.isConnected) { undraw(); small.removeEventListener('change', redraw); removeEventListener('resize', resized); return; }
    if (d && d.machines) {
      data = d; if (d.drawing.project) drawing = d.drawing;
      if (d.app.state === 'not_installed' && !small.matches) { await install(); return; }
      redraw();
    }
    next(d && d.app && d.app.state === 'installing' ? 1000 : MACHINE_MAP_EVERY);
  };
  // Reads it again in ms, once the page is looked at.
  const next = ms => { clearTimeout(timer); timer = setTimeout(() => { if (box.isConnected && document.hidden) document.addEventListener('visibilitychange', read, {once: true}); else read(); }, ms); };
  small.addEventListener('change', redraw); addEventListener('resize', resized);
  wait(); box.dataset.drawn = '1';
  read(); offer();
  post('/api/machines/map/fresh', {}).catch(() => null);
}
