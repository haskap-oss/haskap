// harness/ui/page/memory.js
// Purpose: Settings > Memory: memory for new projects (On | Off: what a project Haskap has not
//   seen starts with; projects already listed keep their own), what guests get from memory,
//   which kinds of fact are kept (Kept | Not kept each); then every project Haskap knows (not
//   only the window's), with "Everywhere" (notes for every project, given to each one with
//   memory on) first, searched, sorted and shown a page at a time with Show more (so a hundred
//   projects and more work): each row its name, folder, memory files (facts.md, decisions.md,
//   notes.md, built from the facts), when it was last used and its own On | Off ("Same as new
//   projects" while it never chose). Every choice on this page says its state in words, and its
//   title what choosing it does (setOnOff); none is a bare switch. A file opens in a pop-up
//   rendered as Markdown (Edit facts lists each fact with Edit, Delete and Still true); a row
//   opens the project's pop-up with its files, its On | Off and Forget this project.
//   Remember something adds a note to a project or everywhere; Forget everything asks in the
//   page first. Also the switch on Haskap conversation ("Use project memory here") and the start
//   forms' "Don't use memory for this run" box (memoryRunBox).
// Used by: index.html renderSettings (drawMemorySettings), page/plan.js (memoryRunBox),
//   page/new_planner.js (memoryConversationSwitch); reads GET /api/memory and
//   /api/memory/projects, and saves with POST /api/memory/... (harness.ui.memory_routes,
//   harness.memory).

const MEMORY_CSS = `
.mem-facts{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.mem-fact{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;background:var(--raised)}
.mem-fact[data-stale="1"]{border-style:dashed}
.mem-fact p{margin:0 0 4px}
.mem-fact small{display:block;color:var(--dim);font-size:12.5px}
.mem-fact .mem-tag{display:inline-block;font-size:12px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:0 8px;margin-right:6px;color:var(--dim)}
.mem-fact .mem-tag.stale{color:var(--st-warning);border-color:currentColor}
.mem-fact .mem-actions{display:flex;gap:8px;margin-top:6px;flex-wrap:wrap}
.mem-fact textarea,.mem-add textarea{width:100%;min-height:3.2em;box-sizing:border-box}
.mem-run{display:flex;gap:8px;align-items:flex-start;margin:6px 0}
.mem-run small{display:block;color:var(--dim)}
.mem-tools{gap:10px}
.mem-tools input[type=search]{flex:1 1 160px;min-width:0;min-height:36px;font-size:13px}
.mem-tools select{width:auto;min-height:36px;font-size:13px}
.mem-table{width:100%;border-collapse:collapse;font-size:13px;table-layout:auto}
.mem-table th{white-space:nowrap;font-weight:500;color:var(--dim);text-align:left;padding:8px 20px;border-top:1px solid var(--line-soft);font-size:12px}
.mem-table td{padding:10px 20px;border-top:1px solid var(--line-soft);vertical-align:middle;min-width:0;overflow-wrap:anywhere}
.mem-table tr.mem-row{cursor:pointer}
.mem-table tr.mem-row:hover td{background:var(--accent-soft)}
.mem-table td.mem-sw,.mem-table td.mem-used{width:1%;white-space:nowrap}
.mem-table .mem-own{margin-top:3px;font-size:11.5px}.mem-table .mem-own:empty{display:none}
.mem-table td.mem-files-cell{white-space:nowrap}
.mem-tools button{white-space:nowrap}
.mem-files{display:flex;gap:6px;flex-wrap:wrap}
.mem-file{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:min(8px,var(--r-cap));padding:2px 9px;font-size:12.5px;background:var(--panel);color:var(--ink);min-height:28px;font-weight:400}
.mem-file:hover:not(:disabled){background:var(--accent-soft)}
.mem-file svg{width:13px;height:13px;color:var(--dim);fill:none;stroke:currentColor;stroke-width:1.4}
.mem-pager{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 20px;border-top:1px solid var(--line-soft);font-size:12.5px;color:var(--dim)}
.mem-pager:empty{display:none}
.mem-doc{font-size:14px;line-height:1.6}
.mem-doc h3{font-size:20px;margin:0 0 8px}.mem-doc h4{font-size:15px;margin:16px 0 6px}
.mem-doc code{font-family:var(--mono);font-size:12.5px;background:var(--panel);padding:1px 5px;border-radius:min(5px,var(--r-cap))}
.mem-filelist{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.mem-filelist li{display:flex;justify-content:space-between;align-items:center;gap:8px 12px;padding:8px 12px;border-top:1px solid var(--line-soft);flex-wrap:wrap}
.mem-filelist li:first-child{border-top:0}
.mem-forget-ask{display:flex;gap:8px 12px;align-items:center;flex-wrap:wrap}
@media(max-width:700px){.mem-table .mem-used{display:none}.mem-table th,.mem-table td{padding-left:16px;padding-right:12px}}
/* A phone: each project is a block, its name across, its files and its On | Off under it. */
@media(max-width:560px){.mem-table thead{display:none}.mem-table,.mem-table tbody{display:block}
  .mem-table tr.mem-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px 10px;align-items:center;padding:12px 16px;border-top:1px solid var(--line-soft)}
  .mem-table td,.mem-table td.mem-sw{display:block;padding:0;border-top:0;width:auto;min-width:0}
  .mem-table td:first-child{grid-column:1/-1}
  .mem-table td.mem-files-cell{white-space:normal}
  .mem-table td.mem-sw{justify-self:end;text-align:right}}
.set-card[data-part=memory-settings]>.set-status{padding:0 20px 12px}
`;
(() => { const s = document.createElement('style'); s.id = 'memory-css'; s.textContent = MEMORY_CSS; document.head.append(s); })();

