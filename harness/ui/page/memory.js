// harness/ui/page/memory.js
// Purpose: Settings > Memory, as the owner approved it (mockups/memory_mock.js, its one-table
//   version): one switch, "Remember between runs" (off: nothing is kept or given anywhere; the
//   cards below are dimmed but stay readable and editable); the notes for every project (each a
//   readable row with Edit and Delete, "+ Add a note"; given to every project not left out);
//   every project Haskap knows (not only the window's), searched, sorted and shown a page at a
//   time with Show more, each row its name, folder, what is remembered ("12 facts · 3 decisions
//   · 2 notes", or Left out), when it was last used and ›; a project's pop-up with its facts,
//   decisions and notes as readable items (Edit, Delete, Still true), the models that did not do a
//   step there (Delete), "+ Add a note", Leave this
//   project out (or Remember it again), Forget this project and Open as files (facts.md,
//   decisions.md, notes.md rendered by the page's md()); "What's remembered and shared", with
//   its table pop-up (Haskap keeps | Agents you invite get, a row per kind, the ready-made
//   choices with Apply, the one the ticks match "✓ Applied", else Custom); what each installed
//   catalog entry keeps (Open lists its files, each rendered; Forget asks first); and Forget
//   everything. Edit and Add a note always open a pop-up (textPop); forgetting a project, an
//   entry's memory or everything opens a pop-up listing what goes and what stays (forgetPop).
// Used by: index.html renderSettings (drawMemorySettings), page/entry_setup.js (the .mem-doc look);
//   reads GET /api/memory, /api/memory/projects and /api/entry-memory, /api/entries/<id>/kept-item,
//   and saves with POST /api/memory/... (harness.ui.memory_routes, harness.memory) and
//   /api/entries/<id>/home/delete, .../kept/forget and .../kept/use (harness.ui.entry_setup_routes).

const MEMORY_CSS = `
.mem-doc{font-size:14px;line-height:1.6}
.mem-doc h3{font-size:20px;margin:0 0 8px}.mem-doc h4{font-size:15px;margin:16px 0 6px}
.mem-doc code{font-family:var(--mono);font-size:12.5px;background:var(--panel);padding:1px 5px;border-radius:min(5px,var(--r-cap))}
.mm-off-note{margin:0 20px 16px;padding:10px 14px;border-radius:var(--r-box);background:var(--panel);font-size:13.5px;color:var(--ink)}
.mm-dim .mm-item-t,.mm-dim .mm-pn,.mm-dim .mm-rem,.mm-dim>.set-row .set-t{color:var(--dim)}
.mm-list{list-style:none;margin:0;padding:0}
.mm-item{display:flex;align-items:flex-start;gap:10px;padding:10px 20px;border-top:1px solid var(--line-soft);flex-wrap:wrap}
.mm-item .set-grow{min-width:0}
.mm-item-t{margin:0;font-size:14px;line-height:1.5;color:var(--ink);overflow-wrap:anywhere}
.mm-item-s{margin:2px 0 0;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.mm-item code,.mm-pop code{font-family:var(--mono);font-size:12.5px;background:var(--panel);padding:1px 5px;border-radius:min(5px,var(--r-cap))}
.mm-acts{display:flex;gap:2px;flex:none;flex-wrap:wrap}
.mm-acts .set-link{font-size:13px;padding:4px 6px}
.mm-tools{gap:10px}.mm-tools input[type=search]{flex:1 1 160px;min-width:0;min-height:36px;font-size:13px}.mm-tools select{width:auto;min-height:36px;font-size:13px}
.mm-proj{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1.3fr) 96px 16px;align-items:center;gap:14px;width:100%;text-align:start;padding:12px 20px;border:0;border-top:1px solid var(--line-soft);border-radius:0;background:transparent;color:var(--ink);font:inherit;font-weight:400;min-height:56px;cursor:pointer}
.mm-proj:hover:not(:disabled){background:var(--accent-soft)}
.mm-proj.mm-head{cursor:default;min-height:0;padding-top:8px;padding-bottom:8px;font-size:12px;color:var(--dim)}
.mm-proj.mm-head:hover{background:transparent}
.mm-pn{display:block;font-weight:600;font-size:14px;overflow-wrap:anywhere}
.mm-pp{display:block;font-size:12px;color:var(--dim);overflow-wrap:anywhere;margin-top:1px}
.mm-rem{font-size:13.5px}.mm-rem.none{color:var(--dim)}
.mm-used{font-size:12.5px;color:var(--dim)}
.mm-chev{color:var(--faint);font-size:18px;line-height:1}
.mm-tag{display:inline-block;font-size:12px;font-weight:600;border-radius:min(999px,var(--r-cap));padding:1px 9px;background:var(--panel);color:var(--ink);border:1px solid var(--line);margin-inline-end:6px}
.mm-tag.stale{color:var(--st-warning);border-color:currentColor;background:transparent}
.mm-foot{margin:0;padding:10px 20px 14px;border-top:1px solid var(--line-soft);font-size:12.5px;color:var(--dim)}
.mm-empty{margin:0;padding:12px 20px 16px;font-size:13.5px;color:var(--dim)}
.mm-h{margin:6px 0 2px;font-size:12px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--dim)}
.mm-pager{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 20px;border-top:1px solid var(--line-soft);font-size:12.5px;color:var(--dim)}
.mm-pager:empty{display:none}
.mm-pop .mm-sec{margin:0 -22px;border-top:1px solid var(--line-soft)}
.mm-pop .mm-sec .mm-h{padding:12px 22px 0;margin:0}
.mm-pop .mm-item{padding:9px 22px}
.mm-pop .mm-item:first-of-type{border-top:0}
.mm-pop .mm-empty{padding:8px 22px 12px}
.mm-pop .mm-add{padding:0 22px 12px}
.mm-pop-sub{margin:0;font-size:13px;color:var(--dim)}
.mm-notice{margin:0;padding:10px 12px;border-radius:var(--r-box);background:var(--panel);font-size:13.5px;color:var(--ink);display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
.mm-notice span{flex:1 1 240px}
.mm-leave{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin:0 -22px;padding:14px 22px;border-top:1px solid var(--line-soft)}
.mm-leave .set-grow{flex:1 1 260px}
.mm-ask{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
.mm-now{margin:0;font-size:14.5px}.mm-now b{font-weight:650;color:var(--ink)}
.mm-presets-list{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.mm-presets-list li{display:flex;align-items:center;gap:12px;padding:10px 14px}
.mm-presets-list li+li{border-top:1px solid var(--line-soft)}
.mm-presets-list li.on{background:var(--accent-soft)}
.mm-presets-list .set-t,.mm-presets-list .set-d{display:block}
.mm-presets-list button{flex:none;min-width:92px}
.mm-presets-list button[aria-disabled=true]{cursor:default;color:var(--ink);font-weight:600}
.mm-share{display:grid;gap:8px}
.mm-share-d{margin:0;max-width:62ch}
.mm-ktable-box{overflow-x:auto;margin:0 -22px}
.mm-ktable{width:100%;border-collapse:collapse;font-size:14px}
.mm-ktable th{font-size:12px;font-weight:600;color:var(--dim);text-align:center;padding:8px 12px;border-bottom:1px solid var(--line-soft);white-space:nowrap}
.mm-ktable th:first-child{text-align:start;padding-inline-start:22px}
.mm-ktable td{padding:10px 12px;border-bottom:1px solid var(--line-soft);text-align:center;vertical-align:middle}
.mm-ktable td:first-child{text-align:start;padding-inline-start:22px}
.mm-ktable td .set-t,.mm-ktable td .set-d{display:block}
.mm-ktable input{width:18px;height:18px;accent-color:var(--accent);margin:0}
.mm-forget-list{margin:0;padding-inline-start:20px;font-size:14px;line-height:1.6;color:var(--ink)}
.mm-textpop textarea{width:100%;box-sizing:border-box;font:inherit;font-size:14px;margin-top:6px;min-height:7em}
.mm-files{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.mm-files li+li{border-top:1px solid var(--line-soft)}
.mm-files li[hidden]{display:none}
.mm-file{display:flex;align-items:center;gap:12px;width:100%;text-align:start;padding:10px 14px;border:0;border-radius:0;background:transparent;color:var(--ink);font:inherit;font-weight:400;min-height:52px;cursor:pointer}
button.mm-file:hover:not(:disabled){background:var(--accent-soft)}
div.mm-file{cursor:default}
.mm-file>span:first-child{flex:1;min-width:0}
.mm-fn{display:block;font-family:var(--mono);font-size:13px;color:var(--ink);overflow-wrap:anywhere}
.mm-fw{display:block;font-size:12.5px;color:var(--dim);margin-top:1px;overflow-wrap:anywhere}
.mm-files-search{width:100%;min-height:34px;font-size:13px;box-sizing:border-box}
.mm-entry .set-links{gap:10px}
.mm-pop .foot2 .mm-sp{flex:1}
@media(max-width:620px){.mm-proj{grid-template-columns:minmax(0,1fr) 16px;gap:4px 10px;padding-inline-start:16px;padding-inline-end:16px}
  .mm-proj>span:first-child{grid-column:1}.mm-proj .mm-rem,.mm-proj>.mm-used{grid-column:1}.mm-proj .mm-chev{grid-column:2;grid-row:1/span 3}
  .mm-proj.mm-head{display:none}.mm-item,.mm-pager,.mm-foot,.mm-empty,.mm-off-note{padding-inline-start:16px;padding-inline-end:16px}
  .mm-off-note{margin-inline-start:16px;margin-inline-end:16px}
  .mm-pop .mm-sec,.mm-leave,.mm-ktable-box{margin:0 -16px}.mm-pop .mm-item,.mm-leave{padding-inline-start:16px;padding-inline-end:16px}
  .mm-pop .mm-sec .mm-h,.mm-pop .mm-empty,.mm-pop .mm-add{padding-inline-start:16px;padding-inline-end:16px}
  .mm-ktable th:first-child,.mm-ktable td:first-child{padding-inline-start:16px}.mm-ktable th{white-space:normal}}
.set-card[data-part=memory-settings]>.set-status{padding:0 20px 12px}
`;
(() => { const s = document.createElement('style'); s.id = 'memory-css'; s.textContent = MEMORY_CSS; document.head.append(s); })();

