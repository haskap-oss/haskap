// harness/ui/page/trash.js
// Purpose: The sidebar conversations' ⋯ menu, deleting a conversation (its confirmation, Undo and
//   the refusal of unfinished work), Pin, Trash (with the size of Haskap's workspace that goes with
//   a conversation, and the agents and workflows deleted in Agents & workflows), and the
//   conversation settings in Settings, System, Conversations. With more than one thing in Trash that
//   can be deleted permanently, Delete all empties it after asking (purgeAllDialog).
// Used by: the page, as one of its parts (harness.ui.server.page_script); index.html rowFor (convMenuFor),
//   paintSidebar (paintTrashLink) and drawAppearance (convSettingsRows, drawTrash); page/myagents.js
//   (openConvMenu for an agent's or a workflow's card, loadAgentTrash after one is deleted).
//
// The menu opens from the row's "⋯" button (it slides in on hover or focus; always shown on touch
// screens and phones) and from the keyboard with Shift+F10 or the context menu key on a focused row;
// the arrow keys, Home and End move in it, and Escape closes it. Every change is one POST to the server
// (harness.ui.conversation_care), and the list is then read again: the page decides nothing. Deleting
// moves the conversation to Trash; Undo or Restore brings it back; deleting it permanently always asks.

const TRASH_CSS = `
.conv{position:relative}
.conv .conv-more{flex:none;align-self:center;display:flex;align-items:center;justify-content:center;
  width:0;height:26px;margin-block:-4px;margin-inline:-9px 0;overflow:hidden;opacity:0;border-radius:var(--r-box);color:var(--dim);
  font-size:16px;line-height:1;transition:width .18s ease,margin .18s ease,opacity .14s ease}
/* Hidden, it takes no room (its negative margin cancels the row's gap). On hover, focus or while its
   menu is open, the ⋯ slides in and the title gives way to it. */
.conv:hover .conv-more,.conv:focus-within .conv-more,.conv.menu-open .conv-more{width:26px;margin-block:-4px;margin-inline:0 -4px;opacity:1}
.conv .conv-more:hover{background:var(--line-soft);color:var(--ink)}
.conv .conv-more::before{content:"\\22EF"}
@media (hover:none),(max-width:860px){.conv .conv-more{width:26px;margin-block:-4px;margin-inline:0 -4px;opacity:1}}
@media (prefers-reduced-motion:reduce){.conv .conv-more{transition:none}}
.conv .pin-mark{color:var(--dim);margin-inline-end:5px;display:inline-block;vertical-align:-1px}
.convmenu{position:fixed;z-index:60;min-width:220px;max-width:calc(100vw - 16px);background:var(--raised);
  border:1px solid var(--line);border-radius:min(10px,var(--r-cap));box-shadow:var(--shadow-md);padding:6px;list-style:none;margin:0}
.convmenu .menu-item{display:block}
.convmenu .menu-item.danger{color:var(--st-failed)}
.convmenu hr{border:0;border-top:1px solid var(--line-soft);margin:4px 2px}
/* A phone's open list covers the page: a card about it shows above it. */
@media (max-width:860px){body.nav-open .toasts{position:fixed;z-index:45}}
button.danger{color:var(--st-failed);border-color:currentColor}
button.primary.danger{background:var(--st-failed);border-color:var(--st-failed);color:#fff}
.del-why{margin:0 0 8px;font-size:14px}
.del-check{display:flex;gap:8px;align-items:baseline;font-size:14px;margin-top:10px}
.blockers{margin:0;padding-inline-start:18px;display:grid;gap:8px;font-size:14px}
.blockers .todo{color:var(--dim)}
.trash-link{display:block;margin:4px 8px 12px;padding:6px 10px;border-radius:var(--r-box);color:var(--dim);
  text-decoration:none;font-size:13px}
.trash-link:hover,.trash-link[aria-current=page]{background:var(--panel);color:var(--ink)}
.trash-link[hidden]{display:none}
.trash-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.trash-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.trash-item{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;display:flex;gap:10px;
  align-items:center;flex-wrap:wrap}
.trash-item .ti{flex:1 1 220px;min-width:0}
.trash-item .tn{font-weight:500;overflow-wrap:anywhere}
.trash-item .tm{font-size:12.5px;color:var(--dim)}
.trash-item .ta{display:flex;gap:8px;flex-wrap:wrap}
.trash-agents{margin:4px 0 14px}.trash-agents h4{margin:0 0 8px;font-size:14px}
.cleanup-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:14px}
.cleanup-row select,.cleanup-row input{width:auto}
.cleanup-row input{max-width:110px}
.cleanup-preview{font-size:14px}
`;
(() => { const s = document.createElement('style'); s.id = 'trash-css'; s.textContent = TRASH_CSS; document.head.append(s); })();

// The conversation settings as the server last said them (GET /api/conversation-settings).
let convSettings = null;
// Reads the conversation settings again. Returns them (the last known ones when the read fails).
async function loadConvSettings(){
  try { const r = await api('/api/conversation-settings'); if (r && 'ask_before_delete' in r) convSettings = r; }
  catch (e) { /* the last known settings stay */ }
  return convSettings || {ask_before_delete: true, auto_cleanup: false, auto_cleanup_days: 30,
    choices: [7, 30, 60, 90, 180], min: 1, max: 3650, retention_days: 30, trash_count: 0};
}
// The store record of conversation cid (page/projects.js), or {}.
const convRec = cid => projMeta.byId.get(cid) || {};

