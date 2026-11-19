// harness/ui/page/myagents.js
// Purpose: The two categories of Agent profiles ("Built-in agents" first, then "My agents"),
//   New agent (made through Haskap, in a conversation) and Import, Duplicate of any agent, a
//   custom agent's compact editor (its job, its tools grouped by function, where it can work, what holds
//   it, and under More its inputs, outputs and limits) and its actions; the import and export
//   dialogs that Workflows shares.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawProfilesOverview
//   (myAgentsActions, myAgentsTabs), drawProfileEditor (customAgentDetails, agentEditorActions,
//   agentLead), profileRow (customRowTag); page/myworkflows.js (customAgents, customImport,
//   customExport, customNote, customDeleteDialog and the field helpers).
//
// A custom agent is an agent of yours: its own name, purpose, instructions and tools (Haskap's
// selectable capabilities, harness.catalog.enforcement), its models, limits and project context.
// The server derives what it may do from the tools chosen; its name and instructions never grant
// anything, and the step it fills in a workflow can only narrow it. The pages read and write the
// custom store through /api/custom/* (harness.ui.custom_routes), and the server checks every save
// again. Nothing here makes a model request.
const MYAGENTS_CSS = `
.myag-new{border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:14px 16px;display:flex;flex-direction:column;gap:12px;max-width:760px}
.myag-new h3{margin:0;font-size:16px}
.myag-new .myag-does,.myag-det .myag-does{margin:0;font-size:13.5px;color:var(--dim)}
.myag-acts{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.myag-det{display:flex;flex-direction:column;gap:12px;min-width:0}
.myag-det .fields{grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}
.myag-det textarea{padding:8px 12px;font-size:15px}
.myag-det .myag-k{font-weight:600;font-size:15px;margin:4px 0 0}
.myag-det .myag-hint{margin:0;font-size:13px;color:var(--dim)}
.myag-note{margin:0;padding:8px 12px;border-radius:var(--r-box);background:var(--panel);font-size:14px}
.myag-tools{display:grid;grid-template-columns:5.5em minmax(0,1fr);gap:0 12px;min-width:0;align-items:start}
.myag-tools .myag-g{font-size:12.5px;font-weight:600;color:var(--dim);text-transform:uppercase;letter-spacing:.04em;padding-top:12px}
.myag-tools .myag-sw{display:flex;flex-direction:column;min-width:0}
.myag-tools .myag-cap{display:flex;flex-wrap:wrap;align-items:center;gap:0 10px;min-width:0}
.myag-tools button.switch{justify-content:flex-start;padding:0 2px;min-height:40px;text-align:left;flex:0 0 16.5em;min-width:0}
.myag-tools .myag-sum{font-size:13px;color:var(--dim);flex:1 1 14em;min-width:0}
.myag-tools .myag-miss{font-size:13px;color:var(--st-warning);flex-basis:100%;padding-left:52px}
.myag-tools .myag-need{color:var(--ink)}
.myag-det .myag-help{font-size:13px;color:var(--dim)}
.myag-also{margin:0;font-size:13.5px;color:var(--dim)}
.myag-also:empty{display:none}
.myag-chain{display:flex;flex-direction:column;gap:4px}
.myag-chain:empty{display:none}
.myag-chain .myag-also{color:var(--st-warning)}
.myag-where{margin:0;font-size:14px}
.myag-where b{font-weight:600}
.myag-chips{display:flex;flex-wrap:wrap;gap:6px}
.myag-chips label{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:var(--r-pill);padding:4px 10px;font-size:13.5px;cursor:pointer;min-height:32px}
.myag-chips input{margin:0}
.myag-chips label:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.myag-det details>summary{cursor:pointer;color:var(--link);font-size:14px;width:max-content;max-width:100%}
.myag-det details[open]>summary{margin-bottom:10px}
.myag-det details ul{margin:0;padding-left:18px;font-size:13.5px;display:grid;gap:3px}
.myag-det details li .dim{font-size:12.5px}
.myag-det details li.myag-off{color:var(--st-warning)}
.myag-more{display:flex;flex-direction:column;gap:12px}
.myag-limits{display:flex;flex-wrap:wrap;gap:10px 18px}
.myag-limits .field{flex:0 1 200px}
.myag-limits input{max-width:120px}
.myag-chip{align-self:flex-start;font-size:12px;font-weight:600;padding:1px 8px;border-radius:var(--r-pill);border:1px solid currentColor;color:var(--dim);white-space:nowrap}
.myag-chip.bad{color:var(--st-failed)}
.myag-reason{margin:0;font-size:13.5px;color:var(--st-failed)}
.myag-pre{max-height:320px;overflow:auto;font-size:12.5px;background:var(--panel);border-radius:var(--r-box);padding:10px 12px;margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.myag-preview{margin:0;padding-left:18px;font-size:14px}
.myag-preview li{margin:2px 0}
.myag-empty{margin:0;padding:14px 16px;border:1px dashed var(--line);border-radius:var(--r-card);font-size:14px;color:var(--dim)}
.myag-old{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:10px 14px;font-size:14px}
.myag-old .ar-name{font-weight:600}
.myag-old .myag-oldwhy{color:var(--dim);flex:1 1 16em;min-width:0}
.sheet .problem:empty{display:none}
@media (max-width:640px){
  .myag-tools{grid-template-columns:minmax(0,1fr)}
  .myag-tools .myag-sum{flex-basis:100%;padding-left:52px}
}
`;
// Adds MYAGENTS_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'myagents-css'; s.textContent = MYAGENTS_CSS; document.head.append(s); })();

// The last GET /api/custom/agents answer and when it was read.
let customAgentsData = null, customAgentsAt = 0;
// Reads GET /api/custom/agents (again when fresh, or after 5 s). Returns {agents, unusable,
//   capabilities, templates, protocols, ...}; on failure the same shape, empty, with error.
async function customAgents(fresh){
  if (fresh || !customAgentsData || Date.now() - customAgentsAt > 5000) {
    let d;
    try { d = await api('/api/custom/agents'); } catch (e) { d = {error: String(e.message || e)}; }
    customAgentsData = {agents: [], unusable: [], capabilities: [], templates: [], protocols: [], ...(d || {})};
    customAgentsAt = Date.now();
  }
  return customAgentsData;
}
// Whether profile view p is a custom agent.
const isCustomAgent = p => !!p && (p.custom === true || /^ca-[0-9a-f]+$/.test(p.id || ''));
// A short confirmation, gone after a few seconds (held while hovered: toastLife); announced too.
function customNote(text){
  const t = el('div', 'toast'); t.setAttribute('role', 'status'); t.dataset.part = 'custom-note';
  t.append(el('div', 'tb', text)); const box = $('#toasts'); if (box) box.append(toastLife(t, 4000));
}
// Sends method m with JSON body b to /api path p. Returns the answer, or {ok: false, error} when the
//   server cannot be reached.
const customSend = (p, m, b) => api(p, {method: m, headers: {'Content-Type': 'application/json'},
  body: b === undefined ? undefined : JSON.stringify(b)}).catch(e => ({ok: false, error: String(e.message || e)}));
// The first problem of an answer as one sentence ('' when none).
const customWhy = r => { const x = r && (r.problems || [])[0];
  return sentence((typeof x === 'string' ? x : x && x.message) || (r && (r.error || r.message)) || ''); };
// The problems of an answer as [{field, message}] (a bare sentence has no field); `none` when it
//   names none.
const customProblems = (r, none) => { const ps = ((r && r.problems) || []).map(x => typeof x === 'string' ? {field: '', message: x} : x);
  return ps.length ? ps : [{field: '', message: (r && (r.error || r.message)) || none}]; };
// Every problem of an answer as sentences, joined ('' when none).
const customWhyAll = r => ((r && r.problems) || []).map(x => sentence(typeof x === 'string' ? x : x.message)).join(' ') || customWhy(r);
// Labels joined as words: "A", "A and B", "A, B and C".
const customAnd = xs => xs.length < 2 ? (xs[0] || '') : xs.slice(0, -1).join(', ') + ' and ' + xs[xs.length - 1];

// Which category the Agent profiles overview shows: 'builtin' (first, as on Workflows) or 'mine'
//   (remembered while the person moves around). Create, Duplicate and Import set it to 'mine'.
const myAgState = {tab: 'builtin'};

// New agent and Import beside the recommended-setup actions. Agents are made through Haskap,
//   never hand-built in a form: New agent opens a new conversation in which the person describes
//   the agent and Haskap proposes it to save (page/new_planner.js npStartAgent).
// Inputs: page is the overview, bar its actions row, rerender draws the page again; profiles is the current profile listing.
function myAgentsActions(page, bar, rerender, profiles){
  const make = el('button', 'ghost', 'New agent'); make.type = 'button'; make.id = 'agent-create';
  make.title = 'Describe the agent to Haskap in a new conversation; it makes the agent, and you save it.';
  make.onclick = () => { myAgState.tab = 'mine'; if (typeof npStartAgent === 'function') npStartAgent(); };
  const imp = el('button', 'ghost', 'Import'); imp.type = 'button'; imp.id = 'agent-import';
  imp.setAttribute('aria-label', 'Import an agent or a workflow from a file');
  imp.onclick = () => customImport(imp);
  bar.prepend(make, imp);
}

