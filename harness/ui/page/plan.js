// harness/ui/page/plan.js
// Purpose: The Proposed plan card. In a Task Planner conversation (#planner/<id>, the plan flow:
//   harness.haskap_agents, harness.ui.plan_runs), the plan the planner proposed, made of catalog
//   entries: Goal, Steps (each entry with its credit), Workflow (the plan's own, or the
//   Designer's), Resources (the connection every step works on, what it works on, the spending
//   limit), how approval goes, Start run (on the LangGraph host, opening the run's page) and
//   Adjust plan; then the runs started from it. Nothing here starts or answers a loop run any
//   more (the removal of the old system: S3, and the run page with S4).
// Used by: inlined into the page by harness.ui.server.page_bytes; page/new_planner.js
//   (renderAgentConversation: hostPlanCard).
//
// The Task Planner conversation's card: everything it says comes from GET
// /api/agents/c/<id>/plan (harness.ui.plan_runs.plan_form); Start posts
// /api/agents/c/<id>/start with the plan version read (a plan revised meanwhile is refused, never
// started unseen) and one request id per card (a second press starts nothing new). The person's
// choices (connection, a second connection for a step whose entry takes two, where it runs: this
// computer or a saved machine, what it works on, documents, limit, workflow) are kept per
// conversation across the redraws of the conversation (hostPlanChoices), with the same rules as an
// entry's start form (page/catalog.js).
//

const PLAN_CSS = `
.plan-card{background:var(--raised);border:1px solid var(--line);border-radius:var(--r-card);padding:14px 16px;
  margin:4px 0 14px 42px;display:flex;flex-direction:column;gap:10px;min-width:0}
.plan-card .plan-hd{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:2px 12px}
.plan-card .plan-hd h2{margin:0;font-size:15px;font-weight:600}
.plan-card .plan-hd .ctx-used{margin-top:0}
.plan-options{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;display:grid;gap:8px;min-width:0}
.plan-option{display:grid;grid-template-columns:auto 1fr;gap:3px 8px;align-items:baseline;padding:6px;border-radius:var(--r-ctl)}
.plan-option:has(input:checked){background:var(--accent-soft)}.plan-option.unavailable{opacity:.6}
.plan-option .dim,.plan-option .warn-note{grid-column:2;font-size:12.5px}
.plan-card .plan-facts{display:grid;grid-template-columns:max-content 1fr;gap:8px 16px;margin:0;font-size:14px}
.plan-card .plan-facts dt{color:var(--dim)}
.plan-card .plan-facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
.plan-card ol.plan-steps{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:3px}
.plan-card ol.plan-steps .when{color:var(--dim)}
.plan-card .plan-checks{color:var(--dim);font-size:13px;margin-top:4px}
.plan-card .plan-res{display:flex;flex-direction:column;gap:2px}
.plan-card .plan-res .request-limit{margin:0}
.plan-card .plan-shown:empty{display:none}
.plan-card .plan-shown p{margin:0;font-size:14px}
.start-reasons{margin:0;padding-left:18px;display:flex;flex-direction:column;gap:4px}
.plan-card .plan-shown .sec{margin:0;padding:0;border:0}
.plan-card .plan-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.plan-card .plan-acts .plan-details-link{margin-left:auto;font-size:13.5px}
.plan-card details.plan-more > summary{cursor:pointer;color:var(--dim);font-size:13.5px}
.plan-card details.plan-more[open] > summary{margin-bottom:8px}
.plan-card .plan-loading{color:var(--dim);font-size:13.5px}
.plan-started{margin:4px 0 14px 42px;padding:10px 14px;border:1px solid var(--line);border-radius:var(--r-card);
  font-size:14px;display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline;min-width:0}
.plan-started b{font-weight:600}
.plan-started .dim{overflow-wrap:anywhere}
@media (max-width:640px){
  .plan-card{margin-left:0;padding:12px}
  .plan-card .plan-facts{grid-template-columns:1fr;gap:2px}
  .plan-card .plan-facts dd{margin-bottom:8px}
  .plan-card .plan-acts .plan-details-link{margin-left:0}
  .plan-started{margin-left:0}
}
.plan-card .plan-credit{color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.plan-card .plan-choice{display:grid;gap:6px;margin-top:6px}.plan-card .plan-choice label{display:flex;gap:8px;align-items:baseline}
.plan-card .plan-choice small{display:block;color:var(--dim)}
.plan-card .plan-field{display:grid;gap:3px;margin-top:6px}.plan-card .plan-field input[type=number]{max-width:10em}
.plan-card .plan-runs{display:grid;gap:6px}`;
(() => { const s = document.createElement('style'); s.id = 'plan-css'; s.textContent = PLAN_CSS; document.head.append(s); })();

