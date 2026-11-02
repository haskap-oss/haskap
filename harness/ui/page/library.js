// harness/ui/page/library.js
// Purpose: The unified Library of run outputs, uploads and downloads, with storage management.
// Used by: index.html navigation and renderLibrary.
const LIBRARY_CSS = `
.lib-page{width:100%}.lib-head{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:nowrap}.lib-head h2{margin:0}.lib-tools{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:nowrap;flex-shrink:0}.lib-tools input[type=search]{width:220px;min-width:0}.lib-segment{display:inline-flex;border:1px solid var(--line);border-radius:var(--r-ctl);overflow:hidden;background:var(--raised)}.lib-segment button{border:0;border-radius:0;min-height:34px;padding:5px 10px;background:transparent}.lib-segment button[aria-pressed=true]{background:var(--panel);color:var(--link)}.lib-segment button+button{border-left:1px solid var(--line)}
.lib-selection{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px 12px;border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel)}.lib-selection span{font-size:13px}.lib-selection .lib-clear{margin-left:auto}
.lib-content{display:grid;gap:18px}.lib-storage{display:flex;align-items:center;gap:8px 14px;flex-wrap:wrap;margin:0;padding:0;font-size:13px}.lib-storage .lib-other{color:var(--dim)}.lib-bar{height:3px;flex:1 1 140px;max-width:260px;border-radius:2px;background:var(--panel);overflow:hidden}.lib-bar>span{display:block;height:100%;background:var(--accent)}
.lib-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px}.lib-grid article{position:relative;border:1px solid var(--line);border-radius:var(--r-card);padding:10px;background:var(--raised);min-width:0}.lib-thumb{position:relative;height:138px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;background:var(--panel);border-radius:var(--r-box);overflow:hidden;margin-bottom:9px;color:var(--dim)}.lib-thumb img,.lib-thumb iframe{width:100%;height:100%;object-fit:contain;border:0;background:var(--panel)}.lib-file-icon{font-size:26px;line-height:1}.lib-file-type{font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase}.lib-card h3{font-size:14px;margin:0 0 5px;overflow-wrap:anywhere}.lib-meta{font-size:12px;color:var(--dim)}.lib-links{font-size:12.5px;margin-top:6px;display:grid;gap:3px}.lib-links a{color:var(--dim);text-decoration:none}.lib-links a:hover{color:var(--link);text-decoration:underline}
.lib-type-badge{position:absolute;right:7px;bottom:7px;padding:2px 5px;border-radius:var(--r-ctl);background:var(--raised);color:var(--dim);font-size:10px;font-weight:650}.lib-check{position:absolute;z-index:1;top:18px;left:18px;width:18px;height:18px;opacity:0}.lib-card:hover .lib-check,.lib-card:focus-within .lib-check,.lib-page.has-selection .lib-check{opacity:1}.lib-list{width:100%;border-collapse:collapse;background:var(--raised)}.lib-list th,.lib-list td{text-align:left;padding:11px 10px;border-bottom:1px solid var(--line-soft);font-size:13px;vertical-align:middle}.lib-list th{color:var(--dim);font-size:12px;font-weight:600}.lib-list tr{position:relative}.lib-list .lib-check{position:static;opacity:0}.lib-list tr:hover .lib-check,.lib-list tr:focus-within .lib-check,.lib-page.has-selection .lib-check{opacity:1}.lib-list .lib-select{width:30px}.lib-list .lib-name{min-width:220px;overflow-wrap:anywhere}.lib-list .lib-source{color:var(--dim)}.lib-empty{padding:30px 20px;text-align:center}.lib-empty h3{margin:0 0 6px}.lib-empty p{margin:0;color:var(--dim)}
@media(max-width:800px){.lib-head{align-items:flex-start;flex-wrap:wrap}.lib-tools{justify-content:flex-start;flex-wrap:wrap;width:100%;flex-shrink:1}.lib-tools input[type=search]{flex:1 1 220px}.lib-grid{grid-template-columns:repeat(auto-fill,minmax(170px,1fr))}.lib-list .lib-source{display:none}.lib-list th:nth-child(6){display:none}}
@media(max-width:390px){.lib-grid{grid-template-columns:1fr}.lib-list .lib-date{display:none}.lib-list th:nth-child(5){display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'library-css'; s.textContent = LIBRARY_CSS; document.head.append(s); })();
const libraryState = {search: '', sort: 'recent', view: 'grid', selected: new Set(), items: [], selection: null};
const libraryBytes = n => { if (n == null) return '0 B'; const units = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0, v = Number(n); while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; } return `${v >= 10 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`; };
function libraryDate(value){
  if (!value) return 'date not recorded';
  const seconds = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  const spans = [[86400, 'day'], [3600, 'hour'], [60, 'minute']];
  for (const [length, label] of spans) {
    if (seconds >= length) { const n = Math.floor(seconds / length); return `${n} ${label}${n === 1 ? '' : 's'} ago`; }
  }
  return new Date(value).toLocaleDateString();
}
const libraryExactDate = value => value ? new Date(value).toLocaleString() : 'Date not recorded';

function libraryPreviewUrl(item){
  const use = (item.uses || []).find(u => u.artifact && u.run_id);
  return use ? `/api/run/${encodeURIComponent(use.run_id)}/preview-content?artifact=${encodeURIComponent(use.artifact)}&version=${use.version || 1}` : '';
}

const LIBRARY_TYPE_ICONS = {archive: '▣', image: '▧', document: '▤', data: '▥', code: '‹›', cad: '⬡', other: '◇'};
const libraryTypeLabel = item => item.label || (item.name.includes('.') ? item.name.split('.').pop().slice(0, 8).toUpperCase() : 'FILE');

function libraryThumb(item){
  const box = el('div', 'lib-thumb'), url = libraryPreviewUrl(item);
  if (url && /\.(png|jpe?g|gif|webp|svg)$/i.test(item.name)) {
    const img = el('img'); img.loading = 'lazy'; img.alt = item.name; img.src = url;
    img.onerror = () => { img.remove(); box.replaceChildren(libraryFileType(item)); };
    box.append(img, el('span', 'lib-type-badge', libraryTypeLabel(item))); return box;
  }
  if (url && /\.pdf$/i.test(item.name)) {
    const frame = el('iframe'); frame.loading = 'lazy'; frame.title = item.name; frame.src = url;
    frame.onerror = () => { frame.remove(); box.replaceChildren(libraryFileType(item)); };
    box.append(frame, el('span', 'lib-type-badge', libraryTypeLabel(item))); return box;
  }
  box.append(libraryFileType(item)); return box;
}

function libraryFileType(item){
  const wrap = el('span', 'lib-file-type-wrap'), glyph = el('span', 'lib-file-icon', LIBRARY_TYPE_ICONS[item.family] || LIBRARY_TYPE_ICONS.other);
  glyph.setAttribute('aria-hidden', 'true');
  wrap.append(glyph, el('span', 'lib-file-type', libraryTypeLabel(item))); return wrap;
}

function libraryCheck(item){
  const check = el('input', 'lib-check'); check.type = 'checkbox'; check.checked = libraryState.selected.has(item.id);
  check.setAttribute('aria-label', `Select ${item.name}`);
  check.onchange = () => { check.checked ? libraryState.selected.add(item.id) : libraryState.selected.delete(item.id); libraryUpdateSelection(); };
  return check;
}

function libraryLinks(item){
  const links = el('div', 'lib-links');
  for (const use of (item.uses || []).slice(0, 2)) {
    const a = el('a', null, use.title || use.kind || 'Open'); if (use.path) a.href = use.path;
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
  if (item.active_run && item.active_run.length) body.append(el('p', 'warn-note', 'Used by active run: ' + item.active_run.join(', ')));
  if (item.deleted) body.append(el('p', 'dim', 'File deleted'));
  body.append(libraryLinks(item)); card.append(body); return card;
}

function libraryRow(item){
  const row = el('tr'); row.dataset.item = item.id;
  const select = el('td', 'lib-select'); select.append(libraryCheck(item)); row.append(select);
  const name = el('td', 'lib-name', item.name), type = el('td', 'lib-type', libraryTypeLabel(item));
  const size = el('td', null, libraryBytes(item.size));
  const date = el('td', 'lib-date', libraryDate(item.date)); date.title = libraryExactDate(item.date);
  const source = el('td', 'lib-source'); source.append(libraryLinks(item));
  row.append(name, type, size, date, source); return row;
}

function libraryStorage(storage){
  const box = el('section', 'lib-storage'); box.dataset.part = 'library-storage';
  const limit = Number(storage.limit_gb || 0), used = Number(storage.used || 0);
  const text = limit ? `${libraryBytes(used)} used of ${libraryBytes(limit * 1024 ** 3)}` : `${libraryBytes(used)} used · no limit`;
  box.append(el('span', null, text));
  if (limit) {
    const bar = el('div', 'lib-bar'), fill = el('span'); bar.setAttribute('role', 'meter');
    bar.setAttribute('aria-label', 'Library storage used');
    fill.style.width = Math.min(100, used / (limit * 1024 ** 3) * 100) + '%'; bar.append(fill); box.append(bar);
  }
  box.append(el('span', 'lib-other', 'Other Haskap data ' + libraryBytes(storage.other_haskap_data)));
  return box;
}

function libraryUpdateSelection(){
  const selected = libraryState.items.filter(x => libraryState.selected.has(x.id));
  const freed = selected.reduce((n, x) => n + x.size, 0), page = document.getElementById('library-page');
  if (page) page.classList.toggle('has-selection', selected.length > 0);
  if (!libraryState.selection) return;
  libraryState.selection.bar.hidden = !selected.length;
  libraryState.selection.text.textContent = `${selected.length} selected · ${libraryBytes(freed)}`;
}

async function libraryDelete(){
  const ids = [...libraryState.selected]; if (!ids.length) return;
  const items = libraryState.items.filter(x => ids.includes(x.id)), freed = items.reduce((n, x) => n + x.size, 0);
  if (items.some(x => (x.active_run || []).length)) { announce('Files used by an active run cannot be deleted.'); return; }
  if (!confirm(`Delete ${ids.length} item${ids.length === 1 ? '' : 's'} permanently and free ${libraryBytes(freed)}?`)) return;
  const out = await post('/api/library/delete', {ids}).catch(e => ({ok: false, error: String(e)}));
  if (!out.ok) { announce(out.error || 'Delete failed.'); return; }
  libraryState.selected.clear(); announce(`Deleted. Freed ${libraryBytes(out.freed)}.`); await renderLibrary();
}

function librarySkeleton(){
  const box = el('div', 'lib-content'); box.dataset.part = 'loading-skeleton'; box.setAttribute('aria-label', 'Loading');
  const storage = libraryStorage({}); for (const span of storage.querySelectorAll('span')) { span.textContent = ''; span.append(uiSkeletonLines(1)); }
  box.append(storage);
  const count = Math.max(1, libraryState.items.length || 6);
  if (libraryState.view === 'grid') {
    const grid = el('div', 'lib-grid');
    for (let i = 0; i < count; i++) {
      const card = libraryCard({id: 'loading-' + i, name: '', size: 0, date: '', uses: []}); card.setAttribute('aria-hidden', 'true');
      for (const part of card.querySelectorAll('.lib-thumb,h3,.lib-meta,.lib-links')) { part.textContent = ''; part.append(uiSkeletonLines(part.classList.contains('lib-thumb') ? 1 : 2)); }
      grid.append(card);
    }
    box.append(grid);
  } else {
    const table = el('table', 'lib-list'), head = el('thead'), headRow = el('tr'), body = el('tbody');
    for (const label of ['', 'Name', 'Type', 'Size', 'Date', 'Source']) headRow.append(el('th', null, label));
    head.append(headRow);
    for (let i = 0; i < count; i++) {
      const row = libraryRow({id: 'loading-' + i, name: '', size: 0, date: '', uses: []});
      for (const cell of row.querySelectorAll('td:not(.lib-select)')) { cell.textContent = ''; cell.append(uiSkeletonLines(1)); }
      body.append(row);
    }
    table.append(head, body); box.append(table);
  }
  return box;
}

async function renderLibrary(){
  $('#thread').textContent = ''; $('#thread').classList.add('wide');
  $('#title').textContent = 'Library';
  const page = el('div', 'page libpage lib-page'); page.id = 'library-page'; page.dataset.part = 'library-page';
  const back = el('button', 'ghost back', '← ' + backLabel()); back.type = 'button'; back.id = 'library-back'; back.onclick = backToWork;
  const head = el('div', 'lib-head'), h = el('h2', null, 'Library'); h.id = 'library-heading'; h.tabIndex = -1;
  const tools = el('div', 'lib-tools'), search = el('input'); search.type = 'search'; search.value = libraryState.search;
  search.placeholder = 'Search Library'; search.setAttribute('aria-label', 'Search Library');
  search.onchange = () => { libraryState.search = search.value; renderLibrary(); };
  const sort = el('div', 'lib-segment'); sort.setAttribute('role', 'group'); sort.setAttribute('aria-label', 'Sort Library');
  for (const [value, label] of [['recent', 'Recent'], ['biggest', 'Biggest']]) {
    const button = el('button', null, label); button.type = 'button'; button.dataset.sort = value;
    button.setAttribute('aria-pressed', String(libraryState.sort === value));
    button.onclick = () => { libraryState.sort = value; renderLibrary(); }; sort.append(button);
  }
  const toggle = el('div', 'lib-segment'); toggle.setAttribute('role', 'group'); toggle.setAttribute('aria-label', 'Library layout');
  for (const [value, label, icon] of [['grid', 'Grid view', '▦'], ['list', 'List view', '☰']]) {
    const button = el('button', null, icon); button.type = 'button'; button.dataset.view = value; button.title = label;
    button.setAttribute('aria-label', label); button.setAttribute('aria-pressed', String(libraryState.view === value));
    button.onclick = () => { libraryState.view = value; renderLibrary(); }; toggle.append(button);
  }
  const upload = el('button', null, 'Upload'); upload.type = 'button'; upload.title = 'Upload files in a new conversation'; upload.onclick = () => open('none');
  tools.append(search, sort, toggle, upload); head.append(h, tools);
  const selection = el('div', 'lib-selection'); selection.hidden = true;
  const selectedText = el('span'), del = el('button', 'ghost small', 'Delete'); del.type = 'button'; del.onclick = libraryDelete;
  const clear = el('button', 'link small lib-clear', 'Clear'); clear.type = 'button';
  clear.onclick = () => { libraryState.selected.clear(); renderLibrary(); };
  selection.append(selectedText, del, clear); libraryState.selection = {bar: selection, text: selectedText};
  const content = el('div', 'lib-content'), loading = uiLoading(content, librarySkeleton());
  page.append(back, head, selection, content); $('#thread').append(page);
  let data;
  try {
    const q = new URLSearchParams({search: libraryState.search, sort: libraryState.sort});
    data = await api('/api/library/items?' + q);
  } catch (e) {
    await loading.error('Could not load Library. ' + e, () => renderLibrary()); return;
  }
  libraryState.items = data.items || [];
  const items = view.kind === 'library' && view.id
    ? libraryState.items.filter(item => item.id === view.id) : libraryState.items;
  const loaded = el('div', 'lib-content ui-loaded'); loaded.append(libraryStorage(data.storage || {}));
  if (!items.length) {
    const empty = el('section', 'pcard lib-empty');
    empty.append(el('h3', null, libraryState.search ? 'No matching files' : 'Your Library is empty'),
      el('p', null, libraryState.search ? 'Try a different name, run, conversation or project.' : 'Run outputs, uploads and downloads will appear here.'));
    loaded.append(empty);
  } else if (libraryState.view === 'grid') {
    const list = el('div', 'lib-grid'); list.dataset.part = 'library-items';
    for (const item of items) list.append(libraryCard(item)); loaded.append(list);
  } else {
    const table = el('table', 'lib-list'); table.dataset.part = 'library-items';
    const headRow = el('tr'); for (const label of ['', 'Name', 'Type', 'Size', 'Date', 'Source']) headRow.append(el('th', null, label));
    const head = el('thead'); head.append(headRow); const body = el('tbody');
    for (const item of items) body.append(libraryRow(item)); table.append(head, body); loaded.append(table);
  }
  await loading.swap(loaded);
  libraryUpdateSelection(); h.focus({preventScroll: true});
}
