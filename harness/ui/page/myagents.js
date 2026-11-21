// harness/ui/page/myagents.js
// Purpose: Agents and workflows (the sidebar's page, #agent-profiles): the general Spread models
//   switch at the top; every agent and workflow as a card, each agent's with its own Spread pill
//   (hover or focus: what it does and its models in order); View agent (with Change for its
//   model, its models in order to reorder, add and remove (its roster, which Spread models picks
//   from; a built-in agent's default list, with Use the default list once changed), Delete, and
//   Duplicate and Export for an agent of the person's, and the skills it carries); View workflow and View graph; the split button's
//   New agent and New workflow (made through Haskap, in a conversation that opens with Haskap's own
//   message: page/new_planner.js), Import and Export; and the import and export dialogs.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html renderProfilesPage
//   (drawAgentsAndWorkflows) and the links that change Haskap's model (awOpenAgent);
//   page/new_planner.js (awOpenAgent, customAgentsData); page/trash.js (customAgentsData).
//
// A custom agent is an agent of the person's: its own name, purpose, instructions and tools
// (Haskap's selectable capabilities, harness.catalog.enforcement), its models, limits and project
// context. It is made, and changed, through a conversation with Haskap; the server derives what it
// may do from the tools chosen, and its name and instructions never grant anything. Its saved
// Web search, Downloads, Communication, Interrupts, Context management and backups keep applying
// as saved: no page here edits them. Nothing here makes a model request.
const MYAGENTS_CSS = `
.myag-pre{max-height:320px;overflow:auto;font-size:12.5px;background:var(--panel);border-radius:var(--r-box);padding:10px 12px;margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.myag-preview{margin:0;padding-left:18px;font-size:14px}
.myag-preview li{margin:2px 0}
.sheet .problem:empty{display:none}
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
// Every problem of an answer as sentences, joined ('' when none).
const customWhyAll = r => ((r && r.problems) || []).map(x => sentence(typeof x === 'string' ? x : x.message)).join(' ') || customWhy(r);
// Labels joined as words: "A", "A and B", "A, B and C".
const customAnd = xs => xs.length < 2 ? (xs[0] || '') : xs.slice(0, -1).join(', ') + ' and ' + xs[xs.length - 1];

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
//   made (its View agent in Agents and workflows). An imported item has no model, Web search Off, project context Off and neither Web access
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
    if (aid) awOpenAgent(aid); else if (view.kind === 'profiles') render();
  };
  foot.append(cancel, go);
  void trigger;
}

// ------------------------------------------------------------------ Agents and workflows
// The page the sidebar's "Agents and workflows" opens: tabs Agents (N) · Workflows (N), each a
//   grid of cards (its name, "By @haskap-oss" or "By @<your GitHub user>" linked to that GitHub
//   page, what it does and its model line; every agent but Haskap has a ⋯ with Delete agent);
//   View agent (the mockup's A1: a centred pop-up with its name, its @handle under it for one that
//   joins conversations, what it does, then rows Runs (each catalog entry or skill it runs, linked
//   to its project), Model (with Change, but for a guest), Made by and Joins; a quiet footer with
//   Duplicate and Export for an agent of the person's, and Delete); a workflow's View workflow (its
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
.aw-menu{position:absolute;right:0;top:calc(100% + 6px);z-index:30;display:grid;min-width:230px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-md)}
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
.modal.aw-pop .sheet{width:min(820px,100%);max-height:min(86vh,860px);max-height:min(86dvh,860px);border-radius:min(18px,var(--r-cap))}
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
.aw-agent .aw-change{min-height:0;padding:0 2px;margin-left:4px;border:0;background:none;color:var(--link);font:inherit;font-size:13px;
  text-decoration:underline;text-underline-offset:2px;cursor:pointer;vertical-align:baseline}
.aw-agent .aw-change[aria-expanded=true]{text-decoration-thickness:2px}
.aw-agent .aw-change:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:min(4px,var(--r-cap))}
.aw-maker{color:var(--link)}
.aw-agent .aw-acts2 .aw-del{margin-left:auto}
/* View agent's roster: its models in order, each with a grip, Move up, Move down and Remove. */
.aw-roster{display:grid;gap:8px;margin-top:18px;padding-top:12px;border-top:1px solid var(--line-soft)}
.aw-roster h4{margin:0;font-size:14px;font-weight:600;color:var(--ink)}
.aw-roster-lead{margin:0;font-size:13px;color:var(--dim);text-wrap:pretty}
.aw-roster-list{list-style:none;margin:0;padding:0;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));overflow:hidden;background:var(--raised)}
.aw-roster-row{display:flex;align-items:center;gap:8px;min-height:40px;padding:4px 6px 4px 12px;border-top:1px solid var(--line-soft);font-size:14px}
.aw-roster-row:first-child{border-top:0}
.aw-roster-row[data-dragging=true]{opacity:.5}
.aw-roster-row[data-over=true]{box-shadow:inset 0 2px 0 var(--accent)}
.aw-roster-grip{color:var(--dim);cursor:grab;user-select:none}
.aw-roster-words{flex:1;min-width:0;overflow-wrap:anywhere}
.aw-roster-n{color:var(--dim)}.aw-roster-plan{color:var(--dim);font-size:12.5px}
.aw-roster .aw-roster-btn{width:32px;min-width:32px;height:32px;min-height:32px;padding:0;border:0;border-radius:min(8px,var(--r-cap));background:transparent;color:var(--dim);font-size:15px;display:grid;place-items:center;cursor:pointer}
.aw-roster .aw-roster-btn:hover:not(:disabled){background:var(--line-soft);color:var(--ink)}
.aw-roster .aw-roster-btn:disabled{opacity:.35;cursor:default}
.aw-roster .aw-roster-btn:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.aw-roster-none{padding:10px 12px;font-size:13.5px;color:var(--dim)}
.aw-roster > button{justify-self:start}
.aw-roster-said{margin:0;font-size:12.5px;color:var(--dim)}.aw-roster-said:empty{display:none}
.aw-card{position:relative}
.aw-card .aw-card-more{position:absolute;top:10px;right:10px;width:28px;height:28px;min-height:0;padding:0;border:0;border-radius:var(--r-box);
  background:none;color:var(--dim);font-size:16px;line-height:1;display:grid;place-items:center;cursor:pointer}
.aw-card .aw-card-more:hover,.aw-card .aw-card-more[aria-expanded=true]{background:var(--line-soft);color:var(--ink)}
.aw-card .aw-card-more:focus-visible{outline:2px solid var(--link);outline-offset:1px}
.aw-card:has(.aw-card-more) h3{padding-right:30px}
.cmp-model-menu.cmp-models.aw-model-menu{position:fixed;z-index:60;bottom:auto;max-width:calc(100vw - 16px)}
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
/* Spread models: the general switch at the top (not a pill) and each card's own pill. */
.aw-spread-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;margin:0 0 14px;padding:8px 14px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);min-width:0}
.aw-switch{display:inline-flex;align-items:center;gap:10px;min-height:36px;margin:0;padding:0 4px 0 0;border:0;background:none;color:var(--ink);font:inherit;font-size:14px;font-weight:400;cursor:pointer;text-align:left;box-shadow:none}
.aw-switch:hover:not(:disabled){background:none}
.aw-switch:focus-visible{outline:2px solid var(--link);outline-offset:3px;border-radius:min(8px,var(--r-cap))}
.aw-switch-track{position:relative;flex:none;width:38px;height:22px;border-radius:min(999px,var(--r-cap));background:var(--line);box-shadow:inset 0 0 0 1px var(--line);transition:background .15s ease}
.aw-switch-track::after{content:'';position:absolute;top:3px;left:3px;width:16px;height:16px;border-radius:min(999px,var(--r-cap));background:var(--raised);box-shadow:0 1px 2px color-mix(in srgb,var(--ink) 30%,transparent);transition:transform .15s ease}
.aw-switch[aria-checked=true] .aw-switch-track{background:var(--accent);box-shadow:none}
.aw-switch[aria-checked=true] .aw-switch-track::after{transform:translateX(16px);background:var(--on-accent)}
.aw-switch-words b{font-weight:600}
.aw-switch-state{color:var(--ink)}
.aw-switch[aria-checked=false] .aw-switch-state{color:var(--dim)}
.aw-spread-note{flex:1 1 260px;margin:0;font-size:12.5px;color:var(--dim);min-width:0;text-wrap:pretty}
@media (prefers-reduced-motion:reduce){.aw-switch-track,.aw-switch-track::after{transition:none}}
.aw-card .aw-acts{align-items:center}
.aw-card .aw-pill{margin-left:auto;display:inline-flex;align-items:center;gap:5px;min-height:30px;height:30px;padding:0 11px;font-size:12.5px;font-weight:500;white-space:nowrap;border-radius:min(999px,var(--r-cap))}
.aw-card .aw-pill svg{width:14px;height:14px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.aw-card .aw-pill[aria-pressed=true],.aw-card .aw-pill[aria-pressed=true]:hover:not(:disabled){background:color-mix(in srgb,var(--accent) 18%,var(--raised));color:var(--ink);font-weight:600;
  box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--accent) 70%,transparent);border-color:transparent}
.aw-card .aw-pill[aria-pressed=false]{color:var(--dim);background:transparent;border-color:var(--line)}
.aw-card .aw-pill[aria-pressed=false]:hover:not(:disabled){background:var(--line-soft);color:var(--ink)}
.aw-card .aw-pill[data-inactive=true]{border-style:dashed;border-color:var(--line);box-shadow:none;background:transparent;color:var(--dim);font-weight:500}
.aw-card .aw-pill[data-inactive=true][aria-pressed=true]{opacity:.8}
.aw-card .aw-pill:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.aw-tip p{margin:0 0 6px}.aw-tip p:last-child{margin-bottom:0}.aw-tip .aw-tip-lead{font-weight:600}
.aw-tip .aw-tip-off{color:var(--dim)}
.aw-roster-default{margin:0;font-size:12.5px;color:var(--dim)}
.aw-roster-acts{display:flex;flex-wrap:wrap;gap:8px}.aw-roster-acts > button[hidden]{display:none}
`;
(() => { const s = document.createElement('style'); s.id = 'aw-css'; s.textContent = AW_CSS; document.head.append(s); })();