// What guests are given, in the words Settings uses (harness.memory.settings.GUESTS by id).
const MEMORY_GUEST_WORDS = {facts: 'Only facts Haskap checked', facts_and_decisions: 'Facts, plus your decisions and notes'};
// How many projects a page shows.
const MEMORY_PAGE = 25;

// Returns: a file chip's icon (an SVG page).
function memoryFileIcon(){
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16'); svg.setAttribute('aria-hidden', 'true');
  for (const d of ['M4 2h5l3 3v9H4z', 'M9 2v3h3']) { const p = document.createElementNS(ns, 'path'); p.setAttribute('d', d); svg.append(p); }
  return svg;
}

// Returns: a time as a person says it ("today", "2 h ago", "3 days ago", or the date), '' for none.
function memoryWhen(ts){
  if (!ts) return '';
  const s = Date.now() / 1000 - Number(ts);
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  if (s < 2 * 86400) return 'yesterday';
  if (s < 14 * 86400) return Math.round(s / 86400) + ' days ago';
  return new Date(ts * 1000).toLocaleDateString(undefined, {day: 'numeric', month: 'short', year: 'numeric'});
}

// Saves memory settings `body` (POST /api/memory/settings). Returns the answer ({ok, error}).
function memorySave(body){
  return post('/api/memory/settings', body).catch(e => reachError(e));
}