// The overview's two categories as tabs, in the order of the Workflows page: "Built-in agents"
//   (the built-in agents by group, as drawGroups draws them), then "My agents (n)". My agents
//   lists your agents (each a row like a built-in one), then the records Haskap cannot use (made
//   by an earlier build), each with Delete only. The arrow keys move between the tabs. The tabs
//   stand above the actions row, where the Workflows page has its tabs.
// Inputs: page is the overview; d is GET /api/agent-profiles; holder the built-in panel
//   (#agent-profiles), drawn by drawGroups(holder, profiles).
function myAgentsTabs(page, d, holder, drawGroups){
  const mineRows = d.profiles.filter(isCustomAgent), built = d.profiles.filter(p => !isCustomAgent(p));
  const tabs = el('div', 'tabs wf-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Agents');
  const mine = el('section', 'aprof-group'); mine.id = 'my-agents'; mine.dataset.part = 'profile-group';
  mine.setAttribute('role', 'tabpanel'); mine.setAttribute('aria-labelledby', 'agents-tab-mine');
  holder.setAttribute('role', 'tabpanel'); holder.setAttribute('aria-labelledby', 'agents-tab-builtin');
  const tab = (id, text) => { const b = el('button', null, text); b.type = 'button'; b.id = 'agents-tab-' + id; b.setAttribute('role', 'tab');
    b.setAttribute('aria-controls', id === 'mine' ? mine.id : holder.id); b.onclick = () => show(id); return b; };
  const count = el('span', 'tab-count', '(' + mineRows.length + ')'); count.id = 'agents-mine-count';
  const tb = tab('builtin', 'Built-in agents'), tm = tab('mine', 'My agents '); tm.append(count);
  tabs.append(tb, tm);
  tabs.addEventListener('keydown', e => { if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return; e.preventDefault();
    const to = myAgState.tab === 'mine' ? 'builtin' : 'mine'; show(to); document.getElementById('agents-tab-' + to).focus(); });
  // My agents: a row for each, then the records that cannot be used.
  const h = el('h3', 'sr-only', 'My agents'); h.id = 'aprof-group-my-agents';
  const ul = el('ul', 'aprows'); ul.id = 'my-agents-list'; ul.setAttribute('aria-labelledby', h.id);
  for (const p of mineRows) ul.append(profileRow(p, d.setting_choices));
  const empty = el('p', 'myag-empty', 'No agents of yours yet. Create one, duplicate a built-in agent, or import a file.'); empty.id = 'my-agents-empty';
  mine.append(h, ul, empty);
  // Records Haskap cannot use: an earlier build's agents, damaged files. Delete only. (The store
  // was read with the listing, renderProfilesPage.)
  const old = ((customAgentsData || {}).unusable || []).filter(u => u.kind !== 'unusable');
  for (const u of old) {
    const li = el('li'); const row = el('div', 'myag-old'); row.id = 'agent-old-' + (u.id || u.file || '').replace(/[^A-Za-z0-9_-]/g, '-'); row.dataset.part = 'agent-unusable';
    const earlier = u.kind === 'unsupported';
    row.append(el('span', 'ar-name', u.name || u.id || u.file || 'An agent'),
      el('span', 'myag-oldwhy', earlier ? 'Made by an earlier build: recreate it.' : sentence(u.message || 'It cannot be read.')));
    const del = el('button', 'ghost small', 'Delete'); del.type = 'button'; del.dataset.part = 'agent-unusable-delete';
    del.setAttribute('aria-label', 'Delete ' + (u.name || u.id || 'this agent'));
    // A damaged file is deleted by its kept-aside file name, an earlier build's record by its id.
    const key = u.kind === 'damaged' ? (u.file || u.id) : (u.id || u.file);
    del.onclick = () => customDeleteDialog('agent', key, u.name || u.id || 'This agent');
    row.append(del); li.append(row); ul.append(li);
  }
  ul.hidden = !(mineRows.length + old.length); empty.hidden = !!(mineRows.length + old.length);
  count.textContent = '(' + (mineRows.length + old.length) + ')';
  // Shows tab id ('builtin' or 'mine').
  const show = id => { myAgState.tab = id;
    tb.setAttribute('aria-selected', String(id === 'builtin')); tm.setAttribute('aria-selected', String(id === 'mine'));
    tb.tabIndex = id === 'builtin' ? 0 : -1; tm.tabIndex = id === 'mine' ? 0 : -1;
    holder.hidden = id !== 'builtin'; mine.hidden = id !== 'mine'; };
  drawGroups(holder, built);
  // The tabs above the actions row (and the setup notice that belongs to it), as on Workflows.
  (page.querySelector('#defaults-notice') || page.querySelector('#profiles-actions') || holder).before(tabs);
  holder.after(mine);
  show(myAgState.tab);
}

// A labelled field: label, control and an error line the control is described by. Returns the box.
function customField(label, control, errId){
  const f = el('div', 'field'); const l = el('label', null, label); l.htmlFor = control.id;
  const err = el('span', 'field-error'); err.id = errId; err.setAttribute('aria-live', 'polite');
  control.setAttribute('aria-describedby', [control.getAttribute('aria-describedby'), errId].filter(Boolean).join(' '));
  f.append(l, control, err); return f;
}
// Clears every field error inside box.
function customClearErrors(box){
  for (const e of box.querySelectorAll('.field-error')) e.textContent = '';
  for (const e of box.querySelectorAll('[aria-invalid]')) e.removeAttribute('aria-invalid');
}
// Shows problems ({field, message}) at their fields (#<prefix>-<field>-err, dots as dashes); the rest
//   in the box's status line. Focuses the first field with a problem. Returns false.
function customShowErrors(box, prefix, problems){
  const rest = []; let first = null;
  for (const x of problems || []) {
    const key = String(x.field || '').replace(/[.[\]]+/g, '-').replace(/-$/, '');
    const err = key && document.getElementById(prefix + '-' + key + '-err');
    if (err) { err.textContent = sentence(x.message); const c = document.getElementById(prefix + '-' + key);
      if (c) { c.setAttribute('aria-invalid', 'true'); first = first || c; }
      // A problem inside a closed section opens it.
      const d = err.closest('details'); if (d) d.open = true; }
    else rest.push(sentence(x.message));
  }
  const st = box.querySelector('[role=status]');
  if (st) st.textContent = rest.length ? 'Not saved: ' + rest.join(' ') : 'Not saved. See the fields marked above.';
  if (first) first.focus();
  return false;
}

// A custom agent's row tag on the overview: Disabled, or Cannot be used with its reason. Null for a
//   built-in agent or a usable one.
function customRowTag(p){
  if (!isCustomAgent(p)) return null;
  if (p.enabled === false) { const t = el('span', 'myag-chip', 'Disabled'); t.dataset.part = 'custom-row-state'; return t; }
  if (p.usable === false) { const t = el('span', 'myag-chip bad', 'Cannot be used'); t.title = (p.problems || []).map(sentence).join(' '); t.dataset.part = 'custom-row-state'; return t; }
  return null;
}

// The line under an agent's name in its editor: a built-in agent's purpose; for a custom agent
//   "Your agent", the built-in agent it was made from (provenance only: it grants nothing) and
//   whether it is disabled.
function agentLead(p){
  if (!isCustomAgent(p)) return p.purpose;
  const a = ((customAgentsData || {}).agents || []).find(x => x.id === p.id) || {};
  const t = ((customAgentsData || {}).templates || []).find(x => x.id === (p.template || a.template));
  return 'Your agent' + (t ? ', made from ' + t.name : '') + (p.enabled === false ? '. Disabled: no new run uses it.' : '.');
}

// The editor's actions beside the name: Duplicate for a built-in agent; for a custom agent a ⋯ menu
//   with Duplicate, Disable or Enable, Export and Delete. Returns the element.
function agentEditorActions(p){
  const box = el('span', 'myag-acts'); box.style.marginLeft = 'auto';
  // Copies agent p into My agents: a built-in becomes a new custom agent with its job and tools
  // (its saved models copied); the built-in itself is unchanged. Opens the copy.
  const dup = async () => {
    const r = isCustomAgent(p) ? await customSend('/api/custom/agents/' + encodeURIComponent(p.id) + '/duplicate', 'POST', {})
      : await customSend('/api/agent-profiles/' + encodeURIComponent(p.id) + '/duplicate', 'POST', {});
    if (!r.ok || !r.agent) { customNote('Not copied: ' + (customWhy(r) || 'try again.')); return; }
    customAgentsData = null; myAgState.tab = 'mine';
    customNote(r.agent.name + ' made in My agents.' + (isCustomAgent(p) ? '' : ' The built-in ' + p.name + ' is unchanged.'));
    open('profiles', '', r.agent.id);
  };
  if (!isCustomAgent(p)) {
    const b = el('button', 'ghost small', 'Duplicate'); b.type = 'button'; b.id = 'aprof-duplicate-' + p.id;
    b.setAttribute('aria-label', 'Duplicate ' + p.name + ' as your own agent'); b.onclick = dup;
    box.append(b); return box;
  }
  const on = p.enabled !== false;
  const items = () => [
    {id: 'agent-menu-duplicate', label: 'Duplicate', run: dup},
    {id: 'agent-menu-enable', label: on ? 'Disable' : 'Enable', run: async () => {
      const r = await customSend('/api/custom/agents/' + encodeURIComponent(p.id) + '/' + (on ? 'disable' : 'enable'), 'POST', {});
      if (!r.ok) { customNote((on ? 'Not disabled: ' : 'Not enabled: ') + (customWhy(r) || 'try again.')); return; }
      customAgentsData = null; customNote(on ? p.name + ' is disabled. Runs that started with it are not changed.' : p.name + ' is enabled.'); render(); }},
    {id: 'agent-menu-export', label: 'Export', run: () => customExport({agent: p.id}, p.name)},
    {id: 'agent-menu-delete', label: 'Delete', danger: true, run: () => customDeleteDialog('agent', p.id, p.name)}];
  box.append(moreButton('aprof-more-' + p.id, 'More for ' + p.name, items));
  return box;
}