// tab: the tab shown; login: the person's GitHub user ('' when not connected, null unread); show:
//   the View agent to open once the page is drawn ({id, model}, awOpenAgent), or null.
//   general: the general Spread models switch (GET /api/agents/library's spread.general).
const awState = {tab: 'agents', login: null, show: null, general: false};

// ------------------------------------------------------------------ Spread models
// The general switch at the top of the page (role=switch, "Spread models · On for all agents"),
// the person's setting for every conversation (POST /api/agents/spread), and each agent card's
// own pill ("Spread" on, dimmed "Spread off"; POST /api/agents/<id>/spread, default on). With the
// switch off the pills look inactive and keep their own settings. Hovering or focusing either
// shows what it does (the agent settings' tooltip style, .as-tooltip): for a pill, the agent's
// models in order. A conversation's own pill by the message box overrides the switch there.

// Two arrows passing each other, as the composer's Spread models pill draws them.
const AW_SPREAD_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h13l-3-3"/><path d="M20 16H7l3 3"/></svg>';
let awTipId = 0, awTipOpen = null;

// A tooltip on `anchor` shown while it is hovered or focused (Escape hides it), filled by
// fill(tip) each time it shows; positioned under it (above when there is no room), inside the
// window. Returns {refresh()} (fills it again while it is shown).
function awTip(anchor, fill){
  const tip = el('div', 'as-tooltip aw-tip'); tip.id = 'aw-tip-' + (++awTipId); tip.setAttribute('role', 'tooltip');
  tip.dataset.part = 'spread-tip';
  const place = () => {
    if (!tip.isConnected) return;
    if (!anchor.isConnected) { hide(); return; }
    const r = anchor.getBoundingClientRect(), m = 8, gap = 8;
    tip.style.width = Math.min(320, innerWidth - m * 2) + 'px';
    const h = Math.min(tip.scrollHeight, innerHeight - m * 2), w = Math.min(tip.offsetWidth, innerWidth - m * 2);
    const left = Math.max(m, Math.min(r.left, innerWidth - w - m));
    const top = r.bottom + gap + h <= innerHeight - m ? r.bottom + gap : Math.max(m, r.top - h - gap);
    tip.style.left = Math.round(left) + 'px'; tip.style.top = Math.round(top) + 'px';
  };
  // Fills it, and gives its words to the anchor for a screen reader (shown or not).
  const draw = () => { tip.textContent = ''; fill(tip);
    anchor.setAttribute('aria-description', [...tip.children].map(c => c.textContent).join(' ')); };
  function hide(){
    tip.remove(); anchor.removeAttribute('aria-describedby');
    if (awTipOpen === hide) awTipOpen = null;
    removeEventListener('scroll', place, true); removeEventListener('resize', place);
  }
  function show(){
    if (awTipOpen && awTipOpen !== hide) awTipOpen();
    awTipOpen = hide; draw();
    if (!tip.isConnected) { document.body.append(tip); addEventListener('scroll', place, true); addEventListener('resize', place); }
    anchor.setAttribute('aria-describedby', tip.id); place();
  }
  anchor.addEventListener('mouseenter', show);
  anchor.addEventListener('mouseleave', () => { if (document.activeElement !== anchor) hide(); });
  anchor.addEventListener('focus', show); anchor.addEventListener('blur', hide);
  anchor.addEventListener('keydown', e => { if (e.key === 'Escape' && tip.isConnected) { e.preventDefault(); e.stopPropagation(); hide(); } });
  // Its words for a screen reader before it is first shown, too (once the anchor is drawn).
  queueMicrotask(draw);
  return {refresh(){ draw(); place(); }};
}