// Settings > Memory.
async function drawMemorySettings(page, mine){
  const v = await api('/api/memory');
  if (mine !== renderSeq) return;
  const st = v.settings || {};
  const status = setStatus(); status.dataset.part = 'memory-status';
  const say = (out, words) => { status.textContent = out && out.ok ? words : ((out && out.error) || 'Not saved.'); return !!(out && out.ok); };

  // Memory on for new projects, what guests get, and what is kept.
  const top = setCard(null, null, 'memory-settings'); top.dataset.part = 'memory-settings';
  const on = setOnOff(!!st.default_on, 'Memory for new projects', async next => say(await memorySave({default_on: next}),
    next ? 'New projects start with memory on. Projects already listed keep their own setting.'
      : 'New projects start with memory off. Projects already listed keep their own setting.'),
    {id: 'memory-default-on', part: 'memory-default-on',
     action: v => v ? 'New projects start with memory on' : 'New projects start with memory off'});
  top.append(setRow('Memory for new projects', 'What a project Haskap hasn’t seen before starts with. Each project below has its own On or Off, in its row.', on));
  const guests = el('select'); guests.id = 'memory-guests'; guests.setAttribute('aria-label', 'What guests get from memory');
  guests.dataset.part = 'memory-guests';
  for (const o of st.guest_options || []) { const op = el('option', null, MEMORY_GUEST_WORDS[o.id] || o.name); op.value = o.id; op.selected = o.id === st.guests; guests.append(op); }
  guests.onchange = async () => { const was = st.guests;
    if (say(await memorySave({guests: guests.value}), 'Saved.')) st.guests = guests.value; else guests.value = was; };
  top.append(setRow('What guests get from memory', 'Any agent you bring into a plan or a call. Less memory means a fresher second opinion.', guests));
  // Which kinds of fact are kept (long: folded).
  const kinds = setFold([el('span', 'set-t', 'What is kept'), el('span', 'set-d', (st.kinds || []).filter(k => k.on).length + ' of ' + (st.kinds || []).length + ' kinds')], [], {id: 'memory-kinds'});
  for (const k of st.kinds || []) {
    const sw = setOnOff(!!k.on, k.name, async next => { const ok = say(await memorySave({kinds: {[k.id]: next}}), next
      ? 'Kept from now on: ' + k.name.toLowerCase() + '.' : 'Not kept or given from now on: ' + k.name.toLowerCase() + '. What is already kept stays until you delete it.');
      if (ok) k.on = next; return ok; },
      {part: 'memory-kind-' + k.id, on: 'Kept', off: 'Not kept',
       action: v => (v ? 'Keep ' : 'Stop keeping ') + k.name.toLowerCase()});
    const r = el('div', 'set-kv'); r.append(el('span', null, k.name), sw); kinds.body.append(r);
  }
  top.append(kinds.fold);
  if (st.problem) top.append(setRow(null, null, el('p', 'problem', st.problem)));
  top.append(status);
  page.append(top);

  // Every project, a page at a time.
  const list = setCard(null, null, 'memory-projects'); list.dataset.part = 'memory-projects';
  const tools = el('div', 'set-row mem-tools');
  const q = el('input'); q.type = 'search'; q.id = 'memory-search'; q.setAttribute('aria-label', 'Search projects and their memory');
  q.placeholder = 'Search projects and their memory';
  const sort = el('select'); sort.id = 'memory-sort'; sort.setAttribute('aria-label', 'Sort projects');
  for (const [k, t] of [['recent', 'Recently used'], ['name', 'Name'], ['largest', 'Largest']]) { const o = el('option', null, t); o.value = k; sort.append(o); }
  const add = el('button', null, '＋ Remember something'); add.type = 'button'; add.id = 'memory-remember';
  add.setAttribute('aria-haspopup', 'dialog');
  tools.append(q, sort, add);
  const table = el('table', 'mem-table'); table.id = 'memory-table';
  const head = el('thead'), hr = el('tr');
  for (const [t, cls] of [['Project', ''], ['Files', ''], ['Last used', 'mem-used'], ['Memory', 'mem-sw-h']]) { const th = el('th', cls || null, t); th.scope = 'col'; hr.append(th); }
  head.append(hr); const body = el('tbody'); body.dataset.part = 'memory-rows';
  table.append(head, body);
  const pager = el('div', 'mem-pager'); pager.id = 'memory-pager'; pager.dataset.part = 'memory-pager';
  list.append(tools, table, pager);
  page.append(list);
  // Installed catalog entries' own memory, under each entry's name (page/entry_setup.js).
  if (typeof drawEntryMemory === 'function') await drawEntryMemory(page);

  let seq = 0, shown = 0, rows = [], everywhere = null;
  const state = {total: 0};
  // Reads the first page (from scratch: a new search or sort) or the next one (more).
  const read = async more => {
    const mine = ++seq;
    const off = more ? shown : 0;
    const url = '/api/memory/projects?sort=' + encodeURIComponent(sort.value) + '&q=' + encodeURIComponent(q.value.trim())
      + '&offset=' + off + '&limit=' + MEMORY_PAGE;
    let d; try { d = await api(url); } catch (e) { if (mine === seq) pager.textContent = 'Could not load the projects: ' + e; return; }
    if (mine !== seq) return;
    if (!more) { body.replaceChildren(); rows = []; shown = 0; everywhere = d.everywhere;
      if (everywhere && !q.value.trim()) body.append(memoryRow(everywhere, reload)); }
    for (const r of d.projects || []) { body.append(memoryRow(r, reload)); rows.push(r); }
    shown = off + (d.projects || []).length; state.total = d.total;
    pager.replaceChildren();
    if (!d.total && q.value.trim()) pager.append(el('span', null, 'No project or memory matches “' + q.value.trim() + '”.'));
    else if (d.total) {
      pager.append(el('span', null, shown + ' of ' + d.total + (d.total === 1 ? ' project' : ' projects')));
      if (shown < d.total) { const m = setLink('Show more'); m.id = 'memory-more'; m.onclick = async () => { const at = body.children.length; m.disabled = true; await read(true); const next = body.children[at]; if (next) next.focus(); }; pager.append(m); }
    }
    q.placeholder = 'Search ' + (d.total || 0) + (d.total === 1 ? ' project' : ' projects') + ' and their memory';
  };
  // Draws the list again as it stands (after a change in a pop-up).
  const reload = () => read(false);
  let typing = 0;
  q.oninput = () => { clearTimeout(typing); typing = setTimeout(reload, 200); };
  sort.onchange = reload;
  add.onclick = () => memoryRememberPop(everywhere, rows, reload);
  await read(false);

  // Forget everything, asked in the page first.
  const forget = setCard(null, null, 'memory-forget');
  const fb = el('button', 'danger', 'Forget everything'); fb.type = 'button'; fb.id = 'memory-forget-all';
  const frow = setRow(null, 'Forgetting removes every memory file on this computer. Finished runs are not read into memory again.', fb);
  frow.firstChild.classList.add('set-grow');
  fb.onclick = () => {
    const ask = el('div', 'mem-forget-ask'); ask.id = 'memory-forget-ask'; ask.setAttribute('role', 'alert');
    const keep = el('button', null, 'Keep it'); keep.type = 'button';
    const yes = el('button', 'danger', 'Forget everything'); yes.type = 'button'; yes.id = 'memory-forget-yes';
    ask.append(el('b', null, 'Forget every memory on this computer?'), el('span', 'dim', 'This cannot be undone.'), keep, yes);
    fb.hidden = true; frow.append(ask); yes.focus();
    keep.onclick = () => { ask.remove(); fb.hidden = false; fb.focus(); };
    yes.onclick = async () => { yes.disabled = keep.disabled = true;
      const out = await post('/api/memory/forget', {confirm: true}).catch(e => reachError(e));
      ask.remove(); fb.hidden = false;
      const said = out && out.ok ? 'Forgot ' + out.forgotten + (out.forgotten === 1 ? ' fact.' : ' facts.') : (out && out.error) || 'Nothing was forgotten.';
      frow.querySelector('.set-d').textContent = said; announce(said); reload(); fb.focus(); };
  };
  forget.append(frow); page.append(forget);
}

