// harness/ui/page/plan.js
// Purpose: The Proposed plan card. In a conversation with Haskap (#planner/<id>, the plan flow:
//   harness.haskap_agents, harness.ui.plan_runs), the plan Haskap proposed, made of catalog
//   entries, as one document: Goal, Steps (each entry with its credit), the items it is given from
//   the person's Library (which steps take each; Remove), the Workflow and its
//   graph (page/graph.js, harness.ui.plan_graph; the same in words, to download), one line of
//   how it runs (model and connection, where, what it works on, the limit: from Haskap's
//   questions), the modifiers for this run, and Start run (on the LangGraph host; the run lives
//   in the same conversation: page/conversation_run.js); then the runs started from it. A step whose entry is not installed offers its
//   install (the Catalog's: page/catalog.js entryInstall*) with its progress ("Installing
//   Godogen… 40%"), and Start run waits until it is installed. Nothing here starts or answers a loop run any
//   more (the removal of the old system: S3, and the run page with S4). Beside Start run, Save as
//   workflow keeps the card's workflow on the Workflows tab (hostPlanSaveWorkflow); a plan made from a
//   saved workflow says "From your workflow <name>" under its title (hostPlanFromWorkflow). The
//   workflow's graph and words (hostWorkflowGraphInto) are also Haskap's proposed workflow piece's.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/new_planner.js
//   (renderAgentConversation: hostPlanCard); page/voice_call.js (the call's stage, and the
//   pictures of the card on its slides: hostPlanCard with a scope of its own).
//
// The conversation's card: everything it says comes from GET
// /api/agents/c/<id>/plan (harness.ui.plan_runs.plan_form); Start posts
// /api/agents/c/<id>/start with the plan version read (a plan revised meanwhile is refused, never
// started unseen) and one request id per card (a second press starts nothing new). The person's
// choices (connection, a second connection for a step whose entry takes two, where it runs: this
// computer or a machine, what it works on, documents, limit, workflow) are kept per
// conversation across the redraws of the conversation (hostPlanChoices). This card's Start is
// the only way a page starts a run. What must be done first is on the card: an install, a
// required sign-in with a step's vendor (Sign in, run in a sandbox: page/entry_setup.js
// entrySigninBox), an account a step needs (Connect in place; the optional ones on one quiet
// line), and for a dual-use entry the person's own tick, sent as "confirmed"; the accounts in use
// that bill the person outside the spending limit are said beside it.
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
.plan-card ul.plan-library{margin:0;padding-left:18px;display:grid;gap:4px;font-size:13.5px}
.plan-card .plan-res{display:flex;flex-direction:column;gap:2px}
.plan-card .plan-res .request-limit{margin:0}
.plan-card .plan-shown:empty{display:none}
.plan-card .plan-shown p{margin:0;font-size:14px}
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
.plan-card .plan-runs{display:grid;gap:6px}
.plan-card ol.plan-wf{margin:6px 0 0;padding-left:20px;display:flex;flex-direction:column;gap:3px;font-size:13.5px}
.plan-card ol.plan-wf .dim{font-size:12.5px}
.plan-card .plan-wf-ends{color:var(--dim);font-size:12.5px;margin-top:4px}
.plan-card .plan-graph{height:min(520px,70vh);min-height:320px;min-width:0;display:flex;flex-direction:column;margin:6px 0}
.plan-card details.plan-wf-words > summary{cursor:pointer;color:var(--dim);font-size:13.5px}
.plan-card .plan-wf-title{margin:4px 0 0;font-size:14px;font-weight:600}
.plan-card .plan-setup{margin:0;font-size:13.5px}
.plan-card .plan-tags{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.plan-card .plan-tags-label{color:var(--dim);font-size:12.5px;margin-right:2px}
.plan-card .plan-tag{border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:2px 10px;font-size:12.5px;background:var(--panel)}
.plan-card .plan-install{display:grid;gap:5px;margin-top:4px;max-width:440px}
.plan-card .plan-install-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;font-size:12.5px}
.plan-card .plan-install-row .warn-note{margin:0}
.plan-card .plan-signin{display:grid;gap:6px;padding:10px 12px;border:1px solid color-mix(in srgb,var(--st-warning) 40%,var(--line));border-radius:var(--r-box);
  background:color-mix(in srgb,var(--st-warning) 7%,transparent);min-width:0}
.plan-card .plan-confirm{display:flex;gap:8px;align-items:baseline;font-size:14px;overflow-wrap:anywhere;min-width:0}
.plan-card .plan-confirm input{flex:none}
.plan-card .plan-from{margin:-6px 0 0;font-size:13.5px;overflow-wrap:anywhere}
.plan-card .plan-save-wf{display:inline-flex;flex-wrap:wrap;align-items:center;gap:4px 10px;min-width:0}
.plan-card .plan-save-wf .warn-note:empty{display:none}
.wf-saved{font-size:14px;overflow-wrap:anywhere}.wf-saved-mark{color:var(--st-completed);font-weight:600}
/* Haskap's proposed workflow, its own piece of the reply (page/new_planner.js npWorkflowPiece): the
   plan card's look and its very graph, with a Workflow tag, the inputs it asks for, and Save. */
