// harness/ui/page/workspace_panel.js
// Purpose: Haskap's workspace in a conversation (harness.haskap_agents.workspace) and what it and
//   its guests did there (harness.haskap_agents.activity): a Workspace button in the page's top bar
//   (#hdrright) for as long as a conversation with Haskap is open, the empty one too ("Workspace",
//   "working" while a turn runs, "14 files" once it has files, tinted briefly when there are more;
//   at phone width an icon with the count), which opens a panel beside the chat (a full-screen sheet at phone width, as the
//   run's panels are) with four tabs: Activity (every call, reads and lookups included, by Haskap
//   and its guests, turn by turn, each step opening as in the chat's Timeline), Files (its files
//   by folder, newest first, each marked New, Changed or Deleted by what Haskap did, with its kind,
//   size and age, and Open in the page's own viewers: page/results.js resultViewer, Download and
//   Delete), Changes (the diff of each write, edit and delete, newest first) and Terminal (every
//   command with its output, refusals included); and Haskap's work there as quiet one-line notes
//   among the messages ("Extracted budget.zip · 14 files") where a turn has no Timeline.
// Used by: index.html (render: wsHeader; each page's end: wsClose); page/new_planner.js (npMessage: wsNote; renderAgentConversation's draw: wsDraw; the
//   Timeline's chips and terminals: wsOpen with a tab), page/conversation_run.js (a run's panel
//   closes this one: wsClose); reads GET /api/agents/c/<id>/workspace and its file, and POSTs its
//   delete (harness.ui.workspace_routes); the steps are drawn by page/new_planner.js (npTlStep,
//   npTerm, npTlDiff).

