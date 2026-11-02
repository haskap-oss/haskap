// harness/ui/page/plan.js
// Purpose: The Proposed plan card in a conversation: the plan a ready task would run, in plain
//   words (Goal, Steps, Workflow, Resources), the decisions that must stay in view (the API
//   spending limit, a larger request limit, paid web search, protected inputs, why Start waits)
//   and Start run · Adjust plan, with the agents, models and settings one press away; once
//   started, a compact record of the plan that was started, linked to its run.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawSession
//   (planCard, for a ready task with no run yet; plansStarted and startedPlanRecord after Start),
//   planStart (planStartedNow).
//
// One mechanism with the Plan details page (#setup/<id>, renderSetup): the card's settings are a
// setupPanel (GET /api/setup, POST /api/workflow/check) and its Start is planStart, so the plan
// checks, the spending approval, the one start per request and the stale-plan refusal are the
// same. The words come from the server's check (harness.ui.plan_view: the steps the definition
// runs, its resources): nothing here is worked out again. The card is built once per task version
// and kept across the conversation's redraws (planCards), so what a person types stays.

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
}`;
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
// One started plan, compact: "Started Run 2: <workflow> · up to N model requests · subscriptions
// only (or the API spending limit) · Open the run". Returns the element.
function startedPlanRecord(r){
  const box = el('div', 'plan-started'); box.dataset.part = 'plan-started'; box.dataset.run = r.run_id;
  const what = el('span');
  what.append(el('b', null, 'Started ' + runNamed(r.run_id, 'run ' + shortId(r.run_id)) + ':'), ' ', r.workflow || 'the proposed plan');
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
