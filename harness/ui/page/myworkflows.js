// harness/ui/page/myworkflows.js
// Purpose: My workflows on the Workflows page and the conversation with Designer that creates or changes one (its proposals with an embedded graph, Approve and Request changes).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawWorkflows
//   (myWorkflowsSwitch, myWorkflowFocus), renderWelcome (wfNewInLine, designerNewInLine), drawSession
//   (designerBaseCard, designerProposalCard), updateComposer (designerComposer) and Send (wfNewInId,
//   designerNewInBody, wfNewInDone, designerNewInDone); page/myagents.js (myWorkflows: the artifact
//   kinds).
//
// A custom workflow is made in a conversation with Designer (harness.workflow.designer): Create
// workflow opens a new conversation with it; Change in chat opens one about a saved workflow. The
// person says what the workflow must do; Designer asks or proposes. Haskap's validator checks each
// proposal before it reaches this page: a proposal shown here has passed it. Its message says what
// the workflow is for, and its card holds the workflow drawn with the graph renderer (pan, zoom, select
// a step to see its agent, assignment, inputs and outputs), Approve and Request changes. Approve saves
// exactly the shown record (POST /api/session/<id>/designer); changes are asked in the conversation and
// come back as a new proposal. Haskap's checks and your approval are part of every workflow.
// My workflows lists the saved ones: Use in a new task, Change in chat, View graph, and under More:
// Duplicate, Rename, Disable or Enable, Export, Delete. Import reads a file (validated; it gains no
// permissions).
const MYWF_CSS = `
.wf-tabs{margin-top:2px}
.wf-mine{display:flex;flex-direction:column;gap:10px}
.wf-mine .tcard .wf-line{font-size:13.5px;color:var(--dim);overflow-wrap:anywhere}
.wf-mine .tcard.wf-focus{outline:2px solid var(--accent);outline-offset:2px}
.wf-newin{display:flex;gap:8px;align-items:center;justify-content:center;flex-wrap:wrap;margin:4px 0}
.wf-newin .chip{padding:2px 10px;border:1px solid var(--accent);border-radius:var(--r-pill);color:var(--ink)}
.dz-newin{max-width:560px;margin:4px auto 0;text-align:center;font-size:14px;color:var(--dim)}
.dz-newin p{margin:6px 0 0}
.dz-ideas{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:10px 0 0;max-width:640px;margin-inline:auto}
.dz-idea{border:1px solid var(--line);border-radius:var(--r-pill);background:transparent;color:var(--dim);
  padding:5px 13px;font-size:13px;min-height:34px;display:inline-flex;align-items:center;gap:6px}
.dz-idea:hover:not(:disabled){color:var(--ink);border-color:var(--accent);background:var(--accent-soft)}
@media (max-width:640px){.dz-idea{min-height:36px;font-size:12.5px;padding:5px 11px}}
.dz-card{border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:12px 14px;display:flex;flex-direction:column;gap:8px;min-width:0;margin:4px 0 12px}
.dz-card[data-state=superseded]{opacity:.7}
.dz-card h3{margin:0;font-size:15.5px;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.dz-card .dz-line{margin:0;font-size:13.5px;color:var(--dim);overflow-wrap:anywhere}
.dz-card .dz-notes{margin:0;padding-left:18px;font-size:13.5px;color:var(--dim)}
.dz-card .dz-graph .g-host{margin:0;width:100%}
.dz-card .dz-graph .g-host:not(.g-full) .g-canvas{height:max(360px,var(--g-first-h,0px));min-height:260px}
.dz-card .dz-graph .g-host:not(.g-full) .g-status,.dz-card .dz-graph .g-host:not(.g-full) .g-nav{display:none!important}
.dz-card .dz-graph-why{margin:0;font-size:13.5px;color:var(--dim)}
.dz-card .dz-acts{display:flex;flex-wrap:wrap;gap:8px 10px;align-items:center}
.dz-card .dz-said{margin:0;font-size:14px}
@media (max-width:640px){ .dz-card .dz-graph .g-host:not(.g-full) .g-canvas{height:320px} }
`;
// Adds MYWF_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'myworkflows-css'; s.textContent = MYWF_CSS; document.head.append(s); })();

// tab: 'builtin' or 'mine' (remembered while the person moves around); focus: the id of a saved
//   workflow to bring into view on My workflows (an import, #workflows/<id>).
const myWfState = {tab: 'builtin', focus: ''};
// The last GET /api/custom/workflows answer.
let myWorkflowsData = null;
// The workflow of yours a new conversation starts with ({id, name}; Use in a new task), shown
// above the composer until the first message is sent with it, or removed.
let wfNewIn = null;
// A new conversation with Designer ({id, name}: id '' to create a workflow, else the saved one it
// changes), shown above the composer until the first message is sent, or removed.
let dzNewIn = null;