const WS_CSS = `
.hdr .ws-open{display:inline-flex;align-items:center;gap:7px;white-space:nowrap;min-height:32px}
.hdr .ws-open[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent-ring);color:var(--ink)}
.ws-open .ws-icon{width:15px;height:15px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linejoin:round}
.ws-open .ws-live{display:inline-flex;align-items:center;gap:5px;color:var(--link)}
.ws-open .ws-live .ui-twin-mini{width:14px;height:14px}.ws-open .ws-live .ui-twin-mini .ui-arc-a{width:14px;height:14px}.ws-open .ws-live .ui-twin-mini .ui-arc-b{width:9px;height:9px}
.ws-open .ws-count{padding:0 8px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));background:var(--panel);color:var(--dim);font-size:12px;line-height:18px;transition:background .5s ease,color .5s ease,border-color .5s ease}
.ws-open .ws-count[data-up]{background:color-mix(in srgb,var(--berry) 28%,var(--panel));border-color:color-mix(in srgb,var(--berry) 45%,var(--line));color:var(--ink);transition:none}
.ws-open [hidden]{display:none}
/* The bar is a row of its own above the conversation there (title_gutter.js lets a page without it
   run to the top), so the button covers nothing of what scrolls; beside an open panel, not under it. */
@media (min-width:861px){.main.gutter-title:has(> .hdr .ws-open) > .hdr{position:relative}}
.ws-note{margin-block:0;margin-inline:40px 0;color:var(--dim);font-size:13px;line-height:1.45;overflow-wrap:anywhere}
.ws-note[data-ok=false]{color:var(--st-failed)}
.ws-head{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:10px var(--cr-pad,14px);border-bottom:1px solid var(--line-soft)}
.ws-head h2{margin:0;font-size:15px;flex:1;min-width:0}
.ws-head .er-tabs{width:100%}
.ws-head .er-tab{padding:0 10px;min-height:32px}
.ws-facts{margin:0;color:var(--dim);font-size:13px}
.ws-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.ws-folder{font-size:12.5px;color:var(--dim);margin:6px 0 0;font-family:var(--mono);overflow-wrap:anywhere}
.ws-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center;padding:8px 10px;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));background:var(--raised)}
.ws-row[data-open=true]{border-color:var(--accent-ring)}
.ws-name{font-size:14px;overflow-wrap:anywhere;min-width:0}
.ws-mark{display:inline-flex;align-items:center;margin-inline-start:6px;padding:0 7px;border-radius:min(999px,var(--r-cap));border:1px solid var(--line);font-size:11.5px;line-height:18px;background:var(--panel);color:var(--dim);vertical-align:1px}
.ws-mark[data-tone=new]{color:var(--st-completed);border-color:color-mix(in srgb,var(--st-completed) 45%,var(--line))}
.ws-mark[data-tone=changed]{color:var(--link);border-color:var(--accent-ring)}
.ws-mark[data-tone=deleted]{color:var(--st-failed)}
.ws-meta{grid-column:1;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.ws-acts{grid-column:2;grid-row:1 / span 2;display:flex;flex-wrap:wrap;gap:4px;justify-content:flex-end}
.ws-acts button{min-height:30px}
.ws-view{grid-column:1 / -1;min-width:0}
.ws-view .res-card{border:0;padding:0;background:none}
.ws-empty{color:var(--dim);font-size:13px;margin:0}
.ws-gone{font-size:12.5px;color:var(--dim);overflow-wrap:anywhere;margin:0}
.ws-turn{font-size:12px;color:var(--faint);margin:6px 0 0;text-transform:uppercase;letter-spacing:.04em}
.ws-sec{display:grid;gap:8px;min-width:0}
.ws-sec .np-rail{margin-inline-start:8px}
.ws-change{display:grid;gap:4px;min-width:0}
.ws-change[data-picked=true] .er-diff-file{border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
.ws-change-when{font-size:12px;color:var(--dim)}
.ws-sec .np-tl-refused p{margin:0}
.ws-sec .np-tl-refused code{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere}
@media (max-width:620px){.hdr .ws-open{min-width:44px;min-height:44px;padding:0 10px;justify-content:center;gap:6px}.ws-open .ws-icon{width:17px;height:17px}
  .ws-open .ws-word,.ws-open .ws-count-word,.ws-open .ws-live-word{display:none}.ws-open .ws-count{padding:0 6px}}
@media (max-width:560px){.ws-note{margin-inline-start:0}.ws-row{grid-template-columns:minmax(0,1fr)}.ws-acts{grid-column:1;grid-row:auto;justify-content:flex-start}}
`;
(() => { const s = document.createElement('style'); s.id = 'workspace-panel-css'; s.textContent = WS_CSS; document.head.append(s); })();

// The open panel: {cid, side, body, tabs, tab, facts, list, opened (the path open in a viewer), bar,
// v (the conversation's last view), pick (the change to show: an action's id)}.
let wsOpenPanel = null;
// The tab the panel opens on, as the person left it.
let wsTab = 'activity';
const WS_TABS = [['activity', T('Activity')], ['files', T('Files')], ['changes', T('Changes')], ['terminal', T('Terminal')]];

const wsBytes = n => (typeof libraryBytes === 'function' ? libraryBytes(n) : (n || 0) + ' B');
// How long ago epoch seconds s was, in words.
function wsAge(s){
  const d = Math.max(0, Date.now() / 1000 - Number(s || 0));
  if (d < 60) return T('just now');
  if (d < 3600) { const m = Math.floor(d / 60); return plural(m, T('{n} minute ago', {n: m}), T('{n} minutes ago', {n: m})); }
  if (d < 86400) { const h = Math.floor(d / 3600); return plural(h, T('{n} hour ago', {n: h}), T('{n} hours ago', {n: h})); }
  const n = Math.floor(d / 86400); return plural(n, T('{n} day ago', {n}), T('{n} days ago', {n}));
}
// The time of day of epoch seconds s ("2:14 PM").
const wsClock = s => new Date(Number(s || 0) * 1000).toLocaleTimeString(viewerLocale(), {hour: 'numeric', minute: '2-digit'});

