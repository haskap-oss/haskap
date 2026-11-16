// harness/ui/page/catalog.js
// Purpose: The catalog pages: the home's "What do you want to do?" shelves, the Catalog page
//   (#catalog) with every entry by outcome, and each entry's page (#catalog/<id>) with what it
//   does, how a run of it goes, credit, risk tier, where it works per connection (and, for an
//   entry that searches the web, where it can search and how), where it does not work on
//   purpose (its manifest's exceptions, with their reasons) and what else it refuses, a
//   compute picker, whether it is installed, and the form that starts it (page/entry_run.js
//   shows the run it starts).
// Used by: index.html (render, renderWelcome); reads GET /api/catalog and /api/catalog/<id>
//   (harness.ui.entries_routes), GET /api/catalog/<id>/start and /api/entry-runs, and POSTs
//   /api/catalog/<id>/start (harness.ui.host_runs); documents go up through /api/attachments.

const CATALOG_CSS = `
.cat-page{display:grid;gap:22px;width:100%}.cat-lead{color:var(--dim);margin:0}
.cat-shelf{display:grid;gap:10px}.cat-shelf h3{margin:0;font-size:16px}.cat-shelf>p{margin:0;color:var(--dim);font-size:13px}
.cat-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.cat-card{display:grid;gap:7px;border:1px solid var(--line);border-radius:var(--r-card);padding:12px;background:var(--raised);min-width:0;text-align:left;cursor:pointer;color:inherit;font:inherit}
.cat-card:hover,.cat-card:focus-visible{border-color:var(--link)}
.cat-card h4{margin:0;font-size:15px;overflow-wrap:anywhere}.cat-card p{margin:0;font-size:13px}
.cat-meta{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:var(--dim)}
.cat-empty-shelves{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12.5px;color:var(--dim)}
.cat-empty-shelves span.chip{opacity:.75}
.cat-home{margin-top:22px;display:grid;gap:8px;text-align:left}.cat-home h3{margin:0;font-size:15px}
.cat-home-row{display:flex;flex-wrap:wrap;gap:8px}.cat-home-row button{min-height:34px}
.cat-entry{display:grid;gap:18px;width:100%}.cat-entry h2{margin:0}
.cat-facts{display:grid;grid-template-columns:max-content 1fr;gap:6px 14px;font-size:13.5px}.cat-facts dt{color:var(--dim)}.cat-facts dd{margin:0;overflow-wrap:anywhere}
.cat-flow{display:flex;flex-wrap:wrap;gap:6px;align-items:stretch;list-style:none;margin:0;padding:0}
.cat-flow li{flex:1 1 150px;border:1px solid var(--line);border-radius:var(--r-box);padding:8px 10px;background:var(--panel);font-size:12.5px;position:relative}
.cat-flow li b{display:block;font-size:13px;margin-bottom:3px}
.cat-support{width:100%;border-collapse:collapse;font-size:13px}.cat-support th,.cat-support td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top}
.cat-support th{color:var(--dim);font-weight:600;font-size:12px}
.cat-compute{display:grid;gap:8px;border:0;margin:0;padding:0}.cat-compute label{display:flex;gap:10px;align-items:flex-start;border:1px solid var(--line);border-radius:var(--r-box);padding:9px 11px}
.cat-compute label[data-available=false]{color:var(--dim)}.cat-compute small{display:block;color:var(--dim)}
.cat-start{display:grid;gap:12px;border:1px solid var(--line);border-radius:var(--r-card);padding:14px;background:var(--raised)}
.cat-start h3{margin:0}.cat-start label.cat-field{display:grid;gap:4px;font-size:13.5px}.cat-start textarea{min-height:90px;width:100%;box-sizing:border-box;font:inherit}
.cat-start select,.cat-start input[type=number]{max-width:100%;font:inherit}.cat-start fieldset{border:0;margin:0;padding:0;display:grid;gap:6px}
.cat-start fieldset label{display:flex;gap:8px;align-items:flex-start;font-size:13.5px}.cat-start fieldset small{display:block;color:var(--dim)}
.cat-docs{display:grid;gap:6px}.cat-docs ul{margin:0;padding-left:18px;font-size:13px}.cat-start-row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.cat-runs{display:grid;gap:6px;margin:0;padding:0;list-style:none}.cat-runs li{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:13px;align-items:baseline}
@media(max-width:620px){.cat-facts{grid-template-columns:1fr}.cat-support .cat-how{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'catalog-css'; s.textContent = CATALOG_CSS; document.head.append(s); })();

// The catalog as last read (GET /api/catalog), or null.
let catalogData = null;
// The shelf the Catalog page scrolls to once drawn (chosen on the home page), or ''.
let catalogShelf = '';
// Reads the catalog once per page view (the next render reads it again).
async function catalogLoad(){
  catalogData = await api('/api/catalog');
  return catalogData;
}

// A word for where an entry works: "Works on 6 of 7 connections", or that it needs none.
function catalogWorksOn(e){
  if (e.needs_model === false) return 'Calls no model: needs no connection';
  return 'Works on ' + e.works_on + ' of ' + (e.support || []).length + ' connections';
}

// One entry's card on a shelf: name, what it does, credit, risk tier and whether installed.
// Opens its page on click.
function catalogCard(e){
  const c = el('button', 'cat-card'); c.type = 'button'; c.dataset.entry = e.id; c.dataset.part = 'catalog-card';
  c.append(el('h4', null, e.name), el('p', null, e.summary));
  const meta = el('div', 'cat-meta');
  meta.append(el('span', null, e.credit.version + ' · ' + e.credit.licence),
    el('span', null, 'Risk ' + e.risk.tier),
    el('span', null, e.installed ? 'Installed' : 'Not installed'),
    el('span', null, catalogWorksOn(e)));
  c.append(meta);
  c.onclick = () => open('catalog', e.id);
  return c;
}

// The Catalog page (#catalog): every shelf that has an entry, its cards, and the shelves that
// have none yet named as such.
async function renderCatalog(entryId){
  const mine = renderSeq;
  if (entryId) return renderCatalogEntry(entryId, mine);
  $('#title').textContent = 'Catalog';
  const page = el('div', 'cat-page'); page.dataset.part = 'catalog';
  page.append(el('h2', null, 'What do you want to do?'),
    el('p', 'cat-lead', 'Popular open-source projects, each run unmodified with the same controls: its own sandbox, '
      + 'your connections and limits, Haskap’s command check, checks on what it made, and your approval.'));
  $('#thread').append(page);
  page.append(catalogRunsOf(''));
  let data;
  try { data = await catalogLoad(); } catch (e) { if (e.message !== 'locked') page.append(el('div', 'problem', 'Could not load the catalog: ' + e.message)); return; }
  if (mine !== renderSeq) return;
  const byId = Object.fromEntries((data.entries || []).map(e => [e.id, e]));
  const empty = [];
  for (const s of data.shelves || []) {
    if (!s.entries.length) { empty.push(s); continue; }
    const sec = el('section', 'cat-shelf'); sec.dataset.shelf = s.id; sec.dataset.part = 'catalog-shelf';
    const grid = el('div', 'cat-grid');
    for (const id of s.entries) if (byId[id]) grid.append(catalogCard(byId[id]));
    sec.append(el('h3', null, s.title), el('p', null, s.blurb), grid);
    page.append(sec);
  }
  if (empty.length) {
    const row = el('div', 'cat-empty-shelves'); row.dataset.part = 'catalog-empty-shelves';
    row.append(el('span', null, 'Nothing in the catalog yet for:'));
    for (const s of empty) { const c = el('span', 'chip', s.title); c.title = s.blurb; row.append(c); }
    page.append(row);
  }
  for (const u of data.unreadable || []) page.append(el('div', 'problem', 'The entry ' + u.id + ' could not be read: ' + u.why));
  const want = catalogShelf && page.querySelector('[data-shelf="' + catalogShelf + '"]'); catalogShelf = '';
  if (want) { want.scrollIntoView({block: 'start'}); const h = want.querySelector('h3'); if (h) { h.tabIndex = -1; h.focus({preventScroll: true}); } }
}

// A row of facts (dt/dd) in list dl.
function catalogFact(dl, name, value){ dl.append(el('dt', null, name)); const dd = el('dd'); dd.append(value); dl.append(dd); }

// One entry's page (#catalog/<id>): what it does, how a run of it goes (its graph), credit with
// a link to its repository, the exact pinned version and licence, the risk tier, where it works
// per connection, the compute picker and whether it is installed.
async function renderCatalogEntry(id, mine){
  $('#title').textContent = 'Catalog';
  const page = el('div', 'cat-entry'); page.dataset.part = 'catalog-entry'; page.dataset.entry = id;
  const back = el('button', 'ghost back', '← Back to the catalog'); back.type = 'button'; back.onclick = () => open('catalog');
  page.append(back);
  $('#thread').append(page);
  let e;
  try { e = await api('/api/catalog/' + encodeURIComponent(id)); }
  catch (err) { if (err.message !== 'locked') page.append(el('div', 'problem', 'Could not load this entry: ' + err.message)); return; }
  if (mine !== renderSeq) return;
  if (e.error) { page.append(el('div', 'problem', e.error)); return; }
  $('#title').textContent = e.name;
  page.append(el('h2', null, e.name), el('p', null, e.summary));
  // Facts: credit, version, licence, risk, install state.
  const dl = el('dl', 'cat-facts'); dl.dataset.part = 'catalog-credit';
  const repo = el('a', null, e.credit.repo); repo.href = e.credit.repo; repo.target = '_blank'; repo.rel = 'noopener noreferrer';
  catalogFact(dl, 'What it is for', e.outcome);
  catalogFact(dl, 'Project', repo);
  catalogFact(dl, 'Pinned version', e.credit.version + (e.credit.commit ? ' (commit ' + e.credit.commit.slice(0, 12) + ')' : ''));
  catalogFact(dl, 'Licence', e.credit.licence);
  if (e.credit.authors) catalogFact(dl, 'Made by', e.credit.authors);
  catalogFact(dl, 'Risk tier', e.risk.tier + ': ' + e.risk.words);
  const inst = el('span', null, e.installed ? 'Installed, exactly as pinned.' : 'Not installed. ');
  if (!e.installed) inst.append('Install it on this computer with ', el('code', null, e.install_command), '.');
  catalogFact(dl, 'On this computer', inst);
  page.append(dl);
  // How a run goes: the same steps for every entry.
  const flowSec = el('section'); flowSec.dataset.part = 'catalog-graph';
  flowSec.append(el('h3', null, 'How a run of it goes'));
  const flow = el('ol', 'cat-flow');
  for (const n of e.graph || []) { const li = el('li'); li.dataset.step = n.id; li.append(el('b', null, n.title), n.text); flow.append(li); }
  flowSec.append(flow); page.append(flowSec);
  // What it does: each entry point, what it takes and makes.
  const eps = el('section'); eps.append(el('h3', null, 'What it does'));
  for (const p of e.entry_points || []) {
    const d = el('div'); d.append(el('p', null, p.summary || p.id));
    const words = xs => xs.map(x => x.kind_name + (x.required ? '' : ' (optional)')).join(', ') || 'nothing';
    d.append(el('p', 'dim', 'Takes: ' + words(p.inputs) + '. Makes: ' + words(p.outputs) + '.'));
    eps.append(d);
  }
  page.append(eps);
  // Where it works.
  const sup = el('section'); sup.dataset.part = 'catalog-support'; sup.append(el('h3', null, 'Where it works'));
  if (e.needs_model === false) sup.append(el('p', null, 'It calls no model, so it needs no connection.'));
  else {
    const t = el('table', 'cat-support'), head = el('tr');
    // An entry that searches the web also says where it can search, and how.
    const searches = (e.support || []).some(s => s.search);
    for (const h of ['Connection', 'Works here', ...(searches ? ['Web search'] : []), 'How']) { const th = el('th', h === 'How' ? 'cat-how' : null, h); head.append(th); }
    t.append(head);
    for (const s of e.support || []) {
      const tr = el('tr'); tr.dataset.connection = s.id;
      tr.append(el('td', null, s.name), el('td', null, s.works ? 'Yes' : sentence(s.why)));
      if (searches) { const td = el('td', null, s.search ? (s.search.works ? 'Yes' : 'No') : ''); td.dataset.part = 'catalog-support-search';
        if (s.search) td.title = sentence(s.search.how); if (s.search && s.works) td.append(el('span', 'dim', ' — ' + sentence(s.search.how))); tr.append(td); }
      tr.append(el('td', 'cat-how', s.works ? s.how : ''));
      t.append(tr);
    }
    sup.append(t);
    if ((e.tested_live_on || []).length) sup.append(el('p', 'dim', 'Run for real on: ' + e.tested_live_on.join(', ') + '.'));
  }
  // What it does not support on purpose (its manifest's exceptions, each with its reason), and
  // what else it declares it refuses: said here, never hidden.
  if ((e.exceptions || []).length || (e.limits || []).length) {
    const ex = el('div'); ex.dataset.part = 'catalog-exceptions';
    ex.append(el('h4', null, 'Where it does not work, on purpose'));
    const ul = el('ul');
    for (const x of e.exceptions || []) { const li = el('li'); li.dataset.connection = x.connection;
      li.append(el('strong', null, x.connection + ' on ' + x.compute.join(' or ').toLowerCase() + ': '), sentence(x.why)); ul.append(li); }
    for (const x of e.limits || []) { const li = el('li'); li.append(el('strong', null, x.what + ': '), sentence(x.why)); ul.append(li); }
    ex.append(ul); sup.append(ex);
  }
  page.append(sup);
  // The start form's offer (what it can work on, your connections, where it can start).
  const form = await api('/api/catalog/' + encodeURIComponent(id) + '/start').catch(() => null);
  if (mine !== renderSeq) return;
  page.append(catalogComputePicker(e, form && !form.error ? form : null));
  if (form && !form.error) page.append(catalogStartForm(e, form, page));
  page.append(catalogRunsOf(e.id));
  // Its controls in words.
  const ctl = el('section'); ctl.append(el('h3', null, 'Haskap’s controls'));
  const cl = el('dl', 'cat-facts');
  for (const c of e.controls || []) catalogFact(cl, c.name, c.how);
  ctl.append(cl); page.append(ctl);
}

// The compute picker: This PC, each saved machine and a GPU host; only the ones a run can start on
// now can be chosen (form: the start form's offer, which says why the others cannot), the others
// say why. The start form below reads the choice.
function catalogComputePicker(e, form){
  const sec = el('section'); sec.dataset.part = 'compute-picker';
  sec.append(el('h3', null, 'Where it runs'));
  const fs = el('fieldset', 'cat-compute'); fs.append(el('legend', 'sr-only', 'Where it runs'));
  const startable = Object.fromEntries(((form && form.compute) || []).map(c => [c.id, c]));
  let first = true;
  for (const c of e.compute || []) {
    const offer = startable[c.id];
    const can = offer ? offer.startable : !!c.available;
    const why = offer && !offer.startable ? offer.why || c.why : c.why;
    const lab = el('label'); lab.dataset.available = String(can); lab.dataset.compute = c.kind;
    const r = el('input'); r.type = 'radio'; r.name = 'cat-compute-' + e.id; r.value = c.id; r.disabled = !can;
    if (can && first) { r.checked = true; first = false; }
    const words = el('span'); words.append(el('b', null, c.name));
    words.append(el('small', null, can ? (c.note || 'Available.') : sentence(why) + (c.note ? ' ' + c.note : '')));
    lab.append(r, words); fs.append(lab);
  }
  sec.append(fs);
  if (!form) sec.append(el('p', 'dim', 'To use it, make a workflow with Designer and choose this entry for a step.'));
  return sec;
}

// Uploads the files of list as attachments (POST /api/attachments, base64), each checked here
// first by the same rules as the conversation box (refusedHere); calls done(record) for each one
// kept and say(words) for each refusal.
async function catalogUpload(list, done, say){
  const kinds = await kindsOfFiles();
  for (const f of list) {
    const no = refusedHere(f, kinds);
    if (no) { say(no); continue; }
    say('Uploading ' + f.name + '…');
    let data;
    try { data = await new Promise((res, rej) => { const fr = new FileReader();
      fr.onload = () => res(String(fr.result).split(',')[1] || ''); fr.onerror = () => rej(fr.error); fr.readAsDataURL(f); }); }
    catch (err) { say('Could not read ' + f.name + ' from your computer.'); continue; }
    const r = await post('/api/attachments', {name: f.name, data}).catch(err => reachError(err));
    if (r.error) { say(r.error.startsWith(f.name) ? r.error : f.name + ': ' + r.error); continue; }
    say(''); done(r);
  }
}

// The start form (data-part=entry-start): what you want it to do, what it works on (documents you
// attach, your project, or nothing else), your connection and model, the spending limit, and
// Start, which starts the run (POST /api/catalog/<id>/start) and opens its page. Where it runs is
// the compute picker's choice. What stops it from starting is said instead of the button working.
function catalogStartForm(e, form, page){
  const sec = el('section', 'cat-start'); sec.dataset.part = 'entry-start';
  sec.append(el('h3', null, 'Start it'));
  for (const b of form.blockers || []) { const p = el('p', 'problem', b); p.dataset.part = 'entry-start-blocker'; sec.append(p); }
  const points = form.entry_points || [];
  let point = points[0] || {};
  let pointSel = null;
  if (points.length > 1) {
    const lab = el('label', 'cat-field'); lab.append(el('span', null, 'What it does'));
    pointSel = el('select'); pointSel.dataset.part = 'entry-start-point';
    for (const p of points) { const o = el('option', null, p.summary || p.id); o.value = p.id; pointSel.append(o); }
    lab.append(pointSel); sec.append(lab);
  }
  const taskLab = el('label', 'cat-field'); const taskWords = el('span');
  const task = el('textarea'); task.dataset.part = 'entry-start-task'; task.maxLength = 20000;
  taskLab.append(taskWords, task); sec.append(taskLab);
  const works = el('fieldset'); works.dataset.part = 'entry-start-works'; sec.append(works);
  const docs = el('div', 'cat-docs'); docs.dataset.part = 'entry-start-documents';
  const docList = el('ul'), docNote = el('p', 'dim'), file = el('input');
  file.type = 'file'; file.multiple = true; file.className = 'sr-only'; file.id = 'cat-start-file-' + e.id;
  const pick = el('button', 'ghost small', 'Attach documents'); pick.type = 'button'; pick.dataset.part = 'entry-start-attach';
  pick.onclick = () => { kindsOfFiles().then(k => { if (k && k.accept) file.accept = k.accept.join(','); }); file.click(); };
  const attached = [];
  const drawDocs = () => { docList.textContent = '';
    for (const r of attached) { const li = el('li', null, r.name + ' '); const x = el('button', 'link', 'Remove'); x.type = 'button';
      x.onclick = () => { attached.splice(attached.indexOf(r), 1); drawDocs(); }; li.append(x); docList.append(li); } };
  file.onchange = () => { const list = [...file.files]; file.value = '';
    catalogUpload(list, r => { attached.push(r); drawDocs(); }, w => { docNote.textContent = w; }); };
  docs.append(pick, file, docList, docNote); sec.append(docs);
  let conn = null, conn2 = null;
  if (form.needs_model) {
    const lab = el('label', 'cat-field'); lab.append(el('span', null, 'Connection and model'));
    conn = el('select'); conn.dataset.part = 'entry-start-model';
    const groups = {};
    for (const c of (form.connections || []).filter(c => c.works)) {
      const g = groups[c.route] || (groups[c.route] = el('optgroup')); g.label = c.route_name + ' (' + c.connection_name + ')';
      const o = el('option', null, c.model); o.value = c.ref; g.append(o);
    }
    for (const g of Object.values(groups)) conn.append(g);
    lab.append(conn); sec.append(lab);
    if (form.second_connection) {
      // An orchestrator whose agents may come from two model families: a second connection
      // (optional), on the same spending limit.
      const lab2 = el('label', 'cat-field'); lab2.append(el('span', null, 'A second connection, so its agents come from two model families (optional)'));
      conn2 = el('select'); conn2.dataset.part = 'entry-start-model-2';
      const none = el('option', null, 'None'); none.value = ''; conn2.append(none);
      for (const c of (form.connections || []).filter(c => c.works)) {
        const o = el('option', null, c.route_name + ': ' + c.model); o.value = c.ref; o.dataset.route = c.route; conn2.append(o);
      }
      // The second connection must be another route than the first (the server refuses the same one).
      const firstRoute = () => ((form.connections || []).find(c => c.ref === conn.value) || {}).route;
      const syncSecond = () => { const r = firstRoute();
        for (const o of conn2.options) o.disabled = !!o.value && o.dataset.route === r;
        if (conn2.selectedOptions[0] && conn2.selectedOptions[0].disabled) conn2.value = ''; };
      conn.addEventListener('change', syncSecond); syncSecond();
      lab2.append(conn2); sec.append(lab2);
    }
    const off = [...new Map((form.connections || []).filter(c => !c.works).map(c => [c.route, c])).values()];
    if (off.length) sec.append(el('p', 'dim', 'Not offered: ' + off.map(c => c.route_name + ' (' + sentence(c.why).replace(/\.$/, '') + ')').join('; ') + '.'));
  } else sec.append(el('p', 'dim', 'It calls no model, so it uses none of your connections.'));
  const usdLab = el('label', 'cat-field'); usdLab.append(el('span', null, 'Spending limit for this run (US dollars)'));
  const usd = el('input'); usd.type = 'number'; usd.min = '0.01'; usd.step = '0.5'; usd.max = String(form.max_usd_limit || 1000);
  usd.value = String(form.max_usd || 5); usd.dataset.part = 'entry-start-usd';
  usdLab.append(usd); sec.append(usdLab);
  // Project memory (page/memory.js): given as notes when it works on your project.
  const mem = typeof memoryRunBox === 'function' ? memoryRunBox(form.memory, 'entry-start-memory') : null;
  if (mem) sec.append(mem.box);
  // Web search and pages through Haskap, on the run's limits (on unless turned off for this run).
  let web = null;
  if (form.web_search && form.web_search.offered) {
    const lab = el('label', 'mem-run'); web = el('input'); web.type = 'checkbox'; web.checked = true;
    lab.dataset.part = 'entry-start-search'; web.dataset.part = 'entry-start-search-on';
    const w = el('span');
    w.append(el('b', null, 'Web search and pages'), el('small', null, 'It may search the web and read pages through Haskap: at most '
      + form.web_search.searches + ' searches and ' + form.web_search.pages + ' pages this run, each one recorded. Untick to give it neither.'));
    lab.append(web, w); sec.append(lab);
  }
  sec.append(el('p', 'dim', 'After it runs, Haskap checks what it made, then your approval mode decides'
    + (form.approval ? ' (now: ' + form.approval + ')' : '') + '. Real-world actions always ask you.'));
  // How many requests (and dollars) it usually takes, from your runs or Haskap's tests (page/run_help.js).
  if (typeof estimateLine === 'function') estimateLine(sec, () => ({entry: e.id, entry_point: pointSel ? pointSel.value : point.id,
    model: conn ? conn.value : '', second_model: conn2 ? conn2.value : ''}), [conn, conn2, pointSel]);
  const row = el('div', 'cat-start-row'), go = el('button', 'primary', 'Start'), say = el('span', 'dim');
  go.type = 'button'; go.dataset.part = 'entry-start-go'; say.dataset.part = 'entry-start-status';
  row.append(go, say); sec.append(row);
  // Draws the parts that follow the chosen entry point: the task's words and what it works on.
  const drawPoint = () => {
    point = points.find(p => p.id === (pointSel ? pointSel.value : point.id)) || points[0] || {};
    taskWords.textContent = point.task === 'optional' ? 'What do you want it to do? (optional)' : 'What do you want it to do?';
    taskLab.hidden = point.task === 'none';
    works.textContent = ''; works.append(el('legend', null, 'What it works on'));
    let first = true;
    for (const o of point.works_on || []) {
      const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'cat-works-' + e.id; r.value = o.id; r.disabled = !o.available;
      if (o.available && first) { r.checked = true; first = false; }
      r.onchange = drawDocsShown;
      const w = el('span'); w.append(el('b', null, o.name), el('small', null, o.available ? o.text : sentence(o.why)));
      lab.append(r, w); works.append(lab);
    }
    drawDocsShown();
  };
  function drawDocsShown(){ const w = works.querySelector('input:checked'); docs.hidden = !w || w.value !== 'documents'; }
  if (pointSel) pointSel.onchange = drawPoint;
  drawPoint();
  const requestId = 'start-' + Math.random().toString(36).slice(2) + Date.now().toString(36);
  go.disabled = !!(form.blockers || []).length;
  go.onclick = async () => {
    const w = works.querySelector('input:checked'), where = page.querySelector('[data-part=compute-picker] input:checked');
    const body = {task: task.value, entry_point: point.id, works_on: w ? w.value : '', compute: where ? where.value : '',
      documents: w && w.value === 'documents' ? attached.map(r => r.id) : [], model: conn ? conn.value : '',
      second_model: conn2 ? conn2.value : '', max_usd: usd.value, request_id: requestId,
      memory: !(mem && mem.off()), search: web ? web.checked : true};
    go.disabled = true; say.textContent = 'Starting…';
    const out = await post('/api/catalog/' + encodeURIComponent(e.id) + '/start', body).catch(err => reachError(err));
    if (!out || out.error || !out.run_id) { go.disabled = false; say.textContent = (out && out.error) || 'It could not be started.'; return; }
    open('entryrun', out.run_id);
  };
  return sec;
}

// The runs of entry entryId (every entry's for ''; GET /api/entry-runs), newest first, each
// opening its page; nothing is shown when there are none.
function catalogRunsOf(entryId){
  const sec = el('section'); sec.dataset.part = 'entry-runs'; sec.hidden = true;
  sec.append(el('h3', null, entryId ? 'Its runs' : 'Your recent runs'));
  const list = el('ul', 'cat-runs'); sec.append(list);
  api('/api/entry-runs').then(out => {
    const runs = (out.runs || []).filter(r => !entryId || r.entry === entryId).slice(0, entryId ? 10 : 5);
    for (const r of runs) {
      const li = el('li'); li.dataset.run = r.run_id;
      const a = el('button', 'link', (entryId ? '' : (r.entry || r.workflow) + ': ') + (r.goal || r.workflow || r.run_id)); a.type = 'button'; a.onclick = () => open('entryrun', r.run_id);
      li.append(a, el('span', 'dim', entryRunStateWords(r.state, r.outcome)), el('span', 'dim', r.started ? whenText(r.started) : ''));
      list.append(li);
    }
    sec.hidden = !runs.length;
  }).catch(() => {});
  return sec;
}

// The home's "What do you want to do?": one button per shelf that has an entry, each opening the
// Catalog at that shelf. Filled in once the catalog is read; nothing is shown when it has no entry.
function catalogHomeBlock(){
  const box = el('section', 'cat-home'); box.dataset.part = 'catalog-home'; box.hidden = true;
  box.append(el('h3', null, 'What do you want to do?'));
  const row = el('div', 'cat-home-row'); box.append(row);
  api('/api/catalog').then(data => {
    const full = (data.shelves || []).filter(s => s.entries.length);
    if (!full.length) return;
    for (const s of full) {
      const b = el('button', 'ghost', s.title); b.type = 'button'; b.dataset.shelf = s.id; b.title = s.blurb;
      b.onclick = () => { catalogShelf = s.id; open('catalog'); };
      row.append(b);
    }
    const all = el('button', 'link', 'See the catalog'); all.type = 'button'; all.onclick = () => open('catalog');
    // The Task Planner's conversations (page/new_planner.js): the plans made in the box below too.
    const np = el('button', 'link', 'Your plans'); np.type = 'button'; np.dataset.part = 'open-new-planner';
    np.onclick = () => open('planner');
    row.append(all, np); box.hidden = false;
  }).catch(() => {});
  return box;
}