// Use in a new task: opens a new conversation with workflow r chosen. The first message is sent
//   with it (POST /api/session "workflow"), and the Task Planner plans the task for it.
function wfStartIn(r){
  wfNewIn = {id: r.id, name: r.name}; dzNewIn = null; open('none');
  const i = $('#input'); if (i) i.focus();
  announce('New task with your workflow ' + r.name + '. Describe the task.');
}
// The line above a new conversation's composer: "Workflow: <name>" with a button that removes
//   it. Returns the element, or null when no workflow is chosen.
function wfNewInLine(){
  if (!wfNewIn) return null;
  const d = el('div', 'dim wf-newin'); d.id = 'new-task-workflow'; d.dataset.part = 'new-task-workflow';
  d.append(el('span', 'chip', 'Workflow: ' + wfNewIn.name));
  const x = el('button', 'link small', 'Remove'); x.type = 'button'; x.id = 'new-task-workflow-remove';
  x.setAttribute('aria-label', 'Do not use ' + wfNewIn.name + ' for this task');
  x.onclick = () => { wfNewIn = null; d.remove(); const i = $('#input'); if (i) i.focus(); };
  d.append(' ', x); return d;
}
// The chosen workflow's id for the first message's request ('' for none).
const wfNewInId = () => (wfNewIn && wfNewIn.id) || '';
// Forgets the chosen workflow once the conversation that uses it is saved.
function wfNewInDone(){ wfNewIn = null; }
// The "Use in a new task" button for saved workflow r ({id, name, enabled}); disabled while it
//   is turned off. Returns the button.
function wfUseButton(r, id){
  const b = el('button', 'ghost', 'Use in a new task'); b.type = 'button'; b.id = id;
  b.setAttribute('aria-label', 'Use ' + r.name + ' in a new task');
  if (r.enabled === false) { b.disabled = true; b.title = 'Turned off: enable it first.'; }
  b.onclick = () => wfStartIn(r);
  return b;
}

// ---- Designer: the conversation that creates or changes a workflow --------------------------