// Asks before deleting custom agent or workflow id (kind 'agent' or 'workflow'), then deletes it
//   (DELETE /api/custom/<kind>s/<id>). A refusal (a workflow uses the agent) is said in the dialog.
function customDeleteDialog(kind, id, name){
  // Mirrors the conversation-delete confirm (page/trash.js deleteConversation): the same sheet,
  // marked delete-dialog, a del-why line, and a filled-red "primary danger" Delete with a
  // "Deleting…" busy state and Cancel.
  const {wrap, body, foot, close} = sheet(kind === 'agent' ? 'Delete this agent?' : 'Delete this workflow?', 'delete-sheet');
  wrap.dataset.part = 'delete-dialog';
  body.append(el('p', 'del-why', '“' + name + '” is deleted from this computer. You cannot undo this. Runs that used it keep their own copy.'));
  const why = el('p', 'problem'); why.id = 'custom-delete-why'; why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.id = 'custom-delete-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', 'Delete'); del.type = 'button'; del.id = 'custom-delete-confirm';
  del.onclick = async () => {
    del.disabled = true; cancel.disabled = true; del.textContent = 'Deleting…';
    const r = await customSend('/api/custom/' + kind + 's/' + encodeURIComponent(id), 'DELETE');
    if (!r.ok) { del.disabled = false; cancel.disabled = false; del.textContent = 'Delete'; why.textContent = customWhy(r) || 'Not deleted.'; return; }
    close(); customAgentsData = null; if (typeof myWorkflowsData !== 'undefined') myWorkflowsData = null;
    customNote(name + ' deleted.');
    if (kind === 'agent') { myAgState.tab = 'mine'; if (view.kind === 'profiles' && !view.tab) render(); else open('profiles'); }
  };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}

// Export: asks POST /api/custom/export for the file of {agent: id} or {workflow: id}, shows it, and
//   saves it to the browser's downloads with Download. The file never holds model choices, keys,
//   sign-ins, Web search, project context or any authorization (the server leaves them out).
async function customExport(what, name){
  const r = await customSend('/api/custom/export', 'POST', what);
  if (!r.ok || !r.file) { customNote('Not exported: ' + (customWhy(r) || 'try again.')); return; }
  const fileName = r.filename || r.name || 'haskap-export.json';
  const {body, foot, close} = sheet('Export ' + name);
  body.append(el('p', null, 'The file holds the structure and your words only. Model choices, keys, sign-ins, Web search, project context and authorizations are not in it.'));
  const pre = el('pre', 'myag-pre', JSON.stringify(r.file, null, 2)); pre.id = 'custom-export-file'; pre.tabIndex = 0;
  pre.setAttribute('aria-label', 'The exported file');
  body.append(pre);
  const cancel = el('button', null, 'Close'); cancel.type = 'button'; cancel.onclick = close;
  const dl = el('button', 'primary', 'Download'); dl.type = 'button'; dl.id = 'custom-export-download';
  dl.onclick = () => {
    const blob = new Blob([JSON.stringify(r.file, null, 2) + '\n'], {type: 'application/json'});
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = fileName; document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    close(); customNote('Sent to your browser as ' + a.download + '.');
  };
  foot.append(cancel, dl);
}

// Import: reads a file the person picks (JSON, at most 256 KB), asks POST /api/custom/import for its
//   preview (what each agent can do; nothing written), then imports it on Import and opens what was
//   made. An imported item has no model, Web search Off, project context Off and neither Web access
//   Downloads set to Package registries until the person changes them. A refused file says why, and nothing is
//   written.
function customImport(trigger){
  const input = el('input'); input.type = 'file'; input.accept = 'application/json,.json'; input.hidden = true;
  input.id = 'custom-import-file'; document.body.append(input);
  input.onchange = async () => {
    const f = input.files && input.files[0]; input.remove();
    if (!f) return;
    if (f.size > 256 * 1024) { customNote('Not imported: the file is larger than 256 KB.'); return; }
    let file;
    try { file = JSON.parse(await f.text()); } catch (e) { customNote('Not imported: the file is not JSON.'); return; }
    await customImportFile(file, trigger);
  };
  input.click();
}
// The preview and Import of parsed file contents (customImport). Exposed for the keyboard-free tests.
async function customImportFile(file, trigger){
  const r = await customSend('/api/custom/import', 'POST', {file, confirm: false});
  const {body, foot, close} = sheet('Import');
  const why = el('p', 'problem'); why.id = 'custom-import-why'; why.setAttribute('role', 'alert');
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = close;
  if (!r.ok || !r.preview) {
    body.append(el('p', null, 'This file cannot be imported. Nothing was written.'), why);
    why.textContent = customWhyAll(r);
    foot.append(cancel); return;
  }
  const pv = r.preview;
  body.append(el('p', null, (pv.kind === 'agent' ? 'Agent: ' : 'Workflow: ') + pv.name));
  if ((pv.agents || []).length) {
    const ul = el('ul', 'myag-preview'); ul.id = 'custom-import-agents';
    // Each agent with the tools the file asks for (it gets them only once you save it in its editor).
    for (const a of pv.agents) { const li = el('li'); const can = (a.can || a.capabilities || []).map(x => String(x).replace(/\.$/, ''));
      li.append(el('b', null, a.name), can.length ? ': ' + customAnd(can) + '.' : '.'); ul.append(li); }
    body.append(ul);
  }
  // What an import never brings is said by the server's lines, once.
  for (const x of pv.lines || []) body.append(el('p', 'dim', sentence(x)));
  body.append(why);
  const go = el('button', 'primary', 'Import'); go.type = 'button'; go.id = 'custom-import-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const done = await customSend('/api/custom/import', 'POST', {file, confirm: true});
    if (!done.ok) { go.disabled = false; why.textContent = customWhyAll(done) || 'Not imported.'; return; }
    close(); customAgentsData = null; if (typeof myWorkflowsData !== 'undefined') myWorkflowsData = null;
    const agent = done.agent || ((done.agents || [])[0] && typeof done.agents[0] === 'object' ? done.agents[0] : null);
    const aid = agent ? agent.id : typeof (done.agents || [])[0] === 'string' ? done.agents[0] : '';
    customNote(((done.workflow || agent || {}).name || 'The file') + ' imported.');
    if (aid) { myAgState.tab = 'mine'; open('profiles', '', aid); }
  };
  foot.append(cancel, go);
  void trigger;
}

