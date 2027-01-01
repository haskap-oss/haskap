// harness/ui/page/plan.js
// Purpose: The Proposed plan card. In a conversation with Haskap (#planner/<id>, the plan flow:
//   harness.haskap_agents, harness.ui.plan_runs), the plan Haskap proposed, made of catalog
//   entries, as one document: Goal, the items it is given from the person's Library (which steps take
//   each; Remove), the Workflow as the person looks at workflows (page/workflow_view.js): its graph
//   (page/graph.js, harness.ui.plan_graph; Download workflow in its toolbar) with a line under it for
//   each step with something to do or to know first, or its steps in words, each entry with its credit; one line of
//   how it runs (model and connection, where, what it works on, the limit: from Haskap's
//   questions), the modifiers for this run, and Start run (on the LangGraph host; the run lives
//   in the same conversation: page/conversation_run.js); then the runs started from it. A step whose entry is not installed offers its
//   install (the Catalog's: page/catalog.js entryInstall*) with its progress ("Installing
//   Godogen… 40%"), and Start run waits until it is installed. Each version of the plan is a card
//   of its own in the chat, where it was proposed, folded and opened from its header (hostPlanChat):
//   the newest open, an earlier one collapsed, read only. Nothing here starts or answers a loop run any
//   more (the removal of the old system: S3, and the run page with S4). Beside Start run, Save as
//   workflow keeps the card's workflow on the Workflows tab (hostPlanSaveWorkflow); a plan made from a
//   saved workflow says "From your workflow <name>" under its title (hostPlanFromWorkflow). The
//   workflow's graph (hostWorkflowGraphInto) is also Haskap's proposed workflow piece's and the Workspace
//   panel's Plan tab's (page/workspace_panel.js).
// Used by: the page, as one of its parts (harness.ui.server.page_script); page/new_planner.js
//   (renderAgentConversation's draw: hostPlanChat); index.html (render: hostPlanLeave); page/voice_call.js (the call's stage, and the
//   pictures of the card on its slides: hostPlanCard with a scope of its own).
//
// The conversation's card: everything it says comes from GET
// /api/agents/c/<id>/plan (harness.ui.plan_runs.plan_form; an earlier version's from
// /plan?version=N, read once it is opened); Start posts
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
  margin-block:4px 14px;margin-inline:42px 0;display:flex;flex-direction:column;gap:10px;min-width:0}
.plan-card .plan-hd{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:2px 12px}
.plan-card .plan-hd h2{margin:0;font-size:15px;font-weight:600}
.plan-card .plan-hd .ctx-used{margin-top:0}
/* Its fold: the whole header is the button, as tall as a finger (44px) without taking more room. */
.plan-card .plan-hd h2:has(.plan-fold){flex:1;min-width:0}
.plan-card .plan-fold{font:inherit;color:inherit;display:flex;align-items:center;justify-content:flex-start;gap:10px;width:calc(100% + 32px);min-height:44px;
  margin:-11px -16px;padding:10px 16px;border:0;border-radius:var(--r-card);background:none;box-shadow:none;text-align:start;cursor:pointer}
.plan-card .plan-fold:hover{background:var(--accent-soft)}
.plan-card .plan-fold-name{flex:none}
.plan-card .plan-fold-line{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.plan-card .plan-fold[aria-expanded=true] .plan-fold-line{display:none}
.plan-card .plan-fold-v{flex:none;margin-inline-start:auto}
.plan-card .plan-fold-line,.plan-card .plan-fold-v{font-size:13px;font-weight:400;color:var(--dim)}
.plan-card[data-collapsed] > :not(.plan-hd){display:none}
.plan-card[data-folding]{overflow:clip}.plan-card[data-folding] > *{flex:none}
.plan-options{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;display:grid;gap:8px;min-width:0}
.plan-option{display:grid;grid-template-columns:auto 1fr;gap:3px 8px;align-items:baseline;padding:6px;border-radius:var(--r-ctl)}
.plan-option:has(input:checked){background:var(--accent-soft)}.plan-option.unavailable{opacity:.6}
.plan-option .dim,.plan-option .warn-note{grid-column:2;font-size:12.5px}
.plan-card .plan-facts{display:grid;grid-template-columns:max-content 1fr;gap:8px 16px;margin:0;font-size:14px}
.plan-card .plan-facts dt{color:var(--dim)}
.plan-card .plan-facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
ol.plan-steps{margin:0;padding-inline-start:20px;display:flex;flex-direction:column;gap:6px;font-size:14px}ol.plan-steps:has(> .wf-group):not(:has(> li:not(.wf-group))){padding-inline-start:0}
ol.plan-steps > li{min-width:0;overflow-wrap:anywhere}
.plan-expected{display:inline-block;padding:0 7px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));color:var(--dim);font-size:11.5px;line-height:18px;vertical-align:1px}
.plan-checks{color:var(--dim);font-size:13px;margin:6px 0 0}.plan-checks[hidden]{display:none}
.plan-card ul.plan-library{margin:0;padding-inline-start:18px;display:grid;gap:4px;font-size:13.5px}
.plan-card .plan-res{display:flex;flex-direction:column;gap:2px}
.plan-card .plan-res .request-limit{margin:0}
.plan-card .plan-shown:empty{display:none}
.plan-card .plan-shown p{margin:0;font-size:14px}
.plan-card .plan-shown .sec{margin:0;padding:0;border:0}
.plan-card .plan-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.plan-card .plan-acts .plan-details-link{margin-inline-start:auto;font-size:13.5px}
.plan-card .plan-answering{flex:1 1 0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--st-warning)}
.plan-card .plan-loading{color:var(--dim);font-size:13.5px}
.plan-started{margin-block:4px 14px;margin-inline:42px 0;padding:10px 14px;border:1px solid var(--line);border-radius:var(--r-card);
  font-size:14px;display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline;min-width:0}
