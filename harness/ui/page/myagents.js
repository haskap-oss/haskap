// harness/ui/page/myagents.js
// Purpose: The two categories of Agent profiles ("Built-in agents" first, then "My agents"),
//   Create agent and Import, Duplicate of any agent, a custom agent's compact editor (its job, by
//   hand or drafted with Designer, its tools grouped by function, where it can work, what holds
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
// again. Only Draft with Designer, when the person asks for it, makes a model request: one, on
// Designer's subscription models (harness.workflow.drafting); its text is saved only by Save.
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
.myag-drafting{display:flex;flex-direction:column;gap:8px;align-items:flex-start}
.myag-draft{align-self:stretch;display:flex;flex-direction:column;gap:8px;border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px}
.myag-draft[hidden]{display:none}
.myag-draft-st{margin:0;font-size:13.5px}
.myag-draft-st:empty{display:none}
.myag-draft:is([data-state=no_model],[data-state=refused]) .myag-draft-st{color:var(--st-warning)}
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

// Create agent and Import beside the recommended-setup actions, and the compact form Create agent
//   opens in place (Name, Short description, Start from: Blank or a built-in agent, whose tools
//   it starts with). The new agent opens in its editor, in My agents.
// Inputs: page is the overview, bar its actions row, rerender draws the page again; profiles is the current profile listing.
function myAgentsActions(page, bar, rerender, profiles){
  const make = el('button', 'ghost', 'Create agent'); make.type = 'button'; make.id = 'agent-create';
  make.setAttribute('aria-expanded', 'false'); make.setAttribute('aria-controls', 'agent-create-form');
  const imp = el('button', 'ghost', 'Import'); imp.type = 'button'; imp.id = 'agent-import';
  imp.setAttribute('aria-label', 'Import an agent or a workflow from a file');
  imp.onclick = () => customImport(imp);
  bar.prepend(make, imp);
  const form = el('section', 'myag-new'); form.id = 'agent-create-form'; form.hidden = true; form.setAttribute('aria-labelledby', 'agent-create-h');
  bar.after(form);
  make.onclick = async () => {
    if (!form.hidden) { form.hidden = true; make.setAttribute('aria-expanded', 'false'); return; }
    form.hidden = false; make.setAttribute('aria-expanded', 'true'); form.textContent = 'Loading…';
    const d = await customAgents(true);
    form.textContent = '';
    const h = el('h3', null, 'Create agent'); h.id = 'agent-create-h';
    form.append(h);
    if (d.error) { form.append(el('p', 'problem', 'Agents cannot be created now: ' + sentence(d.error))); return; }
    const capName = new Map((d.capabilities || []).map(c => [c.id, c.label]));
    const from = el('select'); from.id = 'agent-new-template';
    from.append(new Option('Blank', ''));
    const g = el('optgroup'); g.label = 'A built-in agent';
    for (const t of d.templates || []) g.append(new Option(t.name, t.id));
    if (g.children.length) from.append(g);
    const does = el('p', 'myag-does'); does.id = 'agent-new-does';
    const defaults = (d.capabilities || []).filter(c => c.default).map(c => c.id);
    const chosen = () => (d.templates || []).find(x => x.id === from.value) || null;
    const newSettings = {web_search: '', communication: '', interrupts: ''};
    const settingControl = agentSettingsForm('agent-new-settings', newSettings, {setting_defaults: d.setting_defaults}, null,
      {setting_choices: d.setting_choices, errorPrefix: 'agent-new'});
    // What it starts with: the tools and profile defaults of the agent it starts from, or the defaults.
    const sayDoes = () => { const t = chosen(), caps = t ? t.capabilities || [] : defaults;
      does.textContent = 'Starts with ' + (caps.length ? customAnd(caps.map(c => capName.get(c) || c)) : 'no tools') + '. You can change its tools next.';
      const base = t && ((profiles || []).find(p => p.id === t.id) || t);
      settingControl.updateProfile(base || {setting_defaults: d.setting_defaults}); };
    from.onchange = sayDoes; from.setAttribute('aria-describedby', does.id);
    const name = el('input'); name.type = 'text'; name.id = 'agent-new-name'; name.maxLength = 60; name.autocomplete = 'off';
    const desc = el('input'); desc.type = 'text'; desc.id = 'agent-new-description'; desc.maxLength = 160; desc.autocomplete = 'off';
    const fields = el('div', 'fields');
    fields.append(customField('Name', name, 'agent-new-name-err'), customField('Short description', desc, 'agent-new-description-err'),
      customField('Start from', from, 'agent-new-template-err'));
    const go = el('button', 'primary', 'Create'); go.type = 'button'; go.id = 'agent-new-save';
    const no = el('button', 'ghost', 'Cancel'); no.type = 'button'; no.id = 'agent-new-cancel';
    const msg = el('span', 'aprof-status'); msg.setAttribute('role', 'status');
    const acts = el('div', 'myag-acts'); acts.append(go, no, msg);
    form.append(fields, does, settingControl, acts);
    sayDoes();
    no.onclick = () => { form.hidden = true; make.setAttribute('aria-expanded', 'false'); make.focus(); };
    go.onclick = async () => {
      customClearErrors(form);
      if (!name.value.trim()) return customShowErrors(form, 'agent-new', [{field: 'name', message: 'Give the agent a name.'}]);
      go.disabled = true; msg.textContent = 'Creating…';
      const t = chosen(), body = {name: name.value.trim(), description: desc.value.trim(),
        communication: newSettings.communication, interrupts: newSettings.interrupts};
      if (t) Object.assign(body, {template: t.id, capabilities: [...(t.capabilities || [])], purpose: t.purpose || ''});
      else body.capabilities = defaults;
      const r = await customSend('/api/custom/agents', 'POST', body);
      if (!r.ok || !r.agent) { go.disabled = false; msg.textContent = ''; return customShowErrors(form, 'agent-new', customProblems(r, 'Not created.')); }
      let webSaved = true;
      if (newSettings.web_search) {
        const wr = await post('/api/web-search/profile', {profile: r.agent.id, mode: newSettings.web_search}).catch(e => ({ok: false, error: String(e)}));
        webSaved = !!wr.ok;
      }
      go.disabled = false; customAgentsData = null; myAgState.tab = 'mine';
      customNote(r.agent.name + ' created. ' + (webSaved ? 'Choose its tools and models, then Save.' : 'Its Web search choice was not saved; choose it again in its editor.'));
      open('profiles', '', r.agent.id);
    };
    name.focus();
  };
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
    else { if (typeof myWfState !== 'undefined') myWfState.tab = 'mine'; open('workflows'); }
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
    if (done.workflow) { if (typeof myWfState !== 'undefined') myWfState.tab = 'mine'; open('workflows', '', done.workflow.id); }
    else if (aid) { myAgState.tab = 'mine'; open('profiles', '', aid); }
  };
  foot.append(cancel, go);
  void trigger;
}