// Opens a new conversation with Designer: to create a workflow (r null), or to change saved workflow
//   r ({id, name}). The first message the person sends opens it (POST /api/session "designer").
function designerStart(r){
  dzNewIn = {id: (r && r.id) || '', name: (r && r.name) || ''}; wfNewIn = null; open('none');
  const i = $('#input'); if (i) i.focus();
  announce(dzNewIn.id ? 'Change ' + dzNewIn.name + ' with Designer. Say what should change.'
    : 'Create a workflow with Designer. Say what the workflow should do.');
}
// The introduction above a new Designer conversation's composer, with a way back to an ordinary task.
function designerNewInLine(){
  if (!dzNewIn) return null;
  const d = el('div', 'dz-newin'); d.id = 'new-designer'; d.dataset.part = 'new-designer';
  const top = el('div', 'wf-newin');
  top.append(el('span', 'chip', dzNewIn.id ? 'Designer · Change ' + dzNewIn.name : 'Designer · New workflow'));
  const x = el('button', 'link small', 'Cancel'); x.type = 'button'; x.id = 'new-designer-cancel';
  x.setAttribute('aria-label', 'Do not talk with Designer: describe a task instead');
  x.onclick = () => { dzNewIn = null; render(); const i = $('#input'); if (i) i.focus(); };
  top.append(' ', x);
  d.append(top, el('p', null, (dzNewIn.id ? 'Say what should change. ' : 'Say what the workflow should do. ')
    + 'Designer asks what it needs and proposes a workflow. Haskap checks every proposal before you see it; you approve what is saved.'));
  return d;
}
// The first message's request fields for a conversation with Designer ({} for an ordinary one).
const designerNewInBody = () => dzNewIn ? {designer: {workflow: dzNewIn.id || ''}} : {};
// Forgets the Designer choice once its conversation is saved.
function designerNewInDone(){ dzNewIn = null; }
// The composer of a new conversation with Designer: its placeholder, one line about Designer's
//   models, and Send without a repository. Returns true when it set the composer up, else false.
function designerComposer(inp, send, hint){
  if (!dzNewIn) return false;
  inp.placeholder = dzNewIn.id ? 'What should change in ' + dzNewIn.name + '?' : 'Describe the workflow you want…';
  const line = $('#planner-line'); line.textContent = ''; $('#planner-change').hidden = true;
  const a = el('a', null, 'Designer'); a.href = '#agent-profiles/designer'; a.id = 'designer-profile-link';
  a.onclick = e => { e.preventDefault(); goHash('#agent-profiles/designer'); };
  line.append(a, el('span', 'dim', ' answers on its subscription models. It never uses a paid API.'));
  const blocked = filesBlockSend(whereNow());
  send.disabled = sending || !!blocked; hint.textContent = blocked || '';
  send.setAttribute('aria-busy', String(sending));
  return true;
}
// The graphs drawn for proposals, by their record's sha256: fetched once (POST /api/plan/graph).
const dzGraphs = new Map();
// The proposal cards drawn, by conversation and proposal: the same node across redraws, so the
//   graph keeps its view and selection; redrawn only when the proposal's state changes.
const dzCards = new Map();
// The workflow of a Designer conversation drawn with the graph renderer into host (a compact canvas
//   that opens readable on the workflow's own steps and the moves between them, Haskap's checks and
//   your approval a move or Fit away; on a phone readable from its first step; Full screen shows it
//   larger). key names the graph; record is the workflow record.
async function designerGraph(host, key, record, why){
  const G = window.HaskapGraph, sha = JSON.stringify(record);
  let g = dzGraphs.get(sha);
  if (!g) { g = await post('/api/plan/graph', {custom_workflow: record}).catch(e => ({error: String(e.message || e)})); if (g && Array.isArray(g.nodes)) dzGraphs.set(sha, g); }
  if (!g || !Array.isArray(g.nodes) || !G) { why.textContent = 'The graph could not be drawn: ' + sentence((g && g.error) || 'no answer'); why.hidden = false; return; }
  why.hidden = true;
  G.mountGraph(host, g, {key, preview: true, poll: false, remember: false, label: 'Proposed', first: 'work'});
  for (const k of host.querySelectorAll('[data-part=graph-legend] > details')) k.open = false;
}
// The card at the top of a conversation that changes a saved workflow: the workflow as saved, drawn.
//   Returns the element, or null when the conversation changes none.
function designerBaseCard(s){
  const b = ((s || {}).designer || {}).base;
  if (!b || !b.record) return null;
  const key = s.session_id + ':base:' + b.version;
  let c = dzCards.get(key);
  if (c) return c;
  c = el('section', 'dz-card'); c.id = 'designer-base'; c.dataset.part = 'designer-base'; c.dataset.state = 'saved';
  c.append(el('h3', null, 'Changing ' + b.name + ' (version ' + b.version + ')'),
    el('p', 'dz-line', wfStagesLine(b.record, workflowsLib())));
  const baseSettings = workflowRecordSettings(b.record, workflowsLib()); if (baseSettings) c.append(baseSettings);
  const host = el('div', 'dz-graph'); host.id = 'designer-base-graph'; const why = el('p', 'dz-graph-why'); why.hidden = true;
  c.append(host, why); dzCards.set(key, c);
  designerGraph(host, 'designer:' + key, b.record, why);
  return c;
}
// The built-in workflows and agents as /api/library gave them (for step names), or {}.
const workflowsLib = () => (typeof libData !== 'undefined' && libData) || {};
// The card under Designer's message for proposal p of conversation s: the workflow's name,
//   description and steps, the embedded graph, what Haskap's check noted, and Approve and Request
//   changes while it is the newest; once saved, Use in a new task. Returns the element.
function designerProposalCard(s, p){
  const key = s.session_id + ':' + p.n;
  let c = dzCards.get(key);
  if (!c) {
    const r = p.record || {};
    c = el('section', 'dz-card'); c.id = 'designer-proposal-' + p.n; c.dataset.part = 'designer-proposal'; c.dataset.n = p.n;
    c.setAttribute('aria-labelledby', c.id + '-h');
    const h = el('h3', null, r.name || 'Proposed workflow'); h.id = c.id + '-h';
    const chip = el('span', 'myag-chip'); chip.dataset.part = 'designer-proposal-state'; h.append(chip);
    c.append(h);
    if (r.description) c.append(el('p', 'tsum', r.description));
    const line = el('p', 'dz-line', wfStagesLine(r, workflowsLib())); line.dataset.part = 'designer-proposal-steps'; c.append(line);
    const settings = workflowRecordSettings(r, workflowsLib()); if (settings) c.append(settings);
    const host = el('div', 'dz-graph'); host.id = c.id + '-graph'; host.dataset.part = 'designer-proposal-graph';
    const why = el('p', 'dz-graph-why'); why.hidden = true;
    c.append(host, why);
    const notes = [...(p.before_run || []).map(x => 'Before it can run: ' + sentence(x)), ...(p.notes || []).map(sentence)];
    if (notes.length) { const ul = el('ul', 'dz-notes'); ul.dataset.part = 'designer-proposal-notes'; for (const n of notes) ul.append(el('li', null, n)); c.append(ul); }
    c.append(el('p', 'dim', 'Haskap adds its checks and your approval to every run of it.'));
    const acts = el('div', 'dz-acts'); acts.dataset.part = 'designer-proposal-actions'; c.append(acts);
    c._acts = acts; c._chip = chip; c._state = '';
    dzCards.set(key, c);
    designerGraph(host, 'designer:' + key, r, why);
  }
  const state = p.state + (p.approvable ? ':a' : '') + ':' + (p.workflow_id || '');
  if (c._state !== state) { c._state = state; designerActs(s, p, c); }
  return c;
}
// Draws the state chip and the actions of proposal card c for proposal p of conversation s.
function designerActs(s, p, c){
  const acts = c._acts; acts.textContent = ''; c.dataset.state = p.state;
  // A replaced or saved proposal's step details are closed: on a phone they would cover the newer one.
  if (p.state !== 'proposed') { const x = c.querySelector('[data-part=graph-details]:not([hidden]) .g-close'); if (x) x.click(); }
  c._chip.textContent = p.state === 'approved' ? 'Saved' : p.state === 'superseded' ? 'Replaced' : 'Proposed';
  c._chip.className = 'myag-chip' + (p.state === 'approved' ? ' ok' : '');
  if (p.state === 'approved') {
    const name = (p.record || {}).name || 'The workflow';
    const said = el('p', 'dz-said', name + ' is saved in My workflows.'); said.id = 'designer-saved-' + p.n; said.setAttribute('role', 'status');
    acts.append(said, wfUseButton({id: p.workflow_id, name, enabled: true}, 'designer-use-' + p.n));
    const mine = el('button', 'ghost', 'Open My workflows'); mine.type = 'button'; mine.id = 'designer-open-mine-' + p.n;
    mine.onclick = () => { myWfState.tab = 'mine'; myWfState.focus = p.workflow_id; open('workflows'); };
    acts.append(mine); return;
  }
  if (!p.approvable) { acts.append(el('p', 'dim', 'A newer proposal replaced this one.')); return; }
  const ok = el('button', 'primary', 'Approve'); ok.type = 'button'; ok.id = 'designer-approve-' + p.n;
  ok.setAttribute('aria-label', 'Approve and save ' + ((p.record || {}).name || 'this workflow'));
  const change = el('button', 'ghost', 'Request changes'); change.type = 'button'; change.id = 'designer-change-' + p.n;
  const note = el('p', 'dim', 'Approve saves this workflow in My workflows. It starts nothing.'); note.id = 'designer-approve-note-' + p.n;
  ok.onclick = async () => {
    ok.disabled = true; change.disabled = true; note.textContent = 'Saving…';
    const r = await customSend('/api/session/' + encodeURIComponent(s.session_id) + '/designer', 'POST',
      {action: 'approve', proposal: p.n, sha256: p.sha256});
    if (r.ok) { myWorkflowsData = null; announce(((r.workflow || {}).name || 'The workflow') + ' saved in My workflows.');
      if (r.session) drawSession(r.session); return; }
    ok.disabled = false; change.disabled = false;
    note.textContent = 'Not saved: ' + (sentence(r.error) || customWhy(r) || 'try again.');
    if (r.session) drawSession(r.session);
  };
  change.onclick = () => {
    const i = $('#input'); if (!i) return;
    i.placeholder = 'What should change in ' + ((p.record || {}).name || 'the workflow') + '?';
    i.focus(); announce('Say what should change. Designer proposes the workflow again.');
  };
  acts.append(ok, change, note);
}