// ------------------------------------------------------------------ the menu
// The menu items for sidebar item it (the row itself opens it): Rename, Pin or Unpin, the project items of its
// conversation (page/projects.js projMenuItems), and Delete conversation; a run started from a terminal (no
// conversation: its own entry) has Delete run, by the same rules. Each {id, label, run, danger, title, aria}.
function convMenuItems(it){
  // A conversation with Haskap (kind 'planner') is pinned and deleted.
  const cid = it.cid || it.id, conversation = it.kind === 'planner', own = it.kind === 'run' && !it.parent && cid === it.id;
  const items = [];
  for (const x of projMenuItems(cid)) items.push({...x, id: 'cm-' + x.id.replace(/^menu-/, '')});
  if (conversation) {
    const pinned = !!convRec(cid).pinned;
    items.splice(1, 0, {id: 'cm-pin', label: pinned ? T('Unpin') : T('Pin'), run: () => pinConversation(cid, !pinned)});
    items.push({id: 'cm-delete', label: T('Delete conversation'), danger: true, run: () => deleteConversation(cid)});
  } else if (own) items.push({id: 'cm-delete', label: T('Delete run'), danger: true, run: () => deleteConversation(cid, true)});
  return items;
}
// Opens the context menu for sidebar item it from row (the targeted row), at (x, y) or under the row
// when no point is given; it.items, when given, are its items instead (an agent's card). Focus moves into the menu and comes back to the row when it closes.
function openConvMenu(row, it, x, y){
  closeConvMenu();
  const menu = el('ul', 'convmenu'); menu.id = 'conv-menu'; menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', it.label ? T('Actions for {name}', {name: it.label}) : T('Actions for this conversation')); menu.dataset.part = 'conv-menu';
  menu.dataset.target = it.cid || it.id;
  // (it.items: another list's own items, as an agent's card gives them: page/myagents.js.)
  const items = it.items || convMenuItems(it);
  items.forEach((m, i) => {
    if (m.danger && i) { const sep = el('li'); sep.setAttribute('role', 'separator'); sep.append(el('hr')); menu.append(sep); }
    const li = el('li'); li.setAttribute('role', 'none');
    const b = el('button', 'menu-item' + (m.danger ? ' danger' : ''), m.label); b.type = 'button'; b.id = m.id;
    b.setAttribute('role', 'menuitem'); b.tabIndex = -1;
    // A shortened label keeps its whole text as the tooltip and the accessible name.
    if (m.title) b.title = m.title;
    if (m.aria) b.setAttribute('aria-label', m.aria);
    b.onclick = e => { e.preventDefault(); e.stopPropagation(); closeConvMenu(false); m.run(); };
    li.append(b); menu.append(li);
  });
  // A menu still closing goes at once: one #conv-menu on the page.
  document.querySelectorAll('.convmenu').forEach(m => uiMenuClose(m, {now: true}));
  document.body.append(menu);
  row.classList.add('menu-open');
  const r = row.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
  // Under the row, at its inline end (its right edge, its left on a right-to-left page); at a
  // pointer, toward the inline end from it.
  const rtl = getComputedStyle(row).direction === 'rtl';
  const px = x == null ? (rtl ? r.left : r.right - w) : (rtl ? x - w : x), py = y == null ? r.bottom + 2 : y;
  menu.style.left = Math.max(8, Math.min(px, innerWidth - w - 8)) + 'px';
  menu.style.top = Math.max(8, py + h > innerHeight - 8 ? py - h : py) + 'px';
  uiMenuOpen(menu, row);
  const buttons = () => [...menu.querySelectorAll('button')];
  menu.addEventListener('keydown', e => {
    const bs = buttons(), i = bs.indexOf(document.activeElement);
    const go = j => { e.preventDefault(); bs[(j + bs.length) % bs.length].focus(); };
    if (e.key === 'ArrowDown') go(i + 1); else if (e.key === 'ArrowUp') go(i - 1);
    else if (e.key === 'Home') go(0); else if (e.key === 'End') go(bs.length - 1);
    // Escape closes the menu only, not the phone's list behind it.
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeConvMenu(true); }
    else if (e.key === 'Tab') { e.preventDefault(); closeConvMenu(true); }
  });
  const st = convMenuState = {menu, row, away: e => { if (!menu.contains(e.target)) closeConvMenu(false); }};
  // A press elsewhere closes it, and so does scrolling the page or a list under it (it is drawn
  // where its row was, so it would float away from the row): listened for after this event, and
  // only while this menu is still the open one.
  setTimeout(() => { if (convMenuState !== st) return;
    document.addEventListener('pointerdown', st.away, true); document.addEventListener('scroll', st.away, true); }, 0);
  buttons()[0].focus();
  return menu;
}
let convMenuState = null;
// Closes the open menu; refocus puts focus back on the row it was opened from.
function closeConvMenu(refocus){
  const st = convMenuState; if (!st) return;
  convMenuState = null;
  uiMenuClose(st.menu); st.row.classList.remove('menu-open');
  document.removeEventListener('pointerdown', st.away, true);
  document.removeEventListener('scroll', st.away, true);
  if (refocus && document.contains(st.row)) st.row.focus();
}
// Gives sidebar row (item it) its menu: the row's "⋯" button (shown on hover or focus, always on
// touch screens and phones), and Shift+F10 or the context menu key on a focused row. mark false
// leaves out the pin mark (a run's row, whose menu is its conversation's).
function convMenuFor(row, it, mark = true){
  row.setAttribute('aria-keyshortcuts', 'Shift+F10');
  // Its "⋯" is drawn by CSS, so the row's text stays its title and state.
  const more = el('span', 'conv-more'); more.dataset.part = 'conv-more'; more.setAttribute('aria-hidden', 'true');
  more.title = T('More actions');
  more.onclick = e => { e.preventDefault(); e.stopPropagation(); openConvMenu(row, it); };
  row.append(more);
  row.addEventListener('keydown', e => {
    if ((e.shiftKey && e.key === 'F10') || e.key === 'ContextMenu') { e.preventDefault(); e.stopPropagation(); openConvMenu(row, it); }
  });
  if (mark && it.kind === 'planner' && it.pinned) {
    const l = row.querySelector('.l'); if (l) l.prepend(pinMark());
  }
}