// ---- The Proposed plan of a Task Planner conversation: the plan flow on the LangGraph host ----

// The person's choices on each conversation's card, kept across its redraws: cid -> {model,
// second, compute, works, usd, workflow, docs: [attachment records], rid (the start's request
// id), version}.
const hostPlanChoices = new Map();

// Returns the Proposed plan card of Task Planner conversation v (a view of GET /api/agents/c/<id>,
// with a task), filled from its start form when that is read. adjust() opens the conversation's
// box for what to change; design() asks the Designer for a workflow from the plan; say(text)
// sends text to the planner (an alternative chosen). The card is a section#plan-card
// (data-flow=host).
function hostPlanCard(v, {adjust, design, say}){
  const cid = v.id, t = v.task || {};
  const node = el('section', 'plan-card'); node.id = 'plan-card'; node.dataset.part = 'plan-card'; node.dataset.flow = 'host';
  node.dataset.version = String(t.version || 0); node.setAttribute('aria-labelledby', 'plan-heading');
  const head = el('div', 'plan-hd'); const h = el('h2', null, 'Proposed plan'); h.id = 'plan-heading';
  head.append(h, el('span', 'dim', 'Version ' + (t.version || 1)));
  const loading = el('div', 'plan-loading', 'Reading the plan…'); loading.setAttribute('role', 'status');
  node.append(head, loading);
  hostPlanFill(v, node, loading, {adjust, design, say}).catch(e => { loading.remove(); node.append(el('div', 'problem', 'Could not show the plan: ' + String(e.message || e))); });
  return node;
}

// The choices of conversation cid for plan version version (a new version keeps the connection,
// what it works on and the limit, and gets a new request id).
function hostChoices(cid, version){
  let c = hostPlanChoices.get(cid);
  if (!c) { c = {docs: []}; hostPlanChoices.set(cid, c); }
  if (c.version !== version) { c.version = version; c.rid = requestId(); c.workflow = 'plan'; }
  return c;
}