// One project's row: its name and folder, its memory files (each opens in a pop-up), when it
// was last used and its switch. The row opens the project's pop-up. Returns the tr.
function memoryRow(r, reload){
  const tr = el('tr', 'mem-row'); tr.dataset.part = 'memory-project'; tr.dataset.project = r.project; tr.tabIndex = 0;
  tr.setAttribute('aria-label', r.name + (r.everywhere ? '' : ', ' + r.path));
  const name = el('td'); name.append(el('span', 'set-t', r.name), el('div', 'set-d', r.everywhere
    ? 'Notes you keep for every project, given to each one with memory on' : r.path));
  const files = el('td', 'mem-files-cell');
  if ((r.files || []).length) {
    const box = el('div', 'mem-files');
    for (const f of r.files.slice(0, 2)) box.append(memoryChip(r, f.name, reload));
    if (r.files.length > 2) box.append(el('span', 'set-d', '+' + (r.files.length - 2)));
    files.append(box);
  } else files.append(el('span', 'set-d', 'nothing yet'));
  const used = el('td', 'mem-used set-d', memoryWhen(r.used));
  const swc = el('td', 'mem-sw');
  // Its own On or Off; one that never chose follows the setting for new projects, and says so.
  const own = el('div', 'set-d mem-own'); own.dataset.part = 'memory-project-own';
  const ownWords = () => { own.textContent = r.own || r.everywhere ? '' : 'Same as new projects'; };
  const sw = memoryProjectChoice(r, next => { r.own = true; ownWords(); announce(memoryChoiceWords(r, next)); },
    words => announce(words));
  sw.dataset.part = 'memory-project-on';
  ownWords(); swc.append(sw, own);
  tr.append(name, files, used, swc);
  const openIt = () => memoryProjectPop(r, reload);
  tr.onclick = e => { if (e.target.closest('button,a,input')) return; openIt(); };
  tr.onkeydown = e => { if ((e.key === 'Enter' || e.key === ' ') && e.target === tr) { e.preventDefault(); openIt(); } };
  return tr;
}

