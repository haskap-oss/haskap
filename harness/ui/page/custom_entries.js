// harness/ui/page/custom_entries.js
// Purpose: The person's custom entries (harness.custom_entries), tools connected to Haskap as entries of
//   their own: their section of the Catalog (New entry, made with Haskap in a chat; each with who made it, Open folder, Share, Update, Remove;
//   those that wait for the person say why), its pop-ups (making, changing, looking at one, sharing,
//   removing) and its rows in Trash; and the one quiet card in a chat: make a new entry (Start) or save
//   something as an agent, a workflow or a custom entry (harness.haskap_agents.saving), how making an entry goes, what it can
//   access before Add, one a teammate sent.
// Used by: page/catalog.js (renderCatalog: ceShelf), page/new_planner.js (draw: ceChat), page/plan.js
//   (ceMadeBy, a step's credit line), page/trash.js (ceTrash). Reads and posts /api/custom-entries
//   (harness.ui.custom_entries_routes).
//
// An entry's own words (its name, its summary) are always drawn as text. What it can access is said in
// Haskap's words, from its checked manifest (ceAccess), the same wherever it is approved.

const CE_CSS = `
.ce-top{display:flex;align-items:center;justify-content:space-between;gap:16px}
.ce-top>.cat-blurb{min-width:0}.ce-top>.aw-split{flex:none}
.ce-place{direction:ltr;unicode-bidi:isolate;overflow-wrap:anywhere}
.ce-by{font-size:12.5px;color:var(--dim)}
.ce-list{margin:0;padding-inline-start:18px;display:grid;gap:4px;font-size:13.5px;overflow-wrap:anywhere}
.ce-more>summary{cursor:pointer;font-size:13px}
.ce-more .cat-facts,.ce-card .cat-facts{margin:8px 0 0;font-size:13.5px}
.ce-card{display:grid;gap:8px;min-width:0;margin:14px 0 0;padding:14px 16px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised)}
.ce-card h4{margin:0;font-size:15px;overflow-wrap:anywhere}.ce-card p{margin:0;font-size:13.5px;overflow-wrap:anywhere}
.ce-card.ce-quiet{padding:8px 12px;border-color:var(--line-soft);background:transparent}
.ce-acts{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:2px}
.ce-form{display:grid;gap:12px;min-width:0}.ce-form label{display:grid;gap:4px;font-size:13.5px;min-width:0}.ce-form label[hidden]{display:none}
.ce-form input,.ce-form select,.ce-form textarea{width:100%;max-width:100%;box-sizing:border-box;font:inherit}
.ce-form textarea{min-height:84px;resize:vertical}
.ce-save{display:flex;flex-wrap:wrap;gap:10px 12px}.ce-save label{display:grid;gap:4px;flex:1 1 190px;min-width:0;font-size:13px}
.ce-save input,.ce-save select{width:100%;max-width:100%;box-sizing:border-box;font:inherit;min-height:38px}
.ce-said{white-space:pre-wrap;max-height:220px;overflow:auto;margin:6px 0 0!important}
.ce-check{display:flex;gap:8px;align-items:baseline;font-size:14px}
.ce-diff{margin:0;max-height:min(46vh,420px);overflow:auto;padding:10px 12px;border:1px solid var(--line-soft);border-radius:var(--r-box);
  background:var(--bg);font-family:var(--mono);font-size:12px;line-height:1.5;white-space:pre;direction:ltr;text-align:left}
[data-part=ce-look-dialog] .body>p{margin:0 0 8px}
.ce-changed{display:grid;gap:8px;min-width:0;margin:12px 0}.ce-changed h5{margin:0;font-size:14px}
@media(max-width:620px){.ce-card{padding:12px}dl[data-part=ce-access]{grid-template-columns:minmax(0,1fr);gap:2px}dl[data-part=ce-access] dd{margin-bottom:6px}}
`;
(() => { const s = document.createElement('style'); s.id = 'custom-entries-css'; s.textContent = CE_CSS; document.head.append(s); })();

const CE_API = '/api/custom-entries';
// Sends body to path of theirs. Returns the answer, or {error}.
const cePost = (path, body) => post(CE_API + path, body || {}).catch(e => reachError(e));
// The path of entry slug's action.
const ceOf = (slug, action) => '/e/' + encodeURIComponent(slug) + '/' + action;
// A paragraph (tag) of an entry's own words: always text, in its own direction.
function ceTold(tag, words){ const p = el(tag, null, words); p.dir = 'auto'; return p; }
// A button with words and what it does; kind is its class.
function ceButton(words, part, run, kind){
  const b = el('button', kind || 'small ghost', words); b.type = 'button'; b.dataset.part = part; b.onclick = () => run(b);
  return b;
}
// Says error in box (one line, read aloud), or clears it.
function ceSay(box, error){ box.textContent = error || ''; box.hidden = !error; }
// Returns: an empty line for what went wrong.
function ceProblem(){ const p = el('p', 'problem'); p.setAttribute('role', 'alert'); p.hidden = true; return p; }

// Returns: who made an entry, as it is said wherever it is named, from its made_by ({who, name}).
function ceMadeBy(by){
  if (by && by.who === 'you') return T('Custom entry, made by you');
  return by && by.name ? T('Custom entry, made by {name}', {name: by.name}) : T('Custom entry, maker not known');
}