// Fills card node of conversation v from its start form (GET /api/agents/c/<id>/plan).
async function hostPlanFill(v, node, loading, {adjust, design, say}){
  const cid = v.id, t = v.task || {};
  const f = await api('/api/agents/c/' + encodeURIComponent(cid) + '/plan');
  loading.remove();
  if (!f || f.error) { node.append(el('div', 'problem', (f && f.error) || 'The plan could not be read.')); return; }
  const ch = hostChoices(cid, f.task_version);
  const facts = el('dl', 'plan-facts');
  const goal = fact(facts, 'Goal'); goal.dataset.part = 'plan-goal';
  goal.append(el('b', null, t.title || f.title), el('br'), t.goal || f.goal || '');
  // The full task (what done shows, when to stop, the assumptions) and the alternatives.
  const full = el('details', 'plan-more'); full.append(el('summary', null, 'The full task'));
  if (typeof npTask === 'function') full.append(npTask(v));
  goal.append(full);
  const stepsDd = fact(facts, 'Steps'); stepsDd.dataset.part = 'plan-steps';
  const ol = el('ol', 'plan-steps');
  for (const st of f.steps || []) {
    const li = el('li'); li.dataset.entry = st.entry;
    li.append(el('b', null, st.name), ' ' + (st.does || st.entry_point));
    const c = st.credit || {}, cr = el('div', 'plan-credit');
    if (c.repo) { const a = el('a', null, c.repo); a.href = c.repo; a.target = '_blank'; a.rel = 'noopener noreferrer'; cr.append(a); }
    cr.append([c.version, c.licence, st.agent ? 'its extracted agent ' + st.agent : 'run unmodified'].filter(Boolean).map(x => ' · ' + x).join(''));
    li.append(cr);
    if (!st.installed) li.append(el('div', 'warn-note', 'Not installed here: run ' + st.install_command + '.'));
    ol.append(li);
  }
  stepsDd.append(ol, el('div', 'plan-checks', 'Then Haskap checks what they made, and your decision.'));
  const flowDd = fact(facts, 'Workflow'); flowDd.dataset.part = 'plan-workflow';
  const flows = f.workflows || [];
  if (flows.length > 1) {
    const box = el('div', 'plan-choice'); box.setAttribute('role', 'radiogroup'); box.setAttribute('aria-label', 'Workflow');
    for (const w of flows) { const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'plan-wf-' + cid; r.value = w.id;
      r.disabled = !w.current; r.checked = w.id === ch.workflow && w.current; r.onchange = () => { ch.workflow = w.id; };
      const words = el('span'); words.append(el('b', null, w.name), el('small', null, w.text)); lab.append(r, words); box.append(lab); }
    if (!box.querySelector('input:checked')) { box.querySelector('input').checked = true; ch.workflow = 'plan'; }
    flowDd.append(box);
  } else flowDd.append((flows[0] || {}).text || '');
  if (design) { const d = el('button', 'link small', 'Design a workflow from this plan'); d.type = 'button'; d.id = 'np-design';
    d.title = 'The Designer composes a workflow from the plan; you then choose it here.'; d.onclick = () => design(d); flowDd.append(' ', d); }
  const resDd = fact(facts, 'Resources'); resDd.dataset.part = 'plan-resources'; resDd.classList.add('plan-res');
  let conn = null, conn2 = null;
  if (f.needs_model) {
    const lab = el('label', 'plan-field'); lab.append(el('span', null, 'Connection and model'));
    conn = el('select'); conn.dataset.part = 'plan-model'; conn.id = 'plan-model';
    const groups = {};
    for (const c of (f.connections || []).filter(c => c.works)) {
      const g = groups[c.route] || (groups[c.route] = el('optgroup')); g.label = c.route_name + ' (' + c.connection_name + ')';
      const o = el('option', null, c.model); o.value = c.ref; g.append(o); }
    for (const g of Object.values(groups)) conn.append(g);
    conn.value = ch.model && (f.connections || []).some(c => c.works && c.ref === ch.model) ? ch.model : f.model;
    const billing = el('div', 'dim'); billing.dataset.part = 'plan-billing';
    const say_ = () => { ch.model = conn.value; const c = (f.connections || []).find(x => x.ref === conn.value) || {};
      billing.textContent = c.connection === 'api_key' || c.connection === 'openrouter'
        ? 'Billed per token through ' + c.route_name + ', within the spending limit below.'
        : c.route_name ? 'Uses your ' + c.route_name + ' plan; the spending limit below still bounds the run.' : ''; };
    conn.onchange = say_; lab.append(conn); resDd.append(lab, billing); say_();
    if (f.second_connection) {
      // A step whose entry takes two connections (its agents from two model families): a second
      // one, optional, on the same spending limit, never the first's connection.
      const lab2 = el('label', 'plan-field'); lab2.append(el('span', null, 'A second connection for ' + (f.second_steps || []).join(', ') + ', so its agents come from two model families (optional)'));
      conn2 = el('select'); conn2.dataset.part = 'plan-model-2'; conn2.id = 'plan-model-2';
      const none = el('option', null, 'None'); none.value = ''; conn2.append(none);
      for (const c of (f.connections || []).filter(c => (f.second_connections || []).includes(c.ref))) {
        const o = el('option', null, c.route_name + ': ' + c.model); o.value = c.ref; o.dataset.route = c.route; conn2.append(o); }
      conn2.value = ch.second && [...conn2.options].some(o => o.value === ch.second) ? ch.second : '';
      const firstRoute = () => ((f.connections || []).find(c => c.ref === conn.value) || {}).route;
      const sync2 = () => { const r = firstRoute();
        for (const o of conn2.options) o.disabled = !!o.value && o.dataset.route === r;
        if (conn2.selectedOptions[0] && conn2.selectedOptions[0].disabled) conn2.value = '';
        ch.second = conn2.value; };
      conn.addEventListener('change', sync2); conn2.onchange = () => { ch.second = conn2.value; }; sync2();
      lab2.append(conn2); resDd.append(lab2);
    }
    const off = [...new Map((f.connections || []).filter(c => !c.works).map(c => [c.route, c])).values()];
    if (off.length) resDd.append(el('div', 'dim', 'Not offered: ' + off.map(c => c.route_name + ' (' + sentence(c.why).replace(/\.$/, '') + ')').join('; ') + '.'));
  } else resDd.append(el('div', 'dim', 'No step calls a model, so it uses none of your connections.'));
  // Where it runs: this computer, or a saved machine every step's entry can run on (the others say why).
  const where = el('fieldset', 'plan-choice'); where.dataset.part = 'plan-compute'; where.append(el('legend', null, 'Where it runs'));
  let whereOk = null;
  for (const c of f.compute || []) {
    if (c.kind === 'gpu_host') continue;
    const lab = el('label'); lab.dataset.compute = c.kind; const r = el('input'); r.type = 'radio'; r.name = 'plan-compute-' + cid; r.value = c.id; r.disabled = !c.startable;
    if (c.startable && !whereOk) whereOk = r;
    r.checked = c.startable && c.id === ch.compute; r.onchange = () => { ch.compute = c.id; };
    const w = el('span'); w.append(el('b', null, c.name), el('small', null, c.startable ? (c.note || (c.kind === 'saved_machine' ? 'Every step runs there, under the same controls.' : 'Available.')) : sentence(c.why) + (c.note ? ' ' + c.note : '')));
    lab.append(r, w); where.append(lab);
  }
  if (!where.querySelector('input:checked') && whereOk) { whereOk.checked = true; ch.compute = whereOk.value; }
  resDd.append(where);
  const works = el('fieldset', 'plan-choice'); works.dataset.part = 'plan-works'; works.append(el('legend', null, 'What it works on'));
  let firstOk = null;
  for (const o of f.works_on || []) {
    const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'plan-works-' + cid; r.value = o.id; r.disabled = !o.available;
    if (o.available && !firstOk) firstOk = r;
    r.checked = o.available && o.id === ch.works; r.onchange = () => { ch.works = o.id; drawDocs(); };
    const w = el('span'); w.append(el('b', null, o.name), el('small', null, o.available ? o.text : sentence(o.why))); lab.append(r, w); works.append(lab);
  }
  if (!works.querySelector('input:checked') && firstOk) { firstOk.checked = true; ch.works = firstOk.value; }
  resDd.append(works);
  const docs = el('div', 'plan-field'); docs.dataset.part = 'plan-documents';
  const docList = el('ul'), docNote = el('p', 'dim'), file = el('input');
  file.type = 'file'; file.multiple = true; file.className = 'sr-only';
  const pick = el('button', 'ghost small', 'Attach documents'); pick.type = 'button';
  pick.onclick = () => { kindsOfFiles().then(k => { if (k && k.accept) file.accept = k.accept.join(','); }); file.click(); };
  const drawList = () => { docList.textContent = '';
    for (const r of ch.docs) { const li = el('li', null, r.name + ' '); const x = el('button', 'link', 'Remove'); x.type = 'button';
      x.onclick = () => { ch.docs.splice(ch.docs.indexOf(r), 1); drawList(); }; li.append(x); docList.append(li); } };
  file.onchange = () => { const list = [...file.files]; file.value = '';
    catalogUpload(list, r => { ch.docs.push(r); drawList(); }, w => { docNote.textContent = w; }); };
  docs.append(pick, file, docList, docNote); resDd.append(docs);
  function drawDocs(){ docs.hidden = ch.works !== 'documents'; }
  drawList(); drawDocs();
  const usdLab = el('label', 'plan-field'); usdLab.append(el('span', null, 'Spending limit for this run (US dollars)'));
  const usd = el('input'); usd.type = 'number'; usd.min = '0.01'; usd.step = '0.5'; usd.max = String(f.max_usd_limit || 1000);
  usd.id = 'plan-usd'; usd.dataset.part = 'plan-usd'; usd.value = String(ch.usd || f.max_usd || 5); usd.oninput = () => { ch.usd = usd.value; };
  usdLab.append(usd); resDd.append(usdLab);
  // Project memory the plan's steps name (page/memory.js).
  const mem = typeof memoryRunBox === 'function' ? memoryRunBox(f.memory, 'plan-memory') : null;
  if (mem) resDd.append(mem.box);
  const shown = el('div', 'plan-shown'); shown.dataset.part = 'plan-shown';
  shown.append(el('p', 'dim', 'It runs on the LangGraph host under Haskap’s controls, each entry in its own sandbox. After the steps, Haskap checks what they made, then your approval mode decides'
    + (f.approval ? ' (now: ' + f.approval + ')' : '') + '. Real-world actions always ask you.'));
  // Its steps' requests (and dollars) added up, from your runs or Haskap's tests (page/run_help.js).
  if (typeof estimateLine === 'function') estimateLine(shown, () => ({planner: cid, workflow: ch.workflow || 'plan',
    model: conn ? conn.value : '', second_model: conn2 ? conn2.value : ''}), [conn, conn2]);
  const why = el('div', 'warn-note'); why.id = 'plan-blocked'; why.dataset.part = 'plan-blocked'; why.setAttribute('role', 'status');
  why.hidden = !(f.blockers || []).length; why.textContent = (f.blockers || []).join(' ');
  const acts = el('div', 'plan-acts');
  const go = el('button', 'primary', 'Start run'); go.type = 'button'; go.id = 'plan-start'; go.dataset.part = 'plan-start';
  go.disabled = !!(f.blockers || []).length || (f.needs_model && !conn.value);
  const adj = el('button', null, 'Adjust plan'); adj.type = 'button'; adj.id = 'plan-adjust';
  adj.title = 'Say what to change; the Task Planner revises this plan in the conversation'; adj.onclick = () => adjust();
  const out = el('div', 'dim'); out.dataset.part = 'plan-start-said'; out.setAttribute('role', 'status');
  go.onclick = async () => {
    go.disabled = true; out.textContent = 'Starting…';
    const body = {task_version: f.task_version, workflow: ch.workflow || 'plan', model: conn ? conn.value : '',
      second_model: conn2 ? conn2.value : '', compute: ch.compute || 'local',
      works_on: ch.works || '', documents: ch.works === 'documents' ? ch.docs.map(r => r.id) : [], max_usd: usd.value, request_id: ch.rid,
      memory: !(mem && mem.off())};
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/start', body).catch(e => reachError(e));
    // Refused (a plan revised meanwhile among the reasons): said here; nothing started.
    if (!r || r.error || !r.run_id) { go.disabled = false; out.textContent = (r && r.error) || 'It could not be started.'; return; }
    ch.rid = requestId(); open('entryrun', r.run_id);
  };
  acts.append(go, adj);
  node.append(facts, shown, why, acts, out);
  for (const [i, a] of (v.alternatives || []).entries()) {
    const p = el('p', 'dim'); p.dataset.part = 'plan-alternative';
    p.append('Alternative: ' + a.summary + (a.tradeoff ? ' (' + a.tradeoff + ')' : '') + ' ');
    const use = el('button', 'link small', 'Use this instead'); use.type = 'button';
    use.onclick = () => { use.disabled = true; say('Use alternative ' + (i + 1) + ' instead: ' + a.summary); };
    p.append(use); node.append(p);
  }
  const runs = f.runs || [];
  if (runs.length) {
    const box = el('div', 'plan-runs'); box.dataset.part = 'plan-runs';
    for (const r of runs) box.append(hostPlanStarted(r));
    node.append(box);
  }
}

// One run started from the plan, compact: "Started <run>: <workflow> (version N) · on <model> ·
// spending limit $X · Open the run". Returns the element.
function hostPlanStarted(r){
  const box = el('div', 'plan-started'); box.dataset.part = 'plan-started'; box.dataset.run = r.run_id;
  const what = el('span');
  what.append(el('b', null, 'Started ' + r.run_id + ':'), ' ' + (r.workflow || 'the plan') + ' (version ' + (r.task_version || 1) + ')');
  const res = [r.connection ? 'on ' + r.connection + (r.second_connection ? ' and ' + r.second_connection : '') : 'calls no model',
    r.where && r.where !== 'This PC' ? 'on ' + r.where : '', r.max_usd != null ? 'spending limit ' + money(r.max_usd) : ''].filter(Boolean);
  const go = el('a', null, 'Open the run'); go.href = '#entryrun/' + r.run_id; go.dataset.part = 'plan-started-open';
  go.onclick = e => { e.preventDefault(); open('entryrun', r.run_id); };
  box.append(what, el('span', 'dim', res.join(' · ')), go);
  return box;
}