// What changing project r's memory to `on` did, in words.
function memoryChoiceWords(r, on){
  if (r.everywhere) return on ? 'Notes for every project are given to each project with memory on.'
    : 'Notes for every project are kept, but given to no project.';
  return on ? 'Memory is on for ' + r.name + '.' : 'Memory is off for ' + r.name + '. Nothing is kept or given.';
}

// Project r's On | Off (for Everywhere: whether its notes are given), saved at once. done(on) is
// told a kept change, fail(words) one that was not. Returns: the choice (setOnOff).
function memoryProjectChoice(r, done, fail){
  const label = r.everywhere ? 'Notes for every project' : 'Memory for ' + r.name;
  return setOnOff(!!r.on, label, async next => {
    const out = await memorySave({project: r.project, on: next});
    if (out && out.ok) { r.on = next; done(next); return true; }
    fail((out && out.error) || 'Not saved.'); return false;
  }, {action: v => r.everywhere ? (v ? 'Give these notes to every project with memory on' : 'Give these notes to no project')
      : (v ? 'Turn memory on for ' : 'Turn memory off for ') + r.name});
}

// A memory file's chip: its name; it opens the file in a pop-up. Returns the button.
function memoryChip(r, name, reload){
  const b = el('button', 'mem-file'); b.type = 'button'; b.dataset.part = 'memory-file'; b.dataset.file = name;
  b.setAttribute('aria-label', 'Open ' + name + ' of ' + r.name); b.setAttribute('aria-haspopup', 'dialog');
  b.append(memoryFileIcon(), name);
  b.onclick = e => { e.stopPropagation(); memoryFilePop(r, name, reload); };
  return b;
}

// Reads project r's memory (GET /api/memory?project=…: its facts, read again from finished runs
// first, and its files). Returns the project view, or null (said in `where`).
async function memoryOf(r, where){
  let v; try { v = await api('/api/memory?project=' + encodeURIComponent(r.project)); }
  catch (e) { if (where) where.textContent = 'Could not read its memory: ' + e; return null; }
  if (v.error) { if (where) where.textContent = v.error; return null; }
  return v.project || null;
}

