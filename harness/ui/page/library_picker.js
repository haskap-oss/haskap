// harness/ui/page/library_picker.js
// Purpose: Handing Library items to a conversation: the From Library picker (search, a kind and a
//   date filter, several chosen at once, each item with its kind and size), the chips of the
//   items a draft carries (beside its attached files, each with Remove), and "Use in a
//   conversation" from the Library page (a new conversation's draft with the item on it).
// Used by: index.html (the chat box's attach menu, its files row, Send), page/library.js (each
//   item's Use in a conversation), page/composer.js (the attach menu it opens).
//
// A draft keeps its Library items as {id, name, kind_name, size} in drafts (index.html), beside
// its files; Send gives their ids as "library" (POST /api/agents/planner, /api/agents/c/<id>/say,
// harness.ui.agents_routes), and the conversation holds them for its next run: each step whose
// entry takes an item's kind is given a read-only copy (harness.record.library_inputs).

const LIBPICK_CSS = `
#library-picker{width:min(640px,calc(100vw - 32px));max-height:min(80vh,720px);padding:0;border:1px solid var(--line);border-radius:var(--r-card);
  background:var(--raised);color:var(--ink);box-shadow:var(--shadow-md)}
#library-picker::backdrop{background:color-mix(in srgb,#000 40%,transparent)}
#library-picker[open]{display:flex;flex-direction:column}
.lp-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px 6px}
.lp-head h2{margin:0;font-size:16px}
.lp-tools{display:flex;flex-wrap:wrap;gap:8px;padding:6px 16px 10px;border-bottom:1px solid var(--line-soft)}
.lp-tools input[type=search]{flex:1 1 200px;width:auto;min-width:0}
.lp-tools select{flex:0 1 auto;width:auto;min-width:0}
@media (max-width:520px){.lp-tools select{flex:1 1 40%}}
.lp-list{list-style:none;margin:0;padding:6px 8px;overflow:auto;flex:1 1 auto;min-height:120px}
.lp-item{display:grid;grid-template-columns:20px minmax(0,1fr);gap:10px;align-items:start;padding:8px;border-radius:min(8px,var(--r-cap));cursor:pointer}
.lp-item:hover{background:color-mix(in srgb,var(--accent-soft) 55%,transparent)}
.lp-item input{margin-top:3px}
.lp-name{font-size:14px;overflow-wrap:anywhere}
.lp-meta{font-size:12.5px;color:var(--dim)}
.lp-empty{padding:24px 12px;text-align:center;color:var(--dim);font-size:13px}
.lp-foot{display:flex;align-items:center;gap:8px;padding:10px 16px;border-top:1px solid var(--line-soft)}
.lp-foot .lp-count{margin-inline-end:auto;font-size:13px;color:var(--dim)}
.file.lib-chip .fstate{color:var(--dim)}
`;
(() => { const s = document.createElement('style'); s.id = 'library-picker-css'; s.textContent = LIBPICK_CSS; document.head.append(s); })();

// The date filter's choices: [value, words, days back (null: any time)].
const LIBPICK_DATES = [['any', T('Any time'), null], ['day', T('Today'), 1], ['week', T('Past week'), 7], ['month', T('Past month'), 31], ['year', T('Past year'), 366]];
const libpickBytes = n => (typeof libraryBytes === 'function' ? libraryBytes(n) : (n || 0) + ' B');
const libpickDate = d => (typeof libraryDate === 'function' ? libraryDate(d) : (d || ''));
// What an item is, in one line: "PDF · 2.1 MB · 3 days ago".
const libpickMeta = it => [it.input_kind_name || it.kind_name || it.label || T('File'), libpickBytes(it.size), it.date ? libpickDate(it.date) : ''].filter(Boolean).join(' · ');

