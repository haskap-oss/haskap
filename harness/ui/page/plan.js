// harness/ui/page/plan.js
// Purpose: The Proposed plan card. In a Task Planner conversation (#planner/<id>, the plan flow:
//   harness.haskap_agents, harness.ui.plan_runs), the plan the planner proposed, made of catalog
//   entries: Goal, Steps (each entry with its credit), Workflow (the plan's own, or the
//   Designer's), Resources (the connection every step works on, what it works on, the spending
//   limit), how approval goes, Start run (on the LangGraph host, opening the run's page) and
//   Adjust plan; then the runs started from it. Below that, the card of a conversation started
//   with the earlier Task Planner (kept to read; a message there continues it with the Task
//   Planner): the plan a ready task would run in plain words, its Start on the loop engine, and a
//   step's question on its run.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/new_planner.js
//   (renderAgentConversation: hostPlanCard); index.html drawSession (planCard, for a ready task
//   with no run yet; plansStarted and startedPlanRecord after Start), planStart (planStartedNow),
//   the composer (reviseTarget, sendRevision, stepQuestion, sendAnswer).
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
// Today's planner's card: one mechanism with the Plan details page (#setup/<id>, renderSetup):
// the card's settings are a setupPanel (GET /api/setup, POST /api/workflow/check) and its Start is
// planStart, so the plan checks, the spending approval, the one start per request and the
// stale-plan refusal are the same. The words come from the server's check (harness.ui.plan_view:
// the steps the definition runs, its resources): nothing here is worked out again. The card is
// built once per task version and kept across the conversation's redraws (planCards), so what a
// person types stays.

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

// One card per conversation, for one version of its task (key: the task file): {key, node}.
const planCards = new Map();

// Returns conversation s's Proposed plan card (built once per task version, then the same node), or
// null when s has no ready task. Side effects: the first call for a version reads the task and the
// plan (buildPlanCard) and registers what Adjust plan sends (planNow).
function planCard(s){
  if (!s || s.status !== 'ready' || !s.ticket_path) return null;
  const sid = s.session_id, had = planCards.get(sid);
  if (had && had.key === s.ticket_path) { planContext(s, had.node); return had.node; }
  const node = el('section', 'plan-card'); node.id = 'plan-card'; node.dataset.part = 'plan-card';
  node.setAttribute('aria-labelledby', 'plan-heading');
  planCards.set(sid, {key: s.ticket_path, node});
  buildPlanCard(s, node).catch(e => { node.append(el('div', 'problem', 'Could not show the plan: ' + String(e))); });
  return node;
}

// The project conversations the plan used, said once, in card node's header: the context_view of
// the reply that wrote this version (the same view and count that reply says when no card is
// shown; index.html drawSession leaves it out under the reply while the card is shown). Drawn again
// only when that view changed (a source moved to Trash, for example), so a focused button stays.
function planContext(s, node){
  const head = node.querySelector('.plan-hd');
  if (!head) return;
  const lastSpec = [...(s.turns || [])].reverse().find(x => x.who === 'spec');
  const cv = lastSpec ? lastSpec.context_view : null, key = JSON.stringify(cv || null);
  if (head.dataset.ctx === key) return;
  head.dataset.ctx = key;
  const had = head.querySelector('[data-part=context-used]');
  if (had) had.remove();
  const ctx = typeof projCtxUsed === 'function' ? projCtxUsed(cv) : null;
  if (ctx) head.append(ctx);
}

