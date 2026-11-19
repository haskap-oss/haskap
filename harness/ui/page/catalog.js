// harness/ui/page/catalog.js
// Purpose: The Catalog page (#catalog; the home has no shelf buttons, as the mockup has it): its
//   shelves as tabs, one shelf shown at a time with its blurb and (on a shelf that
//   has them) its groups, each entry a card with View workflow and View graph, and, for an entry
//   not installed on this computer, its size and Install: the install runs in the background, one
//   at a time, its progress on the card (a thin bar with its percent or phase), an error in plain
//   words with Try again (entryInstall*, also used by the plan card, page/plan.js). Each "View …" opens
//   a pop-up over the Catalog: View graph (#catalog/<id>/graph) draws the entry's own steps with
//   Haskap's ring around them; View workflow (#catalog/<id>) says what it is for, its credit,
//   pinned version, licence, risk tier and whether it is installed, what it does and where it
//   works per connection (and, for an entry that searches the web, where it can search and how).
// Used by: index.html (render, the popstate handler: catalogKeep); reads GET
//   /api/catalog, /api/catalog/<id>, /api/catalog/<id>/graph and /api/catalog/installs, and posts
//   /api/catalog/<id>/install (harness.ui.entries_routes, harness.entries.install_queue), and
//   GET /api/entry-runs (harness.ui.host_runs). Graphs are drawn by page/graph.js
//   (window.HaskapGraph.mountGraph); pop-ups are index.html's sheet().