// Agent a's models in order as one sentence's list: "1 Opus 5.5 · Claude Max, 2 GPT-6.2 Astra ·
// ChatGPT Plus" ('' when it has none).
function awModelsInOrder(a){
  return (a.roster || []).map((r, i) => (i + 1) + ' ' + (r.name || r.model) + ' · ' + (r.plan || r.route)
    + (r.paid ? ', pay per use' : '')).join(', ');
}
// What agent a's empty list means, in words.
function awNoModels(a){
  if (a.joins && a.follows_default) return 'It has no models yet: no plan or local model is connected.';
  if (a.joins) return 'Its list is empty, so it runs on another model family than Haskap’s, chosen when it joins.';
  return 'It has no models yet.';
}
// Fills tooltip tip with what agent a's pill does: on or off for it, its models in order, how it
// picks; and, with the general switch off, that Spread is off for every agent now.
function awPillWords(a, tip){
  const name = a.name, list = awModelsInOrder(a), on = a.spread !== false;
  const lead = on ? 'Spread models is on for ' + name + '.'
    : 'Spread models is off for ' + name + ': it always uses the first available model on its list'
      + (a.id === 'haskap' ? ', and so do the steps of its plans.' : '.');
  const p = (cls, text) => { const x = el('p', cls, text); tip.append(x); return x; };
  if (!awState.general) p('aw-tip-off', 'Spread models is off for all agents right now (the switch at the top), so every agent uses the first available model on its list.'
    + (on ? ' ' + name + ' spreads again when you turn it back on.' : ''));
  p('aw-tip-lead', lead);
  p('aw-tip-models', list ? 'Its models, in order: ' + list + '.' : awNoModels(a));
  if (on) p(null, a.id === 'haskap'
    ? 'With Spread on, Haskap keeps the model you chose for the conversation, and each step of its plans takes the first model whose model family no other agent in the conversation is using.'
    : 'With Spread on, ' + name + ' takes the first one whose model family no other agent in the conversation is using.');
  p('aw-tip-off', 'Click to turn it ' + (on ? 'off' : 'on') + ' for ' + name + '.');
}

// The pill on agent a's card: a toggle (aria-pressed) of whether a takes part in Spread models,
// saved at once; inactive-looking while the general switch is off. Returns the button.
function awPill(a){
  const b = el('button', 'ghost small aw-pill'); b.type = 'button'; b.dataset.part = 'agent-spread'; b.dataset.agent = a.id;
  b.setAttribute('aria-label', 'Spread models for ' + a.name);
  let busy = false;
  const draw = () => {
    const on = a.spread !== false;
    b.setAttribute('aria-pressed', String(on));
    b.dataset.inactive = String(!awState.general);
    b.innerHTML = on ? AW_SPREAD_ICON : '';
    b.append(el('span', 'aw-pill-word', on ? 'Spread' : 'Spread off'));
  };
  const tip = awTip(b, t => awPillWords(a, t));
  b.onclick = async () => {
    if (busy) return;
    busy = true;
    const want = a.spread === false;
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/spread', 'POST', {on: want});
    busy = false;
    if (!r || !r.ok) { customNote('Not changed: ' + (customWhy(r) || 'try again.')); return; }
    a.spread = !!r.on; draw(); tip.refresh();
    if (typeof announce === 'function') announce('Spread models is ' + (a.spread ? 'on' : 'off') + ' for ' + a.name + '.');
  };
  b.awRedraw = () => { draw(); tip.refresh(); };
  draw();
  return b;
}