.wf-piece .wf-kind{display:inline-flex;align-items:center;gap:6px;width:max-content;font-size:11.5px;font-weight:600;letter-spacing:.04em;
  text-transform:uppercase;padding:2px 9px;border-radius:min(999px,var(--r-cap));color:var(--link);background:var(--accent-soft)}
.wf-piece .wf-kind svg{width:13px;height:13px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.wf-piece .wf-title{margin:0;font-size:17px;font-weight:600;overflow-wrap:anywhere}
.wf-piece .wf-sub{margin:0;font-size:14px;overflow-wrap:anywhere}
.wf-piece .wf-inputs{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:13px;color:var(--dim)}
.wf-piece .wf-input{font-size:12.5px;padding:2px 10px;border:1px dashed var(--line);border-radius:min(999px,var(--r-cap));color:var(--dim);overflow-wrap:anywhere}
.wf-piece .wf-input b{color:var(--ink);font-weight:500}`;
(() => { const s = document.createElement('style'); s.id = 'plan-css'; s.textContent = PLAN_CSS; document.head.append(s); })();

// ---- The Proposed plan of a conversation with Haskap: the plan flow on the LangGraph host ----

// The person's choices on each conversation's card, kept across its redraws: cid -> {model,
// second, compute, works, usd, workflow, docs: [attachment records], rid (the start's request
// id), version}.
const hostPlanChoices = new Map();
// The workflow graph drawn on each conversation's card (page/graph.js), by conversation: its key,
// unmounted when the card is drawn again.
const hostPlanGraphs = new Map();

// Returns the Proposed plan card of conversation v (a view of GET /api/agents/c/<id>, with a
// task), filled from its start form when that is read. adjust() opens the conversation's box for
// what to change; say(text) sends text to Haskap (an alternative chosen). The card is a
// section#plan-card (data-flow=host). Drawn elsewhere too (the voice call's stage), a scope names
// that copy, so its graph is its own and the chat's card keeps its graph; picture: the card is
// drawn for a picture of it (a slide's), with no graph. node.filled settles once it is filled.
function hostPlanCard(v, {say, scope = '', picture = false}){
  const cid = v.id, t = v.task || {};
  const node = el('section', 'plan-card'); node.id = 'plan-card'; node.dataset.part = 'plan-card'; node.dataset.flow = 'host';
  node.dataset.version = String(t.version || 0); node.setAttribute('aria-labelledby', 'plan-heading');
  const head = el('div', 'plan-hd'); const h = el('h2', null, 'Proposed plan'); h.id = 'plan-heading';
  head.append(h, el('span', 'dim', 'Version ' + (t.version || 1)));
  const loading = uiWorkingLine('div', 'Reading the plan…', 'plan-loading'); loading.setAttribute('role', 'status');
  node.append(head);
  const from = hostPlanFromWorkflow(v); if (from) node.append(from);
  node.append(loading);
  node.filled = hostPlanFill(v, node, loading, {say, scope, picture}).catch(e => { loading.remove(); node.append(el('div', 'problem', 'Could not show the plan: ' + String(e.message || e))); });
  return node;
}

// The choices of conversation cid for plan version version (a new version keeps the connection,
// what it works on and the limit, and gets a new request id; its workflow is chosen anew: the
// first one offered).
function hostChoices(cid, version){
  let c = hostPlanChoices.get(cid);
  if (!c) { c = {docs: []}; hostPlanChoices.set(cid, c); }
  if (c.version !== version) { c.version = version; c.rid = requestId(); c.workflow = ''; }
  return c;
}

// A host workflow (haskap-host/1) in words, as it would run: its steps in the order they are first
// reached from its start, each with what it is (a catalog entry's step, an extracted agent, a host
// agent's turn, Haskap's checks, your decision), where it goes other than on to the next step (a
// loop back, a branch, with how many times at most), then how it can end. Returns the element.
const HOST_OUTCOME_WORDS = {completed: 'it finishes', failed: 'it fails', stopped: 'it is stopped', passed: 'it passes',
  cannot_verify: 'it cannot be checked', accept: 'you accept', revise: 'you ask for changes', reject: 'you reject'};
function hostWorkflowWords(wf){
  const box = el('div'); box.dataset.part = 'plan-workflow-steps';
  const nodes = new Map((wf.nodes || []).map(n => [n.id, n])), edges = wf.edges || [];
  const order = [], seen = new Set(), queue = [wf.start];
  while (queue.length) { const id = queue.shift(); if (seen.has(id) || !nodes.has(id)) continue; seen.add(id);
    if (nodes.get(id).type !== 'end') order.push(id); for (const e of edges) if (e.from === id) queue.push(e.to); }
  for (const [id, n] of nodes) if (!seen.has(id) && n.type !== 'end') order.push(id);
  const num = new Map(order.map((id, i) => [id, i + 1]));
  // (A step done by one of the person's saved agents names it: "your agent Security Reviewer".)
  const kind = n => n.type === 'entry' ? (n.check ? 'checks with ' : '') + n.entry + (n.entry_point ? ' · ' + n.entry_point : '')
    : n.type === 'extracted' ? n.entry + '’s agent ' + n.agent
    : n.type === 'agent' && n.saved_agent ? 'your agent ' + (n.saved_agent.name || n.saved_agent.id)
    : n.type === 'agent' ? 'a turn of ' + n.agent
    : n.type === 'check' ? 'Haskap’s checks' : n.type === 'person' ? 'you decide' : n.type;
  const ol = el('ol', 'plan-wf');
  order.forEach((id, i) => {
    const n = nodes.get(id), li = el('li'); li.dataset.node = id;
    if (n.saved_agent) li.dataset.savedAgent = n.saved_agent.id || '';
    li.append(el('b', null, n.label || kind(n)));
    // What it is, unless its label already says so (Haskap's checks, your decision).
    const same = x => String(x || '').toLowerCase().replace(/[’']/g, "'");
    if (n.label && same(n.label) !== same(kind(n)) && !['check', 'person'].includes(n.type)) li.append(' ', el('span', 'dim', '(' + kind(n) + ')'));
    for (const e of edges) {
      if (e.from !== id || !num.has(e.to) || e.to === order[i + 1]) continue;
      const when = (e.when || []).length ? 'If ' + e.when.map(w => HOST_OUTCOME_WORDS[w] || w).join(' or ') + ': ' : 'Otherwise: ';
      li.append(el('div', 'dim', when + (num.get(e.to) <= i + 1 ? 'back to ' : 'on to ') + num.get(e.to)
        + (e.max ? ', at most ' + e.max + (e.max === 1 ? ' time' : ' times') : '') + '.'));
    }
    ol.append(li);
  });
  box.append(ol);
  const ends = [...nodes.values()].filter(n => n.type === 'end' && n.detail).map(n => n.detail);
  if (ends.length) box.append(el('div', 'plan-wf-ends', 'It ends early when one of these happens: ' + ends.map(x => sentence(x).replace(/\.$/, '')).join('; ') + '.'));
  return box;
}

// Draws workflow w ({workflow: the haskap-host/1 document, graph: it drawn, harness.ui.plan_graph})
// into holder, as the Proposed plan card's Workflow section draws it, and as Haskap's proposed
// workflow piece in the chat does (page/new_planner.js npWorkflowPiece): the graph (page/graph.js:
// Preview, − and +, Fit, the side panel, Export PNG, Full screen, Key), then "The workflow in words"
// with Download workflow. key: the graph's key; steps: the plan's steps' entries in order; file: the
// downloaded file's name, before "-workflow.json". Returns the graph's key ('' when none is drawn).
function hostWorkflowGraphInto(holder, w, {key, steps = [], file = 'workflow'}){
  let drawn = '';
  if (w.graph && window.HaskapGraph) {
    const gbox = el('div', 'plan-graph'); gbox.dataset.part = 'plan-workflow-graph';
    // Which of its cards each step is (the voice call's ink points at them): the steps' entries
    // in order, and each entry's cards (its open group, its folded card, its single card).
    gbox.dataset.steps = JSON.stringify(steps);
    const cards = {};
    for (const n of w.workflow.nodes || []) if (n.entry && !cards[n.entry]) cards[n.entry] = ['grp:' + n.id, 'wf:' + n.id];
    gbox.dataset.cards = JSON.stringify(cards);
    holder.append(gbox);
    gbox.dataset.graph = key;
    // It fills its box inside the card (fill), never wider than the card, fitted (fit): Fit's
    // view once the card has its size, and again whenever that changes.
    window.HaskapGraph.mountGraph(gbox, w.graph, {key, preview: true, remember: false, poll: false, fill: true, fit: true});
    drawn = key;
  }
  const words = el('details', 'plan-wf-words'); words.append(el('summary', null, 'The workflow in words'), hostWorkflowWords(w.workflow));
  words.open = !(w.graph && window.HaskapGraph);
  const dl = el('button', 'link small', 'Download workflow'); dl.type = 'button'; dl.dataset.part = 'plan-workflow-download';
  dl.title = 'The workflow as it would run (haskap-host/1). Run it on this computer with harness host run <the file>.';
  dl.onclick = () => { const url = URL.createObjectURL(new Blob([JSON.stringify(w.workflow, null, 1)], {type: 'application/json'})), a = el('a');
    a.href = url; a.download = file + '-workflow.json'; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 30000); };
  words.append(dl);
  holder.append(words);
  return drawn;
}

// Fills card node of conversation v from its start form (GET /api/agents/c/<id>/plan), as one
// document: the goal (with the full task folded), the steps with each entry's credit, the workflow
// and its graph, one line of how it runs (the model and connection, where it runs, what it works
// on, the spending limit: from Haskap's questions), the modifiers for this run, then Start run.
// Nothing here asks for those again: changes are asked for in the conversation.
async function hostPlanFill(v, node, loading, {say, scope = '', picture = false}){
  const cid = v.id, t = v.task || {}, gkey = scope ? cid + ':' + scope : cid;
  const f = await api('/api/agents/c/' + encodeURIComponent(cid) + '/plan');
  loading.remove();
  if (!f || f.error) { node.append(el('div', 'problem', (f && f.error) || 'The plan could not be read.')); return; }
  const ch = hostChoices(cid, f.task_version);
  const facts = el('dl', 'plan-facts');
  const goal = fact(facts, 'Goal'); goal.dataset.part = 'plan-goal';
  goal.append(el('b', null, t.title || f.title), el('br'), t.goal || f.goal || '');
  // The full task (what done shows, when to stop, the assumptions).
  const full = el('details', 'plan-more'); full.append(el('summary', null, 'The full task'));
  if (typeof npTask === 'function') full.append(npTask(v));
  goal.append(full);
  const stepsDd = fact(facts, 'Steps'); stepsDd.dataset.part = 'plan-steps';
  const ol = el('ol', 'plan-steps');
  // Why it cannot start (filled below); an entry's install is offered once, on its first step.
  const why = el('div', 'warn-note'), installsShown = new Set();
  for (const st of f.steps || []) {
    const li = el('li'); li.dataset.entry = st.entry;
    li.append(el('b', null, st.name), ' ' + (st.does || st.entry_point));
    const c = st.credit || {}, cr = el('div', 'plan-credit');
    if (c.repo) { const a = el('a', null, c.repo); a.href = c.repo; a.target = '_blank'; a.rel = 'noopener noreferrer'; cr.append(a); }
    if (st.saved_agent) {
      // One of the person's saved agents: "Your agent, version 2", run on Claude Code; one that is
      // gone says why (Start waits, in the card's blockers).
      li.dataset.savedAgent = st.saved_agent.id || '';
      const sa = el('div', 'plan-credit'); sa.dataset.part = 'plan-step-saved-agent';
      sa.append('Your agent, version ' + (st.saved_agent.version || 1) + ' · runs on ' + (c.name || st.entry));
      li.append(sa);
      if (st.saved_agent.missing) { const m = el('div', 'warn-note', st.saved_agent.missing); m.dataset.part = 'plan-step-agent-missing'; li.append(m); }
    } else {
      cr.append([typeof catalogVersion === 'function' ? catalogVersion(c) : c.version, c.licence_line || c.licence, st.agent ? 'its extracted agent ' + st.agent : 'run unmodified'].filter(Boolean).map(x => ' · ' + x).join(''));
      li.append(cr);
    }
    // Where the plan places it, and what Haskap inferred it needs: said as Haskap's inference,
    // which the person changes by asking Haskap in the conversation.
    // A standing request it follows, quietly: "· you asked on Tuesday" (page/graph.js askedWords).
    const away = st.machine && st.machine !== 'local';
    const asked = window.HaskapGraph && window.HaskapGraph.askedWords ? window.HaskapGraph.askedWords(st.asked) : '';
    if (away || st.needs_words || asked) {
      const pl = el('div', 'plan-credit'); pl.dataset.part = 'plan-step-machine';
      if (away || asked) pl.append('Runs on ' + (away ? st.machine_label || st.machine : 'this computer'));
      if (asked) { const r = el('span', 'dim', ' · ' + asked); r.dataset.part = 'plan-step-asked'; r.title = (st.asked || []).map(a => '“' + a.text + '”').join('; '); pl.append(r); }
      if (st.needs_words) pl.append((pl.childNodes.length ? ' · ' : '') + "Haskap's inference: it needs " + st.needs_words + ((st.needs || {}).why ? ' (' + st.needs.why + ')' : '') + '. Tell Haskap if that is wrong.');
      li.append(pl);
    }
    // The model Spread models chose for it, quietly: "· spread" (its reason on hover).
    if (st.spread && st.model_name) {
      const md = el('div', 'plan-credit'); md.dataset.part = 'plan-step-model';
      const r = el('span', 'dim', ' · spread'); r.dataset.part = 'plan-step-spread'; r.title = st.model_why || '';
      md.append('Model: ' + st.model_name, r);
      li.append(md);
    } else if (st.spread_off) {
      // Haskap's own Spread models pill (its View agent) is off: its steps do not spread.
      const md = el('div', 'plan-credit'); md.dataset.part = 'plan-step-model';
      const r = el('span', 'dim', (st.model_name ? ' · ' : '') + (st.model_why || 'Spread off for this agent'));
      r.dataset.part = 'plan-step-spread-off';
      r.title = st.saved_agent ? 'This agent’s Spread models pill is off (its View agent in Agents and workflows), so this step uses the first model of its own list that is available.'
        : 'Haskap’s Spread models pill is off (its View agent in Agents and workflows), so this step uses Haskap’s model.';
      if (st.model_name) md.append('Model: ' + st.model_name);
      md.append(r);
      li.append(md);
    }
    if (!st.installed && !installsShown.has(st.entry)) {
      installsShown.add(st.entry);
      li.append(hostPlanInstall(st, job => hostPlanInstallSaid(f, st, job, why), () => hostPlanRefill(v, node, {say, scope, picture})));
    }
    ol.append(li);
  }
  stepsDd.append(ol, el('div', 'plan-checks', 'Then Haskap checks what they made, and your decision.'));
  if ((f.library || []).length) facts.append(...hostPlanLibrary(f, cid, () => hostPlanRefill(v, node, {say, scope, picture}), picture));
  node.append(facts);
  // The workflow that runs the plan, inside the card: its graph (each catalog entry a card that
  // opens into its own steps), then the same in words; Haskap's own workflow is chosen when it
  // made one for this version.
  const flows = f.workflows || [];
  if (!flows.some(w => w.id === ch.workflow && w.current)) ch.workflow = ((flows.find(w => w.current) || {}).id) || 'plan';
  const wfSec = el('section', 'plan-wf-sec'); wfSec.dataset.part = 'plan-workflow';
  const wfHead = el('h3', 'plan-wf-title', 'Workflow');
  const shownFlow = el('div');
  const drawFlow = () => {
    shownFlow.textContent = '';
    const was = hostPlanGraphs.get(gkey);
    if (was && window.HaskapGraph) { window.HaskapGraph.unmount(was); hostPlanGraphs.delete(gkey); }
    const w = flows.find(x => x.id === ch.workflow);
    if (!w || !w.workflow || picture) return;
    if (w.text && flows.length > 1) shownFlow.append(el('p', 'dim', w.text));
    const key = hostWorkflowGraphInto(shownFlow, w, {key: 'plan-graph-' + (scope ? scope + '-' : '') + cid + '-' + w.id,
      steps: (f.steps || []).map(s => s.entry), file: cid});
    if (key) hostPlanGraphs.set(gkey, key);
  };
  if (flows.length > 1) {
    const box = el('div', 'plan-choice'); box.setAttribute('role', 'radiogroup'); box.setAttribute('aria-label', 'Workflow');
    for (const w of flows) { const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'plan-wf-' + cid; r.value = w.id;
      r.disabled = !w.current; r.checked = w.id === ch.workflow && w.current; r.onchange = () => { ch.workflow = w.id; drawFlow(); };
      lab.append(r, el('b', null, w.name)); box.append(lab); }
    wfSec.append(wfHead, box, shownFlow);
  } else wfSec.append(wfHead, shownFlow);
  node.append(wfSec); drawFlow();
  // How it runs, in one line, from Haskap's questions; then the modifiers for this run.
  const setup = el('p', 'dim plan-setup', f.setup_line || ''); setup.dataset.part = 'plan-setup';
  node.append(setup);
  if ((f.chips || []).length) {
    const tags = el('div', 'plan-tags'); tags.dataset.part = 'plan-modifiers';
    tags.append(el('span', 'plan-tags-label', 'Modifiers for this run'));
    for (const c of f.chips) tags.append(el('span', 'plan-tag', c));
    node.append(tags);
  }
  // The accounts in use that bill your own account, beside the limit the setup line says.
  if ((f.outside_limit || {}).words) {
    const o = el('p', 'dim plan-setup plan-outside', f.outside_limit.words); o.dataset.part = 'plan-outside-limit';
    node.append(o);
  }
  const refill = () => hostPlanRefill(v, node, {say, scope, picture});
  // A licence answer remembered for the project that this plan relies on: one quiet line each,
  // with Forget (then Start waits, and Haskap asks again).
  for (const r of f.licence_remembered || []) node.append(hostPlanLicenceLine(cid, r, refill, picture));
  // An account a step needs that is not connected (its entry's required ones, and those its task
  // asks for): Connect, here, and Start waits; the optional ones on one quiet line
  // (page/entry_setup.js).
  if (typeof entryAccountsInline === 'function') {
    const inline = entryAccountsInline(f.accounts_missing, refill);
    if (inline) node.append(inline);
    const opt = typeof entryOptionalAccounts === 'function' ? entryOptionalAccounts(f.accounts_optional, refill) : null;
    if (opt) node.append(opt);
  }
  // A required sign-in with a step's vendor (Unity, Steam, Burp Suite): "Sign in to Unity first."
  // with its steps and Sign in, which runs the vendor's own sign-in in a sandbox of its own
  // (page/entry_setup.js entrySigninBox); once signed in the card is read again.
  for (const s of f.signins || []) {
    const row = el('div', 'plan-signin'); row.dataset.part = 'plan-signin'; row.dataset.entry = s.entry;
    row.append(el('b', null, 'Sign in to ' + (s.vendor || s.name) + ' first.'));
    if (typeof entrySigninBox === 'function' && !picture) row.append(entrySigninBox(s.entry, s, x => { if (x.signed_in) refill(); }));
    node.append(row);
  }
  // A dual-use entry (REA): what you confirm for this run, ticked by you; Start waits for it.
  const ticks = [];
  for (const c of f.confirm || []) {
    const lab = el('label', 'plan-confirm'); lab.dataset.part = 'plan-confirm'; lab.dataset.entry = c.entry;
    const box = el('input'); box.type = 'checkbox'; box.dataset.part = 'plan-confirm-box';
    lab.append(box, el('span', null, c.name + ': ' + c.text));
    ticks.push({entry: c.entry, box}); node.append(lab);
  }
  why.id = 'plan-blocked'; why.dataset.part = 'plan-blocked'; why.setAttribute('role', 'status');
  why.hidden = !(f.blockers || []).length; why.textContent = (f.blockers || []).join(' ');
  const acts = el('div', 'plan-acts');
  const go = el('button', 'primary', 'Start run'); go.type = 'button'; go.id = 'plan-start'; go.dataset.part = 'plan-start';
  const blocked = !!(f.blockers || []).length || (f.needs_model && !(f.setup || {}).model);
  go.disabled = blocked || ticks.some(t => !t.box.checked);
  for (const t of ticks) t.box.onchange = () => { go.disabled = blocked || ticks.some(x => !x.box.checked); };
  const out = el('div', 'dim'); out.dataset.part = 'plan-start-said'; out.setAttribute('role', 'status');
  // This version of the plan running now: its run is above (its strip and notes), not started twice.
  const rows = typeof entryRunRows === 'object' ? entryRunRows : {};
  if ((f.runs || []).some(r => r.task_version === f.task_version
      && ['running', 'starting', 'waiting', 'paused', undefined].includes((rows[r.run_id] || {}).state))) {
    go.disabled = true; out.textContent = 'This plan is running now. Its progress is above.';
    for (const t of ticks) t.box.disabled = true;
  }
  go.onclick = async () => {
    go.disabled = true; out.textContent = 'Starting…';
    // How it runs is what Haskap's questions set up (the start form's setup); only the version
    // read, the workflow shown and this card's request id are sent.
    const body = {task_version: f.task_version, workflow: ch.workflow || 'plan', request_id: ch.rid,
      confirmed: ticks.filter(t => t.box.checked).map(t => t.entry)};
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/start', body).catch(e => reachError(e));
    // Refused (a plan revised meanwhile among the reasons): said here; nothing started.
    if (!r || r.error || !r.run_id) { go.disabled = false; out.textContent = (r && r.error) || 'It could not be started.'; return; }
    // The run lives in this conversation (page/conversation_run.js): its strip appears at the top
    // and its progress below; nothing opens elsewhere.
    ch.rid = requestId(); out.textContent = '';
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  acts.append(go);
  if (!picture) acts.append(hostPlanSaveWorkflow(v, f, ch));
  node.append(why, acts, out);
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

// A step's install, for step st whose entry is not installed: "Not installed yet · about 2.1 GB"
// with Install, then its progress (a thin bar with "Installing Godogen… 40%"), or its error with
// Try again; the Catalog's install (entryInstallStart), followed as the Catalog's cards follow it.
// said(job) is told each change (the card's reasons to wait); installed() once it is installed.
// Returns the element.
function hostPlanInstall(st, said, installed){
  const box = el('div', 'plan-install'); box.dataset.part = 'plan-step-install'; box.dataset.entry = st.entry;
  const row = el('div', 'plan-install-row');
  const words = el('span', 'warn-note', 'Not installed yet · ' + ((st.size || {}).words || 'size not known'));
  const ins = el('button', 'small', 'Install ' + st.name); ins.type = 'button'; ins.dataset.part = 'plan-step-install-button';
  row.append(words, ins);
  const prog = el('div', 'entry-install'); prog.dataset.part = 'plan-step-install-progress';
  box.append(row, prog);
  let following = false;
  const show = job => {
    if (job && job.state === 'installed') { if (box.isConnected) installed(); return false; }
    const going = entryInstallGoing(job);
    row.hidden = going; ins.disabled = going;
    entryInstallShow(prog, job, st.name, go);
    said(job);
    return going;
  };
  const follow = job => {
    if (show(job) && !following) { following = true; entryInstallsOn(jobs => { const k = box.isConnected && show(jobs[st.entry]); following = !!k; return k; }); }
  };
  // Starts its install (or Try again's).
  const go = async () => {
    ins.disabled = true;
    const j = await entryInstallStart(st.entry);
    if (j.error) { ins.disabled = false; show({state: 'failed', error: j.error}); return; }
    follow(j);
  };
  ins.onclick = go;
  if (st.install) setTimeout(() => follow(st.install), 0);
  return box;
}

// The card's reason to wait for step st's install (its form f's blockers, the one the server gave
// for that entry: f.install_blockers), said again from its job: "Installing Godogen… 40%. Start
// run waits for it."; the other reasons stay as they are. why: the card's reasons element.
function hostPlanInstallSaid(f, st, job, why){
  const at = (f.install_blockers || {})[st.entry];
  if (at == null || !job) return;
  const pct = job.state === 'installing' && job.percent != null ? ' ' + job.percent + '%' : '';
  f.blockers[at] = job.state === 'installing' ? 'Installing ' + st.name + '…' + pct + '. Start run waits for it.'
    : job.state === 'queued' ? 'Waiting to install ' + st.name + '. Start run waits for it.'
    : job.state === 'failed' ? sentence(job.error || st.name + ' could not be installed') + ' Try again on its step.'
    : f.blockers[at];
  why.textContent = f.blockers.join(' '); why.hidden = !f.blockers.length;
}

// The plan's "From your Library" fact: each item the conversation holds for its run (form f's
// library), with the steps that take it ("Given to step 1") or, when none does, that nothing in the
// plan takes it (Start waits, the card's reasons say it plainly); each with Remove (POST
// /api/agents/c/<id>/library-remove), after which the card is read again (refill). No Remove on a
// picture of the card. Returns [dt, dd].
function hostPlanLibrary(f, cid, refill, picture){
  const dt = el('dt', null, 'From your Library'), dd = el('dd'); dd.dataset.part = 'plan-library';
  const ul = el('ul', 'plan-library');
  for (const it of f.library) {
    const li = el('li'); li.dataset.item = it.id; li.dataset.part = 'plan-library-item';
    const steps = it.steps || [];
    li.append(el('b', null, it.name), ' ', el('span', 'dim', '(' + (it.kind_name || 'File') + ')'), ' ');
    const said = el('span', it.taken ? 'dim' : 'warn-note', it.taken
      ? 'Given to ' + (steps.length === 1 ? 'step ' : 'steps ') + steps.join(', ') + ' as a read-only copy'
      : 'No step takes ' + (it.words || 'it'));
    said.dataset.part = it.taken ? 'plan-library-given' : 'plan-library-refused';
    li.append(said);
    if (!picture) {
      const rm = el('button', 'link small', 'Remove'); rm.type = 'button'; rm.dataset.part = 'plan-library-remove';
      rm.setAttribute('aria-label', 'Remove ' + it.name + ' from this conversation');
      rm.onclick = async () => { rm.disabled = true;
        const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/library-remove', {item: it.id}).catch(e => reachError(e));
        if (!r || r.error) { rm.disabled = false; li.append(el('span', 'warn-note', ' ' + ((r && r.error) || 'It could not be removed.'))); return; }
        announce(it.name + ' removed.'); refill();
        // The conversation says it was removed (page/new_planner.js reads it again).
        if (typeof npRefresh === 'function' && npRefresh) npRefresh(); };
      li.append(' ', rm);
    }
    ul.append(li);
  }
  dd.append(ul); return [dt, dd];
}

// The plan's quiet line for a licence answer remembered for the project (form f's
// licence_remembered row r): "Non-commercial use of What-If Oracle confirmed for my-thesis."
// (or "Use of Rowan allowed for my-thesis."), with Forget (POST /api/agents/c/<id>/licence-forget),
// after which the card is read again (refill): Start then waits for Haskap to ask again. No
// Forget on a picture of the card. Returns the element.
function hostPlanLicenceLine(cid, r, refill, picture){
  const p = el('p', 'dim plan-setup plan-licence-kept'); p.dataset.part = 'plan-licence-remembered'; p.dataset.entry = r.entry;
  p.append(r.answer === 'non-commercial'
    ? 'Non-commercial use of ' + r.name + ' confirmed for ' + r.project + '.'
    : 'Use of ' + r.name + ' allowed for ' + r.project + '.');
  if (!picture) {
    const fg = el('button', 'link small', 'Forget'); fg.type = 'button'; fg.dataset.part = 'plan-licence-forget';
    fg.setAttribute('aria-label', 'Forget the licence answer for ' + r.name + ' in ' + r.project);
    fg.title = 'Haskap asks again before a plan in ' + r.project + ' uses ' + r.name + '.';
    fg.onclick = async () => { fg.disabled = true;
      const x = await post('/api/agents/c/' + encodeURIComponent(cid) + '/licence-forget', {entry: r.entry}).catch(e => reachError(e));
      if (!x || x.error) { fg.disabled = false; p.append(el('span', 'warn-note', ' ' + ((x && x.error) || 'It could not be forgotten.'))); return; }
      announce('Forgotten. Haskap asks again about ' + r.name + ' in ' + r.project + '.'); refill();
      if (typeof npRefresh === 'function' && npRefresh) npRefresh(); };
    p.append(' ', fg);
  }
  return p;
}

// Draws card node of conversation v again from its start form (an entry it uses is installed now,
// so what stops it from starting is read again).
function hostPlanRefill(v, node, {say, scope = '', picture = false}){
  if (!node.isConnected) return;
  const head = node.querySelector('.plan-hd'), from = node.querySelector(':scope > .plan-from');
  node.textContent = ''; if (head) node.append(head); if (from) node.append(from);
  const loading = uiWorkingLine('div', 'Reading the plan…', 'plan-loading'); loading.setAttribute('role', 'status');
  node.append(loading);
  node.filled = hostPlanFill(v, node, loading, {say, scope, picture}).catch(e => { loading.remove(); node.append(el('div', 'problem', 'Could not show the plan: ' + String(e.message || e))); });
}

// One run started from the plan, compact: "Started <run>: <workflow> (version N) · on <model> ·
// spending limit $X · Open the run". Returns the element.
function hostPlanStarted(r){
  const box = el('div', 'plan-started'); box.dataset.part = 'plan-started'; box.dataset.run = r.run_id;
  const what = el('span');
  what.append(el('b', null, 'Started ' + r.run_id + ':'), ' ' + (r.workflow || 'the plan') + ' (version ' + (r.task_version || 1) + ')');
  const res = [r.connection ? 'on ' + r.connection + (r.second_connection ? ' and ' + r.second_connection : '') : 'calls no model',
    r.where && r.where !== 'This PC' ? 'on ' + r.where : '', r.max_usd != null ? 'spending limit ' + money(r.max_usd) : ''].filter(Boolean);
  // Its Workflow beside the chat, in this conversation (page/conversation_run.js).
  const go = el('a', null, 'Open the run'); go.href = '#entryrun/' + r.run_id; go.dataset.part = 'plan-started-open';
  go.onclick = e => { e.preventDefault();
    if (typeof crOpenPanel === 'function' && typeof view !== 'undefined' && view.kind === 'planner') crOpenPanel(view.id, 'workflow', r.run_id);
    else open('entryrun', r.run_id); };
  box.append(what, el('span', 'dim', res.join(' · ')), go);
  return box;
}

// ---- Saved workflows on the card (harness.haskap_agents.workflow_recipes) ----

// The line under the card's title when the plan came from a saved workflow of the person's
// (v.from_workflow: {id, name, inputs}): "From your workflow <name>", the name a link that opens it
// on the Workflows tab (page/myagents.js awOpenWorkflow). Once that workflow is deleted
// (fw.deleted; fw.in_trash while it waits in Trash) the name is plain text and the line says so:
// the plan keeps its own copy. Returns the element, or null.
function hostPlanFromWorkflow(v){
  const fw = v && v.from_workflow;
  if (!fw || !fw.name) return null;
  const p = el('p', 'dim plan-from'); p.dataset.part = 'plan-from-workflow';
  if (fw.deleted) {
    p.dataset.deleted = fw.in_trash ? 'trash' : 'gone';
    p.append('From your workflow ', el('span', 'plan-from-name', fw.name), '. '
      + (fw.in_trash ? 'That workflow was deleted and is in Trash. ' : 'That workflow was deleted. ')
      + 'This plan keeps its own copy.');
    return p;
  }
  const a = el('a', null, fw.name); a.href = '#agent-profiles'; a.dataset.part = 'plan-from-workflow-open';
  a.onclick = e => { e.preventDefault(); if (typeof awOpenWorkflow === 'function') awOpenWorkflow(fw.id); else open('profiles'); };
  p.append('From your workflow ', a);
  return p;
}

// "✓ Saved · Open in Workflows" for saved workflow s ({id, name}): the link opens it on the
// Workflows tab of Agents and workflows (page/myagents.js awOpenWorkflow). Returns the element.
function wfSavedLine(s){
  const line = el('span', 'wf-saved'); line.dataset.part = 'workflow-saved'; line.setAttribute('role', 'status');
  const go = el('a', null, 'Open in Workflows'); go.href = '#agent-profiles'; go.dataset.part = 'workflow-saved-open';
  go.setAttribute('aria-label', 'Open ' + (s.name || 'the workflow') + ' in Workflows');
  go.onclick = e => { e.preventDefault(); if (typeof awOpenWorkflow === 'function') awOpenWorkflow(s.id); else open('profiles'); };
  line.append(el('span', 'wf-saved-mark', '✓'), ' Saved · ', go);
  return line;
}

// Save as workflow, a secondary button beside Start run: keeps the workflow the card shows (its
// steps in order, or the workflow chosen above) as a workflow of the person's, on the Workflows
// tab, asking each time for what the plan's answers were about (POST /api/agents/c/<id>/
// save-plan-workflow with the version read; no model is called). Once saved, "✓ Saved · Open in
// Workflows". Nothing runs from it. Returns the element.
function hostPlanSaveWorkflow(v, f, ch){
  const box = el('span', 'plan-save-wf'); box.dataset.part = 'plan-save-workflow';
  if (f.saved_as) { box.append(wfSavedLine(f.saved_as)); return box; }
  const b = el('button', null, 'Save as workflow'); b.type = 'button'; b.dataset.part = 'plan-save-workflow-button';
  b.title = 'Keep this workflow on the Workflows tab of Agents and workflows, to use again on another task.';
  const said = el('span', 'warn-note'); said.setAttribute('role', 'status');
  b.onclick = async () => {
    b.disabled = true; said.textContent = '';
    const r = await post('/api/agents/c/' + encodeURIComponent(v.id) + '/save-plan-workflow',
      {task_version: f.task_version, workflow: ch.workflow || 'plan'}).catch(e => reachError(e));
    if (!r || !r.ok || !r.saved) { b.disabled = false; said.textContent = (r && r.error) || 'Not saved.'; return; }
    box.textContent = ''; box.append(wfSavedLine(r.saved));
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  box.append(b, said);
  return box;
}