// The Goal line: the task in one short line, its problem's first clause (to the first ". ",
// "; " or ": "), at most 100 characters (code marks not counted), cut at a word; never the whole
// description, which the reply above and "Read the full task" hold. A cut never leaves a code
// span open: an unmatched backtick is dropped. The card draws it with inline Markdown (mdInline).
function planGoal(f){
  const first = String(f.problem || f.title || '').split(/\n\s*\n/)[0].replace(/\s+/g, ' ').trim();
  // The first sentence (or its part before '; '); a colon (a path, 'the division: ...') never cuts it.
  const m = /^(.{12,}?)(?:[.!?](?=\s|$)|;\s)/.exec(first);
  let one = (m ? m[1] : first).replace(/[.;:,\s]+$/, '');
  const ticks = (one.match(/`/g) || []).length;
  if (one.length - ticks > 100) {
    let cut = 0, n = 0;
    for (; cut < one.length && n < 96; cut++) if (one[cut] !== '`') n++;
    one = one.slice(0, cut).replace(/\s+\S*$/, '') + '…';
  }
  if ((one.match(/`/g) || []).length % 2) { const i = one.lastIndexOf('`'); one = one.slice(0, i) + one.slice(i + 1); }
  return one && !one.endsWith('…') ? one + '.' : one;
}

function planOptionsView(current){
  const v = current.view(), options = (((v.setup || {}).recommendation || {}).options) || [];
  if (options.length < 2) return null;
  const box = el('fieldset', 'plan-options'); box.dataset.part = 'plan-options';
  box.append(el('legend', null, 'Choose a plan'));
  const chosen = (v.params || {}).chosen_plan_option;
  for (const [i, option] of options.entries()) {
    const label = el('label', 'plan-option'); label.dataset.option = String(i);
    const input = el('input'); input.type = 'radio'; input.name = 'plan-option'; input.value = String(i);
    input.checked = i === chosen || (chosen == null && !!option.recommended);
    input.disabled = option.affordable === false;
    input.onchange = () => current.chooseOption(i);
    label.append(input, el('b', null, option.title || 'Plan ' + (i + 1)));
    if (option.recommended) label.append(el('span', 'agent-tag', 'Recommended'));
    if (option.affordable === false) label.classList.add('unavailable');
    if (option.when) label.append(el('span', 'dim', ' ' + option.when));
    const estimate = option.estimate || {}, expected = estimate.expected_requests ?? estimate.expected;
    if (expected != null) label.append(el('span', 'dim', ' · about ' + Math.ceil(expected) + ' requests'));
    label.append(el('span', 'dim', ' · Time isn’t estimated.'));
    for (const give of option.giveups || []) label.append(el('span', 'dim', ' · Gives up: ' + give));
    const reason = option.reason || option.unaffordable_reason;
    if (reason) label.append(el('span', 'warn-note', ' ' + reason));
    box.append(label);
  }
  return box;
}

// Fills card node for conversation s: header (with the project context the plan used, once), the
// facts, the visible decisions, Start run · Adjust plan · Plan details, and the folded agents,
// models and settings (a setupPanel).
async function buildPlanCard(s, node){
  const sid = s.session_id;
  const head = el('div', 'plan-hd');
  const h = el('h2', null, 'Proposed plan'); h.id = 'plan-heading'; head.append(h);
  const loading = el('div', 'plan-loading', 'Preparing the plan…'); loading.setAttribute('role', 'status');
  node.append(head, loading);
  planContext(s, node);
  const t = await api('/api/ticket?path=' + encodeURIComponent(s.ticket_path));
  if (!t || t.error) { loading.textContent = (t && t.error) || 'The task could not be read.'; return; }
  const f = t.fields || {};

  const facts = el('dl', 'plan-facts');
  const goal = fact(facts, 'Goal'); goal.dataset.part = 'plan-goal';
  mdInline(goal, planGoal(f)); goal.append(' ');
  const read = el('button', 'link small', 'Read the full task'); read.type = 'button'; read.id = 'plan-read-task';
  read.onclick = () => openReader('Task', taskReader(f, t)); goal.append(read);
  const stepsDd = fact(facts, 'Steps'); stepsDd.dataset.part = 'plan-steps';
  const flowDd = fact(facts, 'Workflow'); flowDd.dataset.part = 'plan-workflow';
  const resDd = fact(facts, 'Resources'); resDd.dataset.part = 'plan-resources'; resDd.classList.add('plan-res');

  // Never folded: protected inputs, requirement changes to approve, what the task check says,
  // Haskap's own changes to the proposal, then the spending limit and paid search (setupPanel
  // puts them here through opts.visible).
  const shown = el('div', 'plan-shown'); shown.dataset.part = 'plan-shown';
  if ((f.protected_files || []).length) { const p = el('p', null);
    p.append(el('b', null, 'Protected: '), f.protected_files.join(', ') + '. Read only: no agent may change them.');
    p.dataset.part = 'plan-protected'; shown.append(p); }
  const boxes = [];
  if ((t.requirement_changes || []).length) { const rc = requirementChangeBoxes(t.requirement_changes);
    boxes.push(...rc.boxes); shown.append(rc.node); }
  if (t.problem) shown.append(el('div', 'warn-note', t.problem));
  // After Adjust plan: what changed from the plan before, as Haskap compared the two plans
  // (never the Task Planner's own words). A workflow kept because the person did not ask to
  // change it is one of Haskap's notes below.
  const changed = (s.recommendation || {}).changes;
  if (changed) { const c = el('p', null); c.dataset.part = 'plan-changes';
    c.append(el('b', null, 'Changes: '), changed); shown.append(c); }
  const notes = el('div', 'warn-note'); notes.dataset.part = 'plan-notes'; notes.hidden = true; shown.append(notes);
  const decisions = el('div'); shown.append(decisions);

  const why = el('div', 'warn-note'); why.id = 'plan-blocked'; why.dataset.part = 'plan-blocked'; why.hidden = true;
  why.setAttribute('role', 'status');
  const acts = el('div', 'plan-acts');
  const adjust = el('button', null, 'Adjust plan'); adjust.type = 'button'; adjust.id = 'plan-adjust';
  adjust.title = 'Say what to change; Haskap revises this plan in the conversation';
  adjust.onclick = () => changeTask(sid);
  const details = el('a', 'plan-details-link', 'Plan details ›'); details.id = 'plan-details';
  details.href = '#setup/' + encodeURIComponent(sid);
  details.onclick = e => { e.preventDefault(); open('setup', sid); };

  const more = el('details', 'plan-more'); more.id = 'plan-more'; more.dataset.part = 'plan-more';
  more.append(el('summary', null, 'Agents, models and settings'));
  const inner = el('div', 'page'); more.append(inner);

  const current = await setupPanel(inner, s, t.sha256 || '', {visible: decisions, reveal: () => { more.open = true; }});
  const optionView = planOptionsView(current); if (optionView) node.append(optionView);
  loading.remove();
  const rl = planRequestLimit('plan-request-limit', sid, t.sha256 || '', current, {plain: true});
  const res = el('div', 'plan-res-lines');
  resDd.append(rl, res);
  let categories = (typeof libData !== 'undefined' && libData && libData.categories) || [];
  if (!categories.length && typeof libraryData === 'function') {
    try { categories = (await libraryData()).categories || []; } catch { categories = []; }
  }
  // Draws the facts the check gives (steps, workflow, resources, Haskap's notes) again.
  const draw = () => {
    const v = current.view(), pl = v.plan || {}, p = v.params || {}, st = v.setup || {};
    stepsDd.textContent = '';
    const steps = pl.steps || [];
    if (steps.length) { const ol = el('ol', 'plan-steps');
      for (const x of steps) { const li = el('li', null, x.text); if (x.when) li.append(' ', el('span', 'when', x.when)); ol.append(li); }
      stepsDd.append(ol); }
    else stepsDd.append(el('span', 'dim', 'Shown once the team is checked.'));
    if (pl.checks) stepsDd.append(el('div', 'plan-checks', pl.checks));
    // A CAD plan: which criteria Haskap's CAD check measures, and which the CAD Reviewer judges.
    if (pl.cad_evidence) { const ce = el('div', 'plan-checks', pl.cad_evidence); ce.dataset.part = 'plan-cad-evidence'; stepsDd.append(ce); }
    flowDd.textContent = '';
    // Haskap's own workflow made agent by agent is never "My workflow" (its parameters mark it builtin).
    const mineP = p.custom_workflow && !p.custom_workflow.builtin ? p.custom_workflow : null;
    const rec = st.recommendation || s.recommendation || {}, cw = mineP || rec.custom_workflow || null;
    // A workflow made agent by agent the Task Planner proposed (Haskap's own, such as Design a CAD part,
    // or its own steps): its name; the steps above name each agent.
    const comp = st.composed || rec.composed || (s.recommendation || {}).composed || null;
    // One of the person's own workflows: "My workflow: <name>", run as they saved it.
    if (cw) { const mine = el('span', null); mine.dataset.part = 'my-workflow';
      mine.append(el('b', null, 'My workflow: '), cw.name || cw.id); flowDd.append(mine); }
    else if (comp && comp.name) { const c = el('span', null, comp.name); c.dataset.part = 'composed-workflow';
      flowDd.append(c); }
    else {
      const names = typeof stackNamesOf === 'function' ? stackNamesOf(p.stack || [], st.stack_view) : (p.stack || []).join(', ');
      const grouped = typeof workflowCategoryLine === 'function'
        ? workflowCategoryLine(p.stack || [], categories, id => stackNamesOf([id], st.stack_view)) : '';
      flowDd.append(grouped || names);
    }
    if (p.builders > 1) flowDd.append(' · ' + p.builders + ' builders');
    const g = el('button', 'link small', 'View graph'); g.type = 'button'; g.id = 'plan-graph';
    g.onclick = () => current.graph(g); flowDd.append(' · ', g);
    res.textContent = '';
    if (v.routing && v.params) res.append(el('div', null, v.routing.requires_allowance
      ? 'Paid API: within the spending limit below.' : 'Subscriptions only.'));
    if (pl.search) res.append(el('div', null, pl.search));
    // The composer's clarifications (how a thing is counted, a shared application start, delegation,
    // separate verdicts) are never plan changes, so they are never shown under this banner. The
    // composer's adjustments to a stack (a part added or left out because the stack needs or
    // excludes it) are a "change" only once the person has edited the stack and Haskap re-normalised
    // it (changed is the Adjust-plan comparison); on the first Task Planner proposal there was no
    // plan of the person's to change. Other notes (a workflow the planner could not use, a workflow
    // kept across an edit) always show.
    const CLARIFY = /(share one application start|one test step, not two|the lead’?'?s helpers to contribute|Separate verdicts are kept for)/;
    const ADJUST = /\b(was added|was left out|listed twice|cannot be combined)\b/;
    const said = [...new Set((v.notes || []).map(n => sentence(n)))]
      .filter(n => !CLARIFY.test(n) && (changed || !ADJUST.test(n)));
    notes.textContent = said.length ? 'Haskap changed the plan: ' + said.join(' ') : '';
    notes.hidden = !said.length;
  };
  const {go, out} = planStart({s, t, current, rl, boxes, why, id: 'plan-start', extra: draw});
  acts.append(go, adjust, details);
  node.append(facts, shown, why, acts, out, more);
  planNow.set(sid, () => planBody(current, rl));
}

// The plans started in this page's life that the conversation's record may not hold yet, per
// conversation: [record] (planStartedNow).
const startedNow = new Map();
// Takes Start's answer for conversation sid: its plan record (POST /api/run "plan_record"), kept so
// the conversation shows the started plan at once, before the next poll lists the run; the card of
// that task version is dropped. The record names that version's ticket file ("ticket"), so a later
// version (Change task) shows its own card. Returns nothing.
function planStartedNow(sid, runId, rec){
  const card = planCards.get(sid), ticket = card && card.key ? String(card.key).split('/').pop() : '';
  const r = {...(rec || {run_id: runId, at: new Date().toISOString(), workflow: '', requests: null, billing: ''})};
  if (!r.ticket && ticket) r.ticket = ticket;
  startedNow.set(sid, [...(startedNow.get(sid) || []).filter(x => x.run_id !== r.run_id), r]);
  planCards.delete(sid);
}
// Returns the plans started (plansStarted) from the task version conversation s shows now: those
// whose record names its ticket file; one naming none counts only while the task has one version.
function plansOfVersion(s){
  const now = String((s && s.ticket_path) || '').split('/').pop(), one = !((s && s.ticket_versions) || []).length;
  return plansStarted(s).filter(r => r.ticket ? r.ticket === now : one);
}
// Returns the plans started from conversation s, oldest first: its record's (Session.started_plans)
// and those started here since.
function plansStarted(s){
  const kept = (s && s.started_plans) || [], ids = new Set(kept.map(r => r.run_id));
  return [...kept, ...(startedNow.get(s && s.session_id) || []).filter(r => !ids.has(r.run_id))];
}
// The run names a started plan was shown with, by run id: a run's number in its conversation
// never changes, so once known it stays, whatever an older read of the run list says.
const startedRunNames = new Map();
// Returns how a started plan's run is named: "Run 2" once the run list names it (kept from then
// on), else "run c07d13".
function startedRunName(id){
  const named = runNamed(id, '');
  if (named) startedRunNames.set(id, named);
  return startedRunNames.get(id) || 'run ' + shortId(id);
}
// Names each started plan on the page by its run's name once the run list is read (the record
// may be drawn before it is: "run c07d13" becomes "Run 2").
function startedPlanNames(){
  for (const box of document.querySelectorAll('[data-part=plan-started]')) {
    const b = box.querySelector('b'), id = box.dataset.run;
    if (b && id) b.textContent = 'Started ' + startedRunName(id) + ':';
  }
}
// One started plan, compact: "Started Run 2: <workflow> · up to N model requests · subscriptions
// only (or the API spending limit) · Open the run". Returns the element.
function startedPlanRecord(r){
  const box = el('div', 'plan-started'); box.dataset.part = 'plan-started'; box.dataset.run = r.run_id;
  const what = el('span');
  what.append(el('b', null, 'Started ' + startedRunName(r.run_id) + ':'), ' ', r.workflow || 'the proposed plan');
  const res = [];
  if (Number.isInteger(r.requests)) res.push('up to ' + r.requests + ' model requests');
  if (r.billing === 'api') res.push(r.run_usd != null ? 'API spending limit ' + money(r.run_usd) : 'paid API');
  else if (r.billing) res.push('subscriptions only');
  if (r.search) res.push(String(r.search).replace(/\.$/, ''));
  const go = el('a', null, 'Open the run'); go.href = '#run/' + r.run_id; go.dataset.part = 'plan-started-open';
  go.onclick = e => { e.preventDefault(); open('run', r.run_id); };
  box.append(what);
  if (res.length) box.append(el('span', 'dim', res.join(' · ')));
  box.append(go);
  return box;
}

// The run of conversation s whose candidate a message here would revise: its latest run, when that
// run's candidate waits for the person's approval (no decision on it yet). Null otherwise: then the
// conversation's next step is its run's page (nextForTask).
function reviseTarget(s){
  if (!s || s.status !== 'ready' || s.in_flight || typeof taskRuns !== 'function') return null;
  // A revised task version with its own plan card: a message there revises the task, not a run.
  if (typeof planCardDue === 'function' && planCardDue(s)) return null;
  const r = taskRuns(s)[0];
  if (!r || runItem(r).running) return null;
  const ra = approvalOf(r.run_id, r.publication), ph = r.phase || {};
  if (ra && ['changes_requested', 'rejected'].includes(ra.state)) return null;
  if (['published', 'prepared', 'pushed', 'failed'].includes((r.publication || {}).state)) return null;
  return ph.phase === 'awaiting' && ph.action === 'approve' ? r : null;
}
// Sends text as a change request for run r's candidate, as Request changes on its Approve tab does
// (POST /api/run/<id>/git/request-changes with the candidate GET /api/run/<id>/git names and the
// decision state the page read): the Task Planner plans the revision in this same conversation, and
// the revised candidate is checked, reviewed and needs approval again. rid is the message's request
// id (a resend is the same request). Returns the server's answer ({ok, ...} or {ok: false, error}).
async function sendRevision(r, text, rid){
  let g;
  try { g = await api('/api/run/' + r.run_id + '/git'); }
  catch (e) { return {ok: false, error: 'Could not reach Haskap.', recovery: 'Your text is still in the box. Send it again.'}; }
  const k = (g && g.candidate) || {}, a = (g && g.approval) || null;
  if (!k.commit) return {ok: false, error: (g && g.error) || 'This run has no candidate to change.', recovery: 'Open the run to see where it stands.'};
  try {
    return await post('/api/run/' + r.run_id + '/git/request-changes', {candidate_id: k.candidate_id || '',
      candidate_commit: k.commit, candidate_tree: k.tree || '', feedback: text, request_id: rid,
      ...(a && a.seq != null ? {seen_seq: a.seq} : {})});
  } catch (e) { return {ok: false, error: 'Your request was not sent: ' + (e.message || e), recovery: 'Send it again: the same request is sent, never a second one.'}; }
}

// The question a step of conversation s's latest run asked you, when that run stopped for it (the
// run row's question, harness.ui.plan_view.step_question): {run, q: {step, label, question,
// options}}, or null.
function stepQuestion(s){
  if (!s || s.in_flight || typeof taskRuns !== 'function') return null;
  const r = taskRuns(s)[0];
  return r && r.question && !runItem(r).running ? {run: r, q: r.question} : null;
}
// The question asked, in the conversation: "<step> asks:", the question, and its options as
// buttons that only fill the composer. Returns the element.
function stepQuestionCard(sq){
  const box = el('div', 'plan-started'); box.dataset.part = 'step-question'; box.dataset.run = sq.run.run_id;
  const head = el('span'); head.append(el('b', null, sq.q.label + ' asks:'), ' ', sq.q.question);
  box.append(head);
  for (const o of sq.q.options || []) { const b = el('button', 'ghost small', o); b.type = 'button'; b.dataset.part = 'step-option';
    b.onclick = () => { const i = document.getElementById('input'); i.value = o; i.dispatchEvent(new Event('input', {bubbles: true})); i.focus(); };
    box.append(b); }
  return box;
}
// Sends text as the answer to the question of run r (POST /api/run/<id>/resume {answer}): the run
// continues from where the step asked, with the answer in the task's notes. rid is the message's
// request id. Returns the server's answer ({started, run_id} or {started: false, error}).
async function sendAnswer(r, text, rid){
  try { return await post('/api/run/' + r.run_id + '/resume', {request_id: rid, answer: text}); }
  catch (e) { return {started: false, error: 'Your answer was not sent: ' + (e.message || e), recovery: 'Send it again.'}; }
}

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
