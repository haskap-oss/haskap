// harness/ui/page/library.js
// Purpose: The unified Library of run outputs, uploads and downloads, with storage management
//   (Haskap's workspaces on a line of their own), and each item's Use in a conversation
//   (page/library_picker.js).
// Used by: index.html navigation and renderLibrary, page/storage_settings.js (libraryRest).
const LIBRARY_CSS = `
.lib-page{width:100%}.lib-head{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:nowrap}.lib-head h2{margin:0}.lib-tools{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:nowrap;flex-shrink:0}.lib-tools input[type=search]{width:220px;min-width:0}.lib-segment{display:inline-flex;border:1px solid var(--line);border-radius:var(--r-ctl);overflow:hidden;background:var(--raised)}.lib-segment button{border:0;border-radius:0;min-height:34px;padding:5px 10px;background:transparent}.lib-segment button[aria-pressed=true]{background:var(--panel);color:var(--link)}.lib-segment button+button{border-inline-start:1px solid var(--line)}
.lib-selection{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px 12px;border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel)}.lib-selection span{font-size:13px}.lib-selection .lib-clear{margin-inline-start:auto}
.lib-content{display:grid;gap:18px}.lib-storage{display:flex;align-items:center;gap:8px 14px;flex-wrap:wrap;margin:0;padding:0;font-size:13px}.lib-storage .lib-other{color:var(--dim)}.lib-bar{height:3px;flex:1 1 140px;max-width:260px;border-radius:min(2px,var(--r-cap));background:var(--panel);overflow:hidden}.lib-bar>span{display:block;height:100%;background:var(--accent)}
.lib-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px}.lib-grid article{position:relative;border:1px solid var(--line);border-radius:var(--r-card);padding:10px;background:var(--raised);min-width:0}.lib-thumb{position:relative;height:138px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;background:var(--panel);border-radius:var(--r-box);overflow:hidden;margin-bottom:9px;color:var(--dim)}.lib-thumb img,.lib-thumb iframe{width:100%;height:100%;object-fit:contain;border:0;background:var(--panel)}.lib-file-icon{font-size:26px;line-height:1}.lib-file-type{font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase}.lib-card h3{font-size:14px;margin:0 0 5px;overflow-wrap:anywhere}.lib-meta{font-size:12px;color:var(--dim)}.lib-links{font-size:12.5px;margin-top:6px;display:grid;gap:3px}.lib-links a{color:var(--dim);text-decoration:none}.lib-links a:hover{color:var(--link);text-decoration:underline}.lib-use{margin-top:6px;padding:0;font-size:12.5px}
.lib-type-badge{position:absolute;inset-inline-end:7px;bottom:7px;padding:2px 5px;border-radius:var(--r-ctl);background:var(--raised);color:var(--dim);font-size:10px;font-weight:650}.lib-check{position:absolute;z-index:1;top:18px;inset-inline-start:18px;width:18px;height:18px;opacity:0}.lib-card:hover .lib-check,.lib-card:focus-within .lib-check,.lib-page.has-selection .lib-check{opacity:1}.lib-list{width:100%;border-collapse:collapse;background:var(--raised)}.lib-list th,.lib-list td{text-align:start;padding:11px 10px;border-bottom:1px solid var(--line-soft);font-size:13px;vertical-align:middle}.lib-list th{color:var(--dim);font-size:12px;font-weight:600}.lib-list tr{position:relative}.lib-list .lib-check{position:static;opacity:0}.lib-list tr:hover .lib-check,.lib-list tr:focus-within .lib-check,.lib-page.has-selection .lib-check{opacity:1}.lib-list .lib-select{width:30px}.lib-list .lib-name{min-width:220px;overflow-wrap:anywhere}.lib-list .lib-source{color:var(--dim)}.lib-empty{padding:30px 20px;text-align:center}.lib-empty h3{margin:0 0 6px}.lib-empty p{margin:0;color:var(--dim)}
@media(max-width:800px){.lib-head{align-items:flex-start;flex-wrap:wrap}.lib-tools{justify-content:flex-start;flex-wrap:wrap;width:100%;flex-shrink:1}.lib-tools input[type=search]{flex:1 1 220px}.lib-grid{grid-template-columns:repeat(auto-fill,minmax(170px,1fr))}.lib-list .lib-source{display:none}.lib-list th:nth-child(6){display:none}}
@media(max-width:390px){.lib-grid{grid-template-columns:1fr}.lib-list .lib-date{display:none}.lib-list th:nth-child(5){display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'library-css'; s.textContent = LIBRARY_CSS; document.head.append(s); })();
const libraryState = {search: '', sort: 'recent', view: 'grid', selected: new Set(), items: [], selection: null};
const libraryBytes = n => { if (n == null) return '0 B'; const units = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0, v = Number(n); while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; } return `${v >= 10 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`; };
function libraryDate(value){
  if (!value) return T('date not recorded');
  const seconds = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (seconds < 60) return T('just now');
  const spans = [[86400, n => plural(n, T('{n} day ago', {n}), T('{n} days ago', {n}))],
    [3600, n => plural(n, T('{n} hour ago', {n}), T('{n} hours ago', {n}))],
    [60, n => plural(n, T('{n} minute ago', {n}), T('{n} minutes ago', {n}))]];
  for (const [length, ago] of spans) {
    if (seconds >= length) return ago(Math.floor(seconds / length));
  }
  return new Date(value).toLocaleDateString(viewerLocale());
}
const libraryExactDate = value => value ? new Date(value).toLocaleString(viewerLocale()) : T('Date not recorded');

const LIBRARY_TYPE_ICONS = {archive: '▣', image: '▧', document: '▤', data: '▥', code: '‹›', cad: '⬡', other: '◇'};
const libraryTypeLabel = item => item.label || (item.name.includes('.') ? item.name.split('.').pop().slice(0, 8).toUpperCase() : T('FILE'));

// A file's card picture: its type. (A run file's preview was the old run page's, gone with it,
// M13 S4.)
function libraryThumb(item){
  const box = el('div', 'lib-thumb');
  box.append(libraryFileType(item)); return box;
}

function libraryFileType(item){
  const wrap = el('span', 'lib-file-type-wrap'), glyph = el('span', 'lib-file-icon', LIBRARY_TYPE_ICONS[item.family] || LIBRARY_TYPE_ICONS.other);
  glyph.setAttribute('aria-hidden', 'true');
  wrap.append(glyph, el('span', 'lib-file-type', libraryTypeLabel(item))); return wrap;
}

function libraryCheck(item){
  const check = el('input', 'lib-check'); check.type = 'checkbox'; check.checked = libraryState.selected.has(item.id);
  check.setAttribute('aria-label', T('Select {name}', {name: item.name}));
  check.onchange = () => { check.checked ? libraryState.selected.add(item.id) : libraryState.selected.delete(item.id); libraryUpdateSelection(); };
  return check;
}

function libraryLinks(item){
  const links = el('div', 'lib-links');
  for (const use of (item.uses || []).slice(0, 2)) {
    const a = el('a', null, use.title || use.kind || T('Open')); if (use.path) a.href = use.path;
    links.append(a);
  }
  return links;
}

function libraryCard(item){
  const card = el('article', 'lib-card'); card.dataset.item = item.id;
  card.append(libraryCheck(item), libraryThumb(item));
  const body = el('div', 'lib-body'), title = el('h3', null, item.name);
  const meta = el('div', 'lib-meta', `${libraryBytes(item.size)} · ${libraryDate(item.date)}`); meta.title = libraryExactDate(item.date);
  body.append(title, meta);
  if (item.active_run && item.active_run.length) body.append(el('p', 'warn-note', T('Used by active run: {runs}', {runs: item.active_run.join(', ')})));
  if (item.deleted) body.append(el('p', 'dim', T('File deleted')));
  body.append(libraryLinks(item), libraryUse(item)); card.append(body); return card;
}

// Use in a conversation: a new conversation with the item on its draft (page/library_picker.js),
// for a file still there.
function libraryUse(item){
  const b = el('button', 'link small lib-use', T('Use in a conversation')); b.type = 'button'; b.dataset.part = 'library-use';
  b.title = T('Start a new conversation with {name} attached', {name: item.name});
  b.hidden = !!item.deleted || typeof libraryUseInConversation !== 'function';
  b.onclick = () => libraryUseInConversation(item);
  return b;
}

function libraryRow(item){
  const row = el('tr'); row.dataset.item = item.id;
  const select = el('td', 'lib-select'); select.append(libraryCheck(item)); row.append(select);
  const name = el('td', 'lib-name', item.name), type = el('td', 'lib-type', libraryTypeLabel(item));
  const size = el('td', null, libraryBytes(item.size));
  const date = el('td', 'lib-date', libraryDate(item.date)); date.title = libraryExactDate(item.date);
  const source = el('td', 'lib-source'); source.append(libraryLinks(item));
  name.append(el('br'), libraryUse(item));
  row.append(name, type, size, date, source); return row;
}

function libraryStorage(storage){
  const box = el('section', 'lib-storage'); box.dataset.part = 'library-storage';
  const limit = Number(storage.limit_gb || 0), used = Number(storage.used || 0);
  const text = limit ? T('{used} used of {limit}', {used: libraryBytes(used), limit: libraryBytes(limit * 1024 ** 3)})
    : T('{used} used', {used: libraryBytes(used)}) + ' · ' + T('no limit');
  box.append(el('span', null, text));
  if (limit) {
    const bar = el('div', 'lib-bar'), fill = el('span'); bar.setAttribute('role', 'meter');
    bar.setAttribute('aria-label', T('Library storage used'));
    fill.style.width = Math.min(100, used / (limit * 1024 ** 3) * 100) + '%'; bar.append(fill); box.append(bar);
  }
  // Haskap's own workspaces (one per conversation) have their own line.
  const spaces = el('span', 'lib-other'), other = el('span', 'lib-other'); other.dataset.part = 'library-other'; box.append(other);
  libraryRest(d => {
    if (d.haskap_workspaces) { spaces.textContent = T('Haskap’s workspaces {size}', {size: libraryBytes(d.haskap_workspaces)}); other.before(spaces); } else spaces.remove();
    other.textContent = T('Other Haskap data {size}', {size: libraryBytes(d.other_haskap_data)});
  }, () => uiSay(other, T('Other Haskap data {size}', {size: '…'}), true),
  e => { other.textContent = T('Could not load storage use: {error}', {error: e}); });
  return box;
}

// How large Haskap's workspaces and its other data are: every file of every run is looked at for it, which
// takes seconds where many are kept. So the page is there first, one count goes on at a time, and what was
// counted is shown again at once; it is counted anew when it is older than LIBRARY_REST_MS.
// Inputs: got(data) shows a count, waits() that the first one goes on, failed(error) that there is none.
const LIBRARY_REST_MS = 60000;
let libraryCounted = null, libraryCounting = null;
function libraryRest(got, waits, failed){
  if (libraryCounted) got(libraryCounted.data); else waits();
  if (libraryCounted && Date.now() - libraryCounted.at < LIBRARY_REST_MS) return;
  libraryCounting = libraryCounting || api('/api/library/storage').then(data => { libraryCounted = {at: Date.now(), data}; return data; })
    .finally(() => { libraryCounting = null; });
  libraryCounting.then(got, e => { if (!libraryCounted) failed(e); });
}

// Count, confirm and delete the same visible files.
function librarySelectedItems(){
  return libraryState.items.filter(x => libraryState.selected.has(x.id));
}

function libraryUpdateSelection(){
  const selected = librarySelectedItems();
  const freed = selected.reduce((n, x) => n + x.size, 0), page = document.getElementById('library-page');
  if (page) page.classList.toggle('has-selection', selected.length > 0);
  if (!libraryState.selection) return;
  libraryState.selection.bar.hidden = !selected.length;
  libraryState.selection.text.textContent = T('{n} selected', {n: selected.length}) + ' · ' + libraryBytes(freed);
}

async function libraryDelete(){
  const items = librarySelectedItems();
  if (!items.length) return;
  const ids = items.map(x => x.id), freed = items.reduce((n, x) => n + x.size, 0);
  if (items.some(x => (x.active_run || []).length)) { announce(T('Files used by an active run cannot be deleted.')); return; }
  const ask = {n: ids.length, size: libraryBytes(freed)};
  if (!confirm(plural(ids.length, T('Delete {n} item permanently and free {size}?', ask), T('Delete {n} items permanently and free {size}?', ask)))) return;
  const out = await post('/api/library/delete', {ids}).catch(e => ({ok: false, error: String(e)}));
  if (!out.ok) { announce(out.error || T('Delete failed.')); return; }
  libraryState.selected.clear(); announce(T('Deleted. Freed {size}.', {size: libraryBytes(out.freed)})); await renderLibrary();
}

// The Library page's loading placeholder: the shared logo loader (index.html).
function libraryLoader(){
  return uiLogoLoader();
}

async function renderLibrary(){
  $('#thread').textContent = ''; $('#thread').classList.add('wide');
  $('#title').textContent = T('Library');
  const page = el('div', 'page libpage lib-page'); page.id = 'library-page'; page.dataset.part = 'library-page';
  const head = el('div', 'lib-head'), h = el('h2', null, T('Library')); h.id = 'library-heading'; h.tabIndex = -1;
  const tools = el('div', 'lib-tools'), search = el('input'); search.type = 'search'; search.value = libraryState.search;
  search.placeholder = T('Search Library'); search.setAttribute('aria-label', T('Search Library'));
  search.onchange = () => { libraryState.search = search.value; renderLibrary(); };
  const sort = el('div', 'lib-segment'); sort.setAttribute('role', 'group'); sort.setAttribute('aria-label', T('Sort Library'));
  for (const [value, label] of [['recent', T('Recent')], ['biggest', T('Biggest')]]) {
    const button = el('button', null, label); button.type = 'button'; button.dataset.sort = value;
    button.setAttribute('aria-pressed', String(libraryState.sort === value));
    button.onclick = () => { libraryState.sort = value; renderLibrary(); }; sort.append(button);
  }
  const toggle = el('div', 'lib-segment'); toggle.setAttribute('role', 'group'); toggle.setAttribute('aria-label', T('Library layout'));
  for (const [value, label, icon] of [['grid', T('Grid view'), '▦'], ['list', T('List view'), '☰']]) {
    const button = el('button', null, icon); button.type = 'button'; button.dataset.view = value; button.title = label;
    button.setAttribute('aria-label', label); button.setAttribute('aria-pressed', String(libraryState.view === value));
    button.onclick = () => { libraryState.view = value; renderLibrary(); }; toggle.append(button);
  }
  const upload = el('button', null, T('Upload')); upload.type = 'button'; upload.title = T('Upload files in a new conversation'); upload.onclick = () => open('none');
  tools.append(search, sort, toggle, upload); head.append(h, tools);
  const selection = el('div', 'lib-selection'); selection.hidden = true;
  const selectedText = el('span'), del = el('button', 'ghost small', T('Delete')); del.type = 'button'; del.onclick = libraryDelete;
  const clear = el('button', 'link small lib-clear', T('Clear')); clear.type = 'button';
  clear.onclick = () => { libraryState.selected.clear(); renderLibrary(); };
  selection.append(selectedText, del, clear); libraryState.selection = {bar: selection, text: selectedText};
  const content = el('div', 'lib-content'), loading = uiLoading(content, libraryLoader());
  page.append(head, selection, content); $('#thread').append(page);
  let data;
  try {
    const q = new URLSearchParams({search: libraryState.search, sort: libraryState.sort});
    data = await api('/api/library/items?' + q);
  } catch (e) {
    await loading.error(T('Could not load Library. {error}', {error: e}), () => renderLibrary()); return;
  }
  // A slower search must not replace the current page's selection.
  if (!document.contains(page)) return;
  const rows = data.items || [];
  const items = view.kind === 'library' && view.id ? rows.filter(item => item.id === view.id) : rows;
  libraryState.items = items;
  const visible = new Set(items.map(item => item.id));
  for (const id of libraryState.selected) if (!visible.has(id)) libraryState.selected.delete(id);
  const loaded = el('div', 'lib-content ui-loaded'); loaded.append(libraryStorage(data.storage || {}));
  if (!items.length) {
    const empty = el('section', 'pcard lib-empty');
    empty.append(el('h3', null, libraryState.search ? T('No matching files') : T('Your Library is empty')),
      el('p', null, libraryState.search ? T('Try a different name, run, conversation or project.') : T('Run outputs, uploads and downloads will appear here.')));
    loaded.append(empty);
  } else if (libraryState.view === 'grid') {
    const list = el('div', 'lib-grid'); list.dataset.part = 'library-items';
    for (const item of items) list.append(libraryCard(item)); loaded.append(list);
  } else {
    const table = el('table', 'lib-list'); table.dataset.part = 'library-items';
    const headRow = el('tr'); for (const label of ['', T('Name'), T('Type'), T('Size'), T('Date'), T('Source')]) headRow.append(el('th', null, label));
    const head = el('thead'); head.append(headRow); const body = el('tbody');
    for (const item of items) body.append(libraryRow(item)); table.append(head, body); loaded.append(table);
  }
  await loading.swap(loaded);
  libraryUpdateSelection(); h.focus({preventScroll: true});
}