// The pin mark on a pinned conversation's row: a small pin, named for screen readers, with no text
// of its own (the row's text stays its title).
function pinMark(){
  const box = el('span', 'pin-mark'); box.setAttribute('role', 'img'); box.setAttribute('aria-label', T('Pinned'));
  box.title = T('Pinned: never deleted automatically');
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('width', '12'); svg.setAttribute('height', '12');
  svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('fill', 'none'); svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2.2'); svg.setAttribute('stroke-linecap', 'round'); svg.setAttribute('stroke-linejoin', 'round');
  const path = document.createElementNS(ns, 'path'); path.setAttribute('d', 'M9 3h6l-1 6 4 4H6l4-4zM12 13v8'); svg.append(path);
  box.append(svg);
  return box;
}

// ------------------------------------------------------------------ pin and delete
// Pins or unpins conversation cid (POST /api/conversation/<cid>/pin), then redraws the list.
async function pinConversation(cid, pinned){
  const r = await post('/api/conversation/' + cid + '/pin', {pinned}).catch(() => ({error: T('Could not reach Haskap.')}));
  await projLoad(); paintSidebar(false);
  projToast(r.error ? r.error : pinned ? T('Pinned. It is never deleted automatically.') : T('Unpinned.'));
}
// Said with Undo when the server says a run of the conversation was not approved.
const NOT_APPROVED = T('Its change was not approved. Nothing is published.');
// Deletes conversation cid (run: a run started from a terminal, its own entry): asks first unless
// "Don't ask me again" was chosen.
async function deleteConversation(cid, run){
  const conf = await loadConvSettings();
  if (conf.ask_before_delete === false) return trashConversation(cid, false);
  const title = projTitle(cid) || (run ? T('this run') : T('this conversation'));
  const {wrap, body, foot, close} = sheet(run ? T('Delete this run?') : T('Delete this conversation?'), 'delete-sheet');
  wrap.dataset.part = 'delete-dialog';
  const days = conf.retention_days || 30;
  body.append(el('p', 'del-why', T('“{title}” moves to Trash. You can restore it from Trash for {n} days.', {title, n: days}) + ' '
      + (run ? T('After that, Haskap no longer lists it.') : T('After that, Haskap deletes its messages and attached files.'))),
    el('p', 'del-why dim', (run ? T('Its record, evidence and Git records are kept.') : T('Its runs, their evidence and Git records are kept.'))
      + ' ' + (run ? T('Deleting approves, publishes or stops nothing, and while it is in Trash nothing of it can be approved, published or continued.')
        : T('Deleting approves, publishes or stops nothing, and while it is in Trash nothing of its runs can be approved, published or continued.'))));
  const lab = el('label', 'del-check'); const cb = el('input'); cb.type = 'checkbox'; cb.id = 'delete-dont-ask';
  lab.append(cb, ' ' + T('Don’t ask me again when deleting conversations.')); body.append(lab);
  body.append(el('p', 'dim', T('You can turn asking back on in Settings, System, Conversations.')));
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'delete-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete')); del.type = 'button'; del.id = 'delete-confirm';
  del.onclick = async () => { del.disabled = true; cancel.disabled = true; uiButtonWait(del, T('Deleting…'));
    const ok = await trashConversation(cid, cb.checked); if (ok !== null) close(); else { del.disabled = false; cancel.disabled = false; del.textContent = T('Delete'); } };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// Moves conversation cid to Trash (POST /api/conversation/<cid>/trash; dontAsk saves "Don't ask me again").