// What entry x can access, as a list of facts in Haskap's words (harness.custom_entries.shown.can), and
// what each of its ways to run does, in its maker's.
function ceAccess(x){
  const dl = el('dl', 'cat-facts'); dl.dataset.part = 'ce-access';
  for (const r of x.access || []) {
    if (r.says.length === 1) { catalogFact(dl, r.what, r.told ? ceTold('span', r.says[0]) : r.says[0]); continue; }
    const ul = el('ul', 'ce-list'); for (const t of r.says) ul.append(r.told ? ceTold('li', t) : el('li', null, t));
    catalogFact(dl, r.what, ul);
  }
  return dl;
}

// The pop-up with entry x's own Setup, the one every entry has (page/entry_setup.js drawEntrySetup): its
// accounts, services, licences and what it keeps. again runs once it closes.
async function ceSetup(x, again){
  const s = sheet(T('Set up {name}', {name: x.name}), 'cat-pop'); s.wrap.dataset.part = 'ce-setup-dialog';
  const box = el('div'), out = ceProblem(); s.body.append(box, out);
  s.foot.append(ceButton(T('Close'), 'ce-setup-close', s.close, 'ghost'));
  const r = await uiWait(box, api('/api/catalog/' + encodeURIComponent(x.id)).catch(e => reachError(e)));
  if (r.error) ceSay(out, r.error); else drawEntrySetup(box, r);
  // (However it is closed: what was missing may be connected now.)
  const gone = setInterval(() => { if (!s.wrap.isConnected) { clearInterval(gone); again(); } }, 500);
}

// Opens the folder of entry slug ('' the one that holds them all) on this computer.
async function ceOpenFolder(slug){
  const r = await cePost(slug ? ceOf(slug, 'open') : '/open');
  if (r.error) notifySaved(r.error, {part: 'ce-note'});
}

// ------------------------------------------------------------------ the Catalog's section

// The last answer of GET /api/custom-entries, for the pop-ups of the section.
let ceData = {entries: [], received: [], local: false};

// Adds the tab and the section of the person's custom entries to the Catalog page, after its shelves.
function ceShelf(page, tabs){
  const tab = el('button', null, T('Custom') + ' '); tab.type = 'button'; tab.title = T('Custom entries'); tab.setAttribute('role', 'tab');
  tab.id = 'cat-tab-custom'; tab.dataset.tab = 'custom'; tab.setAttribute('aria-controls', 'cat-shelf-custom');
  const count = el('span', 'tab-count', ''); tab.append(count); tab.onclick = () => catalogSelect('custom', false); tabs.append(tab);
  const sec = el('section', 'cat-shelf'); sec.id = 'cat-shelf-custom'; sec.dataset.shelf = 'custom'; sec.dataset.part = 'catalog-shelf'; sec.hidden = true;
  sec.setAttribute('role', 'tabpanel'); sec.setAttribute('aria-labelledby', tab.id);
  page.append(sec);
  ceFill(sec, count);
}

// Reads the entries and draws them in section sec; again every few seconds while one is made or checked.
async function ceFill(sec, count){
  let r;
  try { r = await (sec.firstChild ? api(CE_API) : uiWait(sec, api(CE_API))); } catch (e) { r = reachError(e); }
  if (r.error) { sec.textContent = ''; sec.append(el('div', 'problem', r.error)); return; }
  ceData = r;
  const again = () => ceFill(sec, count), rows = [...r.received, ...r.entries], held = sec.contains(document.activeElement);
  count.textContent = '(' + rows.length + ')';
  sec.textContent = '';
  const top = el('div', 'ce-top'); top.dataset.part = 'ce-top';
  top.append(el('p', 'cat-blurb', T('For jobs you repeat: made once, then any agent or plan can use it.')), ceNew(r.local && rows.length > 0, again));
  sec.append(top);
  if (rows.length) { const grid = el('div', 'cat-grid'); for (const x of rows) grid.append(ceEntry(x, again)); sec.append(grid); }
  else {
    // Empty: the Library's empty state (page/library.js .pcard.lib-empty).
    const none = el('section', 'pcard lib-empty'); none.dataset.part = 'ce-none';
    none.append(el('h3', null, T('No entries of your own yet')),
      el('p', null, T('Choose New entry and tell Haskap what it should do. It builds it, tests it and shows you what it can access before anything uses it.')));
    sec.append(none);
  }
  if (held) { const b = top.querySelector('button'); if (b) b.focus(); }
  if (rows.some(x => x.state === 'running' || x.state === 'edited' && !x.problems.length)) setTimeout(() => { if (sec.isConnected && !document.querySelector('.modal,[data-part=ce-menu]')) again(); else if (sec.isConnected) setTimeout(again, 4000); }, 4000);
}

// New entry: its main part opens a new conversation with Haskap (page/new_planner.js npStartEntry), as New
// agent does; the arrow beside it holds what is needed now and then: an entry somebody sent, and the
// folder of the person's own when it can be opened here (files). again draws the section anew.
function ceNew(files, again){
  const wrap = el('div', 'aw-split'), more = el('button', 'primary small aw-more'); more.type = 'button'; more.dataset.part = 'ce-more';
  more.setAttribute('aria-label', T('More entry actions'));
  awSplitMenu(wrap, more, 'ce-menu', item => {
    item('import', T('Add one someone sent you'), () => ceImport(again));
    if (files) item('files', T('Show their files'), () => ceOpenFolder(''));
  });
  wrap.append(ceButton(T('New entry'), 'ce-new', () => npStartEntry(), 'primary small'), more);
  return wrap;
}

// The words of a state that waits for the person or for Haskap ('' for an entry that can be used).
function ceStateWords(x){
  return {received: T('Not approved yet'), new: x.passed ? T('Ready to add') : T('Not approved yet'),
    changed: x.updating ? T('New version ready') : T('Changed since you approved it'),
    unchecked: T('Not checked yet'), edited: x.problems && x.problems.length ? T('Your change did not pass Haskap’s checks') : T('You changed it: Haskap checks it next'), failed: T('Did not pass Haskap’s checks'), running: T('Haskap is working on it…'),
    broken: T('Cannot be used')}[x.state] || '';
}