// One of Haskap's notes about its workspace, as a quiet line among the messages (m: the system
// message with m.workspace).
function wsNote(m){
  const p = el('p', 'ws-note', m.text || ''); p.dataset.part = 'ws-note';
  if (m.workspace && m.workspace.ok === false) p.dataset.ok = 'false';
  return p;
}

// Every step of view v's turns, oldest first.
const wsActions = v => ((v.activity || {}).turns || []).flatMap(t => t.actions || []);

const WS_ICON = '<svg class="ws-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
// How long the count is tinted when it goes up, in milliseconds.
const WS_TINT_MS = 1400;
// The one Workspace button, made once: {b, count, n, word, live, cid (whose it is now), files (shown;
// null while not known), tint}.
let wsButton = null;

// Puts the Workspace button in the top bar for conversation cid ('': it goes, on a page that is not a
// conversation with Haskap). The same element for as long as one is open, so a refresh or another
// conversation never makes it anew; another conversation starts it without a count until its view is read.
function wsHeader(cid){
  const bar = document.getElementById('hdrright');
  if (!cid || !bar) { if (wsButton) { wsButton.b.remove(); wsButton.cid = ''; } return; }
  if (!wsButton) {
    const b = el('button', 'ghost small ws-open'); b.type = 'button'; b.dataset.part = 'ws-open'; b.title = T('Haskap’s own files for this conversation, and what it did');
    b.innerHTML = WS_ICON;
    const live = el('span', 'ws-live'); live.dataset.part = 'ws-working'; live.append(uiWorkingArcs(), el('span', 'ws-live-word', T('working')));
    const count = el('span', 'ws-count'), n = el('span'), word = el('span', 'ws-count-word'); count.dataset.part = 'ws-count'; count.hidden = true; count.append(n, word);
    b.append(el('span', 'ws-word', T('Workspace')), count);
    b.onclick = () => { const c = wsButton.cid; return (wsOpenPanel && wsOpenPanel.cid === c) ? wsClose() : wsOpen(c); };
    wsButton = {b, live, count, n, word, cid: '', files: null, tint: 0};
  }
  const w = wsButton;
  if (w.cid !== cid) {
    w.cid = cid; w.files = null; clearTimeout(w.tint); delete w.count.dataset.up;
    const v = (typeof agentViews !== 'undefined' && agentViews.get(cid)) || {};
    wsSay(v);
  }
  // Before More, at the bar's end.
  if (w.b.parentNode !== bar) bar.prepend(w.b);
  w.b.setAttribute('aria-pressed', String(!!(wsOpenPanel && wsOpenPanel.cid === cid)));
}

// Changes the button's words in place to what view v says: the count of files (tinted briefly when it
// went up while the conversation was open) and, while a turn runs, "working".
function wsSay(v){
  const w = wsButton, files = Number((v.workspace || {}).files || 0), working = !!v.speaking;
  if (w.files !== files) {
    const up = w.files != null && files > w.files;
    if (v.workspace || w.files == null) {
      w.n.textContent = String(files); w.word.textContent = ' ' + plural(files, T('file'), T('files')); w.count.hidden = !files;
      w.files = v.workspace ? files : null;
      if (up) { clearTimeout(w.tint); w.count.dataset.up = 'true'; w.tint = setTimeout(() => { delete w.count.dataset.up; }, WS_TINT_MS); }
    }
  }
  if (working !== !!w.live.parentNode) {
    if (working) w.b.insertBefore(w.live, w.count); else w.live.remove();
  }
  const name = [T('Workspace'), working ? T('working') : '', w.files ? plural(w.files, T('{n} file', {n: w.files}), T('{n} files', {n: w.files})) : ''].filter(Boolean).join(', ');
  if (w.b.getAttribute('aria-label') !== name) w.b.setAttribute('aria-label', name);
}