// A memory file in a pop-up, rendered as Markdown (md(): text, never markup). Edit facts lists the
// file's facts, each with Edit, Delete and Still true.
async function memoryFilePop(r, name, reload){
  const s = setPop(r.name + ' / ' + name, {wide: true, part: 'memory-file-pop'});
  s.wrap.querySelector('.set-pop-head h3').classList.add('set-mono');
  const doc = el('div', 'mem-doc'); doc.dataset.part = 'memory-doc'; s.body.append(doc);
  const where = setStatus(); s.body.append(where);
  const p = await memoryOf(r, where); if (!p) return;
  const f = (p.files || []).find(x => x.name === name);
  if (!f) { doc.append(el('p', 'dim', 'Nothing in ' + name + ' now.')); }
  else doc.append(md(f.text));
  const group = {'facts.md': 'fact', 'decisions.md': 'decision', 'notes.md': 'note'}[name];
  const facts = (p.facts || []).filter(x => x.group === group);
  if (facts.length) {
    const edit = el('button', null, 'Edit facts'); edit.type = 'button'; edit.dataset.part = 'memory-edit-facts';
    edit.onclick = () => {
      const again = () => { s.close(); reload(); memoryFilePop(r, name, reload); };
      const ul = el('ul', 'mem-facts'); ul.dataset.part = 'memory-facts';
      for (const x of facts) ul.append(memoryFactRow(x, again, where));
      doc.replaceChildren(ul); edit.remove();
    };
    s.foot.append(edit);
  }
  const close = el('button', 'primary', 'Close'); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// A project's pop-up: its folder and when it was last used, its switch, its memory files (each
// opens), Forget this project (asked first) and Done.
async function memoryProjectPop(r, reload){
  const s = setPop(r.name, {part: 'memory-project-pop'});
  const head = el('div', 'set-kv');
  const sw = memoryProjectChoice(r, next => { r.own = true; where.textContent = memoryChoiceWords(r, next); reload(); },
    words => { where.textContent = words; });
  sw.id = 'memory-project-switch';
  head.append(el('span', null, (r.everywhere ? 'Notes for every project, given to each one with memory on' : r.path) + (r.used ? ' · last used ' + memoryWhen(r.used) : '')), sw);
  const where = setStatus();
  const list = el('ul', 'mem-filelist'); list.dataset.part = 'memory-files';
  s.body.append(head, list, where);
  const p = await memoryOf(r, where);
  if (p) {
    for (const f of p.files || []) {
      const li = el('li'); const b = memoryChip(r, f.name, reload);
      b.onclick = e => { e.stopPropagation(); s.close(); memoryFilePop(r, f.name, reload); };
      li.append(b, el('span', 'set-d', f.count + (f.group === 'fact' ? (f.count === 1 ? ' fact Haskap checked' : ' facts Haskap checked')
        : f.group === 'decision' ? (f.count === 1 ? ' decision' : ' decisions') : (f.count === 1 ? ' note' : ' notes'))
        + ' · ' + (f.bytes >= 1024 ? (f.bytes / 1024).toFixed(1) + ' KB' : f.bytes + ' B')));
      list.append(li);
    }
    if (!(p.files || []).length) list.replaceWith(el('p', 'dim', r.everywhere ? 'Nothing remembered for every project yet. Remember something adds a note here.'
      : 'Nothing remembered yet. Finished runs on this project are read when you open it.'));
  }
  if (p && (p.facts || []).length) {
    const forget = el('button', 'danger', 'Forget this project'); forget.type = 'button'; forget.id = 'memory-forget-project';
    forget.onclick = () => {
      const ask = el('div', 'mem-forget-ask'); ask.setAttribute('role', 'alert');
      const yes = el('button', 'danger', 'Forget it'); yes.type = 'button'; yes.id = 'memory-forget-project-yes';
      const no = el('button', null, 'Keep it'); no.type = 'button';
      ask.append(el('b', null, 'Forget what Haskap remembers about ' + r.name + '?'), no, yes);
      s.body.append(ask); forget.disabled = true; yes.focus();
      no.onclick = () => { ask.remove(); forget.disabled = false; forget.focus(); };
      yes.onclick = async () => { yes.disabled = true;
        const out = await post('/api/memory/forget', {confirm: true, project: r.project}).catch(e => reachError(e));
        if (out && out.ok) { announce('Forgot what Haskap remembered about ' + r.name + '.'); s.close(); reload(); return; }
        where.textContent = (out && out.error) || 'Nothing was forgotten.'; ask.remove(); forget.disabled = false; };
    };
    s.foot.append(forget);
  }
  const done = el('button', 'primary', 'Done'); done.type = 'button'; done.onclick = s.close; s.foot.append(done);
}

// Remember something: a note for Everywhere or one project (POST /api/memory/facts).
function memoryRememberPop(everywhere, rows, reload){
  const s = setPop('Remember something', {part: 'memory-remember-pop'});
  const forLab = el('label', 'set-label', 'For'); const sel = el('select'); sel.id = 'memory-remember-for';
  const all = el('option', null, 'Everywhere'); all.value = '*'; sel.append(all);
  const fill = list => { for (const r of list) { const o = el('option', null, r.name + (r.path ? ' · ' + r.path : '')); o.value = r.project; sel.append(o); } };
  // Every project (the most recently used 200), not only the ones shown on the page.
  api('/api/memory/projects?sort=recent&limit=200').then(d => fill(d.projects || [])).catch(() => fill(rows));
  forLab.append(sel);
  const whatLab = el('label', 'set-label', 'What to remember'); const t = el('textarea'); t.id = 'memory-remember-text'; t.rows = 4; t.maxLength = 1000;
  t.placeholder = 'For example: we deploy with make ship'; whatLab.append(t);
  const where = setStatus();
  // A note for every project while those are given to none: said before it is kept.
  const offNote = el('p', 'dim'); offNote.dataset.part = 'memory-remember-off';
  const noteFor = () => { offNote.textContent = sel.value === '*' && everywhere && !everywhere.on
    ? 'Notes for every project are off now: this note is kept, but given to no project until you turn them on.' : ''; };
  sel.onchange = noteFor; noteFor();
  s.body.append(forLab, whatLab, offNote, where);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
  const go = el('button', 'primary', 'Remember'); go.type = 'button'; go.id = 'memory-remember-go';
  go.onclick = async () => {
    if (!t.value.trim()) { where.textContent = 'Type what Haskap should remember.'; t.focus(); return; }
    go.disabled = true;
    const out = await post('/api/memory/facts', {project: sel.value, text: t.value}).catch(e => reachError(e));
    go.disabled = false;
    if (out && out.ok) { announce('Remembered.'); s.close(); reload(); return; }
    where.textContent = (out && out.error) || 'Not saved.';
  };
  s.foot.append(cancel, go);
  setTimeout(() => t.focus(), 0);
}

// One fact: its text, its kind, where it came from, the code version, whether it is out of date
// (and which files changed), with Edit, Delete and, when out of date, Still true.
function memoryFactRow(f, redraw, status){
  const li = el('li', 'mem-fact'); li.dataset.part = 'memory-fact'; li.dataset.fact = f.ref; li.dataset.stale = f.stale ? '1' : '0';
  const tags = el('p');
  tags.append(el('span', 'mem-tag', f.kind_name));
  if (f.stale) tags.append(el('span', 'mem-tag stale', 'Out of date'));
  if (f.edited) tags.append(el('span', 'mem-tag', 'Edited by you'));
  if (!f.kept_now) tags.append(el('span', 'mem-tag', 'Not given now'));
  const text = el('p', null, f.text); text.dataset.part = 'memory-fact-text';
  const where = [f.source_words];
  if (f.code_version_short) where.push('code version ' + f.code_version_short);
  else where.push('no Git version');
  if ((f.files || []).length) where.push('files: ' + f.files.map(x => x.path).join(', '));
  const src = el('small', null, sentence(where.join('; ')));
  li.append(tags, text, src);
  if (f.stale) li.append(el('small', null, 'Changed since: ' + (f.stale.files || []).join(', ') + '.'));
  const acts = el('div', 'mem-actions');
  const edit = el('button', 'ghost small', 'Edit'); edit.type = 'button'; edit.dataset.part = 'memory-edit';
  const del = el('button', 'ghost small', 'Delete'); del.type = 'button'; del.dataset.part = 'memory-delete';
  acts.append(edit, del);
  if (f.stale) {
    const ok = el('button', 'ghost small', 'Still true'); ok.type = 'button'; ok.dataset.part = 'memory-confirm';
    ok.onclick = async () => { const out = await post('/api/memory/facts/' + f.id + '/confirm', {}).catch(e => reachError(e));
      if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not saved.'; };
    acts.append(ok);
  }
  edit.onclick = () => {
    const box = el('textarea'); box.value = f.text; box.dataset.part = 'memory-edit-text'; box.maxLength = 2000;
    const keep = el('button', 'primary small', 'Save'); keep.type = 'button'; keep.dataset.part = 'memory-edit-save';
    const cancel = el('button', 'ghost small', 'Cancel'); cancel.type = 'button';
    text.replaceWith(box); acts.replaceChildren(keep, cancel); box.focus();
    cancel.onclick = () => redraw();
    keep.onclick = async () => { const out = await post('/api/memory/facts/' + f.id, {text: box.value}).catch(e => reachError(e));
      if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not saved.'; };
  };
  del.onclick = async () => {
    if (!confirm('Delete this fact? Haskap will not give it to anyone again.')) return;
    const out = await post('/api/memory/facts/' + f.id + '/delete', {}).catch(e => reachError(e));
    if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not deleted.';
  };
  li.append(acts);
  return li;
}

// A start form's box: "Don't use memory for this run". info is the form's "memory" ({available,
// facts}); returns {box, off()} or null when memory has nothing to give here.
function memoryRunBox(info, part){
  if (!info || !info.available || !info.facts) return null;
  const lab = el('label', 'mem-run'); lab.dataset.part = part || 'memory-run';
  const c = el('input'); c.type = 'checkbox'; c.dataset.part = (part || 'memory-run') + '-off';
  const w = el('span');
  w.append(el('b', null, 'Don’t use memory for this run'),
    el('small', null, 'Haskap remembers ' + info.facts + (info.facts === 1 ? ' fact' : ' facts') + ' it can give this run. Tick this to give none, and keep nothing from it.'));
  lab.append(c, w);
  return {box: lab, off: () => c.checked};
}

// A conversation with Haskap's switch: use project memory here (on by default when the project
// has memory on). state is the view's memory_state.
function memoryConversationSwitch(cid, state){
  if (!state || !state.available) return null;
  const lab = el('label', 'mem-run'); lab.dataset.part = 'planner-memory';
  const c = el('input'); c.type = 'checkbox'; c.checked = !!state.on; c.dataset.part = 'planner-memory-on';
  const w = el('span');
  const words = () => state.on ? (state.given ? 'Haskap was given ' + state.given + (state.given === 1 ? ' fact' : ' facts') + ' from memory.' : 'Nothing remembered fits yet.') : 'Off here: nothing is given or kept.';
  const note = el('small', null, words());
  w.append(el('b', null, 'Use project memory here' + (state.project ? ' (' + state.project + ')' : '')), note);
  c.onchange = async () => {
    c.disabled = true;
    const out = await post('/api/agents/c/' + encodeURIComponent(cid) + '/memory', {use: c.checked}).catch(e => reachError(e));
    c.disabled = false;
    if (out && out.ok) { state.on = out.memory; note.textContent = words() + ' From the next message.'; }
    else { c.checked = !c.checked; note.textContent = (out && out.error) || 'Not saved.'; }
  };
  lab.append(c, w);
  return lab;
}