// One entry's card in the section: its name, the state that waits, who made it, what it does, what it can
// access behind a details, and its actions.
function ceEntry(x, again){
  const c = el('div', 'cat-card'); c.dataset.part = 'ce-entry'; c.dataset.state = x.state; c.dataset.slug = x.slug || x.received || '';
  c.append(el('h4', null, x.name || T('A custom entry')));
  const state = ceStateWords(x);
  if (state) { const n = el('div', 'cat-needs'), s = el('span', x.state === 'running' ? 'dim' : 'cat-need'); uiSay(s, state, x.state === 'running'); uiInStep(s); s.dataset.part = 'ce-state'; n.append(s); c.append(n); }
  c.append(el('div', 'ce-by', ceMadeBy(x.made_by) + (x.state === 'ready' ? ' · ' + T('version {version}', {version: x.version}) : '')));
  if (x.summary) c.append(ceTold('p', x.summary));
  if (x.only) c.append(el('p', 'dim', T('Only your agent {name} uses it.', {name: x.only})));
  if (x.problem) c.append(el('p', 'problem', x.problem));
  if ((x.problems || []).length) { const ul = el('ul', 'ce-list'); for (const p of x.problems) ul.append(el('li', null, p)); c.append(ul); }
  if (x.works && ['changed', 'edited', 'running', 'failed', 'broken'].includes(x.state)) c.append(el('p', 'dim', T('The version from before works meanwhile.')));
  if ((x.missing || []).length) c.append(el('p', 'cat-need', T('Connect {accounts} in its Setup first.', {accounts: x.missing.join(', ')})));
  if ((x.untried || []).length) { const ul = el('ul', 'ce-list'); ul.dataset.part = 'ce-untried'; for (const p of x.untried) ul.append(el('li', null, p)); c.append(el('p', 'dim', T('Not tried yet:')), ul); }
  if (x.access && x.state === 'ready') { const d = el('details', 'ce-more'); d.append(el('summary', null, T('What it can access')), ceAccess(x)); c.append(d); }
  const acts = el('div', 'cat-card-acts'), out = ceProblem(), add = (...b) => acts.append(...b);
  const look = words => ceButton(words, 'ce-look', () => ceLook(x, again), 'small');
  if (x.state === 'received') add(look(T('Look at it')), ceButton(T('Not now'), 'ce-discard', async b => { b.disabled = true; await cePost('/received/' + x.received + '/discard'); again(); }));
  else if (x.state === 'new') add(look(T('Look at it')));
  else if (x.state === 'changed') add(look(T('See what changed')));
  else if (x.state === 'unchecked' || x.state === 'failed' || x.state === 'edited' && x.problems.length) add(ceButton(T('Check again'), 'ce-check', async b => {
    b.disabled = true; const r = await cePost(ceOf(x.slug, 'check')); if (r.error) { b.disabled = false; ceSay(out, r.error); } else again(); }, 'small'));
  if (x.run_id && (x.state === 'running' || x.state === 'failed')) add(ceRunLink(x.run_id));
  if (x.setup) add(ceButton(T('Setup'), 'ce-setup', () => ceSetup(x, again), (x.missing || []).length ? 'small' : ''));
  if (x.slug) {
    if (ceData.local) add(ceButton(T('Open folder'), 'ce-open', () => ceOpenFolder(x.slug)));
    if (['ready', 'edited'].includes(x.state)) add(ceButton(T('Share'), 'ce-share', () => ceShare(x)));
    if (x.approved && x.state !== 'running' && x.state !== 'broken') add(ceButton(T('Update'), 'ce-update', () => ceMake({from: {kind: 'entry', slug: x.slug}, name: x.name}, again)));
    if (x.state !== 'running') add(ceButton(T('Remove'), 'ce-remove', () => ceRemove(x, again)));
  }
  for (const b of acts.querySelectorAll('button')) b.setAttribute('aria-label', b.textContent + ': ' + (x.name || T('A custom entry')));
  c.append(acts, out);
  return c;
}

// A link to run id, opened here.
function ceRunLink(id){
  const a = el('a', 'small', T('Open the run')); a.href = '#entryrun/' + encodeURIComponent(id); a.dataset.part = 'ce-run';
  return a;
}

// ------------------------------------------------------------------ approving one

// The pop-up in which the person looks at entry x (one in its folder, changed there, or sent by somebody)
// and approves exactly the version they were shown.
async function ceLook(x, again){
  const s = sheet(x.name || T('A custom entry'), 'cat-pop cat-pop-doc'); s.wrap.dataset.part = 'ce-look-dialog';
  ceLookInto(s.body, x);
  if (x.state === 'changed') {
    const box = el('div', 'ce-changed'); box.append(el('h5', null, T('What changed'))); s.body.insertBefore(box, s.body.querySelector('[data-part=ce-access]'));
    const r = await uiWait(box, api(CE_API + ceOf(x.slug, 'changes')).catch(e => reachError(e)), T('Loading…'));
    const pre = el('pre', 'ce-diff', r.error || r.text || ''); pre.tabIndex = 0; pre.setAttribute('aria-label', T('What changed')); pre.dataset.part = 'ce-diff'; box.append(pre);
  }
  const out = ceProblem(); s.body.append(out);
  s.foot.style.display = 'flex';
  s.foot.append(ceButton(T('Cancel'), 'ce-look-cancel', s.close, 'ghost'));
  if (!x.problem) s.foot.append(ceButton(ceApproveWords(x), 'ce-approve', async b => {
    b.disabled = true; const r = await ceApprove(x);
    if (r.error) { b.disabled = false; ceSay(out, r.error); return; }
    s.close(); again(); }, 'primary'));
}