// Reads GET /api/custom/workflows (again when fresh). Returns {workflows, problems};
//   on failure the same shape, empty, with error.
async function myWorkflows(fresh){
  if (fresh || !myWorkflowsData) {
    let d; try { d = await api('/api/custom/workflows'); } catch (e) { d = {error: String(e.message || e)}; }
    myWorkflowsData = {workflows: [], problems: [], ...(d || {})};
  }
  return myWorkflowsData;
}
// An agent's profile by id: a built-in agent's, else one of yours.
function wfAgentProfile(id, lib){
  return ((lib || {}).profiles || []).find(x => x.id === id) || (((typeof customAgentsData !== 'undefined' && customAgentsData) || {}).agents || []).find(x => x.id === id) || {};
}
function wfAgentName(id, lib){
  const p = wfAgentProfile(id, lib); return p.name || id || '';
}
// Every agent of a saved or proposed workflow, with the settings its step sets or inherits.
function workflowRecordSettings(r, lib){
  if (typeof workflowAgentSettings !== 'function') return null;
  const workflows = new Map(((lib || {}).workflows || []).map(x => [x.id, x]));
  const rows = [];
  for (const s of r.stages || []) {
    if (s.type === 'agent' && s.agent) {
      rows.push({agent: s.agent, name: s.label || wfAgentName(s.agent, lib), member: {...s, profile: s.agent,
        review_or_judging: s.review_or_judging ?? s.do === 'review'}});
      continue;
    }
    const w = workflows.get(s.workflow); if (!w) continue;
    for (const m of w.team || []) {
      const role = m.profile, agent = (s.agents || {})[role] || m.lead || role;
      const declared = {...(m.parameters || {}), ...((s.parameters || {})[role] || {})};
      rows.push({agent, name: wfAgentName(agent, lib) || m.name, member: {...m, profile: agent, parameters: declared,
        agent_settings: agent === role ? m.agent_settings : undefined}});
    }
  }
  if (!rows.length) return null;
  const details = el('details', 'agent-settings-details'); details.dataset.part = 'workflow-record-settings';
  details.append(el('summary', null, 'Agents and settings'));
  const list = el('ul', 'agent-settings-list');
  for (const row of rows) {
    const settings = workflowAgentSettings(row.member, wfAgentProfile(row.agent, lib),
      {profileLink: true, setting_choices: (lib || {}).setting_choices});
    if (!settings.childNodes.length) continue;
    const li = el('li'); li.dataset.agent = row.agent;
    li.append(el('span', 'nm', row.name), settings); list.append(li);
  }
  if (!list.childNodes.length) return null;
  details.append(list); return details;
}
// The steps of record r as one line: "Researcher → Builder, reviewed by Architecture reviewer →
//   Build (2 builders)".
function wfStagesLine(r, lib){
  const byId = new Map(((lib || {}).workflows || []).map(x => [x.id, x]));
  const out = [];
  for (const s of r.stages || []) {
    if (s.type === 'agent') {
      const n = s.label || wfAgentName(s.agent, lib) || 'an agent';
      // A review step joins the step it reviews; a step run alongside another joins it with "and".
      if (s.do === 'review' && out.length) { out[out.length - 1] += ', reviewed by ' + n; continue; }
      if (s.with && out.length) { out[out.length - 1] += ' and ' + n; continue; }
      out.push(n); continue;
    }
    const w = byId.get(s.workflow); out.push((w ? w.name : s.workflow) + (s.builders > 1 ? ' (' + s.builders + ' builders)' : ''));
  }
  return out.join(' → ');
}
// One step of a record as the page sends it for a graph: an agent step with every field (empty
//   where unset), else a whole-workflow step.
function wfStepOf(s){
  if (s.type === 'agent') {
    const ref = x => { const o = {kind: x.kind, required: x.required !== false};
      for (const k of ['from', 'path', 'format']) if (x[k]) o[k] = x[k]; return o; };
    const o = {type: 'agent', id: s.id, agent: s.agent || '', label: s.label || '', do: s.do === 'review' ? 'review' : 'work',
      assignment: s.assignment || '', inputs: (s.inputs || []).map(ref), outputs: (s.outputs || []).map(ref),
      needs: [...(s.needs || [])]};
    if (o.do === 'review') { o.of = s.of || ''; o.revisions = s.revisions == null ? 1 : s.revisions; }
    o.with = s.with || ''; o.when = s.when || '';
    o.repeat = s.repeat && s.repeat.until ? {until: s.repeat.until, max: s.repeat.max || 1, ...(s.repeat.from ? {from: s.repeat.from} : {})} : null;
    return o;
  }
  const o = {type: 'workflow', workflow: s.workflow, purpose: s.purpose || '', agents: {...(s.agents || {})}};
  if (s.builders) o.builders = s.builders; if (s.rounds) o.rounds = s.rounds;
  if (s.loop_bounds && Object.keys(s.loop_bounds).length) o.loop_bounds = {...s.loop_bounds};
  if (Array.isArray(s.role_order) && s.role_order.length) o.role_order = [...s.role_order];
  return o;
}
// The fields of a saved workflow record the graph is drawn from.
function wfRecordOf(r){
  return {name: r.name || '', description: r.description || '',
    stages: (r.stages || []).map(wfStepOf),
    ...(Array.isArray(r.connections) && r.connections.length ? {connections: r.connections.map(x => [...x])} : {}),
    settings: {...(r.settings || {})}};
}
// #workflows/<id> for one of your workflows: My workflows opens with its card brought into view.
function myWorkflowFocus(item){
  if (!/^cw-[0-9a-f]+$/.test(item || '')) return;
  myWfState.tab = 'mine'; myWfState.focus = item;
}

