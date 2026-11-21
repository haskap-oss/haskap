// harness/ui/page/workspace_panel.js
// Purpose: Haskap's workspace in a conversation (harness.haskap_agents.workspace): a Workspace
//   button at the top of the conversation once Haskap has one ("Workspace · 14 files"), which
//   opens a panel beside the chat (a full-screen sheet at phone width, as the run's panels are)
//   listing its files, newest first, each with its name, kind, size and age, and Open (in the
//   page's own viewers: page/results.js resultViewer), Download and Delete; and Haskap's work
//   there as quiet one-line notes among the messages ("Extracted budget.zip · 14 files").
// Used by: page/new_planner.js (npMessage: wsNote; renderAgentConversation's draw: wsDraw),
//   page/conversation_run.js (a run's panel closes this one: wsClose); reads GET
//   /api/agents/c/<id>/workspace and its file, and POSTs its delete (harness.ui.workspace_routes).

const WS_CSS = `
.ws-bar{display:flex;justify-content:flex-end;gap:8px;margin:0}
.ws-bar button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent-ring);color:var(--ink)}
.ws-note{margin:0 0 0 40px;color:var(--dim);font-size:13px;line-height:1.45;overflow-wrap:anywhere}
.ws-note[data-ok=false]{color:var(--st-failed)}
.ws-head{display:flex;align-items:center;gap:8px;padding:10px var(--cr-pad,14px);border-bottom:1px solid var(--line-soft)}
.ws-head h2{margin:0;font-size:15px;flex:1;min-width:0}
.ws-facts{margin:0;color:var(--dim);font-size:13px}
.ws-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.ws-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center;padding:8px 10px;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));background:var(--raised)}
.ws-row[data-open=true]{border-color:var(--accent-ring)}
.ws-name{font-size:14px;overflow-wrap:anywhere;min-width:0}
.ws-meta{grid-column:1;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.ws-acts{grid-column:2;grid-row:1 / span 2;display:flex;flex-wrap:wrap;gap:4px;justify-content:flex-end}
.ws-acts button{min-height:30px}
.ws-view{grid-column:1 / -1;min-width:0}
.ws-view .res-card{border:0;padding:0;background:none}
.ws-empty{color:var(--dim);font-size:13px;margin:0}
@media (max-width:560px){.ws-note{margin-left:0}.ws-row{grid-template-columns:minmax(0,1fr)}.ws-acts{grid-column:1;grid-row:auto;justify-content:flex-start}}
`;
(() => { const s = document.createElement('style'); s.id = 'workspace-panel-css'; s.textContent = WS_CSS; document.head.append(s); })();

// The open panel: {cid, side, body, facts, list, opened (the path open in a viewer), bar}.
let wsOpenPanel = null;

const wsBytes = n => (typeof libraryBytes === 'function' ? libraryBytes(n) : (n || 0) + ' B');
// How long ago epoch seconds s was, in words.
function wsAge(s){
  const d = Math.max(0, Date.now() / 1000 - Number(s || 0));
  if (d < 60) return 'just now';
  if (d < 3600) { const m = Math.floor(d / 60); return m + (m === 1 ? ' minute ago' : ' minutes ago'); }
  if (d < 86400) { const h = Math.floor(d / 3600); return h + (h === 1 ? ' hour ago' : ' hours ago'); }
  const n = Math.floor(d / 86400); return n + (n === 1 ? ' day ago' : ' days ago');
}

// One of Haskap's notes about its workspace, as a quiet line among the messages (m: the system
// message with m.workspace).
function wsNote(m){
  const p = el('p', 'ws-note', m.text || ''); p.dataset.part = 'ws-note';
  if (m.workspace && m.workspace.ok === false) p.dataset.ok = 'false';
  return p;
}

// The Workspace button of conversation cid (view v), put at the top of box (the conversation's
// body), and the panel brought up to date when it is open. Nothing while Haskap has no workspace.
function wsDraw(cid, v, box){
  const w = v.workspace || {};
  if (wsOpenPanel && wsOpenPanel.cid !== cid) wsClose();
  if (!w.exists && !(wsOpenPanel && wsOpenPanel.cid === cid)) return;
  const bar = el('div', 'ws-bar'); bar.dataset.part = 'ws-bar';
  const b = el('button', 'ghost small', 'Workspace' + (w.files ? ' · ' + w.files + (w.files === 1 ? ' file' : ' files') : ''));
  b.type = 'button'; b.dataset.part = 'ws-open'; b.title = 'Haskap’s own files for this conversation';
  b.setAttribute('aria-pressed', String(!!(wsOpenPanel && wsOpenPanel.cid === cid)));
  b.onclick = () => (wsOpenPanel && wsOpenPanel.cid === cid) ? wsClose() : wsOpen(cid);
  bar.append(b);
  box.prepend(bar);
  if (wsOpenPanel && wsOpenPanel.cid === cid) { wsOpenPanel.bar = b; wsList(); }
}