// Fills tooltip tip with what the general switch does.
function awSwitchWords(tip){
  const p = (cls, text) => tip.append(el('p', cls, text));
  if (awState.general) {
    p('aw-tip-lead', 'Spread models is on for all agents.');
    p(null, 'In every conversation, each agent whose own Spread pill is on takes the first model on its list whose model family no other agent there is using. A card’s pill can leave an agent out.');
  } else {
    p('aw-tip-lead', 'Spread models is off for all agents.');
    p(null, 'Every agent uses the first available model on its list. Each card’s pill keeps its own setting for when you turn this back on.');
  }
  p('aw-tip-off', 'This is your general setting. A conversation’s own Spread models pill, by the message box, changes it for that conversation only.');
}

// The general switch's bar at the top of the page. Returns the bar.
function awSpreadBar(){
  const bar = el('div', 'aw-spread-bar'); bar.dataset.part = 'spread-bar';
  const sw = el('button', 'aw-switch'); sw.type = 'button'; sw.id = 'aw-spread-general'; sw.dataset.part = 'spread-general';
  sw.setAttribute('role', 'switch'); sw.setAttribute('aria-label', 'Spread models for all agents');
  const words = el('span', 'aw-switch-words'), state = el('span', 'aw-switch-state'); state.dataset.part = 'spread-general-state';
  words.append(el('b', null, 'Spread models'), ' · ', state);
  sw.append(el('span', 'aw-switch-track'), words);
  const note = el('p', 'aw-spread-note', 'Each agent takes a model of a different family, where one is connected. Each card’s pill can leave an agent out.');
  let busy = false;
  const draw = () => { sw.setAttribute('aria-checked', String(!!awState.general)); state.textContent = awState.general ? 'On for all agents' : 'Off for all agents'; };
  const tip = awTip(sw, awSwitchWords);
  sw.onclick = async () => {
    if (busy) return;
    busy = true;
    const want = !awState.general;
    const r = await customSend('/api/agents/spread', 'POST', {on: want});
    busy = false;
    if (!r || !r.ok) { customNote('Not changed: ' + (customWhy(r) || 'try again.')); return; }
    awState.general = !!((r.spread || {}).general);
    draw(); tip.refresh();
    // Every card's pill shows whether it is in effect now, keeping its own setting.
    for (const p of document.querySelectorAll('[data-part=agent-spread]')) if (typeof p.awRedraw === 'function') p.awRedraw();
    if (window.HaskapModelPicker && window.HaskapModelPicker.generalChanged) window.HaskapModelPicker.generalChanged(awState.general);
    if (typeof announce === 'function') announce('Spread models is ' + (awState.general ? 'on' : 'off') + ' for all agents.');
  };
  draw();
  bar.append(sw, note);
  return bar;
}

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

// Who made an agent or workflow (awBy), linked to their GitHub page in a new tab when it is a
// GitHub user: @haskap-oss, or the person's own @handle once GitHub is connected. Returns: a
// node (the @handle as text when it is no GitHub user, as "@you" before GitHub is connected).
function awMaker(by){
  const who = awBy(by), handle = who.replace(/^@/, '');
  if (!/^@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/.test(who) || who === YOU_WORD) return document.createTextNode(who);
  const a = el('a', 'aw-maker', who); a.href = 'https://github.com/' + handle; a.target = '_blank'; a.rel = 'noopener noreferrer';
  a.dataset.part = 'agent-maker'; return a;
}
// The maker the server names "the person" until their GitHub user is known.
const YOU_WORD = '@you';