// Then the list is read again, the conversation is closed when open, and a Saved line offers Undo. Refused:
// the reasons are shown (unfinished work) or a Saved line says why.
// Returns: true when moved, false when refused, null when Haskap could not be reached.
async function trashConversation(cid, dontAsk){
  let r; try { r = await post('/api/conversation/' + cid + '/trash', {dont_ask: !!dontAsk}); }
  catch (e) { projToast(T('Could not reach Haskap. Nothing was deleted.')); return null; }
  if (r.kind === 'blocked') { showBlockers(r); return false; }
  if (!r.trashed) { projToast(r.error || T('The conversation was not deleted.')); return false; }
  if (dontAsk && convSettings) convSettings.ask_before_delete = false;
  await projLoad(); paintSidebar(false);
  // Its own page closes.
  if (view.kind === 'planner' && view.id === cid) open('none');
  undoToast(cid, r.title || T('Conversation'), (r.unapproved || []).length ? NOT_APPROVED : '');
  return true;
}
// The Saved line after a deletion: what moved to Trash (and note, when given), with Undo. Gone
//   after a few seconds unless held (page/notifications.js notifySaved).
function undoToast(cid, title, note){
  notifySaved(T('Moved to Trash: {title}.', {title}) + (note ? ' ' + note : ''), {part: 'trash-toast', ms: 12000,
    announce: T('Moved to Trash: {title}. Undo is available.', {title}),
    undo: {id: 'trash-undo', onClick: async () => {
      const r = await post('/api/conversation/' + cid + '/restore', {}).catch(() => ({error: T('Could not reach Haskap.')}));
      await projLoad(); paintSidebar(false); projToast(r.restored ? T('Restored.') : (r.error || T('Not restored.'))); }}});
}
// The refusal of a deletion while work is unfinished: each reason and what to do.
function showBlockers(r){
  const {wrap, body, foot, close} = sheet(T('This conversation cannot be deleted now'), 'blocked-sheet');
  wrap.dataset.part = 'delete-blocked';
  body.append(el('p', 'del-why', T('Finish or stop this first. Deleting never approves, publishes or stops anything.')));
  const ul = el('ul', 'blockers');
  for (const b of r.blockers || []) {
    const li = el('li'); li.dataset.state = b.state; li.append(el('div', null, b.words), el('div', 'todo', b.todo));
    ul.append(li);
  }
  body.append(ul);
  const ok = el('button', 'primary', T('OK')); ok.type = 'button'; ok.onclick = close; foot.append(ok);
}