// How many projects a page shows.
const MEMORY_PAGE = 25;
// Each kind's name in the table and its short words in sentences (harness.memory.store.KINDS by
// id; a kind not here uses its own name).
const MEMORY_KIND_WORDS = {
  test_command: [T('Test commands that passed'), T('test commands')],
  build: [T('How the project builds'), T('how it builds')],
  protected_paths: [T('Protected paths'), T('protected paths')],
  checks: [T('Checks that passed or failed'), T('checks')],
  decision: [T('Your decisions'), T('your decisions')],
  remembered: [T('What you asked to remember'), T('your notes')],
};
// What agents you invite get, as one of three: 'facts' (the facts from runs, none of what you
// told Haskap), 'all' (everything Haskap keeps) or 'custom' (ticked one by one). The server
// works out which from the ticks (harness.memory.settings.share_choice). Each: its name, what it
// gives, and its name inside a sentence.
const MEMORY_SHARE = {
  facts: [T('Project facts only'), T('Test commands, how it builds, protected paths and checks, as Haskap saw them in finished runs. Not your decisions or notes, so the agent makes up its own mind.'),
    T('project facts only')],
  all: [T('Facts, plus your decisions and notes'), T('Everything Haskap keeps about the project, so the agent starts with the same background as Haskap.'),
    T('facts, plus your decisions and notes')],
  custom: [T('Custom'), T('What you ticked one by one in the “Agents you invite get” column below.'), T('custom')],
};
// A project's memory files, in order: [name, group, its title when empty].
const MEMORY_FILES = [['facts.md', 'fact', T('Checked facts')], ['decisions.md', 'decision', T('Your decisions')], ['notes.md', 'note', T('Notes')]];

// Returns: a time as a person says it ("today", "2 h ago", "3 days ago", or the date), '' for none.
function memoryWhen(ts){
  if (!ts) return '';
  const s = Date.now() / 1000 - Number(ts);
  if (s < 3600) return T('{n} min ago', {n: Math.max(1, Math.round(s / 60))});
  if (s < 86400) return T('{n} h ago', {n: Math.round(s / 3600)});
  if (s < 2 * 86400) return T('yesterday');
  if (s < 14 * 86400) return T('{n} days ago', {n: Math.round(s / 86400)});
  return new Date(ts * 1000).toLocaleDateString(viewerLocale(), {day: 'numeric', month: 'short', year: 'numeric'});
}

// Saves memory settings `body` (POST /api/memory/settings). Returns the answer ({ok, error, settings}).
function memorySave(body){
  return post('/api/memory/settings', body).catch(e => reachError(e));
}