// A custom agent's parts in its editor, in the editor's draft (saved first by the editor's Save,
//   PUT /api/custom/agents/<id>, and undone by its Cancel). Above the models: one note, its job
//   (Name, Short description, Purpose, Instructions, each text
//   field with one line on what reads it), its tools by function (a switch each, with what else
//   it needs and what is missing on this computer), where it can work and what holds it. After the models
//   (box.more, placed by the editor): More, with its expected inputs and outputs and its limits
//   per call. Turning a tool on turns on the tools it needs, turning one off turns off the tools
//   that need it, and one line says so. Where it can work, what holds it and what its saved
//   models cannot do for it (under the Models heading, e.g. a model that cannot read images is
//   skipped) are the server's answer for the saved agent; with other tools chosen they wait for Save.
// Inputs: p is the agent's profile view; onChange is called on every edit.
// Returns: the element, extended with more (the element for after the models), dirty(), reset(),
//   save() (resolves to {ok} or {ok: false, problems}), reread() (reads the server's answer again
//   after the models are saved) and ready (a promise resolved when drawn).
function customAgentDetails(p, onChange, settingChoices){
  const box = el('div', 'myag-det'); box.id = 'agent-details-' + p.id; box.dataset.part = 'custom-agent-details';
  // The fields, then the heading of the models below them (the editor's own picker).
  const form = el('div', 'myag-det'); const models = el('h4', 'myag-k', 'Models'); models.id = 'agent-models-h-' + p.id;
  // What its saved models cannot do for it (the server's chain_notes), once, above the models.
  const notes = el('div', 'myag-chain'); notes.id = 'agent-' + p.id + '-chain-notes'; notes.dataset.part = 'custom-agent-chain-notes';
  notes.setAttribute('aria-live', 'polite');
  box.append(form, models, notes);
  // More, after the models: folded unless something in it is set. Its fields are drawn again with
  // the rest; extra keeps what the editor puts there (Context management).
  const moreBox = el('div', 'myag-det'); moreBox.id = 'agent-more-box-' + p.id; box.more = moreBox;
  const more = el('details'); more.id = 'agent-' + p.id + '-more'; more.append(el('summary', null, 'More: inputs, outputs, limits and context'));
  const moreFields = el('div', 'myag-more'), extra = el('div', 'myag-more'); extra.dataset.part = 'custom-agent-more-extra';
  more.append(moreFields, extra); moreBox.append(more); box.moreExtra = extra;
  let saved = null, now = null, a = null, caps = [], kinds = [];
  const pre = 'agent-' + p.id;
  box.dirty = () => !!saved && (JSON.stringify(customRecordOf(now)) !== JSON.stringify(customRecordOf(saved)) || now.web_search !== saved.web_search);
  box.reset = () => { if (saved) { now = JSON.parse(JSON.stringify(saved)); draw(); } };
  box.save = async () => {
    if (!box.dirty()) return {ok: true};
    customClearErrors(box); customClearErrors(moreBox);
    if (!String(now.name || '').trim()) { customShowErrors(box, pre, [{field: 'name', message: 'Give the agent a name.'}]); return {ok: false, shown: true}; }
    const recordDirty = JSON.stringify(customRecordOf(now)) !== JSON.stringify(customRecordOf(saved));
    const r = recordDirty ? await customSend('/api/custom/agents/' + encodeURIComponent(p.id), 'PUT', customRecordOf(now)) : {ok: true};
    if (!r.ok) { const ps = customProblems(r, 'Not saved.');
      customShowErrors(box, pre, ps); return {ok: false, shown: ps.some(x => x.field && document.getElementById(pre + '-' + String(x.field).replace(/[.[\]]+/g, '-').replace(/-$/, '') + '-err')), error: customWhyAll(r)}; }
    const web = now.web_search;
    if (web !== saved.web_search) {
      const wr = await post('/api/web-search/profile', {profile: p.id, mode: web}).catch(e => ({ok: false, error: String(e)}));
      if (!wr.ok) return {ok: false, error: 'Web search not saved: ' + sentence(wr.error || 'try again')};
      p.web_search = {...(p.web_search || {}), mode: web};
    }
    a = r.agent || a; saved = JSON.parse(JSON.stringify(a)); now = JSON.parse(JSON.stringify(saved));
    saved.web_search = web; now.web_search = web; customAgentsData = null;
    const h = document.getElementById('aprof-h-' + p.id); if (h) h.textContent = saved.name;
    draw();
    return {ok: true};
  };
  // Reads the agent's server view again after its models are saved (they change what its models
  //   cannot do for it) and draws the editor again; the person's unsaved edits stay.
  box.reread = async () => {
    if (!a) return;
    const x = ((await customAgents(true)).agents || []).find(y => y.id === p.id);
    if (!x) return;
    for (const k of ['chain_notes', 'eligible_for', 'effective', 'usable', 'problems', 'reason']) a[k] = x[k];
    draw();
  };
  const capOf = id => caps.find(c => c.id === id) || {id, label: id};
  const sameCaps = () => JSON.stringify([...(now.capabilities || [])].sort()) === JSON.stringify([...(saved.capabilities || [])].sort());
  // Draws the fields from now.
  const draw = () => {
    form.textContent = ''; moreFields.textContent = '';
    const changed = () => { if (onChange) onChange(); };
    // A text field; help, when given, is one line under it on what the field affects.
    const text = (key, label, max, area, rows, help) => {
      const c = el(area ? 'textarea' : 'input'); c.id = pre + '-' + key; if (!area) c.type = 'text'; else c.rows = rows || 3;
      c.maxLength = max; c.value = now[key] || ''; c.autocomplete = 'off';
      c.oninput = () => { now[key] = c.value; changed(); };
      const f = customField(label, c, pre + '-' + key + '-err');
      if (help) { const h = el('span', 'myag-help', help); h.id = pre + '-' + key + '-help'; h.dataset.part = 'custom-agent-help';
        c.setAttribute('aria-describedby', h.id + ' ' + c.getAttribute('aria-describedby')); c.after(h); }
      return f;
    };
    // The one note: what decides what it may do, and that saving approves no spending.
    const note = el('p', 'myag-note', 'Its tools decide what it may do; its name and instructions never do. Saving never approves spending.');
    note.id = pre + '-note'; note.dataset.part = 'custom-agent-note';
    form.append(note);
    if (a.usable === false && (a.problems || []).length) { const r = el('p', 'myag-reason', 'Cannot be used now: ' + a.problems.map(sentence).join(' ')); r.id = pre + '-unusable'; form.append(r); }
    // Its job. What reads each field: agent lists show the Short
    // description (harness.runtime.agent_profiles ProfileDef.description); Haskap
    // reads Purpose (Short description only when Purpose is empty:
    // harness.agents.spec.step_agents); the agent's prompt gets Purpose and Instructions
    // (harness.workflow.v4.custom_addition).
    const row = el('div', 'fields');
    row.append(text('name', 'Name', 60), text('description', 'Short description', 160, false, 0,
      'One line shown in agent lists and pickers.'));
    form.append(row,
      text('purpose', 'Purpose', 600, true, 2, 'How Haskap decides when to use this agent, and the job it is given.'),
      text('instructions', 'Instructions', 8000, true, 5, 'Added to this agent’s prompt for how it works. They never change its tools or permissions.'));
    const settingProfile = {...p, effective_settings: a.effective_settings || p.effective_settings,
      setting_defaults: a.setting_defaults || p.setting_defaults};
    for (const key of AGENT_SETTING_KEYS) if (agentSettingValue(a[key])) settingProfile[key] = a[key];
    form.append(agentSettingsForm(pre + '-settings', now, settingProfile, changed,
      {setting_choices: settingChoices || (customAgentsData || {}).setting_choices, errorPrefix: pre}));
    // Its tools in the catalogue's groups and order (enforcement.CAPABILITY_GROUPS: Read,
    // Change, Run, Web, Project, See, Documents, CAD), each with its one-line summary.
    const th = el('h4', 'myag-k', 'Tools'); th.id = pre + '-tools-h';
    const also = el('p', 'myag-also'); also.id = pre + '-tools-also'; also.setAttribute('aria-live', 'polite');
    const tools = el('div', 'myag-tools'); tools.id = pre + '-tools'; tools.dataset.part = 'custom-agent-tools'; tools.setAttribute('aria-labelledby', th.id);
    const missing = (a.missing || []).map(m => typeof m === 'string' ? {capability: '', message: m} : m);
    const switches = new Map();
    // Sets capability id on or off, with the ones it needs (on) or that need it (off).
    const setCap = (id, on) => {
      const have = new Set(now.capabilities || []), more = [];
      const add = x => { if (have.has(x)) return; have.add(x); if (x !== id) more.push(x); for (const r of capOf(x).requires || []) add(r); };
      const drop = x => { if (!have.has(x)) return; have.delete(x); if (x !== id) more.push(x);
        for (const c of caps) if ((c.requires || []).includes(x)) drop(c.id); };
      if (on) { have.delete(id); add(id); } else { have.add(id); drop(id); }
      now.capabilities = caps.map(c => c.id).filter(x => have.has(x));
      for (const [cid, sw] of switches) sw.setAttribute('aria-checked', String(have.has(cid)));
      const names = customAnd(more.map(x => capOf(x).label));
      also.textContent = !more.length ? '' : on ? names + (more.length > 1 ? ' are' : ' is') + ' on too: ' + capOf(id).label + ' needs ' + (more.length > 1 ? 'them.' : 'it.')
        : names + (more.length > 1 ? ' are' : ' is') + ' off too: ' + (more.length > 1 ? 'they need ' : 'it needs ') + capOf(id).label + '.';
      drawChecked(); changed();
    };
    const groups = [...new Set(caps.map(c => c.group))];
    for (const g of groups) {
      const gl = el('div', 'myag-g', g); gl.id = pre + '-group-' + g.toLowerCase().replace(/[^a-z0-9]+/g, '-');
      const cell = el('div', 'myag-sw'); cell.setAttribute('role', 'group'); cell.setAttribute('aria-labelledby', gl.id);
      for (const c of caps.filter(x => x.group === g)) {
        const line = el('div', 'myag-cap'); line.dataset.capability = c.id;
        const sw = customSwitch(pre + '-cap-' + c.id, c.label, (now.capabilities || []).includes(c.id), v => setCap(c.id, v));
        switches.set(c.id, sw);
        // Its catalogue summary and what it needs besides Read files (that one is said once, under
        // the heading).
        const sum = el('span', 'myag-sum'); sum.id = pre + '-cap-' + c.id + '-sum';
        const said = el('span', null, c.summary || ''); said.dataset.part = 'custom-agent-summary'; sum.append(said);
        const needs = (c.requires || []).filter(r => r !== 'read_files');
        if (needs.length) { const w = el('span', 'myag-need', ' Needs ' + customAnd(needs.map(r => capOf(r).label)) + '.'); w.dataset.part = 'custom-agent-needs'; sum.append(w); }
        sw.setAttribute('aria-describedby', sum.id);
        line.append(sw, sum);
        for (const m of missing.filter(x => x.capability === c.id)) { const w = el('span', 'myag-miss', sentence(m.message)); w.dataset.part = 'custom-agent-missing'; line.append(w); }
        line.append(customErr(pre + '-capabilities-' + c.id + '-err'));
        cell.append(line);
      }
      tools.append(gl, cell);
    }
    // The prerequisite most tools share, said once.
    const base = capOf('read_files'), shared = caps.some(c => (c.requires || []).includes('read_files'));
    const need1 = el('p', 'myag-hint', shared ? 'Tools that use its files need ' + base.label + '. Turning a tool on turns on what it needs.' : '');
    need1.id = pre + '-tools-needs'; need1.dataset.part = 'custom-agent-needs-shared';
    form.append(th, need1, tools, also, customErr(pre + '-capabilities-err'));
    for (const m of missing.filter(x => !x.capability || !switches.has(x.capability))) {
      const w = el('p', 'myag-also', sentence(m.message)); w.style.color = 'var(--st-warning)'; w.dataset.part = 'custom-agent-missing'; form.append(w); }
    // Where it can work and what holds it: the server's answer for the saved tools.
    const checked = el('div', 'myag-det'); checked.id = pre + '-checked'; form.append(checked);
    const drawChecked = () => {
      checked.textContent = ''; notes.textContent = '';
      if (!sameCaps()) { checked.append(el('p', 'myag-hint', 'Where it can work and what holds it are checked again when you save.')); return; }
      for (const n of a.chain_notes || []) { const w = el('p', 'myag-also', sentence(n)); w.dataset.part = 'custom-agent-chain-note'; notes.append(w); }
      const el4 = (a.eligible_for || []);
      if (el4.length) {
        const ok = el4.filter(x => x.ok), no = el4.filter(x => !x.ok);
        const w = el('p', 'myag-where'); w.id = pre + '-where'; w.dataset.part = 'custom-agent-where';
        w.append(el('b', null, 'Roles it can take: '), ok.length ? customAnd(ok.map(x => x.label || x.protocol)) + '.' : 'none yet. Give it the tools a step needs.');
        checked.append(w);
        if (no.length) { const det = el('details'); det.id = pre + '-where-not'; det.append(el('summary', null, 'Why not ' + (no.length === 1 ? (no[0].label || no[0].protocol) : 'the other ' + no.length)));
          const ul = el('ul'); for (const x of no) { const li = el('li'); li.append(el('b', null, (x.label || x.protocol) + ': '), sentence(x.why || 'not eligible')); ul.append(li); }
          det.append(ul); checked.append(det); }
      }
      const rs = ((a.effective || {}).restrictions) || [];
      if (rs.length) {
        const off = rs.filter(x => x.enforced === false).length, on = rs.length - off;
        const det = el('details'); det.id = pre + '-holds'; det.dataset.part = 'custom-agent-holds';
        det.append(el('summary', null, 'What holds it: ' + on + (on === 1 ? ' limit' : ' limits') + ' enforced' + (off ? ', ' + off + ' not enforced' : '')));
        const ul = el('ul');
        for (const x of rs) { const li = el('li', x.enforced === false ? 'myag-off' : null); li.append(sentence(x.what));
          if (x.enforced === false) li.append(' ', el('b', null, 'Not enforced.'));
          if (x.by) li.append(' ', el('span', 'dim', '(' + String(x.by).replace(/\.$/, '') + ')')); ul.append(li); }
        det.append(ul); checked.append(det);
      }
    };
    drawChecked();
    // More: inputs, outputs and limits.
    if (!more.open) more.open = !!((now.inputs || []).length || (now.outputs || []).length || now.inputs_note || now.outputs_note || Object.values(now.limits || {}).some(Boolean));
    const inner = moreFields;
    const refs = (key, list) => v => { const old = new Map((now[key] || []).map(x => [x.kind, x]));
      now[key] = v.map(k => old.get(k) || {kind: k, required: true}); changed(); };
    inner.append(el('p', 'myag-hint', 'With none chosen, it uses what its step gives it and makes what its step asks for.'));
    inner.append(customChips(pre + '-inputs', 'Expected inputs', kinds, (now.inputs || []).map(x => x.kind || x), refs('inputs')),
      text('inputs_note', 'About its inputs', 400),
      customChips(pre + '-outputs', 'Expected outputs', kinds.filter(k => !k.haskap_only && k.carrier !== 'task'), (now.outputs || []).map(x => x.kind || x), refs('outputs')),
      text('outputs_note', 'About its outputs', 400));
    const lim = el('div', 'myag-limits'); const max = ((a.effective || {}).limits || {}).max || a.limits_max || {};
    for (const [k, label, unit] of [['requests_per_call', 'Requests per call', ''], ['timeout_minutes', 'Time per call', ' minutes']]) {
      const c = el('input'); c.type = 'number'; c.id = pre + '-limits-' + k; c.min = 1; if (max[k]) c.max = max[k]; c.step = 1; c.inputMode = 'numeric';
      c.value = (now.limits || {})[k] || ''; c.placeholder = max[k] ? String(max[k]) : 'Default';
      c.oninput = () => { const v = parseInt(c.value, 10); now.limits = {requests_per_call: null, timeout_minutes: null, ...(now.limits || {}), [k]: v > 0 ? v : null}; changed(); };
      const f = customField(label + (unit ? ' (' + unit.trim() + ')' : ''), c, pre + '-limits-' + k + '-err');
      if (max[k]) f.append(el('span', 'myag-hint', 'Up to ' + max[k] + '. Empty: the most its step allows.'));
      lim.append(f);
    }
    inner.append(lim);
  };
  // Fills the editor from d (GET /api/custom/agents) and w (GET /api/custom/workflows: the artifact
  //   kinds, as workflows name them; Haskap-made ones are never an agent's output).
  const fill = (d, w) => {
    a = (d.agents || []).find(x => x.id === p.id);
    if (!a) { form.append(el('p', 'problem', 'The details of this agent could not be read' + (d.error ? ': ' + sentence(d.error) : '.'))); return; }
    caps = d.capabilities || [];
    kinds = (((w || {}).step_options || {}).kinds || d.kinds || d.artifacts || []).filter(k => k.id !== 'task');
    saved = JSON.parse(JSON.stringify(a)); now = JSON.parse(JSON.stringify(a));
    saved.web_search = agentSettingValue(p.web_search) || 'auto'; now.web_search = saved.web_search; draw();
    const lead = document.querySelector('#agent-profile-' + CSS.escape(p.id) + ' .aprof-purpose');
    if (lead) lead.textContent = agentLead({...p, template: a.template});
  };
  // Read just before the editor was drawn (renderProfilesPage): drawn at once, so nothing below
  //   it moves after it is on screen.
  const fresh = customAgentsData && Date.now() - customAgentsAt < 5000 && (customAgentsData.agents || []).some(x => x.id === p.id)
    && typeof myWorkflowsData !== 'undefined' && myWorkflowsData;
  if (fresh) { fill(customAgentsData, myWorkflowsData); box.ready = Promise.resolve(); }
  else box.ready = Promise.all([customAgents(true), typeof myWorkflows === 'function' ? myWorkflows(true).catch(() => ({})) : {}]).then(([d, w]) => fill(d, w));
  return box;
}
// The fields of a custom agent record the editor sends (and compares), in a fixed order.
function customRecordOf(a){
  if (!a) return null;
  const keys = ['name', 'description', 'purpose', 'instructions', 'capabilities', 'communication', 'interrupts', 'inputs', 'inputs_note', 'outputs', 'outputs_note', 'limits'];
  const out = Object.fromEntries(keys.map(k => [k, a[k] === undefined ? null : a[k]]));
  for (const k of ['communication', 'interrupts']) if (out[k] == null || typeof out[k] === 'object') out[k] = agentSettingValue(out[k]);
  if (Array.isArray(out.capabilities)) out.capabilities = [...out.capabilities].sort();
  return out;
}
// An error line with id. Returns it.
function customErr(id){ const e = el('span', 'field-error'); e.id = id; e.setAttribute('aria-live', 'polite'); return e; }
// A switch (role=switch) with id and label, on or off, calling onPick(newValue). Returns the button.
function customSwitch(id, label, on, onPick){
  const b = el('button', 'switch'); b.type = 'button'; b.id = id; b.setAttribute('role', 'switch'); b.setAttribute('aria-checked', String(!!on));
  const track = el('span', 'switch-track'); track.setAttribute('aria-hidden', 'true'); track.append(el('span', 'switch-thumb'));
  b.append(track, el('span', 'switch-label', label));
  b.onclick = () => { const v = b.getAttribute('aria-checked') !== 'true'; b.setAttribute('aria-checked', String(v)); onPick(v); };
  return b;
}
// A small information icon button with an anchored popover holding `text`. The popover opens on
//   hover, keyboard focus, or a click/tap of the icon (clicking the icon never toggles anything
//   around it: the handler stops propagation and prevents default); it stays open while the pointer
//   is over the icon or the popover (no flicker), and is dismissed by Escape, by moving focus away,
//   or by a click outside. It is clamped to the viewport. Document-level listeners live only while
//   it is open, so repeated renders do not pile them up.
// Inputs: id is the icon's id (the popover is <id>-pop); label is the icon's accessible name.
// Returns: the icon button (append it beside the control it explains).
function infoIcon(id, label, text){
  const btn = el('button', 'info-icon'); btn.type = 'button'; btn.id = id;
  btn.setAttribute('aria-label', label); btn.textContent = 'i';
  const pop = el('div', 'info-pop'); pop.id = id + '-pop'; pop.setAttribute('role', 'tooltip');
  pop.hidden = true; pop.textContent = text; document.body.append(pop);
  btn.setAttribute('aria-describedby', pop.id); btn.setAttribute('aria-expanded', 'false');
  let overBtn = false, overPop = false, pinned = false;
  const place = () => {
    pop.style.visibility = 'hidden'; pop.hidden = false;
    const r = btn.getBoundingClientRect(), pw = pop.offsetWidth, ph = pop.offsetHeight;
    const left = Math.min(Math.max(8, r.left), window.innerWidth - pw - 8);
    let top = r.bottom + 6; if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - ph - 6);
    pop.style.left = left + 'px'; pop.style.top = top + 'px'; pop.style.visibility = '';
  };
  const onKey = e => { if (e.key === 'Escape' && !pop.hidden) { hide(); btn.focus(); } };
  const onDocClick = e => { if (!pop.hidden && e.target !== btn && !pop.contains(e.target)) hide(); };
  const show = () => { if (!pop.hidden && pop.style.visibility !== 'hidden') { place(); return; }
    place(); btn.setAttribute('aria-expanded', 'true');
    document.addEventListener('keydown', onKey); document.addEventListener('click', onDocClick, true); };
  function hide(){ pop.hidden = true; pinned = false; btn.setAttribute('aria-expanded', 'false');
    document.removeEventListener('keydown', onKey); document.removeEventListener('click', onDocClick, true); }
  const hideSoon = () => setTimeout(() => { if (!overBtn && !overPop && !pinned) hide(); }, 90);
  btn.addEventListener('mouseenter', () => { overBtn = true; show(); });
  btn.addEventListener('mouseleave', () => { overBtn = false; hideSoon(); });
  btn.addEventListener('focus', show);
  btn.addEventListener('blur', () => { if (!overPop) hide(); });
  btn.addEventListener('click', e => { e.preventDefault(); e.stopPropagation();
    pinned = !pinned; if (pinned) show(); else hide(); });
  pop.addEventListener('mouseenter', () => { overPop = true; });
  pop.addEventListener('mouseleave', () => { overPop = false; hideSoon(); });
  return btn;
}
// A group of checkbox chips (one per artifact kind {id, name}) with id and label; chosen are the
//   checked ids; onPick gets the new list. Returns the group.
function customChips(id, label, artifacts, chosen, onPick){
  const g = el('fieldset', 'field'); g.id = id; g.style.border = '0'; g.style.padding = '0'; g.style.margin = '0';
  const lg = el('legend', 'lab', label); g.append(lg);
  const row = el('div', 'myag-chips'); const pick = new Set(chosen);
  for (const a of artifacts) {
    const l = el('label'); const c = el('input'); c.type = 'checkbox'; c.id = id + '-' + a.id; c.value = a.id; c.checked = pick.has(a.id);
    if (a.description) l.title = a.description;
    c.onchange = () => { if (c.checked) pick.add(a.id); else pick.delete(a.id); onPick(artifacts.map(x => x.id).filter(x => pick.has(x))); };
    l.append(c, a.name); row.append(l);
  }
  g.append(row, customErr(id + '-err'));
  return g;
}