// Opens the From Library picker. onPick(items) gets the items chosen ({id, name, kind_name, size}),
// once, when Add is pressed; already lists ids already on the draft (shown chosen).
async function libraryPickerOpen(onPick, already){
  let dlg = document.getElementById('library-picker');
  if (dlg) dlg.remove();
  dlg = el('dialog'); dlg.id = 'library-picker'; dlg.dataset.part = 'library-picker'; dlg.setAttribute('aria-labelledby', 'library-picker-title');
  const head = el('div', 'lp-head'), h = el('h2', null, T('From Library')); h.id = 'library-picker-title';
  const x = el('button', 'icon ghost', '✕'); x.type = 'button'; x.setAttribute('aria-label', T('Close')); x.onclick = () => dlg.close();
  head.append(h, x);
  const tools = el('div', 'lp-tools');
  const search = el('input'); search.type = 'search'; search.placeholder = T('Search Library'); search.setAttribute('aria-label', T('Search Library'));
  search.dataset.part = 'library-picker-search';
  const kind = el('select'); kind.setAttribute('aria-label', T('Kind')); kind.dataset.part = 'library-picker-kind';
  const date = el('select'); date.setAttribute('aria-label', T('Date')); date.dataset.part = 'library-picker-date';
  for (const [v, w] of LIBPICK_DATES) { const o = el('option', null, w); o.value = v; date.append(o); }
  tools.append(search, kind, date);
  const list = el('ul', 'lp-list'); list.dataset.part = 'library-picker-items'; list.setAttribute('aria-label', T('Library items'));
  const foot = el('div', 'lp-foot'), count = el('span', 'lp-count');
  const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.onclick = () => dlg.close();
  const add = el('button', 'primary', T('Add')); add.type = 'button'; add.dataset.part = 'library-picker-add';
  foot.append(count, cancel, add);
  dlg.append(head, tools, list, foot); document.body.append(dlg);
  dlg.addEventListener('close', () => dlg.remove());
  const chosen = new Map();
  let items = [];
  const said = () => { count.textContent = chosen.size ? T('{n} chosen', {n: chosen.size}) : T('Choose one or more'); add.disabled = !chosen.size;
    add.textContent = chosen.size > 1 ? T('Add {n}', {n: chosen.size}) : T('Add'); };
  const draw = () => {
    list.textContent = '';
    const needle = search.value.trim().toLowerCase(), k = kind.value, back = (LIBPICK_DATES.find(d => d[0] === date.value) || [])[2];
    const shown = items.filter(it => {
      if (k && (it.input_kind_name || '') !== k) return false;
      if (back != null && (!it.date || (Date.now() - new Date(it.date).getTime()) / 86400000 > back)) return false;
      if (!needle) return true;
      const hay = [it.name, it.input_kind_name, it.label, ...(it.uses || []).map(u => u.title || '')].join(' ').toLowerCase();
      return needle.split(/\s+/).every(w => hay.includes(w));
    });
    if (!shown.length) { const li = el('li', 'lp-empty', items.length ? T('Nothing matches. Try other words, or another kind or date.') : T('Your Library is empty. Run outputs, uploads and downloads appear here.'));
      li.dataset.part = 'library-picker-empty'; list.append(li); }
    for (const it of shown) {
      const li = el('li'); const lab = el('label', 'lp-item'); lab.dataset.item = it.id; lab.dataset.part = 'library-picker-item';
      const cb = el('input'); cb.type = 'checkbox'; cb.checked = chosen.has(it.id); cb.disabled = (already || []).includes(it.id);
      if (cb.disabled) cb.checked = true;
      cb.onchange = () => { if (cb.checked) chosen.set(it.id, {id: it.id, name: it.name, kind_name: it.input_kind_name || it.label || 'File', size: it.size}); else chosen.delete(it.id); said(); };
      const words = el('span'); words.append(el('div', 'lp-name', it.name), el('div', 'lp-meta', cb.disabled ? T('{meta} · already added', {meta: libpickMeta(it)}) : libpickMeta(it)));
      lab.append(cb, words); li.append(lab); list.append(li);
    }
  };
  search.oninput = draw; kind.onchange = draw; date.onchange = draw;
  add.onclick = () => { const out = [...chosen.values()]; dlg.close(); if (out.length) onPick(out); };
  said();
  const wait = el('li'); wait.append(uiAreaLoader()); list.append(wait);
  dlg.showModal(); search.focus();
  try {
    const data = await api('/api/library/items?' + new URLSearchParams({sort: 'recent'}));
    // Only files there now (a deleted one cannot be handed to a run).
    items = (data.items || []).filter(it => !it.deleted);
  } catch (e) {
    list.textContent = ''; list.append(el('li', 'lp-empty', T('Could not load your Library. {error}', {error: e}))); return;
  }
  const kinds = [...new Set(items.map(it => it.input_kind_name || '').filter(Boolean))].sort();
  kind.textContent = ''; const all = el('option', null, T('All kinds')); all.value = ''; kind.append(all);
  for (const k of kinds) { const o = el('option', null, k); o.value = k; kind.append(o); }
  draw();
}