const CATALOG_CSS = `
.cat-page{display:grid;gap:18px;width:100%;min-width:0}.cat-page>h2{margin:0}.cat-lead{color:var(--dim);margin:0}
.tabs.cat-tabs{display:flex;flex-wrap:wrap;width:100%;max-width:none;box-sizing:border-box;overflow:visible}
.tabs.cat-tabs button{flex:1 1 auto;white-space:nowrap}
.cat-shelf{display:grid;gap:10px;min-width:0}.cat-shelf>p.cat-blurb{margin:0;color:var(--dim);font-size:13px}
.cat-shelf h4.cat-group{margin:8px 0 -2px;font-size:11.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}
.cat-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(250px,100%),1fr));gap:12px}
.cat-card{display:grid;grid-template-rows:auto auto auto 1fr;gap:7px;border:1px solid var(--line);border-radius:var(--r-card);padding:12px;background:var(--raised);min-width:0;text-align:left;color:inherit}
.cat-card h4{margin:0;font-size:15px;overflow-wrap:anywhere}.cat-card p{margin:0;font-size:13px}
.cat-card-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center;align-self:end;padding-top:4px}
.cat-card-acts .dim{font-size:12px}
.cat-meta{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:var(--dim)}
.modal.cat-pop .sheet{width:min(820px,100%);max-height:min(86vh,860px);max-height:min(86dvh,860px);border-radius:18px}
.modal.cat-pop.cat-pop-wide .sheet{width:min(1240px,100%)}
.cat-pop-head{display:flex;align-items:flex-start;gap:12px;padding:18px 20px 0}
.modal.cat-pop .cat-pop-head h3{flex:1;min-width:0;padding:0;border:0;font-size:20px;overflow-wrap:anywhere}
.cat-pop-credit{margin:0;padding:6px 20px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.modal.cat-pop .sheet>.body{padding:14px 20px 18px;gap:12px;min-height:0}
.modal.cat-pop .foot2{display:none}
.cat-pop-graph{display:flex;flex-direction:column;height:min(68vh,720px);height:min(68dvh,720px);min-height:300px}
.cat-graph-point{display:grid;gap:4px;font-size:13.5px}.cat-graph-point select{width:100%;max-width:100%;font:inherit}
.cat-entry{display:grid;gap:18px}.cat-entry>p{margin:0}.cat-entry h4{margin:0 0 8px;font-size:16px}
.cat-entry section>p{margin:0 0 6px}
.cat-facts{display:grid;grid-template-columns:max-content 1fr;gap:6px 14px;font-size:13.5px;margin:0}.cat-facts dt{color:var(--dim)}.cat-facts dd{margin:0;overflow-wrap:anywhere}
.cat-support{width:100%;border-collapse:collapse;font-size:13px}.cat-support th,.cat-support td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top;overflow-wrap:anywhere}
.cat-support th{color:var(--dim);font-weight:600;font-size:12px}
/* Headings and the connection's name wrap between words only: never "Connecti / on". */
.cat-support th,.cat-support td:first-child{overflow-wrap:break-word}
.entry-install{display:grid;gap:5px;font-size:12.5px;min-width:0}.entry-install:empty{display:none}
.entry-install-bar{height:4px;border-radius:2px;background:var(--line-soft);overflow:hidden}
.entry-install-bar>span{display:block;height:100%;width:0;background:var(--accent);border-radius:2px;transition:width .4s ease}
.entry-install-bar.waiting>span{width:30%;opacity:.45;animation:entry-install-wait 1.4s ease-in-out infinite alternate}
@keyframes entry-install-wait{from{transform:translateX(0)}to{transform:translateX(233%)}}
.entry-install-said{color:var(--dim);overflow-wrap:anywhere}
.entry-install .problem{margin:0}.entry-install-retry{justify-self:start}
@media(max-width:620px){.modal.cat-pop{padding:12px}.cat-pop-head{padding:14px 14px 0}.cat-pop-credit{padding:4px 14px 0}
  .modal.cat-pop .sheet>.body{padding:10px 14px 14px}.cat-facts{grid-template-columns:1fr}.cat-facts dd{margin-bottom:4px}.cat-support .cat-how{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'catalog-css'; s.textContent = CATALOG_CSS; document.head.append(s); })();

// The catalog as last read (GET /api/catalog), or null.
let catalogData = null;
// The shelf the Catalog page opens on next (chosen on the home page), or ''.
let catalogShelf = '';
// The shelf whose tab was last chosen on the Catalog page, or '' (its first).
let catalogTab = '';
// The open pop-up: {id, kind ('graph' or 'workflow'), dismiss(back)}, or null.
let catalogPop = null;
// Reads the catalog once per page view (the next render reads it again).
async function catalogLoad(){
  catalogData = await api('/api/catalog');
  return catalogData;
}

// A word for where an entry works: "Works on 6 of 7 connections", or that it needs none.
function catalogWorksOn(e){
  if (e.needs_model === false) return 'Calls no model: needs no connection';
  return 'Works on ' + e.works_on + ' of ' + (e.support || []).length + ' connections';
}

// An entry's licence as its credit line says it: "MIT", "CC BY-NC 4.0 · non-free" or "MIT · needs
// Claude Code" (its area, harness/entries/areas.py), or the licence alone from an older server.
function catalogLicence(c){ return (c && (c.licence_line || c.licence)) || ''; }

// ---- Installing an entry (POST /api/catalog/<id>/install: harness.entries.install_queue) ----

// The installs asked for in this Haskap (GET /api/catalog/installs, by entry), and who follows them:
// each listener fn(jobs) is called after each read, and is dropped when it returns false. Read every
// 1.5 s while one is queued or installing and someone follows.
const entryInstalls = {jobs: {}, fns: new Set(), timer: null};
// Adds listener fn and reads the installs soon. Returns nothing.
function entryInstallsOn(fn){ entryInstalls.fns.add(fn); entryInstallsTick(200); }
// Reads the installs after delay ms (once at a time), tells each listener, and reads again while
// one is under way.
function entryInstallsTick(delay){
  if (entryInstalls.timer) return;
  entryInstalls.timer = setTimeout(async () => {
    entryInstalls.timer = null;
    let r = null;
    try { r = await api('/api/catalog/installs'); } catch (e) { r = null; }
    if (r && r.installs) entryInstalls.jobs = r.installs;
    for (const fn of [...entryInstalls.fns]) {
      let keep = false; try { keep = fn(entryInstalls.jobs) !== false; } catch (e) { console.error(e); }
      if (!keep) entryInstalls.fns.delete(fn);
    }
    const going = Object.values(entryInstalls.jobs).some(j => j.state === 'queued' || j.state === 'installing');
    if (entryInstalls.fns.size && (going || !r)) entryInstallsTick(1500);
  }, delay);
}
// Asks Haskap to install entry id. Returns its job ({entry, state, ...}) or {error} (no room: said with
// the numbers; or it could not be reached).
async function entryInstallStart(id){
  const r = await post('/api/catalog/' + encodeURIComponent(id) + '/install', {}).catch(e => reachError(e));
  if (r && r.state) entryInstalls.jobs[id] = r;
  return r || {error: 'It could not be installed.'};
}
// Whether job j is queued or installing.
const entryInstallGoing = j => !!j && (j.state === 'queued' || j.state === 'installing');
// Fills box with job j of the entry named name: a thin bar with its percent (or a moving one while
// it waits or its share is not known) and what it is doing ("Installing Godogen… 40% · Downloading
// it"), or its error with Try again (retry()). An installed or absent job leaves box empty.
function entryInstallShow(box, j, name, retry){
  box.textContent = '';
  if (!j || j.state === 'installed') return;
  if (j.state === 'failed') {
    const p = el('div', 'problem', sentence(j.error || 'It could not be installed.')); p.dataset.part = 'entry-install-error';
    p.setAttribute('role', 'alert');
    const again = el('button', 'ghost small entry-install-retry', 'Try again'); again.type = 'button'; again.dataset.part = 'entry-install-retry';
    again.onclick = () => { again.disabled = true; retry(); };
    box.append(p, again); return;
  }
  const pct = j.state === 'installing' && j.percent != null ? Math.max(0, Math.min(100, j.percent)) : null;
  const bar = el('div', 'entry-install-bar' + (pct == null ? ' waiting' : '')); bar.dataset.part = 'entry-install-bar';
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Installing ' + name);
  bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100');
  if (pct != null) bar.setAttribute('aria-valuenow', String(pct));
  const fill = el('span'); if (pct != null) fill.style.width = pct + '%'; bar.append(fill);
  const said = j.state === 'queued'
    ? 'Waiting to install ' + name + (j.position > 1 ? ' (' + j.position + ' in line)' : '') + '…'
    : 'Installing ' + name + '…' + (pct != null ? ' ' + pct + '%' : '') + (j.phase && j.phase !== 'Starting' ? ' · ' + j.phase : '');
  const line = el('div', 'entry-install-said', said); line.dataset.part = 'entry-install-said'; line.setAttribute('role', 'status');
  box.append(bar, line);
}
// The words of an entry's state on this computer: "Installed", or "Not installed · about 2.1 GB"
// ("· size not known" when it was never measured).
function entryInstallWords(e){
  if (e.installed) return 'Installed';
  const s = e.size || {};
  return 'Not installed · ' + (s.words || 'size not known');
}

// One entry's card on a shelf: name, what it does, credit, risk tier and whether installed (with
// its size when not), with View workflow and View graph (each a pop-up; View graph disabled, said
// why, when it is not drawn), and Install for one not installed, its progress under them.
function catalogCard(e){
  const c = el('div', 'cat-card'); c.dataset.entry = e.id; c.dataset.part = 'catalog-card';
  c.dataset.installed = String(!!e.installed);
  c.append(el('h4', null, e.name), el('p', null, e.summary));
  const meta = el('div', 'cat-meta');
  const inst = el('span', null, entryInstallWords(e)); inst.dataset.part = 'catalog-installed';
  meta.append(el('span', null, e.credit.version + ' · ' + catalogLicence(e.credit)),
    el('span', null, 'Risk ' + e.risk.tier), inst,
    el('span', null, catalogWorksOn(e)));
  const acts = el('div', 'cat-card-acts');
  const wf = el('button', 'ghost small', 'View workflow'); wf.type = 'button'; wf.dataset.view = 'workflow';
  wf.setAttribute('aria-label', 'View workflow of ' + e.name); wf.onclick = () => catalogPopOpen(e.id, 'workflow', true);
  const gr = el('button', 'ghost small', 'View graph'); gr.type = 'button'; gr.dataset.view = 'graph';
  gr.setAttribute('aria-label', 'View graph of ' + e.name);
  acts.append(wf, gr);
  const box = el('div', 'entry-install'); box.dataset.part = 'catalog-install';
  if (!e.installed) {
    const ins = el('button', 'small', 'Install'); ins.type = 'button'; ins.dataset.part = 'catalog-install-button';
    ins.setAttribute('aria-label', 'Install ' + e.name + ((e.size || {}).words ? ', ' + e.size.words : ''));
    // Starts its install (or Try again's), then follows it on the card.
    const go = async () => {
      ins.disabled = true;
      const j = await entryInstallStart(e.id);
      if (j.error) { ins.disabled = false; entryInstallShow(box, {state: 'failed', error: j.error}, e.name, go); return; }
      catalogFollow(c, e, ins, box, go, j);
    };
    ins.onclick = go;
    acts.append(ins);
    if (e.install) catalogFollow(c, e, ins, box, go, e.install);
  }
  if (e.has_graph) gr.onclick = () => catalogPopOpen(e.id, 'graph', true);
  else {
    gr.disabled = true;
    const why = el('span', 'dim', 'Its graph is not drawn yet'); why.id = 'cat-nograph-' + e.id; why.dataset.part = 'catalog-no-graph';
    gr.setAttribute('aria-describedby', why.id); acts.append(why);
  }
  c.append(meta, acts, box);
  return c;
}

// Shows job j of entry e on its card c (Install hidden while it is queued or installing), and
// follows it there until it ends: installed, the card is drawn again as installed; failed, its error
// with Try again (go). Stops once the card is no longer on the page.
function catalogFollow(c, e, ins, box, go, j){
  const show = job => {
    if (job && job.state === 'installed') {
      e.installed = true; e.install = null; e.size = e.size || {};
      if (c.isConnected) c.replaceWith(catalogCard(e));
      return false;
    }
    ins.hidden = entryInstallGoing(job); ins.disabled = entryInstallGoing(job);
    entryInstallShow(box, job, e.name, go);
    return entryInstallGoing(job);
  };
  // Drawn now (the card may not be on the page yet); then followed while it is.
  if (show(j)) entryInstallsOn(jobs => c.isConnected ? show(jobs[e.id]) : false);
}

// Shows shelf id on the Catalog page drawn: its tab chosen, the other shelves hidden. focus: the
// tab takes focus.
function catalogSelect(id, focus){
  const page = document.querySelector('#thread [data-part=catalog]');
  if (!page) return;
  const tabs = [...page.querySelectorAll('[data-part=catalog-tabs] [role=tab]')];
  if (!tabs.some(b => b.dataset.tab === id)) return;
  catalogTab = id;
  for (const b of tabs) {
    const on = b.dataset.tab === id;
    b.setAttribute('aria-selected', String(on)); b.tabIndex = on ? 0 : -1;
    if (on && focus) b.focus();
  }
  for (const s of page.querySelectorAll('[data-part=catalog-shelf]')) s.hidden = s.dataset.shelf !== id;
}

// The Catalog page (#catalog): its shelves as tabs (the Agents page's tab list, .tabs.wf-tabs;
// the arrow keys, Home and End move between them), each tab a short name with its count and the
// shelf's title on hover; one shelf shown at a time with its blurb and its cards, under its
// groups' names on a shelf that has groups. At #catalog/<id> and #catalog/<id>/graph the same
// page with that entry's pop-up open over it (catalogPopOpen).
async function renderCatalog(entryId, tab){
  const mine = renderSeq;
  if (catalogPop) catalogPop.dismiss(false);
  $('#title').textContent = 'Catalog';
  const page = el('div', 'cat-page'); page.dataset.part = 'catalog';
  page.append(el('h2', null, 'Catalog'),
    el('p', 'cat-lead', 'Popular open-source projects, each run unmodified with the same controls: its own sandbox, '
      + 'your connections and limits, Haskap’s command check, checks on what it made, and your approval.'));
  $('#thread').append(page);
  let data;
  try { data = await catalogLoad(); } catch (e) { if (e.message !== 'locked') page.append(el('div', 'problem', 'Could not load the catalog: ' + e.message)); return; }
  if (mine !== renderSeq) return;
  const byId = Object.fromEntries((data.entries || []).map(e => [e.id, e]));
  const full = (data.shelves || []).filter(s => s.count);
  const tabs = el('div', 'tabs wf-tabs cat-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Shelves');
  tabs.dataset.part = 'catalog-tabs';
  if (full.length) page.append(tabs);
  for (const s of full) {
    const b = el('button', null, (s.short || s.title) + ' '); b.type = 'button'; b.setAttribute('role', 'tab');
    b.id = 'cat-tab-' + s.id; b.dataset.tab = s.id; b.title = s.title; b.setAttribute('aria-controls', 'cat-shelf-' + s.id);
    b.append(el('span', 'tab-count', '(' + s.count + ')'));
    b.onclick = () => catalogSelect(s.id, false);
    tabs.append(b);
    const sec = el('section', 'cat-shelf'); sec.id = 'cat-shelf-' + s.id; sec.dataset.shelf = s.id; sec.dataset.part = 'catalog-shelf';
    sec.setAttribute('role', 'tabpanel'); sec.setAttribute('aria-labelledby', b.id);
    sec.append(el('p', 'cat-blurb', s.blurb));
    for (const g of s.groups || []) {
      const ids = g.entries.filter(id => byId[id]);
      if (!ids.length) continue;
      if (g.title) { const gh = el('h4', 'cat-group', g.title); gh.dataset.group = g.id; sec.append(gh); }
      const grid = el('div', 'cat-grid'); if (g.id) grid.dataset.group = g.id;
      for (const id of ids) grid.append(catalogCard(byId[id]));
      sec.append(grid);
    }
    page.append(sec);
  }
  tabs.addEventListener('keydown', ev => {
    const all = [...tabs.querySelectorAll('[role=tab]')], at = all.indexOf(document.activeElement);
    if (at < 0) return;
    const to = {ArrowRight: (at + 1) % all.length, ArrowLeft: (at - 1 + all.length) % all.length,
      Home: 0, End: all.length - 1}[ev.key];
    if (to == null) return;
    ev.preventDefault(); catalogSelect(all[to].dataset.tab, true);
  });
  for (const u of data.unreadable || []) page.append(el('div', 'problem', 'The entry ' + u.id + ' could not be read: ' + u.why));
  const asked = catalogShelf; catalogShelf = '';
  const start = [asked, catalogTab].find(id => full.some(s => s.id === id)) || (full[0] || {}).id;
  if (start) catalogSelect(start, !!asked);
  if (entryId) catalogPopOpen(entryId, tab === 'graph' ? 'graph' : 'workflow', false);
}

// The pop-up of entry id over the Catalog page: kind 'graph' (View graph, #catalog/<id>/graph) or
// 'workflow' (View workflow, #catalog/<id>). Its name, its credit line (pinned version, licence,
// run unmodified, its repository) and Close, then what it shows; the entry's shelf is the one
// shown behind it. pushed: opened from its card (its address is pushed, so Back closes it); else
// opened from its address. Escape, Close or a click outside close it, and focus goes back to the
// card's button. An entry the catalog does not list (or, for its graph, has none drawn) leaves
// the Catalog's address.
function catalogPopOpen(id, kind, pushed){
  if (catalogPop) catalogPop.dismiss(false);
  const e = ((catalogData || {}).entries || []).find(x => x.id === id);
  if (!e || (kind === 'graph' && !e.has_graph)) {
    if (!pushed) history.replaceState(null, '', '#catalog');
    view = {kind: 'catalog', id: '', tab: '', task: ''};
    return;
  }
  const want = '#catalog/' + id + (kind === 'graph' ? '/graph' : '');
  if (pushed) { history.pushState(null, '', want); view = {kind: 'catalog', id, tab: kind === 'graph' ? 'graph' : '', task: ''}; }
  if (e.shelf) catalogSelect(e.shelf, false);
  const s = sheet(e.name, 'cat-pop' + (kind === 'graph' ? ' cat-pop-wide' : ''));
  const sh = s.wrap.querySelector('.sheet'); sh.dataset.entry = id;
  sh.dataset.part = kind === 'graph' ? 'entry-graph-sheet' : 'entry-workflow-sheet';
  const title = sh.querySelector('h3'), head = el('div', 'cat-pop-head');
  title.replaceWith(head);
  const close = el('button', 'ghost small', 'Close'); close.type = 'button'; close.dataset.part = 'catalog-pop-close';
  head.append(title, close);
  const credit = el('p', 'cat-pop-credit'); credit.dataset.part = 'entry-credit-line';
  const repo = el('a', null, e.credit.repo); repo.href = e.credit.repo; repo.target = '_blank'; repo.rel = 'noopener noreferrer';
  credit.append(e.credit.version + ' · ' + catalogLicence(e.credit) + ' · run unmodified · ', repo);
  head.after(credit);
  let handle = null, gone = false;
  if (kind === 'graph') {
    const pick = el('div'), box = el('div', 'cat-pop-graph'); box.dataset.part = 'entry-graph-box';
    s.body.append(pick, box);
    catalogGraphMount(box, id, pick).then(r => { if (r && gone) r.destroy(); else if (r) handle = r; });
  } else catalogWorkflow(s.body, id, () => gone);
  // Removes the pop-up (its address already left); unless back is false, focus goes back to the
  // card's button.
  const dismiss = back => {
    if (gone) return; gone = true; catalogPop = null;
    if (handle) handle.destroy();
    s.close();
    const b = document.querySelector('[data-part=catalog-card][data-entry="' + id + '"] [data-view=' + kind + ']');
    if (b && back !== false) b.focus();
  };
  // Closes it as a person does: its address goes back to the Catalog's.
  const shut = () => {
    if (gone) return;
    if (pushed && location.hash === want) { history.back(); return; }
    history.replaceState(null, '', '#catalog'); view = {kind: 'catalog', id: '', tab: '', task: ''};
    dismiss();
  };
  close.onclick = shut;
  s.wrap.onclick = ev => { if (ev.target === s.wrap) shut(); };
  // Escape the graph did not take (its details, its full screen) closes the pop-up; sheet()'s own
  // handler on the backdrop is not reached.
  sh.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || ev.defaultPrevented) return;
    ev.preventDefault(); ev.stopPropagation(); shut();
  });
  setTimeout(() => { if (!gone) close.focus(); }, 0);
  catalogPop = {id, kind, dismiss};
}

// Draws the graph of entry id in box (GET /api/catalog/<id>/graph) with page/graph.js, filling
// box, fitted, as a preview that is never polled or remembered; a choice of entry point is put in
// pick when it has more than one, and choosing one draws its graph afresh. Returns: a handle
// {destroy()} of whichever graph is drawn, or null when it could not be read (said in box).
async function catalogGraphMount(box, id, pick){
  const read = point => api('/api/catalog/' + encodeURIComponent(id) + '/graph' + (point ? '?entry_point=' + encodeURIComponent(point) : ''));
  let g;
  try { g = await read(''); }
  catch (err) { if (err.message !== 'locked') box.append(el('div', 'problem', 'Could not load its graph: ' + err.message)); return null; }
  if (g.error) { box.append(el('div', 'problem', g.error)); return null; }
  box.textContent = '';
  // Fitted (fit): Fit's view once the pop-up has its size, and again whenever that changes.
  const opts = {key: 'catalog-graph-' + id, preview: true, remember: false, poll: false, fill: true, fit: true};
  const draw = data => window.HaskapGraph.mountGraph(box, data, opts);
  let now = draw(g);
  if ((g.entry_points || []).length > 1) {
    const lab = el('label', 'cat-graph-point'); lab.append(el('span', 'dim', 'What it does'));
    const sel = el('select'); sel.dataset.part = 'catalog-graph-point';
    for (const p of g.entry_points) { const o = el('option', null, p.summary || p.id); o.value = p.id; sel.append(o); }
    sel.value = g.entry_point;
    sel.onchange = async () => {
      const next = await read(sel.value).catch(() => null);
      if (!next || next.error || !document.contains(box)) return;
      // Another entry point's graph is laid out afresh (an update would keep each card that both
      // graphs have where the last one put it, as a live run's graph does).
      now.destroy(); now = draw(next);
    };
    lab.append(sel); pick.append(lab);
  }
  return {destroy: () => now.destroy()};
}

// A row of facts (dt/dd) in list dl.
function catalogFact(dl, name, value){ dl.append(el('dt', null, name)); const dd = el('dd'); dd.append(value); dl.append(dd); }

// View workflow's pop-up body (into body): entry id's own details, read from GET
// /api/catalog/<id>: what it does, what it is for, its project, pinned version, licence (with its
// area and what the licence allows), who
// made it, its risk tier and whether it is installed here; each entry point, what it takes and
// makes; and where it works per connection (with where it can search the web, for an entry that
// searches). gone(): whether the pop-up was closed meanwhile.
async function catalogWorkflow(body, id, gone){
  const page = el('div', 'cat-entry'); page.dataset.part = 'catalog-entry'; page.dataset.entry = id;
  body.append(page);
  let e;
  try { e = await api('/api/catalog/' + encodeURIComponent(id)); }
  catch (err) { if (err.message !== 'locked') page.append(el('div', 'problem', 'Could not load this entry: ' + err.message)); return; }
  if (gone()) return;
  if (e.error) { page.append(el('div', 'problem', e.error)); return; }
  page.append(el('p', null, e.summary));
  const dl = el('dl', 'cat-facts'); dl.dataset.part = 'catalog-credit';
  const repo = el('a', null, e.credit.repo); repo.href = e.credit.repo; repo.target = '_blank'; repo.rel = 'noopener noreferrer';
  catalogFact(dl, 'What it is for', e.outcome);
  catalogFact(dl, 'Project', repo);
  catalogFact(dl, 'Pinned version', e.credit.version + (e.credit.commit ? ' (commit ' + e.credit.commit.slice(0, 12) + ')' : ''));
  // Its licence with its area, and in one sentence what the licence allows.
  const lic = el('span', null, catalogLicence(e.credit)); lic.dataset.part = 'catalog-licence';
  if (e.credit.allows) lic.append(el('br'), el('span', 'dim', e.credit.allows));
  catalogFact(dl, 'Licence', lic);
  if (e.credit.authors) catalogFact(dl, 'Made by', e.credit.authors);
  catalogFact(dl, 'Risk tier', e.risk.tier + ': ' + e.risk.words);
  const inst = el('span', null, e.installed ? 'Installed, exactly as pinned.'
    : 'Not installed (' + ((e.size || {}).words || 'size not known') + '). Install it with Install on its card, or with ');
  if (!e.installed) inst.append(el('code', null, './setup.sh install entry:' + e.id), '.');
  catalogFact(dl, 'On this computer', inst);
  page.append(dl);
  // What it does: each entry point, what it takes and makes.
  const eps = el('section'); eps.dataset.part = 'catalog-does'; eps.append(el('h4', null, 'What it does'));
  const words = xs => xs.map(x => x.kind_name + (x.required ? '' : ' (optional)')).join(', ') || 'nothing';
  for (const p of e.entry_points || [])
    eps.append(el('p', null, p.summary || p.id), el('p', 'dim', 'Takes: ' + words(p.inputs) + '. Makes: ' + words(p.outputs) + '.'));
  page.append(eps);
  // Where it works, per connection.
  const sup = el('section'); sup.dataset.part = 'catalog-support'; sup.append(el('h4', null, 'Where it works'));
  if (e.needs_model === false) sup.append(el('p', null, 'It calls no model, so it needs no connection.'));
  else {
    const t = el('table', 'cat-support'), head = el('tr');
    // An entry that searches the web also says where it can search, and how.
    const searches = (e.support || []).some(s => s.search);
    for (const h of ['Connection', 'Works here', ...(searches ? ['Web search'] : []), 'How']) head.append(el('th', h === 'How' ? 'cat-how' : null, h));
    t.append(head);
    for (const s of e.support || []) {
      const tr = el('tr'); tr.dataset.connection = s.id;
      tr.append(el('td', null, s.name), el('td', null, s.works ? 'Yes' : sentence(s.why)));
      if (searches) { const td = el('td', null, s.search ? (s.search.works ? 'Yes' : 'No') : ''); td.dataset.part = 'catalog-support-search';
        if (s.search) td.title = sentence(s.search.how); if (s.search && s.works) td.append(el('span', 'dim', ' — ' + sentence(s.search.how))); tr.append(td); }
      tr.append(el('td', 'cat-how', s.works ? s.how : ''));
      t.append(tr);
    }
    sup.append(t);
  }
  page.append(sup);
}

// The popstate handler's question (index.html): moving between the Catalog page and one of its
// pop-ups (Back or Forward) opens or closes the pop-up over the page already drawn. Returns:
// true when it did so (nothing else to draw); false otherwise, with any open pop-up removed.
function catalogKeep(was, now){
  if (was.kind === 'catalog' && now.kind === 'catalog' && document.querySelector('#thread [data-part=catalog]')) {
    const kind = now.tab === 'graph' ? 'graph' : 'workflow';
    if (now.id) { if (!catalogPop || catalogPop.id !== now.id || catalogPop.kind !== kind) catalogPopOpen(now.id, kind, false); }
    else if (catalogPop) catalogPop.dismiss();
    return true;
  }
  if (catalogPop) catalogPop.dismiss(false);
  return false;
}