// Brings the Workspace button of conversation cid up to its view v, and the panel when it is open.
function wsDraw(cid, v){
  if (wsOpenPanel && wsOpenPanel.cid !== cid) wsClose();
  wsHeader(cid); wsSay(v);
  if (wsOpenPanel && wsOpenPanel.cid === cid) { wsOpenPanel.bar = wsButton.b; wsOpenPanel.v = v; wsShow(); }
}

// Opens the panel of conversation cid's workspace beside the chat (a run's panel closes), on tab
// (activity, files, changes or terminal; the last one chosen by default); pick, an action's id, is
// the change the Changes tab shows first.
function wsOpen(cid, tab, pick){
  if (typeof crConvs !== 'undefined') { const c = crConvs.get(cid); if (c && c.live && c.live.panel) c.live.close(); }
  if (wsOpenPanel && wsOpenPanel.cid === cid) {
    if (tab) { wsTab = tab; wsOpenPanel.tab = tab; } wsOpenPanel.pick = pick || ''; wsOpenPanel.sig = ''; wsTabs(); wsShow(); return;
  }
  wsClose(true);
  if (tab) wsTab = tab;
  const side = el('aside', 'cr-side'); side.dataset.part = 'ws-side'; side.setAttribute('aria-label', T('Haskap’s workspace'));
  const head = el('div', 'ws-head'), h = el('h2', null, T('Haskap’s workspace')); h.id = 'ws-title';
  const x = el('button', 'ghost small', T('Close')); x.type = 'button'; x.dataset.part = 'ws-close'; x.onclick = () => wsClose();
  const tabs = el('div', 'er-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', T('Workspace')); tabs.dataset.part = 'ws-tabs';
  head.append(h, x, tabs);
  const body = el('div', 'cr-side-body'); body.setAttribute('aria-labelledby', 'ws-title'); body.setAttribute('role', 'tabpanel');
  side.append(head, body);
  side.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); wsClose(); } });
  const main = document.querySelector('.main'); if (main) { main.append(side); main.classList.add('cr-open'); }
  wsOpenPanel = {cid, side, body, tabs, tab: wsTab, opened: '', pick: pick || '', bar: document.querySelector('[data-part=ws-open]'),
    v: (typeof agentViews !== 'undefined' && agentViews.get(cid)) || {}};
  if (wsOpenPanel.bar) wsOpenPanel.bar.setAttribute('aria-pressed', 'true');
  x.focus({preventScroll: true});
  wsTabs(); wsShow();
}

// Closes the panel (quiet: without giving focus back to its button, as when another panel or page
// takes its place).
function wsClose(quiet){
  if (!wsOpenPanel) return;
  const p = wsOpenPanel; wsOpenPanel = null;
  p.side.remove();
  const main = document.querySelector('.main'); if (main && !document.querySelector('.cr-side:not([hidden])')) main.classList.remove('cr-open');
  if (p.bar && p.bar.isConnected) { p.bar.setAttribute('aria-pressed', 'false'); if (!quiet) p.bar.focus({preventScroll: true}); }
}

// The panel's tabs, each with how many it holds.
function wsTabs(){
  const p = wsOpenPanel; if (!p) return;
  const acts = wsActions(p.v || {});
  const n = {activity: acts.length, files: p.count != null ? p.count : ((p.v || {}).workspace || {}).files || 0,
    changes: acts.filter(a => a.diff && a.state === 'done').length, terminal: acts.filter(a => a.kind === 'run').length};
  p.tabs.textContent = '';
  for (const [k, words] of WS_TABS) {
    const t = el('button', 'er-tab', words + ' · ' + n[k]); t.type = 'button'; t.setAttribute('role', 'tab'); t.dataset.tab = k; t.dataset.part = 'ws-tab';
    t.setAttribute('aria-selected', String(p.tab === k));
    t.onclick = () => { p.tab = k; wsTab = k; p.sig = ''; p.pick = ''; wsTabs(); wsShow(); };
    p.tabs.append(t);
  }
}

