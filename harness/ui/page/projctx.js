// harness/ui/page/projctx.js
// Purpose: A project's shared context on the page: its "Share context between conversations" switch,
//   the index's readiness and the project knowledge with Correct, Exclude, Mark outdated, Remove and
//   Restore; a conversation's "Use project context" switch; and, under Haskap reply, "Used
//   context from N project conversations." with the sources it was given.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/projects.js (the project ⋯ menu,
//   projCtxSheet) and index.html (conversationMenu: projCtxMenuItem; agentTurn: projCtxUsed).
//
// Everything is read from the server: GET /api/project/<pid>/context (harness.ui.project_context_view)
// and each reply's context_view in GET /api/session/<id>. Each change is one POST, and the sheet is read
// again: POST /api/project/<pid>/context and /api/conversation/<cid>/context (the switches,
// harness.ui.conversation_list) and POST /api/project/<pid>/knowledge (one item's override). A
// correction changes only what agents are given later, never a conversation or a run. The reply view
// lists only what was sent to the model provider with that reply.

const PROJCTX_CSS = `
.ctx-used{display:inline-flex;align-items:center;gap:6px;margin-top:6px;padding:2px 0;border:0;background:none;
  color:var(--dim);font-size:12.5px;cursor:pointer;text-align:start}
.ctx-used:hover,.ctx-used:focus-visible{color:var(--ink);text-decoration:underline}
.ctx-switch{display:flex;gap:8px;align-items:baseline;font-weight:500}
.ctx-hint{margin:2px 0 0 24px;font-size:13px}
.ctx-ready{font-size:13px;margin:10px 0 4px}
.ctx-group{margin-top:14px}
.ctx-group h4{margin:0 0 6px;font-size:13.5px}
.ctx-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.ctx-item{border:1px solid var(--line);border-radius:var(--r-box);padding:8px 10px;min-width:0}
.ctx-item.off{opacity:.72}
.ctx-text{font-size:13.5px;overflow-wrap:anywhere;white-space:pre-wrap}
.ctx-meta{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline;font-size:12px;color:var(--dim);margin-top:4px}
.ctx-meta a{color:inherit}
.ctx-tag{font-size:12px;color:var(--dim)}
.ctx-tag.warn{color:var(--st-failed)}
.ctx-acts{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:4px}
.ctx-acts button{font-size:12.5px;color:var(--dim);text-decoration:none}
.ctx-acts button:hover,.ctx-acts button:focus-visible{color:var(--ink);text-decoration:underline}
.ctx-edit{display:flex;flex-direction:column;gap:6px;margin-top:6px}
.ctx-edit textarea{width:100%;min-height:70px;box-sizing:border-box}
.ctx-src{margin-top:12px}
.ctx-src:first-child{margin-top:0}
.ctx-src-hd{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline;font-size:14px;font-weight:500;overflow-wrap:anywhere;margin-bottom:4px}
.ctx-why{font-size:12px;color:var(--dim);margin-top:2px}
.ctx-note{font-size:12.5px;color:var(--dim);margin-top:12px}
.menu-item.menu-check{flex-wrap:wrap;gap:0 12px}
.menu-item.menu-check::after{content:${JSON.stringify(T('Off'))};margin-inline-start:auto;font-weight:400;font-size:12.5px;color:var(--dim)}
.menu-item.menu-check[aria-checked=true]::after{content:${JSON.stringify(T('On'))};color:var(--st-completed)}
.menu-item.menu-check:disabled::after{content:none}
.menu-item:disabled{color:var(--dim);cursor:default}
.menu-item:disabled:hover{background:none}
.menu-item .menu-note{flex-basis:100%;font-size:12px;font-weight:400;color:var(--dim)}
`;
(() => { const s = document.createElement('style'); s.id = 'projctx-css'; s.textContent = PROJCTX_CSS; document.head.append(s); })();

// The knowledge groups in the order the sheet shows them.
const PROJCTX_GROUPS = ['current_direction', 'goals', 'confirmed_decisions', 'requirements', 'completed_work',
  'research', 'known_issues', 'open_questions'];
// What an override does, as the item says it.
const PROJCTX_OVERRIDE = {corrected: T('Corrected by you'), excluded: T('Excluded by you'), outdated: T('Marked outdated by you'),
  removed: T('Removed by you')};