// ------------------------------------------------------------------ Agents and workflows
// The page the sidebar's "Agents and workflows" opens: tabs Agents (N) · Workflows (N), each a
//   grid of cards (its name, "By @haskap-oss" or "By @<your GitHub user>", what it does and its
//   model line); View agent (the mockup's A1: a centred pop-up with its name, its @handle under it
//   for one that joins conversations, what it does, then rows Runs (each catalog entry or skill
//   it runs, linked to its project), Model, Made by and Joins; a quiet footer with Change models
//   and, for an agent of the person's, Duplicate and Export); a workflow's View workflow (its
//   steps in order, Haskap's checks, what it delivers) and View graph (a wide pop-up, drawn by
//   page/graph.js); one split button at the top right: New agent ▾ (New workflow ▾ on the
//   Workflows tab), whose ▾ holds Import an agent, Export all agents, Apply recommended setup and
//   Restore previous models (on the Workflows tab: Import a workflow and Export all workflows,
//   POST /api/agents/import-workflows and export-workflows). Reads GET /api/agents/library
//   (harness.ui.agents_page).
const AW_CSS = `
.aw-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
.aw-head .tabs{margin:0}
.aw-split{display:inline-flex;position:relative}
.aw-split > button:first-child{border-top-right-radius:0;border-bottom-right-radius:0}
.aw-split > button.aw-more{border-top-left-radius:0;border-bottom-left-radius:0;border-left:1px solid color-mix(in srgb,var(--on-accent) 35%,transparent);padding:0 10px;min-width:0}
.aw-split > button{height:36px;min-height:36px;margin:0}
.aw-split > button:first-child{padding:0 14px}
.aw-split > button.aw-more{width:34px;padding:0;display:grid;place-items:center}
.aw-more svg{width:12px;height:12px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;transition:transform .2s ease}
.aw-more[aria-expanded=true] svg{transform:rotate(180deg)}
.aw-menu{position:absolute;right:0;top:calc(100% + 6px);z-index:30;display:grid;min-width:230px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-md)}
.aw-menu button{justify-content:flex-start;text-align:left;border:0;background:transparent;min-height:36px;padding:0 12px;font-weight:400}
.aw-menu button:hover,.aw-menu button:focus-visible{background:var(--accent-soft)}
.aw-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(250px,100%),1fr));gap:12px;margin-top:14px}
.aw-card{display:flex;flex-direction:column;gap:6px;min-width:0;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:14px 16px}
.aw-card h3{margin:0;font-size:16px;overflow-wrap:anywhere}
.aw-card .aw-by{margin:0;font-size:12.5px;color:var(--link)}
.aw-card .aw-does{margin:0;font-size:13.5px;color:var(--ink);flex:1}
.aw-card .aw-model{margin:0;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.aw-card .aw-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:4px}
.aw-empty{color:var(--dim);margin:14px 0 0}
.modal.aw-doc .sheet{width:min(760px,100%)}
.aw-doc .aw-by{margin:0 0 6px;color:var(--dim);font-size:13px}
.aw-doc .aw-joins{margin:0 0 10px;padding:6px 10px;border-radius:var(--r-box);background:var(--accent-soft);color:var(--ink);font-size:13.5px}
.aw-doc .aw-row{display:grid;grid-template-columns:12em minmax(0,1fr);gap:4px 16px;padding:10px 0;border-top:1px solid var(--line-soft);min-width:0}
.aw-doc .aw-row > h4{margin:0;font-size:13px;font-weight:600;color:var(--dim)}
.aw-doc .aw-row > div{min-width:0;font-size:14px;overflow-wrap:anywhere}
.aw-doc .aw-row ul,.aw-doc .aw-row ol{margin:0;padding-left:18px;display:grid;gap:4px}
.aw-doc .aw-row details summary{cursor:pointer}
.aw-doc .aw-row details p{white-space:pre-wrap;margin:6px 0 0;font-size:13px}
.aw-doc .aw-kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;margin:0}
.aw-doc .aw-kv dt{color:var(--dim)} .aw-doc .aw-kv dd{margin:0}
.aw-doc .aw-tag{font-size:11.5px;color:var(--dim);margin-left:6px}
.modal.aw-graph .sheet{width:min(1200px,100%);height:min(82vh,900px);display:flex;flex-direction:column}
.modal.aw-graph .body{flex:1;min-height:0;display:flex}
.aw-graph-box{flex:1;min-height:320px;min-width:0;display:flex;flex-direction:column}
/* View agent, View workflow and View graph: the Catalog's pop-up (page/catalog.js), sized to what
   it holds: the name with Close beside it, who made it under it, no bar above or below. */
.modal.aw-pop .sheet{width:min(820px,100%);max-height:min(86vh,860px);max-height:min(86dvh,860px);border-radius:18px}
.modal.aw-pop.aw-graph .sheet{width:min(1240px,100%);height:min(86vh,900px);height:min(86dvh,900px)}
.aw-pop-head{display:flex;align-items:center;gap:12px;padding:18px 20px 0}
.modal.aw-pop .aw-pop-head h3{flex:1;min-width:0;padding:0;border:0;font-size:20px;overflow-wrap:anywhere}
.aw-pop-by{margin:0;padding:6px 20px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.modal.aw-pop .sheet>.body{padding:12px 20px 18px;gap:10px;min-height:0}
/* View agent (the mockup's A1): name with its @handle under it, what it does, rows; sized to them. */
.modal.aw-pop.aw-agent .sheet{width:min(560px,100%)}
.aw-agent .aw-pop-head{align-items:flex-start}
.aw-agent .aw-pop-title{flex:1;min-width:0;display:grid;gap:2px}
.modal.aw-pop.aw-agent .aw-pop-title h3{flex:none}
.aw-agent .aw-handle{font-family:var(--mono);font-size:13px;color:var(--dim)}
.modal.aw-pop.aw-agent .sheet>.body{padding-top:8px;gap:0}
.aw-agent .aw-desc{margin:0;font-size:15px;color:var(--ink);text-wrap:pretty}
.aw-agent .aw-facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:9px 22px;margin:18px 0 0;font-size:14px}
.aw-agent .aw-facts dt{color:var(--dim)}.aw-agent .aw-facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
.aw-agent .aw-run{display:block}.aw-agent .aw-run+.aw-run{margin-top:4px}
.aw-agent .aw-run .gh-mark{vertical-align:-2px;margin-right:7px}
.aw-agent .aw-run .dim{color:var(--dim);font-size:inherit}
.aw-agent .mono{font-family:var(--mono);font-size:13px}
.aw-agent .aw-acts2{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px;padding-top:12px;border-top:1px solid var(--line-soft)}
@media(max-width:620px){.aw-agent .aw-facts{gap:9px 16px}}
.modal.aw-pop .foot2:empty{display:none}
.aw-pop .aw-joins{margin:0;padding:0;background:none;border-radius:0;font-size:13px;color:var(--link)}
.aw-pop .aw-lead{margin:0;font-size:15.5px;color:var(--ink)}
.aw-pop .aw-instr summary{cursor:pointer;color:var(--dim);font-size:13.5px}
.aw-pop .aw-instr p{margin:8px 0 0;padding:4px 0 4px 12px;border-left:2px solid var(--accent-ring);white-space:pre-wrap;font-size:14px;color:var(--dim)}
.aw-pop .aw-row{grid-template-columns:190px minmax(0,1fr);gap:4px 18px;padding:12px 0}
.aw-pop .aw-row > h4{font-size:14px;color:var(--ink)}
.aw-pop .aw-row ul{list-style:none;padding:0;gap:6px}
.aw-pop .aw-row ul li > span.aw-what{display:block;color:var(--dim);font-size:13px}
.aw-pop .aw-row > div > p{margin:0}
.aw-pop .aw-row > div > .ghost{margin-top:6px}
.aw-pop .aw-acts2{display:flex;gap:8px;flex-wrap:wrap;border-top:1px solid var(--line-soft);padding-top:12px}
@media(max-width:620px){.modal.aw-pop{padding:12px}.aw-pop-head{padding:14px 14px 0}.aw-pop-by{padding:4px 14px 0}.modal.aw-pop .sheet>.body{padding:10px 14px 14px}}
@media(max-width:560px){.aw-doc .aw-row{grid-template-columns:minmax(0,1fr)}}
`;
(() => { const s = document.createElement('style'); s.id = 'aw-css'; s.textContent = AW_CSS; document.head.append(s); })();