// ------------------------------------------------------------------ Trash
// The sidebar's link to Trash, shown only when Trash holds something, with how many.
function paintTrashLink(){
  const a = $('#nav-trash'); if (!a) return;
  let n = 0; for (const c of projMeta.byId.values()) if (c.trashed_at && c.kind === 'planner') n++;
  // And the agents and workflows deleted in Agents & workflows (loadAgentTrash).
  const g = typeof agentTrashCount === 'number' ? agentTrashCount : 0;
  const w = typeof workflowTrashCount === 'number' ? workflowTrashCount : 0;
  const c = customTrashCount;
  a.hidden = !(n + g + w + c); a.textContent = T('Trash ({n})', {n: n + g + w + c});
  const said = [n || !(g + w + c) ? plural(n, T('{n} conversation', {n}), T('{n} conversations', {n})) : '',
    g ? plural(g, T('{n} agent', {n: g}), T('{n} agents', {n: g})) : '', w ? plural(w, T('{n} workflow', {n: w}), T('{n} workflows', {n: w})) : '',
    c ? plural(c, T('{n} custom entry', {n: c}), T('{n} custom entries', {n: c})) : ''].filter(Boolean);
  a.setAttribute('aria-label', T('Trash: {list}', {list: said.length > 1
    ? T('{items} and {last}', {items: said.slice(0, -1).join(', '), last: said[said.length - 1]}) : said[0]}));
  if (view.kind === 'settings' && view.tab === 'trash') a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
}
// Opens Trash (Settings, System, Trash).
function openTrash(){ open('settings', 'system', 'trash'); }
// When something was deleted, in words: "19 Oct 2026".
function trashDay(ts){ const d = new Date(ts); return isNaN(d) ? '' : dayText(d, true); }
// Draws Trash into page (GET /api/trash): each conversation with when it was deleted, by whom, when it
// is deleted permanently, Restore and Delete permanently; or "Trash is empty". Beside its heading,
// Delete all, when more than one thing in it can be deleted permanently.
async function drawTrash(page){
  const h = el('h3', null, T('Trash')); h.id = 'trash-heading'; h.tabIndex = -1;
  const box = el('section', 'pcard'); box.setAttribute('aria-labelledby', 'trash-heading'); box.dataset.part = 'trash';
  const head = el('div', 'trash-head'); head.append(h);
  box.append(head);
  page.append(box);
  let r, ag, wf, ce; try { [r, ag, wf, ce] = await uiWait(box, Promise.all([api('/api/trash'), api('/api/agents/trash').catch(() => ({items: []})),
    api('/api/agents/workflows/trash').catch(() => ({items: []})), api('/api/custom-entries/trash').catch(() => ({items: []}))])); }
  catch (e) { box.append(el('p', 'problem', T('Trash could not be read.'))); return; }
  const agents = (ag && ag.items) || []; agentTrashCount = agents.length;
  const flows = (wf && wf.items) || []; workflowTrashCount = flows.length;
  const tools = (ce && ce.items) || []; customTrashCount = tools.length;
  box.append(el('p', 'dim', T('Conversations stay here for {n} days, then Haskap deletes them permanently.', {n: r.retention_days}) + ' '
    + T('Their runs, evidence and Git records are kept.')));
  if (!r.items.length && !agents.length && !flows.length && !tools.length) { box.append(el('p', null, T('Trash is empty.'))); return; }
  // (A built-in agent can only be restored: it is not counted, and stays.)
  const mine = agents.filter(a => a.kind === 'custom');
  if (r.items.length + mine.length + flows.length + tools.length > 1) {
    const all = el('button', 'small danger', T('Delete all')); all.type = 'button'; all.dataset.part = 'trash-purge-all';
    all.onclick = () => purgeAllDialog(r.items, mine, flows, agents.length > mine.length, tools);
    head.append(all);
  }
  if (!r.items.length) { if (agents.length) box.append(drawAgentTrash(agents)); if (flows.length) box.append(drawWorkflowTrash(flows));
    if (tools.length) box.append(ceTrash(tools));
    setTimeout(() => { if (!document.querySelector('.modal')) h.focus(); }, 0); return; }
  const ul = el('ul', 'trash-list');
  for (const it of r.items) {
    const li = el('li', 'trash-item'); li.dataset.part = 'trash-item'; li.dataset.id = it.id;
    const info = el('div', 'ti');
    info.append(el('div', 'tn', it.title));
    const auto = it.by === 'automatic cleanup', when = trashDay(it.trashed_at);
    info.append(el('div', 'tm', [auto ? T('Moved to Trash {when} by automatic cleanup', {when}) : T('Moved to Trash {when}', {when}),
      it.project_name ? T('Project {name}', {name: it.project_name}) : '',
      // Haskap's workspace stays with its conversation, and goes with it (harness.ui.conversation_care).
      it.workspace_bytes ? T('Haskap’s workspace {size}', {size: typeof libraryBytes === 'function' ? libraryBytes(it.workspace_bytes) : it.workspace_bytes + ' B'}) : '',
      it.days_left <= 0 ? T('Deleted permanently soon')
        : plural(it.days_left, T('Deleted permanently in {n} day', {n: it.days_left}), T('Deleted permanently in {n} days', {n: it.days_left}))]
      .filter(Boolean).join(' · ')));
    const acts = el('div', 'ta');
    const rs = el('button', 'small', T('Restore')); rs.type = 'button'; rs.dataset.part = 'trash-restore';
    rs.onclick = async () => { rs.disabled = true; const x = await post('/api/conversation/' + it.id + '/restore', {}).catch(() => ({}));
      await projLoad(); paintSidebar(false); projToast(x.restored ? T('Restored: {name}.', {name: it.title}) : (x.error || T('Not restored.'))); render(); };
    const del = el('button', 'small danger', T('Delete permanently')); del.type = 'button'; del.dataset.part = 'trash-purge';
    del.onclick = () => purgeDialog(it);
    acts.append(rs, del); li.append(info, acts); ul.append(li);
  }
  box.append(ul);
  if (agents.length) box.append(drawAgentTrash(agents));
  if (flows.length) box.append(drawWorkflowTrash(flows));
  if (tools.length) box.append(ceTrash(tools));
  // Not when a dialog opened meanwhile: it keeps the focus.
  setTimeout(() => { if (!document.querySelector('.modal')) h.focus(); }, 0);
}
// Trash's agents (GET /api/agents/trash, harness.catalog.agent_trash): the agents deleted in Agents and
// workflows, each with when, Restore (POST /api/agents/<id>/restore) and, for an agent of the person's,
// Delete permanently (agentPurgeDialog). A built-in agent has only Restore: its code stays. Returns
// the section.
function drawAgentTrash(agents){
  const sec = el('section', 'trash-agents'); sec.dataset.part = 'trash-agents';
  const h = el('h4', null, T('Agents')); h.id = 'trash-agents-heading'; sec.setAttribute('aria-labelledby', h.id);
  const ul = el('ul', 'trash-list');
  for (const it of agents) {
    const li = el('li', 'trash-item'); li.dataset.part = 'trash-agent'; li.dataset.id = it.id;
    const info = el('div', 'ti');
    info.append(el('div', 'tn', it.name), el('div', 'tm', [T('Moved to Trash {when}', {when: trashDay((it.trashed_at || 0) * 1000)}),
      it.kind === 'guest' ? T('Built-in agent: Restore lists it and lets it join again') : T('Your agent, with its saved models')].join(' · ')));
    const acts = el('div', 'ta');
    const rs = el('button', 'small', T('Restore')); rs.type = 'button'; rs.dataset.part = 'trash-agent-restore';
    rs.onclick = async () => { rs.disabled = true;
      const x = await post('/api/agents/' + encodeURIComponent(it.id) + '/restore', {}).catch(() => ({}));
      if (typeof customAgentsData !== 'undefined') customAgentsData = null;
      loadAgentTrash(); projToast(x.ok ? T('Restored: {name}.', {name: it.name}) : (x.error || T('Not restored.'))); render(); };
    acts.append(rs);
    if (it.kind === 'custom') {
      const del = el('button', 'small danger', T('Delete permanently')); del.type = 'button'; del.dataset.part = 'trash-agent-purge';
      del.onclick = () => agentPurgeDialog(it); acts.append(del);
    }
    li.append(info, acts); ul.append(li);
  }
  sec.append(h, el('p', 'dim', T('Agents stay here until you restore them or delete them permanently.')), ul);
  return sec;
}
// Asks, always, before deleting agent it of the person's permanently (POST /api/agents/<id>/purge
// {confirm}): it and its saved models are gone. The saved workflows with a step it does
// (it.used_in) are named first, as its Delete names them (page/myagents.js awDeleteAgent): it is
// still deleted, and they can never get it back. A workflow of the earlier Designer's that uses
// it keeps it in Trash, said by the server.
function agentPurgeDialog(it){
  const {wrap, body, foot, close} = sheet(T('Delete permanently?'), 'purge-sheet'); wrap.dataset.part = 'agent-purge-dialog';
  body.append(el('p', 'del-why', T('“{name}” and its saved models are deleted. You cannot undo this.', {name: it.name})),
    el('p', 'del-why dim', T('Runs that used it keep their own copy.')));
  const used = it.used_in || [];
  if (used.length) {
    const one = used.length === 1;
    const names = used.map(n => '“' + n + '”').join(', ');
    const u = el('p', 'del-why warn-note', one
      ? T('The workflow {name} uses it. Once it is deleted permanently, that workflow cannot get it back: its step stays missing until you make the agent again and ask Haskap to use it, or change the workflow.', {name: names})
      : T('These workflows use it: {names}. Once it is deleted permanently, they cannot get it back: their steps stay missing until you make the agent again and ask Haskap to use it, or change the workflow.', {names}));
    u.dataset.part = 'agent-purge-used-in'; body.append(u);
  }
  const why = el('p', 'problem'); why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'agent-purge-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete permanently')); del.type = 'button'; del.id = 'agent-purge-confirm';
  del.onclick = async () => { del.disabled = true; cancel.disabled = true;
    const r = await post('/api/agents/' + encodeURIComponent(it.id) + '/purge', {confirm: true}).catch(() => ({error: T('Could not reach Haskap.')}));
    if (!r.ok) { del.disabled = false; cancel.disabled = false; why.textContent = r.error || T('Not deleted.'); return; }
    close(); loadAgentTrash(); projToast(T('Deleted permanently.')); render(); };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// Trash's workflows (GET /api/agents/workflows/trash, harness.record.saved_workflows): the saved