// Opens the panel of conversation cid's workspace beside the chat (a run's panel closes).
function wsOpen(cid){
  if (typeof crConvs !== 'undefined') { const c = crConvs.get(cid); if (c && c.live && c.live.panel) c.live.close(); }
  wsClose(true);
  const side = el('aside', 'cr-side'); side.dataset.part = 'ws-side'; side.setAttribute('aria-label', 'Haskap’s workspace');
  const head = el('div', 'ws-head'), h = el('h2', null, 'Haskap’s workspace'); h.id = 'ws-title';
  const x = el('button', 'ghost small', 'Close'); x.type = 'button'; x.dataset.part = 'ws-close'; x.onclick = () => wsClose();
  head.append(h, x);
  const body = el('div', 'cr-side-body'); body.setAttribute('aria-labelledby', 'ws-title');
  const facts = el('p', 'ws-facts'); facts.dataset.part = 'ws-facts'; facts.setAttribute('role', 'status');
  const list = el('ul', 'ws-list'); list.dataset.part = 'ws-files'; list.setAttribute('aria-label', 'Files');
  body.append(facts, list);
  side.append(head, body);
  side.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); wsClose(); } });
  const main = document.querySelector('.main'); if (main) { main.append(side); main.classList.add('cr-open'); }
  wsOpenPanel = {cid, side, body, facts, list, opened: '', bar: document.querySelector('[data-part=ws-open]')};
  if (wsOpenPanel.bar) wsOpenPanel.bar.setAttribute('aria-pressed', 'true');
  x.focus({preventScroll: true});
  wsList();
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

// The address of workspace file path of conversation cid (download: to save it).
function wsSrc(cid, path, download){
  return '/api/agents/c/' + encodeURIComponent(cid) + '/workspace/file?path=' + encodeURIComponent(path) + (download ? '&download=1' : '');
}

// Reads the workspace again and draws its files.
async function wsList(){
  const p = wsOpenPanel; if (!p) return;
  let v;
  try { v = await api('/api/agents/c/' + encodeURIComponent(p.cid) + '/workspace'); }
  catch (e) { if (e.message !== 'locked') p.facts.textContent = 'Could not read the workspace: ' + e.message; return; }
  if (p !== wsOpenPanel) return;
  if (v.error) { p.facts.textContent = v.error; return; }
  const sig = JSON.stringify([v.files.map(f => [f.path, f.size, f.modified]), v.in_trash]);
  if (p.sig === sig) return;
  p.sig = sig;
  p.facts.textContent = v.count ? v.count + (v.count === 1 ? ' file' : ' files') + ' · ' + wsBytes(v.bytes)
    + (v.in_trash ? ' · in Trash with this conversation' : '') : 'Nothing here yet. Haskap keeps its own files here: what it extracts, notes and results.';
  p.list.textContent = '';
  for (const f of v.files) p.list.append(wsRow(p, f, v.in_trash));
  if (v.more) p.list.append(el('li', 'ws-empty', v.more + ' more not listed.'));
}

// One file's row: its name, kind, size and age, with Open, Download and Delete.
function wsRow(p, f, inTrash){
  const li = el('li', 'ws-row'); li.dataset.part = 'ws-file'; li.dataset.path = f.path;
  li.append(el('span', 'ws-name', f.path));
  const meta = el('span', 'ws-meta', [f.kind ? f.kind[0].toUpperCase() + f.kind.slice(1) : (f.type || 'File'), wsBytes(f.size), wsAge(f.modified)].join(' · ')
    + (f.about ? ' · ' + f.about : f.origin ? ' · ' + f.origin : ''));
  meta.title = new Date(Number(f.modified || 0) * 1000).toLocaleString();
  const acts = el('span', 'ws-acts');
  const open = el('button', 'ghost small', 'Open'); open.type = 'button'; open.dataset.part = 'ws-file-open';
  open.setAttribute('aria-expanded', 'false');
  const dl = el('button', 'ghost small', 'Download'); dl.type = 'button'; dl.dataset.part = 'ws-file-download';
  const del = el('button', 'ghost small danger', 'Delete'); del.type = 'button'; del.dataset.part = 'ws-file-delete';
  del.disabled = !!inTrash; if (inTrash) del.title = 'Restore the conversation from Trash to change its workspace.';
  acts.append(open, dl, del);
  li.append(acts, meta);
  const x = {name: f.path, file: f.name, viewer: f.viewer, src: wsSrc(p.cid, f.path), present: true, inside: true, intact: true};
  const show = () => {
    const box = el('div', 'ws-view'); box.dataset.part = 'ws-viewer';
    const body = el('div', 'res-body'); box.append(body); li.append(box); li.dataset.open = 'true'; open.textContent = 'Close';
    open.setAttribute('aria-expanded', 'true');
    resultViewer(null, x, body).catch(e => { if (e.message !== 'locked') body.append(el('p', 'res-problem', String(e.message || e))); });
  };
  open.onclick = () => {
    const was = li.querySelector('.ws-view');
    if (was) { was.remove(); li.dataset.open = 'false'; open.textContent = 'Open'; open.setAttribute('aria-expanded', 'false'); p.opened = ''; return; }
    p.opened = f.path; show();
  };
  if (p.opened === f.path) show();
  dl.onclick = async () => {
    try {
      const r = await apiRaw(wsSrc(p.cid, f.path, true));
      if (!r.ok) { let why = 'It could not be downloaded.'; try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ } throw new Error(why); }
      const url = URL.createObjectURL(await r.blob());
      const a = el('a'); a.href = url; a.download = f.name || 'file'; document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e) { if (e.message !== 'locked') p.facts.textContent = e.message; }
  };
  del.onclick = async () => {
    if (!confirm('Delete ' + f.path + ' from Haskap’s workspace? This cannot be undone.')) return;
    del.disabled = true;
    const r = await post('/api/agents/c/' + encodeURIComponent(p.cid) + '/workspace/delete', {path: f.path}).catch(e => reachError(e));
    if (!r || r.error) { del.disabled = false; p.facts.textContent = 'Not deleted: ' + ((r && r.error) || 'try again.'); return; }
    if (typeof announce === 'function') announce('Deleted ' + f.path + '.');
    p.sig = ''; if (p.opened === f.path) p.opened = '';
    wsList();
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  return li;
}