const awState = {tab: 'agents', login: null};

// Returns: "@you" made the person's GitHub @handle when GitHub is connected.
function awBy(by){ return by === '@you' && awState.login ? '@' + awState.login : by; }

// A document row of a pop-up: its name on the left, what it holds on the right.
function awRow(title, ...kids){
  const r = el('section', 'aw-row'); const body = el('div'); body.append(...kids.filter(Boolean)); r.append(el('h4', null, title), body); return r;
}
function awList(items, ordered){ const l = el(ordered ? 'ol' : 'ul'); for (const x of items) { const li = el('li'); li.append(...(Array.isArray(x) ? x : [x])); l.append(li); } return l; }

// A View pop-up (as the Catalog's): sheet() with title and Close in one row, `by` under it, and
// no bar of buttons at its foot. Returns: sheet()'s {wrap, body, foot, close}.
function awPop(title, by, cls){
  const s = sheet(title, 'aw-doc aw-pop' + (cls ? ' ' + cls : ''));
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'aw-pop-head');
  h.replaceWith(head);
  const close = el('button', 'ghost small', 'Close'); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close);
  if (by) { const p = el('p', 'aw-pop-by', by); p.dataset.part = 'pop-by'; head.after(p); }
  return s;
}

// View agent (the mockup's A1): the centred pop-up of agent a: its name with its @handle under
// it (an agent that joins conversations), what it does, then rows: Runs (each catalog entry or
// skill it runs, with the GitHub mark and its name linked to its project at the pinned version,
// then what of it and its licence, dimmed; one line each), Model, Made by (" · version N" for an
// agent of the person's) and Joins (one that joins conversations). A quiet footer holds Change
// models (an agent whose models are set here) and, for an agent of the person's, Duplicate and
// Export.
function awViewAgent(a){
  const s = sheet(a.name, 'aw-doc aw-pop aw-agent');
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'aw-pop-head'), title = el('div', 'aw-pop-title');
  h.replaceWith(head); title.append(h);
  if (a.joins && a.handle) { const hd = el('span', 'aw-handle', '@' + a.handle); hd.dataset.part = 'agent-handle'; title.append(hd); }
  const close = el('button', 'ghost small', 'Close'); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(title, close);
  s.body.dataset.part = 'agent-doc';
  const does = el('p', 'aw-desc', a.does || 'Not said.'); does.dataset.part = 'agent-does'; s.body.append(does);
  const dl = el('dl', 'aw-facts'); dl.dataset.part = 'agent-facts';
  const row = (name, ...kids) => { dl.append(el('dt', null, name)); const dd = el('dd'); dd.append(...kids); dl.append(dd); return dd; };
  // Runs: one line per catalog entry or skill.
  const runs = (a.runs || []).map(r => {
    const line = el('span', 'aw-run');
    if (r.name) {
      const gh = typeof repoParts === 'function' && repoParts(r.repo).host === 'github.com';
      const link = el('a', null, r.name); link.href = r.pinned_url || r.repo; link.target = '_blank'; link.rel = 'noopener noreferrer';
      if (gh && typeof ghMark === 'function') line.append(ghMark('sm'));
      line.append(link);
    } else line.append(el('span', null, r.text || ''));
    if (r.detail) line.append(' ', el('span', 'dim', '· ' + r.detail));
    return line;
  });
  if (runs.length) row('Runs', ...runs).dataset.part = 'agent-runs';
  if (a.model) row('Model', a.model).dataset.part = 'agent-model';
  row('Made by', awBy(a.by) + (a.own && a.version ? ' · version ' + a.version : '')).dataset.part = 'agent-by';
  if (a.joins && a.handle) {
    const dd = row('Joins', 'Type ', el('span', 'mono', '@' + a.handle), ' in any conversation'); dd.dataset.part = 'agent-joins';
  }
  s.body.append(dl);
  // The actions it already had, in a quiet footer.
  const acts = el('div', 'aw-acts2'); acts.dataset.part = 'agent-actions';
  if (a.change) { const ch = el('button', 'ghost small', 'Change models'); ch.type = 'button'; ch.id = 'agent-change-models';
    ch.onclick = () => { s.close(); goHash(a.change); }; acts.append(ch); }
  if (a.own) {
    const dup = el('button', 'ghost small', 'Duplicate'); dup.type = 'button'; dup.id = 'agent-duplicate';
    const exp = el('button', 'ghost small', 'Export'); exp.type = 'button'; exp.id = 'agent-export';
    dup.onclick = async () => { dup.disabled = true; const r = await customSend('/api/custom/agents/' + encodeURIComponent(a.id) + '/duplicate', 'POST', {});
      dup.disabled = false; if (!r || r.ok === false) { customNote('Not duplicated: ' + (customWhy(r) || 'try again.')); return; } s.close(); render(); };
    exp.onclick = () => customExport({agent: a.id}, a.name);
    acts.append(dup, exp);
  }
  if (acts.children.length) s.body.append(acts);
  setTimeout(() => { if (s.wrap.isConnected) close.focus(); }, 0);
}