// and imported workflows deleted on the Workflows tab, each with when, Restore (POST
// /api/agents/workflows/<id>/restore) and Delete permanently (workflowPurgeDialog). Returns the
// section.
function drawWorkflowTrash(flows){
  const sec = el('section', 'trash-agents trash-workflows'); sec.dataset.part = 'trash-workflows';
  const h = el('h4', null, T('Workflows')); h.id = 'trash-workflows-heading'; sec.setAttribute('aria-labelledby', h.id);
  const ul = el('ul', 'trash-list');
  for (const it of flows) {
    const li = el('li', 'trash-item'); li.dataset.part = 'trash-workflow'; li.dataset.id = it.id;
    const info = el('div', 'ti');
    info.append(el('div', 'tn', it.name), el('div', 'tm', [T('Moved to Trash {when}', {when: trashDay((it.trashed_at || 0) * 1000)}),
      it.kind === 'imported' ? T('Imported workflow') : T('Your workflow')].join(' · ')));
    const acts = el('div', 'ta');
    const rs = el('button', 'small', T('Restore')); rs.type = 'button'; rs.dataset.part = 'trash-workflow-restore';
    rs.onclick = async () => { rs.disabled = true;
      const x = await post('/api/agents/workflows/' + encodeURIComponent(it.id) + '/restore', {}).catch(() => ({}));
      rs.disabled = false; loadAgentTrash(); projToast(x.ok ? T('Restored: {name}.', {name: it.name}) : (x.error || T('Not restored.'))); if (x.ok) render(); };
    const del = el('button', 'small danger', T('Delete permanently')); del.type = 'button'; del.dataset.part = 'trash-workflow-purge';
    del.onclick = () => workflowPurgeDialog(it);
    acts.append(rs, del); li.append(info, acts); ul.append(li);
  }
  sec.append(h, el('p', 'dim', T('Workflows stay here until you restore them or delete them permanently.')), ul);
  return sec;
}
// Asks, always, before deleting workflow it permanently (POST /api/agents/workflows/<id>/purge
// {confirm}). Plans already made from it keep their own copy.
function workflowPurgeDialog(it){
  const {wrap, body, foot, close} = sheet(T('Delete permanently?'), 'purge-sheet'); wrap.dataset.part = 'workflow-purge-dialog';
  body.append(el('p', 'del-why', T('“{name}” is deleted. You cannot undo this.', {name: it.name})),
    el('p', 'del-why dim', T('Plans already made from it keep their own copy.')));
  const why = el('p', 'problem'); why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'workflow-purge-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete permanently')); del.type = 'button'; del.id = 'workflow-purge-confirm';
  del.onclick = async () => { del.disabled = true; cancel.disabled = true;
    const r = await post('/api/agents/workflows/' + encodeURIComponent(it.id) + '/purge', {confirm: true}).catch(() => ({error: T('Could not reach Haskap.')}));
    if (!r.ok) { del.disabled = false; cancel.disabled = false; why.textContent = r.error || T('Not deleted.'); return; }
    close(); loadAgentTrash(); projToast(T('Deleted permanently.')); render(); };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// How many agents and workflows are in Trash (GET /api/agents/trash, /api/agents/workflows/trash),