// The switch above the Workflows list: "Built-in workflows | My workflows" (a tab list, arrow keys
//   move), Create workflow (a conversation with Designer) and Import beside the search, and the My
//   workflows panel. The search filters both.
// Inputs: parts are drawWorkflows' {bar, q, status, all, apply}; ctx its task context.
function myWorkflowsSwitch(page, d, parts, ctx){
  const {bar, q, status, all, apply} = parts;
  const tabs = el('div', 'tabs wf-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Workflows');
  const mine = el('div', 'wf-mine'); mine.id = 'my-workflows'; mine.setAttribute('role', 'tabpanel'); mine.setAttribute('aria-labelledby', 'wf-tab-mine');
  all.setAttribute('role', 'tabpanel'); all.setAttribute('aria-labelledby', 'wf-tab-builtin');
  const tab = (id, text) => { const b = el('button', null, text); b.type = 'button'; b.id = 'wf-tab-' + id; b.setAttribute('role', 'tab');
    b.setAttribute('aria-controls', id === 'mine' ? mine.id : all.id); b.onclick = () => show(id); return b; };
  const tb = tab('builtin', 'Built-in workflows'), tm = tab('mine', 'My workflows');
  tabs.append(tb, tm);
  tabs.addEventListener('keydown', e => { if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return; e.preventDefault();
    const to = myWfState.tab === 'mine' ? 'builtin' : 'mine'; show(to); document.getElementById('wf-tab-' + to).focus(); });
  const make = el('button', 'ghost', 'Create workflow'); make.type = 'button'; make.id = 'workflow-create';
  make.setAttribute('aria-label', 'Create a workflow in a conversation with Designer');
  make.onclick = () => designerStart(null);
  const imp = el('button', 'ghost', 'Import'); imp.type = 'button'; imp.id = 'workflow-import';
  imp.setAttribute('aria-label', 'Import a workflow or an agent from a file'); imp.onclick = () => customImport(imp);
  const cat = el('button', 'ghost', 'Create category'); cat.type = 'button'; cat.id = 'workflow-category-create';
  cat.setAttribute('aria-label', 'Create a category for your workflows'); cat.onclick = () => myWfCategoryDialog();
  bar.append(make, imp, cat);
  bar.before(tabs); all.after(mine);
  let cards = [];
  // Draws My workflows: personal categories in server order, then Uncategorized.
  const drawMine = async () => {
    mine.textContent = ''; cards = [];
    const m = await myWorkflows(true);
    if (!mine.isConnected) return;
    if (m.error) { mine.append(el('p', 'problem', 'Could not load your workflows: ' + sentence(m.error))); return; }
    // A file that could not be read is kept aside: said once, here.
    for (const x of [...(m.problems || []), ...(m.set_aside || []).map(a => a.message || a.file)]) mine.append(el('p', 'warn-note', sentence(x)));
    if (m.category_problem) mine.append(el('p', 'warn-note', sentence(m.category_problem)));
    const categories = (m.categories || []).map(c => ({...c, title: c.name, ids: c.workflows || []}));
    if ((m.uncategorized || []).length) categories.push({id: 'uncategorized', title: 'Uncategorized',
      ids: m.uncategorized, collapsed: !!m.uncategorized_collapsed});
    const positions = new Map();
    for (const c of categories) c.ids.forEach((wid, i) => positions.set(wid,
      {before: c.ids[i - 1] || '', after: c.ids[i + 1] || '', after_after: c.ids[i + 2] || '', category: c.id}));
    mine.append(workflowCategorySections(m.workflows || [], categories, r => {
      const c = myWorkflowCard(r, d, ctx, positions.get(r.id));
      cards.push([c, [r.name, r.description, wfStagesLine(r, d)].join(' ').toLowerCase()]); return c;
    }, myWfCategoryHead, true));
    if (!(m.workflows || []).length) { const p = el('p', 'dim', 'You have no workflows yet. Create one with Designer, or import a file.'); p.id = 'my-workflows-empty'; mine.append(p); }
    filter();
    // One brought into view (an import, an approval, its address): once.
    const f = myWfState.focus && document.getElementById('mywf-' + myWfState.focus); myWfState.focus = '';
    if (f) { f.classList.add('wf-focus'); f.scrollIntoView({block: 'nearest'}); const h = f.querySelector('h4'); if (h) { h.tabIndex = -1; h.focus({preventScroll: true}); } }
  };
  // Hides the cards of My workflows that do not match the search words.
  const filter = () => { if (myWfState.tab !== 'mine') return;
    const words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean); let n = 0;
    for (const [c, text] of cards) { c.hidden = !words.every(w => text.includes(w)); if (!c.hidden) n++; }
    for (const sec of mine.querySelectorAll('.wf-category'))
      sec.hidden = !!words.length && ![...sec.querySelectorAll('[data-part=my-workflow-card]')].some(c => !c.hidden);
    status.textContent = !words.length || !cards.length ? '' : n ? n + ' of ' + cards.length + ' workflows' : 'No workflow matches. Try other words.'; };
  // Shows tab id ('builtin' or 'mine').
  const show = id => { myWfState.tab = id;
    tb.setAttribute('aria-selected', String(id === 'builtin')); tm.setAttribute('aria-selected', String(id === 'mine'));
    tb.tabIndex = id === 'builtin' ? 0 : -1; tm.tabIndex = id === 'mine' ? 0 : -1;
    cat.hidden = id !== 'mine';
    all.hidden = id !== 'builtin'; mine.hidden = id !== 'mine';
    if (id === 'builtin') apply(); else { status.textContent = ''; drawMine(); } };
  const was = q.oninput; q.oninput = () => { if (myWfState.tab === 'mine') filter(); else was(); };
  show(myWfState.tab);
}