// Returns: text with its `code` spans (a span; text, never markup).
function memoryRich(t){
  const s = el('span');
  String(t || '').split(/(`[^`]+`)/).forEach(p => s.append(p.startsWith('`') && p.endsWith('`') && p.length > 2 ? el('code', null, p.slice(1, -1)) : p));
  return s;
}

// Returns: words of a list ("test commands, how it builds and checks"), "nothing" for none.
function memoryAnd(words){
  if (!words.length) return T('nothing');
  return words.length > 1 ? T('{list} and {last}', {list: words.slice(0, -1).join(', '), last: words[words.length - 1]}) : words[0];
}

// Returns: what a project row remembers, in words ("12 facts · 3 decisions · 2 notes"), '' for none.
function memorySummary(groups){
  const g = groups || {};
  return [[g.fact, 'fact'], [g.decision, 'decision'], [g.note, 'note']].filter(x => x[0])
    .map(([n, w]) => MEMORY_COUNT[w](n)).join(' · ');
}
// How many of a group, in words: "1 fact", "3 notes".
const MEMORY_COUNT = {fact: n => plural(n, T('{n} fact', {n}), T('{n} facts', {n})),
  decision: n => plural(n, T('{n} decision', {n}), T('{n} decisions', {n})), note: n => plural(n, T('{n} note', {n}), T('{n} notes', {n}))};

// Returns: where fact f came from, in one line: its kind (for a checked fact), its source, its
// code version, whether you edited it and, when out of date, which files changed.
function memorySource(f){
  const parts = [];
  if (f.group === 'fact') parts.push(f.kind_name);
  if (f.source_words) parts.push(f.source_words);
  if (f.code_version_short) parts.push(T('code version {version}', {version: f.code_version_short}));
  if (f.edited) parts.push(T('edited by you'));
  if (f.stale) parts.push(T('its files changed since: {files}', {files: (f.stale.files || []).join(', ') || T('unknown')}));
  if (f.kept_now === false) parts.push(T('not given now: Haskap doesn’t keep this kind'));
  const s = parts.join(' · ');
  return s.charAt(0).toUpperCase() + s.slice(1);
}

// A pop-up with one text box: title, a line under it (sub: where it came from or who it is
// for), the text to start from, its button's word; save(text) keeps it and resolves to the
// answer ({ok, error}). Ctrl+Enter (or ⌘+Enter) saves.
function memoryTextPop(title, sub, initial, okWord, save){
  const s = setPop(title, {part: 'memory-text-pop'}); s.wrap.querySelector('.sheet').classList.add('mm-pop', 'mm-textpop');
  if (sub) s.body.append(el('p', 'mm-pop-sub', sub));
  const lab = el('label', 'set-label', T('What Haskap should remember')), ta = el('textarea'); ta.rows = 5; ta.maxLength = 1000;
  ta.id = 'memory-text'; ta.value = initial || ''; ta.placeholder = T('For example: we deploy with make ship'); lab.append(ta);
  const where = setStatus();
  s.body.append(lab, where);
  const c = el('button', null, T('Cancel')), ok = el('button', 'primary', okWord); c.type = ok.type = 'button';
  ok.dataset.part = 'memory-text-save';
  c.onclick = s.close;
  ok.onclick = async () => {
    const text = ta.value.trim();
    if (!text) { where.textContent = T('Type what Haskap should remember.'); ta.focus(); return; }
    ok.disabled = true;
    const out = await save(text);
    ok.disabled = false;
    if (out && out.ok) { s.close(); return; }
    where.textContent = (out && out.error) || T('Not saved.');
  };
  ta.onkeydown = e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !imeBusy(e)) { e.preventDefault(); ok.click(); } };
  s.foot.append(c, ok);
  setTimeout(() => { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
}

// Returns: "+ Add a note", a button that opens its pop-up (forWords: who the note is for, in
// words); save(text) as memoryTextPop's.
function memoryAdder(forWords, save){
  const b = el('button', 'small', '＋ ' + T('Add a note')); b.type = 'button'; b.dataset.part = 'memory-add-note';
  b.setAttribute('aria-haspopup', 'dialog');
  b.onclick = () => memoryTextPop(T('Add a note'), forWords, '', T('Remember'), save);
  return b;
}

// One remembered fact (f: harness.memory.view's row) as a readable item: its text (with `code`),
// where it came from, Edit (a pop-up), Delete (asked in place) and, when out of date, Still true.
// changed(words) after a change was kept; fail(words) when it was not. Returns the li.
function memoryItem(f, changed, fail){
  const li = el('li', 'mm-item'); li.dataset.part = 'memory-item'; li.dataset.fact = f.id;
  const g = el('div', 'set-grow');
  const t = el('p', 'mm-item-t'); t.dataset.part = 'memory-item-text';
  if (f.stale) t.append(el('span', 'mm-tag stale', T('Out of date')));
  t.append(memoryRich(f.text));
  g.append(t, el('p', 'mm-item-s', memorySource(f))); li.append(g);
  const acts = el('div', 'mm-acts');
  const draw = () => {
    acts.replaceChildren();
    if (f.stale) {
      const ok = setLink(T('Still true')); ok.dataset.part = 'memory-confirm';
      ok.setAttribute('aria-label', T('Still true: {text}', {text: f.text}));
      ok.onclick = async () => { const out = await post('/api/memory/facts/' + f.id + '/confirm', {}).catch(e => reachError(e));
        if (out && out.ok) changed(T('Kept: you said it is still true.')); else fail((out && out.error) || T('Not saved.')); };
      acts.append(ok);
    }
    const ed = setLink(T('Edit')), del = setLink(T('Delete'));
    ed.dataset.part = 'memory-edit'; del.dataset.part = 'memory-delete';
    ed.setAttribute('aria-haspopup', 'dialog');
    ed.onclick = () => memoryTextPop(T('Edit'), memorySource(f), f.text, T('Save'), async text => {
      const out = await post('/api/memory/facts/' + f.id, {text}).catch(e => reachError(e));
      if (out && out.ok) changed(T('Saved.'));
      return out;
    });
    del.onclick = () => {
      const ask = el('div', 'mm-ask'); ask.dataset.part = 'memory-delete-ask';
      const no = el('button', 'ghost small', T('Keep it')), yes = el('button', 'danger small', T('Delete'));
      no.type = yes.type = 'button'; yes.dataset.part = 'memory-delete-yes';
      ask.append(el('span', null, T('Delete this? Haskap won’t use it again.')), no, yes);
      acts.replaceChildren(ask); yes.focus();
      no.onclick = () => { draw(); acts.querySelector('[data-part=memory-delete]').focus(); };
      yes.onclick = async () => { yes.disabled = no.disabled = true;
        const out = await post('/api/memory/facts/' + f.id + '/delete', {}).catch(e => reachError(e));
        if (out && out.ok) changed(T('Deleted.')); else { fail((out && out.error) || T('Not deleted.')); draw(); } };
    };
    acts.append(ed, del);
  };
  draw(); li.append(acts);
  return li;
}

// One model that did not do an entry's work in project (x: memory_routes._refused) as a readable item:
// what it did, when, and Delete, which lets Haskap plan it there again without a warning.
function memoryRefused(x, project, changed, fail){
  const li = el('li', 'mm-item'), g = el('div', 'set-grow'), acts = el('div', 'mm-acts'), del = setLink(T('Delete')); li.dataset.part = 'memory-refused-item';
  g.append(el('p', 'mm-item-t', x.words), el('p', 'mm-item-s', memoryWhen(x.at)));
  del.dataset.part = 'memory-refused-delete'; del.setAttribute('aria-label', T('Delete') + ': ' + x.words);
  del.onclick = async () => { del.disabled = true;
    const out = await post('/api/memory/refused/forget', {project, entry: x.entry, model: x.model}).catch(e => reachError(e));
    if (out && out.ok) changed(T('Deleted.')); else { del.disabled = false; fail((out && out.error) || T('Not deleted.')); } };
  acts.append(del); li.append(g, acts);
  return li;
}

// A file as Haskap shows Markdown (the page's md()), in a pop-up: title, its text (a string, or
// load() resolving to one) and ← All files when it was opened from a list (back()). acts: its own
// buttons, each [its words, its data-part, run() resolving to {error} or {ok}, words that ask once more
// or '']; one that ends well closes the pop-up.
function memoryFilePop(title, load, back, acts){
  const s = setPop(title, {wide: true, part: 'memory-file-pop'}); s.wrap.querySelector('.sheet').classList.add('mm-pop');
  s.wrap.querySelector('.set-pop-head h3').classList.add('set-mono');
  const doc = el('div', 'mem-doc'); doc.dataset.part = 'memory-doc'; s.body.append(doc);
  Promise.resolve(typeof load === 'function' ? load() : load).then(text => doc.append(md(text || '')))
    .catch(e => doc.append(el('p', 'problem', T('Could not read it. {error}', {error: e && e.message || e}))));
  if (back) { const b = el('button', null, uiArrow(false) + ' ' + T('All files')); b.type = 'button'; b.dataset.part = 'memory-file-back';
    b.onclick = () => { s.close(); back(); }; s.foot.append(b); }
  s.foot.append(el('span', 'mm-sp'));
  for (const [words, part, run, ask] of acts || []) {
    const b = el('button', null, words); b.type = 'button'; b.dataset.part = part;
    b.onclick = async () => {
      if (ask && b.dataset.armed !== '1') { b.dataset.armed = '1'; b.textContent = ask; return; }
      b.disabled = true;
      const out = await run().catch(x => ({error: String(x)}));
      if (out && !out.error) { s.close(); return; }
      b.disabled = false; doc.prepend(el('p', 'problem', (out && out.error) || T('It could not be forgotten.')));
    };
    s.foot.append(b);
  }
  const d = el('button', 'primary', T('Done')); d.type = 'button'; d.onclick = s.close; s.foot.append(d);
}

// A list of files in a pop-up, each opening rendered (memoryFilePop, with ← All files back
// here). groups: [{name (a heading, or '' for none), files: [{name, what, text | load, acts}]}]; a
// file with neither cannot be opened and is listed only. A long list (over 10) gets a search
// box.
function memoryFilesPop(title, sub, groups){
  const s = setPop(title, {part: 'memory-files-pop'}); s.wrap.querySelector('.sheet').classList.add('mm-pop');
  if (sub) s.body.append(el('p', 'mm-pop-sub', sub));
  const total = groups.reduce((n, g) => n + g.files.length, 0);
  let q = null;
  if (total > 10) {
    q = el('input', 'mm-files-search'); q.type = 'search'; q.placeholder = T('Search {n} files', {n: total});
    q.setAttribute('aria-label', q.placeholder); s.body.append(q);
  }
  const lists = [];
  for (const g of groups) {
    if (!g.files.length) continue;
    const head = g.name ? el('p', 'mm-h', g.name + ' · ' + g.files.length) : null;
    const ul = el('ul', 'mm-files');
    for (const f of g.files) {
      const li = el('li'); li._text = (f.name + ' ' + (f.what || '')).toLowerCase();
      const openable = f.text != null || f.load;
      const b = el(openable ? 'button' : 'div', 'mm-file'); if (openable) { b.type = 'button'; b.setAttribute('aria-haspopup', 'dialog'); }
      b.dataset.part = 'memory-file'; b.dataset.file = f.name;
      const n = el('span'); n.append(el('span', 'mm-fn', f.name)); if (f.what) n.append(el('span', 'mm-fw', f.what));
      b.append(n); if (openable) b.append(el('span', 'mm-chev', '›'));
      if (openable) b.onclick = () => { s.close(); memoryFilePop(f.name, f.load || f.text, () => memoryFilesPop(title, sub, groups), f.acts); };
      li.append(b); ul.append(li);
    }
    if (head) s.body.append(head);
    s.body.append(ul); lists.push([head, ul]);
  }
  if (q) q.oninput = () => { const w = q.value.trim().toLowerCase();
    for (const [head, ul] of lists) { let shown = 0;
      for (const li of ul.children) { li.hidden = !!w && !li._text.includes(w); if (!li.hidden) shown++; }
      ul.hidden = !shown; if (head) head.hidden = !shown; } };
  const d = el('button', 'primary', T('Done')); d.type = 'button'; d.onclick = s.close; s.foot.append(d);
}

// A "forget" pop-up: title, a lead line, the list of what goes, the lines under it (what stays,
// that it can't be undone), the danger button's words (disabled when the list is empty, so
// there is nothing to forget); yes() forgets and resolves to {ok, error}. Keep it is focused
// first.
function memoryForgetPop(title, lead, list, warnings, word, yes){
  const s = setPop(title, {part: 'memory-forget-pop'}); s.wrap.querySelector('.sheet').classList.add('mm-pop');
  s.body.append(el('p', 'mm-item-t', lead));
  if (list.length) { const ul = el('ul', 'mm-forget-list'); ul.dataset.part = 'memory-forget-list';
    for (const x of list) ul.append(el('li', null, x)); s.body.append(ul); }
  for (const w of warnings) s.body.append(el('p', 'mm-pop-sub', w));
  const where = setStatus(); s.body.append(where);
  const no = el('button', null, T('Keep it')), go = el('button', 'danger', word); no.type = go.type = 'button';
  go.dataset.part = 'memory-forget-go'; go.disabled = !list.length;
  no.onclick = s.close;
  go.onclick = async () => { go.disabled = no.disabled = true;
    const out = await yes();
    if (out && out.ok) { s.close(); return; }
    where.textContent = (out && out.error) || T('Nothing was forgotten.'); go.disabled = no.disabled = false; };
  s.foot.append(no, go); setTimeout(() => no.focus(), 0);
}

// Reads project key's memory (GET /api/memory?project=…: its facts, read again from finished
// runs first, and its files). Returns {settings, project}, or null (said in fail(words)).
async function memoryRead(key, fail){
  let v; try { v = await api('/api/memory?project=' + encodeURIComponent(key)); }
  catch (e) { if (fail) fail(T('Could not read its memory: {error}', {error: e})); return null; }
  if (v.error) { if (fail) fail(v.error); return null; }
  return v;
}

// Settings > Memory.
async function drawMemorySettings(page, mine){
  let v, every;
  try { [v, every] = await Promise.all([api('/api/memory'), api('/api/memory?project=*')]); }
  catch (e) { if (mine === renderSeq) page.append(el('p', 'problem', T('Could not read memory: {error}', {error: e}))); return; }
  if (mine !== renderSeq) return;
  // What the page shows: the settings, the notes for every project, the list's search and sort.
  const M = {settings: v.settings || {}, every: (every && every.project) || {facts: []}, given: {total: 0, names: []}};
  const status = setStatus(); status.dataset.part = 'memory-status';
  const tell = w => { status.textContent = w; announce(w); };
  const cards = [];
  // Dims the cards below the switch while memory is off (they stay readable and editable).
  const dim = () => { for (const c of cards) c.classList.toggle('mm-dim', !M.settings.on); };

  // 1. The one switch.
  const top = setCard(null, null, 'memory-settings'); top.dataset.part = 'memory-settings';
  const offNote = el('p', 'mm-off-note', T('Memory is off. Nothing below is given to any run or conversation, and nothing new is kept. You can still read, edit and forget what’s here.'));
  offNote.dataset.part = 'memory-off-note';
  const sw = setSwitch(!!M.settings.on, T('Remember between runs'), async next => {
    const out = await memorySave({on: next});
    if (!(out && out.ok)) { tell((out && out.error) || T('Not saved.')); return false; }
    M.settings = out.settings; offNote.hidden = !!M.settings.on; dim(); drawEvery(); drawKinds();
    // Said to screen readers only: the switch says On or Off, and the note below says what Off means.
    status.textContent = ''; announce(next ? T('Memory is on for every project, except those you left out.') : T('Memory is off.'));
    return true;
  }, 'memory-on');
  sw.dataset.part = 'memory-on';
  top.append(setRow(T('Remember between runs'),
    T('Haskap keeps the test commands that passed, how a project builds, checks, your decisions and anything you ask it to remember, for every project.'), sw));
  offNote.hidden = !!M.settings.on;
  top.append(offNote);
  if (M.settings.problem) top.append(setRow(null, null, el('p', 'problem', M.settings.problem)));
  top.append(status);
  page.append(top);

  // 2. Notes for every project.
  const everyCard = setCard(null, null, 'memory-every'); everyCard.dataset.part = 'memory-every'; cards.push(everyCard);
  const readEvery = async () => { const got = await memoryRead('*', tell); if (got) M.every = got.project; drawEvery(); };
  const drawEvery = () => {
    const g = M.given || {}, names = g.names || [];
    const line = !M.settings.on ? T('Not given while memory is off.') : !names.length ? T('Given to every project that isn’t left out.')
      : g.total > names.length ? T('Given to every project that isn’t left out ({names} and {n} more).', {names: names.join(', '), n: g.total - names.length})
        : T('Given to every project that isn’t left out ({names}).', {names: names.join(', ')});
    const row = setRow(T('Notes for every project'), line, memoryAdder(T('For every project that isn’t left out.'), async text => {
      const out = await post('/api/memory/facts', {project: '*', text}).catch(e => reachError(e));
      if (out && out.ok) { tell(T('Remembered for every project.')); readEvery(); }
      return out;
    }));
    row.querySelector('.set-d').dataset.part = 'memory-every-given';
    const facts = M.every.facts || [];
    everyCard.replaceChildren(row);
    if (!facts.length) everyCard.append(el('p', 'mm-empty', T('No notes yet. A note here is given to every project.')));
    else { const ul = el('ul', 'mm-list'); for (const f of facts) ul.append(memoryItem(f, w => { tell(w); readEvery(); }, tell)); everyCard.append(ul); }
  };
  drawEvery();
  page.append(everyCard);

  // 3. Every project, a page at a time.
  const list = setCard(null, null, 'memory-projects'); list.dataset.part = 'memory-projects'; cards.push(list);
  const tools = el('div', 'set-row mm-tools');
  const q = el('input'); q.type = 'search'; q.id = 'memory-search'; q.setAttribute('aria-label', T('Search projects and what’s remembered'));
  q.placeholder = T('Search projects and what’s remembered');
  const sort = el('select'); sort.id = 'memory-sort'; sort.setAttribute('aria-label', T('Sort projects'));
  for (const [k, t] of [['recent', T('Recently used')], ['name', T('Name')], ['largest', T('Most remembered')]]) { const o = el('option', null, t); o.value = k; sort.append(o); }
  tools.append(q, sort);
  const rows = el('div'); rows.dataset.part = 'memory-rows';
  const head = el('div', 'mm-proj mm-head'); head.setAttribute('aria-hidden', 'true');
  head.append(el('span', null, T('Project')), el('span', null, T('Remembered')), el('span', null, T('Last used')), el('span'));
  const pager = el('div', 'mm-pager'); pager.id = 'memory-pager'; pager.dataset.part = 'memory-pager';
  list.append(tools, rows, pager, el('p', 'mm-foot', T('Open a project to see what’s remembered, or to leave it out.')));
  page.append(list);

  let seq = 0, shown = 0;
  // Reads the first page (from scratch: a new search or sort, or after a change) or the next one (more).
  const read = async more => {
    const mine = ++seq;
    const off = more ? shown : 0;
    const url = '/api/memory/projects?sort=' + encodeURIComponent(sort.value) + '&q=' + encodeURIComponent(q.value.trim())
      + '&offset=' + off + '&limit=' + Math.max(MEMORY_PAGE, more ? MEMORY_PAGE : shown);
    let d; try { d = await (pager.firstChild ? api(url) : uiWait(pager, api(url), T('Loading…'))); } catch (e) { if (mine === seq) pager.textContent = T('Could not load the projects: {error}', {error: e}); return; }
    if (mine !== seq) return;
    if (!more) { rows.replaceChildren(head); shown = 0; }
    for (const r of d.projects || []) rows.append(memoryProjectRow(r, () => memoryProjectPop(r, M, changed, tell)));
    shown = off + (d.projects || []).length;
    M.given = d.given || M.given; drawEvery();
    pager.replaceChildren();
    if (!d.total && q.value.trim()) pager.append(el('span', null, T('No project or memory matches “{query}”.', {query: q.value.trim()})));
    else if (!d.total) pager.append(el('span', null, T('No projects yet. A project shows here once Haskap works on it.')));
    else {
      pager.append(el('span', null, plural(d.total, T('{shown} of {n} project', {shown, n: d.total}), T('{shown} of {n} projects', {shown, n: d.total}))));
      if (shown < d.total) { const m = setLink(T('Show more')); m.id = 'memory-more';
        m.onclick = async () => { const at = rows.children.length; m.disabled = true; await read(true); const next = rows.children[at]; if (next) next.focus(); };
        pager.append(m); }
    }
    q.placeholder = plural(d.total, T('Search {n} project and what’s remembered', {n: d.total || 0}), T('Search {n} projects and what’s remembered', {n: d.total || 0}));
  };
  // After a change in a pop-up: the list as it stands (as many rows as shown), and the notes.
  const changed = () => { read(false); };
  let typing = 0;
  q.oninput = () => { clearTimeout(typing); typing = setTimeout(() => { shown = 0; read(false); }, 200); };
  sort.onchange = () => { shown = 0; read(false); };
  await read(false);

  // 4. What is kept and what agents you invite get.
  const kinds = setCard(null, null, 'memory-kinds'); kinds.dataset.part = 'memory-kinds'; cards.push(kinds);
  const drawKinds = () => {
    const ks = M.settings.kinds || [];
    const kept = ks.filter(k => k.keep), shared = ks.filter(k => k.keep && k.share);
    const choice = M.settings.share_choice || 'custom';
    const e = el('button', null, T('Edit')); e.type = 'button'; e.id = 'memory-kinds-edit'; e.setAttribute('aria-haspopup', 'dialog');
    e.setAttribute('aria-label', T('Edit what’s remembered and shared'));
    e.onclick = () => memoryKindsPop(M, () => { drawKinds(); dim(); }, tell);
    const d = el('span'); d.dataset.part = 'memory-kinds-summary';
    d.append(kept.length === ks.length ? T('Haskap keeps everything it can.') : T('Haskap keeps {what}.', {what: memoryAnd(kept.map(memoryKindShort))}), el('br'),
      choice === 'custom' ? T('Agents you invite get: {choice} ({what}).', {choice: MEMORY_SHARE[choice][2], what: memoryAnd(shared.map(memoryKindShort))})
        : T('Agents you invite get: {choice}.', {choice: MEMORY_SHARE[choice][2]}));
    kinds.replaceChildren(setRow(T('What’s remembered and shared'), d, e));
  };
  drawKinds();
  page.append(kinds);

  // 5. Catalog entries' own memory.
  await memoryEntriesCard(page, tell);

  // 6. Forget everything.
  const forget = setCard(null, null, 'memory-forget'); forget.dataset.part = 'memory-forget';
  const fb = el('button', 'danger', T('Forget everything')); fb.type = 'button'; fb.id = 'memory-forget-all';
  fb.setAttribute('aria-haspopup', 'dialog');
  forget.append(setRow(null, T('Forgetting removes every memory file on this computer. Finished runs are not read into memory again.'), fb));
  fb.onclick = async () => {
    let d; try { d = await uiPressWait(fb, api('/api/memory/projects?sort=largest&limit=200')); } catch (e) { tell(T('Could not read what is remembered: {error}', {error: e})); return; }
    const what = [];
    const n = (d.everywhere && d.everywhere.count) || 0;
    if (n) what.push(plural(n, T('{n} note for every project', {n}), T('{n} notes for every project', {n})));
    const withSome = (d.projects || []).filter(r => r.count);
    for (const r of withSome.slice(0, 12)) what.push(r.name + ': ' + memorySummary(r.groups));
    // (Sorted by most remembered: the 200 read hold every project with something remembered,
    // unless there are more than 200 of those.)
    const more = withSome.length - 12;
    if (more > 0) what.push(plural(more, T('and what’s remembered for {n} more project', {n: more}), T('and what’s remembered for {n} more projects', {n: more})));
    memoryForgetPop(T('Forget everything?'), what.length ? T('Haskap will forget all of this, for every project:') : T('Haskap remembers nothing now.'), what,
      [T('What stays: your choices on this page, and what catalog entries keep for themselves (forget those in their own card).'),
       T('Runs that already finished aren’t read again, so this can’t be undone. New runs start filling memory again.')],
      T('Forget everything'), async () => {
        const out = await post('/api/memory/forget', {confirm: true}).catch(e => reachError(e));
        if (out && out.ok) { tell(T('Forgot everything.')); readEvery(); changed(); }
        return out;
      });
  };
  page.append(forget);
  dim();
}

// Returns: kind k's short words ("test commands").
function memoryKindShort(k){ return (MEMORY_KIND_WORDS[k.id] || [k.name, k.name.toLowerCase()])[1]; }

// One project's row (r: memory_routes._row): its name and folder, what is remembered (or Left
// out), when it was last used and ›; it opens the project's pop-up (open()). Returns the button.
function memoryProjectRow(r, open){
  const b = el('button', 'mm-proj'); b.type = 'button'; b.dataset.part = 'memory-project'; b.dataset.project = r.project;
  b.setAttribute('aria-haspopup', 'dialog'); b.setAttribute('aria-label', T('Open {name}', {name: r.name}));
  const n = el('span'); n.append(el('span', 'mm-pn', r.name), el('span', 'mm-pp', r.path));
  const rem = el('span', 'mm-rem'); rem.dataset.part = 'memory-project-remembered';
  const sum = memorySummary(r.groups);
  if (r.left_out) { rem.append(el('span', 'mm-tag', T('Left out')), el('span', 'mm-used', T('nothing kept or given'))); }
  else if (sum) rem.textContent = sum;
  else { rem.textContent = T('Nothing yet. Finished runs fill this in.'); rem.classList.add('none'); }
  const chev = el('span', 'mm-chev', '›'); chev.setAttribute('aria-hidden', 'true');
  b.append(n, rem, el('span', 'mm-used', memoryWhen(r.used)), chev);
  b.onclick = open;
  return b;
}

// A project's pop-up (r: its row): what is remembered, readable and editable; leave it out or
// remember it again; forget it; open it as files. M is the page's state; changed() after a
// change, tell(words) says what happened.
async function memoryProjectPop(r, M, changed, tell){
  const say = tell || (w => announce(w));
  const s = setPop(r.name, {wide: true, part: 'memory-project-pop'}); s.wrap.querySelector('.sheet').classList.add('mm-pop');
  const where = setStatus();
  s.body.append(uiAreaLoader());
  let v = null;
  const again = async words => { if (words) { where.textContent = words; say(words); }
    const got = await memoryRead(r.project, w => { where.textContent = w; }); if (got) { v = got; body(); } changed(); };
  const fail = w => { where.textContent = w; };
  const body = () => {
    const p = v.project, mem = v.settings || {};
    s.body.replaceChildren(); s.foot.replaceChildren();
    const used = p.used ? ' · ' + T('last used {when}', {when: memoryWhen(p.used)}) : '';
    s.body.append(el('p', 'mm-pop-sub', (p.path || r.path) + used));
    if (!mem.on) { const n = el('p', 'mm-notice'); n.dataset.part = 'memory-project-off';
      n.append(el('span', null, T('Memory is off for every project, so none of this is used now. Turn on Remember between runs to use it again.'))); s.body.append(n); }
    if (p.left_out) { const n = el('div', 'mm-notice'); n.dataset.part = 'memory-left-out';
      const back = el('button', 'small', T('Remember it again')); back.type = 'button'; back.dataset.part = 'memory-remember-again';
      back.onclick = async () => { back.disabled = true; const out = await memorySave({project: r.project, left_out: false});
        if (out && out.ok) { M.settings = out.settings; again(T('{name} is remembered again.', {name: r.name})); } else { back.disabled = false; fail((out && out.error) || T('Not saved.')); } };
      n.append(el('span', null, T('Left out. Haskap doesn’t use or add to this project’s memory. Everything below is kept.')), back); s.body.append(n); }
    else if (mem.on) s.body.append(el('p', 'mm-pop-sub', T('Haskap gives these to runs and conversations on this project. Edit or delete anything that’s wrong.')));
    const facts = p.facts || [];
    const sec = (title, group, empty, add) => {
      const mine = facts.filter(f => f.group === group);
      const box = el('div', 'mm-sec'); box.dataset.part = 'memory-section'; box.dataset.group = group;
      box.append(el('p', 'mm-h', title + (mine.length ? ' · ' + mine.length : '')));
      if (mine.length) { const ul = el('ul', 'mm-list'); for (const f of mine) ul.append(memoryItem(f, again, fail)); box.append(ul); }
      else box.append(el('p', 'mm-empty', empty));
      if (add) { const a = el('div', 'mm-add'); a.append(memoryAdder(T('For {name} only.', {name: r.name}), async text => {
        const out = await post('/api/memory/facts', {project: r.project, text}).catch(e => reachError(e));
        if (out && out.ok) again(T('Remembered for {name}.', {name: r.name}));
        return out; })); box.append(a); }
      s.body.append(box);
    };
    sec(T('Facts Haskap checked'), 'fact', T('None yet. Haskap adds what it checks in finished runs.'));
    sec(T('Your decisions'), 'decision', T('None yet. Decisions you make in conversations and runs show here.'));
    sec(T('What you asked to remember'), 'note', T('Nothing yet.'), true);
    // (A model that did not do an entry's work here: the plans Haskap makes warn of it until it is deleted or old.)
    const refused = p.refused || [];
    if (refused.length) {
      const box = el('div', 'mm-sec'), ul = el('ul', 'mm-list'); box.dataset.part = 'memory-refused';
      box.append(el('p', 'mm-h', T('Models that did not do a step') + ' · ' + refused.length));
      for (const x of refused) ul.append(memoryRefused(x, r.project, again, fail));
      box.append(ul); s.body.append(box);
    }
    if (!p.left_out) {
      const lv = el('div', 'mm-leave'); const g = el('div', 'set-grow');
      g.append(el('p', 'set-t', T('Leave this project out')), el('p', 'set-d', T('Haskap won’t use or add to this project’s memory. What’s listed here is kept, so you can bring it back any time.')));
      const b = el('button', null, T('Leave out')); b.type = 'button'; b.dataset.part = 'memory-leave-out';
      b.setAttribute('aria-label', T('Leave {name} out', {name: r.name}));
      b.onclick = async () => { b.disabled = true; const out = await memorySave({project: r.project, left_out: true});
        if (out && out.ok) { M.settings = out.settings; again(T('{name} is left out.', {name: r.name})); } else { b.disabled = false; fail((out && out.error) || T('Not saved.')); } };
      lv.append(g, b); s.body.append(lv);
    }
    s.body.append(where);
    const counts = {fact: 0, decision: 0, note: 0}; for (const f of facts) counts[f.group] = (counts[f.group] || 0) + 1;
    const forget = el('button', 'danger', T('Forget this project')); forget.type = 'button'; forget.id = 'memory-forget-project';
    forget.disabled = !facts.length && !refused.length; forget.setAttribute('aria-haspopup', 'dialog');
    forget.onclick = () => memoryForgetPop(T('Forget {name}?', {name: r.name}), T('Haskap will forget all it remembers about {name}:', {name: r.name}), [memorySummary(counts), refused.length ? T('Models that did not do a step') : ''].filter(Boolean),
      [T('Notes for every project and other projects stay.'), T('Runs that already finished aren’t read again, so this can’t be undone.')],
      T('Forget {name}', {name: r.name}), async () => {
        const out = await post('/api/memory/forget', {confirm: true, project: r.project}).catch(e => reachError(e));
        if (out && out.ok) again(T('Forgot {name}.', {name: r.name}));
        return out;
      });
    const done = el('button', 'primary', T('Done')); done.type = 'button'; done.onclick = s.close;
    const files = el('button', null, T('Open as files')); files.type = 'button'; files.dataset.part = 'memory-open-files';
    files.setAttribute('aria-haspopup', 'dialog');
    files.onclick = () => { s.close(); memoryFilesPop(T('{name} as files', {name: r.name}), T('The files Haskap writes for this project, rendered.'), [{name: '', files: MEMORY_FILES.map(([name, group, title]) => {
      const f = (p.files || []).find(x => x.name === name);
      const n = counts[group] || 0;
      const what = group === 'fact' ? plural(n, T('{n} fact Haskap checked', {n}), T('{n} facts Haskap checked', {n})) : MEMORY_COUNT[group](n);
      return {name, what: f ? what + ' · ' + (f.bytes >= 1024 ? T('{n} KB', {n: (f.bytes / 1024).toFixed(1)}) : T('{n} B', {n: f.bytes})) : what,
              text: f ? f.text : '# ' + title + '\n\n_' + T('Nothing yet.') + '_\n'};
    })}]); };
    s.foot.append(forget, el('span', 'mm-sp'), files, done);
    // Drawn again after a change: keep the keyboard in the pop-up (Escape, Tab).
    const sh = s.wrap.querySelector('.sheet');
    if (!sh.contains(document.activeElement) && document.activeElement === document.body) sh.focus({preventScroll: true});
  };
  const got = await memoryRead(r.project, w => { s.body.replaceChildren(el('p', 'problem', w)); });
  if (!got || !document.contains(s.wrap)) return;
  v = got; body();
}

// The table pop-up of what Haskap keeps and what agents you invite get: what they get now (the
// ready-made choice the ticks match, else Custom), the ready-made choices with Apply (the one in
// force "✓ Applied", doing nothing), and a row per kind with its two ticks; a kind Haskap
// doesn't keep can't be given. Each change is saved at once; changed() redraws the page's card.
function memoryKindsPop(M, changed, tell){
  const s = setPop(T('What’s remembered and shared'), {wide: true, part: 'memory-kinds-pop'});
  const sheetEl = s.wrap.querySelector('.sheet'); sheetEl.classList.add('mm-pop');
  let busy = false;
  // Saves body, then draws the pop-up again from the settings it gives back, focus back on what
  // was used (focus: a selector in the pop-up).
  const save = async (body, words, focus) => {
    if (busy) return; busy = true; sheetEl.dataset.busy = '1';
    for (const x of s.body.querySelectorAll('input,button')) x.disabled = true;
    const out = await memorySave(body);
    busy = false; delete sheetEl.dataset.busy;
    if (out && out.ok) { M.settings = out.settings; tell(words); changed(); }
    else tell((out && out.error) || T('Not saved.'));
    paint(focus);
  };
  const paint = focus => {
    const ks = M.settings.kinds || [], now = M.settings.share_choice || 'custom';
    s.body.replaceChildren();
    s.body.append(el('p', 'mm-pop-sub', T('Haskap keeps what’s ticked in the first column. Agents you invite into a conversation (by @ or on a call) get what’s ticked in the second.')));
    const box = el('div', 'mm-share');
    const headLine = el('p', 'mm-now'); headLine.dataset.part = 'memory-share-now';
    headLine.append(el('span', 'set-t', T('Agents you invite get:') + ' '), el('b', null, MEMORY_SHARE[now][0]));
    box.append(headLine);
    if (now === 'custom') box.append(el('p', 'set-d mm-share-d', MEMORY_SHARE.custom[1] + ' ' + T('Apply a ready-made choice to go back to one.')));
    const listUl = el('ul', 'mm-presets-list');
    for (const id of ['facts', 'all']) {
      const on = now === id;
      const li = el('li', on ? 'on' : null), g = el('div', 'set-grow'); li.dataset.part = 'memory-share-choice'; li.dataset.choice = id;
      g.append(el('span', 'set-t', MEMORY_SHARE[id][0]), el('span', 'set-d', MEMORY_SHARE[id][1]));
      const b = el('button', on ? 'ghost small' : 'small', on ? '✓ ' + T('Applied') : T('Apply')); b.type = 'button';
      b.setAttribute('aria-label', on ? T('Applied: {name}', {name: MEMORY_SHARE[id][0]}) : T('Apply: {name}', {name: MEMORY_SHARE[id][0]}));
      if (on) b.setAttribute('aria-disabled', 'true');
      b.onclick = () => { if (on) return; save({share_choice: id}, T('Applied: {name}.', {name: MEMORY_SHARE[id][2]}), '[data-choice=' + id + '] button'); };
      li.append(g, b); listUl.append(li);
    }
    box.append(el('p', 'mm-h', T('Ready-made choices')), listUl);
    s.body.append(box);
    const t = el('table', 'mm-ktable'), hr = el('tr');
    for (const h of ['', T('Haskap keeps'), T('Agents you invite get')]) { const th = el('th', null, h); th.scope = 'col'; hr.append(th); }
    const thead = el('thead'); thead.append(hr); const tb = el('tbody'); t.append(thead, tb);
    for (const k of ks) {
      const words = MEMORY_KIND_WORDS[k.id] || [k.name, k.name.toLowerCase()];
      const tr = el('tr'); tr.dataset.kind = k.id;
      const name = el('td'); name.append(el('span', 'set-t', words[0]), el('span', 'set-d', k.group === 'fact' ? T('Seen in finished runs') : T('From you')));
      const cell = (mode, checked, disabled) => {
        const td = el('td'), c = el('input'); c.type = 'checkbox'; c.checked = checked; c.disabled = disabled;
        c.dataset.mode = mode; c.dataset.kind = k.id;
        c.setAttribute('aria-label', mode === 'keep' ? T('Haskap keeps {what}', {what: words[1]}) : T('Agents you invite get {what}', {what: words[1]}));
        if (disabled) c.title = T('Haskap doesn’t keep this, so there’s nothing to give.');
        c.onchange = () => {
          const v = c.checked;
          save(mode === 'keep' ? {kinds: {[k.id]: v}} : {share: {[k.id]: v}},
            mode === 'keep' ? (v ? T('Haskap keeps {what}.', {what: words[1]}) : T('Haskap stops keeping {what}. What’s already kept stays until you delete it.', {what: words[1]}))
              : v ? T('Agents you invite now get {what}.', {what: words[1]}) : T('Agents you invite no longer get {what}.', {what: words[1]}),
            'input[data-mode=' + mode + '][data-kind=' + k.id + ']');
        };
        td.append(c); return td;
      };
      tr.append(name, cell('keep', !!k.keep, false), cell('share', !!(k.keep && k.share), !k.keep)); tb.append(tr);
    }
    const wrap = el('div', 'mm-ktable-box'); wrap.append(t); s.body.append(wrap);
    if (focus) { const c = s.body.querySelector(focus); if (c) c.focus({preventScroll: true}); }
    if (document.activeElement === document.body) sheetEl.focus({preventScroll: true});
  };
  paint('');
  const d = el('button', 'primary', T('Done')); d.type = 'button'; d.onclick = s.close; s.foot.append(d);
}

// Settings > Memory's "Catalog entries": what each installed entry keeps for itself (GET
// /api/entry-memory: harness.entries.setup.memories), a row each with Open (its files in a
// pop-up, each rendered with md()) and Forget (a pop-up listing what goes); nothing when no
// installed entry keeps anything. tell(words) says what happened.
async function memoryEntriesCard(page, tell){
  let d; try { d = await api('/api/entry-memory'); } catch (_) { return; }
  const list = d.entries || []; if (!list.length) return;
  const card = setCard(T('Catalog entries'), T('What installed entries keep for themselves. Each reads only its own.'), 'memory-entries');
  card.dataset.part = 'memory-entries';
  const size = n => typeof esSize === 'function' ? esSize(n) : '';
  const ago = t => typeof esAgo === 'function' ? esAgo(t) : memoryWhen(t);
  for (const k of list) {
    const r = el('div'); r.className = 'mm-entry';
    const draw = kk => {
      const total = (kk.groups || []).reduce((n, g) => n + g.items.length, 0);
      if (!total) { r.replaceChildren(setRow(kk.name, T('{name} keeps nothing now.', {name: kk.name}))); return; }
      const open = setLink(T('Open')), forget = setLink(T('Forget'));
      open.dataset.part = 'memory-entry-open-files'; forget.dataset.part = 'memory-entry-forget';
      open.setAttribute('aria-label', T('Open what {name} keeps', {name: kk.name})); forget.setAttribute('aria-label', T('Forget what {name} keeps', {name: kk.name}));
      open.setAttribute('aria-haspopup', 'dialog'); forget.setAttribute('aria-haspopup', 'dialog');
      // Forgets one thing, or lets the entry use one that waited for the person's yes (its `use`), then lists the rest.
      const act = async (it, what) => {
        const out = await post('/api/entries/' + encodeURIComponent(kk.id) + '/kept/' + what, {item: it.id});
        if (!out || out.error) return out;
        if (what === 'forget') tell(T('Forgot {name}.', {name: it.name}));
        const got = await api('/api/entry-memory?entry=' + encodeURIComponent(kk.id)).catch(() => null);
        draw((got && (got.entries || [])[0]) || {...kk, groups: []});
        const again = r.querySelector('[data-part="memory-entry-open-files"]'); if (again) again.click();
        return out;
      };
      const facts = [kk.summary || T('Nothing yet'), size(kk.size), kk.changed ? T('changed {when}', {when: ago(kk.changed)}) : ''].filter(Boolean).join(' · ');
      const links = el('div', 'set-links'); links.append(open, forget);
      const row = setRow(kk.name, facts, links); row.dataset.part = 'memory-entry'; row.dataset.entry = kk.id;
      row.querySelector('.set-d').dataset.part = 'memory-entry-summary';
      r.replaceChildren(row);
      open.onclick = () => memoryFilesPop(T('{name}’s memory', {name: kk.name}), T('What {name} keeps from run to run. Open a file to read it.', {name: kk.name}),
        kk.groups.map(g => ({name: g.name, files: g.items.map(it => ({
          name: it.name, what: [it.detail, size(it.size), it.changed ? ago(it.changed) : ''].filter(Boolean).join(' · '),
          load: it.id ? async () => (await api('/api/entries/' + encodeURIComponent(kk.id) + '/kept-item?item=' + encodeURIComponent(it.id))).text : null,
          acts: it.id ? [...(it.use ? [[it.use, 'memory-file-use', () => act(it, 'use'), '']] : []),
            [T('Forget'), 'memory-file-forget', () => act(it, 'forget'), T('Forget it?')]] : [],
        }))})));
      forget.onclick = () => {
        const items = kk.groups.flatMap(g => g.items);
        const what = items.length <= 10 ? items.map(it => it.name + (it.detail ? ': ' + it.detail : ''))
          : String(kk.summary || '').split(', ').filter(Boolean);
        memoryForgetPop(T('Forget what {name} keeps?', {name: kk.name}), T('{name} will start from nothing next time. These go, with any packages it installed:', {name: kk.name}), what,
          [...(kk.moved ? [T('It is kept in {folder}, where you moved it: everything in that folder is deleted.', {folder: kk.moved})] : []),
            T('Haskap’s own memory on this page stays.'), T('This can’t be undone.')], T('Forget it'), async () => {
            const out = await post('/api/entries/' + encodeURIComponent(kk.id) + '/home/delete', {confirm: true}).catch(x => ({error: String(x)}));
            if (!out || out.error) return {ok: false, error: (out && out.error) || T('It could not be forgotten.')};
            tell(T('Forgot what {name} kept.', {name: kk.name}));
            const got = await api('/api/entry-memory?entry=' + encodeURIComponent(kk.id)).catch(() => null);
            draw((got && (got.entries || [])[0]) || {...kk, groups: []});
            return {ok: true};
          });
      };
    };
    draw(k); card.append(r);
  }
  page.append(card);
}