// What the person reads of x before they approve it: who it is from, that nothing of it has run, and what
// it can access.
function ceLookInto(box, x){
  box.append(el('p', 'ce-by', ceMadeBy(x.made_by)));
  if (x.summary) box.append(ceTold('p', x.summary));
  if (x.received) box.append(el('p', null, x.replaces ? T('It is a new version of an entry you have. Nothing of it has run.') : T('It is somebody else’s program. Nothing of it has run, and it runs only if you add it.')));
  if (x.problem) box.append(el('p', 'problem', x.problem));
  else if (!x.passed) box.append(el('p', 'dim', T('Haskap checks it first: it can be used once it passes.')));
  if (x.access) box.append(ceAccess(x));
}
// The words of the button that approves x.
const ceApproveWords = x => x.state === 'changed' ? T('Approve this version') : x.passed ? T('Add') : T('Add and check it');
// Approves x as the version shown (its hash); chat cid ('' for none) then says how its checks go. Returns
// the answer.
const ceApprove = (x, cid) => cePost(x.received ? '/received/' + x.received + '/approve' : ceOf(x.slug, 'approve'), {seen: x.digest, conversation: cid || ''})
  .then(r => { if (r.why) notifySaved(r.why, {part: 'ce-note'}); return r; });

// ------------------------------------------------------------------ making and changing one

// The pop-up that starts the run that makes an entry from o ({from, name, about, model, offer, conversation}:
// what a chat's card offers, with another agent, model or limit), or changes one (from.kind "entry"). done
// runs once it has started.
async function ceMake(o, done){
  const change = o.from && o.from.kind === 'entry';
  const s = sheet(change ? T('Update “{name}”', {name: o.name}) : T('Make a custom entry')); s.wrap.dataset.part = 'ce-make-dialog';
  const form = el('div', 'ce-form'), out = ceProblem(), field = (words, control) => { const l = el('label'); l.append(el('span', null, words), control); form.append(l); return control; };
  const pick = (rows, at) => { const sel = el('select'); for (const [v, words] of rows) { const op = el('option', null, words); op.value = v; sel.append(op); } if (at != null) sel.value = at; return sel; };
  s.body.append(el('p', null, T('An agent connects it to Haskap in a run you can watch and stop, and Haskap tests it. You see what it can access before it is used.')), form, out);
  const name = change ? null : field(T('Name'), el('input'));
  if (name) { name.type = 'text'; name.maxLength = 48; name.value = o.name || ''; name.dataset.part = 'ce-name'; }
  const about = field(change ? T('What should change') : o.from.kind === 'idea' ? T('What it should do') : T('What it should do (optional)'), el('textarea')); about.value = o.about || ''; about.dataset.part = 'ce-about';
  const who = await uiWait(s.body, api(CE_API + '/who').catch(e => reachError(e)), T('Loading…'));
  if (who.error) { ceSay(out, who.error); }
  const agents = (who.agents || []).filter(a => a.installed && a.models.length);
  const usual = agents.find(a => a.models.some(m => m.ref === o.model)) || agents.find(a => a.id === (who.usual || {}).agent) || agents[0];
  const agent = field(T('Agent'), pick(agents.map(a => [a.id, a.name]), usual && usual.id)); agent.dataset.part = 'ce-agent';
  const model = field(T('Model'), el('select')); model.dataset.part = 'ce-model';
  const models = () => { const a = agents.find(y => y.id === agent.value); model.textContent = '';
    for (const m of a ? a.models : []) { const op = el('option', null, m.model + ' · ' + m.route_name); op.value = m.ref; op.dataset.spends = m.spends ? '1' : ''; model.append(op); }
    if (a && a.models.some(m => m.ref === o.model)) model.value = o.model; limit(); };
  // (A limit is asked for only on a model that spends money: a plan's or a local one has its own.)
  const usd = field(T('Spending limit') + ' ($)', el('input')); usd.type = 'number'; usd.min = '0.1'; usd.step = 'any'; usd.dir = 'ltr'; usd.value = who.max_usd || ''; usd.dataset.part = 'ce-usd';
  const limit = () => { const op = model.selectedOptions[0]; usd.parentNode.hidden = !(op && op.dataset.spends); };
  agent.onchange = models; model.onchange = limit; models();
  if (!who.error && !agents.length) ceSay(out, T('No agent here can make it: install Claude Code or Codex and connect a model first.'));
  s.foot.append(ceButton(T('Cancel'), 'ce-make-cancel', s.close, 'ghost'), ceButton(T('Start'), 'ce-make-start', async b => {
    b.disabled = true; ceSay(out, '');
    const asked = {from: o.from, name: name ? name.value.trim() : '', about: about.value.trim(), agent: agent.value, model: model.value, max_usd: usd.value,
      offer: o.offer || '', conversation: o.conversation || '', request_id: rid};
    const r = await uiWait(s.body, cePost('/make', asked), T('Starting…'));
    if (r.error || !r.run_id) { b.disabled = false; ceSay(out, r.error || T('It could not be started.')); return; }
    s.close(); if (done) done(r); }, 'primary'));
  const rid = requestId();
  (name || about).focus();
}