// One saved workflow's card: name (with Disabled or Needs attention when not usable), description,
//   steps on one line, Use in a new task, Change in chat, View graph and ⋯ (Duplicate, Rename,
//   Disable or Enable, Export, Delete).
function myWorkflowCard(r, d, ctx, position=null){
  const c = el('article', 'tcard'); c.id = 'mywf-' + r.id; c.dataset.part = 'my-workflow-card'; c.setAttribute('aria-labelledby', 'mywf-h-' + r.id);
  const h = el('h4', null, r.name); h.id = 'mywf-h-' + r.id;
  const state = String(r.state || '').toLowerCase(), why = r.reason || ((r.problems || [])[0] || {}).message || '';
  if (r.enabled === false || state === 'disabled') h.append(' ', el('span', 'myag-chip', 'Disabled'));
  else if (state === 'unsupported') h.append(' ', el('span', 'myag-chip bad', 'Unsupported'));
  else if (state) h.append(' ', el('span', 'myag-chip bad', 'Needs attention'));
  c.append(h);
  if (r.description) c.append(el('p', 'tsum', r.description));
  const line = el('p', 'wf-line', r.line || wfStagesLine(r, d)); line.dataset.part = 'my-workflow-stages'; c.append(line);
  const settings = workflowRecordSettings(r.record || r, d); if (settings) c.append(settings);
  if (state && state !== 'disabled' && why) { const w = el('p', 'wlimits', sentence(why)); w.dataset.part = 'my-workflow-why'; c.append(w); }
  const chat = el('button', 'ghost', 'Change in chat'); chat.type = 'button'; chat.id = 'mywf-chat-' + r.id;
  chat.setAttribute('aria-label', 'Change ' + r.name + ' in a conversation with Designer');
  chat.onclick = () => designerStart(r);
  const graph = el('button', 'ghost', 'View graph'); graph.type = 'button'; graph.id = 'mywf-graph-' + r.id;
  graph.setAttribute('aria-label', 'View graph: ' + r.name);
  graph.onclick = () => openPlanGraph({title: r.name, body: {custom_workflow: wfRecordOf(r)}, key: 'plan:custom:' + r.id, trigger: graph});
  const on = r.enabled !== false;
  // Runs POST /api/custom/workflows/<id>/<what>, then draws the list again (or says why not).
  const act = async (what, done) => { const x = await customSend('/api/custom/workflows/' + encodeURIComponent(r.id) + '/' + what, 'POST', {});
    if (!x.ok) { customNote('Not done: ' + (customWhy(x) || 'try again.')); return; } myWorkflowsData = null; customNote(done(x)); render(); };
  const items = () => [
    {id: 'mywf-menu-move', label: 'Move to category', run: () => myWfMoveDialog(r)},
    {id: 'mywf-menu-duplicate', label: 'Duplicate', run: () => act('duplicate', x => ((x.workflow || {}).name || 'A copy') + ' made.')},
    {id: 'mywf-menu-rename', label: 'Rename', run: () => wfRenameDialog(r)},
    {id: 'mywf-menu-enable', label: on ? 'Disable' : 'Enable', run: () => act(on ? 'disable' : 'enable', () => r.name + (on ? ' is disabled. Runs that started with it are not changed.' : ' is enabled.'))},
    {id: 'mywf-menu-export', label: 'Export', run: () => customExport({workflow: r.id}, r.name)},
    {id: 'mywf-menu-delete', label: 'Delete', danger: true, run: () => customDeleteDialog('workflow', r.id, r.name)}];
  const acts = el('div', 'row tcard-acts');
  if (position && state !== 'unsupported') {
    const reorder = async before => {
      const x = await customSend('/api/custom/workflows/' + encodeURIComponent(r.id) + '/reorder', 'POST', {before: before || null});
      if (!x.ok) { customNote('Not reordered: ' + (customWhy(x) || 'try again.')); return; }
      myWorkflowsData = null; render();
    };
    const up = el('button', 'ghost small', '↑'); up.type = 'button'; up.id = 'mywf-up-' + r.id;
    up.disabled = !position.before; up.title = 'Move earlier in this category'; up.setAttribute('aria-label', 'Move ' + r.name + ' earlier');
    up.onclick = () => reorder(position.before);
    const down = el('button', 'ghost small', '↓'); down.type = 'button'; down.id = 'mywf-down-' + r.id;
    down.disabled = !position.after; down.title = 'Move later in this category'; down.setAttribute('aria-label', 'Move ' + r.name + ' later');
    down.onclick = () => reorder(position.after_after);
    acts.append(up, down);
  }
  acts.append(wfUseButton(r, 'mywf-use-' + r.id), chat, graph, moreButton('mywf-more-' + r.id, 'More for ' + r.name, items));
  c.append(acts);
  return c;
}
// Asks for a new name of saved workflow r and saves it (POST /api/custom/workflows/<id>/rename): its
//   id stays.
function wfRenameDialog(r){
  const {body, foot, close} = sheet('Rename workflow');
  const inp = el('input'); inp.type = 'text'; inp.id = 'mywf-rename'; inp.maxLength = 60; inp.value = r.name;
  const err = customErr('mywf-rename-err'); inp.setAttribute('aria-describedby', err.id);
  body.append(customField('Name', inp, 'mywf-rename-err2'), err);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const ok = el('button', 'primary', 'Rename'); ok.type = 'button'; ok.id = 'mywf-rename-save';
  ok.onclick = async () => { const name = inp.value.trim(); if (!name) { err.textContent = 'Give the workflow a name.'; return; }
    ok.disabled = true; const x = await customSend('/api/custom/workflows/' + encodeURIComponent(r.id) + '/rename', 'POST', {name});
    ok.disabled = false; if (!x.ok) { err.textContent = customWhy(x) || 'Not renamed.'; return; }
    close(); myWorkflowsData = null; customNote('Renamed to ' + name + '.'); render(); };
  foot.append(cancel, ok);
  setTimeout(() => { inp.focus(); inp.select(); }, 0);
}