// for the sidebar's Trash link; read on load and after one is deleted or restored.
let agentTrashCount = 0, workflowTrashCount = 0, customTrashCount = 0;
async function loadAgentTrash(){
  // (The composer's @ list is read again too: page/composer.js.)
  dispatchEvent(new Event('haskap-agents-changed'));
  try {
    const [r, w, c] = await Promise.all([api('/api/agents/trash'), api('/api/agents/workflows/trash').catch(() => null),
      api('/api/custom-entries/trash').catch(() => null)]);
    agentTrashCount = ((r && r.items) || []).length;
    if (w) workflowTrashCount = (w.items || []).length;
    if (c) customTrashCount = (c.items || []).length;
  } catch (e) { return; }
  paintTrashLink();
}
if (document.readyState === 'loading') addEventListener('DOMContentLoaded', () => setTimeout(loadAgentTrash, 0));
else setTimeout(loadAgentTrash, 0);
// Asks, always, before deleting conversation it permanently (POST /api/conversation/<id>/purge {confirm}).
function purgeDialog(it){
  const {wrap, body, foot, close} = sheet(T('Delete permanently?'), 'purge-sheet'); wrap.dataset.part = 'purge-dialog';
  const run = it.kind === 'run';
  body.append(el('p', 'del-why', run ? T('“{title}” is no longer listed, and it can no longer be approved, published or continued. You cannot undo this.', {title: it.title})
      : T('“{title}” and its messages and attached files are deleted, and its runs can no longer be approved, published or continued. You cannot undo this.', {title: it.title})),
    el('p', 'del-why dim', run ? T('Its record, evidence and Git records are kept.') : T('Its runs, their evidence and Git records are kept.')));
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'purge-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete permanently')); del.type = 'button'; del.id = 'purge-confirm';
  del.onclick = async () => { del.disabled = true; cancel.disabled = true;
    const r = await post('/api/conversation/' + it.id + '/purge', {confirm: true}).catch(() => ({error: T('Could not reach Haskap.')}));
    close(); if (r.kind === 'blocked') { showBlockers(r); return; }
    await projLoad(); paintSidebar(false); projToast(r.deleted ? T('Deleted permanently.') : (r.error || T('Not deleted.'))); render(); };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// Asks, always, before deleting everything in Trash that can be deleted permanently: conversations
// convs, the person's agents and workflows flows, each by the same POST its own Delete permanently
// sends (/purge {confirm}), so the server checks each as it does there. Workflows go before agents,
// so a workflow in Trash no longer holds an agent back. A built-in agent stays (builtIn: there is
// one, said first); one the server refuses (unfinished work, an agent a workflow of the earlier
// Designer's uses) stays too, and is named after.
function purgeAllDialog(convs, agents, flows, builtIn, tools){
  const {wrap, body, foot, close} = sheet(T('Delete everything in Trash?'), 'purge-sheet'); wrap.dataset.part = 'purge-all-dialog';
  body.append(el('p', 'del-why', T('Everything in Trash is deleted permanently: conversations with their messages and attached files, your agents with their saved models, and workflows. You cannot undo this.')),
    el('p', 'del-why dim', T('Their runs, evidence and Git records are kept.')));
  if ((tools || []).length) body.append(el('p', 'del-why', T('The custom entries in it are deleted too, with their folders.')));
  if (builtIn) body.append(el('p', 'del-why dim', T('Built-in agents stay in Trash: they can only be restored.')));
  if (agents.some(a => (a.used_in || []).length)) {
    const u = el('p', 'del-why warn-note', T('Some of these agents are used by workflows. Once they are deleted permanently, those workflows cannot get them back.'));
    u.dataset.part = 'purge-all-used-in'; body.append(u);
  }
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'purge-all-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete all')); del.type = 'button'; del.id = 'purge-all-confirm';
  del.onclick = async () => { del.disabled = true; cancel.disabled = true;
    const kept = [];
    const purge = async (url, name, done) => {
      const x = await post(url, {confirm: true}).catch(() => ({}));
      if (!done(x)) kept.push('“' + name + '”'); };
    for (const it of convs) await purge('/api/conversation/' + it.id + '/purge', it.title, x => x.deleted);
    for (const it of flows) await purge('/api/agents/workflows/' + encodeURIComponent(it.id) + '/purge', it.name, x => x.ok);
    for (const it of agents) await purge('/api/agents/' + encodeURIComponent(it.id) + '/purge', it.name, x => x.ok);
    for (const it of tools || []) await purge('/api/custom-entries/trash/' + encodeURIComponent(it.slug) + '/purge', it.name, x => x.ok);
    close(); await projLoad(); paintSidebar(false); loadAgentTrash();
    projToast(kept.length ? T('Some could not be deleted and are still in Trash: {names}.', {names: kept.join(', ')})
      : T('Deleted permanently.')); render(); };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}