// View agent (the mockup's A1): the centred pop-up of agent a: its name with its @handle under
// it (an agent that joins conversations), what it does, then rows: Runs (each catalog entry or
// skill it runs, with the GitHub mark and its name linked to its project at the pinned version,
// then what of it and its licence, dimmed; one line each), Model, Made by (linked to the maker's
// GitHub page; " · version N" for an agent of the person's) and Joins (one that joins
// conversations). Model has a small Change for an agent whose model is set here (a.profile:
// Haskap, an agent of the person's; a guest's is chosen when it is invited): it opens the
// composer's model menu (page/composer_models.js) anchored under it, and a choice is saved at
// once (awModelMenu). A quiet footer holds Edit with Haskap, Duplicate and Export for an agent of
// the person's, and Delete for every agent but Haskap.
// opts.model opens the model menu at once (awOpenAgent).
function awViewAgent(a, opts){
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
  // Skills: the skills an agent of the person's carries, one line each: the GitHub mark and the
  // skill's name linked to its pack at the pinned version, then its pack, licence and risk,
  // dimmed ("· from Premortem · MIT · Risk: Low"), and what stops it when its pack is gone.
  const skills = (a.skills || []).map(s => {
    const line = el('span', 'aw-run'); line.dataset.part = 'agent-skill';
    const gh = typeof repoParts === 'function' && repoParts(s.repo).host === 'github.com';
    if (s.pinned_url) {
      const link = el('a', null, s.skill); link.href = s.pinned_url; link.target = '_blank'; link.rel = 'noopener noreferrer';
      if (gh && typeof ghMark === 'function') line.append(ghMark('sm'));
      line.append(link);
    } else line.append(el('span', null, s.skill));
    line.append(' ', el('span', 'dim', ['· from ' + s.pack, s.licence, s.risk ? 'Risk: ' + s.risk : ''].filter(Boolean).join(' · ')));
    if (s.problem) { const p = el('span', 'dim aw-skill-problem', s.problem); p.dataset.part = 'agent-skill-problem'; line.append(el('br'), p); }
    return line;
  });
  if (skills.length) row('Skills', ...skills).dataset.part = 'agent-skills';
  let change = null;
  if (a.model) {
    const line = el('span', 'aw-model-line', a.model); line.dataset.part = 'agent-model-line';
    const dd = row('Model', line); dd.dataset.part = 'agent-model';
    if (a.profile && window.HaskapModelPicker) {
      change = el('button', 'link small aw-change', 'Change'); change.type = 'button'; change.id = 'agent-change-model';
      change.dataset.part = 'agent-change-model'; change.setAttribute('aria-label', 'Change ' + a.name + '’s model');
      change.setAttribute('aria-haspopup', 'dialog'); change.setAttribute('aria-expanded', 'false');
      dd.append(' ', change);
      awModelMenu(a, change, s.wrap.querySelector('.sheet'), (model, x) => {
        a.model = model; line.textContent = model;
        const card = document.querySelector('#agent-card-' + CSS.escape(a.id) + ' .aw-model'); if (card) card.textContent = model;
        if (x && roster) roster.set(x.roster || []);
      });
    }
  }
  let roster = null;
  const by = row('Made by', awMaker(a.by), a.own && a.version ? ' · version ' + a.version : ''); by.dataset.part = 'agent-by';
  if (a.joins && a.handle) {
    const dd = row('Joins', 'Type ', el('span', 'mono', '@' + a.handle), ' in any conversation'); dd.dataset.part = 'agent-joins';
  }
  s.body.append(dl);
  // Its models, in order (its roster): reorder, add from the picker, remove.
  if (window.HaskapModelPicker) {
    roster = awRoster(a, s.wrap.querySelector('.sheet'), x => {
      // Haskap's and an agent of the person's Model line is the roster's first model.
      if (!x || !x.model) return;
      a.model = x.model;
      const ln = s.body.querySelector('[data-part=agent-model-line]'); if (ln) ln.textContent = x.model;
      const card = document.querySelector('#agent-card-' + CSS.escape(a.id) + ' .aw-model'); if (card) card.textContent = x.model;
    });
    s.body.append(roster.el);
  }
  // A quiet footer: an agent of the person's has Duplicate and Export; every agent but Haskap has
  // Delete.
  const acts = el('div', 'aw-acts2'); acts.dataset.part = 'agent-actions';
  if (a.own) {
    // Edit with Haskap: agents of the person's are changed only through a conversation with
    // Haskap, as they are made (page/new_planner.js npStartAgent).
    const ed = el('button', 'ghost small', 'Edit with Haskap'); ed.type = 'button'; ed.id = 'agent-edit';
    ed.onclick = () => { s.close(); if (typeof npStartAgent === 'function') npStartAgent({id: a.id, name: a.name}); };
    acts.append(ed);
    const dup = el('button', 'ghost small', 'Duplicate'); dup.type = 'button'; dup.id = 'agent-duplicate';
    const exp = el('button', 'ghost small', 'Export'); exp.type = 'button'; exp.id = 'agent-export';
    dup.onclick = async () => { dup.disabled = true; const r = await customSend('/api/custom/agents/' + encodeURIComponent(a.id) + '/duplicate', 'POST', {});
      dup.disabled = false; if (!r || r.ok === false) { customNote('Not duplicated: ' + (customWhy(r) || 'try again.')); return; } s.close(); render(); };
    exp.onclick = () => customExport({agent: a.id}, a.name);
    acts.append(dup, exp);
  }
  if (a.deletable) {
    const del = el('button', 'ghost small danger aw-del', 'Delete'); del.type = 'button'; del.id = 'agent-delete';
    del.setAttribute('aria-label', 'Delete ' + a.name); del.onclick = () => awDeleteAgent(a, s.close); acts.append(del);
  }
  if (acts.children.length) s.body.append(acts);
  setTimeout(() => { if (!s.wrap.isConnected) return; if (opts && opts.model && change) change.click(); else close.focus(); }, 0);
}

