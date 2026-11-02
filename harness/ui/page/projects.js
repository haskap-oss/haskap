// harness/ui/page/projects.js
// Purpose: The sidebar's Projects, its search, conversation titles and the "Related to" links between
//   a conversation and its clarifications, revisions and resumed runs.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html loadSidebar (projSet,
//   projDecorate, projDrawList), drawSession and runHeader (projRelatedNote, projRunLink),
//   conversationMenu (renameConversation, moveToProject), drawAppearance (projSettingsCard) and the
//   composer (projNewIn, the project a new conversation starts in).
//
// Everything is read from GET /api/conversations (harness.ui.conversation_list): titles, Projects,
// membership and relations, never a conversation's messages. Each change is one POST, and the list is
// read again from the server: the page keeps no copy of its own. A project grants nothing; when its
// "Share context between conversations" is on (page/projctx.js), the Task Planner of one of its
// conversations may be given relevant items of its other conversations. Which list the sidebar shows
// (Projects or Recent) is kept in this browser; a project's collapsed state is kept on the server.

// The last /api/conversations answer: byId (conversation id -> record), projects, settings, problem,
// hidden (the conversations in Trash or deleted permanently, whose runs the sidebar does not list, and
// the runs the Trash journal recorded for them).
let projMeta = {byId: new Map(), projects: [], settings: {auto_group: true}, problem: '', loaded: false,
  hidden: new Set()};
// The sidebar search text.
let projQuery = '';
// The project a new conversation starts in ('' for none), chosen with "New conversation here".
let projNewIn = '';