.plan-started b{font-weight:600}
.plan-started .dim{overflow-wrap:anywhere}
@media (max-width:640px){
  .plan-card{margin-inline-start:0;padding:12px}
  .plan-card .plan-fold{width:calc(100% + 24px);margin:-11px -12px;padding:10px 12px;gap:8px}
  .plan-card .plan-facts{grid-template-columns:1fr;gap:2px}
  .plan-card .plan-facts dd{margin-bottom:8px}
  .plan-card .plan-acts .plan-details-link{margin-inline-start:0}
  .plan-card .plan-acts{position:relative} .plan-card .plan-answering{position:absolute;top:calc(100% + 3px);inset-inline:0;font-size:12px;line-height:17px}
  .plan-started{margin-inline-start:0}
}
.plan-card .plan-place{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;margin:2px 0;max-width:100%}
.plan-card .plan-place select{width:auto;min-width:0;max-width:min(100%,18rem);min-height:0;height:28px;padding:2px 8px;font-size:12.5px;border-radius:min(8px,var(--r-cap))}
@media (pointer:coarse){.plan-card .plan-place select{height:40px}}
.plan-credit{color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.plan-card .plan-choice{display:grid;gap:6px;margin-top:6px}.plan-card .plan-choice label{display:flex;gap:8px;align-items:baseline}
.plan-card .plan-choice small{display:block;color:var(--dim)}
.plan-card .plan-field{display:grid;gap:3px;margin-top:6px}.plan-card .plan-field input[type=number]{max-width:10em}
.plan-card .plan-runs{display:grid;gap:6px}
.plan-graph{max-height:min(680px,78vh);min-width:0;display:flex;flex-direction:column}.plan-graph:has(> .g-slim){max-height:1200px}.plan-card .plan-graph{margin:6px 0}
.plan-wf-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 12px;margin:4px 0 6px}
.plan-wf-title{margin:0;font-size:14px;font-weight:600}
/* Under the graph, a line for each step with something to do or to know before starting. */
.plan-needs{list-style:none;margin:8px 0 0;padding:0;display:grid;grid-template-columns:fit-content(45%) minmax(0,1fr);gap:6px 12px}.plan-needs[hidden]{display:none}
.plan-need{grid-column:1/-1;display:grid;grid-template-columns:subgrid;align-items:center;row-gap:2px;min-width:0;font-size:13px}.plan-need > :not(b){grid-column:2}.plan-need > b{font-weight:600;overflow-wrap:anywhere}.plan-need > *{min-width:0}
.plan-card .plan-need .plan-install,.plan-card .plan-need .plan-place{margin:0}
@media (max-width:640px){.plan-needs{grid-template-columns:minmax(0,1fr)}.plan-need > :not(b){grid-column:1}}
.plan-card .plan-setup{margin:0;font-size:13.5px}
.plan-card .plan-spread{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;font-size:13.5px}
.plan-card .plan-spread-name{display:inline-flex;align-items:center}
.plan-spread-mark{display:inline-flex;flex:none;width:14px;height:14px;margin-inline-end:6px}
.plan-spread-mark svg{display:block;width:100%;height:100%;overflow:visible}
.plan-spread-mark path{fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
[data-part=plan-step-spread] .plan-spread-mark{display:inline-block;line-height:0;width:11px;height:11px;margin-inline-end:4px;vertical-align:-1px}
[data-part=plan-step-spread] .plan-spread-mark svg{display:inline;vertical-align:baseline}
.plan-card .plan-spread-said{margin:0;font-size:12.5px}
.plan-card .plan-tags{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.plan-card .plan-tags-label{color:var(--dim);font-size:12.5px;margin-inline-end:2px}
.plan-card .plan-tag{border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:2px 10px;font-size:12.5px;background:var(--panel)}
.plan-card .plan-install{display:grid;gap:5px;margin-top:4px;max-width:440px}
.plan-card .plan-crew-wait{display:grid;gap:5px;margin-top:4px;max-width:560px}
.plan-card .plan-crew-wait .warn-note{margin:0}
.plan-card .plan-crew-wait-acts{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px}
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
// The workflow graph drawn on each card (page/graph.js), by conversation, copy (scope) and version of
// the plan (hostPlanGraphOff's place): its key, unmounted when the card is drawn again or collapsed.
const hostPlanGraphs = new Map();
// Where the graph of a card is kept in hostPlanGraphs.
const hostPlanGraphAt = (cid, scope, version) => cid + '|' + scope + '|' + version;
// Takes the graph kept at place off the page and forgets it.
function hostPlanGraphOff(place){
  const key = hostPlanGraphs.get(place);
  if (!key) return;
  hostPlanGraphs.delete(place);
  if (window.HaskapGraph) window.HaskapGraph.unmount(key);
}

// Returns the Proposed plan card of conversation v (a view of GET /api/agents/c/<id>, with a
// task), filled from its start form when that is read. adjust() opens the conversation's box for
// what to change; say(text) sends text to Haskap (an alternative chosen). The card is a
// section#plan-card (data-flow=host), folded and opened from its header. Drawn elsewhere too (the
// voice call's stage), a scope names that copy, so its graph is its own and the chat's card keeps its
// graph (and it is not folded); picture: the card is drawn for a picture of it (a slide's), with no
// graph. node.filled settles once it is filled. fold (the chat's cards: hostPlanChat): {open, earlier}:
// whether it starts open (one collapsed is read once it is opened), and whether it is an earlier
// version of the plan (read only, filled from GET .../plan?version=N).
function hostPlanCard(v, {say, scope = '', picture = false, fold = null}){
  const cid = v.id, t = v.task || {}, version = t.version || 0, folds = !scope && !picture;
  const earlier = !!(fold && fold.earlier), open = !fold || fold.open !== false;
  const node = el('section', 'plan-card'); node.id = earlier ? 'plan-card-v' + version : 'plan-card'; node.dataset.part = 'plan-card'; node.dataset.flow = 'host';
  node.dataset.version = String(version);
  const head = el('div', 'plan-hd'), h = el('h2'); h.id = earlier ? 'plan-heading-v' + version : 'plan-heading';
  node.setAttribute('aria-labelledby', h.id);
  // (The card's place in the chat: its version, its copy, whether it is open, what it was filled with.)
  const p = node.plan = {cid, version, scope, picture, say, v, earlier, open, chat: !!fold, seq: 0};
  if (folds) {
    const b = el('button', 'plan-fold'); b.type = 'button'; b.dataset.part = 'plan-fold'; b.setAttribute('aria-expanded', String(open));
    p.line = el('span', 'plan-fold-line'); p.line.dataset.part = 'plan-fold-line';
    b.append(uiChevron(), el('span', 'plan-fold-name', T('Proposed plan')), ' ', p.line, ' ', el('span', 'plan-fold-v', T('Version {n}', {n: version || 1})));
    b.onclick = () => { hostPlanFold(node, !p.open); hostPlanChose(node); };
    p.button = b; h.append(b); head.append(h); hostPlanLine(node);
    if (!open) node.dataset.collapsed = 'true';
  } else { h.textContent = T('Proposed plan'); head.append(h, el('span', 'dim', T('Version {n}', {n: version || 1}))); }
  node.append(head);
  if (!earlier) { const from = hostPlanFromWorkflow(v); if (from) node.append(from); }
  if (open) hostPlanRead(node); else node.filled = Promise.resolve();
  return node;
}

// Reads card node's start form and fills it, saying it is being read.
function hostPlanRead(node){
  const p = node.plan;
  const loading = uiWorkingLine('div', T('Reading the plan…'), 'plan-loading'); loading.setAttribute('role', 'status');
  node.append(loading);
  p.read = true;
  node.filled = hostPlanFill(p.v, node, loading, p).catch(e => { loading.remove(); node.append(el('div', 'problem', T('Could not show the plan: {error}', {error: String(e.message || e)}))); });
}

// ---- The plan's versions in the chat, each a card where it was proposed ----

// How a card folds, opens and comes in: a duration in milliseconds and an easing; nothing moves
// for a person who asked for less motion.
const PLAN_FOLD_MS = 360, PLAN_FOLD_EASE = 'cubic-bezier(.3,.7,.2,1)', PLAN_IN_EASE = 'cubic-bezier(.2,.7,.2,1)';
const hostPlanStill = () => !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
// The chat's cards on the page: cid -> Map(version -> its node), the same nodes across the
// conversation's redraws. And which the person folded or opened on this page: cid ->
// Map(version -> {open, newest: whether it was the plan's newest version then}).
const hostPlanNodes = new Map(), hostPlanFolds = new Map();

// What card node's header says while it is collapsed: the plan's title and how many steps it has.
function hostPlanLine(node){
  const p = node.plan; if (!p || !p.line) return;
  const steps = p.steps != null ? p.steps : (p.v.plan || []).length, title = p.title || (p.v.task || {}).title || '';
  p.line.textContent = [title, plural(steps, T('{n} step', {n: steps}), T('{n} steps', {n: steps}))].filter(Boolean).join(' · ');
}

// Keeps what the person chose for card node (folded or open) for this page's redraws.
function hostPlanChose(node){
  const p = node.plan;
  if (!hostPlanFolds.has(p.cid)) hostPlanFolds.set(p.cid, new Map());
  hostPlanFolds.get(p.cid).set(p.version, {open: p.open, newest: !p.earlier || !!p.stood});
}

// Whether version version of conversation cid's plan is open: as the person left it, else the newest
// is open and the earlier ones are collapsed. (A choice made while it was the newest is over once a
// newer one came.)
function hostPlanOpen(cid, version, newest){
  const c = (hostPlanFolds.get(cid) || new Map()).get(version);
  return c && c.newest === newest ? c.open : newest;
}

// Opens card node or collapses it, its height following (unless quiet). A collapsed card keeps what it
// was filled with, but no graph: that is drawn again, fitted, when it opens.
function hostPlanFold(node, open, {quiet = false} = {}){
  const p = node.plan;
  if (!p || !p.button || p.open === open) return;
  p.open = open;
  p.button.setAttribute('aria-expanded', String(open));
  // (Opened again while it collapses, just replaced: read anew, read only.)
  if (open && p.over) hostPlanShut(node);
  const set = () => { if (open) delete node.dataset.collapsed; else node.dataset.collapsed = 'true'; };
  hostPlanGrow(node, () => {
    set();
    if (open && !p.read) { p.opened = !quiet; hostPlanRead(node); }
    else if (open && p.drawFlow && !hostPlanGraphs.has(hostPlanGraphAt(p.cid, p.scope, p.version))) p.drawFlow();
  }, {quiet, end: () => { set(); if (!open) hostPlanShut(node); }});
}

// Card node is collapsed now: its graph goes; an earlier version's card that was filled as the
// newest is emptied, to be read again, read only, when it opens.
function hostPlanShut(node){
  const p = node.plan;
  hostPlanGraphOff(hostPlanGraphAt(p.cid, p.scope, p.version));
  if (p.over) { p.over = false; p.read = false; p.drawFlow = null; p.seq++; hostPlanClear(node); }
}

// Empties card node down to its header.
function hostPlanClear(node){
  for (const k of [...node.children]) if (!k.classList.contains('plan-hd')) k.remove();
}

// Makes change to card node and lets its height follow from what it was to what it is now; end is
// called once it stands. While it collapses, what it holds stays until then.
function hostPlanGrow(node, change, {quiet = false, end = null} = {}){
  const p = node.plan;
  const was = node.isConnected ? node.getBoundingClientRect().height : 0;
  if (p.moving) { const m = p.moving; p.moving = null; m.onfinish = null; m.cancel(); delete node.dataset.folding; }
  change();
  if (quiet || !was || !node.animate || hostPlanStill()) { if (end) end(); return; }
  const now = node.getBoundingClientRect().height;
  if (Math.abs(now - was) < 1) { if (end) end(); return; }
  if (end) delete node.dataset.collapsed;
  node.dataset.folding = 'true';
  const a = p.moving = node.animate([{height: was + 'px'}, {height: now + 'px'}], {duration: PLAN_FOLD_MS, easing: PLAN_FOLD_EASE});
  a.onfinish = () => { if (p.moving !== a) return; p.moving = null; delete node.dataset.folding; if (end) end(); };
}

// Card node's version was replaced by a newer one: read only from now on (nothing in it can be
// pressed while it collapses), under its own ids, and collapsed in place.
function hostPlanReplaced(node, quiet){
  const p = node.plan;
  // (One that stood in while the newer was written, on a page opened meanwhile, is read only already.)
  if (p.stood) { p.stood = false; if (p.open) hostPlanFold(node, false, {quiet}); return; }
  p.earlier = true; p.over = true; p.seq++;
  node.id = 'plan-card-v' + p.version;
  const h = node.querySelector('.plan-hd h2'); if (h) { h.id = 'plan-heading-v' + p.version; node.setAttribute('aria-labelledby', h.id); }
  for (const e of node.querySelectorAll('[id^=plan-]')) if (e !== h) e.removeAttribute('id');
  for (const k of node.children) if (!k.classList.contains('plan-hd')) k.inert = true;
  if (p.open) hostPlanFold(node, false, {quiet}); else hostPlanShut(node);
}

// The first version of conversation v's plan that is not shown yet, or 0: one is shown when the turn of
// Haskap's that proposed it is over (finished, stopped or failed) and its reply is in the chat, never
// while Haskap still works on it. Several proposed in one turn come together.
function hostPlanWaits(v){
  const t = ((v.activity || {}).turns || []).filter(x => x.who === 'haskap').pop();
  const works = t && (t.state === 'working' || (v.speaking && !(v.messages || []).some(m => m.turn === t.id)));
  if (!works) return 0;
  const all = [...(v.plan_versions || []), {version: (v.task || {}).version || 0, at: v.plan_at}];
  const came = all.filter(x => x.version && Number(x.at || 0) >= Number(t.t0 || 0)).map(x => x.version);
  return came.length ? Math.min(...came) : 0;
}

// The versions of conversation v's plan that are shown (hostPlanWaits), oldest first: [{version, at,
// title, steps, changes}].
function hostPlanRows(v){
  const now = (v.task || {}).version || 0, wait = hostPlanWaits(v);
  return [...(v.plan_versions || []).filter(x => x.version !== now).sort((a, b) => a.version - b.version),
    {version: now, at: v.plan_at, title: (v.task || {}).title || '', steps: (v.plan || []).length, changes: v.plan_changes}]
    .filter(x => x.version && (!wait || x.version < wait));
}

// The cards of conversation v's plan, oldest version first, for the chat: [{node, version, at (when
// it was proposed, or null when that is not known), newest, fresh: it came now, replaced: a newer one
// came now (hostPlanReplaced, once the conversation is drawn)}]. While Haskap works on a newer version
// (hostPlanWaits), the one before it stands as it was, open, only not to be started. Each version's node is the same one
// at every redraw (an open one brought up to date in place, so neither what the
// person folded nor how far they read is undone). live: the conversation was on the page already,
// so a version it did not have came just now: it eases in and the one before collapses in place.
function hostPlanChat(v, {say, live = false}){
  const cid = v.id, rows = hostPlanRows(v), last = (rows[rows.length - 1] || {}).version || 0, stands = last !== ((v.task || {}).version || 0);
  if (!hostPlanNodes.has(cid)) hostPlanNodes.set(cid, new Map());
  const nodes = hostPlanNodes.get(cid);
  for (const [n, node] of [...nodes]) if (!rows.some(r => r.version === n)) { hostPlanGone(node); node.remove(); nodes.delete(n); }
  return rows.map(r => {
    const newest = r.version === last, stand = newest && stands;
    const mine = newest && !stand ? v : {...v, task: {version: r.version, title: r.title}, plan: [], alternatives: [], from_workflow: null};
    let node = nodes.get(r.version), fresh = false;
    if (!node) {
      fresh = live && newest;
      node = hostPlanCard(mine, {say, fold: {open: hostPlanOpen(cid, r.version, newest), earlier: !newest || stand}});
      node.plan.fresh = fresh; node.plan.stood = stand;
      nodes.set(r.version, node);
    } else if (stand && !node.plan.earlier) {
      const go = node.querySelector('#plan-start');
      if (go) { go.disabled = true; go.title = T('Haskap is writing a new version of this plan'); }
    } else {
      const p = node.plan;
      p.v = mine; p.say = say;
      if (newest || p.earlier) hostPlanAgain(node);
    }
    Object.assign(node.plan, {title: r.title, steps: r.steps}); hostPlanLine(node);
    return {node, version: r.version, at: typeof r.at === 'number' ? r.at : null, newest, fresh, replaced: !newest && (!node.plan.earlier || !!node.plan.stood)};
  });
}

// Brings card node up to date where it is, when it was filled: read again, and drawn again only when
// what it says changed (an earlier version's: only when a run started from it is new).
function hostPlanAgain(node){
  const p = node.plan;
  if (!p.read || p.over) return;
  if (p.earlier) {
    const runs = (p.v.runs || []).filter(r => r && r.task_version === p.version).length;
    if (p.runs === runs) return;
    if (!p.open) { p.read = false; p.drawFlow = null; hostPlanClear(node); return; }
  }
  node.filled = hostPlanFill(p.v, node, null, p).catch(() => { /* what it shows stays */ });
}

// Stops the browser's own scroll anchoring in chat until the function returned is called (once each;
// it comes back when none is left): it prefers the focused control, which a redraw moves about.
let hostPlanNoAnchors = 0;
function hostPlanNoAnchor(chat){
  let held = true;
  hostPlanNoAnchors++; chat.style.overflowAnchor = 'none';
  return () => { if (held) { held = false; if (!--hostPlanNoAnchors) chat.style.overflowAnchor = ''; } };
}

// Before card node changes: what the person reads below it stays where it is on the screen when the
// card is above the view, or little of it is left there. Returns what to call once it changed.
function hostPlanHeld(node){
  const chat = document.getElementById('chat'), next = node.nextElementSibling;
  if (!chat || !next || !chat.contains(node) || hostPlanFollowing) return () => {};
  const top = chat.getBoundingClientRect().top, was = next.getBoundingClientRect().top, r = node.getBoundingClientRect();
  if (r.top >= top || r.bottom - top > chat.clientHeight * .4) return () => {};
  const free = hostPlanNoAnchor(chat);
  return () => {
    if (next.isConnected) chat.scrollTop += next.getBoundingClientRect().top - was;
    requestAnimationFrame(free);
  };
}

// Before card node, filled already, is drawn again in place: what was opened in it (an account's
// setup) stays open, the page does not jump while it is drawn, and pressed, the control
// whose press changed the card, stays where it is on the screen with the focus. Returns what to call
// once it is drawn.
function hostPlanKept(node, pressed){
  const nameOf = d => d.className + '|' + ((d.querySelector('summary') || {}).textContent || '');
  const opened = new Set([...node.querySelectorAll('details')].filter(d => d.open).map(nameOf));
  const chat = document.getElementById('chat'), scrolls = chat && chat.contains(node);
  const alike = c => [...node.querySelectorAll('[data-part="' + c.dataset.part + '"]')];
  const at = pressed && node.contains(pressed) ? alike(pressed).indexOf(pressed) : -1;
  const top = scrolls ? chat.scrollTop : 0, was = at >= 0 ? pressed.getBoundingClientRect().top : 0;
  // (A box that is being written in is written in again, where it was.)
  const on = document.activeElement, typed = on && on.matches('textarea') && on.dataset.part && node.contains(on)
    ? {i: alike(on).indexOf(on), from: on.selectionStart, to: on.selectionEnd} : null;
  node.style.minHeight = node.offsetHeight + 'px';
  return () => {
    for (const d of node.querySelectorAll('details')) if (opened.has(nameOf(d))) d.open = true;
    node.style.minHeight = '';
    if (scrolls && chat.scrollTop !== top) chat.scrollTop = top;
    const write = typed && alike(on)[typed.i];
    if (write) { write.focus({preventScroll: true}); write.setSelectionRange(typed.from, typed.to); }
    const now = at >= 0 ? alike(pressed)[at] : null;
    if (!now) return;
    if (scrolls && !hostPlanFollowing) chat.scrollTop += now.getBoundingClientRect().top - was;
    const ae = document.activeElement;
    if (!ae || ae === document.body) now.focus({preventScroll: true});
  };
}

// Card node leaves the page: its graph goes, and an answer still being read is not drawn.
function hostPlanGone(node){
  const p = node.plan;
  p.seq++;
  hostPlanGraphOff(hostPlanGraphAt(p.cid, p.scope, p.version));
}

// The conversation's page was left (index.html render): the chat's cards and their graphs go.
function hostPlanLeave(){
  for (const nodes of hostPlanNodes.values()) for (const node of nodes.values()) hostPlanGone(node);
  hostPlanNodes.clear();
}

// Moves card node into box (before before), keeping the focus, its animations and what it holds
// where the browser can (moveBefore), and the focus where it cannot.
function hostPlanMove(box, node, before = null){
  const ae = document.activeElement, kept = ae && ae !== document.body && node.contains(ae) ? ae : null;
  try {
    if (!box.moveBefore || !box.isConnected || !node.isConnected) throw new Error('not here');
    box.moveBefore(node, before);
  } catch (e) { box.insertBefore(node, before); }
  if (kept && node.isConnected && document.activeElement !== kept) kept.focus({preventScroll: true});
}

// Holds conversation cid's cards aside while its messages are drawn again (hostPlanPlace puts them
// back). Returns the holder, or null when there are none.
function hostPlanAside(cid, page){
  const nodes = [...(hostPlanNodes.get(cid) || new Map()).values()].filter(n => page.contains(n));
  if (!nodes.length) return null;
  const box = el('div', 'plan-aside'); page.append(box);
  for (const n of nodes) hostPlanMove(box, n);
  return box;
}

// Puts the cards rows (hostPlanChat) among the messages msgs of view v, each where its version was
// proposed: after the reply of Haskap's that proposed it, before what the person said next; one a
// run was started from, where it was started, above the run's divider. Returns the row that has no
// known time (the newest of a conversation from before they were kept): the caller puts it last.
function hostPlanPlace(v, rows, msgs){
  let last = null;
  for (const r of rows) {
    const started = (v.runs || []).filter(x => x && x.run_id && x.task_version === r.version);
    const kids = [...msgs.children];
    r.started = started.length > 0;
    if (started.length) {
      const at = Number(started[0].at || 0) - 0.01;
      r.node.dataset.at = String(at);
      hostPlanMove(msgs, r.node, kids.find(k => Number(k.dataset.at) > at) || null);
      continue;
    }
    if (r.at == null && r.newest) { delete r.node.dataset.at; last = r; continue; }
    let spot = null, prev = null;
    if (r.at != null) for (const k of kids) {
      if (!k.dataset.at || k.classList.contains('plan-card') || !(Number(k.dataset.at) >= r.at)) continue;
      if (k.dataset.who === 'person') { spot = k; break; }
      if (k.dataset.who === 'planner' && k.dataset.part !== 'np-turn') { prev = k; break; }
    }
    if (prev) { spot = prev.nextElementSibling; while (spot && spot.classList.contains('plan-card')) { prev = spot; spot = spot.nextElementSibling; } }
    else prev = spot ? spot.previousElementSibling : kids[kids.length - 1] || null;
    r.node.dataset.at = String(Math.max(r.at || 0, Number((prev && prev.dataset.at) || 0)));
    hostPlanMove(msgs, r.node, spot);
  }
  return last;
}

// Where the chat was scrolled to when the person was last near its bottom: they still are while they have not
// scrolled since, however much came below it.
let hostPlanEndAt = -1;
// The message the person sent from the box, while the chat follows it and what comes of it: {id (the conversation),
// at (where the chat was scrolled to for it)}, or null once they scroll up.
let hostPlanSent = null;
// Shows the end of the chat for a message just sent in conversation id; what comes after is followed (hostPlanShowSent).
function hostPlanSend(id){
  const chat = document.getElementById('chat');
  chat.scrollTop = chat.scrollHeight; hostPlanSent = {id, at: chat.scrollTop};
}

// After a redraw: what was sent, and what comes of it, is brought into view as it comes, until the message
// itself stands at the top of the view, so a long answer is read from its start; never scrolls back up.
function hostPlanShowSent(page, chat){
  if (!hostPlanSent) return;
  if (hostPlanSent.id !== view.id || chat.scrollTop < hostPlanSent.at - 2) { hostPlanSent = null; return; }
  const msgs = page.querySelector('[data-part=np-messages]');
  const mine = msgs && [...msgs.children].filter(k => k.dataset.who === 'person').pop();
  if (!mine) return;
  const by = Math.min(chat.scrollHeight - chat.clientHeight - chat.scrollTop, mine.getBoundingClientRect().top - chat.getBoundingClientRect().top - 16);
  // (They are still at the chat's end for it, so a plan that comes next is brought into view.)
  if (by > 0) chat.scrollTop += by;
  hostPlanSent.at = hostPlanEndAt = chat.scrollTop;
}

// What the person has in view in the conversation, read before it is drawn again: {chat, at (its scroll), end (near
// its bottom), kids (its messages' places), cards (each card's)}; given to hostPlanView after.
function hostPlanSeen(page){
  const chat = document.getElementById('chat');
  if (!chat || !page.isConnected) return null;
  const top = chat.getBoundingClientRect().top, msgs = page.querySelector('[data-part=np-messages]');
  const at = k => k.getBoundingClientRect(), kept = msgs ? [...msgs.children].filter(k => k.plan || k.dataset.at || k.dataset.hold) : [];
  // (nth: which of those with the same key it is, as several can come in one second.)
  const nth = new Map(), of = k => { const key = k.plan ? null : hostPlanKey(k), n = nth.get(key) || 0; nth.set(key, n + 1); return {node: k, key, nth: n}; };
  if (chat.scrollHeight - chat.scrollTop - chat.clientHeight < 120) hostPlanEndAt = chat.scrollTop;
  return {chat, at: chat.scrollTop, end: Math.abs(chat.scrollTop - hostPlanEndAt) < 2,
    kids: kept.map(k => ({...of(k), top: at(k).top - top, bottom: at(k).bottom - top}))};
}

// What tells a message apart across redraws (a reply being written and the message it becomes are one).
const hostPlanKey = k => k.dataset.hold || [k.dataset.at, k.dataset.part, k.dataset.who].join('|');

// The message or card on the page now that was at k (hostPlanSeen) before the redraw, or null.
function hostPlanSame(page, k){
  if (k.node.isConnected) return k.node;
  const msgs = page.querySelector('[data-part=np-messages]');
  return msgs && k.key ? [...msgs.children].filter(x => !x.plan && hostPlanKey(x) === k.key)[k.nth] || null : null;
}

// After a redraw (seen: hostPlanSeen before it). A version that came now: near the bottom, it is
// brought into view; further up, what the person reads stays where it is on the screen while the
// card above it collapses (when that card itself fills the view, its header stays in view). A card
// that moved because its run started is kept where it was on the screen; and with neither, what the
// person reads stays where it is whatever others did above it, but for a message they just sent
// (hostPlanShowSent).
function hostPlanView(page, rows, seen, moved){
  if (!seen) return;
  // (A card moved with the focus in it makes the browser lay the half-drawn page out, which is shorter.)
  if (seen.chat.scrollTop !== seen.at) seen.chat.scrollTop = seen.at;
  const {chat} = seen, high = chat.clientHeight, fresh = rows.find(r => r.fresh);
  if (moved) {
    const k = seen.kids.find(x => x.node === moved.node);
    if (k && k.bottom > 0 && k.top < high) chat.scrollTop += moved.node.getBoundingClientRect().top - chat.getBoundingClientRect().top - k.top;
    return;
  }
  if (!fresh) {
    if (hostPlanFollowing) return;
    const k = seen.kids.find(x => x.bottom > 0 && x.top < high && hostPlanSame(page, x)), node = k && hostPlanSame(page, k);
    if (node) chat.scrollTop += node.getBoundingClientRect().top - chat.getBoundingClientRect().top - k.top;
    hostPlanShowSent(page, chat);
    return;
  }
  hostPlanSent = null;
  if (seen.end) {
    // With the reply that proposed it above it, as much of it as there is room for.
    const prev = fresh.node.previousElementSibling, above = prev && !prev.plan ? prev.getBoundingClientRect().height + 26 : 16;
    hostPlanFollow(chat, fresh.node, Math.min(above, high * .3), {node: fresh.node});
    return;
  }
  for (const k of seen.kids) {
    const node = k.top >= 0 && k.top < high ? hostPlanSame(page, k) : null;
    if (node) { hostPlanFollow(chat, node, k.top, {from: k.top, again: () => hostPlanSame(page, k)}); return; }
  }
  const over = seen.kids.find(x => x.node.plan && x.top < 0 && x.bottom > 0 && !x.node.plan.open);
  if (over) hostPlanFollow(chat, over.node, 16, {});
}

// Scrolls chat so that node comes to stand to pixels under its top, following it while the cards
// move (from: where it stands from the start; node of the options: the card that is being filled,
// at most 2.5 s, or until no card collapses or opens any more). Stops when the person scrolls or touches the page.
let hostPlanFollowing = null;
function hostPlanFollow(chat, node, to, {from = null, node: card = null, again = null} = {}){
  if (hostPlanFollowing) hostPlanFollowing();
  const still = hostPlanStill(), t0 = performance.now(), most = card ? 2500 : PLAN_FOLD_MS + 120;
  const place = () => node.getBoundingClientRect().top - chat.getBoundingClientRect().top;
  const start = from == null ? place() : from, free = hostPlanNoAnchor(chat);
  const marks = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  let off = false, filled = !card;
  // (Typing a message is not scrolling.)
  const stop = e => {
    if (off || e && e.type === 'keydown' && !['PageUp', 'PageDown', 'Home', 'End', 'ArrowUp', 'ArrowDown', ' ', 'Tab'].includes(e.key)
      || e && e.type === 'keydown' && /^(TEXTAREA|INPUT)$/.test((e.target || {}).tagName || '')) return;
    off = true; hostPlanFollowing = null; free(); for (const m of marks) removeEventListener(m, stop, true);
  };
  hostPlanFollowing = stop;
  for (const m of marks) addEventListener(m, stop, {capture: true, passive: true});
  if (card) Promise.resolve(card.filled).then(() => setTimeout(() => { filled = true; }, still ? 0 : PLAN_FOLD_MS + 60));
  const step = () => {
    // (A redraw meanwhile puts a new element in a message's place: that one is followed on.)
    if (!off && !node.isConnected && again) node = again() || node;
    if (off || !node.isConnected) { stop(); return; }
    const t = performance.now() - t0, x = still ? 1 : Math.min(1, t / (PLAN_FOLD_MS + 80)), e = 1 - Math.pow(1 - x, 3);
    const want = start + (to - start) * e, d = place() - want;
    if (Math.abs(d) >= .5) chat.scrollTop += d;
    // (A card that still collapses or opens is followed to its end, however late a busy page let it begin.)
    if ((t > most || (filled && t > PLAN_FOLD_MS + 120)) && !chat.querySelector('.plan-card[data-folding]')) { stop(); return; }
    requestAnimationFrame(step);
  };
  step();
}

// Card node, which came now, eases in.
function hostPlanIn(node){
  if (node.animate && !hostPlanStill()) node.animate([{opacity: 0, transform: 'translateY(10px)'}, {opacity: 1, transform: 'none'}], {duration: PLAN_FOLD_MS, easing: PLAN_IN_EASE});
}

// Opens the collapsed card that holds element e, so it can be shown (the voice call's Open in chat).
function hostPlanReveal(e){
  const node = e && e.closest && e.closest('.plan-card');
  if (node && node.plan && !node.plan.open) { hostPlanFold(node, true, {quiet: true}); hostPlanChose(node); }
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

// Draws workflow w ({workflow: the haskap-host/1 document, graph: it drawn, harness.ui.plan_graph})
// into holder, as the Proposed plan card's Workflow section draws it, and as Haskap's proposed
// workflow piece in the chat does (page/new_planner.js npWorkflowPiece): the graph (page/graph.js:
// Preview, − and +, Fit, the side panel, Export PNG, Download workflow, Full screen, Key); one that
// could not be drawn says so, with the download. key: the graph's key; steps: the plan's steps'
// entries in order; file: the downloaded file's name, before "-workflow.json"; keep: the graph is
// drawn already, and stays as the person left it; add: a line of it offers to have a step put in, which asks Haskap in
// the chat box. Returns the graph's key ('' when none is drawn).
function hostWorkflowGraphInto(holder, w, {key, steps = [], file = 'workflow', keep = false, add = false}){
  const download = {part: 'plan-workflow-download', title: T('The workflow as it would run (haskap-host/1). Run it on this computer with harness host run <the file>.'),
    // (What looks like a secret in its steps' words is taken out of the file, as of every exported workflow, and that is said.)
    run: async () => { const r = await customSend('/api/agents/download-workflow', 'POST', {workflow: w.workflow});
      if (!r || !r.file) { customNote(T('Not exported: {error}', {error: customWhy(r) || T('try again.')})); return; }
      const url = URL.createObjectURL(new Blob([JSON.stringify(r.file, null, 1)], {type: 'application/json'})), a = el('a');
      a.href = url; a.download = file + '-workflow.json'; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 30000);
      for (const x of r.left_out || []) customNote(T('Left out: {what}.', {what: x})); }};
  if (!w.graph || !window.HaskapGraph) {
    const p = el('p', 'dim', T('This workflow’s graph could not be drawn.') + ' '), dl = el('button', 'link small', T('Download workflow'));
    dl.type = 'button'; dl.dataset.part = download.part; dl.title = download.title; dl.onclick = download.run;
    p.dataset.part = 'plan-workflow-undrawn'; p.append(dl); holder.append(p); return '';
  }
  const gbox = el('div', 'plan-graph'); gbox.dataset.part = 'plan-workflow-graph';
  // Which of its cards each step is (the voice call's ink points at them): the steps' entries
  // in order, and each entry's card.
  gbox.dataset.steps = JSON.stringify(steps);
  const cards = {};
  for (const n of w.workflow.nodes || []) if (n.entry && !cards[n.entry]) cards[n.entry] = 'wf:' + n.id;
  gbox.dataset.cards = JSON.stringify(cards);
  holder.append(gbox);
  gbox.dataset.graph = key;
  // It fills its box inside the card (fill), never wider than the card, fitted (fit): Fit's
  // view once the card has its size, and again whenever that changes.
  window.HaskapGraph.mountGraph(gbox, w.graph, {key, preview: true, poll: false, fill: true, fit: true, keep, download, addStep: add ? s => crSayInChat(s.text) : null});
  return key;
}

// What a person should know of step p of the plan (v.plan) before it runs, each on one quiet line: [that its entry
// does not work on this connection and why, or that its model declined it before; how many remembered facts it
// is given], null for what there is nothing to say of.
function hostPlanStepSaid(p){
  const facts = ((p || {}).memory || []).length, bad = p && p.works_here && p.works_here !== 'yes' ? p.works_here : '';
  const line = (part, words) => { const d = words && el('div', 'plan-credit', words); if (d) d.dataset.part = part; return d || null; };
  return [line('plan-step-warned', [bad && T('Does not work on this connection here: {why}', {why: sentence(bad)}), (p || {}).refused_before].filter(Boolean).join(' ')),
    line('plan-step-said', facts ? plural(facts, T('Given {n} remembered fact.', {n: facts}), T('Given {n} remembered facts.', {n: facts})) : '')];
}

// Fills card node of conversation v from its start form (GET /api/agents/c/<id>/plan), as one
// document: the goal, the workflow as its graph or its steps in words, one line of how it runs (the model and connection, where it runs, what it works
// on, the spending limit: from Haskap's questions), the modifiers for this run, then Start run.
// Nothing here asks for those again: changes are asked for in the conversation. An earlier version's
// card is the same document, read only: nothing in it installs, connects, removes, chooses or starts.
// loading: the line that says it is being read; null for a card that is filled already, which is
// drawn again only when what it says changed. pressed: the control whose press changed it, if any.
async function hostPlanFill(v, node, loading, {say, scope = '', picture = false, pressed = null}){
  const cid = v.id, p = node.plan || null, seq = p ? ++p.seq : 0;
  const f = await api('/api/agents/c/' + encodeURIComponent(cid) + '/plan' + (p && p.earlier ? '?version=' + p.version : ''));
  // (Asked again meanwhile, or the card left the page: this answer is not drawn.)
  if (p && p.seq !== seq) return;
  // (The plan was replaced between the two reads: the conversation is read again.)
  if (p && p.chat && f && !f.error && f.task_version !== p.version) { p.read = false; if (typeof npRefresh === 'function' && npRefresh) npRefresh(); return; }
  if (p && p.chat && f && !f.error) {
    const rows = typeof entryRunRows === 'object' ? entryRunRows : {};
    const says = JSON.stringify([f, v.task, v.alternatives, v.from_workflow, (f.runs || []).map(r => (rows[r.run_id] || {}).state)]);
    p.runs = p.earlier ? (f.runs || []).length : 0;
    if (!loading && p.says === says) return;
    p.says = says;
  }
  if (!loading && (!f || f.error)) return;
  if (f && !f.error && !(p && p.earlier)) runAhead('plan ' + cid + ' ' + f.task_version);
  const draw = () => {
    const back = loading ? null : hostPlanKept(node, pressed);
    hostPlanDraw(v, f, node, loading, {say, scope, picture});
    if (back) back();
  };
  if (!p || !p.chat) { draw(); return; }
  // (Filled just after it came or was opened, its height follows.)
  const quiet = !(loading && loading.isConnected && (p.fresh || p.moving || p.opened)); p.fresh = false; p.opened = false;
  const held = hostPlanHeld(node);
  if (p.open && node.isConnected) hostPlanGrow(node, draw, {quiet}); else draw();
  held();
}

// Returns: Where step st of plan form f runs, with its route when that runs beside others: a choice of
// this computer and the machines added (places: harness.machines.beside.choices), one it does not fit on
// off, with why; chosen, the step moves (POST place) and the card is drawn again (redraw).
function hostPlanPlaces(v, f, st, places, redraw){
  const box = el('label', 'plan-place'), sel = el('select'), said = el('span', 'plan-place-said');
  sel.dataset.part = 'plan-step-place';
  sel.setAttribute('aria-label', st.route ? T('Where the route {route} runs', {route: st.route.name}) : T('Where {step} runs', {step: st.title || st.name}));
  const lacks = {offline: T('did not answer'), entry: T('this step cannot run there'), platform: T('another kind of processor'), gpu: T('not the GPU it needs'), memory: T('too little memory'), busy: T('no room now'), disk: T('too little disk')};
  for (const p of places) {
    const name = p.id === 'local' ? T('This PC') : p.name;
    const o = el('option', null, p.fits ? name : name + ' (' + p.lacks.map(k => lacks[k]).join(', ') + ')'); o.title = p.why; o.value = p.id; o.disabled = !p.fits; sel.append(o);
  }
  sel.value = st.machine || 'local';
  said.dataset.part = 'plan-step-place-said'; said.setAttribute('role', 'status');
  if (st.placed_by === 'haskap') said.textContent = T('Haskap’s choice: this PC has too little memory to run every route at once.');
  sel.onchange = async () => {
    sel.disabled = true;
    const r = await post('/api/agents/c/' + encodeURIComponent(v.id) + '/place', {version: f.task_version, step: st.n, machine: sel.value}).catch(e => reachError(e));
    if (!r.error) { redraw(sel); return; }
    sel.disabled = false; sel.value = st.machine || 'local';
    said.textContent = r.error;
  };
  box.append(T('Runs on'), ' ', sel, said);
  return box;
}

// Returns: Whether version f.task_version of the plan runs now (its runs' state: entryRunRows).
function hostPlanRunning(f){
  const rows = typeof entryRunRows === 'object' ? entryRunRows : {};
  return (f.runs || []).some(r => r.task_version === f.task_version
    && ['running', 'starting', 'waiting', 'paused', undefined].includes((rows[r.run_id] || {}).state));
}

// Returns: The Spread models switch of plan form f of conversation v (f.spread: {on, model}): off, every
// step runs on the model the person picked; on, for this plan only, its steps may take models of other
// families (POST spread), and the card is drawn again (redraw). It waits while the plan runs.
function hostPlanSpread(v, f, redraw){
  const box = el('div', 'plan-spread'), said = el('p', 'dim plan-spread-said'); box.dataset.part = 'plan-spread';
  said.setAttribute('role', 'status'); said.id = 'plan-spread-said-' + v.id;
  said.textContent = f.spread.on ? T('On for this plan: its steps, and Haskap’s reviews, may use models of other families.')
    : f.spread.model ? T('The steps run on {model}, the model you picked.', {model: f.spread.model}) : T('The steps run on the model you picked.');
  const sw = setSwitch(f.spread.on, T('Spread models'), async on => {
    const r = await post('/api/agents/c/' + encodeURIComponent(v.id) + '/spread', {version: f.task_version, on}).catch(e => reachError(e));
    if (r.error) { said.textContent = r.error; return false; }
    // (It waits, off, until the card says what it changed.)
    await redraw(sw); return true;
  });
  sw.dataset.part = 'plan-spread-switch'; sw.setAttribute('aria-describedby', said.id);
  sw.disabled = hostPlanRunning(f);
  const name = el('span', 'plan-spread-name'); name.append(awSpreadMark('plan-spread-mark'), T('Spread models'));
  box.append(name, sw, said);
  return box;
}

// Returns: seconds s of an estimate, no finer than it is known: whole minutes, and from 20 on steps of five.
function hostPlanTime(s){ const m = Math.max(1, Math.round(s / 60)); return crDur(60 * (m < 20 ? m : 5 * Math.round(m / 5))); }

// Returns: How long plan workflow w should take (its "time": harness.host.step_time.of_workflow), in a sentence; ''
// when nothing is known.
function hostPlanTotal(w){
  const t = w && w.time; if (!t || !t.seconds) return '';
  const time = hostPlanTime(t.seconds);
  if (t.unknown) return T('It should take at least {time}: how long some steps take is not known yet.', {time});
  return t.in_a_row >= t.seconds + 60 ? T('It should take about {time}, with routes running at the same time. One step after another, it would be about {row}.', {time, row: hostPlanTime(t.in_a_row)})
    : T('It should take about {time}.', {time});
}

// Step st of plan form f of conversation v as a line of the plan's text: its number, what it is and does, its
// credit, where it runs, its model and time. o: {read (to be
// read only: nothing in it installs, places or asks), picture, shown (the entries whose install a line
// offers already), why (the card's reasons to wait), refill(pressed) (reads the card again)}. Returns {li, st,
// must: what of it the person must act on or know before starting, in li now}.
function hostPlanStep(v, f, st, {read = false, picture = false, shown: installsShown = new Set(), why = null, refill = () => {}} = {}){
  const li = el('li'), needs = [], must = e => { li.append(e); needs.push(e); }; li.dataset.entry = st.entry;
  li.dataset.n = String(st.n); li.value = st.n;
  const was = st.was ? ' ' + T('(was {name})', {name: st.was}) + ' ' : ' ';
  if (st.title) li.append(el('b', null, st.title), ' ', el('span', 'dim', st.name), was, el('div', 'plan-does', st.does || st.entry_point));
  else li.append(el('b', null, st.name), was, st.does || st.entry_point);
  // A later step that hangs on what the earlier ones find (harness.haskap_agents.driving).
  if (st.expected) { const x = el('span', 'plan-expected', T('May change')); x.dataset.part = 'plan-step-expected'; x.title = T('It depends on what the earlier steps find, so Haskap may change it.'); li.append(' ', x); }
  const c = st.credit || {}, cr = el('div', 'plan-credit');
  if (c.repo) { const a = el('a', null, c.repo); a.href = c.repo; a.target = '_blank'; a.rel = 'noopener noreferrer'; cr.append(a); }
  if (st.saved_agent) {
    // One of the person's saved agents: "Your agent, version 2", run on Claude Code; one that is
    // gone says why (Start waits, in the card's blockers).
    li.dataset.savedAgent = st.saved_agent.id || '';
    const sa = el('div', 'plan-credit'); sa.dataset.part = 'plan-step-saved-agent';
    sa.append(T('Your agent, version {n} · runs on {name}', {n: st.saved_agent.version || 1, name: c.name || st.entry}));
    li.append(sa);
    if (st.saved_agent.missing) { const m = el('div', 'warn-note', st.saved_agent.missing); m.dataset.part = 'plan-step-agent-missing'; must(m); }
  } else if (c.custom) {
    // One of the person's custom entries: always said to be, with who made it.
    cr.dataset.part = 'plan-step-custom';
    cr.append([ceMadeBy(c.made_by), T('version {version}', {version: c.version}), c.licence_line || c.licence].filter(Boolean).join(' · ')); li.append(cr);
  } else {
    cr.append([typeof catalogVersion === 'function' ? catalogVersion(c) : c.version, c.licence_line || c.licence, st.agent ? T('its extracted agent {agent}', {agent: st.agent}) : T('run unmodified')].filter(Boolean).map(x => ' · ' + x).join(''));
    li.append(cr);
    // What runs what, and the vendor's program it needs.
    if (st.run_by) { const rb = el('div', 'plan-credit', st.run_by); rb.dataset.part = 'plan-step-run-by'; li.append(rb); }
  }
  // A crew's step its owner's Haskap runs (harness.crews.planning): their mark and name, or
  // "your Haskap" on theirs. It installs, connects and asks there, so nothing waits here.
  if (st.owner) {
    li.dataset.owner = st.owner.id || '';
    const ow = el('div', 'plan-credit plan-owner'); ow.dataset.part = 'plan-step-owner';
    const yours = typeof crewYou !== 'undefined' && crewYou && crewYou === st.owner.id;
    if (typeof crewFace === 'function') ow.append(crewFace({id: st.owner.id, name: st.owner.name}, true));
    ow.append(yours ? T('Runs on your Haskap') : T('Runs on {name}’s Haskap', {name: st.owner.name}));
    // An entry like it, used in place of the one their Haskap doesn't have.
    if (st.owner.instead_of) {
      const r = el('span', 'dim', '· ' + (yours ? T('in place of {entry}, which yours doesn’t have', {entry: st.owner.instead_of})
        : T('in place of {entry}, which theirs doesn’t have', {entry: st.owner.instead_of})));
      r.dataset.part = 'plan-step-instead'; ow.append(r);
    }
    must(ow);
    const wait = read ? null : (f.crew_waits || []).find(x => x.n === st.n);
    if (wait) must(hostPlanCrewWait(v, wait, refill));
    // Your step, on your copy of a crew's plan, whose entry is not installed here: its
    // install offered now (never a reason anything waits: the step waits for it when it comes).
    if (!read && !st.elsewhere && ((f.crew_mine || []).includes(st.n) || (st.owner.you && !st.installed)) && !installsShown.has(st.entry)) {
      installsShown.add(st.entry);
      must(hostPlanInstall(st, () => {}, refill));
    }
  }
  // Asked for someone whose Haskap doesn't have its entry, so it runs where it's installed
  // (harness.crews.planning): said, and on their copy, its install offered for next time
  // (nothing waits for it).
  if (st.asked_for) {
    const a = st.asked_for;
    const where = a.on_you ? T('your Haskap') : a.on ? T('{name}’s Haskap', {name: a.on}) : T('the host’s Haskap');
    const note = el('div', 'plan-credit', a.you ? T('Your Haskap doesn’t have {entry}, so it runs on {where}. Install it to take steps like this.', {entry: a.entry_name, where})
      : T('{name}’s Haskap doesn’t have {entry}, so it runs on {where}.', {name: a.name, entry: a.entry_name, where}));
    note.dataset.part = 'plan-step-asked-for'; must(note);
    if (a.you && a.missing && !read && !installsShown.has(st.entry)) {
      installsShown.add(st.entry);
      must(hostPlanInstall(st, () => {}, refill));
    }
  }
  // Where the plan places it, and what Haskap inferred it needs: said as Haskap's inference,
  // which the person changes by asking Haskap in the conversation.
  // A standing request it follows, quietly: "· you asked on Tuesday" (page/graph.js askedWords).
  const away = st.machine && st.machine !== 'local';
  const asked = window.HaskapGraph && window.HaskapGraph.askedWords ? window.HaskapGraph.askedWords(st.asked) : '';
  const places = !read && !picture && st.places && st.places.length > 1 ? st.places : null;
  if (away || st.needs_words || asked || places) {
    const pl = el('div', 'plan-credit'); pl.dataset.part = 'plan-step-machine';
    if (places) pl.append(hostPlanPlaces(v, f, st, places, refill));
    else if (away || asked) pl.append(away ? T('Runs on {machine}', {machine: st.machine_label || st.machine}) : T('Runs on this computer'));
    if (asked) { const r = el('span', 'dim', ' · ' + asked); r.dataset.part = 'plan-step-asked'; r.title = (st.asked || []).map(a => '“' + a.text + '”').join('; '); pl.append(r); }
    if (st.needs_words) pl.append((pl.childNodes.length ? ' · ' : '') + ((st.needs || {}).why
      ? T("Haskap's inference: it needs {needs} ({why}). Tell Haskap if that is wrong.", {needs: st.needs_words, why: st.needs.why})
      : T("Haskap's inference: it needs {needs}. Tell Haskap if that is wrong.", {needs: st.needs_words})));
    if (places || away) must(pl); else li.append(pl);
  }
  // Which coding agent each agent of the project's own is (its Gas City pack's).
  if (st.own_agents) { const o = el('div', 'plan-credit', st.own_agents); o.dataset.part = 'plan-step-own-agents'; must(o); }
  // The model Spread models chose for it, quietly: "· spread" (its reason on hover).
  if (st.spread && st.model_name) {
    const md = el('div', 'plan-credit'); md.dataset.part = 'plan-step-model';
    const r = el('span', 'dim', ' · '); r.append(awSpreadMark('plan-spread-mark'), T('spread')); r.dataset.part = 'plan-step-spread'; r.title = st.model_why || '';
    md.append(T('Model: {model}', {model: st.model_name}), r);
    li.append(md);
  } else if (st.model_name) {
    // The plan itself gave it a model of its own: it runs on that one, not on the run's.
    const md = el('div', 'plan-credit', T('Model: {model}', {model: st.model_name})); md.dataset.part = 'plan-step-model';
    li.append(md);
  }
  // How long it should take, and why a long one is not split into routes.
  if (st.time && st.time.seconds || st.whole) {
    const tm = el('div', 'plan-credit'); tm.dataset.part = 'plan-step-time';
    if (st.time && st.time.seconds) { const t = el('span', null, T('About {time}', {time: hostPlanTime(st.time.seconds)})); if (window.HaskapGraph && window.HaskapGraph.timeBasis) t.title = window.HaskapGraph.timeBasis(st.time); tm.append(t); }
    if (st.whole) tm.append((tm.childNodes.length ? ' · ' : '') + T('not split into routes: {why}', {why: st.whole}));
    li.append(tm);
  }
  if (!read && !st.installed && !st.owner && !installsShown.has(st.entry)) {
    installsShown.add(st.entry);
    must(hostPlanInstall(st, job => hostPlanInstallSaid(f, st, job, why), refill));
  }
  if (st.race) must(racePlanLine(st));
  const other = st.race && st.race.second;
  if (other && !read && !other.installed && !st.owner && !installsShown.has(other.entry)) {
    installsShown.add(other.entry);
    must(hostPlanInstall(other, job => hostPlanInstallSaid(f, other, job, why), refill));
  }
  const [bad, said] = hostPlanStepSaid((v.plan || []).find(s => s.n === st.n)); if (bad) must(bad); if (said) li.append(said);
  return {li, st, must: needs};
}

// The parts of the plan step st of a plan form is in, for the text (page/workflow_view.js wfOutline): the routes
// it runs beside, or the team it is on.
const hostPlanPath = st => !st.route ? [] : [{node: st.route.lead ? 'led ' + st.route.lead : JSON.stringify([st.route.name, ...(st.route.with || [])].sort()), label: st.route.name, lead: st.route.lead || ''}];

// Plan form f of conversation v in words: its steps (o: hostPlanStep's), then Haskap's checks. Returns {box, lines
// (each step's: hostPlanStep)}.
function hostPlanText(v, f, o){
  const box = el('div', 'plan-text'), ol = el('ol', 'plan-steps'), lines = []; box.dataset.part = 'plan-steps';
  // (An entry's install is offered once, on its first step.)
  o = {...o, shown: new Set()};
  wfOutline(ol, f.steps || [], hostPlanPath, st => { const x = hostPlanStep(v, f, st, o); lines.push(x); return x.li; }, st => st.title || st.name);
  box.append(ol, el('div', 'plan-checks', T('Then Haskap checks what they made, and your decision.')));
  return {box, lines};
}

// What the person must act on or know before starting (lines: hostPlanText's), out of the text and a line under the
// graph for each step it is about, named; the elements themselves, so an install under way goes on. Returns {box,
// back() (puts it all back into the text)}.
function hostPlanNeeds(lines){
  const box = el('ul', 'plan-needs'), marks = []; box.dataset.part = 'plan-needs';
  for (const {st, must} of lines) {
    if (!must.length) continue;
    const row = el('li', 'plan-need'); row.dataset.entry = st.entry; row.append(el('b', null, st.title || st.name));
    for (const e of must) { const mark = document.createComment(''); e.before(mark); marks.push([mark, e]); row.append(e); }
    box.append(row);
  }
  box.hidden = !box.childElementCount;
  return {box, back: () => { for (const [mark, e] of marks) mark.replaceWith(e); }};
}

// Draws start form f into card node of conversation v (hostPlanFill).
function hostPlanDraw(v, f, node, loading, {say, scope = '', picture = false}){
  const cid = v.id, p = node.plan || null, earlier = !!(p && p.earlier);
  if (loading) loading.remove();
  else { const keep = node.querySelector(':scope > .plan-from'); for (const k of [...node.children]) if (!k.classList.contains('plan-hd') && k !== keep) k.remove(); }
  if (!f || f.error) { node.append(el('div', 'problem', (f && f.error) || T('The plan could not be read.'))); return; }
  // (An earlier version's card is drawn from its own task, plan and alternatives.)
  if (earlier) {
    v = {...v, task: f.task, plan: f.plan, alternatives: f.alternatives, from_workflow: f.from_workflow};
    const was = node.querySelector(':scope > .plan-from'); if (was) was.remove();
    const from = hostPlanFromWorkflow(v); if (from) node.append(from);
  }
  const t = v.task || {}, place = hostPlanGraphAt(cid, scope, p ? p.version : f.task_version);
  const ch = earlier ? {docs: [], workflow: '', version: f.task_version} : hostChoices(cid, f.task_version);
  const facts = el('dl', 'plan-facts');
  const goal = fact(facts, T('Goal')); goal.dataset.part = 'plan-goal';
  goal.append(el('b', null, t.title || f.title), el('br'), t.goal || f.goal || '');
  // Why it cannot start (filled below).
  const why = el('div', 'warn-note');
  const text = hostPlanText(v, f, {read: earlier, picture, why, refill: pressed => hostPlanRefill(v, node, {say, scope, picture, pressed})});
  // (A picture of the card is of its words.)
  if (picture) fact(facts, T('Steps')).append(text.box);
  const total = el('p', 'plan-checks'); total.dataset.part = 'plan-time';
  if ((f.library || []).length) facts.append(...hostPlanLibrary(f, cid, () => hostPlanRefill(v, node, {say, scope, picture}), picture || earlier));
  node.append(facts);
  // The workflow that runs the plan, inside the card, as the person looks at workflows (page/workflow_view.js):
  // its graph (each step a card; press one for its details), with what must be done or known before
  // starting under it, or its steps in words. Haskap's own workflow is chosen when it made one for this version.
  const flows = f.workflows || [];
  if (!flows.some(w => w.id === ch.workflow && w.current)) ch.workflow = ((flows.find(w => w.current) || {}).id) || 'plan';
  const wfSec = el('section', 'plan-wf-sec'); wfSec.dataset.part = 'plan-workflow';
  const wfHead = el('div', 'plan-wf-head'); wfHead.append(el('h3', 'plan-wf-title', T('Workflow')), wfSwitch());
  const shownFlow = el('div'), wfBody = el('div'); let needs = null;
  const sayTotal = () => { total.textContent = hostPlanTotal(flows.find(w => w.id === ch.workflow)); total.hidden = !total.textContent; };
  sayTotal();
  const drawFlow = () => {
    if (needs) needs.back(); needs = null;
    shownFlow.textContent = ''; wfBody.textContent = '';
    const words = wfView() === 'text'; wfBody.dataset.view = words ? 'text' : 'graph';
    if (words) wfBody.append(text.box);
    // (A copy elsewhere shows one version at a time: its graph of another goes too.)
    if (scope) for (const k of [...hostPlanGraphs.keys()]) if (k !== place && k.startsWith(cid + '|' + scope + '|')) hostPlanGraphOff(k);
    const w = flows.find(x => x.id === ch.workflow);
    const mine = w ? 'plan-graph-' + (scope ? scope + '-' : '') + cid + '-v' + f.task_version + '-' + w.id : '';
    // The same workflow's graph, on the card already, is brought up to date as it stands.
    const keep = !!(w && w.graph) && !words && hostPlanGraphs.get(place) === mine;
    if (!keep) hostPlanGraphOff(place);
    if (words || !w || !w.workflow) { if (!words) wfBody.append(text.box); return; }
    wfBody.append(shownFlow);
    if (earlier && w.id === 'haskap') shownFlow.append(el('p', null, w.name));
    if (w.text && (flows.length > 1 || earlier && w.id === 'haskap')) shownFlow.append(el('p', 'dim', w.text));
    const key = hostWorkflowGraphInto(shownFlow, w, {key: mine, keep,
      add: !earlier && !scope, steps: (f.steps || []).map(s => s.entry), file: earlier ? cid + '-version-' + f.task_version : cid});
    if (key) hostPlanGraphs.set(place, key);
    // (With no graph to look at, its words.)
    if (!key) { wfBody.append(text.box); return; }
    needs = hostPlanNeeds(text.lines); wfBody.append(needs.box);
  };
  if (flows.length > 1) {
    const box = el('div', 'plan-choice'); box.setAttribute('role', 'radiogroup'); box.setAttribute('aria-label', T('Workflow'));
    for (const w of flows) { const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'plan-wf-' + cid; r.value = w.id;
      r.disabled = !w.current; r.checked = w.id === ch.workflow && w.current; r.onchange = () => { ch.workflow = w.id; sayTotal(); drawFlow(); if (!scope && wsPanel) wsShow(); };
      lab.append(r, el('b', null, w.name)); box.append(lab); }
    wfSec.append(wfHead, box, wfBody, total);
  } else wfSec.append(wfHead, wfBody, total);
  if (!picture) node.append(wfSec);
  // (A collapsed card draws its graph when it opens.)
  if (p) p.drawFlow = drawFlow;
  // The person looks at workflows the other way now: only this section is drawn anew.
  if (p) p.look = () => { if (wfBody.dataset.view === wfView() || !wfBody.isConnected || !p.open) return; const held = hostPlanHeld(node); hostPlanGrow(node, drawFlow, {quiet: true}); held(); };
  if (!picture && (!p || p.open)) drawFlow();
  // How it runs, in one line, from Haskap's questions; then the modifiers for this run.
  const setup = el('p', 'dim plan-setup', f.setup_line || ''); setup.dataset.part = 'plan-setup';
  node.append(setup);
  if (f.spread && !earlier && !picture) node.append(hostPlanSpread(v, f, pressed => hostPlanRefill(v, node, {say, scope, picture, pressed})));
  if ((f.chips || []).length) {
    const tags = el('div', 'plan-tags'); tags.dataset.part = 'plan-modifiers';
    tags.append(el('span', 'plan-tags-label', T('Modifiers for this run')));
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
  for (const r of f.licence_remembered || []) node.append(hostPlanLicenceLine(cid, r, refill, picture || earlier));
  // An account a step needs that is not connected (its entry's required ones, and those its task
  // asks for): Connect, here, and Start waits; the optional ones on one quiet line
  // (page/entry_setup.js).
  if (!earlier && typeof entryAccountsInline === 'function') {
    const inline = entryAccountsInline(f.accounts_missing, refill);
    if (inline) node.append(inline);
    const opt = typeof entryOptionalAccounts === 'function' ? entryOptionalAccounts(f.accounts_optional, refill) : null;
    if (opt) node.append(opt);
  }
  // A required sign-in with a step’s vendor (Impeccable): “Sign in to Impeccable first.”  // with its steps and Sign in, which runs the vendor's own sign-in in a sandbox of its own
  // (page/entry_setup.js entrySigninBox); once signed in the card is read again.
  for (const s of f.signins || []) {
    const row = el('div', 'plan-signin'); row.dataset.part = 'plan-signin'; row.dataset.entry = s.entry;
    row.append(el('b', null, T('Sign in to {name} first.', {name: s.vendor || s.name})));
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
  if (earlier) { hostPlanEnd(v, f, node, say, true); return; }
  // The keys for runs (page/run_keys.js): each ticked for this run only, none at first.
  const keys = typeof runKeysPick === 'function' ? runKeysPick(f) : null;
  if (keys) node.append(keys.node);
  // The files it may not change (page/protected_files.js), as given last for the project.
  const kept = picture || typeof protectedPick !== 'function' || !f.protected ? null
    : protectedPick(f.protected.entries, cid, entries => post('/api/agents/c/' + encodeURIComponent(cid) + '/protected', {entries}), ch);
  if (kept) node.append(kept.node);
  why.id = 'plan-blocked'; why.dataset.part = 'plan-blocked'; why.setAttribute('role', 'status');
  hostPlanWhy(f, why);
  const acts = el('div', 'plan-acts');
  const go = el('button', 'primary', T('Start run')); go.type = 'button'; go.id = 'plan-start'; go.dataset.part = 'plan-start';
  const blocked = !!(f.blockers || []).length || (f.needs_model && !(f.setup || {}).model);
  go.disabled = blocked || ticks.some(t => !t.box.checked);
  for (const t of ticks) t.box.onchange = () => { go.disabled = blocked || ticks.some(x => !x.box.checked); };
  const out = el('div', 'dim'); out.dataset.part = 'plan-start-said'; out.setAttribute('role', 'status');
  // This version of the plan running now: its run is above (its notes), not started twice.
  if (hostPlanRunning(f)) {
    go.disabled = true; out.textContent = T('This plan is running now. Its progress is in Workspace, at the top.');
    for (const t of ticks) t.box.disabled = true;
  }
  go.onclick = async () => {
    // (Nothing said here while it starts: the Workspace button says so.)
    go.disabled = true; out.textContent = '';
    // How it runs is what Haskap's questions set up (the start form's setup); only the version
    // read, the workflow shown and this card's request id are sent.
    const body = {task_version: f.task_version, workflow: ch.workflow || 'plan', request_id: ch.rid,
      confirmed: ticks.filter(t => t.box.checked).map(t => t.entry),
      ...(keys && keys.chosen().length ? {run_keys: keys.chosen()} : {}), ...(kept ? {protected: kept.chosen()} : {})};
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/start', body).catch(e => reachError(e));
    // Refused (a plan revised meanwhile among the reasons): said here; nothing started.
    if (!r || r.error || !r.run_id) { go.disabled = false; out.textContent = (r && r.error) || T('It could not be started.'); return; }
    // The run lives in this conversation (page/conversation_run.js): the Workspace button says how
    // it is doing; nothing opens elsewhere.
    ch.rid = requestId(); out.textContent = '';
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  acts.append(go);
  if (!picture) acts.append(hostPlanSaveWorkflow(v, f, ch));
  // (Beside the buttons, or in the gap under them on a phone: it comes and goes with every turn, and the card,
  //  with all that is below it, never moves for it. Nor is it said of a plan that runs.)
  if (f.answering && !hostPlanRunning(f)) {
    const s = el('span', 'plan-answering', f.answering); s.dataset.part = 'plan-answering'; s.title = go.title = f.answering;
    acts.append(s);
  }
  node.append(why, acts, out);
  hostPlanEnd(v, f, node, say, false);
}

// The end of card node: the needs of the job no catalog entry fits, each with the step that does it
// instead (task.no_entry_fits: harness.haskap_agents.entry_choice.unmet), the plan's alternatives
// (Use this instead tells Haskap; not on an earlier version's card) and the runs started from it
// (form f's).
function hostPlanEnd(v, f, node, say, earlier){
  for (const x of (v.task || {}).no_entry_fits || []) {
    const p = el('p', 'dim', T('Nothing in the catalog fits “{need}”: {why}', {need: x.need, why: x.why})); p.dataset.part = 'plan-no-entry-fits';
    if (x.step) p.append(el('br'), T('Step {n} does it instead.', {n: x.step}));
    node.append(p);
  }
  for (const [i, a] of (v.alternatives || []).entries()) {
    const p = el('p', 'dim'); p.dataset.part = 'plan-alternative';
    p.append((a.tradeoff ? T('Alternative: {summary} ({tradeoff})', {summary: a.summary, tradeoff: a.tradeoff}) : T('Alternative: {summary}', {summary: a.summary})) + ' ');
    if (!earlier) {
      const use = el('button', 'link small', T('Use this instead')); use.type = 'button';
      use.onclick = () => { use.disabled = true; say('Use alternative ' + (i + 1) + ' instead: ' + a.summary); };
      p.append(use);
    }
    node.append(p);
  }
  const runs = f.runs || [];
  if (runs.length) {
    const box = el('div', 'plan-runs'); box.dataset.part = 'plan-runs';
    for (const r of runs) box.append(hostPlanStarted(r));
    node.append(box);
  }
}

// On a crew's host, a teammate's step whose entry their Haskap does not have (harness.crews.
// planning.install_waits): they are asked to install it, and how long the step waits for them
// then what the crew's rule does; when no one else could run it, said; Run it here instead and
// Give it to someone whose Haskap has it (each a new version of the plan).
function hostPlanCrewWait(v, w, refill){
  const box = el('div', 'plan-crew-wait'); box.dataset.part = 'plan-step-crew-wait';
  const who = w.owner.name || T('Their');
  box.append(el('div', 'warn-note', T('{name}’s Haskap doesn’t have {entry} yet: {name} is asked to install it. The step waits up to {wait} for them. Then {after}',
    {name: who, entry: w.entry_name || w.entry, wait: w.wait.toLowerCase(), after: w.after.charAt(0).toLowerCase() + w.after.slice(1)})));
  if (w.stuck) {
    const st = el('div', 'warn-note', T('No one else in the crew has it, nor your Haskap: if {name} doesn’t install it, the step ends. Run it here instead installs it on yours.', {name: who}));
    st.dataset.part = 'plan-step-crew-stuck'; box.append(st);
  }
  const row = el('div', 'plan-crew-wait-acts'), cid = (v.crew_info || {}).id, version = (v.task || {}).version;
  const say = el('span', 'dim'); say.setAttribute('role', 'status');
  const reown = async (to, done) => {
    row.querySelectorAll('button').forEach(b => { b.disabled = true; });
    const r = await post('/api/crews/c/' + cid + '/plan/reown', {version, n: w.n, to}).catch(e => reachError(e));
    row.querySelectorAll('button').forEach(b => { b.disabled = false; });
    if (!r.ok) { say.textContent = r.error || T('Not changed.'); return; }
    announce(done); refill();
  };
  const here = el('button', 'ghost small', T('Run it here instead')); here.type = 'button'; here.dataset.part = 'plan-step-crew-here';
  here.onclick = () => reown('', T('Step {n} runs on your Haskap: a new version of the plan.', {n: w.n}));
  row.append(here);
  for (const o of (w.others || []).slice(0, 3)) {
    const g = el('button', 'ghost small', T('Give it to {name}', {name: o.name})); g.type = 'button'; g.dataset.part = 'plan-step-crew-give'; g.dataset.to = o.id;
    g.onclick = () => reown(o.id, T('Step {n} is {name}’s now: a new version of the plan.', {n: w.n, name: o.name}));
    row.append(g);
  }
  row.append(say); box.append(row);
  return box;
}

// A step's install, for step st whose entry is not installed: "Not installed yet · about 2.1 GB"
// with Install, then its progress (a thin bar with "Installing Godogen… 40%"), or its error with
// Try again; the Catalog's install (entryInstallStart), followed as the Catalog's cards follow it.
// said(job) is told each change (the card's reasons to wait); installed() once it is installed.
// Returns the element.
function hostPlanInstall(st, said, installed){
  const box = el('div', 'plan-install'); box.dataset.part = 'plan-step-install'; box.dataset.entry = st.entry;
  const row = el('div', 'plan-install-row');
  const words = el('span', 'warn-note', T('Not installed yet · {size}', {size: (st.size || {}).words || T('size not known')}));
  const ins = el('button', 'small', T('Install {name}', {name: st.name})); ins.type = 'button'; ins.dataset.part = 'plan-step-install-button';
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

// Says in why, the card's reasons element, what must be done before a start (form f's blockers), without the one that
// passes by itself (f.answering: beside Start run, hostPlanDraw).
function hostPlanWhy(f, why){
  const left = (f.blockers || []).filter(b => b !== f.answering);
  uiSay(why, left.join(' '), Object.values(f.installs || {}).some(Boolean)); why.hidden = !left.length;
}

// The card's reason to wait for step st's install (its form f's blockers, the one the server gave
// for that entry: f.install_blockers), said again from its job: "Installing Godogen… 40%. Start
// run waits for it."; the other reasons stay as they are. why: the card's reasons element.
function hostPlanInstallSaid(f, st, job, why){
  const at = (f.install_blockers || {})[st.entry];
  if (at == null || !job) return;
  f.installs = {...f.installs, [st.entry]: ['installing', 'queued'].includes(job.state)};
  f.blockers[at] = job.state === 'installing' ? (job.percent != null ? T('Installing {name}… {percent}%. Start run waits for it.', {name: st.name, percent: job.percent})
      : T('Installing {name}…. Start run waits for it.', {name: st.name}))
    : job.state === 'queued' ? T('Waiting to install {name}. Start run waits for it.', {name: st.name})
    : job.state === 'failed' ? sentence(job.error || T('{name} could not be installed', {name: st.name})) + ' ' + T('Try again to start.')
    : f.blockers[at];
  hostPlanWhy(f, why);
}

// The plan's "From your Library" fact: each item the conversation holds for its run (form f's
// library), with the steps that take it ("Given to step 1") or, when none does, that nothing in the
// plan takes it (Start waits, the card's reasons say it plainly); each with Remove (POST
// /api/agents/c/<id>/library-remove), after which the card is read again (refill). No Remove on a
// picture of the card. Returns [dt, dd].
function hostPlanLibrary(f, cid, refill, picture){
  const dt = el('dt', null, T('From your Library')), dd = el('dd'); dd.dataset.part = 'plan-library';
  const ul = el('ul', 'plan-library');
  for (const it of f.library) {
    const li = el('li'); li.dataset.item = it.id; li.dataset.part = 'plan-library-item';
    const steps = it.steps || [];
    li.append(el('b', null, it.name), ' ', el('span', 'dim', '(' + (it.kind_name || T('File')) + ')'), ' ');
    const said = el('span', it.taken ? 'dim' : 'warn-note', it.taken
      ? plural(steps.length, T('Given to step {steps} as a read-only copy', {steps: steps.join(', ')}), T('Given to steps {steps} as a read-only copy', {steps: steps.join(', ')}))
      : it.words ? T('No step takes {what}', {what: it.words}) : T('No step takes it'));
    said.dataset.part = it.taken ? 'plan-library-given' : 'plan-library-refused';
    li.append(said);
    if (!picture) {
      const rm = el('button', 'link small', T('Remove')); rm.type = 'button'; rm.dataset.part = 'plan-library-remove';
      rm.setAttribute('aria-label', T('Remove {name} from this conversation', {name: it.name}));
      rm.onclick = async () => { rm.disabled = true;
        const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/library-remove', {item: it.id}).catch(e => reachError(e));
        if (!r || r.error) { rm.disabled = false; li.append(el('span', 'warn-note', ' ' + ((r && r.error) || T('It could not be removed.')))); return; }
        announce(T('{name} removed.', {name: it.name})); refill();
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
    ? T('Non-commercial use of {name} confirmed for {project}.', {name: r.name, project: r.project})
    : T('Use of {name} allowed for {project}.', {name: r.name, project: r.project}));
  if (!picture) {
    const fg = el('button', 'link small', T('Forget')); fg.type = 'button'; fg.dataset.part = 'plan-licence-forget';
    fg.setAttribute('aria-label', T('Forget the licence answer for {name} in {project}', {name: r.name, project: r.project}));
    fg.title = T('Haskap asks again before a plan in {project} uses {name}.', {name: r.name, project: r.project});
    fg.onclick = async () => { fg.disabled = true;
      const x = await post('/api/agents/c/' + encodeURIComponent(cid) + '/licence-forget', {entry: r.entry}).catch(e => reachError(e));
      if (!x || x.error) { fg.disabled = false; p.append(el('span', 'warn-note', ' ' + ((x && x.error) || T('It could not be forgotten.')))); return; }
      announce(T('Forgotten. Haskap asks again about {name} in {project}.', {name: r.name, project: r.project})); refill();
      if (typeof npRefresh === 'function' && npRefresh) npRefresh(); };
    p.append(' ', fg);
  }
  return p;
}

// Draws card node of conversation v again from its start form (an entry it uses is installed now, a
// step moved, Spread models turned): what it shows stays until the new form is read, then changes in
// place. pressed: the control whose press changed it, if any. Returns a promise: the card is drawn.
function hostPlanRefill(v, node, {say, scope = '', picture = false, pressed = null}){
  if (!node.isConnected) return Promise.resolve();
  const p = node.plan;
  // (Drawn even when the form says the same: the control pressed is waiting.)
  if (p) p.says = '';
  node.filled = hostPlanFill(p && p.chat ? p.v : v, node, null, {say, scope, picture, pressed}).catch(() => { /* what it shows stays */ });
  return node.filled;
}

// One run started from the plan, compact: "Started <run>: <workflow> (version N) · on <model> ·
// spending limit $X · Open the run". Returns the element.
function hostPlanStarted(r){
  const box = el('div', 'plan-started'); box.dataset.part = 'plan-started'; box.dataset.run = r.run_id;
  const what = el('span');
  what.append(el('b', null, T('Started {run}:', {run: r.run_id})), ' ' + T('{workflow} (version {n})', {workflow: r.workflow || T('the plan'), n: r.task_version || 1}));
  const res = [r.connection ? (r.second_connection ? T('on {model} and {second}', {model: r.connection, second: r.second_connection}) : T('on {model}', {model: r.connection}))
    : T('calls no model'), r.where && r.where !== 'This PC' ? T('on {where}', {where: r.where}) : '',
    // (Its dollar limit only for a run that can spend money: not on plans alone.)
    r.max_usd != null && r.spends !== false ? T('spending limit {limit}', {limit: money(r.max_usd)}) : ''].filter(Boolean);
  // Its Workflow beside the chat, in this conversation (page/conversation_run.js).
  const go = el('a', null, T('Open the run')); go.href = '#entryrun/' + r.run_id; go.dataset.part = 'plan-started-open';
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
    p.append(...hostPlanParts(fw.in_trash ? T('From your workflow {name}. That workflow was deleted and is in Trash. This plan keeps its own copy.')
      : T('From your workflow {name}. That workflow was deleted. This plan keeps its own copy.'), el('span', 'plan-from-name', fw.name)));
    return p;
  }
  const a = el('a', null, fw.name); a.href = '#agent-profiles'; a.dataset.part = 'plan-from-workflow-open';
  a.onclick = e => { e.preventDefault(); if (typeof awOpenWorkflow === 'function') awOpenWorkflow(fw.id); else open('profiles'); };
  p.append(...hostPlanParts(T('From your workflow {name}'), a));
  return p;
}

// The pieces of text with its {name} replaced by node, empty ones left out: for append(...).
function hostPlanParts(text, node){
  const at = text.indexOf('{name}');
  return (at < 0 ? [text] : [text.slice(0, at), node, text.slice(at + 6)]).filter(x => x !== '');
}

// "✓ Saved · Open in Workflows" for saved workflow s ({id, name}): the link opens it on the
// Workflows tab of Agents & workflows (page/myagents.js awOpenWorkflow). Returns the element.
function wfSavedLine(s){
  const line = el('span', 'wf-saved'); line.dataset.part = 'workflow-saved'; line.setAttribute('role', 'status');
  const go = el('a', null, T('Open in Workflows')); go.href = '#agent-profiles'; go.dataset.part = 'workflow-saved-open';
  go.setAttribute('aria-label', s.name ? T('Open {name} in Workflows', {name: s.name}) : T('Open the workflow in Workflows'));
  go.onclick = e => { e.preventDefault(); if (typeof awOpenWorkflow === 'function') awOpenWorkflow(s.id); else open('profiles'); };
  line.append(el('span', 'wf-saved-mark', '✓'), ' ' + T('Saved') + ' · ', go);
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
  const b = el('button', null, T('Save as workflow')); b.type = 'button'; b.dataset.part = 'plan-save-workflow-button';
  b.title = T('Keep this workflow on the Workflows tab of Agents & workflows, to use again on another task.');
  const said = el('span', 'warn-note'); said.setAttribute('role', 'status');
  b.onclick = async () => {
    b.disabled = true; said.textContent = '';
    const r = await post('/api/agents/c/' + encodeURIComponent(v.id) + '/save-plan-workflow',
      {task_version: f.task_version, workflow: ch.workflow || 'plan'}).catch(e => reachError(e));
    if (!r || !r.ok || !r.saved) { b.disabled = false; said.textContent = (r && r.error) || T('Not saved.'); return; }
    box.textContent = ''; box.append(wfSavedLine(r.saved));
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  box.append(b, said);
  return box;
}