// View agent's roster ("Critic’s models, in order"): agent a's models in order (a.roster,
// harness.haskap_agents.spread), each row "1 · Opus 5.5 · Claude Max" (", pay per use" for a key)
// with a drag handle, Move up, Move down and Remove, then Add a model (the composer's picker, in
// adding mode: the models already listed dimmed). A built-in agent's list is its default (said
// under the lead; empty: no plan or local model is connected) until it is changed; then Use the
// default list goes back to it. Every change is saved at once (POST /api/agents/<id>/roster) and
// the list drawn from the answer; a refusal is said under it and the list put back. After a save
// the agent's library row is read again and given to onSaved (its Model line). Returns {el,
// set(rows)}.
function awRoster(a, sheetEl, onSaved){
  const sec = el('section', 'aw-roster'); sec.dataset.part = 'agent-roster';
  const head = el('h4', null, a.name + '’s models, in order'); head.id = 'agent-roster-head-' + a.id;
  const lead = el('p', 'aw-roster-lead', 'Without Spread models, ' + a.name
    + ' uses the first one that’s available. With Spread models on and ' + a.name
    + '’s Spread pill on, it takes the first one whose model family no other agent in the conversation is using. '
    + 'A pay-per-use model is only used when it’s on this list.');
  // A built-in agent's list is its default until it is changed: it follows the plans connected.
  const fromDefault = el('p', 'aw-roster-default'); fromDefault.dataset.part = 'agent-roster-default';
  const back = el('button', 'ghost small', 'Use the default list'); back.type = 'button'; back.dataset.part = 'agent-roster-reset';
  const ol = el('ol', 'aw-roster-list'); ol.dataset.part = 'agent-roster-list'; ol.setAttribute('aria-labelledby', head.id);
  const said = el('p', 'aw-roster-said'); said.setAttribute('role', 'status'); said.dataset.part = 'agent-roster-said';
  const add = el('button', 'ghost small', 'Add a model'); add.type = 'button'; add.dataset.part = 'agent-roster-add';
  add.setAttribute('aria-haspopup', 'dialog'); add.setAttribute('aria-expanded', 'false');
  let rows = (a.roster || []).slice(), busy = false, dragFrom = -1;
  const key = r => r.route + '|' + r.model;
  // Saves `next` (the whole list in order; null: back to a built-in agent's default); the
  // answer's list is drawn, a refusal said.
  async function save(next, focusAt){
    if (busy) return {ok: false, error: ''};
    busy = true; said.textContent = '';
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/roster', 'POST',
      next === null ? {default: true} : {models: next.map(x => ({route: x.route, model: x.model}))});
    busy = false;
    if (!r || !r.ok) { said.textContent = customWhy(r) || 'Not saved. Try again.'; draw(); return {ok: false, error: said.textContent}; }
    rows = r.roster || []; a.roster = rows; a.follows_default = !!r.follows_default; draw(focusAt);
    said.textContent = 'Saved.';
    const pill = document.querySelector('#agent-card-' + CSS.escape(a.id) + ' [data-part=agent-spread]');
    if (pill && typeof pill.awRedraw === 'function') pill.awRedraw();
    const lib = await api('/api/agents/library').catch(() => null);
    const x = ((lib && lib.agents) || []).find(y => y.id === a.id);
    if (x && typeof onSaved === 'function') onSaved(x);
    return {ok: true};
  }
  const move = (i, j, focus) => { if (j < 0 || j >= rows.length || i === j) return;
    const next = rows.slice(); const [x] = next.splice(i, 1); next.splice(j, 0, x); save(next, focus ? {i: j, what: focus} : null); };
  function draw(focusAt){
    ol.textContent = '';
    if (!rows.length) {
      const li = el('li', 'aw-roster-none', a.joins && a.follows_default
        ? 'None yet: no plan or local model is connected, so it runs on Haskap’s own model. Connect one in Settings, or add a model here.'
        : a.joins ? 'None: you removed them all, so it runs on another model family than Haskap’s, chosen when it joins.'
          : 'None yet.');
      li.dataset.part = 'agent-roster-none'; ol.append(li);
    }
    fromDefault.textContent = a.joins && a.follows_default && rows.length
      ? 'Its default list, from the plans you’ve connected. It follows them until you change it.' : '';
    fromDefault.hidden = !fromDefault.textContent;
    back.hidden = !a.joins || !!a.follows_default;
    rows.forEach((r, i) => {
      const li = el('li', 'aw-roster-row'); li.dataset.part = 'agent-roster-row'; li.dataset.ref = r.ref || key(r);
      li.draggable = true;
      const grip = el('span', 'aw-roster-grip', '⠿'); grip.setAttribute('aria-hidden', 'true'); grip.title = 'Drag to reorder';
      const words = el('span', 'aw-roster-words');
      words.append(el('span', 'aw-roster-n', (i + 1) + ' · '), el('span', 'aw-roster-name', r.name || r.model),
        el('span', 'aw-roster-plan', ' · ' + (r.plan || r.route) + (r.paid ? ', pay per use' : '')));
      const btn = (text, label, what, go, off) => { const b = el('button', 'aw-roster-btn', text); b.type = 'button';
        b.setAttribute('aria-label', label); b.title = label; b.dataset.part = 'agent-roster-' + what; b.disabled = !!off; b.onclick = go; return b; };
      const up = btn('↑', 'Move ' + (r.name || r.model) + ' up', 'up', () => move(i, i - 1, 'up'), i === 0);
      const down = btn('↓', 'Move ' + (r.name || r.model) + ' down', 'down', () => move(i, i + 1, 'down'), i === rows.length - 1);
      const rm = btn('×', 'Remove ' + (r.name || r.model), 'remove', () => save(rows.filter((_, k) => k !== i)));
      li.append(grip, words, up, down, rm);
      li.addEventListener('dragstart', e => { dragFrom = i; li.dataset.dragging = 'true';
        try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(i)); } catch (x) { /* some browsers */ } });
      li.addEventListener('dragend', () => { delete li.dataset.dragging; dragFrom = -1; });
      li.addEventListener('dragover', e => { if (dragFrom >= 0) { e.preventDefault(); li.dataset.over = 'true'; } });
      li.addEventListener('dragleave', () => { delete li.dataset.over; });
      li.addEventListener('drop', e => { e.preventDefault(); delete li.dataset.over; const from = dragFrom; dragFrom = -1; if (from >= 0) move(from, i); });
      ol.append(li);
    });
    if (focusAt) {
      // The moved model's own button keeps the focus (or its other one at the end of the list).
      const li = ol.children[focusAt.i];
      const b = li && (li.querySelector('[data-part=agent-roster-' + focusAt.what + ']:not(:disabled)')
        || li.querySelector('.aw-roster-btn:not(:disabled)'));
      if (b) b.focus();
    }
  }
  awAnchoredMenu(add, sheetEl, 'Add a model to ' + a.name + '’s list', 'agent-roster-menu', (menu, close) => {
    window.HaskapModelPicker.fill(menu, {cid: '', close, adding: true, effort: false, label: 'Add a model',
      exclude: rows.map(key), save: row => save([...rows, {route: row.route, model: row.model}])});
  });
  back.onclick = () => save(null);
  draw();
  const acts = el('div', 'aw-roster-acts'); acts.append(add, back);
  sec.append(head, lead, fromDefault, ol, acts, said);
  return {el: sec, set(next){ rows = (next || []).slice(); a.roster = rows; draw(); }};
}