// Creates or renames a personal workflow category.
function myWfCategoryDialog(category=null){
  const {body, foot, close} = sheet(category ? 'Rename category' : 'Create category');
  const inp = el('input'); inp.type = 'text'; inp.id = 'mywf-category-name'; inp.maxLength = 80;
  inp.value = category ? category.name : '';
  const err = customErr('mywf-category-error'); inp.setAttribute('aria-describedby', err.id);
  body.append(customField('Name', inp, 'mywf-category-name-error'), err);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const save = el('button', 'primary', category ? 'Rename' : 'Create'); save.type = 'button'; save.id = 'mywf-category-save';
  save.onclick = async () => {
    const name = inp.value.trim(); if (!name) { err.textContent = 'Give the category a name.'; return; }
    save.disabled = true;
    const path = category ? '/api/custom/workflow-category/' + encodeURIComponent(category.id) + '/rename'
      : '/api/custom/workflow-categories';
    const x = await customSend(path, 'POST', {name});
    save.disabled = false; if (!x.ok) { err.textContent = customWhy(x) || 'Not saved.'; return; }
    close(); myWorkflowsData = null; customNote(category ? 'Category renamed.' : 'Category created.'); render();
  };
  foot.append(cancel, save); setTimeout(() => { inp.focus(); inp.select(); }, 0);
}