// ------------------------------------------------------------------ settings
// Settings, System, Conversations: "Ask before deleting" (a switch), "Move inactive ones to Trash"
// (Never, or after a number of days without activity: a choice or a custom number, checked by the
// server, whose preview of what it would move now is said first), kept on the server for the
// owner. Returns the rows (page/settings_kit.js setRow).
function convSettingsRows(){
  let conf = null, seq = 0;
  const err = el('p', 'problem'); err.id = 'cleanup-error'; err.setAttribute('role', 'alert'); err.hidden = true;
  // Saves changes (POST /api/conversation-settings); a refusal is shown and nothing changes.
  const save = async changes => {
    const r = await post('/api/conversation-settings', changes).catch(() => ({error: T('Could not reach Haskap.')}));
    if (r.error) { err.textContent = r.error; err.hidden = false; return null; }
    err.hidden = true; conf = convSettings = r; paint(); return r;
  };
  const askSays = setSays({true: T('Haskap asks before moving a conversation to Trash.'),
    false: T('Deleting moves a conversation to Trash without asking. Undo stays available.')}, true);
  const ask = setSwitch(true, T('Ask before deleting'), async on => {
    const r = await save({ask_before_delete: on});
    if (r) announce(on ? T('Haskap asks before deleting a conversation.') : T('Haskap deletes without asking. Undo stays available.'));
    return !!r; }, 'ask-before-delete');
  const askRow = setRow(T('Ask before deleting'), askSays, ask); askRow.dataset.part = 'conversation-settings';
  const sel = el('select'); sel.id = 'cleanup-days'; sel.setAttribute('aria-label', T('Move inactive conversations to Trash'));
  const custom = el('input'); custom.type = 'number'; custom.id = 'cleanup-custom'; custom.min = '1'; custom.max = '3650'; custom.step = '1';
  custom.setAttribute('aria-label', T('Days without activity')); custom.hidden = true; custom.inputMode = 'numeric';
  const field = el('div', 'set-field'); field.dataset.part = 'cleanup-days'; field.append(sel, custom);
  const unit = el('span', 'set-unit', T('days')); unit.hidden = true; field.append(unit);
  const prev = el('span'); prev.id = 'cleanup-preview'; prev.setAttribute('role', 'status');
  const desc = el('span'); desc.append(T('Pinned ones and those waiting on you are kept.') + ' ', prev);
  const autoRow = setRow(T('Move inactive ones to Trash'), desc, field, err);
  autoRow.title = T('Activity is a message, a task, a run, a decision or another action of yours. Deleted conversations stay in Trash for 30 days.');
  // The days chosen now: a choice, or the custom number as typed ('' for Never).
  const days = () => sel.value === 'never' ? '' : sel.value === 'custom' ? custom.value.trim() : sel.value;
  // Asks the server what a cleanup of the chosen days would move now, and says it.
  const preview = async () => {
    const mine = ++seq, d = days();
    if (!d) { prev.textContent = ''; return {words: ''}; }
    let r; try { r = await api('/api/conversation-settings/preview?days=' + encodeURIComponent(d)); } catch (e) { return null; }
    if (mine !== seq) return null;
    if (r.error) { err.textContent = r.error; err.hidden = false; prev.textContent = ''; return null; }
    err.hidden = true; prev.textContent = conf && conf.auto_cleanup ? r.words : T('If chosen: {words}', {words: r.words}); return r;
  };
  // Draws the controls from conf.
  const paint = () => {
    ask.setAttribute('aria-checked', String(conf.ask_before_delete !== false));
    askSays.say(conf.ask_before_delete !== false);
    const choices = conf.choices || [7, 30, 60, 90, 180];
    if (!sel.options.length) {
      const never = el('option', null, T('Never')); never.value = 'never'; sel.append(never);
      for (const c of choices) { const o = el('option', null, T('After {n} days', {n: c})); o.value = String(c); sel.append(o); }
      const o = el('option', null, T('Custom…')); o.value = 'custom'; sel.append(o);
    }
    const d = conf.auto_cleanup_days || 30;
    if (!conf.auto_cleanup) { if (sel.value !== 'custom') sel.value = 'never'; }
    else if (choices.includes(d) && sel.value !== 'custom') sel.value = String(d);
    else { sel.value = 'custom'; if (document.activeElement !== custom) custom.value = String(d); }
    custom.hidden = unit.hidden = sel.value !== 'custom';
    const link = document.getElementById('open-trash');
    if (link) link.textContent = conf.trash_count ? T('Open Trash ({n})', {n: conf.trash_count}) : T('Open Trash');
  };
  const choose = async () => {
    const d = days();
    if (!d) { const r = await save({auto_cleanup: false}); if (r) announce(T('Inactive conversations stay where they are.')); await preview(); return; }
    const p = await preview(); if (!p) return;
    const r = await save({auto_cleanup: true, auto_cleanup_days: d});
    if (r) { await preview(); announce(T('Automatic deletion on. {preview}', {preview: prev.textContent})); }
  };
  sel.onchange = async () => { custom.hidden = unit.hidden = sel.value !== 'custom'; if (sel.value === 'custom') { custom.focus(); return; } await choose(); };
  custom.onchange = choose;
  loadConvSettings().then(c => { conf = c; paint(); preview(); });
  return [askRow, autoRow];
}
// Settings, System, Conversations: Open Trash (with how many it holds). Returns the row.
function openTrashRow(){
  const link = el('a', 'set-link', T('Open Trash')); link.href = '#settings/system/trash'; link.id = 'open-trash';
  link.onclick = e => { e.preventDefault(); openTrash(); };
  const row = setRow(null, null, link); row.style.justifyContent = 'flex-end';
  if (convSettings && convSettings.trash_count) link.textContent = T('Open Trash ({n})', {n: convSettings.trash_count});
  return row;
}

// The sidebar's Trash link opens Trash in the page (no reload), painted now in case the sidebar was
// drawn before this script ran.
(() => { const a = document.getElementById('nav-trash'); if (a) a.onclick = e => { e.preventDefault(); openTrash(); };
  paintTrashLink(); })();