// Import: a file somebody sent. It is unpacked and read, never run, and waits in the section.
function ceImport(again){
  const input = el('input'); input.type = 'file'; input.accept = '.haskap-entry'; input.hidden = true; input.id = 'ce-import-file'; document.body.append(input);
  input.onchange = async () => {
    const f = (input.files || [])[0]; input.remove(); if (!f) return;
    const data = await new Promise(done => { const r = new FileReader(); r.onload = () => done(String(r.result).split(',')[1] || ''); r.onerror = () => done(''); r.readAsDataURL(f); });
    const r = await cePost('/import', {data});
    if (r.error) notifySaved(r.error, {part: 'ce-note'}); else again();
  };
  input.click();
}

// ------------------------------------------------------------------ sharing and removing

// Share: what is sent (its folder, nothing else), to a crew or as a file; what may not be sent is
// named (in the server's words), and nothing is sent until it is taken out.
async function ceShare(x){
  const s = sheet(T('Share “{name}”', {name: x.name})); s.wrap.dataset.part = 'ce-share-dialog';
  const r = await uiWait(s.body, api(CE_API + ceOf(x.slug, 'outgoing')).catch(e => reachError(e))), out = ceProblem();
  s.foot.append(ceButton(T('Close'), 'ce-share-close', s.close, 'ghost'));
  if (r.error) { ceSay(out, r.error); s.body.append(out); return; }
  s.body.append(el('p', null, T('Only its folder is sent: no keys, accounts, runs or conversations. Whoever gets it has to approve it before it runs.')));
  const d = el('details', 'ce-more'), ul = el('ul', 'ce-list'); ul.dataset.part = 'ce-files'; for (const f of r.files) ul.append(el('li', null, f.path));
  d.append(el('summary', null, T('What is sent') + ' · ' + plural(r.files.length, T('{n} file', {n: r.files.length}), T('{n} files', {n: r.files.length}))), ul); s.body.append(d);
  if (r.stops.length) {
    const list = el('ul', 'ce-list'); list.dataset.part = 'ce-stops';
    for (const y of r.stops) list.append(el('li', null, y.said));
    s.body.append(list); return;
  }
  const acts = el('div', 'ce-acts');
  for (const c of r.crews) acts.append(ceButton(T('Send to {crew}', {crew: c.name || c.people.join(', ')}), 'ce-send', async b => {
    b.disabled = true; const z = await cePost(ceOf(x.slug, 'share'), {crew: c.id});
    if (z.error) { b.disabled = false; ceSay(out, z.error); return; }
    b.textContent = T('Sent to {people}', {people: z.to.join(', ')}); announce(b.textContent); }, 'small'));
  acts.append(ceButton(T('Save as a file'), 'ce-file', () => ceSave(x.slug, out)));
  s.body.append(acts, out);
}