// Reads GET /api/conversations into projMeta (projSet). A failed read keeps the last one.
async function projLoad(){
  let r = null;
  try { r = await api('/api/conversations'); } catch (e) { /* the sidebar still draws from its own lists */ }
  return projSet(r);
}
// Keeps r, an answer of GET /api/conversations, as projMeta (a missing or failed one keeps the last)
// and updates the open conversation's header. Returns projMeta.
function projSet(r){
  if (r && Array.isArray(r.conversations))
    projMeta = {byId: new Map(r.conversations.map(c => [c.id, c])), projects: r.projects || [],
      settings: r.settings || {}, problem: r.problem || '', loaded: true,
      hidden: new Set([...(r.hidden_sessions || []), ...(r.hidden_runs || [])])};
  projRefreshHeader();
  return projMeta;
}
// Puts the open conversation's title, and its Related to line, on the page once they are known (the
// page can be drawn before the first list arrives) or after they change.
function projRefreshHeader(){
  if (!['session', 'setup'].includes(view.kind) || !view.id) return;
  const t = projTitle(view.id), h = $('#title');
  if (t && h && h.textContent !== t) h.textContent = t;
  const th = $('#thread');
  if (view.kind === 'session' && th && th.firstChild && !th.querySelector('[data-part=related-to]')) {
    const rel = projRelatedNote(view.id); if (rel) th.prepend(rel);
  }
}
// Returns the project record with id pid, or null.
function projById(pid){ return projMeta.projects.find(p => p.id === pid) || null; }
// Returns the title of conversation cid ('' when it is not known).
function projTitle(cid){ const c = projMeta.byId.get(cid); return c ? c.title : ''; }
// Adds what the store says to each sidebar item: its title as the label, its conversation id (cid),
// project_id and project_name, pinned, trashed and its recent activity (ts). Nested runs get their
// conversation's project so a search by project finds them with it.
function projDecorate(items){
  for (const it of items) {
    const c = projMeta.byId.get(it.id);
    it.cid = it.id;
    if (!c) { it.project_id = ''; it.project_name = ''; continue; }
    if (c.title) it.label = c.title;
    it.project_id = c.project_id || ''; it.project_name = (projById(c.project_id) || {}).name || '';
    it.pinned = !!c.pinned; it.trashed = !!c.trashed_at; it.repo = c.repo || '';
    if ((c.last_activity || '') > (it.ts || '')) it.ts = c.last_activity;
    for (const r of it.runs || []) { r.project_id = it.project_id; r.project_name = it.project_name; }
  }
  return items;
}
// Text as the search compares it: lower case, each run of white space one space, trimmed.
const projNorm = text => String(text || '').toLowerCase().replace(/\s+/g, ' ').trim();
// How well text matches the search q (projNorm'd): 0 the same, 1 it starts with q, 2 a word in it
// starts with q, 3 it contains q, 4 it contains each word of q; -1 no match.
function projRank(text, q){
  const t = projNorm(text);
  if (!q || !t) return -1;
  if (t === q) return 0;
  if (t.startsWith(q)) return 1;
  if (t.includes(' ' + q) || new RegExp('[^\\p{L}\\p{N}]' + q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'u').test(t)) return 2;
  if (t.includes(q)) return 3;
  const words = q.split(' ');
  return words.length > 1 && words.every(w => t.includes(w)) ? 4 : -1;
}
// Returns: the items whose text(it) matches q, the best match first; equal matches keep their order.
function projRanked(items, text, q){
  return items.map((it, i) => [projRank(text(it), q), i, it]).filter(x => x[0] >= 0)
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(x => x[2]);
}
// The search result chosen with the arrow keys (its place among the results; -1 for none), and the
// project shown after a project result was chosen (marked for a moment, projReveal).
let projSel = -1, projHit = '';
// The search results as drawn, in order: the projects, then the conversations.
const projResults = () => [...document.querySelectorAll('#list [data-part=search-project], #list a.conv[data-part=side-row]')];
// Marks result projSel as chosen (also for screen readers: the search box's active descendant).
function projMarkSel(){
  const rs = projResults(), inp = $('#side-search');
  if (projSel >= rs.length) projSel = rs.length - 1;
  rs.forEach((r, i) => { r.id = r.id || 'search-result-' + i; r.classList.toggle('sr-sel', i === projSel);
    r.setAttribute('aria-selected', i === projSel ? 'true' : 'false'); });
  if (!inp) return;
  if (projSel >= 0 && rs[projSel]) { inp.setAttribute('aria-activedescendant', rs[projSel].id); rs[projSel].scrollIntoView({block: 'nearest'}); }
  else inp.removeAttribute('aria-activedescendant');
}
// Ends the search: empties the box and draws the whole list again.
function projClearSearch(){
  const inp = $('#side-search'); if (inp) inp.value = '';
  projQuery = ''; projSel = -1; const x = $('#side-search-clear'); if (x) x.hidden = true;
  paintSidebar(false);
}
// The search box above the list, made once so typing keeps its focus while the list redraws: one
// search of the projects' names and the conversations' titles, with a clear button. Up and Down
// choose a result, Enter opens the chosen one (else the first), Escape ends the search.
function projSearchBox(){
  const box = $('#sidesearch'); if (!box || box.firstChild) return;
  const inp = el('input'); inp.type = 'search'; inp.id = 'side-search'; inp.placeholder = 'Search';
  inp.setAttribute('aria-label', 'Search projects and conversations'); inp.title = 'Search projects and conversations';
  inp.autocomplete = 'off';
  inp.setAttribute('aria-controls', 'list');
  const clear = el('button', 'icon ghost search-clear', '×'); clear.type = 'button'; clear.id = 'side-search-clear';
  clear.setAttribute('aria-label', 'Clear search'); clear.title = 'Clear search'; clear.hidden = true;
  clear.onclick = () => { projClearSearch(); inp.focus(); };
  inp.oninput = () => { projQuery = projNorm(inp.value); projSel = -1; clear.hidden = !inp.value; paintSidebar(false); };
  inp.onkeydown = e => {
    if (e.key === 'Escape' && inp.value) { e.preventDefault(); e.stopPropagation(); projClearSearch(); return; }
    if (!projQuery) return;
    const n = projResults().length;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); if (!n) return;
      projSel = e.key === 'ArrowDown' ? (projSel + 1) % n : (projSel <= 0 ? n - 1 : projSel - 1); projMarkSel();
    } else if (e.key === 'Enter') {
      const r = projResults()[projSel >= 0 ? projSel : 0]; if (!r) return;
      e.preventDefault(); r.click();
    }
  };
  box.append(inp, clear);
}
// Shows project pid in the list: ends the search, lists by project, expands it (kept on the server),
// scrolls to it and marks it for a moment. Opens no conversation.
function projReveal(pid){
  const p = projById(pid); if (!p) return;
  const inp = $('#side-search'); if (inp) inp.value = '';
  projQuery = ''; projSel = -1; const x = $('#side-search-clear'); if (x) x.hidden = true;
  if (store.get('sideView', 'projects') === 'recent') store.set('sideView', 'projects');
  if (p.collapsed) { p.collapsed = false; post('/api/project/' + pid + '/collapse', {collapsed: false}).catch(() => null); }
  projHit = pid; paintSidebar(false);
  const sec = document.querySelector('#list [data-part=project][data-project="' + CSS.escape(pid) + '"]');
  if (sec) { sec.scrollIntoView({block: 'nearest'}); const tg = sec.querySelector('[data-part=project-toggle]'); if (tg) tg.focus(); }
  announce('Project ' + p.name + '.');
  setTimeout(() => { if (projHit !== pid) return; projHit = '';
    const s2 = document.querySelector('#list [data-part=project].proj-hit'); if (s2) s2.classList.remove('proj-hit'); }, 3000);
}
// Draws the search results for projQuery into list: a total, then "Projects" (each project whose
// name matches, with its number of conversations), "Conversations" (each conversation whose title
// matches, then each in a project whose name matches, with its project and where its newest run
// stands) and "Runs" (each run whose row matches as the list shows it: its number and state, or a
// run without a conversation by its task; named by its conversation), each only when it has a match,
// the best match first. Nothing in Trash.
function projDrawSearch(list, all){
  const ps = projRanked(projMeta.projects, p => p.name, projQuery);
  // A title match first (0-4), then a match of its project's name (5-9).
  const rank = it => { const t = projRank(it.full || it.label, projQuery), p = projRank(it.project_name, projQuery);
    return t >= 0 ? t : p >= 0 ? 5 + p : -1; };
  const cs = all.filter(it => it.kind !== 'run').map((it, i) => [rank(it), i, it]).filter(x => x[0] >= 0)
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(x => x[2]);
  // A run's second line (runItem boxMeta: "Run 2 · Ready for review · 14:10"); one of no conversation after its task.
  const runText = r => r.parent ? r.boxMeta : [r.label, r.boxMeta].filter(Boolean).join(' · ');
  const rs = projRanked(all.flatMap(it => it.kind === 'run' ? [it] : (it.runs || []).filter(r => r.kind === 'run')), runText, projQuery);
  const total = ps.length + cs.length + rs.length;
  const hd = el('div', 'group', total ? total + (total === 1 ? ' match' : ' matches') : 'No matching projects, conversations or runs.');
  hd.setAttribute('role', 'status'); hd.dataset.part = 'search-count'; list.append(hd);
  const head = (word, n, part) => { const h = el('div', 'group sub search-hd'); h.dataset.part = part;
    h.append(el('span', null, word), el('span', 'n', String(n))); list.append(h); };
  if (ps.length) {
    head('Projects', ps.length, 'search-projects');
    for (const p of ps) {
      const n = all.filter(it => it.project_id === p.id).length;
      const b = el('button', 'search-proj'); b.type = 'button'; b.dataset.part = 'search-project'; b.dataset.id = p.id;
      b.append(el('span', 'proj-name', p.name), el('span', 'proj-count', String(n)));
      b.title = p.name; b.setAttribute('aria-label', 'Project ' + p.name + ', ' + n + (n === 1 ? ' conversation' : ' conversations'));
      b.onclick = () => projReveal(p.id);
      list.append(b);
    }
  }
  if (cs.length) {
    head('Conversations', cs.length, 'search-conversations');
    for (const it of cs) { const row = rowFor(it);
      // Where its newest run stands, when it has one: what the conversation is waiting on now.
      const lead = (it.runs || []).find(r => r.kind === 'run'), m = row.querySelector('.m');
      if (lead && lead.boxMeta && m) m.textContent = lead.boxMeta;
      projRowMeta(row, it); list.append(row); }
  }
  if (rs.length) {
    head('Runs', rs.length, 'search-runs');
    for (const r of rs) { const row = rowFor(r, false, !!r.parent); projRowMeta(row, r); list.append(row); }
  }
  projMarkSel();
}
// Draws the history into list: search results when there is a search (projDrawSearch), else the
// Projects and the Ungrouped conversations, or the list by date (Recent). With Projects, every
// conversation is listed in its project or in Ungrouped with all its runs nested, also those with a
// shortcut in a box above (waiting or running). Calls drawByDate(list, items, under) for the
// date-grouped part.
function projDrawList(list, all, drawByDate){
  projSearchBox();
  list.textContent = '';
  // A clarification listed under its conversation is found by its own title too.
  if (projQuery) { projDrawSearch(list, [...all, ...all.flatMap(it => (it.runs || []).filter(r => r.kind === 'session'))]); return; }
  const mode = store.get('sideView', 'projects');
  const bar = el('div', 'proj-bar'); bar.dataset.part = 'projects-bar';
  const title = el('span', 'proj-hd', mode === 'recent' ? 'Recent' : 'Projects');
  const add = el('button', 'icon ghost proj-add', '＋'); add.type = 'button'; add.id = 'project-new';
  add.title = 'New project'; add.setAttribute('aria-label', 'New project'); add.onclick = () => projCreateDialog();
  const sw = el('button', 'link small proj-switch', mode === 'recent' ? 'By project' : 'By date'); sw.type = 'button';
  sw.id = 'side-view'; sw.setAttribute('aria-label', mode === 'recent' ? 'Show conversations by project' : 'Show conversations by date');
  sw.onclick = () => { store.set('sideView', mode === 'recent' ? 'projects' : 'recent'); loadSidebar(); };
  bar.append(title, add, sw); list.append(bar);
  if (mode === 'recent') { drawByDate(list, all); return; }
  const groups = new Map(projMeta.projects.map(p => [p.id, []]));
  const loose = [];
  for (const it of all) (groups.has(it.project_id) ? groups.get(it.project_id) : loose).push(it);
  for (const p of projMeta.projects) {
    const items = groups.get(p.id);
    const sec = el('div', 'proj' + (p.id === projHit ? ' proj-hit' : '')); sec.dataset.part = 'project'; sec.dataset.project = p.id; sec.setAttribute('role', 'group');
    const head = el('div', 'proj-row');
    const tg = el('button', 'proj-toggle'); tg.type = 'button'; tg.setAttribute('aria-expanded', p.collapsed ? 'false' : 'true');
    tg.dataset.part = 'project-toggle';
    tg.append(el('span', 'proj-caret', p.collapsed ? '▸' : '▾'), el('span', 'proj-name', p.name),
      el('span', 'proj-count', String(items.length)));
    tg.title = p.name + (p.repo ? ' (' + p.repo + ')' : '');
    sec.setAttribute('aria-label', 'Project ' + p.name);
    tg.onclick = () => projCollapse(p, !p.collapsed);
    const more = el('button', 'icon ghost proj-more', '⋯'); more.type = 'button'; more.dataset.part = 'project-menu';
    more.setAttribute('aria-label', 'More for project ' + p.name); more.setAttribute('aria-haspopup', 'menu');
    more.onclick = () => actionMenu(more, [
      {id: 'project-new-conversation', label: 'New conversation here', run: () => projStartIn(p.id)},
      {id: 'project-context', label: 'Project context', run: () => projCtxSheet(p)},
      {id: 'project-rename', label: 'Rename project', run: () => projRenameDialog(p)},
      {id: 'project-delete', label: 'Delete project', run: () => projDeleteDialog(p, items.length)}]);
    head.append(tg, more); sec.append(head);
    if (!p.collapsed) {
      if (!items.length) sec.append(el('div', 'dim proj-empty', 'No conversations yet.'));
      for (const it of items) { sec.append(rowFor(it)); for (const r of it.runs || []) sec.append(rowFor(r, true)); }
    }
    list.append(sec);
  }
  if (projMeta.projects.length && loose.length) {
    const u = el('div', 'group proj-ungrouped', 'Ungrouped'); u.dataset.part = 'ungrouped'; list.append(u);
  }
  drawByDate(list, loose, !!projMeta.projects.length);
}
// Adds the project's name to a search result's second line.
function projRowMeta(row, it){
  if (!it.project_name) return;
  const m = row.querySelector('.m'); if (m) m.textContent = it.project_name + ' · ' + m.textContent;
}
// Collapses or expands project p (POST /api/project/<id>/collapse), kept on the server.
async function projCollapse(p, collapsed){
  p.collapsed = collapsed; paintSidebar(false);
  await post('/api/project/' + p.id + '/collapse', {collapsed}).catch(() => null);
  loadSidebar();
}
// A small dialog with one text field: title, label, the starting value and a hint. ok(value) is
// awaited on Save and returns {error} to keep the dialog open with the reason. Returns nothing.
function projAsk(title, label, value, hint, okWord, ok){
  const {body, foot, close} = sheet(title);
  const inp = el('input'); inp.type = 'text'; inp.value = value || ''; inp.maxLength = 80; inp.id = 'proj-ask';
  const lab = el('label', 'field-label', label); lab.htmlFor = 'proj-ask';
  const err = el('div', 'problem'); err.hidden = true; err.setAttribute('role', 'alert');
  body.append(lab, inp); if (hint) body.append(el('p', 'dim', hint)); body.append(err);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const save = el('button', 'primary', okWord || 'Save'); save.type = 'button'; save.dataset.part = 'proj-save';
  // Save: sends the value; the server's refusal stays in the dialog.
  const go = async () => { save.disabled = true; const r = await ok(inp.value).catch(() => ({error: 'Could not reach Haskap.'}));
    save.disabled = false; if (r && r.error) { err.textContent = r.error; err.hidden = false; return; } close(); };
  save.onclick = go; inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); go(); } };
  foot.append(cancel, save);
  setTimeout(() => { inp.focus(); inp.select(); }, 0);
}
// A short confirmation that a change was saved, gone after a few seconds (held while hovered:
//   toastLife); announced too.
function projToast(text){
  const t = el('div', 'toast proj-toast'); t.setAttribute('role', 'status'); t.dataset.part = 'project-toast';
  t.append(el('div', 'tb', text)); $('#toasts').append(toastLife(t, 4000));
}
// Creates a project from its name (POST /api/projects); then, when cid is given, moves that
// conversation into it.
function projCreateDialog(cid){
  projAsk('New project', 'Name', '', 'A project groups conversations. Agents can use relevant information from other conversations in the same project. You can turn this off in Project context.',
    'Create', async name => {
      const r = await post('/api/projects', {name});
      if (!r.ok) return {error: r.error || 'The project was not created.'};
      if (cid) await projMove(cid, r.project.id, true);
      await projLoad(); loadSidebar(); projToast('Project created: ' + r.project.name);
      return {};
    });
}
// Renames project p (POST /api/project/<id>/rename).
function projRenameDialog(p){
  projAsk('Rename project', 'Name', p.name, '', 'Save', async name => {
    const r = await post('/api/project/' + p.id + '/rename', {name});
    if (!r.ok) return {error: r.error || 'The project was not renamed.'};
    await projLoad(); loadSidebar(); projToast('Project renamed.'); return {};
  });
}
// Asks before deleting project p (n conversations), then deletes it (POST /api/project/<id>/delete):
// its conversations go to Ungrouped and are not deleted.
function projDeleteDialog(p, n){
  const {body, foot, close} = sheet('Delete this project?');
  body.append(el('p', null, n ? (n === 1 ? 'Its conversation moves' : 'Its ' + n + ' conversations move') + ' to Ungrouped. No conversation is deleted.'
    : 'It has no conversations.'));
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const del = el('button', 'primary', 'Delete project'); del.type = 'button'; del.dataset.part = 'project-delete-confirm';
  del.onclick = async () => { del.disabled = true; const r = await post('/api/project/' + p.id + '/delete', {}).catch(() => ({}));
    close(); await projLoad(); loadSidebar(); projToast(r.ok ? 'Project deleted. Its conversations are in Ungrouped.' : (r.error || 'The project was not deleted.')); };
  foot.append(cancel, del);
}
// Starts a new conversation in project pid: the next one sent opens there.
function projStartIn(pid){
  projNewIn = pid; open('none'); const i = $('#input'); if (i) i.focus();
  const p = projById(pid); if (p) announce('New conversation in ' + p.name + '.');
}
// The line above the composer of a new conversation started from a project, with a control to
// start it outside the project. Returns the element, or null.
function projNewInLine(){
  const p = projNewIn && projById(projNewIn); if (!p) return null;
  const d = el('div', 'dim proj-newin'); d.dataset.part = 'new-in-project';
  d.append('In project ' + p.name + ' ');
  const x = el('button', 'link small', 'Start outside it'); x.type = 'button'; x.onclick = () => { projNewIn = ''; d.remove(); };
  d.append(x); return d;
}
// Moves conversation cid into project pid ('' for Ungrouped) (POST /api/conversation/<cid>/move).
// quiet skips the toast. Returns the server's answer.
async function projMove(cid, pid, quiet){
  const c = projMeta.byId.get(cid) || {}, was = (projById(c.project_id || '') || {}).name;
  const r = await post('/api/conversation/' + cid + '/move', {project_id: pid, kind: c.kind || (String(cid).startsWith('run-') ? 'run' : 'session')})
    .catch(() => ({error: 'Could not reach Haskap.'}));
  if (!quiet) { await projLoad(); loadSidebar();
    projToast(r.ok ? (pid ? 'Moved to ' + ((projById(pid) || {}).name || 'the project') + '.' : 'Removed from ' + (was || 'the project') + '.') : (r.error || 'Not moved.')); }
  return r;
}
// Renames conversation cid; an empty name puts the automatic title back. Saving the automatic title
// unchanged renames nothing, so it keeps following the conversation.
function renameConversation(cid){
  const c = projMeta.byId.get(cid) || {};
  const shown = c.title || '', flat = t => String(t || '').replace(/\s+/g, ' ').trim();
  projAsk('Rename conversation', 'Title', shown,
    'Leave it empty to use the title Haskap makes from the task.', 'Save', async title => {
      if (c.title_source !== 'user' && flat(title) === flat(shown)) return {};
      const r = await post('/api/conversation/' + cid + '/rename', {title, kind: c.kind || 'session'});
      if (!r.ok) return {error: r.error || 'The conversation was not renamed.'};
      await projLoad(); loadSidebar(); if (view.id === cid) render(); projToast('Conversation renamed.'); return {};
    });
}
// Chooses a project for conversation cid: each project, Ungrouped, or a new one.
function moveToProject(cid){
  const c = projMeta.byId.get(cid) || {};
  const {body, foot, close} = sheet(projById(c.project_id || '') ? 'Move to another project' : 'Move to project');
  const ul = el('div', 'proj-choices'); ul.setAttribute('role', 'radiogroup'); ul.setAttribute('aria-label', 'Project');
  const choices = [...projMeta.projects.map(p => [p.id, p.name]), ['', 'Ungrouped']];
  for (const [pid, name] of choices) {
    const lab = el('label', 'check'); const r = el('input'); r.type = 'radio'; r.name = 'proj-choice'; r.value = pid;
    r.checked = (c.project_id || '') === pid; lab.append(r, ' ' + name); ul.append(lab);
  }
  body.append(ul);
  const mk = el('button', 'link', 'New project…'); mk.type = 'button'; mk.onclick = () => { close(); projCreateDialog(cid); };
  body.append(mk);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const ok = el('button', 'primary', 'Move'); ok.type = 'button'; ok.dataset.part = 'proj-move';
  ok.onclick = async () => { const ch = ul.querySelector('input:checked'); if (!ch) return; ok.disabled = true; close(); await projMove(cid, ch.value); };
  foot.append(cancel, ok);
}
// Takes conversation cid out of its project (to Ungrouped).
function removeFromProject(cid){ return projMove(cid, ''); }
// A project name as a menu item says it: a long one shortened at a word where it can be, with an ellipsis.
function projShort(name){
  if (name.length <= 28) return name;
  const cut = name.slice(0, 28), sp = cut.lastIndexOf(' ');
  return (sp > 15 ? cut.slice(0, sp) : cut.slice(0, 27)).trimEnd() + '…';
}
// The menu entries for conversation cid (its own ⋯ menu and the sidebar's menu), from its project as
// the server last said it (projMeta): Rename; in a project, "Move to another project" and "Remove
// from <project>" (the whole name in its tooltip and accessible name); Ungrouped, "Move to project".
function projMenuItems(cid){
  const p = projById((projMeta.byId.get(cid) || {}).project_id || '');
  const items = [{id: 'menu-rename', label: 'Rename', run: () => renameConversation(cid)},
    {id: 'menu-move', label: p ? 'Move to another project' : 'Move to project', run: () => moveToProject(cid)}];
  if (p) items.push({id: 'menu-unproject', label: 'Remove from ' + projShort(p.name), title: 'Remove from ' + p.name,
    aria: 'Remove from ' + p.name, run: () => removeFromProject(cid)});
  return items;
}
// A link that opens conversation or run (kind, id) and reads as text.
function projLink(kind, id, text){
  const a = el('a', null, text); a.href = '#' + kind + '/' + id; a.dataset.part = 'related-link';
  a.onclick = e => { e.preventDefault(); open(kind, id); };
  return a;
}
const PROJ_REL_WORD = {clarification: 'Clarification', revision: 'Revision', resumed: 'Continued in'};
// The relation lines of conversation cid: "Related to: <title>" for the work it came from, and a link
// to each conversation that came from it. Returns the element, or null.
function projRelatedNote(cid){
  const c = projMeta.byId.get(cid); if (!c) return null;
  const box = el('div', 'conv-note related'); box.dataset.part = 'related-to';
  // A conversation in Trash or deleted is not linked to.
  const gone = id => !!id && (projMeta.hidden.has(id) || !!(projMeta.byId.get(id) || {}).trashed_at);
  for (const r of c.relations || []) {
    if (gone(r.conversation) || gone(r.of.id)) continue;
    const line = el('div'); line.append('Related to: ');
    const t = r.title || 'the earlier conversation';
    line.append(r.of.kind === 'run' && !projMeta.byId.has(r.of.id) ? projLink('run', r.of.id, t)
      : projLink((projMeta.byId.get(r.conversation) || {}).kind || r.of.kind, r.conversation || r.of.id, t));
    box.append(line);
  }
  for (const r of c.related || []) {
    if (gone(r.id)) continue;
    const line = el('div'); line.append((PROJ_REL_WORD[r.relation] || 'Related') + ': ', projLink(r.kind, r.id, r.title || 'open it'));
    box.append(line);
  }
  return box.childNodes.length ? box : null;
}
// Settings, Appearance: the switch for automatic grouping (POST /api/projects/settings).
function projSettingsCard(){
  const f = el('fieldset', 'pcard'); f.append(el('legend', null, 'Projects'));
  const lab = el('label', 'check'); const cb = el('input'); cb.type = 'checkbox'; cb.id = 'auto-group';
  cb.checked = projMeta.settings.auto_group !== false;
  cb.onchange = async () => { cb.disabled = true;
    const r = await post('/api/projects/settings', {auto_group: cb.checked}).catch(() => ({}));
    cb.disabled = false; if (!r.ok) { cb.checked = !cb.checked; announce(r.error || 'Not saved.'); return; }
    projMeta.settings = r.settings; announce(cb.checked ? 'Automatic grouping on.' : 'Automatic grouping off.'); loadSidebar(); };
  lab.append(cb, ' Group new conversations into projects automatically');
  f.append(lab, el('div', 'dim', 'Only by the same GitHub repository or the same local folder, or when a conversation continues another. Conversations you moved stay where you put them.'));
  projLoad().then(() => { cb.checked = projMeta.settings.auto_group !== false; });
  return f;
}
// A link to run runId (index.html runLink) that reads as text instead of the run's id.
function projRunLink(runId, text){ const a = runLink(runId); a.textContent = text; return a; }
// The links from run runId's page to the conversations about it (a clarification of its feedback).
// Returns the element, or null.
function projRunRelated(runId){
  const box = el('div', 'dim run-note'); box.dataset.part = 'run-related';
  for (const c of projMeta.byId.values()) {
    if (c.trashed_at || !(c.relations || []).some(r => r.kind === 'clarification' && r.of.kind === 'run' && r.of.id === runId)) continue;
    const line = el('div'); line.append('Clarification: ', projLink(c.kind, c.id, c.title)); box.append(line);
  }
  return box.childNodes.length ? box : null;
}