// ------------------------------------------------------------ a draft's Library items

// The Library items the draft at where carries: [{id, name, kind_name, size}].
function draftLibrary(where){ return ((drafts.get(where) || {}).library || []).filter(x => x && x.id); }
// Sets the draft's Library items; clears a draft left with nothing.
function setDraftLibrary(where, items){
  const d = drafts.get(where) || {};
  if (!items.length && !d.text && !(d.files || []).length) { drafts.clear(where); return; }
  drafts.set(where, {...d, library: items});
}
// Adds items to the draft at where (each once), then redraws the files row.
function addDraftLibrary(where, items){
  const have = draftLibrary(where), ids = new Set(have.map(x => x.id));
  setDraftLibrary(where, [...have, ...items.filter(x => !ids.has(x.id))]);
  if (typeof drawFiles === 'function') drawFiles();
  if (typeof updateComposer === 'function') updateComposer();
}
// Takes the items sent (ids) off the draft at where.
function clearDraftLibrary(where, ids){
  setDraftLibrary(where, draftLibrary(where).filter(x => !(ids || []).includes(x.id)));
}
// Opens the picker for the draft open now; what is chosen becomes chips on it.
function libraryPickForDraft(){
  const where = whereNow();
  libraryPickerOpen(items => { addDraftLibrary(where, items); announce(items.length === 1 ? T('Added {name} from your Library.', {name: items[0].name}) : T('Added {n} items from your Library.', {n: items.length}));
    const i = document.getElementById('input'); if (i) i.focus(); }, draftLibrary(where).map(x => x.id));
}
// Appends the chips of the draft's Library items to the files row box (index.html drawFiles).
function drawLibraryChips(box, where){
  for (const it of draftLibrary(where)) {
    const row = el('div', 'file lib-chip'); row.dataset.part = 'library-chip'; row.dataset.item = it.id;
    row.append(el('span', 'fname', it.name), el('span', 'fstate', [it.kind_name, libpickBytes(it.size), T('from your Library')].filter(Boolean).join(' · ')), el('span', 'spacer'));
    const rm = el('button', 'icon ghost', '✕'); rm.type = 'button'; rm.setAttribute('aria-label', T('Remove {name}', {name: it.name})); rm.title = T('Remove before sending');
    rm.onclick = () => { clearDraftLibrary(where, [it.id]); drawFiles(); updateComposer(); const i = document.getElementById('input'); if (i) i.focus(); };
    row.append(rm); box.append(row);
  }
}
// Use in a conversation (the Library page): a new conversation, its draft carrying item.
function libraryUseInConversation(item){
  addDraftLibrary('new', [{id: item.id, name: item.name, kind_name: item.input_kind_name || item.label || 'File', size: item.size}]);
  open('none');
  // Once the new conversation's page is drawn: the chip, and the box to say what to do with it.
  setTimeout(() => { drawFiles(); updateComposer(); const i = document.getElementById('input'); if (i) i.focus(); }, 150);
  announce(T('New conversation with {name} from your Library. Say what to do with it.', {name: item.name}));
}