// Deletes a category, moving every workflow in it to Uncategorized.
function myWfCategoryDelete(category){
  const {body, foot, close} = sheet('Delete this category?');
  const n = (category.items || []).length;
  body.append(el('p', null, n ? (n === 1 ? 'Its workflow moves' : 'Its ' + n + ' workflows move')
    + ' to Uncategorized. No workflow is deleted.' : 'It has no workflows.'));
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const del = el('button', 'primary', 'Delete category'); del.type = 'button'; del.id = 'mywf-category-delete-confirm';
  del.onclick = async () => {
    del.disabled = true;
    const x = await customSend('/api/custom/workflow-category/' + encodeURIComponent(category.id) + '/delete', 'POST', {});
    close(); myWorkflowsData = null;
    customNote(x.ok ? 'Category deleted. Its workflows are in Uncategorized.' : (customWhy(x) || 'Not deleted.')); render();
  };
  foot.append(cancel, del);
}

// Moves a workflow to a named category or Uncategorized.
async function myWfMoveDialog(r){
  const m = await myWorkflows(true);
  const {body, foot, close} = sheet('Move to category');
  const sel = el('select'); sel.id = 'mywf-move-category'; sel.setAttribute('aria-label', 'Category for ' + r.name);
  sel.append(new Option('Uncategorized', ''));
  for (const c of m.categories || []) sel.append(new Option(c.name, c.id));
  const current = (m.categories || []).find(c => (c.workflows || []).includes(r.id));
  sel.value = current ? current.id : '';
  body.append(customField('Category', sel, 'mywf-move-category-error'));
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  const move = el('button', 'primary', 'Move'); move.type = 'button'; move.id = 'mywf-move-save';
  move.onclick = async () => {
    move.disabled = true;
    const x = await customSend('/api/custom/workflows/' + encodeURIComponent(r.id) + '/move', 'POST',
      {category_id: sel.value});
    move.disabled = false; if (!x.ok) { customNote(customWhy(x) || 'Not moved.'); return; }
    close(); myWorkflowsData = null; customNote('Moved ' + r.name + '.'); render();
  };
  foot.append(cancel, move);
}

// A category's collapse control and, for a named category, rename/delete menu.
function myWfCategoryHead(c){
  const head = el('h3', 'wf-category-head');
  const toggle = el('button', 'link small wf-category-toggle', c.collapsed ? '▸' : '▾');
  toggle.type = 'button'; toggle.id = 'mywf-category-toggle-' + c.id;
  toggle.setAttribute('aria-expanded', String(!c.collapsed));
  toggle.setAttribute('aria-label', (c.collapsed ? 'Expand ' : 'Collapse ') + c.title);
  toggle.onclick = async () => {
    await customSend('/api/custom/workflow-category/' + encodeURIComponent(c.id) + '/collapse', 'POST',
      {collapsed: !c.collapsed});
    myWorkflowsData = null; render();
  };
  head.append(toggle, el('span', null, c.title), el('span', 'dim', String((c.items || []).length)));
  if (c.id !== 'uncategorized') head.append(moreButton('mywf-category-more-' + c.id, 'More for ' + c.title, () => [
    {id: 'mywf-category-rename', label: 'Rename category', run: () => myWfCategoryDialog(c)},
    {id: 'mywf-category-delete', label: 'Delete category', danger: true, run: () => myWfCategoryDelete(c)}]));
  return head;
}