// Delete for agent a (every agent but Haskap), as a conversation is deleted (page/trash.js
// deleteConversation): it asks first ("Delete this agent?", what happens, Cancel and Delete),
// then moves it to Trash (POST /api/agents/<id>/trash, harness.catalog.agent_trash), closes
// `then` (View agent, when open), draws the page again and offers Undo in a toast. A deleted
// agent of the person's waits in Trash (its saved models kept) until it is deleted
// permanently there; a deleted built-in guest is only left out for this person (no @ list,
// no invitation) until it is restored. Nothing of Haskap's code or catalog is changed.
function awDeleteAgent(a, then){
  const {wrap, body, foot, close} = sheet('Delete this agent?', 'delete-sheet');
  wrap.dataset.part = 'agent-delete-dialog';
  body.append(el('p', 'del-why', '“' + a.name + '” moves to Trash. You can restore it from Trash'
      + (a.own ? ' until you delete it permanently there.' : '.')),
    el('p', 'del-why dim', a.own
      ? 'Its saved models are kept with it. While it is in Trash no run, workflow or conversation uses it, and a workflow that names it says it is missing.'
      : 'It leaves your agents, the @ list and Haskap’s invitations. Its catalog entry and Haskap are not changed.'));
  const why = el('p', 'problem'); why.id = 'agent-delete-why'; why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, 'Cancel'); cancel.type = 'button'; cancel.id = 'agent-delete-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', 'Delete'); del.type = 'button'; del.id = 'agent-delete-confirm';
  del.onclick = async () => {
    del.disabled = true; cancel.disabled = true; del.textContent = 'Deleting…';
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/trash', 'POST', {});
    if (!r || !r.ok) { del.disabled = false; cancel.disabled = false; del.textContent = 'Delete'; why.textContent = customWhy(r) || 'Not deleted. Try again.'; return; }
    close(); if (typeof then === 'function') then();
    customAgentsData = null; if (typeof loadAgentTrash === 'function') loadAgentTrash();
    awUndoToast(a); if (view.kind === 'profiles') render();
  };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// The toast after an agent is deleted: "Moved to Trash: <name>." with Undo (POST
// /api/agents/<id>/restore), as page/trash.js undoToast says it for a conversation.
function awUndoToast(a){
  const t = el('div', 'toast trash-toast'); t.setAttribute('role', 'status'); t.dataset.part = 'trash-toast';
  const tb = el('div', 'tb'); const undo = el('button', 'ghost small undo', 'Undo'); undo.type = 'button'; undo.id = 'agent-trash-undo';
  undo.onclick = async e => { e.stopPropagation(); undo.disabled = true; t.remove();
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/restore', 'POST', {});
    customAgentsData = null; if (typeof loadAgentTrash === 'function') loadAgentTrash();
    customNote(r && r.ok ? 'Restored.' : (customWhy(r) || 'Not restored.')); if (view.kind === 'profiles') render(); };
  tb.append(el('span', null, 'Moved to Trash: ' + a.name + '.'), undo);
  const x = el('button', 'icon ghost x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Dismiss');
  x.onclick = e => { e.stopPropagation(); t.remove(); };
  t.append(tb, x); $('#toasts').append(toastLife(t, 12000)); announce('Moved to Trash: ' + a.name + '. Undo is available.');
}

// View agent's model menu: the composer's model picker (window.HaskapModelPicker.fill, the same
// component: Search models, a section per plan, Recent, Default, the blocked models dimmed with
// their reason, Effort), opened by button `btn` under it (above it when there is no room), inside
// the pop-up's sheet. Haskap's model is the composer's own choice (POST /api/composer/model, no
// conversation: Haskap's model for new conversations, its backups kept); an agent of the
// person's saves its primary as its editor did (PUT /api/agent-profiles/<id>, its saved backups
// kept as they are), and keeps no effort. A saved choice reads the agent's model line again
// (GET /api/agents/library) and gives it to onSaved. Escape, a click outside or Change again
// closes it.
function awModelMenu(a, btn, sheetEl, onSaved){
  const saved = async () => {
    const lib = await api('/api/agents/library').catch(() => null);
    const x = ((lib && lib.agents) || []).find(y => y.id === a.id);
    if (x && x.model) onSaved(x.model, x);
  };
  // An agent of the person's: its primary, with the backups it has saved, as they are.
  const save = async row => {
    const d = await api('/api/agent-profiles').catch(() => null);
    const p = ((d && d.profiles) || []).find(x => x.id === a.profile);
    if (!p) return {ok: false, error: 'Couldn’t read this agent’s saved models. Try again.'};
    const backups = (((p.saved || {}).backups) || []).map(b => ({route: b.route, model: b.model}))
      .filter(b => !(b.route === row.route && b.model === row.model));
    const r = await customSend('/api/agent-profiles/' + encodeURIComponent(a.profile), 'PUT',
      {primary: {route: row.route, model: row.model}, backups});
    return r && r.ok ? {ok: true} : {ok: false, error: customWhy(r) || ''};
  };
  awAnchoredMenu(btn, sheetEl, a.name + '’s model', 'agent-model-menu', (menu, close) => {
    const own = a.profile !== 'spec';
    window.HaskapModelPicker.fill(menu, {cid: '', close, onChange: saved,
      ...(own ? {profile: a.profile, save, effort: false} : {})});
  });
}