// Draws the open tab (again only when what it shows changed; its scroll kept).
function wsShow(){
  const p = wsOpenPanel; if (!p) return;
  wsTabs();
  if (p.tab === 'files') { if (p.drawn !== 'files') { p.sig = ''; p.drawn = 'files'; p.body.textContent = '';
      p.facts = el('p', 'ws-facts'); p.facts.dataset.part = 'ws-facts'; p.facts.setAttribute('role', 'status');
      p.list = el('ul', 'ws-list'); p.list.dataset.part = 'ws-files'; p.list.setAttribute('aria-label', T('Files'));
      p.body.append(p.facts, p.list); }
    wsList(); return; }
  const acts = wsActions(p.v || {});
  const sig = JSON.stringify([p.tab, p.pick, (p.v.activity || {}).turns]);
  if (p.drawn === p.tab && p.sig === sig) return;
  const top = p.body.scrollTop;
  p.sig = sig; p.drawn = p.tab; p.body.textContent = '';
  const sec = el('section', 'ws-sec'); sec.dataset.part = 'ws-' + p.tab;
  if (p.tab === 'activity') {
    sec.append(el('p', 'ws-facts', acts.length ? T('Everything Haskap and its guests did in this conversation, in order, reads and lookups included.')
      : T('Nothing yet. Each call Haskap or a guest makes is listed here as it runs.')));
    for (const t of (p.v.activity || {}).turns || []) {
      if (!(t.actions || []).length) continue;
      const h = el('p', 'ws-turn', (t.name || 'Haskap') + ' · ' + wsClock(t.t0) + (t.state === 'working' ? ' · ' + T('working now') : '')); h.dataset.part = 'ws-turn';
      const ol = el('ol', 'np-rail'); ol.setAttribute('aria-label', T('{name} at {time}', {name: t.name || 'Haskap', time: wsClock(t.t0)}));
      for (const a of t.actions) ol.append(npTlStep(a, {cid: p.cid, key: p.cid + ':ws:'}));
      sec.append(h, ol);
    }
  } else if (p.tab === 'changes') {
    const ch = acts.filter(a => a.diff && a.state === 'done').reverse();
    sec.append(el('p', 'ws-facts', ch.length ? T('What Haskap wrote, changed and deleted in its workspace, newest first. Your own files and repository are changed only by a run, after you approve.')
      : T('Nothing changed yet.')));
    for (const a of ch) {
      const box = el('div', 'ws-change'); box.dataset.part = 'ws-change'; box.dataset.action = a.id;
      if (p.pick === a.id) box.dataset.picked = 'true';
      // (Its kind's words once done, with no target: page/new_planner.js NP_TL_WORDS.)
      const w = (NP_TL_WORDS[a.kind] || [])[4] || T('Changed');
      box.append(el('span', 'ws-change-when', T('{action} by {name} at {time}', {action: w, name: a.name || 'Haskap', time: wsClock(a.t1 || a.t0)})));
      const d = npTlDiff(p.cid, a); if (d) box.append(d);
      sec.append(box);
    }
  } else {
    const cmds = acts.filter(a => a.kind === 'run').reverse();
    sec.append(el('p', 'ws-facts', cmds.length ? T('Every command Haskap ran here, newest first: confined, no network, writing only the workspace, after the safety check.')
      : T('No command yet.')));
    for (const a of cmds) {
      if (a.state === 'refused') { const r = el('div', 'np-tl-refused'); r.dataset.part = 'ws-refused';
        const w = el('p', null, T('Refused:') + ' '); w.append(el('code', null, a.target || ''));
        r.append(w, el('p', 'dim', a.why || '')); sec.append(r); }
      else { const t = npTerm(p.cid, a); const b = t.querySelector('[data-part=np-term-open]'); if (b) b.remove(); sec.append(t); }
    }
  }
  p.body.append(sec);
  const picked = p.body.querySelector('[data-picked=true]');
  if (picked) requestAnimationFrame(() => picked.scrollIntoView({block: 'start'})); else p.body.scrollTop = top;
}