// Returns the override of knowledge entry e ('' for none): corrected, excluded, outdated or removed.
function projCtxOverride(e){ return (e && typeof e.override === 'string') ? e.override : ''; }
// A link to source conversation or run (kind, id) titled text that closes the sheet (close) first.
function projCtxLink(link, text, close){
  if (!link) return el('span', null, text || '');
  const a = el('a', null, text || T('Open')); a.href = link; a.dataset.part = 'context-source-link';
  a.onclick = e => { e.preventDefault(); if (close) close(); const m = /^#(session|run)\/(.+)$/.exec(link); if (m) open(m[1], m[2]); };
  return a;
}

// ------------------------------------------------------------------ the project's sheet

// Opens project p's context sheet: the sharing switch with its hint, the readiness line, and the
// knowledge (GET /api/project/<pid>/context). Returns nothing.
function projCtxSheet(p){
  const {body, foot, close} = sheet(T('Project context: {name}', {name: p.name}));
  body.dataset.part = 'project-context';
  const st = {removed: false, more: {}};
  const done = el('button', null, T('Close')); done.type = 'button'; done.onclick = close; foot.append(done);
  // Reads the sheet's answer and draws it; a group's next page is added under it. Focus stays in the
  // sheet: on the same control when it is drawn again, else on the switch.
  const load = async () => {
    let r;
    try { r = await api('/api/project/' + encodeURIComponent(p.id) + '/context' + (st.removed ? '?removed=1' : '')); }
    catch (e) { r = {error: T('Could not reach Haskap.')}; }
    const a = document.activeElement, inside = body.contains(a) || a === document.body;
    const sel = a && body.contains(a) ? (a.id ? '#' + CSS.escape(a.id) : a.dataset.part ? '[data-part=' + a.dataset.part + ']' : '') : '';
    projCtxDraw(body, p, r, st, load, close);
    if (inside) { const f = (sel && body.querySelector(sel)) || body.querySelector('#share-context, button'); if (f) f.focus(); }
  };
  body.append(uiWorkingLine('div', T('Loading…')));
  load();
}
// Draws answer r (GET /api/project/<pid>/context) of project p into body; reload reads it again.
function projCtxDraw(body, p, r, st, reload, close){
  body.textContent = '';
  if (!r || r.error || !r.ok) { const e = el('div', 'problem', (r && r.error) || T('The project context could not be read.'));
    e.setAttribute('role', 'alert'); body.append(e); return; }
  // The switch: on by default; off stops the automatic use, keeps everything else.
  const lab = el('label', 'check ctx-switch'); const cb = el('input'); cb.type = 'checkbox'; cb.id = 'share-context';
  cb.checked = r.share_context !== false; cb.dataset.part = 'share-context';
  lab.append(cb, ' ' + T('Share context between conversations'));
  const hint = el('div', 'dim ctx-hint', T('Allow agents to use relevant information from other conversations in this project.'));
  hint.id = 'share-context-hint'; cb.setAttribute('aria-describedby', hint.id);
  cb.onchange = async () => { cb.disabled = true;
    const a = await post('/api/project/' + encodeURIComponent(p.id) + '/context', {share_context: cb.checked})
      .catch(() => ({error: T('Could not reach Haskap.')}));
    cb.disabled = false;
    if (!a.ok) { cb.checked = !cb.checked; announce(a.error || T('Not saved.')); return; }
    announce(cb.checked ? T('Context sharing on.') : T('Context sharing off.'));
    if (typeof projLoad === 'function') projLoad();
    reload(); };
  body.append(lab, hint);
  if (r.share_context === false) body.append(el('div', 'dim ctx-hint', T('Sharing is off. Agents do not use this project’s other conversations. Nothing was deleted.')));
  const rd = r.readiness || {};
  const ready = el('div', 'dim ctx-ready', T('Index: {state}', {state: rd.text || T('Ready')}));
  ready.dataset.part = 'context-readiness'; ready.dataset.state = rd.state || ''; body.append(ready);
  const k = r.knowledge || {};
  if (k.problem) { const e = el('div', 'problem', k.problem); body.append(e); }
  const groups = k.groups || {};
  let shown = 0;
  for (const g of PROJCTX_GROUPS) {
    const grp = groups[g]; if (!grp || !(grp.items || []).length) continue;
    shown += grp.items.length;
    const sec = el('section', 'ctx-group'); sec.dataset.part = 'knowledge-group'; sec.dataset.group = g;
    sec.append(el('h4', null, grp.label || g));
    const ul = el('ul', 'ctx-list');
    for (const e of grp.items) ul.append(projCtxRow(p, e, reload, close));
    sec.append(ul);
    const total = grp.total || grp.items.length, at = (grp.offset || 0) + grp.items.length;
    if (total > at) {
      const more = el('button', 'link small', T('Show more ({n})', {n: total - at})); more.type = 'button';
      more.onclick = async () => { more.disabled = true;
        const a = await api('/api/project/' + encodeURIComponent(p.id) + '/context?group=' + g + '&offset=' + at
          + (st.removed ? '&removed=1' : '')).catch(() => null);
        const next = a && a.knowledge && (a.knowledge.groups || {})[g];
        if (!next) { more.disabled = false; return; }
        for (const e of next.items || []) ul.append(projCtxRow(p, e, reload, close));
        const now = (next.offset || at) + (next.items || []).length;
        if (now >= (next.total || 0)) more.remove(); else { more.disabled = false; more.textContent = T('Show more ({n})', {n: next.total - now}); } };
      sec.append(more);
    }
    body.append(sec);
  }
  if (!shown) body.append(el('p', 'dim', T('Nothing is known about this project yet. Haskap adds what its conversations and runs record.')));
  const rm = el('button', 'link small', st.removed ? T('Hide removed items') : T('Show removed items')); rm.type = 'button';
  rm.dataset.part = 'knowledge-removed'; rm.onclick = () => { st.removed = !st.removed; reload(); };
  body.append(rm);
  body.append(el('div', 'ctx-note', T('Only conversations in this project are used. Ungrouped conversations, other projects and Trash are not. A change here does not change any conversation or run.')));
}
// One knowledge entry e of project p as a list row: its text, what it is and how sure, its source,
// and the actions on it. Returns the element.
function projCtxRow(p, e, reload, close){
  const li = el('li', 'ctx-item'); li.dataset.part = 'knowledge-item'; li.dataset.key = e.key || '';
  const ov = projCtxOverride(e);
  if (ov === 'excluded' || ov === 'removed' || e.current === false) li.classList.add('off');
  li.append(el('div', 'ctx-text', e.text || ''));
  if (ov === 'corrected' && e.original) li.append(el('div', 'ctx-why', T('Original: {text}', {text: e.original})));
  const meta = el('div', 'ctx-meta');
  meta.append(el('span', 'ctx-tag', [e.kind_label, e.status_label].filter(Boolean).join(', ')));
  if (e.current === false && ov !== 'outdated') meta.append(el('span', 'ctx-tag warn', T('Outdated')));
  if (ov) meta.append(el('span', 'ctx-tag', PROJCTX_OVERRIDE[ov] || ov));
  const src = e.source || {};
  if (src.title || src.link) meta.append(projCtxLink(src.link, src.title || T('Source'), close));
  if (src.ts) meta.append(el('span', null, whenText(src.ts)));
  li.append(meta);
  const acts = el('div', 'ctx-acts');
  // Sends one override and reads the sheet again; a refusal is said in the row.
  const act = async (action, text) => {
    const a = await post('/api/project/' + encodeURIComponent(p.id) + '/knowledge', {key: e.key, action, text: text || ''})
      .catch(() => ({error: T('Could not reach Haskap.')}));
    if (!a.ok) { const x = el('div', 'problem', a.error || T('Not saved.')); x.setAttribute('role', 'alert'); li.append(x); return false; }
    announce(T('Saved.')); reload(); return true;
  };
  const btn = (label, part, run) => { const b = el('button', 'link small', label); b.type = 'button'; b.dataset.part = part;
    b.onclick = run; acts.append(b); return b; };
  if (ov) btn(T('Restore'), 'knowledge-restore', () => act('restore'));
  else {
    btn(T('Correct'), 'knowledge-correct', () => projCtxCorrect(li, e, act));
    btn(T('Exclude'), 'knowledge-exclude', () => act('exclude'));
    if (e.current !== false) btn(T('Mark outdated'), 'knowledge-outdated', () => act('outdated'));
    btn(T('Remove'), 'knowledge-remove', () => act('remove'));
  }
  li.append(acts);
  return li;
}
// Opens the correction field in row li for entry e; Save sends act('correct', text).
function projCtxCorrect(li, e, act){
  if (li.querySelector('.ctx-edit')) return;
  const box = el('div', 'ctx-edit');
  const ta = el('textarea'); ta.maxLength = 1600; ta.value = e.text || ''; ta.setAttribute('aria-label', T('Corrected text'));
  const row = el('div', 'row');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = () => box.remove();
  const save = el('button', 'primary', T('Save correction')); save.type = 'button'; save.dataset.part = 'knowledge-save';
  save.onclick = async () => { save.disabled = true; if (!await act('correct', ta.value)) save.disabled = false; };
  row.append(cancel, save); box.append(ta, el('div', 'dim', T('Agents get your text instead of the original. The conversation stays as it is.')), row);
  li.append(box); ta.focus();
}

// ------------------------------------------------------------------ a conversation's switch

// The ⋯ menu item for conversation cid: "Use project context", on or off; not available outside a
// project or while the project does not share context. Returns the item, or null for a run.
function projCtxMenuItem(cid){
  const c = projMeta.byId.get(cid) || {};
  if (c.kind === 'run' || String(cid).startsWith('run-')) return null;
  const p = projById(c.project_id || '');
  const on = c.use_context !== false;
  const why = !p ? T('Not in a project') : p.share_context === false ? T('Sharing is off for this project') : '';
  return {id: 'menu-use-context', label: T('Use project context'), checked: !why && on, disabled: !!why, note: why,
    title: why || (on ? T('On: Haskap may use relevant information from other conversations in {name}.', {name: p.name})
      : T('Off: this conversation does not use other conversations of {name}.', {name: p.name})),
    run: async () => {
      const r = await post('/api/conversation/' + cid + '/context', {use_context: !on, kind: c.kind || 'session'})
        .catch(() => ({error: T('Could not reach Haskap.')}));
      await projLoad(); projToast(r.ok ? (!on ? T('Project context on for this conversation.') : T('Project context off for this conversation.'))
        : (r.error || T('Not saved.')));
    }};
}

// ------------------------------------------------------------------ under a reply

// The quiet line under Haskap reply that used other conversations of its project: "Used
// context from N project conversations.", which opens the sources (projCtxSources). cv is the reply's
// context_view. Returns the button, or null when nothing was used.
function projCtxUsed(cv){
  if (!cv || !(cv.sources || []).length) return null;
  const b = el('button', 'ctx-used', cv.label); b.type = 'button'; b.dataset.part = 'context-used';
  b.setAttribute('aria-haspopup', 'dialog');
  b.onclick = () => projCtxSources(cv);
  return b;
}
// What the source's state now is, as the sheet says it ('' while current).
const PROJCTX_NOW = {outdated: T('Outdated'), 'in Trash': T('In Trash'), deleted: T('Deleted'), 'moved to another project': T('Moved to another project'),
  'no longer shared': T('No longer shared')};
// Opens the sheet of what reply view cv used: each source conversation (its title as a link, its state
// now), and each item sent: what it is, how sure, the excerpt, and why it was chosen.
function projCtxSources(cv){
  const {body, foot, close} = sheet(T('Context used for this reply'));
  body.dataset.part = 'context-sources';
  body.append(el('p', 'dim', T('Haskap was given these items from other conversations in this project. They are reference data. Your messages in this conversation come first.')));
  for (const s of cv.sources) {
    const sec = el('section', 'ctx-src'); sec.dataset.part = 'context-source'; sec.dataset.now = s.now || '';
    const hd = el('div', 'ctx-src-hd'); hd.append(projCtxLink(s.link, s.title, close));
    if (PROJCTX_NOW[s.now]) hd.append(el('span', 'ctx-tag' + (s.now === 'outdated' ? '' : ' warn'), PROJCTX_NOW[s.now]));
    sec.append(hd);
    const ul = el('ul', 'ctx-list');
    for (const it of s.items || []) {
      const li = el('li', 'ctx-item' + (it.current === false ? ' off' : '')); li.dataset.part = 'context-item';
      const meta = el('div', 'ctx-meta'); meta.style.marginTop = '0';
      meta.append(el('span', 'ctx-tag', [it.kind_label, it.status_label].filter(Boolean).join(', ')));
      if (it.current === false) meta.append(el('span', 'ctx-tag warn', T('Outdated')));
      if (it.via === 'tool') meta.append(el('span', 'ctx-tag', T('Found by a project search')));
      li.append(meta);
      li.append(it.text ? el('div', 'ctx-text', it.text) : el('div', 'dim ctx-text', T('Not shown: the source was deleted.')));
      if (it.why) li.append(el('div', 'ctx-why', T('Why: {why}', {why: it.why})));
      ul.append(li);
    }
    sec.append(ul); body.append(sec);
  }
  const done = el('button', null, T('Close')); done.type = 'button'; done.onclick = close; foot.append(done);
}