// A custom agent's parts in its editor, in the editor's draft (saved first by the editor's Save,
//   PUT /api/custom/agents/<id>, and undone by its Cancel). Above the models: one note, Draft
//   with Designer (closed), its job (Name, Short description, Purpose, Instructions, each text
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
  box.reset = () => { if (saved) { now = JSON.parse(JSON.stringify(saved)); dEnd(); draw(); } };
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
    dEnd(); draw();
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
  // Draft with Designer, made once and kept while the fields are drawn again: closed until the
  // person opens it. Their notes, with the name and tools chosen now, go to POST
  // /api/custom/agents/draft; the draft fills Short description, Purpose and Instructions as
  // unsaved edits (Undo draft puts back what was there). Its data-state: idle, drafting, done,
  // no_model or refused, with the server's words.
  const drafting = el('div', 'myag-drafting'); drafting.dataset.part = 'custom-agent-drafting';
  const dOpen = el('button', 'ghost small', 'Draft with Designer'); dOpen.type = 'button'; dOpen.id = pre + '-draft-open';
  const dBox = el('div', 'myag-draft'); dBox.id = pre + '-draft'; dBox.hidden = true; dBox.dataset.state = 'idle';
  dBox.setAttribute('role', 'group'); dBox.setAttribute('aria-label', 'Draft with Designer');
  dOpen.setAttribute('aria-expanded', 'false'); dOpen.setAttribute('aria-controls', dBox.id);
  dOpen.onclick = () => { dBox.hidden = !dBox.hidden; dOpen.setAttribute('aria-expanded', String(!dBox.hidden)); if (!dBox.hidden) dNotes.focus(); };
  const dNotes = el('textarea'); dNotes.id = pre + '-draft-notes'; dNotes.rows = 3; dNotes.maxLength = 4000; dNotes.autocomplete = 'off';
  const dField = customField('Your notes for Designer', dNotes, pre + '-draft-notes-err');
  const dHelp = el('span', 'myag-help', 'Uses your notes, name and tools: one subscription request, never a paid API. Nothing is saved.');
  dHelp.id = pre + '-draft-help'; dNotes.setAttribute('aria-describedby', dHelp.id + ' ' + dNotes.getAttribute('aria-describedby'));
  dNotes.after(dHelp);
  const dGo = el('button', 'primary small', 'Draft'); dGo.type = 'button'; dGo.id = pre + '-draft-go';
  const dUndo = el('button', 'ghost small', 'Undo draft'); dUndo.type = 'button'; dUndo.id = pre + '-draft-undo'; dUndo.hidden = true;
  const dSt = el('p', 'myag-draft-st'); dSt.id = pre + '-draft-status'; dSt.setAttribute('role', 'status');
  const dActs = el('div', 'myag-acts'); dActs.append(dGo, dUndo);
  dBox.append(dField, dActs, dSt); drafting.append(dOpen, dBox);
  const TEXT_KEYS = ['description', 'purpose', 'instructions'];
  const DRAFT_KEYS = [...TEXT_KEYS, 'communication', 'interrupts'];
  let before = null;
  // Sets the panel's state and says words (and, for no model, where to choose one).
  const dSay = (state, words) => {
    dBox.dataset.state = state; dSt.textContent = words || '';
    if (state === 'no_model') { const l = el('a', null, 'Open Designer'); l.href = '#agent-profiles/designer'; l.id = pre + '-draft-designer'; dSt.append(' ', l); }
  };
  dGo.onclick = async () => {
    customClearErrors(dField);
    const notesNow = dNotes.value.trim();
    if (!notesNow) { customShowErrors(dField, pre, [{field: 'draft-notes', message: 'Write a few notes about the agent first.'}]); return; }
    dGo.disabled = true; dSay('drafting', 'Designer is drafting…');
    const r = await customSend('/api/custom/agents/draft', 'POST', {notes: notesNow, name: String(now.name || '').trim(), capabilities: now.capabilities || []});
    dGo.disabled = false;
    const got = r && r.ok && r.draft ? r.draft : null;
    if (!got) {
      if (r && r.kind === 'input') customShowErrors(dField, pre, [{field: 'draft-notes', message: r.message}]);
      dSay(r && r.kind === 'no_model' ? 'no_model' : 'refused', sentence((r && (r.message || r.error)) || 'Designer could not draft the text. Try again, or write it yourself.'));
      return;
    }
    if (!TEXT_KEYS.some(k => String(got[k] || '').trim())) { dSay('refused', 'Designer drafted no text from these notes. Change them, or write the text yourself.'); return; }
    before = Object.fromEntries(DRAFT_KEYS.map(k => [k, now[k] || '']));
    for (const k of TEXT_KEYS) now[k] = String(got[k] || '');
    for (const k of ['communication', 'interrupts']) if (Object.prototype.hasOwnProperty.call(got, k)) now[k] = String(got[k] || '');
    draw(); if (onChange) onChange();
    const m = r.model || {}, n = r.requests || 0;
    dSay('done', 'Drafted by ' + (m.name || 'Designer') + (m.connection ? ' on ' + m.connection : '') + ' (' + n + (n === 1 ? ' request' : ' requests') + '). Check the fields below, then Save. Nothing is saved yet.');
    dUndo.hidden = false;
  };
  dUndo.onclick = () => {
    if (before) { Object.assign(now, before); before = null; draw(); if (onChange) onChange(); }
    dUndo.hidden = true; dSay('idle', 'Draft undone.'); dGo.focus();
  };
  // Cancel and Save end a draft: there is nothing left to undo.
  const dEnd = () => { before = null; dUndo.hidden = true; if (dBox.dataset.state === 'done') dSay('idle', ''); };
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
    // Its job, by hand or drafted with Designer. What reads each field: agent lists show the Short
    // description (harness.runtime.agent_profiles ProfileDef.description); the Task Planner and
    // Designer read Purpose (Short description only when Purpose is empty:
    // harness.agents.spec.step_agents); the agent's prompt gets Purpose and Instructions
    // (harness.workflow.v4.custom_addition).
    const row = el('div', 'fields');
    row.append(text('name', 'Name', 60), text('description', 'Short description', 160, false, 0,
      'One line shown in agent lists and pickers.'));
    form.append(drafting, row,
      text('purpose', 'Purpose', 600, true, 2, 'How the Task Planner and Designer decide when to use this agent, and the job it is given.'),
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