// A model picker pop-up (the composer's, filled by fill(menu, close)) opened by button `btn`
// under it (above it when there is no room), inside the pop-up's sheet `sheetEl`; Escape, a click
// outside or the button again closes it. `label` names it, `part` is its data-part.
function awAnchoredMenu(btn, sheetEl, label, part, fill){
  let menu = null;
  const outside = e => { if (menu && !menu.contains(e.target) && !btn.contains(e.target)) shut(false); };
  const place = () => {
    if (!menu) return;
    const r = btn.getBoundingClientRect(), m = 8, gap = 6, w = Math.min(460, innerWidth - 2 * m);
    const below = innerHeight - r.bottom - gap - m, above = r.top - gap - m, down = below >= 260 || below >= above;
    menu.style.width = w + 'px'; menu.style.left = Math.round(Math.max(m, Math.min(r.left, innerWidth - w - m))) + 'px';
    menu.style.maxHeight = Math.round(Math.max(160, Math.min(560, down ? below : above))) + 'px';
    if (down) { menu.style.top = Math.round(r.bottom + gap) + 'px'; menu.style.bottom = 'auto'; }
    else { menu.style.bottom = Math.round(innerHeight - r.top + gap) + 'px'; menu.style.top = 'auto'; }
  };
  function shut(back){
    if (!menu) return;
    const was = menu; menu = null; btn.setAttribute('aria-expanded', 'false');
    document.removeEventListener('mousedown', outside, true); removeEventListener('resize', place);
    uiMenuClose(was); if (back) btn.focus();
  }
  btn.onclick = e => {
    if (uiMenuRepeat(e)) return;
    if (menu) { shut(true); return; }
    menu = el('div', 'cmp-model-menu aw-model-menu'); menu.dataset.part = part;
    menu.setAttribute('role', 'dialog'); menu.setAttribute('aria-label', label);
    sheetEl.append(menu); place(); btn.setAttribute('aria-expanded', 'true');
    fill(menu, () => shut(true));
    uiMenuOpen(menu, btn);
    menu.addEventListener('keydown', ev => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); shut(true); } });
    document.addEventListener('mousedown', outside, true); addEventListener('resize', place);
  };
}

// Opens Agents and workflows with agent id's View agent, its model menu open too with
// opts.model (where another page says "Change Haskap's model"): the page is drawn, then the
// pop-up (drawAgentsAndWorkflows reads awState.show).
function awOpenAgent(id, opts){
  awState.tab = 'agents'; awState.show = {id, model: !!(opts && opts.model)};
  if (view.kind === 'profiles') render(); else open('profiles');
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

// One card: name, maker, what it does, model line, its View buttons (an agent's: View agent and
// its Spread pill, awPill).
function awCard(x, kind){
  const c = el('article', 'aw-card'); c.id = (kind === 'agent' ? 'agent-card-' : 'workflow-card-') + x.id; c.dataset.part = kind + '-card';
  const by = el('p', 'aw-by'); by.append('By ', awMaker(x.by)); by.dataset.part = 'card-by';
  c.append(el('h3', null, x.name), by, el('p', 'aw-does', x.does || ''));
  if (x.model) c.append(el('p', 'aw-model', x.model));
  // An agent's ⋯ (every agent but Haskap): its menu as a conversation's row has it (page/trash.js
  // openConvMenu), with Delete agent.
  if (kind === 'agent' && x.deletable && typeof openConvMenu === 'function') {
    const more = el('button', 'aw-card-more', '⋯'); more.type = 'button'; more.dataset.part = 'agent-card-more';
    more.setAttribute('aria-label', 'More for ' + x.name); more.setAttribute('aria-haspopup', 'menu'); more.title = 'More actions';
    more.onclick = e => { e.preventDefault(); e.stopPropagation();
      openConvMenu(more, {id: x.id, label: x.name, items: [{id: 'agent-menu-delete', label: 'Delete agent', danger: true,
        run: () => awDeleteAgent(x)}]}); };
    c.append(more);
  }
  const acts = el('div', 'aw-acts');
  const btn = (label, go, id) => { const b = el('button', 'ghost small', label); b.type = 'button'; b.onclick = go; if (id) b.dataset.part = id; acts.append(b); };
  if (kind === 'agent') { btn('View agent', () => awViewAgent(x), 'view-agent'); acts.append(awPill(x)); }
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
  // Each opens a new conversation with Haskap's own first message (page/new_planner.js).
  main.onclick = () => { if (awState.tab === 'agents') { if (typeof npStartAgent === 'function') npStartAgent(); }
    else if (typeof npStartWorkflow === 'function') npStartWorkflow(); else open('none'); };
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
  // A tooltip left from the page drawn before goes with it.
  for (const t of document.querySelectorAll('.aw-tip')) t.remove();
  awState.general = !!((lib.spread || {}).general);
  page.append(awSpreadBar());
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
  const want = awState.show; awState.show = null;
  const one = want && lib.agents.find(x => x.id === want.id);
  if (one) setTimeout(() => awViewAgent(one, {model: want.model}), 0);
}