// "N entries and N agents" of workflow w's steps, or ''.
function awCounts(w){
  const n = (w.steps || []).length;
  return n ? n + (n === 1 ? ' step' : ' steps') : '';
}

// View workflow: workflow w as a document: its steps in order, Haskap's checks, what it delivers.
function awViewWorkflow(w){
  const s = awPop(w.name, ['By ' + awBy(w.by), awCounts(w)].filter(Boolean).join(' · ')); s.body.dataset.part = 'workflow-doc';
  if (w.does) s.body.append(el('p', 'aw-lead', w.does));
  s.body.append(awRow('Its steps, in order', w.steps.length ? awList(w.steps.map(x => [el('b', null, x.name), x.does ? el('span', 'aw-what', x.does) : '']), true) : el('p', 'dim', 'No steps.')));
  s.body.append(awRow('Haskap’s checks', awList(w.checks)));
  s.body.append(awRow('What it delivers', awList(w.delivers)));
}

// View graph: workflow w's graph in a wide pop-up.
function awViewGraph(w){
  const s = awPop(w.name, ['By ' + awBy(w.by), awCounts(w)].filter(Boolean).join(' · '), 'aw-graph');
  const box = el('div', 'aw-graph-box'); box.dataset.part = 'workflow-graph'; s.body.append(box);
  if (!w.graph || !window.HaskapGraph) { box.append(el('p', 'dim', 'Its graph cannot be drawn here.')); return; }
  // Fitted (fit): Fit's view once the pop-up has its size, and again whenever that changes.
  window.HaskapGraph.mountGraph(box, w.graph, {key: 'aw-graph-' + w.id, preview: true, remember: false, poll: false, fill: true, fit: true});
}

// One card: name, maker, what it does, model line, its View buttons.
function awCard(x, kind){
  const c = el('article', 'aw-card'); c.id = (kind === 'agent' ? 'agent-card-' : 'workflow-card-') + x.id; c.dataset.part = kind + '-card';
  c.append(el('h3', null, x.name), el('p', 'aw-by', 'By ' + awBy(x.by)), el('p', 'aw-does', x.does || ''));
  if (x.model) c.append(el('p', 'aw-model', x.model));
  const acts = el('div', 'aw-acts');
  const btn = (label, go, id) => { const b = el('button', 'ghost small', label); b.type = 'button'; b.onclick = go; if (id) b.dataset.part = id; acts.append(b); };
  if (kind === 'agent') btn('View agent', () => awViewAgent(x), 'view-agent');
  else { btn('View workflow', () => awViewWorkflow(x), 'view-workflow'); btn('View graph', () => awViewGraph(x), 'view-graph'); }
  c.append(acts); return c;
}