// Saves entry slug as one file in the browser's downloads; what went wrong is said in out.
async function ceSave(slug, out){
  const r = await fetch(CE_API + ceOf(slug, 'file'), {headers: {'X-Haskap-Session': SESSION}}).catch(() => null);
  if (!r || !r.ok) { ceSay(out, ((r && await r.json().catch(() => null)) || {}).error || T('Could not reach Haskap.')); return; }
  const url = URL.createObjectURL(await r.blob()), a = el('a'); a.href = url; a.download = slug + '.haskap-entry';
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// Remove: asked first; its folder goes to Trash, or stays where it is.
function ceRemove(x, again){
  const s = sheet(T('Remove “{name}”?', {name: x.name})); s.wrap.dataset.part = 'ce-remove-dialog';
  const keep = el('input'); keep.type = 'checkbox'; keep.dataset.part = 'ce-keep';
  const row = el('label', 'ce-check'); row.append(keep, el('span', null, T('Keep its folder where it is'))); const out = ceProblem();
  s.body.append(el('p', null, T('No plan can use it any more. Its folder moves to Trash, where you can restore it.')), row, out);
  const cancel = ceButton(T('Cancel'), 'ce-remove-cancel', s.close, 'ghost');
  s.foot.append(cancel, ceButton(T('Remove'), 'ce-remove-yes', async b => {
    b.disabled = true; const r = await cePost(ceOf(x.slug, 'remove'), {keep_folder: keep.checked});
    if (r.error) { b.disabled = false; ceSay(out, r.error); return; }
    s.close(); if (typeof loadAgentTrash === 'function') loadAgentTrash(); again(); }, 'primary danger'));
  setTimeout(() => cancel.focus(), 0);
}

// The removed ones in Trash: each with Restore (it is approved again before it can be used) and Delete
// permanently, asked first. Returns the section.
function ceTrash(items){
  const sec = el('section', 'trash-agents'); sec.dataset.part = 'trash-custom-entries';
  const h = el('h4', null, T('Custom entries')); h.id = 'trash-ce-heading'; sec.setAttribute('aria-labelledby', h.id);
  const ul = el('ul', 'trash-list');
  for (const it of items) {
    const li = el('li', 'trash-item'), info = el('div', 'ti'), acts = el('div', 'ta'); li.dataset.part = 'trash-custom-entry';
    info.append(el('div', 'tn', it.name), el('div', 'tm', T('Moved to Trash {when}', {when: trashDay((it.trashed_at || 0) * 1000)})));
    const go = async (action, said) => { const x = await cePost('/trash/' + encodeURIComponent(it.slug) + '/' + action); loadAgentTrash(); projToast(x.ok ? said : x.error); render(); };
    acts.append(ceButton(T('Restore'), 'trash-ce-restore', () => go('restore', T('Restored: {name}.', {name: it.name})), 'small'),
      ceButton(T('Delete permanently'), 'trash-ce-purge', () => {
        const s = sheet(T('Delete permanently?'), 'purge-sheet');
        s.body.append(el('p', 'del-why', T('“{name}” is deleted. You cannot undo this.', {name: it.name})));
        const no = ceButton(T('Cancel'), 'trash-ce-cancel', s.close, ''); s.foot.append(no, ceButton(T('Delete permanently'), 'trash-ce-yes', () => { s.close(); go('purge', T('Deleted permanently.')); }, 'primary danger'));
        setTimeout(() => no.focus(), 0); }, 'small danger'));
    li.append(info, acts); ul.append(li);
  }
  sec.append(h, ul);
  return sec;
}

// ------------------------------------------------------------------ the one card in a chat

// The card last drawn of each conversation: {node, key}; and whether one is being read.
const ceCards = new Map();

// Keeps the one card of conversation cid (view v) last, after its messages msgs and its plan and run
// notes (hidden while it has nothing to say): read again when the conversation changed, and every few
// seconds while an entry is made.
function ceChat(cid, v, msgs, refresh){
  if (!(v.runs || []).length && !v.save && !v.crew) return;
  let c = ceCards.get(cid); if (!c) { ceCards.set(cid, c = {node: el('div'), key: '', timer: 0, at: null}); c.node.addEventListener('focusin', e => { c.at = e.target; }); c.node.addEventListener('focusout', () => { if (c.node.isConnected) c.at = null; }); }
  c.node.dataset.part = 'ce-chat'; c.node.hidden = !c.node.firstChild; msgs.parentNode.append(c.node);
  // (What the person types in it stays under their hands while the chat is drawn again.)
  if (c.at && c.node.contains(c.at) && document.activeElement === document.body) c.at.focus({preventScroll: true});
  if (!v.speaking) ceChatRead(cid, c, refresh);
}
// Reads the card of conversation cid and draws it in c when it changed.
async function ceChatRead(cid, c, refresh){
  clearTimeout(c.timer);
  const r = await api(CE_API + '/chat/' + cid).catch(() => null);
  if (!r || r.error) return;
  const again = () => ceChatRead(cid, c, refresh), key = JSON.stringify(r.card);
  if (key !== c.key) { c.key = key; const had = c.node.contains(document.activeElement); c.node.textContent = ''; c.node.hidden = !r.card;
    if (r.card) c.node.append(ceCard(cid, r, again)); if (had) { const b = c.node.querySelector('button,a'); if (b) b.focus(); } }
  // (A teammate's may come, or a run's result be kept, while the chat is open and nothing in it changes.)
  const next = () => { if (!c.node.isConnected) return; if (document.hidden) c.timer = setTimeout(next, 4000); else again(); };
  c.timer = setTimeout(next, r.card && r.card.kind === 'making' ? 4000 : 20000);
}

// The card x.card itself.
function ceCard(cid, x, again){
  const k = x.card, d = el('section', 'ce-card'); d.dataset.part = 'ce-card'; d.dataset.kind = k.kind;
  const h = el('h4', null, ''), acts = el('div', 'ce-acts'), out = ceProblem(); h.id = 'ce-card-h'; d.setAttribute('aria-labelledby', h.id); d.append(h);
  const src = k.from || {}, kind = src.kind, say = words => d.append(el('p', null, words));
  const no = path => ceButton(T('Not now'), 'ce-not-now', async b => { b.disabled = true; const r = await cePost(...path); if (r.error) { b.disabled = false; ceSay(out, r.error); } else again(); });
  if (k.kind === 'save') { ceSaveCard(cid, k, d, h, acts, out, no, again); d.append(acts, out); return d; }
  if (k.kind === 'make') { ceMakeCard(cid, k, d, h, acts, out, no, again); return d; }
  const make = words => ceButton(words, 'ce-make', () => ceMake({from: src, name: k.name, about: k.about, model: k.model, offer: k.offer, conversation: cid}, again), 'small primary');
  const approve = () => ceButton(ceApproveWords(k), 'ce-approve', async b => { b.disabled = true; const r = await ceApprove(k, cid); if (r.error) { b.disabled = false; ceSay(out, r.error); } else again(); }, 'small primary');
  if (k.kind === 'offer') {
    h.textContent = k.share ? T('Let plans and other agents use “{name}”?', {name: k.name}) : T('Change “{name}”?', {name: k.name});
    say(k.share ? T('Only your agent {name} uses it.', {name: k.share}) : k.about);
    acts.append(k.share ? ceButton(T('Allow'), 'ce-share-all', async b => { b.disabled = true; const r = await cePost('/chat/' + cid + '/save', {offer: k.offer}); if (r.error) { b.disabled = false; ceSay(out, r.error); } else again(); }, 'small primary') : make(T('Change it')), no(['/not-now', {offer: k.offer}]));
  } else if (k.kind === 'saved') {
    d.classList.add('ce-quiet'); const p = el('p', null, '✓ ' + (k.as === 'agent' ? T('“{name}” is saved as your agent.', {name: k.name}) : T('“{name}” is saved as your workflow.', {name: k.name})) + ' ');
    const a = el('a', null, T('Open in Agents & workflows')); a.href = '#agent-profiles'; a.dataset.part = 'ce-saved-open'; a.onclick = e => { e.preventDefault(); if (k.as === 'agent') awOpenAgent(k.id); else awOpenWorkflow(k.id); };
    p.append(a); p.setAttribute('role', 'status'); h.replaceWith(p); d.removeAttribute('aria-labelledby'); d.setAttribute('aria-label', T('Saved'));
  } else if (k.kind === 'making') {
    d.classList.add('ce-quiet'); h.replaceWith(uiWorkingLine('p', k.checks ? T('Haskap is checking “{name}” before it can be used.', {name: k.name}) : T('An agent is making “{name}” a custom entry. Haskap tests it next.', {name: k.name})));
    d.removeAttribute('aria-labelledby'); d.setAttribute('aria-label', T('Custom entries')); acts.append(ceRunLink(k.run_id));
    if (k.agent) say(T('“{agent}” is saved as your agent. It has “{name}” as its tool once you add it.', {agent: k.agent, name: k.name}));
  } else if (k.kind === 'failed') {
    h.textContent = T('“{name}” did not become a custom entry', {name: k.name});
    if ((k.problems || []).length) { say(T('Haskap’s checks found:')); const ul = el('ul', 'ce-list'); for (const p of k.problems) ul.append(el('li', null, p)); d.append(ul); }
    else say(T('Its run was stopped or could not finish.'));
    if (k.offer) acts.append(make(T('Try again')), no(['/not-now', {offer: k.offer}]));
    acts.append(ceRunLink(k.run_id));
  } else if (k.kind === 'ready') {
    h.textContent = k.state === 'changed' ? T('The new version of “{name}” is ready', {name: k.name}) : T('“{name}” is ready to add', {name: k.name});
    say(k.passed ? T('It passed Haskap’s checks. This is what it can access.') : ceStateWords(k));
    if (k.access) d.append(ceAccess(k));
    if (['new', 'changed'].includes(k.state)) acts.append(k.passed ? approve() : ceButton(T('See what changed'), 'ce-look', () => ceLook(k, again), 'small primary'));
    if (k.setup) acts.append(ceButton(T('Setup'), 'ce-setup', () => ceSetup(k, again)));
    if (x.local) acts.append(ceButton(T('Open folder'), 'ce-open', () => ceOpenFolder(k.slug)));
    if (k.offer) acts.append(no(['/not-now', {offer: k.offer}]));
  } else if (k.kind === 'received') {
    h.textContent = T('{name} sent a custom entry: “{entry}”', {name: k.from || T('Someone'), entry: k.name || ''});
    ceLookInto(d, k);
    if (!k.problem) acts.append(approve());
    acts.append(no(['/received/' + k.received + '/discard']));
  } else {
    d.classList.add('ce-quiet'); h.replaceWith(el('p', null, T('“{name}” is a custom entry: plans and agents can use it now.', {name: k.name})));
    if ((k.missing || []).length) { say(T('Connect {accounts} in its Setup first.', {accounts: k.missing.join(', ')})); }
    if (k.setup) acts.append(ceButton(T('Setup'), 'ce-setup', () => ceSetup(k, again)));
    d.removeAttribute('aria-labelledby'); d.setAttribute('aria-label', T('Custom entries'));
    const a = el('a', 'small', T('See it in the Catalog')); a.href = '#catalog'; a.dataset.part = 'ce-in-catalog'; a.onclick = () => { catalogShelf = 'custom'; }; acts.append(a);
  }
  d.append(acts, out);
  return d;
}

// The card that starts making a new entry (k: harness.haskap_agents.saving.card, kind "make") in d: its name,
// which can be changed, what it does, what it is made of, who makes it and for at most how much; and Start.
// Nothing is made, and nothing of the folder or repository is read, before Start is pressed.
function ceMakeCard(cid, k, d, h, acts, out, no, again){
  const src = k.from || {}, m = k.maker, rid = requestId(), row = el('div', 'ce-save'), l = el('label'), name = el('input');
  name.type = 'text'; name.maxLength = 48; name.value = k.name; name.dataset.part = 'ce-name'; l.append(el('span', null, T('Name')), name); row.append(l);
  const named = () => name.value.trim() || k.name, title = () => { h.textContent = T('Make “{name}” a custom entry?', {name: named()}); }; name.oninput = title; title();
  d.append(row); if (k.about) { const p = ceTold('p', k.about); p.classList.add('ce-said'); p.dataset.part = 'ce-about-said'; d.append(p); }
  const dl = el('dl', 'cat-facts'), place = words => { const s = el('span'); s.append(words + ' ', el('span', 'ce-place', k.place)); return s; }; dl.dataset.part = 'ce-made-of';
  catalogFact(dl, T('Made from'), src.kind === 'idea' ? T('Your idea: the agent writes the program') : src.kind === 'repo' ? place(T('GitHub repository')) : src.kind === 'run' ? T('What a run in this chat made') : place(T('Folder')));
  if (m) catalogFact(dl, T('Made by'), m.agent + ' (' + m.model + ')');
  if (m && m.usd) catalogFact(dl, T('Spending limit'), money(m.usd));
  d.append(dl, el('p', 'dim', m ? T('It is made in a run you can watch and stop, and Haskap tests it. You see what it can access before anything uses it.')
    : T('No agent here can make it: install Claude Code or Codex and connect a model first.')));
  const start = ceButton(T('Start'), 'ce-start', async b => {
    b.disabled = other.disabled = name.disabled = true; ceSay(out, '');
    const r = await uiWait(d, cePost('/chat/' + cid + '/save', {offer: k.offer, as: 'entry', name: named(), request_id: rid}), T('Starting…'));
    if (r.error) { b.disabled = other.disabled = name.disabled = false; ceSay(out, r.error); b.focus(); return; }
    await again(); if (typeof npRefresh === 'function' && npRefresh) npRefresh(); }, 'small primary');
  const other = ceButton(T('Other agent or model'), 'ce-make', () => ceMake({from: src, name: named(), about: k.about, model: k.model, offer: k.offer, conversation: cid}, again), 'small ghost');
  start.disabled = !m; other.hidden = !m;
  acts.append(start, other, no(['/not-now', {offer: k.offer}])); d.append(acts, out);
}

// The card that saves something (k: harness.haskap_agents.saving.card) in d: what it will be saved as and
// why, in a sentence; Save as, which changes that and says why something cannot be one of them; its name;
// what is in it; and Save.
function ceSaveCard(cid, k, d, h, acts, out, no, again){
  const src = k.from || {}, more = el('div'), why = el('p'), row = el('div', 'ce-save'), rid = requestId();
  why.dataset.part = 'ce-why'; why.setAttribute('role', 'status');
  const field = (words, control, part) => { const l = el('label'); control.dataset.part = part; l.append(el('span', null, words), control); row.append(l); return control; };
  const as = field(T('Save as'), el('select'), 'ce-as');
  for (const [v, words] of [['agent', T('An agent')], ['workflow', T('A workflow')], ['entry', T('A custom entry')]].filter(([v]) => v in k.kinds)) { const o = el('option', null, words); o.value = v; as.append(o); }
  as.value = k.as;
  const name = field(T('Name'), el('input'), 'ce-name'); name.type = 'text'; name.maxLength = 48; name.value = k.name;
  const all = el('input'); all.type = 'checkbox'; all.dataset.part = 'ce-everyone';
  const save = ceButton(T('Save'), 'ce-save', async b => {
    b.disabled = true; ceSay(out, '');
    const r = await cePost('/chat/' + cid + '/save', {offer: k.offer, as: as.value, name: name.value.trim(), everyone: all.checked, request_id: rid});
    if (r.error) { b.disabled = false; ceSay(out, r.error); return; }
    if (as.value !== 'entry') { customAgentsData = null; dispatchEvent(new Event('haskap-agents-changed')); }
    again(); if (typeof npRefresh === 'function' && npRefresh) npRefresh(); }, 'small primary');
  const other = ceButton(T('Other agent or model'), 'ce-make', () => ceMake({from: src, name: name.value.trim() || k.name, about: k.about, model: k.model, offer: k.offer, conversation: cid}, again), 'small ghost');
  const open = (words, node) => { const x = el('details', 'ce-more'); x.append(el('summary', null, words), node); more.append(x); };
  const title = () => { const n = {name: name.value.trim() || k.name};
    h.textContent = {agent: T('Save “{name}” as an agent?', n), workflow: T('Save “{name}” as a workflow?', n), entry: T('Save “{name}” as a custom entry?', n)}[as.value]; };
  const draw = () => {
    title();
    const kind = as.value, not = k.kinds[kind], tool = kind === 'agent' && k.from, runs = kind === 'entry' || tool;
    why.textContent = not || (tool ? T('It has instructions and a program: an agent follows the instructions and has the program as its tool.')
      : kind === 'agent' ? T('It is instructions: nothing in it runs without a model.')
      : kind === 'workflow' ? T('It is steps in a fixed order that you can run again on other work.')
      : k.need ? T('Nothing in the Catalog fitted “{need}”, so an agent made this. It is a program that runs without a model: plans and agents can use it.', {need: k.need})
      : T('It is a program that runs without a model: plans and agents can use it.'));
    more.textContent = ''; more.className = 'ce-form'; more.hidden = !!not; save.disabled = !!not || !!(runs && !k.maker); other.hidden = !!not || kind !== 'entry' || !k.maker;
    if (kind === 'agent' && k.agent) {
      const box = el('div'); box.append(ceTold('p', k.agent.instructions || k.about)); box.firstChild.classList.add('ce-said'); open(T('Its instructions'), box);
      const can = [...k.agent.tools, ...k.agent.skills]; more.append(el('p', 'dim', can.length ? T('It may use: {tools}', {tools: can.join(', ')}) : T('No tools.')));
    }
    if (kind === 'workflow' && k.steps.length) { const ol = el('ol', 'ce-list'); for (const x of k.steps) ol.append(ceTold('li', x)); open(T('Its steps'), ol); }
    if (runs) {
      if (k.place) more.append(el('p', 'dim', T('Its program: {place}', {place: '\u2066' + k.place + '\u2069'})));
      if (src.kind === 'idea') more.append(el('p', 'dim', T('Its program is only an idea yet: the agent writes it.')));
      const m = k.maker; more.append(el('p', 'dim', !m ? T('No agent here can make it: install Claude Code or Codex and connect a model first.')
        : m.usd ? T('{agent} ({model}) connects the program in a run you can stop, for at most {usd}. You see what it can access before you add it.', {agent: m.agent, model: m.model, usd: money(m.usd)})
        : T('{agent} ({model}) connects the program in a run you can stop. You see what it can access before you add it.', {agent: m.agent, model: m.model})));
      if (tool) { const l = el('label', 'ce-check'); l.style.display = 'flex'; all.style.width = 'auto'; l.append(all, el('span', null, T('Plans and other agents can use the program too'))); more.append(l); }
    }
  };
  as.onchange = draw; name.oninput = title; draw();
  d.append(why, row, more); acts.append(save, other, no(['/not-now', {offer: k.offer}]));
}

// The Timeline's words for Haskap's tool that offers to save something (page/new_planner.js, which comes after this
// file).
setTimeout(() => {
  if (typeof NP_TL_WORDS === 'undefined') return;
  NP_TL_WORDS.propose_save = [T('Offering to save {what}'), T('Offered to save {what}'), T('Could not offer to save {what}'), T('Offering to save something'), T('Offered to save something'), T('Could not offer to save something'), T('offer to save {what}'), T('offer to save something')];
  NP_TL_OWN.propose_save = T('offered to save something');
}, 0);