// The address of workspace file path of conversation cid (download: to save it).
function wsSrc(cid, path, download){
  return '/api/agents/c/' + encodeURIComponent(cid) + '/workspace/file?path=' + encodeURIComponent(path) + (download ? '&download=1' : '');
}

// Each workspace path's mark from what Haskap did (New, Changed, Deleted), and what was deleted:
// {marks: Map(path -> 'new'|'changed'|'deleted'), folders: [[folder/, mark]], gone: [paths]}.
function wsMarks(v){
  const marks = new Map(), folders = [], gone = [];
  for (const a of wsActions(v)) {
    if (a.state !== 'done') continue;
    for (const f of a.files || []) {
      if (f.path.endsWith('/')) { folders.push([f.path, f.change]); if (f.change === 'deleted') gone.push(f.path); continue; }
      if (f.change === 'deleted') { marks.set(f.path, 'deleted'); gone.push(f.path); continue; }
      const was = marks.get(f.path);
      marks.set(f.path, was === 'new' || (!was && f.change === 'new') ? 'new' : f.change === 'new' && was === 'deleted' ? 'new' : 'changed');
    }
  }
  return {marks, folders, gone};
}

// Reads the workspace again and draws its files, by folder.
async function wsList(){
  const p = wsOpenPanel; if (!p || p.tab !== 'files') return;
  let v;
  try { v = await api('/api/agents/c/' + encodeURIComponent(p.cid) + '/workspace'); }
  catch (e) { if (e.message !== 'locked') p.facts.textContent = T('Could not read the workspace: {error}', {error: e.message}); return; }
  if (p !== wsOpenPanel || p.tab !== 'files') return;
  if (v.error) { p.facts.textContent = v.error; return; }
  const m = wsMarks(p.v || {});
  const sig = JSON.stringify([v.files.map(f => [f.path, f.size, f.modified]), v.in_trash, [...m.marks], m.folders]);
  if (p.sig === sig) return;
  p.sig = sig; p.count = v.count; wsTabs();
  p.facts.textContent = v.count ? plural(v.count, T('{n} file', {n: v.count}), T('{n} files', {n: v.count})) + ' · ' + wsBytes(v.bytes)
    + (v.in_trash ? ' · ' + T('in Trash with this conversation') : '') : T('Nothing here yet. Haskap keeps its own files here: what it extracts, notes and results.');
  p.list.textContent = '';
  // Folders together, the folder with the newest file first; files newest first in each.
  const byDir = new Map();
  for (const f of v.files) { const d = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/') + 1) : ''; if (!byDir.has(d)) byDir.set(d, []); byDir.get(d).push(f); }
  const newest = fs => Math.max(...fs.map(f => Number(f.modified || 0)));
  for (const [d, fs] of [...byDir.entries()].sort((a, b) => newest(b[1]) - newest(a[1]))) {
    if (d) { const h = el('li', 'ws-folder', d); h.dataset.part = 'ws-folder'; p.list.append(h); }
    for (const f of fs.sort((a, b) => Number(b.modified || 0) - Number(a.modified || 0))) {
      const folder = m.folders.filter(([x]) => f.path.startsWith(x)).pop();
      p.list.append(wsRow(p, f, v.in_trash, m.marks.get(f.path) || (folder && folder[1] !== 'deleted' ? folder[1] : '')));
    }
  }
  if (v.more) p.list.append(el('li', 'ws-empty', T('{n} more not listed.', {n: v.more})));
  const shown = new Set(v.files.map(f => f.path));
  const gone = [...new Set(m.gone)].filter(x => !shown.has(x));
  if (gone.length) { const g = el('p', 'ws-gone'); g.dataset.part = 'ws-gone'; const k = el('span', 'ws-mark', T('Deleted')); k.dataset.tone = 'deleted'; g.append(k, ' ' + gone.join(', ')); p.list.append(g); }
}

// One file's row: its name with its mark, kind, size and age, with Open, Download and Delete.
function wsRow(p, f, inTrash, mark){
  const li = el('li', 'ws-row'); li.dataset.part = 'ws-file'; li.dataset.path = f.path;
  const name = el('span', 'ws-name', f.path.split('/').pop());
  if (mark) { const k = el('span', 'ws-mark', {new: T('New'), changed: T('Changed'), deleted: T('Deleted')}[mark]); k.dataset.tone = mark; k.dataset.part = 'ws-mark'; name.append(k); }
  li.append(name);
  const meta = el('span', 'ws-meta', [f.kind ? f.kind[0].toUpperCase() + f.kind.slice(1) : (f.type || T('File')), wsBytes(f.size), wsAge(f.modified)].join(' · ')
    + (f.about ? ' · ' + f.about : f.origin ? ' · ' + f.origin : ''));
  meta.title = new Date(Number(f.modified || 0) * 1000).toLocaleString(viewerLocale());
  const acts = el('span', 'ws-acts');
  const open = el('button', 'ghost small', T('Open')); open.type = 'button'; open.dataset.part = 'ws-file-open';
  open.setAttribute('aria-expanded', 'false');
  const dl = el('button', 'ghost small', T('Download')); dl.type = 'button'; dl.dataset.part = 'ws-file-download';
  const del = el('button', 'ghost small danger', T('Delete')); del.type = 'button'; del.dataset.part = 'ws-file-delete';
  del.disabled = !!inTrash; if (inTrash) del.title = T('Restore the conversation from Trash to change its workspace.');
  acts.append(open, dl, del);
  li.append(acts, meta);
  const x = {name: f.path, file: f.name, viewer: f.viewer, src: wsSrc(p.cid, f.path), present: true, inside: true, intact: true};
  const show = () => {
    const box = el('div', 'ws-view'); box.dataset.part = 'ws-viewer';
    const body = el('div', 'res-body'); box.append(body); li.append(box); li.dataset.open = 'true'; open.textContent = T('Close');
    open.setAttribute('aria-expanded', 'true');
    resultViewer(null, x, body).catch(e => { if (e.message !== 'locked') body.append(el('p', 'res-problem', String(e.message || e))); });
  };
  open.onclick = () => {
    const was = li.querySelector('.ws-view');
    if (was) { was.remove(); li.dataset.open = 'false'; open.textContent = T('Open'); open.setAttribute('aria-expanded', 'false'); p.opened = ''; return; }
    p.opened = f.path; show();
  };
  if (p.opened === f.path) show();
  dl.onclick = async () => {
    try {
      const r = await apiRaw(wsSrc(p.cid, f.path, true));
      if (!r.ok) { let why = T('It could not be downloaded.'); try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ } throw new Error(why); }
      const url = URL.createObjectURL(await r.blob());
      const a = el('a'); a.href = url; a.download = f.name || 'file'; document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e) { if (e.message !== 'locked') p.facts.textContent = e.message; }
  };
  del.onclick = async () => {
    if (!confirm(T('Delete {path} from Haskap’s workspace? This cannot be undone.', {path: f.path}))) return;
    del.disabled = true;
    const r = await post('/api/agents/c/' + encodeURIComponent(p.cid) + '/workspace/delete', {path: f.path}).catch(e => reachError(e));
    if (!r || r.error) { del.disabled = false; p.facts.textContent = (r && r.error) ? T('Not deleted: {error}', {error: r.error}) : T('Not deleted: try again.'); return; }
    if (typeof announce === 'function') announce(T('Deleted {path}.', {path: f.path}));
    p.sig = ''; if (p.opened === f.path) p.opened = '';
    wsList();
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  return li;
}