// The split button: its main part makes the thing with Haskap; ▾ holds the other actions.
function awSplit(page, rerender){
  const wrap = el('div', 'aw-split'); wrap.dataset.part = 'agents-new';
  const main = el('button', 'primary small'); main.type = 'button'; main.id = 'agents-new-main';
  const more = el('button', 'primary small aw-more'); more.type = 'button'; more.id = 'agents-new-more';
  more.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3"/></svg>';
  more.setAttribute('aria-haspopup', 'menu'); more.setAttribute('aria-expanded', 'false');
  const label = () => { const agents = awState.tab === 'agents'; main.textContent = agents ? 'New agent' : 'New workflow';
    more.setAttribute('aria-label', agents ? 'More agent actions' : 'More workflow actions'); };
  label();
  main.onclick = () => { if (awState.tab === 'agents') { if (typeof npStartAgent === 'function') npStartAgent(); } else open('none'); };
  // Apply recommended setup and Restore previous models (page/defaults.js), kept out of sight:
  // the menu presses them.
  const hidden = el('div'); hidden.hidden = true; page.append(hidden);
  if (typeof defaultsControl === 'function') defaultsControl(page, hidden, rerender);
  let menu = null;
  // It opens and closes with the menus' motion (page/00_menu_motion.js).
  const shut = () => { if (menu) { uiMenuClose(menu); menu = null; more.setAttribute('aria-expanded', 'false'); } };
  more.onclick = e => {
    if (uiMenuRepeat(e)) return;          // a double-click keeps it open
    if (menu) { shut(); return; }
    menu = el('div', 'aw-menu'); menu.setAttribute('role', 'menu'); menu.dataset.part = 'agents-menu';
    const item = (key, text, go, off) => { const b = el('button', null, text); b.type = 'button'; b.setAttribute('role', 'menuitem'); b.dataset.action = key;
      b.disabled = !!off; b.onclick = () => { shut(); go(); }; menu.append(b); return b; };
    if (awState.tab === 'agents') {
      item('import', 'Import an agent', () => customImport(more));
      item('export-all', 'Export all agents', awExportAll);
      const apply = hidden.querySelector('#defaults-apply'), restore = hidden.querySelector('#defaults-restore-open');
      item('apply', 'Apply recommended setup', () => apply && apply.click(), !apply || apply.disabled);
      item('restore', 'Restore previous models', () => restore && restore.click(), !restore || restore.disabled);
    } else {
      item('import-workflow', 'Import a workflow', () => awImportWorkflows(rerender));
      item('export-workflows', 'Export all workflows', awExportWorkflows);
    }
    wrap.append(menu); more.setAttribute('aria-expanded', 'true'); uiMenuOpen(menu, more);
    const first = menu.querySelector('button:not(:disabled)'); if (first) first.focus();
    menu.addEventListener('keydown', e => { if (e.key === 'Escape') { shut(); more.focus(); } });
  };
  document.addEventListener('mousedown', e => { if (menu && !wrap.contains(e.target)) shut(); }, true);
  wrap.append(main, more);
  return {el: wrap, label};
}

// Export all: every agent of yours, each a file to save.
async function awExportAll(){
  const r = await customSend('/api/agents/export-all', 'POST', {});
  const files = (r && r.files) || [];
  const s = sheet('Export all', 'aw-doc');
  if (!files.length) { s.body.append(el('p', null, 'You have no agents of your own to export yet.')); }
  else {
    s.body.append(el('p', null, 'Each file holds an agent’s structure and your words only. Model choices, keys, sign-ins and authorizations are not in it.'));
    const ul = el('ul');
    for (const f of files) {
      const a = el('a', null, f.name); a.download = f.name;
      a.href = URL.createObjectURL(new Blob([typeof f.file === 'string' ? f.file : JSON.stringify(f.file, null, 2)], {type: 'application/json'}));
      const li = el('li'); li.append(a); ul.append(li);
    }
    s.body.append(ul);
  }
  const close = el('button', 'primary', 'Close'); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// Export all workflows: the workflows the Workflows tab lists in one file
//   (POST /api/agents/export-workflows), without what a run sets, which it says it left out.
async function awExportWorkflows(){
  const r = await customSend('/api/agents/export-workflows', 'POST', {});
  const s = sheet('Export all workflows', 'aw-doc');
  const n = (((r || {}).file || {}).workflows || []).length;
  if (!r || r.ok === false || !r.file) s.body.append(el('p', 'problem', 'Not exported: ' + (customWhy(r) || 'try again.')));
  else if (!n) s.body.append(el('p', null, 'You have no workflows to export yet.'));
  else {
    s.body.append(el('p', null, (n === 1 ? 'One workflow' : n + ' workflows') + ' in one file: each one’s steps and checks. A run’s own settings (the models, machines and tests of its steps) and your project notes are not in it.'));
    for (const x of r.left_out || []) { const p = el('p', 'dim', 'Left out: ' + x + '.'); p.dataset.part = 'workflow-export-left-out'; s.body.append(p); }
    const a = el('a', null, r.name); a.download = r.name; a.id = 'workflows-export-download';
    a.href = URL.createObjectURL(new Blob([JSON.stringify(r.file, null, 2) + '\n'], {type: 'application/json'}));
    s.body.append(a);
  }
  const close = el('button', 'primary', 'Close'); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// Import a workflow: reads a workflows file the person picks (JSON, at most 256 KB), shows what
//   it holds and what is left out (POST /api/agents/import-workflows; nothing written), then
//   keeps them on Import and draws the page again with rerender.
function awImportWorkflows(rerender){
  const input = el('input'); input.type = 'file'; input.accept = 'application/json,.json'; input.hidden = true;
  input.id = 'workflows-import-file'; document.body.append(input);
  input.onchange = async () => {
    const f = input.files && input.files[0]; input.remove();
    if (!f) return;
    if (f.size > 256 * 1024) { customNote('Not imported: the file is larger than 256 KB.'); return; }
    let file;
    try { file = JSON.parse(await f.text()); } catch (e) { customNote('Not imported: the file is not JSON.'); return; }
    await awImportWorkflowsFile(file, rerender);
  };
  input.click();
}
// The preview and Import of a parsed workflows file (awImportWorkflows).
async function awImportWorkflowsFile(file, rerender){
  const r = await customSend('/api/agents/import-workflows', 'POST', {file, confirm: false});
  const s = sheet('Import a workflow', 'aw-doc');
  const why = el('p', 'problem'); why.id = 'workflows-import-why'; why.setAttribute('role', 'alert');
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
  if (!r || !r.ok || !r.preview) {
    s.body.append(el('p', null, 'This file cannot be imported. Nothing was written.'), why);
    why.textContent = customWhyAll(r) || 'It is not a workflows file.';
    s.foot.append(cancel); return;
  }
  const ul = el('ul'); ul.id = 'workflows-import-names';
  for (const n of r.preview.names || []) ul.append(el('li', null, n));
  s.body.append(ul);
  for (const x of r.preview.lines || []) s.body.append(el('p', 'dim', sentence(x)));
  s.body.append(why);
  const go = el('button', 'primary', 'Import'); go.type = 'button'; go.id = 'workflows-import-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const done = await customSend('/api/agents/import-workflows', 'POST', {file, confirm: true});
    if (!done || !done.ok) { go.disabled = false; why.textContent = customWhyAll(done) || 'Not imported.'; return; }
    s.close(); const n = (done.workflows || []).length;
    customNote((n === 1 ? done.workflows[0].name : n + ' workflows') + ' imported.');
    awState.tab = 'workflows'; if (typeof rerender === 'function') rerender(); else render();
  };
  s.foot.append(cancel, go);
}

// Draws Agents and workflows into page.
async function drawAgentsAndWorkflows(page, rerender){
  page.dataset.part = 'agents-and-workflows';
  const [lib, gh] = await Promise.all([api('/api/agents/library').catch(e => ({error: String(e.message || e)})),
    awState.login === null ? api('/api/github').catch(() => ({})) : Promise.resolve(null)]);
  if (gh) awState.login = gh.connected && gh.login ? gh.login : '';
  if (lib.error) { page.append(el('div', 'problem', 'Could not load the agents: ' + lib.error)); return; }
  const head = el('div', 'aw-head');
  const tabs = el('div', 'tabs wf-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Agents and workflows');
  const panels = {agents: el('div', 'aw-grid'), workflows: el('div', 'aw-grid')};
  panels.agents.id = 'aw-agents'; panels.workflows.id = 'aw-workflows';
  const split = awSplit(page, rerender);
  const tab = (id, text, n) => { const b = el('button', null, text + ' (' + n + ')'); b.type = 'button'; b.id = 'aw-tab-' + id;
    b.setAttribute('role', 'tab'); b.setAttribute('aria-controls', panels[id].id); b.onclick = () => show(id); tabs.append(b); return b; };
  const ta = tab('agents', 'Agents', lib.agents.length), tw = tab('workflows', 'Workflows', lib.workflows.length);
  const show = id => { awState.tab = id; ta.setAttribute('aria-selected', String(id === 'agents')); tw.setAttribute('aria-selected', String(id === 'workflows'));
    ta.tabIndex = id === 'agents' ? 0 : -1; tw.tabIndex = id === 'workflows' ? 0 : -1;
    panels.agents.hidden = id !== 'agents'; panels.workflows.hidden = id !== 'workflows'; split.label(); };
  tabs.addEventListener('keydown', e => { if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return; e.preventDefault();
    const to = awState.tab === 'agents' ? 'workflows' : 'agents'; show(to); document.getElementById('aw-tab-' + to).focus(); });
  head.append(tabs, split.el); page.append(head);
  for (const a of lib.agents) panels.agents.append(awCard(a, 'agent'));
  for (const w of lib.workflows) panels.workflows.append(awCard(w, 'workflow'));
  if (!lib.workflows.length) panels.workflows.append(el('p', 'aw-empty', 'No workflows yet. Ask Haskap for a plan: its workflow shows here.'));
  page.append(panels.agents, panels.workflows);
  show(awState.tab);
}
