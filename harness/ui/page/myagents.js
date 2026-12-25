// harness/ui/page/myagents.js
// Purpose: Agents & workflows (the sidebar's page, #agent-profiles): every agent and workflow as
//   a card; the toolbar's How agents work together ▾ (awTogether: Spread models and In group chats
//   for every agent at once); View agent, for every agent (with
//   Change for its model, its models in order to reorder, add and remove (its roster, which
//   Spread models picks from; a built-in agent's default list, with Use the default list once
//   changed) with its small Spread models pill on that heading's line (hover or focus: what it
//   does), Delete, and Duplicate and Export for an agent of the person's, and the skills it
//   carries); View workflow (a step that is an agent opens its View agent) and View graph; the
//   split button's New agent and New workflow (made through Haskap, in a conversation that opens
//   with Haskap's own message: page/new_planner.js), Import and Export; and the import and
//   export dialogs.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html renderProfilesPage
//   (drawAgentsAndWorkflows) and the links that change Haskap's model (awOpenAgent);
//   page/new_planner.js (awOpenAgent, customAgentsData); page/trash.js (customAgentsData).
//
// A custom agent is an agent of the person's: its own name, purpose, instructions and tools
// (Haskap's selectable capabilities, harness.catalog.enforcement), its models, limits and project
// context. It is made, and changed, through a conversation with Haskap; the server derives what it
// may do from the tools chosen, and its name and instructions never grant anything. Its saved
// Context management and backups keep applying as saved: no page here edits them. Nothing here
// makes a model request.
const MYAGENTS_CSS = `
.myag-pre{max-height:320px;overflow:auto;font-size:12.5px;background:var(--panel);border-radius:var(--r-box);padding:10px 12px;margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.myag-preview{margin:0;padding-inline-start:18px;font-size:14px}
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
// A short confirmation: the Saved line above the message box, gone after a few seconds
// (page/notifications.js notifySaved); announced too.
function customNote(text){ notifySaved(text, {part: 'custom-note'}); }
// Sends method m with JSON body b to /api path p. Returns the answer, or {ok: false, error} when the
//   server cannot be reached.
const customSend = (p, m, b) => api(p, {method: m, headers: {'Content-Type': 'application/json'},
  body: b === undefined ? undefined : JSON.stringify(b)}).catch(e => ({ok: false, error: String(e.message || e)}));
// The first problem of an answer as one sentence ('' when none).
const customWhy = r => { const x = r && (r.problems || [])[0];
  return sentence((typeof x === 'string' ? x : x && x.message) || (r && (r.error || r.message)) || ''); };
// Every problem of an answer as sentences, joined ('' when none).
const customWhyAll = r => ((r && r.problems) || []).map(x => sentence(typeof x === 'string' ? x : x.message)).join(' ') || customWhy(r);
// The words of key `text` (T's, given no vars) as nodes to append: its texts with nodes[name]() in
//   place of each {name}, no empty text left ("By {who}" -> ['By ', <a>]).
const awWords = (text, nodes) => text.split(/\{(\w+)\}/).map((x, i) => i % 2 ? (nodes[x] ? nodes[x]() : '{' + x + '}') : x).filter(x => x !== '');
// Labels joined as words: "A", "A and B", "A, B and C".
const customAnd = xs => xs.length < 2 ? (xs[0] || '') : T('{list} and {last}', {list: xs.slice(0, -1).join(', '), last: xs[xs.length - 1]});

// Export: asks POST /api/custom/export for the file of {agent: id} or {workflow: id}, shows it, and
//   saves it to the browser's downloads with Download. The file never holds model choices, keys,
//   sign-ins, Web search, project context or any authorization (the server leaves them out).
async function customExport(what, name){
  const r = await customSend('/api/custom/export', 'POST', what);
  if (!r.ok || !r.file) { customNote(T('Not exported: {error}', {error: customWhy(r) || T('try again.')})); return; }
  const fileName = r.filename || r.name || 'haskap-export.json';
  const {body, foot, close} = sheet(T('Export {name}', {name}));
  body.append(el('p', null, T('The file holds the structure and your words only. Model choices, keys, sign-ins, Web search, project context and authorizations are not in it.')));
  const pre = el('pre', 'myag-pre', JSON.stringify(r.file, null, 2)); pre.id = 'custom-export-file'; pre.tabIndex = 0;
  pre.setAttribute('aria-label', T('The exported file'));
  body.append(pre);
  const cancel = el('button', null, T('Close')); cancel.type = 'button'; cancel.onclick = close;
  const dl = el('button', 'primary', T('Download')); dl.type = 'button'; dl.id = 'custom-export-download';
  dl.onclick = () => {
    const blob = new Blob([JSON.stringify(r.file, null, 2) + '\n'], {type: 'application/json'});
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = fileName; document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
    close(); customNote(T('Sent to your browser as {name}.', {name: a.download}));
  };
  foot.append(cancel, dl);
}

// Import: reads a file the person picks (JSON, at most 256 KB), asks POST /api/custom/import for its
//   preview (what each agent can do; nothing written), then imports it on Import and opens what was
//   made (its View agent in Agents & workflows). An imported item has no model, Web search Off,
//   and neither project context nor Web access until the person changes them. A refused file says
//   why, and nothing is written.
function customImport(trigger){
  const input = el('input'); input.type = 'file'; input.accept = 'application/json,.json'; input.hidden = true;
  input.id = 'custom-import-file'; document.body.append(input);
  input.onchange = async () => {
    const f = input.files && input.files[0]; input.remove();
    if (!f) return;
    if (f.size > 256 * 1024) { customNote(T('Not imported: the file is larger than 256 KB.')); return; }
    let file;
    try { file = JSON.parse(await f.text()); } catch (e) { customNote(T('Not imported: the file is not JSON.')); return; }
    await customImportFile(file, trigger);
  };
  input.click();
}
// The preview and Import of parsed file contents (customImport). Exposed for the keyboard-free tests.
async function customImportFile(file, trigger){
  const r = await customSend('/api/custom/import', 'POST', {file, confirm: false});
  const {body, foot, close} = sheet(T('Import'));
  const why = el('p', 'problem'); why.id = 'custom-import-why'; why.setAttribute('role', 'alert');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = close;
  if (!r.ok || !r.preview) {
    body.append(el('p', null, T('This file cannot be imported. Nothing was written.')), why);
    why.textContent = customWhyAll(r);
    foot.append(cancel); return;
  }
  const pv = r.preview;
  body.append(el('p', null, pv.kind === 'agent' ? T('Agent: {name}', {name: pv.name}) : T('Workflow: {name}', {name: pv.name})));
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
  const go = el('button', 'primary', T('Import')); go.type = 'button'; go.id = 'custom-import-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const done = await customSend('/api/custom/import', 'POST', {file, confirm: true});
    if (!done.ok) { go.disabled = false; why.textContent = customWhyAll(done) || T('Not imported.'); return; }
    close(); customAgentsData = null; if (typeof myWorkflowsData !== 'undefined') myWorkflowsData = null;
    const agent = done.agent || ((done.agents || [])[0] && typeof done.agents[0] === 'object' ? done.agents[0] : null);
    const aid = agent ? agent.id : typeof (done.agents || [])[0] === 'string' ? done.agents[0] : '';
    const made = (done.workflow || agent || {}).name;
    customNote(made ? T('{name} imported.', {name: made}) : T('The file imported.'));
    if (aid) awOpenAgent(aid); else if (view.kind === 'profiles') render();
  };
  foot.append(cancel, go);
  void trigger;
}

// ------------------------------------------------------------------ Agents & workflows
// The page the sidebar's "Agents & workflows" opens: tabs Agents (N) · Workflows (N), each a
//   grid of cards (its name, "By @haskap-oss" or "By @<your GitHub user>" linked to that GitHub
//   page, what it does and its model line; every agent but Haskap has a ⋯ with Delete agent);
//   View agent (the mockup's A1: a centred pop-up with its name, its @handle under it for one that
//   joins conversations, what it does, then rows Runs (each catalog entry or skill it runs, linked
//   to its project), Model (with Change, but for a guest), Made by and Joins; its models in order
//   with its Spread models pill; a quiet footer with Duplicate and Export for an agent of the
//   person's, and Delete); a workflow's View workflow (its steps in order, Haskap's checks, what
//   it delivers, and a quiet footer with Rename and Delete, as its card's ⋯ has them) and View graph (a wide pop-up, drawn by page/graph.js); at the top right the
//   How agents work together ▾, then one split button: New agent ▾ (New workflow ▾ on the
//   Workflows tab), whose ▾ holds Import an agent, Export all agents, Apply recommended setup and
//   Restore previous models (on the Workflows tab: Import a workflow and Export all workflows,
//   POST /api/agents/import-workflows and export-workflows). Reads GET /api/agents/library
//   (harness.ui.agents_page).
const AW_CSS = `
.aw-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
.aw-head .tabs{margin:0}
.aw-split{display:inline-flex;position:relative}
.aw-split > button:first-child{border-start-end-radius:0;border-end-end-radius:0}
.aw-split > button.aw-more{border-start-start-radius:0;border-end-start-radius:0;border-inline-start:1px solid color-mix(in srgb,var(--on-accent) 35%,transparent);padding:0 10px;min-width:0}
.aw-split > button{height:36px;min-height:36px;margin:0}
.aw-split > button:first-child{padding:0 14px}
.aw-split > button.aw-more{width:34px;padding:0;display:grid;place-items:center}
.aw-more svg{width:12px;height:12px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;transition:transform .2s ease}
.aw-more[aria-expanded=true] svg{transform:rotate(180deg)}
.aw-menu{position:absolute;inset-inline-end:0;top:calc(100% + 6px);z-index:30;display:grid;min-width:230px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-md)}
.aw-menu button{justify-content:flex-start;text-align:start;border:0;background:transparent;min-height:36px;padding:0 12px;font-weight:400}
.aw-menu button:hover,.aw-menu button:focus-visible{background:var(--accent-soft)}
.aw-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(250px,100%),1fr));gap:12px;margin-top:14px}
.aw-card{display:flex;flex-direction:column;gap:6px;min-width:0;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:14px 16px}
.aw-card h3{margin:0;font-size:16px;overflow-wrap:anywhere}
.aw-card .aw-by{margin:0;font-size:12.5px;color:var(--link)}
.aw-card .aw-does{margin:0;font-size:13.5px;color:var(--ink);flex:1}
.aw-card .aw-model{margin:0;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.aw-card [data-part=before-merge-pushed]{display:flex;flex-direction:column;gap:6px;border-inline-start:2px solid var(--line);padding-inline-start:10px;margin:4px 0}
.aw-card [data-part=before-merge-pushed] .problem{margin:0}.aw-card [data-part=before-merge-pushed] .problem:empty{display:none}
.aw-card .aw-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:4px}
.aw-empty{color:var(--dim);margin:14px 0 0}
.aw-wf-empty{grid-column:1/-1}
.modal.aw-doc .sheet{width:min(760px,100%)}
.aw-doc .aw-by{margin:0 0 6px;color:var(--dim);font-size:13px}
.aw-doc .aw-joins{margin:0 0 10px;padding:6px 10px;border-radius:var(--r-box);background:var(--accent-soft);color:var(--ink);font-size:13.5px}
.aw-doc .aw-row{display:grid;grid-template-columns:12em minmax(0,1fr);gap:4px 16px;padding:10px 0;border-top:1px solid var(--line-soft);min-width:0}
.aw-doc .aw-row > h4{margin:0;font-size:13px;font-weight:600;color:var(--dim)}
.aw-doc .aw-row > div{min-width:0;font-size:14px;overflow-wrap:anywhere}
.aw-doc .aw-row ul,.aw-doc .aw-row ol{margin:0;padding-inline-start:18px;display:grid;gap:4px}
.aw-doc .aw-row details summary{cursor:pointer}
.aw-doc .aw-row details p{white-space:pre-wrap;margin:6px 0 0;font-size:13px}
.aw-doc .aw-kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;margin:0}
.aw-doc .aw-kv dt{color:var(--dim)} .aw-doc .aw-kv dd{margin:0}
.aw-doc .aw-tag{font-size:11.5px;color:var(--dim);margin-inline-start:6px}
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
.aw-agent .aw-run .gh-mark{vertical-align:-2px;margin-inline-end:7px}
.aw-agent .aw-run .dim{color:var(--dim);font-size:inherit}
.aw-agent .mono{font-family:var(--mono);font-size:13px}
.aw-agent .aw-change{min-height:0;padding:0 2px;margin-inline-start:4px;border:0;background:none;color:var(--link);font:inherit;font-size:13px;
  text-decoration:underline;text-underline-offset:2px;cursor:pointer;vertical-align:baseline}
.aw-agent .aw-change[aria-expanded=true]{text-decoration-thickness:2px}
.aw-agent .aw-change:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:min(4px,var(--r-cap))}
.aw-maker{color:var(--link)}
.aw-acts2 .aw-del{margin-inline-start:auto}
/* View agent's roster: its models in order, each with a grip, Move up, Move down and Remove. */
.aw-roster{display:grid;gap:8px;margin-top:18px;padding-top:12px;border-top:1px solid var(--line-soft)}
.aw-roster h4{margin:0;font-size:14px;font-weight:600;color:var(--ink)}
.aw-roster-list{list-style:none;margin:0;padding:0;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));overflow:hidden;background:var(--raised)}
.aw-roster-row{display:flex;align-items:center;gap:8px;min-height:40px;padding-block:4px;padding-inline:12px 6px;border-top:1px solid var(--line-soft);font-size:14px}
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
.aw-card .aw-card-more{position:absolute;top:10px;inset-inline-end:10px;width:28px;height:28px;min-height:0;padding:0;border:0;border-radius:var(--r-box);
  background:none;color:var(--dim);font-size:16px;line-height:1;display:grid;place-items:center;cursor:pointer}
.aw-card .aw-card-more:hover,.aw-card .aw-card-more[aria-expanded=true]{background:var(--line-soft);color:var(--ink)}
.aw-card .aw-card-more:focus-visible{outline:2px solid var(--link);outline-offset:1px}
.aw-card:has(.aw-card-more) h3{padding-inline-end:30px}
.cmp-model-menu.cmp-models.aw-model-menu{position:fixed;z-index:60;bottom:auto;max-width:calc(100vw - 16px)}
.aw-agent .aw-acts2{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px;padding-top:12px;border-top:1px solid var(--line-soft)}
@media(max-width:620px){.aw-agent .aw-facts{gap:9px 16px}}
.modal.aw-pop .foot2:empty{display:none}
.aw-pop .aw-joins{margin:0;padding:0;background:none;border-radius:0;font-size:13px;color:var(--link)}
.aw-pop .aw-lead{margin:0;font-size:15.5px;color:var(--ink)}
.aw-pop .aw-instr summary{cursor:pointer;color:var(--dim);font-size:13.5px}
.aw-pop .aw-instr p{margin:8px 0 0;padding-block:4px;padding-inline:12px 0;border-inline-start:2px solid var(--accent-ring);white-space:pre-wrap;font-size:14px;color:var(--dim)}
.aw-pop .aw-row{grid-template-columns:190px minmax(0,1fr);gap:4px 18px;padding:12px 0}
.aw-pop .aw-row > h4{font-size:14px;color:var(--ink)}
.aw-pop .aw-row ul{list-style:none;padding:0;gap:6px}
.aw-pop .aw-row ul li > span.aw-what{display:block;color:var(--dim);font-size:13px}
.aw-pop .aw-row > div > p{margin:0}
.aw-pop .aw-row > div > .ghost{margin-top:6px}
.aw-pop .aw-acts2{display:flex;gap:8px;flex-wrap:wrap;border-top:1px solid var(--line-soft);padding-top:12px}
@media(max-width:620px){.modal.aw-pop{padding:12px}.aw-pop-head{padding:14px 14px 0}.aw-pop-by{padding:4px 14px 0}.modal.aw-pop .sheet>.body{padding:10px 14px 14px}}
@media(max-width:560px){.aw-doc .aw-row{grid-template-columns:minmax(0,1fr)}}
/* Spread models: the toolbar's one button for all, and each View agent's small pill on its
   models' heading line. */
.aw-tools{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.aw-roster-head{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap}
.aw-roster-head > h4{flex:1;min-width:0;overflow-wrap:anywhere}
.aw-roster-head > .aw-spread-pill{flex:none}
.aw-together > button{display:inline-flex;align-items:center;gap:7px;height:36px;min-height:36px;margin:0;padding:0 12px 0 14px;white-space:nowrap}
@media(max-width:480px){.aw-together > button > span{display:none}.aw-together > button{padding:0 10px;gap:4px}
  .aw-together > .aw-tg-panel{inset-inline-start:0;inset-inline-end:auto}}
.aw-tg-ic{width:15px;height:15px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.aw-tg-panel{width:min(360px,calc(100vw - 24px));padding:14px 16px;gap:14px;text-align:start}
.aw-tg-sec{display:grid;gap:6px;justify-items:start}
.aw-tg-sec + .aw-tg-sec{border-top:1px solid var(--line-soft);padding-top:14px}
.aw-tg-t{display:flex;align-items:center;gap:7px;font-weight:600;font-size:13.5px}
.aw-tg-d{margin:0;color:var(--dim);font-size:12.5px;line-height:1.45}
.aw-tg-foot{margin:0;color:var(--faint);font-size:12px}
.aw-tg-panel .aw-seg{margin-top:2px}
.aw-tg-panel [data-part=effort-all] > button{padding:0 6px;font-size:12.5px}
.aw-tg-panel .switch[aria-checked=mixed] .switch-track{background:color-mix(in srgb,var(--accent) 45%,var(--line))}
/* Its switch says how many are on ("On for all", "On for 3 of 7"), not the settings' On and Off. */
.aw-tg-panel button.set-sw .switch-label{display:inline;font-size:13px;font-weight:600;color:var(--ink)}
.aw-tg-panel button.set-sw[aria-checked]::after{content:none}
/* In group chats: a segmented control of its levels, and what the chosen one does. */
.aw-acting{display:grid;gap:8px;min-width:0}
.aw-seg{display:inline-flex;flex-wrap:wrap;justify-self:start;max-width:100%;border:1px solid var(--line);border-radius:min(10px,var(--r-cap));overflow:hidden}
.aw-seg > button{border:0;border-radius:0;min-height:34px;padding:0 12px;background:transparent;color:var(--dim);font-size:13px;font-weight:500;box-shadow:none}
.aw-seg > button + button{border-inline-start:1px solid var(--line)}
.aw-seg > button[aria-checked=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.aw-seg > button:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.aw-acting-said{margin:0;font-size:12.5px}
.aw-swatches{display:flex;flex-wrap:wrap;align-items:center;gap:8px;position:relative}
.aw-swatch{display:grid;place-items:center;width:28px;height:28px;min-height:28px;padding:0;border-radius:50%;border:0;background:var(--agent-color);box-shadow:none}
.aw-swatch[aria-checked=true]{background:var(--agent-color);color:var(--panel);outline:2px solid var(--agent-color);outline-offset:2px}
.aw-swatch:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.aw-swatch-custom{background:conic-gradient(from 0deg,#e11d48,#d97706,#16a34a,#0284c7,#7c3aed,#e11d48)!important;border-color:var(--agent-color)}
.aw-swatch-custom[aria-checked=true]{outline:2px solid var(--agent-color);outline-offset:2px}
.aw-color-pick{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.aw-color input.aw-hex{width:96px;flex:none;min-height:32px;height:32px;font-family:var(--mono);font-size:12.5px;padding:0 8px}
.aw-pic{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.aw-mark{display:grid;place-items:center;width:44px;height:44px;border-radius:50%;border:2px solid var(--agent-color,var(--st-warning));color:var(--agent-color,var(--st-warning));background:var(--panel);font-weight:700;font-size:16px;flex:none}
.aw-mark[data-avatar]{color:transparent;background:var(--agent-avatar) center/cover no-repeat,var(--panel)}
.aw-mark-sm{display:inline-grid;width:26px;height:26px;font-size:11.5px;line-height:1;border-width:1.5px;vertical-align:middle;margin:-4px 8px 0 0;box-sizing:border-box}
[dir=rtl] .aw-mark-sm{margin:-4px 0 0 8px}
.aw-mark-sm::before{content:attr(data-letter)}
.aw-mark-sm[data-avatar]::before{content:none}
.aw-mark.aw-mark-logo{border:1px solid var(--line);background:var(--raised) url("/assets/haskap-oss.svg") center/90% auto no-repeat}
.aw-mark-sm.aw-mark-logo::before{content:none}
.aw-roster .aw-spread-pill{display:inline-flex;align-items:center;gap:6px;height:28px;min-height:28px;margin:0;padding:0 11px;border:1px solid var(--line);
  border-radius:min(999px,var(--r-cap));background:transparent;color:var(--dim);font:inherit;font-size:12.5px;font-weight:500;white-space:nowrap;cursor:pointer;box-shadow:none}
.aw-roster .aw-spread-pill:hover{background:var(--line-soft);color:var(--ink)}
.aw-spread-dot{flex:none;display:inline-flex;width:14px;height:14px}
.aw-spread-dot svg{display:block;width:100%;height:100%;overflow:visible}
.aw-spread-dot path{fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.aw-roster .aw-spread-pill[aria-pressed=true],.aw-roster .aw-spread-pill[aria-pressed=true]:hover{background:var(--accent);color:var(--on-accent);font-weight:600;border-color:var(--accent)}
.aw-roster .aw-spread-pill[aria-pressed=true]:hover{background:color-mix(in srgb,var(--accent) 88%,var(--ink))}
.aw-roster .aw-spread-pill:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.aw-tip{position:fixed;z-index:1000;width:min(320px,calc(100vw - 16px));max-height:min(440px,calc(100vh - 16px));overflow:auto;
  padding:12px 14px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);color:var(--ink);
  box-shadow:var(--shadow-lg);font-size:12.5px;font-weight:400;line-height:1.5;white-space:normal;overflow-wrap:anywhere;pointer-events:none}
.aw-tip a{pointer-events:auto}
.aw-tip p{margin:0}
@media(max-width:520px){.aw-tip{width:calc(100vw - 16px)}}
.aw-roster-default{margin:0;font-size:12.5px;color:var(--dim)}
.aw-pop .aw-step-agent{min-height:0;padding:0 2px;margin-inline-start:8px;border:0;background:none;color:var(--link);font:inherit;font-size:13px;
  text-decoration:underline;text-underline-offset:2px;cursor:pointer;vertical-align:baseline}
.aw-pop .aw-step-agent:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:min(4px,var(--r-cap))}
.aw-roster-acts{display:flex;flex-wrap:wrap;gap:8px}.aw-roster-acts > button[hidden]{display:none}
`;
(() => { const s = document.createElement('style'); s.id = 'aw-css'; s.textContent = AW_CSS; document.head.append(s); })();

// tab: the tab shown; login: the person's GitHub user ('' when not connected, null unread); show:
//   the View agent to open once the page is drawn ({id, model}, awOpenAgent), or null.
//   agents: the agents last drawn (GET /api/agents/library), whose "spread" the button counts.
const awState = {tab: 'agents', login: null, show: null, agents: []};

// ------------------------------------------------------------------ Spread models
// Each agent's own Spread models pill sits on its View agent's "X’s models, in order" line
// (awSpreadPill; POST /api/agents/<id>/spread, default on). The toolbar's How agents work together
// panel has one switch for every agent's pill at once (awTogether; POST /api/agents/spread): "On
// for all", "Off for all" or "On for 3 of 7". Haskap has none: a plan's own switch is on its card
// (page/plan.js hostPlanSpread).
// Hovering or focusing either shows what it does (a tooltip, .aw-tip).

let awTipId = 0, awTipOpen = null;

// A tooltip on `anchor` shown while it (or the tip) is hovered or it has keyboard focus, gone
// as soon as neither holds or the anchor is redrawn away (Escape hides it too), filled by
// fill(tip) each time it shows; positioned under it (above when there is no room), inside the
// window. Returns {refresh()} (fills it again while it is shown).
function awTip(anchor, fill){
  const tip = el('div', 'aw-tip'); tip.id = 'aw-tip-' + (++awTipId); tip.setAttribute('role', 'tooltip');
  tip.dataset.part = 'spread-tip';
  const place = () => {
    if (!tip.isConnected) return;
    if (!anchor.isConnected) { hide(); return; }
    const r = anchor.getBoundingClientRect(), m = 8, gap = 8;
    tip.style.width = Math.min(320, innerWidth - m * 2) + 'px';
    const h = Math.min(tip.scrollHeight, innerHeight - m * 2), w = Math.min(tip.offsetWidth, innerWidth - m * 2);
    // Its inline start on the anchor's (the right edge on a right-to-left page).
    const start = getComputedStyle(anchor).direction === 'rtl' ? r.right - w : r.left;
    const left = Math.max(m, Math.min(start, innerWidth - w - m));
    const top = r.bottom + gap + h <= innerHeight - m ? r.bottom + gap : Math.max(m, r.top - h - gap);
    tip.style.left = Math.round(left) + 'px'; tip.style.top = Math.round(top) + 'px';
  };
  // Fills it, and gives its words to the anchor for a screen reader (shown or not).
  const draw = () => { tip.textContent = ''; fill(tip);
    anchor.setAttribute('aria-description', [...tip.children].map(c => c.textContent).join(' ')); };
  // While shown, it is checked a few times a second: it goes once neither the anchor nor the tip
  // is under the pointer and the anchor has no keyboard focus, or once the anchor is gone (a
  // click that redraws the toolbar), so it never outlives what it describes.
  // clicked: the anchor's focus came from a pointer press, which does not keep it shown.
  let watch = 0, clicked = false;
  const focused = () => document.activeElement === anchor && !clicked;
  const wanted = () => anchor.isConnected && (anchor.matches(':hover') || tip.matches(':hover') || focused());
  function hide(){
    clearInterval(watch); watch = 0;
    tip.remove(); anchor.removeAttribute('aria-describedby');
    if (awTipOpen === hide) awTipOpen = null;
    removeEventListener('scroll', place, true); removeEventListener('resize', place);
  }
  function show(){
    if (awTipOpen && awTipOpen !== hide) awTipOpen();
    awTipOpen = hide; draw();
    if (!tip.isConnected) { document.body.append(tip); addEventListener('scroll', place, true); addEventListener('resize', place); }
    anchor.setAttribute('aria-describedby', tip.id); place();
    if (!watch) watch = setInterval(() => { if (!wanted()) hide(); }, 250);
  }
  anchor.addEventListener('mouseenter', show);
  // Leaving the anchor hides it, unless the pointer went onto the tip or the anchor has keyboard
  // focus (a click's focus does not keep it).
  anchor.addEventListener('mouseleave', e => { if (!tip.contains(e.relatedTarget) && !focused()) hide(); });
  tip.addEventListener('mouseleave', e => { if (e.relatedTarget !== anchor && !anchor.contains(e.relatedTarget) && !focused()) hide(); });
  anchor.addEventListener('pointerdown', () => { clicked = true; });
  anchor.addEventListener('focus', () => { if (!clicked) show(); });
  anchor.addEventListener('blur', () => { clicked = false; hide(); });
  anchor.addEventListener('keydown', e => { if (e.key === 'Escape' && tip.isConnected) { e.preventDefault(); e.stopPropagation(); hide(); } });
  // Its words for a screen reader before it is first shown, too (once the anchor is drawn).
  queueMicrotask(draw);
  return {refresh(){ draw(); place(); }};
}

// Every pill as the server now has them ({id: bool}): the agents drawn, the button and any pill
// shown are drawn again.
function awSpreadSet(pills){
  for (const a of awState.agents) if (a.id in pills) a.spread = !!pills[a.id];
  for (const x of document.querySelectorAll('[data-part=agent-spread-pill], [data-part=spread-all]'))
    if (typeof x.awRedraw === 'function') x.awRedraw(pills);
}

// What agent a's pill does, in one paragraph.
function awPillWords(a){
  return T('When on, {name} tries to use a model of a different family from every other agent in the conversation, whatever they’re on: if they’re all on Claude, it takes the first model on its list that isn’t Claude. When off, it uses the first available model on its list.', {name: a.name});
}

// Spread models' mark: a trefoil knot (MathWorld: x = sin t + 2 sin 2t, y = cos t − 2 cos 2t,
// z = sin 3t), drawn flat on a 24×24 grid: where it crosses itself, the pass farther away (lower
// z) is cut either side of the nearer one, so it reads as woven. Returns: its path data, worked
// out once.
let awSpreadD = '';
function awSpreadPath(){
  if (awSpreadD) return awSpreadD;
  const n = 240, gap = 2.5, P = [];
  for (let i = 0; i < n; i++) {
    const t = 2 * Math.PI * i / n;
    P.push([Math.sin(t) + 2 * Math.sin(2 * t), Math.cos(t) - 2 * Math.cos(2 * t), Math.sin(3 * t)]);
  }
  const xs = P.map(p => p[0]), ys = P.map(p => p[1]);
  const lo = [Math.min(...xs), Math.min(...ys)], hi = [Math.max(...xs), Math.max(...ys)];
  const k = (24 - 2 * 2.6) / Math.max(hi[0] - lo[0], hi[1] - lo[1]);
  const pt = P.map(p => [12 + (p[0] - (lo[0] + hi[0]) / 2) * k, 12 - (p[1] - (lo[1] + hi[1]) / 2) * k, p[2]]);
  // A point is cut when another pass, far along the curve and nearer the viewer, runs close by.
  const cut = pt.map((a, i) => pt.some((b, j) => Math.min(Math.abs(i - j), n - Math.abs(i - j)) > n / 8
    && b[2] > a[2] && Math.hypot(a[0] - b[0], a[1] - b[1]) < gap));
  const start = cut.indexOf(true);
  const runs = []; let cur = [];
  for (let m = 1; m <= n; m++) {
    const i = (start + m) % n;
    if (cut[i]) { if (cur.length > 1) runs.push(cur); cur = []; } else cur.push(pt[i]);
  }
  if (cur.length > 1) runs.push(cur);
  awSpreadD = runs.map(r => 'M' + r.map(p => p[0].toFixed(2) + ' ' + p[1].toFixed(2)).join('L')).join(' ');
  return awSpreadD;
}

// Returns: Spread models' mark as an element of class cls, in the ink around it (also the plan card's:
// page/plan.js hostPlanSpread); a screen reader passes over it, as its words stand beside it.
function awSpreadMark(cls){
  const dot = el('span', cls), ns = 'http://www.w3.org/2000/svg'; dot.setAttribute('aria-hidden', 'true');
  const svg = document.createElementNS(ns, 'svg'), knot = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24'); knot.setAttribute('d', awSpreadPath()); svg.append(knot); dot.append(svg);
  return dot;
}

// Agent a's small "Spread models" pill (a toggle, aria-pressed), saved at once. Returns it.
function awSpreadPill(a){
  const b = el('button', 'aw-spread-pill'); b.type = 'button'; b.dataset.part = 'agent-spread-pill'; b.dataset.agent = a.id;
  b.id = 'agent-spread-' + a.id; b.setAttribute('aria-label', T('Spread models for {name}', {name: a.name}));
  // On or off is the pill's own fill (aria-pressed).
  b.append(awSpreadMark('aw-spread-dot'), el('span', null, T('Spread models')));
  let busy = false;
  const draw = () => b.setAttribute('aria-pressed', String(a.spread !== false));
  awTip(b, t => t.append(el('p', null, awPillWords(a))));
  b.onclick = async () => {
    if (busy) return;
    busy = true;
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/spread', 'POST', {on: a.spread === false});
    busy = false;
    if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
    a.spread = !!r.on;
    awSpreadSet((r.spread && r.spread.agents) || {[a.id]: a.spread});
    if (typeof announce === 'function') announce(a.spread ? T('Spread models is on for {name}.', {name: a.name}) : T('Spread models is off for {name}.', {name: a.name}));
  };
  b.awRedraw = pills => { if (pills && a.id in pills) a.spread = !!pills[a.id]; draw(); };
  draw();
  return b;
}

// The agents' colors (harness.haskap_agents.colors.PALETTE), each with its name.
// Shown in the rainbow's order (red to pink); the order agents are given them in is the palette's
// own (harness.haskap_agents.colors.PALETTE), so the first agents' colors are far apart.
const AW_COLORS = [['rose', T('Rose')], ['orange', T('Orange')], ['amber', T('Yellow')], ['green', T('Green')],
  ['teal', T('Teal')], ['sky', T('Sky blue')], ['violet', T('Violet')], ['fuchsia', T('Fuchsia')]];

// The shorter side, in pixels, a chosen picture is made before it is sent (twice the server's 160).
const AW_PIC_PX = 320;

// Agent a's look in group chats, in its View agent: its mark as the chat shows it (its first
// letter, or its picture, in a ring of its color), Upload a picture and Remove picture (POST
// /api/agents/<id>/avatar: a PNG, JPEG or WebP, re-encoded by the server as a small square), then
// its color: the eight named ones, and Custom (any color: the system's picker or a hex code; an
// agent past the eighth is given one of its own, shown as Custom). Each change is saved at once
// and said in the Saved line; the cards show it at once, the chat from its next draw. Returns the section.
function awColor(a){
  const sec = el('section', 'aw-acting aw-color'); sec.dataset.part = 'agent-color';
  const head = el('h4', null, T('How it looks in group chats')); head.id = 'agent-color-head-' + a.id;
  const save = async (color, name) => {
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/color', 'POST', {color});
    if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return false; }
    a.color = r.color; draw(); if (typeof agentMarksRedraw === 'function') agentMarksRedraw(a.id, a.color, a.avatar || ''); customNote(T('{name}’s color: {color}.', {name: a.name, color: name}));
    return true;
  };
  // Its mark, as the chat draws it.
  const mark = el('span', 'aw-mark', (a.name || '?')[0].toUpperCase()); mark.setAttribute('aria-hidden', 'true'); mark.dataset.part = 'agent-mark';
  const file = el('input'); file.type = 'file'; file.accept = 'image/png,image/jpeg,image/webp'; file.hidden = true; file.dataset.part = 'agent-avatar-file';
  const up = el('button', 'ghost small', T('Upload a picture')); up.type = 'button'; up.dataset.part = 'agent-avatar-upload'; up.onclick = () => file.click();
  const rm = el('button', 'ghost small', T('Remove picture')); rm.type = 'button'; rm.dataset.part = 'agent-avatar-remove';
  const sendPic = async body => {
    up.disabled = rm.disabled = true; const was = up.textContent; if (body.data) up.textContent = T('Saving…');
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/avatar', 'POST', body);
    up.disabled = rm.disabled = false; up.textContent = was;
    if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
    a.avatar = r.avatar || ''; draw(); if (typeof agentMarksRedraw === 'function') agentMarksRedraw(a.id, a.color, a.avatar);
    customNote(a.avatar ? T('{name}’s picture is saved.', {name: a.name}) : T('{name}’s picture is removed.', {name: a.name}));
  };
  // A picture is made small here first (the server keeps it at 160 px), so a photo of any size can
  // be chosen; one the browser cannot read is sent as it is, for the server's answer, if small enough.
  file.onchange = async () => {
    const f = file.files && file.files[0]; file.value = '';
    if (!f) return;
    let data = '';
    try {
      const bmp = await createImageBitmap(f), k = Math.min(1, AW_PIC_PX / Math.min(bmp.width, bmp.height));
      const cv = el('canvas'); cv.width = Math.max(1, Math.round(bmp.width * k)); cv.height = Math.max(1, Math.round(bmp.height * k));
      cv.getContext('2d').drawImage(bmp, 0, 0, cv.width, cv.height); bmp.close();
      data = cv.toDataURL('image/png');
    } catch (_) {
      if (f.size > 5 * 1024 * 1024) { customNote(T('A picture is at most 5 MB.')); return; }
      data = await new Promise(ok => { const rd = new FileReader(); rd.onload = () => ok(String(rd.result || '')); rd.onerror = () => ok(''); rd.readAsDataURL(f); });
    }
    if (data) sendPic({data});
  };
  rm.onclick = () => sendPic({remove: true});
  const pic = el('div', 'aw-pic'); pic.append(mark, up, rm, file);
  // Its color: the named ones, then Custom with the system's picker and a hex code.
  const row = el('div', 'aw-swatches'); row.setAttribute('role', 'radiogroup'); row.setAttribute('aria-labelledby', head.id);
  const pick = el('input'); pick.type = 'color'; pick.className = 'aw-color-pick'; pick.dataset.part = 'agent-color-pick';
  pick.setAttribute('aria-label', T('Choose a color'));
  const hex = el('input'); hex.type = 'text'; hex.className = 'aw-hex'; hex.maxLength = 7; hex.spellcheck = false; hex.dataset.part = 'agent-color-hex';
  hex.placeholder = '#7c3aed'; hex.setAttribute('aria-label', T('Color as a hex code, such as #7c3aed'));
  const custom = el('button', 'aw-swatch aw-swatch-custom'); custom.type = 'button'; custom.setAttribute('role', 'radio');
  custom.dataset.part = 'agent-color-custom'; custom.setAttribute('aria-label', T('Custom color')); custom.title = T('Custom color');
  // Custom: the hex field shows, and the system's picker opens.
  custom.onclick = () => { hex.hidden = false; pick.click(); };
  const putHex = async v => {
    v = String(v || '').trim().toLowerCase(); if (/^[0-9a-f]{6}$/.test(v)) v = '#' + v;
    if (!/^#[0-9a-f]{6}$/.test(v)) { customNote(T('A color is a hex code, such as #7c3aed.')); hex.value = /^#/.test(a.color) ? a.color : ''; return; }
    if (v !== a.color) await save(v, v);
  };
  pick.onchange = () => putHex(pick.value);
  hex.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); putHex(hex.value); } };
  hex.onchange = () => putHex(hex.value);
  const all = [...AW_COLORS.map(([key, name]) => {
    const b = el('button', 'aw-swatch'); b.type = 'button'; b.setAttribute('role', 'radio');
    b.dataset.color = key; b.dataset.part = 'agent-color-' + key; b.setAttribute('aria-label', name); b.title = name;
    b.style.setProperty('--agent-color', agentColorCss(key));
    b.onclick = () => { if (a.color !== key) save(key, name); };
    return b;
  }), custom];
  all.forEach((b, i) => {
    b.onkeydown = e => {
      const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return; e.preventDefault(); all[(i + d + all.length) % all.length].focus();
    };
    row.append(b);
  });
  row.append(pick, hex);
  function draw(){
    const isHex = /^#[0-9a-f]{6}$/i.test(a.color || '');
    for (const b of all) { const on = b === custom ? isHex : b.dataset.color === a.color; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1; }
    custom.style.setProperty('--agent-color', isHex ? agentColorCss(a.color) : 'var(--line)');
    if (isHex) { pick.value = a.color; hex.value = a.color; } else hex.value = '';
    hex.hidden = !isHex && document.activeElement !== hex;
    mark.style.setProperty('--agent-color', agentColorCss(a.color));
    if (typeof agentAvatarOn === 'function') agentAvatarOn(mark, a.id, a.avatar || '');
    rm.hidden = !a.avatar;
  }
  sec.append(head, pic, row);
  draw();
  return sec;
}

// Haskap's look in group chats, in its View agent: its logo, which stays (it has no color or picture
// to choose). Returns the section.
function awHaskapLook(){
  const sec = el('section', 'aw-acting aw-color'); sec.dataset.part = 'agent-color';
  const mark = el('span', 'aw-mark aw-mark-logo'); mark.setAttribute('aria-hidden', 'true'); mark.dataset.part = 'agent-mark';
  const pic = el('div', 'aw-pic'); pic.append(mark, el('span', 'dim', T('Haskap’s mark is its logo, and stays as it is.')));
  sec.append(el('h4', null, T('How it looks in group chats')), pic);
  return sec;
}

// The levels of taking part in group chats (harness.haskap_agents.acting), in order: [level,
// name, what it does]; Haskap has the first two, worded for it.
function awActingLevels(a){
  if (a.id === 'haskap') return [
    ['ask', T('Asks first'), T('Before it replies to the agents’ points, and revises the plan from them, it asks you: Let Haskap reply or Not now.')],
    ['join', T('Replies on its own'), T('It replies to the agents’ points, and revises the plan from them, as it sees fit.')]];
  return [
    ['ask', T('Asks first'), T('It answers when you @mention it. When something comes up in its area, it asks you first: “{name} has something to add”, with Let it speak and Not now.', {name: a.name})],
    ['join', T('Joins in'), T('It answers when you @mention it, and joins in on its own when something comes up in its area.')],
    ['team', T('Works with others'), T('It joins in, and may @mention another agent here to ask it something, which then answers. When the agents agree, or you must decide, it @mentions you, and you get a notification.')]];
}

// Every agent's level as the server now has it ({id: level}): the agents drawn, the control for all
// and any control shown are drawn again.
function awActingSet(levels){
  for (const a of awState.agents) if (a.id in levels) a.acting = levels[a.id];
  for (const x of document.querySelectorAll('[data-part=agent-acting], [data-part=acting-all]'))
    if (typeof x.awRedraw === 'function') x.awRedraw(levels);
}

// Agent a's "In group chats" row of its View agent: a three-way control (two for Haskap) and what
// the chosen level does; saved at once and said in the Saved line. Returns the section.
function awActing(a){
  const sec = el('section', 'aw-acting'); sec.dataset.part = 'agent-acting';
  const head = el('h4', null, T('In group chats')); head.id = 'agent-acting-head-' + a.id;
  const seg = el('div', 'aw-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-labelledby', head.id);
  const said = el('p', 'aw-acting-said dim'); said.dataset.part = 'agent-acting-said';
  const levels = awActingLevels(a);
  let busy = false;
  const draw = () => {
    const now = a.acting || 'ask';
    for (const b of seg.children) { const on = b.dataset.level === now; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1; }
    said.textContent = (levels.find(l => l[0] === now) || levels[0])[2];
  };
  for (const [lv, name] of levels) {
    const b = el('button', null, name); b.type = 'button'; b.setAttribute('role', 'radio'); b.dataset.level = lv; b.dataset.part = 'agent-acting-' + lv;
    b.onclick = async () => {
      if (busy || (a.acting || 'ask') === lv) return;
      busy = true;
      const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/acting', 'POST', {level: lv});
      busy = false;
      if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
      a.acting = r.level;
      awActingSet((r.acting && r.acting.agents) || {[a.id]: a.acting});
      customNote(T('{name} in group chats: {level}.', {name: a.name, level: name}));
    };
    b.onkeydown = e => {
      const i = levels.findIndex(l => l[0] === lv), d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return; e.preventDefault();
      const next = seg.children[(i + d + levels.length) % levels.length]; next.focus(); next.click();
    };
    seg.append(b);
  }
  sec.append(head, seg, said);
  sec.awRedraw = levels2 => { if (levels2 && a.id in levels2) a.acting = levels2[a.id]; draw(); };
  draw();
  return sec;
}

// An agent's efforts in conversations (harness.haskap_agents.effort), in order: [level, name, what
// it does]. The same scale and words as Haskap's own in the chat box (effortName); a level the
// agent's model does not take is sent as the nearest lower one it does.
function awEffortLevels(){
  return [
    ['auto', T('Default'), T('What this agent’s kind of work calls for, on each model that takes an effort setting. A model that takes none uses its own default.')],
    ['low', effortName('low'), T('Quicker and lighter: it thinks less before it answers.')],
    ['medium', effortName('medium'), T('A balance of depth and speed.')],
    ['high', effortName('high'), T('It thinks longer before it answers: slower, and it uses more of your plan.')],
    ['xhigh', effortName('xhigh'), T('It thinks longer still. A model that does not take it uses the nearest lower level.')],
    ['max', effortName('max'), T('It thinks as long as its model allows: slowest, and it uses the most of your plan. A model that does not take it uses the nearest lower level.')]];
}

// Every agent's effort as the server now has it ({id: level}): the agents drawn and any effort
// control shown are drawn again.
function awEffortSet(levels){
  for (const a of awState.agents) if (a.id in levels) a.effort = levels[a.id];
  for (const x of document.querySelectorAll('[data-part=agent-effort]'))
    if (typeof x.awRedraw === 'function') x.awRedraw(levels);
}

// Agent a's "Effort" row of its View agent (not Haskap's: its effort is the chat box's): how hard
// it thinks in conversations, a four-way control and what the chosen one does; saved at once and
// said in the Saved line. Runs are not changed by it. Returns the section.
function awEffort(a){
  const sec = el('section', 'aw-acting'); sec.dataset.part = 'agent-effort';
  const head = el('h4', null, T('Effort in conversations')); head.id = 'agent-effort-head-' + a.id;
  const seg = el('div', 'aw-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-labelledby', head.id);
  const said = el('p', 'aw-acting-said dim'); said.dataset.part = 'agent-effort-said';
  const levels = awEffortLevels();
  let busy = false;
  const draw = () => {
    const now = a.effort || 'auto';
    for (const b of seg.children) { const on = b.dataset.level === now; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1; }
    said.textContent = (levels.find(l => l[0] === now) || levels[0])[2];
  };
  for (const [lv, name] of levels) {
    const b = el('button', null, name); b.type = 'button'; b.setAttribute('role', 'radio'); b.dataset.level = lv; b.dataset.part = 'agent-effort-' + lv;
    b.onclick = async () => {
      if (busy || (a.effort || 'auto') === lv) return;
      busy = true;
      const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/effort', 'POST', {level: lv});
      busy = false;
      if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
      a.effort = r.level; draw();
      customNote(T('{name}’s effort: {level}.', {name: a.name, level: name}));
    };
    b.onkeydown = e => {
      const i = levels.findIndex(l => l[0] === lv), d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return; e.preventDefault();
      const next = seg.children[(i + d + levels.length) % levels.length]; next.focus(); next.click();
    };
    seg.append(b);
  }
  sec.append(head, seg, said);
  sec.awRedraw = got => { if (got && a.id in got) a.effort = got[a.id]; draw(); };
  draw();
  return sec;
}

// The toolbar's "How agents work together ▾": one button opening a panel of what every agent does
// in a conversation, each set for all at once (each agent's own is in its View agent):
//   Spread models   a switch, on when every agent spreads ("On for all", "Off for all", "On for 3
//                   of 7": mixed), turning every agent's pill on, or off when all are on;
//   In group chats  Asks first, Joins in or Works with others (none marked while they differ);
//   Effort in conversations  Default to Max for every agent but Haskap (its own is the chat
//                   box's), none marked while they differ.
// Each change is saved at once and said in the Saved line. Returns the control.
function awTogether(){
  const wrap = el('div', 'aw-split aw-together'); wrap.dataset.part = 'agents-together';
  const b = el('button', 'ghost small'); b.type = 'button'; b.id = 'aw-together';
  b.setAttribute('aria-haspopup', 'dialog'); b.setAttribute('aria-expanded', 'false');
  // (At phone width only its icons show: its name stays its accessible name and its title.)
  b.setAttribute('aria-label', T('How agents work together')); b.title = T('How agents work together');
  const ns = 'http://www.w3.org/2000/svg';
  const icon = d => { const v = document.createElementNS(ns, 'svg'); v.setAttribute('viewBox', '0 0 24 24'); v.setAttribute('aria-hidden', 'true'); v.classList.add('aw-tg-ic');
    for (const x of d) { const p = document.createElementNS(ns, 'path'); p.setAttribute('d', x); v.append(p); } return v; };
  b.append(icon(['M4 7h10M18 7h2M4 17h4M12 17h8', 'M14 7a2 2 0 1 0 4 0a2 2 0 1 0-4 0', 'M8 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0']),
    el('span', null, T('How agents work together')), icon(['M7 10l5 5 5-5']));
  let panel = null;
  const shut = () => { if (panel) { uiMenuClose(panel); panel = null; b.setAttribute('aria-expanded', 'false'); } };
  const spreadCount = () => { const all = awState.agents.filter(a => a.id !== 'haskap'); return [all.filter(a => a.spread !== false).length, all.length]; };
  const actingNow = () => { const all = awState.agents.filter(a => a.id !== 'haskap').map(a => a.acting || 'ask');
    return all.length && all.every(x => x === all[0]) ? all[0] : 'mixed'; };
  const effortNow = () => { const all = awState.agents.filter(a => a.id !== 'haskap').map(a => a.effort || 'auto');
    return all.length && all.every(x => x === all[0]) ? all[0] : 'mixed'; };
  const efforts = awEffortLevels();
  const levels = [['ask', T('Asks first')], ['join', T('Joins in')], ['team', T('Works with others')]];
  // What each level adds to the lead's "an agent you @mention always answers": speaking unasked
  // (after asking you, or not) and talking to each other.
  const levelLine = {ask: T('To add something unasked, they ask you first, and you choose Let it speak or Not now.'),
    join: T('They add something unasked when it’s in their area, without asking you.'),
    team: T('They add things unasked and talk it over with each other: each reads what the others said and replies only when it has something to add, until no one does. They @mention one another with questions, and you when you need to decide.'),
    mixed: T('Mixed: each agent has its own.')};
  const draw = () => {
    if (!panel) return;
    const [n, of] = spreadCount();
    const sw = panel.querySelector('#aw-spread-all');
    sw.setAttribute('aria-checked', n === of ? 'true' : n === 0 ? 'false' : 'mixed');
    sw.querySelector('.switch-label').textContent = n === of ? T('On for all') : n === 0 ? T('Off for all') : T('On for {n} of {of}', {n, of});
    const now = actingNow();
    for (const x of panel.querySelectorAll('[data-part=acting-all] button')) {
      const on = x.dataset.level === now; x.setAttribute('aria-checked', String(on)); x.tabIndex = on || (now === 'mixed' && x.dataset.level === 'ask') ? 0 : -1; }
    panel.querySelector('[data-part=acting-all-said]').textContent = levelLine[now];
    const en = effortNow();
    for (const x of panel.querySelectorAll('[data-part=effort-all] button')) {
      const on = x.dataset.level === en; x.setAttribute('aria-checked', String(on)); x.tabIndex = on || (en === 'mixed' && x.dataset.level === 'auto') ? 0 : -1; }
    panel.querySelector('[data-part=effort-all-said]').textContent = en === 'mixed' ? levelLine.mixed
      : en === 'auto' ? T('What each agent’s kind of work calls for, on each model that takes an effort setting. A model that takes none uses its own default.')
      : (efforts.find(l => l[0] === en) || efforts[0])[2];
  };
  const open = () => {
    panel = el('div', 'aw-menu aw-tg-panel'); panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', T('How agents work together'));
    panel.dataset.part = 'agents-together-panel';
    const knot = document.createElementNS(ns, 'svg'); knot.setAttribute('viewBox', '0 0 24 24'); knot.setAttribute('aria-hidden', 'true'); knot.classList.add('aw-tg-ic');
    const kp = document.createElementNS(ns, 'path'); kp.setAttribute('d', awSpreadPath()); knot.append(kp);
    // Spread models: one switch for all.
    const sp = el('section', 'aw-tg-sec');
    const st = el('div', 'aw-tg-t'); st.append(knot, el('span', null, T('Spread models')));
    const sw = setSwitch(false, T('Spread models for every agent'), async () => {
      const [n, of] = spreadCount(), on = n !== of;
      const r = await customSend('/api/agents/spread', 'POST', {on});
      if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); draw(); return false; }
      awSpreadSet((r.spread && r.spread.agents) || {});
      customNote(on ? T('Spread models is on for all agents.') : T('Spread models is off for all agents.'));
      draw(); return true;
    }, 'aw-spread-all');
    sw.dataset.part = 'spread-all'; sw.awRedraw = draw;
    sp.append(st, el('p', 'aw-tg-d', T('Each agent tries to use a model of a different family from the other agents in the conversation.')), sw);
    // In group chats: three levels for all.
    const gc = el('section', 'aw-tg-sec');
    const gt = el('div', 'aw-tg-t'); gt.append(icon(['M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7a2.5 2.5 0 0 1-2.5 2.5H10l-4 3.5V16H6.5A2.5 2.5 0 0 1 4 13.5z']), el('span', null, T('In group chats')));
    const seg = el('div', 'aw-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-label', T('In group chats')); seg.dataset.part = 'acting-all'; seg.awRedraw = draw;
    for (const [lv, name] of levels) {
      const o = el('button', null, name); o.type = 'button'; o.setAttribute('role', 'radio'); o.dataset.level = lv; o.dataset.part = 'acting-all-' + lv;
      o.onclick = async () => {
        if (actingNow() === lv) return;
        for (const x of seg.children) x.disabled = true;
        const r = await customSend('/api/agents/acting', 'POST', {level: lv});
        for (const x of seg.children) x.disabled = false;
        if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
        awActingSet((r.acting && r.acting.agents) || {});
        customNote(T('Every agent in group chats: {level}.', {level: name})); draw();
      };
      seg.append(o);
    }
    seg.onkeydown = e => {
      const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return; e.preventDefault();
      const i = [...seg.children].indexOf(document.activeElement); const next = seg.children[(i + d + seg.children.length) % seg.children.length]; next.focus();
    };
    const said = el('p', 'aw-tg-d'); said.dataset.part = 'acting-all-said';
    gc.append(gt, el('p', 'aw-tg-d', T('Whether agents speak up on their own in a group chat, ask you first, or also talk to each other. An agent you @mention always answers.')), seg, said);
    // Effort in conversations: the same scale for all (Haskap's own is the chat box's), under
    // ascending bars.
    const ef = el('section', 'aw-tg-sec');
    const et = el('div', 'aw-tg-t'); et.append(icon(['M4.5 20v-4a1 1 0 0 1 1-1h1a1 1 0 0 1 1 1v4z', 'M10.5 20v-8.5a1 1 0 0 1 1-1h1a1 1 0 0 1 1 1V20z', 'M16.5 20V5a1 1 0 0 1 1-1h1a1 1 0 0 1 1 1v15z']), el('span', null, T('Effort in conversations')));
    const eseg = el('div', 'aw-seg'); eseg.setAttribute('role', 'radiogroup'); eseg.setAttribute('aria-label', T('Effort in conversations')); eseg.dataset.part = 'effort-all'; eseg.awRedraw = draw;
    for (const [lv, name] of efforts) {
      const o = el('button', null, name); o.type = 'button'; o.setAttribute('role', 'radio'); o.dataset.level = lv; o.dataset.part = 'effort-all-' + lv;
      o.onclick = async () => {
        if (effortNow() === lv) return;
        for (const x of eseg.children) x.disabled = true;
        const r = await customSend('/api/agents/effort', 'POST', {level: lv});
        for (const x of eseg.children) x.disabled = false;
        if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return; }
        awEffortSet((r.effort && r.effort.agents) || {});
        customNote(T('Every agent’s effort: {level}.', {level: name})); draw();
      };
      eseg.append(o);
    }
    eseg.onkeydown = e => {
      const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return; e.preventDefault();
      const i = [...eseg.children].indexOf(document.activeElement); const next = eseg.children[(i + d + eseg.children.length) % eseg.children.length]; next.focus();
    };
    const esaid = el('p', 'aw-tg-d'); esaid.dataset.part = 'effort-all-said';
    ef.append(et, el('p', 'aw-tg-d', T('How hard the agents think before they answer in a chat. Haskap’s own is chosen in the chat box.')), eseg, esaid);
    panel.append(sp, gc, ef, el('p', 'aw-tg-foot', T('Each agent’s own is in its View agent.')));
    // Drawn in its state before it is shown, so the switch does not slide as it opens.
    draw();
    wrap.append(panel); b.setAttribute('aria-expanded', 'true'); uiMenuOpen(panel, b);
    sw.focus();
    panel.addEventListener('keydown', e => { if (e.key === 'Escape') { shut(); b.focus(); } });
  };
  b.onclick = e => { if (uiMenuRepeat(e)) return; if (panel) shut(); else open(); };
  document.addEventListener('mousedown', e => { if (panel && !wrap.contains(e.target)) shut(); }, true);
  wrap.append(b);
  return wrap;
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
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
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
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(title, close);
  s.body.dataset.part = 'agent-doc';
  const does = el('p', 'aw-desc', a.does || T('Not said.')); does.dataset.part = 'agent-does'; s.body.append(does);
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
    if (r.problem) line.append(...awProblem(r.problem, 'agent-run-problem'));
    return line;
  });
  if (runs.length) row(T('Runs'), ...runs).dataset.part = 'agent-runs';
  // What its web search needs: the Catalog's own row of a feature's needs (page/catalog.js).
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
    line.append(' ', el('span', 'dim', ['· ' + T('from {pack}', {pack: s.pack}), s.licence, s.risk ? T('Risk: {risk}', {risk: s.risk}) : ''].filter(Boolean).join(' · ')));
    if (s.problem) line.append(...awProblem(s.problem, 'agent-skill-problem'));
    return line;
  });
  if (skills.length) row(T('Skills'), ...skills).dataset.part = 'agent-skills';
  let change = null;
  if (a.model) {
    const line = el('span', 'aw-model-line', a.model); line.dataset.part = 'agent-model-line';
    const dd = row(T('Model'), line); dd.dataset.part = 'agent-model';
    if (a.profile && window.HaskapModelPicker) {
      change = el('button', 'link small aw-change', T('Change')); change.type = 'button'; change.id = 'agent-change-model';
      change.dataset.part = 'agent-change-model'; change.setAttribute('aria-label', T('Change {name}’s model', {name: a.name}));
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
  // (An agent Haskap proposed in a conversation has no maker yet: awProposedCard.)
  if (a.by) { const by = row(T('Made by'), awMaker(a.by), a.own && a.version ? ' · ' + T('version {n}', {n: a.version}) : ''); by.dataset.part = 'agent-by'; }
  if (a.joins && a.handle) {
    const dd = row(T('Joins'), ...awWords(T('Type {handle} in any conversation'), {handle: () => el('span', 'mono', '@' + a.handle)})); dd.dataset.part = 'agent-joins';
  }
  s.body.append(dl);
  // Its models, in order (its roster), with its Spread models pill on that heading's line, for
  // every agent: reorder, add from the picker, remove. (A proposed agent's are chosen once it is
  // saved: awProposedRoster.)
  if (opts && opts.proposed) s.body.append(awProposedRoster(a));
  else {
    roster = awRoster(a, s.wrap.querySelector('.sheet'), x => {
      // Haskap's and an agent of the person's Model line is the roster's first model.
      if (!x || !x.model) return;
      a.model = x.model;
      const ln = s.body.querySelector('[data-part=agent-model-line]'); if (ln) ln.textContent = x.model;
      const card = document.querySelector('#agent-card-' + CSS.escape(a.id) + ' .aw-model'); if (card) card.textContent = x.model;
    });
    s.body.append(roster.el);
    // How it takes part in group chats (asks first, joins in, works with others), its effort, and
    // its color.
    s.body.append(awActing(a));
    // How hard it thinks (Haskap's is the chat box's effort).
    if (a.id !== 'haskap') s.body.append(awEffort(a));
    if (a.id === 'haskap') s.body.append(awHaskapLook());
    else if (a.color) s.body.append(awColor(a));
  }
  // How to use it: its @mention switch (or that it can always be @mentioned) and how to bring it in.
  s.body.append(awHowToUse(a, opts));
  // A quiet footer: View details for every agent; an agent of the person's has Edit with Haskap,
  // Duplicate and Export; every agent but Haskap has Delete.
  const acts = el('div', 'aw-acts2'); acts.dataset.part = 'agent-actions';
  const det = el('button', 'ghost small', T('View details')); det.type = 'button'; det.id = 'agent-view-details';
  det.dataset.part = 'agent-view-details'; det.onclick = () => awViewDetails(a, opts);
  acts.append(det);
  if (a.own) {
    // Edit with Haskap: agents of the person's are changed only through a conversation with
    // Haskap, as they are made (page/new_planner.js npStartAgent).
    const ed = el('button', 'ghost small', T('Edit with Haskap')); ed.type = 'button'; ed.id = 'agent-edit';
    ed.onclick = () => { s.close(); if (typeof npStartAgent === 'function') npStartAgent({id: a.id, name: a.name}); };
    acts.append(ed);
    const dup = el('button', 'ghost small', T('Duplicate')); dup.type = 'button'; dup.id = 'agent-duplicate';
    const exp = el('button', 'ghost small', T('Export')); exp.type = 'button'; exp.id = 'agent-export';
    dup.onclick = async () => { dup.disabled = true; const r = await customSend('/api/custom/agents/' + encodeURIComponent(a.id) + '/duplicate', 'POST', {});
      dup.disabled = false; if (!r || r.ok === false) { customNote(T('Not duplicated: {error}', {error: customWhy(r) || T('try again.')})); return; } s.close(); render(); };
    exp.onclick = () => customExport({agent: a.id}, a.name);
    acts.append(dup, exp);
  }
  if (a.deletable) {
    const del = el('button', 'ghost small danger aw-del', T('Delete')); del.type = 'button'; del.id = 'agent-delete';
    del.setAttribute('aria-label', T('Delete {name}', {name: a.name})); del.onclick = () => awDeleteAgent(a, s.close); acts.append(del);
  }
  if (acts.children.length) s.body.append(acts);
  setTimeout(() => { if (!s.wrap.isConnected) return; if (opts && opts.model && change) change.click(); else close.focus(); }, 0);
}

// ------------------------------------------------------------------ How to use it, View details
// View agent's "How to use it" and an agent's View details (the approved design's two views, as
// a catalog entry has View workflow and View graph), and an agent Haskap proposed in a
// conversation as the same card (awProposedCard). Their styles are AW_VIEWS_CSS.
const AW_VIEWS_CSS = `
.aw-how{display:grid;gap:8px;margin-top:18px;padding-top:12px;border-top:1px solid var(--line-soft)}
.aw-how h4{margin:0;font-size:14px;font-weight:600;color:var(--ink)}
.aw-how-line{display:flex;align-items:center;justify-content:space-between;gap:8px 12px;flex-wrap:wrap;font-size:14px}
.aw-how p{margin:0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.aw-how .mono{font-family:var(--mono);font-size:12.5px;color:var(--ink)}
.aw-how-always{font-size:13px;font-weight:600;color:var(--ink)}
.modal.aw-pop.aw-details .sheet{width:min(640px,100%)}
.aw-cv{display:grid;grid-template-columns:110px minmax(0,1fr);gap:0 16px;margin:0;font-size:14px}
/* A thin rule between rows, as a CV's sections. */
.aw-cv > dt,.aw-cv > dd{padding:12px 0;border-top:1px solid var(--line-soft)}
.aw-cv > dt:first-of-type,.aw-cv > dt:first-of-type + dd{border-top:0;padding-top:2px}
/* Context: each part folded to its name. */
.aw-ctx{border:0;padding:0;margin:0}
.aw-ctx + .aw-ctx{margin-top:4px}
.aw-ctx > summary{cursor:pointer;font-weight:500;list-style:none;display:flex;align-items:center;gap:6px;width:max-content;max-width:100%}
.aw-ctx > summary::-webkit-details-marker{display:none}
.aw-ctx > summary .ui-chev{flex:none;transition:transform .15s}
.aw-ctx[open] > summary .ui-chev{transform:rotate(90deg)}
.aw-ctx > p{margin-block:4px 6px;margin-inline:20px 0;color:var(--dim);font-size:13.5px}
@media (prefers-reduced-motion:reduce){.aw-ctx > summary .ui-chev{transition:none}}
.aw-cv > dt{color:var(--dim);font-weight:500}
.aw-cv > dd{margin:0;min-width:0;overflow-wrap:anywhere}
.aw-cv p{margin:0}.aw-cv p + p{margin-top:6px}
.aw-cv .aw-note{color:var(--dim);font-size:12.5px;margin-top:6px}
.aw-chips{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.aw-chip{font-size:12.5px;line-height:20px;padding:1px 10px;border-radius:min(999px,var(--r-cap));background:var(--panel);border:1px solid var(--line-soft);color:var(--ink);overflow-wrap:anywhere}
.aw-pack + .aw-pack{margin-top:10px}
.aw-pack-h{display:flex;align-items:baseline;gap:8px;margin:0 0 6px;font-size:13.5px;font-weight:600}
.aw-count{font-size:11.5px;font-weight:600;color:var(--dim);background:var(--accent-soft);border-radius:min(999px,var(--r-cap));padding:0 7px}
.aw-cv .aw-more-skills,.aw-cv .aw-show-instr{min-height:0;height:auto;padding:2px 2px;border:0;background:none;color:var(--link);font:inherit;font-size:13px;
  text-decoration:underline;text-underline-offset:3px;cursor:pointer;box-shadow:none}
.aw-cv .aw-more-skills:focus-visible,.aw-cv .aw-show-instr:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:min(4px,var(--r-cap))}
.aw-skill-list{list-style:none;margin:8px 0 0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,220px),1fr));gap:8px 16px}
.aw-skill-list li{display:grid;font-size:13px;min-width:0}
.aw-skill-list b{font-weight:500;color:var(--ink);overflow-wrap:anywhere}
.aw-skill-list span{color:var(--dim)}
.aw-cv ul.aw-touch{margin:0;padding-inline-start:18px;display:grid;gap:4px}
.modal.aw-pop.aw-instructions .sheet{width:min(720px,100%)}
.aw-instr-md{font-size:14px;max-height:min(60vh,560px);max-height:min(60dvh,560px);overflow:auto;padding-inline-end:4px}
.aw-instr-md > .md > :first-child{margin-top:0}
.aw-instr-md :is(h3,h4,h5,h6){margin:14px 0 6px;padding:0;border:0;font-size:15px;font-weight:600;letter-spacing:0}
.aw-instr-md h3{font-size:17px}
.aw-instr-edit{display:grid;gap:8px}
.aw-instr-edit textarea{width:100%;min-height:min(50vh,420px);min-height:min(50dvh,420px);font:inherit;font-size:13.5px;font-family:var(--mono);resize:vertical}
.aw-instr-edit .problem:empty{display:none}
.aw-instr-ro{margin:0;font-size:12.5px;color:var(--dim)}
.aw-instr-acts{display:flex;flex-wrap:wrap;gap:8px;border-top:1px solid var(--line-soft);padding-top:12px}
/* An agent's card in a conversation: the Agents page's card without its maker, sized to the chat
   column, with Save agent and Change it while it is proposed. */
.aw-card.aw-chat-card{max-width:min(560px,100%);gap:8px;padding:16px 18px;justify-self:start}
.aw-chat-card .aw-kind{display:inline-flex;align-items:center;gap:6px;width:max-content;max-width:100%;padding:2px 9px;border-radius:min(999px,var(--r-cap));
  background:var(--accent-soft);color:var(--link);font-size:11.5px;font-weight:600;letter-spacing:.04em;text-transform:uppercase}
.aw-chat-card .aw-kind svg{width:13px;height:13px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.aw-chat-card .aw-does{flex:none}
.aw-chat-card .aw-chat-note{margin:0;font-size:12.5px;color:var(--dim)}
.aw-chat-card .aw-chat-said{margin:0;font-size:13.5px}.aw-chat-card .aw-chat-said:empty{display:none}
.aw-chat-card .aw-chat-saved{color:var(--st-completed);font-weight:600}
@media(max-width:560px){.aw-cv{grid-template-columns:minmax(0,1fr);gap:4px 0}.aw-cv > dd{margin-bottom:10px}}
`;
(() => { const s = document.createElement('style'); s.id = 'aw-views-css'; s.textContent = AW_VIEWS_CSS; document.head.append(s); })();

// A proposed agent's models (in its View agent in a conversation): chosen once it is saved.
function awProposedRoster(a){
  const sec = el('section', 'aw-roster'); sec.dataset.part = 'agent-roster';
  sec.append(el('h4', null, T('{name}’s models, in order', {name: a.name})),
    el('p', 'aw-roster-default', T('Chosen once it is saved: Add a model in its View agent on Agents & workflows.')));
  return sec;
}

// View agent's "How to use it": for an agent of the person's, its "Available to @mention in
// chats" switch (the page's setSwitch, which says On or Off; saved at once with the agent, POST
// /api/agents/<id>/mention) and how to bring it in or use it in a workflow; for a built-in guest,
// that it can always be @mentioned; for Haskap, that it is in every conversation. A proposed
// agent's switch is shown on, as it is saved, and can be changed once it is saved.
function awHowToUse(a, opts){
  const o = opts || {};
  const sec = el('section', 'aw-how'); sec.dataset.part = 'agent-how';
  sec.append(el('h4', null, T('How to use it')));
  const said = (...kids) => { const p = el('p'); p.append(...kids); sec.append(p); return p; };
  if (a.id === 'haskap') {
    said(T('Haskap is in every conversation: it answers what you type, and brings the other agents in when they help.'));
    return sec;
  }
  const line = el('div', 'aw-how-line'); line.dataset.part = 'agent-mention-line';
  line.append(el('span', null, T('Available to @mention in chats')));
  sec.append(line);
  const at = el('span', 'mono', '@' + (a.joins ? a.handle : a.mention_handle || ''));
  if (!a.own && !o.proposed) {
    // A built-in guest: always.
    const always = el('span', 'aw-how-always', T('Always')); always.dataset.part = 'agent-mention-always';
    line.append(always);
    said(...awWords(T('Type {handle} in any conversation to bring it in; × on its chip sends it away, and {handle} brings it back.'), {handle: () => at.cloneNode(true)}));
    return sec;
  }
  const sw = setSwitch(a.mention !== false, T('Available to @mention in chats'), o.proposed ? null : async next => {
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/mention', 'POST', {on: next});
    if (!r || !r.ok) { customNote(T('Not changed: {error}', {error: customWhy(r) || T('try again.')})); return false; }
    a.mention = !!r.on;
    // The message box's @ list reads its agents again (page/composer.js).
    dispatchEvent(new Event('haskap-agents-changed'));
    if (typeof announce === 'function') announce(a.mention ? T('Available to @mention in chats is on for {name}.', {name: a.name})
      : T('Available to @mention in chats is off for {name}.', {name: a.name}));
    return true;
  }, 'agent-mention');
  sw.dataset.part = 'agent-mention';
  if (o.proposed) sw.disabled = true;
  line.append(sw);
  if (o.proposed) said(T('On once it is saved; it can be changed in its View agent then.'));
  said(...awWords(T('Type {handle} in any conversation to bring it in, like Haskap’s own guests; × on its chip sends it away. Off keeps it to workflows.'), {handle: () => at.cloneNode(true)}));
  said(T('In a workflow: ask Haskap to use it for a step.'));
  return sec;
}


// An agent's View details (the approved design's "everything"): the View agent pop-up's look, its
// rows Does, Tools (chips), Skills (by the pack they come from, each with a count: the first
// four as chips, then "+ N more", which opens the rest as a list of each one's name and what it
// does; Show fewer folds it), Context (what it sees each turn, its files, memory and long
// conversations, as the server says them for that kind of agent: harness.ui.agent_details),
// Limits, Can touch and Instructions (Show its instructions: awInstructions). Read from
// GET /api/agents/<id>/details, or for the agent Haskap proposed in conversation opts.cid, GET
// /api/agents/c/<cid>/agent-details (its proposed fields).
async function awViewDetails(a, opts){
  const o = opts || {};
  const s = awPop(T('{name} · details', {name: a.name}), '', 'aw-details');
  s.body.dataset.part = 'agent-details';
  const wait = el('p', 'dim', T('Reading…')); s.body.append(wait);
  const url = o.proposed && o.cid ? '/api/agents/c/' + encodeURIComponent(o.cid) + '/agent-details'
    : '/api/agents/' + encodeURIComponent(a.id) + '/details';
  const d = await api(url).catch(e => ({error: String(e.message || e)}));
  wait.remove();
  if (!d || d.error) { const p = el('p', 'problem', T('Its details could not be read: {error}', {error: (d && d.error) || T('try again.')})); p.setAttribute('role', 'alert'); s.body.append(p); return s; }
  const dl = el('dl', 'aw-cv'); dl.dataset.part = 'agent-details-rows';
  const row = (name, part, ...kids) => { const dd = el('dd'); dd.dataset.part = 'details-' + part; dd.append(...kids.filter(Boolean)); dl.append(el('dt', null, name), dd); return dd; };
  const note = t => t ? el('p', 'aw-note', t) : null;
  const chips = xs => { const c = el('div', 'aw-chips'); for (const x of xs) c.append(el('span', 'aw-chip', x)); return c; };
  row(T('Does'), 'does', el('p', null, d.does || a.does || T('Not said.')));
  row(T('Tools'), 'tools', (d.tools || []).length ? chips(d.tools) : el('p', null, T('No tools.')), note(d.tools_note));
  // Skills, by pack: four as chips, then "+ N more" for the rest as a list.
  const packs = (d.skills || []).map(p => {
    const box = el('div', 'aw-pack'); box.dataset.part = 'details-pack';
    const h = el('p', 'aw-pack-h'); h.append(el('span', null, p.pack), el('span', 'aw-count', String(p.count))); box.append(h);
    const first = el('div', 'aw-chips');
    for (const k of p.skills.slice(0, 4)) { const c = el('span', 'aw-chip', k.name); if (k.line) c.title = k.line; first.append(c); }
    box.append(first);
    const rest = p.skills.slice(4);
    if (rest.length) {
      const more = el('button', 'aw-more-skills', T('+ {n} more', {n: rest.length})); more.type = 'button'; more.dataset.part = 'details-more-skills';
      more.setAttribute('aria-expanded', 'false');
      const list = el('ul', 'aw-skill-list'); list.hidden = true; list.dataset.part = 'details-skill-list';
      list.id = 'aw-skills-' + Math.random().toString(36).slice(2, 8); more.setAttribute('aria-controls', list.id);
      for (const k of rest) { const li = el('li'); li.append(el('b', null, k.name), el('span', null, k.line || '')); list.append(li); }
      more.onclick = () => { const open = list.hidden; list.hidden = !open; more.setAttribute('aria-expanded', String(open));
        more.textContent = open ? T('Show fewer') : T('+ {n} more', {n: rest.length}); };
      first.append(more); box.append(list);
    }
    return box;
  });
  row(T('Skills'), 'skills', ...(packs.length ? packs : [el('p', null, T('None of its own.'))]), note(d.skills_note));
  // Context: each part folded to its name, opened for its words.
  row(T('Context'), 'context', ...(d.context || []).map(c => {
    const f = el('details', 'aw-ctx'); f.dataset.part = 'details-context-part';
    const sm = el('summary'); sm.append(uiChevron(), el('span', null, c.label)); f.append(sm, el('p', null, c.text)); return f; }));
  row(T('Limits'), 'limits', el('p', null, d.limits || ''));
  const touch = el('ul', 'aw-touch'); for (const t of d.can_touch || []) touch.append(el('li', null, t));
  row(T('Can touch'), 'can-touch', touch);
  const show = el('button', 'aw-show-instr', T('Show its instructions')); show.type = 'button'; show.id = 'agent-show-instructions';
  show.dataset.part = 'details-show-instructions'; show.setAttribute('aria-haspopup', 'dialog');
  show.onclick = () => awInstructions(d, a, o);
  row(T('Instructions'), 'instructions', show, ' (' + T('the full text') + ')');
  s.body.append(dl);
  return s;
}

// The pop-up of an agent's instructions (Show its instructions in its View details): rendered as
// Markdown (the page's md()). An agent of the person's has Edit, which puts them in a text box,
// and Save, which saves them as a new version of the agent through the save Edit with Haskap uses
// (PUT /api/custom/agents/<id>, harness.catalog.custom.update: the same checks; a refusal is
// said under the box and nothing changes). Haskap's and a built-in agent's are read-only.
function awInstructions(d, a, opts){
  const o = opts || {};
  const s = awPop(T('{name} · instructions', {name: a.name}), '', 'aw-instructions');
  s.body.dataset.part = 'agent-instructions-doc';
  const shown = el('div', 'aw-instr-md'); shown.dataset.part = 'agent-instructions-text';
  const draw = () => { shown.textContent = ''; shown.append(String(d.instructions || '').trim() ? md(d.instructions) : el('p', 'dim', T('No instructions yet.'))); };
  draw(); s.body.append(shown);
  if (!(d.editable && a.id && d.kind === 'own')) {
    const why = d.kind === 'proposed' ? T('Not saved yet: to change them, ask Haskap with Change it.')
      : d.kind === 'haskap' ? T('Haskap’s own instructions are read-only.') : T('A built-in agent’s instructions are read-only.');
    const ro = el('p', 'aw-instr-ro', why); ro.dataset.part = 'agent-instructions-readonly'; s.body.append(ro);
    return s;
  }
  const acts = el('div', 'aw-instr-acts'); acts.dataset.part = 'agent-instructions-actions';
  const edit = el('button', 'ghost small', T('Edit')); edit.type = 'button'; edit.id = 'agent-instructions-edit';
  acts.append(edit); s.body.append(acts);
  edit.onclick = () => {
    const box = el('div', 'aw-instr-edit'); box.dataset.part = 'agent-instructions-editor';
    const ta = el('textarea'); ta.id = 'agent-instructions-box'; ta.value = d.instructions || ''; ta.maxLength = 8000;
    ta.setAttribute('aria-label', T('{name}’s instructions', {name: a.name}));
    const why = el('p', 'problem'); why.id = 'agent-instructions-why'; why.setAttribute('role', 'alert');
    const row = el('div', 'aw-instr-acts');
    const cancel = el('button', 'ghost small', T('Cancel')); cancel.type = 'button'; cancel.id = 'agent-instructions-cancel';
    const save = el('button', 'primary small', T('Save')); save.type = 'button'; save.id = 'agent-instructions-save';
    row.append(save, cancel); box.append(ta, why, row);
    shown.replaceWith(box); acts.hidden = true;
    const back = () => { box.replaceWith(shown); acts.hidden = false; draw(); edit.focus(); };
    cancel.onclick = back;
    save.onclick = async () => {
      save.disabled = true; why.textContent = '';
      const r = await customSend('/api/custom/agents/' + encodeURIComponent(a.id), 'PUT', {instructions: ta.value});
      save.disabled = false;
      if (!r || r.ok === false || !r.agent) { why.textContent = customWhyAll(r) || T('Not saved. Try again.'); return; }
      d.instructions = r.agent.instructions || ''; d.version = r.agent.version; a.version = r.agent.version;
      customAgentsData = null;
      // Its View agent's "Made by … · version N", when it is open.
      for (const by of document.querySelectorAll('.modal.aw-agent [data-part=agent-by]'))
        by.lastChild && by.lastChild.nodeType === 3 && (by.lastChild.textContent = ' · ' + T('version {n}', {n: a.version}));
      customNote(T('Saved {name} as version {n}.', {name: a.name, n: a.version}));
      back();
      if (typeof o.onSaved === 'function') o.onSaved(r.agent);
    };
    setTimeout(() => ta.focus(), 0);
  };
  return s;
}

// Returns: the @ handle an agent named name answers to in a chat, as the server says it
// (harness.haskap_agents.groupchat agent_handle: @all is everyone's, so All is @all-agent).
function awHandle(name){
  const h = String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  return h === 'all' ? 'all-agent' : h;
}

// The agent Haskap proposed in a conversation (v.agent: {version, fields, tools, skills, saved,
// edit_of}) as the same card as on Agents & workflows (awCard), without its maker: a tag
// (Proposed agent, Proposed changes, or Saved agent), its name, what it does and its model line,
// with Save agent (POST /api/agents/c/<id>/save-agent with the version read) and Change it (puts
// "Change <name>: " in the message box for the person to finish) while it is proposed, and View
// agent and View details working here: they show its proposed fields until it is saved, then the
// saved agent. Once saved: "✓ Saved · Open in Agents & workflows" (its View agent there). An
// edit of an agent of the person's (Edit with Haskap) keeps its limits and is saved as its new
// version. Returns the card.
function awProposedCard(cid, v, refresh){
  const p = v.agent || {}, f = p.fields || {}, saved = p.saved || null;
  const tools = (p.tools || []).map(t => t.label);
  const x = {id: saved ? saved.id : '', name: f.name || '', does: f.description || f.purpose || '',
    model: T('No model chosen yet'), runs: [{text: T('Its own instructions'), detail: tools.length ? T('with {tools}', {tools: tools.join(', ')}) : T('with no tools')}],
    skills: p.skills || [], mention: true, mention_handle: awHandle(f.name)};
  // The saved agent's row on Agents & workflows (for its model line, and its View agent once
  // saved): read when there is one.
  let lib = null;
  const libRow = async () => { if (lib) return lib;
    const d = await api('/api/agents/library').catch(() => null);
    lib = ((d && d.agents) || []).find(r => r.id === (saved ? saved.id : p.edit_of)) || null; return lib; };
  const head = el('span', 'aw-kind'); head.dataset.part = 'np-agent-kind';
  head.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/></svg>';
  head.append(saved ? T('Saved agent') : p.edit_of ? T('Proposed changes') : T('Proposed agent'));
  const more = [];
  if (p.edit_of && !saved) { const k = el('p', 'aw-chat-note', T('Limits are kept as they are. Saving makes a new version of the same agent.')); k.dataset.part = 'np-agent-limits'; more.push(k); }
  const out = el('p', 'aw-chat-said'); out.setAttribute('role', 'status'); more.push(out);
  const acts = [];
  if (saved) {
    const ok = el('span', 'aw-chat-saved', '✓ ');
    const go = el('a', null, T('Open in Agents & workflows')); go.href = '#agent-profiles';
    go.dataset.part = 'np-agent-open'; go.onclick = e => { e.preventDefault(); awOpenAgent(saved.id); };
    out.append(ok, (p.edit_of && saved.version ? T('Saved as version {n}', {n: saved.version}) : T('Saved')) + ' · ', go);
  } else {
    const save = el('button', 'primary small', T('Save agent')); save.type = 'button'; save.id = 'np-save-agent';
    save.disabled = !!v.speaking;
    save.onclick = async () => { save.disabled = true; out.textContent = T('Saving…');
      const r = await post('/api/agents/c/' + cid + '/save-agent', {version: p.version}).catch(e => reachError(e));
      if (r && r.agent && r.agent.saved) { customAgentsData = null; dispatchEvent(new Event('haskap-agents-changed')); refresh(); return; }
      save.disabled = false; out.textContent = ''; out.append(el('span', 'np-problem', (r && r.error) || T('Not saved.'))); };
    const change = el('button', 'ghost small', T('Change it')); change.type = 'button'; change.id = 'np-change-agent';
    change.onclick = () => {
      const box = $('#input'); if (!box) return;
      const words = 'Change ' + (f.name || 'the agent') + ': ';
      const had = box.value.replace(/\s+$/, '');
      box.value = had ? had + '\n\n' + words : words;
      box.dispatchEvent(new Event('input', {bubbles: true})); box.focus();
      box.setSelectionRange(box.value.length, box.value.length);
    };
    acts.push(save, change);
  }
  const card = awCard(x, 'agent', {noBy: true, id: 'np-agent-card', head, more, acts,
    view: async () => { const r = saved ? await libRow() : null;
      if (r) awViewAgent(r); else awViewAgent({...x, model: modelLine.textContent}, {proposed: true, cid}); },
    details: async () => { const r = saved ? await libRow() : null;
      if (r) awViewDetails(r); else awViewDetails(x, {proposed: true, cid}); }});
  card.classList.add('aw-chat-card'); card.dataset.part = 'np-agent';
  card.dataset.version = String(p.version || 0);
  if (p.edit_of) card.dataset.editOf = p.edit_of;
  const modelLine = card.querySelector('.aw-model');
  // An agent saved, or an edit of one: its model line as Agents & workflows says it.
  if (saved || p.edit_of) libRow().then(r => { if (r && r.model && modelLine) modelLine.textContent = r.model; });
  return card;
}

// View agent's roster ("Critic’s models, in order", with the agent's Spread models pill on the
// same line: awSpreadPill): agent a's models in order (a.roster, harness.haskap_agents.spread),
// each row "1 · Opus 5.5 · Claude Max" (", pay per use" for a key) with a drag handle, Move up,
// Move down and Remove, then Add a model (the composer's picker, in adding mode: the models
// already listed dimmed). A built-in agent's list is its default (one short line says so; empty:
// no plan or local model is connected) until it is changed; then Use the default list goes back
// to it. Every change is saved at once (POST /api/agents/<id>/roster) and the list drawn from the
// answer; a refusal is said under it and the list put back. After a save the agent's library row
// is read again and given to onSaved (its Model line). Returns {el, set(rows)}.
function awRoster(a, sheetEl, onSaved){
  const sec = el('section', 'aw-roster'); sec.dataset.part = 'agent-roster';
  const head = el('h4', null, T('{name}’s models, in order', {name: a.name})); head.id = 'agent-roster-head-' + a.id;
  const headRow = el('div', 'aw-roster-head'); headRow.dataset.part = 'agent-roster-headline';
  // (Haskap has none: each of its plans has its own switch, on the plan card.)
  headRow.append(head); if (a.id !== 'haskap') headRow.append(awSpreadPill(a));
  // A built-in agent's list is its default until it is changed: it follows the plans connected.
  const fromDefault = el('p', 'aw-roster-default'); fromDefault.dataset.part = 'agent-roster-default';
  const back = el('button', 'ghost small', T('Use the default list')); back.type = 'button'; back.dataset.part = 'agent-roster-reset';
  const ol = el('ol', 'aw-roster-list'); ol.dataset.part = 'agent-roster-list'; ol.setAttribute('aria-labelledby', head.id);
  const said = el('p', 'aw-roster-said'); said.setAttribute('role', 'status'); said.dataset.part = 'agent-roster-said';
  const add = el('button', 'ghost small', T('Add a model')); add.type = 'button'; add.dataset.part = 'agent-roster-add';
  add.setAttribute('aria-haspopup', 'dialog'); add.setAttribute('aria-expanded', 'false');
  let rows = (a.roster || []).slice(), busy = false, dragFrom = -1, saves = 0;
  const key = r => r.route + '|' + r.model;
  // Saves `next` (the whole list in order; null: back to a built-in agent's default); the
  // answer's list is drawn, a refusal said. The section's data-state is "saving" until the
  // save's library row has been given to onSaved and no other save is under way ("saved"), or
  // "refused". Only the latest save's library row is given: an earlier one answered late never
  // draws an older Model line.
  async function save(next, focusAt){
    if (busy) return {ok: false, error: ''};
    busy = true; said.textContent = ''; sec.dataset.state = 'saving';
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/roster', 'POST',
      next === null ? {default: true} : {models: next.map(x => ({route: x.route, model: x.model}))});
    busy = false;
    if (!r || !r.ok) {
      said.textContent = customWhy(r) || T('Not saved. Try again.'); draw();
      sec.dataset.state = 'refused'; return {ok: false, error: said.textContent};
    }
    const mine = ++saves;
    rows = r.roster || []; a.roster = rows; a.follows_default = !!r.follows_default; draw(focusAt);
    setSaved(said, T('Saved.'));
    const lib = await api('/api/agents/library').catch(() => null);
    if (mine !== saves) return {ok: true};
    const x = ((lib && lib.agents) || []).find(y => y.id === a.id);
    if (x && typeof onSaved === 'function') onSaved(x);
    if (!busy && sec.dataset.state === 'saving') sec.dataset.state = 'saved';
    return {ok: true};
  }
  const move = (i, j, focus) => { if (j < 0 || j >= rows.length || i === j) return;
    const next = rows.slice(); const [x] = next.splice(i, 1); next.splice(j, 0, x); save(next, focus ? {i: j, what: focus} : null); };
  function draw(focusAt){
    ol.textContent = '';
    if (!rows.length) {
      const li = el('li', 'aw-roster-none', a.joins && a.follows_default
        ? (a.api_only
          ? T('None yet: only API keys are connected, which a default list never uses, so it runs on Haskap’s own model. Connect a plan or local model in Settings, or add a model here.')
          : T('None yet: no plan or local model is connected, so it runs on Haskap’s own model. Connect one in Settings, or add a model here.'))
        : a.joins ? T('None: you removed them all, so it runs on another model family than Haskap’s, chosen when it joins.')
          : T('None yet.'));
      li.dataset.part = 'agent-roster-none'; ol.append(li);
    }
    fromDefault.textContent = a.joins && a.follows_default && rows.length
      ? T('Default list, from the plans you’ve connected.') : '';
    fromDefault.hidden = !fromDefault.textContent;
    back.hidden = !a.joins || !!a.follows_default;
    rows.forEach((r, i) => {
      const li = el('li', 'aw-roster-row'); li.dataset.part = 'agent-roster-row'; li.dataset.ref = r.ref || key(r);
      li.draggable = true;
      const grip = el('span', 'aw-roster-grip', '⠿'); grip.setAttribute('aria-hidden', 'true'); grip.title = T('Drag to reorder');
      const words = el('span', 'aw-roster-words');
      words.append(el('span', 'aw-roster-n', (i + 1) + ' · '), el('span', 'aw-roster-name', r.name || r.model),
        el('span', 'aw-roster-plan', ' · ' + (r.plan || r.route) + (r.paid ? ', ' + T('pay per use') : '')));
      const btn = (text, label, what, go, off) => { const b = el('button', 'aw-roster-btn', text); b.type = 'button';
        b.setAttribute('aria-label', label); b.title = label; b.dataset.part = 'agent-roster-' + what; b.disabled = !!off; b.onclick = go; return b; };
      const up = btn('↑', T('Move {name} up', {name: r.name || r.model}), 'up', () => move(i, i - 1, 'up'), i === 0);
      const down = btn('↓', T('Move {name} down', {name: r.name || r.model}), 'down', () => move(i, i + 1, 'down'), i === rows.length - 1);
      const rm = btn('×', T('Remove {name}', {name: r.name || r.model}), 'remove', () => save(rows.filter((_, k) => k !== i)));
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
  // Add a model needs the composer's picker (page/composer_models.js); the list shows without it.
  if (window.HaskapModelPicker) {
    awAnchoredMenu(add, sheetEl, T('Add a model to {name}’s list', {name: a.name}), 'agent-roster-menu', (menu, close) => {
      window.HaskapModelPicker.fill(menu, {cid: '', close, adding: true, effort: false, label: T('Add a model'),
        exclude: rows.map(key), save: row => save([...rows, {route: row.route, model: row.model}])});
    });
  } else add.disabled = true;
  back.onclick = () => save(null);
  draw();
  const acts = el('div', 'aw-roster-acts'); acts.append(add, back);
  sec.append(headRow, fromDefault, ol, acts, said);
  return {el: sec, set(next){ rows = (next || []).slice(); a.roster = rows; draw(); }};
}

// Delete for agent a (every agent but Haskap), as a conversation is deleted (page/trash.js
// deleteConversation): it asks first ("Delete this agent?", what happens, Cancel and Delete),
// then moves it to Trash (POST /api/agents/<id>/trash, harness.catalog.agent_trash), closes
// `then` (View agent, when open), draws the page again and offers Undo in a Saved line. A deleted
// agent of the person's waits in Trash (its saved models kept) until it is deleted
// permanently there; a deleted built-in guest is only left out for this person (no @ list,
// no invitation) until it is restored. Nothing of Haskap's code or catalog is changed.
function awDeleteAgent(a, then){
  const {wrap, body, foot, close} = sheet(T('Delete this agent?'), 'delete-sheet');
  wrap.dataset.part = 'agent-delete-dialog';
  body.append(el('p', 'del-why', a.own ? T('“{name}” moves to Trash. You can restore it from Trash until you delete it permanently there.', {name: a.name})
      : T('“{name}” moves to Trash. You can restore it from Trash.', {name: a.name})),
    el('p', 'del-why dim', a.own
      ? T('Its saved models are kept with it. While it is in Trash no run, workflow or conversation uses it, and a workflow that names it says it is missing.')
      : T('It leaves your agents, the @ list and Haskap’s invitations. Its catalog entry and Haskap are not changed.')));
  // The saved workflows with a step it does, named before it is deleted: each shows that step as
  // missing until the agent is restored.
  const used = (a.own && a.used_in) || [];
  if (used.length) {
    const names = used.map(n => '“' + n + '”').join(', ');
    const u = el('p', 'del-why warn-note', plural(used.length,
      T('The workflow {names} uses it. Once it is deleted, that workflow shows its step as missing and cannot be used until you restore it.', {names}),
      T('These workflows use it: {names}. Once it is deleted, they show its steps as missing and cannot be used until you restore it.', {names})));
    u.dataset.part = 'agent-delete-used-in'; body.append(u);
  }
  const why = el('p', 'problem'); why.id = 'agent-delete-why'; why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'agent-delete-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete')); del.type = 'button'; del.id = 'agent-delete-confirm';
  del.onclick = async () => {
    del.disabled = true; cancel.disabled = true; del.textContent = T('Deleting…');
    const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/trash', 'POST', {});
    if (!r || !r.ok) { del.disabled = false; cancel.disabled = false; del.textContent = T('Delete'); why.textContent = customWhy(r) || T('Not deleted. Try again.'); return; }
    close(); if (typeof then === 'function') then();
    customAgentsData = null; if (typeof loadAgentTrash === 'function') loadAgentTrash();
    awUndoToast(a); if (view.kind === 'profiles') render();
  };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// The Saved line after an agent is deleted: "Moved to Trash: <name>." with Undo (POST
// /api/agents/<id>/restore), as page/trash.js undoToast says it for a conversation.
function awUndoToast(a){
  notifySaved(T('Moved to Trash: {name}.', {name: a.name}), {part: 'trash-toast', announce: T('Moved to Trash: {name}. Undo is available.', {name: a.name}),
    undo: {id: 'agent-trash-undo', onClick: async () => {
      const r = await customSend('/api/agents/' + encodeURIComponent(a.id) + '/restore', 'POST', {});
      customAgentsData = null; if (typeof loadAgentTrash === 'function') loadAgentTrash();
      customNote(r && r.ok ? T('Restored.') : (customWhy(r) || T('Not restored.'))); if (view.kind === 'profiles') render(); }}});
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
    if (!p) return {ok: false, error: T('Couldn’t read this agent’s saved models. Try again.')};
    const backups = (((p.saved || {}).backups) || []).map(b => ({route: b.route, model: b.model}))
      .filter(b => !(b.route === row.route && b.model === row.model));
    const r = await customSend('/api/agent-profiles/' + encodeURIComponent(a.profile), 'PUT',
      {primary: {route: row.route, model: row.model}, backups});
    return r && r.ok ? {ok: true} : {ok: false, error: customWhy(r) || ''};
  };
  awAnchoredMenu(btn, sheetEl, T('{name}’s model', {name: a.name}), 'agent-model-menu', (menu, close) => {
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
    const start = getComputedStyle(btn).direction === 'rtl' ? r.right - w : r.left;   // inline start
    menu.style.width = w + 'px'; menu.style.left = Math.round(Math.max(m, Math.min(start, innerWidth - w - m))) + 'px';
    menu.style.maxHeight = Math.round(Math.max(160, Math.min(560, down ? below : above))) + 'px';
    if (down) { menu.style.top = Math.round(r.bottom + gap) + 'px'; menu.style.bottom = 'auto'; }
    else { menu.style.bottom = Math.round(innerHeight - r.top + gap) + 'px'; menu.style.top = 'auto'; }
  };
  function shut(back){
    if (!menu) return;
    const was = menu; menu = null; btn.setAttribute('aria-expanded', 'false');
    document.removeEventListener('mousedown', outside, true); removeEventListener('resize', place);
    removeEventListener('scroll', place, true);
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
    // (Scrolling the pop-up under it moves it with its button: it has a search field, and a phone's
    // keyboard scrolls the page as it opens, so scrolling does not close it.)
    document.addEventListener('mousedown', outside, true); addEventListener('resize', place);
    addEventListener('scroll', place, true);
  };
}

// Opens Agents & workflows with agent id's View agent, its model menu open too with
// opts.model (where another page says "Change Haskap's model"): the page is drawn, then the
// pop-up (drawAgentsAndWorkflows reads awState.show).
function awOpenAgent(id, opts){
  awState.tab = 'agents'; awState.show = {id, model: !!(opts && opts.model)};
  if (view.kind === 'profiles') render(); else open('profiles');
}

// "N entries and N agents" of workflow w's steps, or ''.
function awCounts(w){
  const n = (w.steps || []).length;
  return n ? plural(n, T('{n} step', {n}), T('{n} steps', {n})) : '';
}

// View workflow: workflow w as a document: its steps in order (a step that is one of the agents
// listed has View agent, its models and Spread models pill), Haskap's checks, what it delivers.
function awViewWorkflow(w){
  const s = awPop(w.name, [T('By {who}', {who: awBy(w.by)}), awCounts(w)].filter(Boolean).join(' · ')); s.body.dataset.part = 'workflow-doc';
  if (w.does) s.body.append(el('p', 'aw-lead', w.does));
  const step = x => {
    const a = x.agent && awState.agents.find(y => y.id === x.agent);
    let view = '';
    if (a) { view = el('button', 'aw-step-agent', T('View agent')); view.type = 'button'; view.dataset.part = 'workflow-step-agent';
      view.setAttribute('aria-label', T('View agent {name}', {name: a.name})); view.onclick = () => awViewAgent(a); }
    // One of the person's saved agents: "Your agent"; one that is gone says why.
    const yours = x.your_agent ? el('span', 'aw-what', T('Your agent')) : '';
    let gone = '';
    if (x.missing) { gone = el('span', 'warn-note', x.missing); gone.dataset.part = 'workflow-step-agent-missing'; }
    return [el('b', null, x.name), yours, view, x.does ? el('span', 'aw-what', x.does) : '', gone];
  };
  s.body.append(awRow(T('Its steps, in order'), w.steps.length ? awList(w.steps.map(step), true) : el('p', 'dim', T('No steps.'))));
  s.body.append(awRow(T('Haskap’s checks'), awList(w.checks)));
  s.body.append(awRow(T('What it delivers'), awList(w.delivers)));
  // A quiet footer, as View agent's: Rename and Delete, for a saved or an imported workflow.
  const acts = el('div', 'aw-acts2'); acts.dataset.part = 'workflow-actions';
  const ren = el('button', 'ghost small', T('Rename')); ren.type = 'button'; ren.id = 'workflow-rename';
  ren.setAttribute('aria-label', T('Rename {name}', {name: w.name}));
  ren.onclick = () => awRenameWorkflow(w, name => { const h = s.wrap.querySelector('.aw-pop-head h3'); if (h) h.textContent = name;
    ren.setAttribute('aria-label', T('Rename {name}', {name})); del.setAttribute('aria-label', T('Delete {name}', {name})); });
  const del = el('button', 'ghost small danger aw-del', T('Delete')); del.type = 'button'; del.id = 'workflow-delete';
  del.setAttribute('aria-label', T('Delete {name}', {name: w.name})); del.onclick = () => awDeleteWorkflow(w, s.close);
  acts.append(ren, del); s.body.append(acts);
}

// Rename for workflow w (saved or imported), as a conversation or a project is renamed
// (page/projects.js projAsk): a pop-up with its name, Cancel and Save. The name is checked as a new
// workflow's is, and never one another workflow has (POST /api/agents/workflows/<id>/rename); a
// refusal stays in the pop-up. Only its name changes: a plan made from it keeps the name it had.
// Then the page is drawn again, `then(name)` is called and a Saved line says so.
function awRenameWorkflow(w, then){
  const {wrap, body, foot, close} = sheet(T('Rename workflow'), 'rename-sheet');
  wrap.dataset.part = 'workflow-rename-dialog';
  const inp = el('input'); inp.type = 'text'; inp.value = w.name || ''; inp.maxLength = 60; inp.id = 'workflow-rename-input';
  const lab = el('label', 'field-label', T('Name')); lab.htmlFor = inp.id;
  const why = el('p', 'problem'); why.id = 'workflow-rename-why'; why.setAttribute('role', 'alert');
  body.append(lab, inp, el('p', 'dim', T('Plans already made from it keep the name they had.')), why);
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'workflow-rename-cancel'; cancel.onclick = close;
  const save = el('button', 'primary', T('Save')); save.type = 'button'; save.id = 'workflow-rename-save';
  const go = async () => {
    const name = inp.value.replace(/\s+/g, ' ').trim();
    if (name === (w.name || '').replace(/\s+/g, ' ').trim()) { close(); return; }
    save.disabled = true; cancel.disabled = true;
    const r = await customSend('/api/agents/workflows/' + encodeURIComponent(w.id) + '/rename', 'POST', {name});
    save.disabled = false; cancel.disabled = false;
    if (!r || !r.ok) { why.textContent = customWhy(r) || T('Not renamed. Try again.'); inp.focus(); return; }
    w.name = r.workflow.name; close();
    if (typeof then === 'function') then(w.name);
    notifySaved(T('Workflow renamed: {name}.', {name: w.name}), {part: 'workflow-rename-toast'});
    if (view.kind === 'profiles') render();
  };
  save.onclick = go; inp.onkeydown = e => { if (e.key === 'Enter' && !imeBusy(e)) { e.preventDefault(); go(); } };
  foot.append(cancel, save);
  setTimeout(() => { inp.focus(); inp.select(); }, 0);
}

// Delete for workflow w (saved or imported), as an agent is deleted (awDeleteAgent): it asks first
// ("Delete this workflow?", what happens, Cancel and Delete), then moves it to Trash (POST
// /api/agents/workflows/<id>/trash, harness.record.saved_workflows), closes `then` (View
// workflow, when open), draws the page again and offers Undo in a Saved line. While it is in Trash
// Haskap neither lists nor uses it; a plan already made from it keeps its own copy.
function awDeleteWorkflow(w, then){
  const {wrap, body, foot, close} = sheet(T('Delete this workflow?'), 'delete-sheet');
  wrap.dataset.part = 'workflow-delete-dialog';
  body.append(el('p', 'del-why', T('“{name}” moves to Trash. You can restore it from Trash until you delete it permanently there.', {name: w.name})),
    el('p', 'del-why dim', T('While it is in Trash, Haskap does not list or use it.') + ' '
      + (w.used ? (w.used === 1 ? T('The plan made from it keeps its own copy and is not changed.')
        : T('The {n} plans made from it keep their own copy and are not changed.', {n: w.used}))
        : T('Nothing else changes.'))));
  const why = el('p', 'problem'); why.id = 'workflow-delete-why'; why.setAttribute('role', 'alert'); body.append(why);
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.id = 'workflow-delete-cancel'; cancel.onclick = close;
  const del = el('button', 'primary danger', T('Delete')); del.type = 'button'; del.id = 'workflow-delete-confirm';
  del.onclick = async () => {
    del.disabled = true; cancel.disabled = true; del.textContent = T('Deleting…');
    const r = await customSend('/api/agents/workflows/' + encodeURIComponent(w.id) + '/trash', 'POST', {});
    if (!r || !r.ok) { del.disabled = false; cancel.disabled = false; del.textContent = T('Delete'); why.textContent = customWhy(r) || T('Not deleted. Try again.'); return; }
    close(); if (typeof then === 'function') then();
    if (typeof loadAgentTrash === 'function') loadAgentTrash();
    awWorkflowUndoToast(w); if (view.kind === 'profiles') render();
  };
  foot.append(cancel, del);
  setTimeout(() => cancel.focus(), 0);
}
// The Saved line after a workflow is deleted: "Moved to Trash: <name>." with Undo (POST
// /api/agents/workflows/<id>/restore), as awUndoToast says it for an agent.
function awWorkflowUndoToast(w){
  notifySaved(T('Moved to Trash: {name}.', {name: w.name}), {part: 'trash-toast', announce: T('Moved to Trash: {name}. Undo is available.', {name: w.name}),
    undo: {id: 'workflow-trash-undo', onClick: async () => {
      const r = await customSend('/api/agents/workflows/' + encodeURIComponent(w.id) + '/restore', 'POST', {});
      if (typeof loadAgentTrash === 'function') loadAgentTrash();
      customNote(r && r.ok ? T('Restored.') : (customWhy(r) || T('Not restored.'))); if (view.kind === 'profiles') render(); }}});
}

// View graph: workflow w's graph in a wide pop-up.
function awViewGraph(w){
  const s = awPop(w.name, [T('By {who}', {who: awBy(w.by)}), awCounts(w)].filter(Boolean).join(' · '), 'aw-graph');
  const box = el('div', 'aw-graph-box'); box.dataset.part = 'workflow-graph'; s.body.append(box);
  if (!w.graph || !window.HaskapGraph) { box.append(el('p', 'dim', T('Its graph cannot be drawn here.'))); return; }
  // Fitted (fit): Fit's view once the pop-up has its size, and again whenever that changes.
  window.HaskapGraph.mountGraph(box, w.graph, {key: 'aw-graph-' + w.id, preview: true, poll: false, fill: true, fit: true});
}

// What stops an entry or skill an agent uses (not installed here), on a line of its own under it.
function awProblem(text, part){
  const p = el('span', 'dim aw-skill-problem', text); p.dataset.part = part;
  return [el('br'), p];
}

// One card: name, maker, what it does, model line, its View buttons (an agent's View agent holds
// its models and its Spread models pill; View details, everything else: awViewDetails). opts
// (an agent's card in a conversation, awProposedCard): {noBy (no "By" line: who made it is not
// known in a chat), id, view (), details () (what its two buttons open), head (a node before
// its name), more (nodes after its model line), acts (buttons before View agent)}.
function awCard(x, kind, opts){
  const o = opts || {};
  const c = el('article', 'aw-card'); c.id = o.id || (kind === 'agent' ? 'agent-card-' : 'workflow-card-') + x.id; c.dataset.part = kind + '-card';
  if (o.head) c.append(o.head);
  const title = el('h3', null, x.name);
  // An agent's mark (its color, or its picture) before its name; Haskap's is its logo.
  if (kind === 'agent' && x.color) {
    const m = el('span', 'aw-mark aw-mark-sm'); m.dataset.letter = (x.name || '?')[0].toUpperCase(); m.setAttribute('aria-hidden', 'true');
    m.dataset.part = 'card-mark'; m.dataset.agentMark = x.id; m.style.setProperty('--agent-color', agentColorCss(x.color));
    if (typeof agentAvatarOn === 'function') agentAvatarOn(m, x.id, x.avatar || '');
    title.prepend(m);
  } else if (kind === 'agent' && x.id === 'haskap') {
    const m = el('span', 'aw-mark aw-mark-sm aw-mark-logo'); m.setAttribute('aria-hidden', 'true'); m.dataset.part = 'card-mark';
    title.prepend(m);
  }
  c.append(title);
  if (!o.noBy) { const by = el('p', 'aw-by'); by.append(...awWords(T('By {who}'), {who: () => awMaker(x.by)})); by.dataset.part = 'card-by'; c.append(by); }
  c.append(el('p', 'aw-does', x.does || ''));
  if (x.model) c.append(el('p', 'aw-model', x.model));
  for (const n of o.more || []) if (n) c.append(n);
  // An agent's ⋯ (every agent but Haskap): its menu as a conversation's row has it (page/trash.js
  // openConvMenu), with Delete agent.
  if (kind === 'agent' && x.deletable && typeof openConvMenu === 'function') {
    const more = el('button', 'aw-card-more', '⋯'); more.type = 'button'; more.dataset.part = 'agent-card-more';
    more.setAttribute('aria-label', T('More for {name}', {name: x.name})); more.setAttribute('aria-haspopup', 'menu'); more.title = T('More actions');
    more.onclick = e => { e.preventDefault(); e.stopPropagation();
      openConvMenu(more, {id: x.id, label: x.name, items: [{id: 'agent-menu-delete', label: T('Delete agent'), danger: true,
        run: () => awDeleteAgent(x)}]}); };
    c.append(more);
  }
  // A workflow's ⋯ on the Workflows tab, as an agent's: Run before merging… (page/before_merge.js),
  // Rename workflow and Delete workflow.
  if (kind === 'workflow' && (x.saved || x.imported) && typeof openConvMenu === 'function') {
    const more = el('button', 'aw-card-more', '⋯'); more.type = 'button'; more.dataset.part = 'workflow-card-more';
    more.setAttribute('aria-label', T('More for {name}', {name: x.name})); more.setAttribute('aria-haspopup', 'menu'); more.title = T('More actions');
    more.onclick = e => { e.preventDefault(); e.stopPropagation();
      openConvMenu(more, {id: x.id, label: x.name, items: [
        {id: 'workflow-menu-before-merge', label: T('Run before merging…'), run: () => bmDialog(x)},
        {id: 'workflow-menu-rename', label: T('Rename workflow'), run: () => awRenameWorkflow(x)},
        {id: 'workflow-menu-delete', label: T('Delete workflow'), danger: true, run: () => awDeleteWorkflow(x)}]}); };
    c.append(more);
  }
  const acts = el('div', 'aw-acts');
  const btn = (label, go, id) => { const b = el('button', 'ghost small', label); b.type = 'button'; b.onclick = go; if (id) b.dataset.part = id; acts.append(b); };
  for (const b of o.acts || []) if (b) acts.append(b);
  // An agent's two, as a catalog entry's View workflow and View graph (page/catalog.js).
  if (kind === 'agent') { btn(T('View agent'), o.view || (() => awViewAgent(x)), 'view-agent');
    btn(T('View details'), o.details || (() => awViewDetails(x)), 'view-details'); }
  else { btn(T('View workflow'), () => awViewWorkflow(x), 'view-workflow'); btn(T('View graph'), () => awViewGraph(x), 'view-graph'); }
  c.append(acts); return c;
}

// ---- The Workflows tab: the person's saved workflows and the imported ones ----

// Opens Agents & workflows on the Workflows tab with workflow id's graph open (its "Open in
// Workflows" in a conversation, and a plan's "From your workflow"): the page is drawn, then the
// graph (awWorkflowsInto reads awState.showWorkflow).
function awOpenWorkflow(id){
  awState.tab = 'workflows'; awState.showWorkflow = id || null;
  if (view.kind === 'profiles') render(); else open('profiles');
}

// Fills the Workflows tab's panel with workflows (GET /api/agents/library's: saved and imported
// only), each card with what it asks for each time and how often it was used; a click on a card
// (not on its buttons) opens its graph, as View graph does. Then the graph awOpenWorkflow asked for.
function awWorkflowsInto(panel, workflows){
  for (const w of workflows) {
    const c = awCard(w, 'workflow');
    const facts = [w.asks && w.asks.length ? T('Asks for: {list}', {list: w.asks.join(', ')}) : '',
      w.used ? plural(w.used, T('Used {n} time', {n: w.used}), T('Used {n} times', {n: w.used})) : (w.saved ? T('Not used yet') : '')].filter(Boolean);
    if (facts.length) { const p = el('p', 'aw-model', facts.join(' · ')); p.dataset.part = 'workflow-card-facts'; c.insertBefore(p, c.querySelector('.aw-acts')); }
    const before = bmCardLine(w); if (before) c.insertBefore(before, c.querySelector('.aw-acts'));
    c.dataset.kind = w.imported ? 'imported' : 'saved'; c.style.cursor = 'pointer';
    c.addEventListener('click', e => { if (!e.target.closest('button, a, input, select, textarea')) awViewGraph(w); });
    panel.append(c);
  }
  if (!workflows.length) {
    // Empty: the Library's empty state (page/library.js .pcard.lib-empty).
    const empty = el('section', 'pcard lib-empty aw-wf-empty'); empty.dataset.part = 'workflows-empty';
    empty.append(el('h3', null, T('No workflows yet')),
      el('p', null, T('Ask Haskap for one with New workflow, or keep a plan’s workflow with Save as workflow on its card.')));
    panel.append(empty);
  }
  setTimeout(() => bmPushedInto(panel, workflows), 0);
  const want = awState.showWorkflow; awState.showWorkflow = null;
  const one = want && workflows.find(x => x.id === want);
  if (one) setTimeout(() => awViewGraph(one), 0);
}

// The split button: its main part makes the thing with Haskap; ▾ holds the other actions.
function awSplit(page, rerender){
  const wrap = el('div', 'aw-split'); wrap.dataset.part = 'agents-new';
  const main = el('button', 'primary small'); main.type = 'button'; main.id = 'agents-new-main';
  const more = el('button', 'primary small aw-more'); more.type = 'button'; more.id = 'agents-new-more';
  more.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3"/></svg>';
  more.setAttribute('aria-haspopup', 'menu'); more.setAttribute('aria-expanded', 'false');
  const label = () => { const agents = awState.tab === 'agents'; main.textContent = agents ? T('New agent') : T('New workflow');
    more.setAttribute('aria-label', agents ? T('More agent actions') : T('More workflow actions')); };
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
      item('import', T('Import an agent'), () => customImport(more));
      item('export-all', T('Export all agents'), awExportAll);
      const apply = hidden.querySelector('#defaults-apply'), restore = hidden.querySelector('#defaults-restore-open');
      item('apply', T('Apply recommended setup'), () => apply && apply.click(), !apply || apply.disabled);
      item('restore', T('Restore previous models'), () => restore && restore.click(), !restore || restore.disabled);
    } else {
      item('import-workflow', T('Import a workflow'), () => awImportWorkflows(rerender));
      item('export-workflows', T('Export all workflows'), awExportWorkflows);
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
  const s = sheet(T('Export all'), 'aw-doc');
  if (!files.length) { s.body.append(el('p', null, T('You have no agents of your own to export yet.'))); }
  else {
    s.body.append(el('p', null, T('Each file holds an agent’s structure and your words only. Model choices, keys, sign-ins and authorizations are not in it.')));
    const ul = el('ul');
    for (const f of files) {
      const a = el('a', null, f.name); a.download = f.name;
      a.href = URL.createObjectURL(new Blob([typeof f.file === 'string' ? f.file : JSON.stringify(f.file, null, 2)], {type: 'application/json'}));
      const li = el('li'); li.append(a); ul.append(li);
    }
    s.body.append(ul);
  }
  const close = el('button', 'primary', T('Close')); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// Export all workflows: the workflows the Workflows tab lists in one file
//   (POST /api/agents/export-workflows), without what a run sets, which it says it left out.
async function awExportWorkflows(){
  const r = await customSend('/api/agents/export-workflows', 'POST', {});
  const s = sheet(T('Export all workflows'), 'aw-doc');
  const n = (((r || {}).file || {}).workflows || []).length;
  if (!r || r.ok === false || !r.file) s.body.append(el('p', 'problem', T('Not exported: {error}', {error: customWhy(r) || T('try again.')})));
  else if (!n) s.body.append(el('p', null, T('You have no workflows to export yet.')));
  else {
    s.body.append(el('p', null, n === 1 ? T('One workflow in one file: each one’s steps and checks. A run’s own settings (the models, machines and tests of its steps) and your project notes are not in it.')
      : T('{n} workflows in one file: each one’s steps and checks. A run’s own settings (the models, machines and tests of its steps) and your project notes are not in it.', {n})));
    for (const x of r.left_out || []) { const p = el('p', 'dim', T('Left out: {what}.', {what: x})); p.dataset.part = 'workflow-export-left-out'; s.body.append(p); }
    const a = el('a', null, r.name); a.download = r.name; a.id = 'workflows-export-download';
    a.href = URL.createObjectURL(new Blob([JSON.stringify(r.file, null, 2) + '\n'], {type: 'application/json'}));
    s.body.append(a);
  }
  const close = el('button', 'primary', T('Close')); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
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
    if (f.size > 256 * 1024) { customNote(T('Not imported: the file is larger than 256 KB.')); return; }
    let file;
    try { file = JSON.parse(await f.text()); } catch (e) { customNote(T('Not imported: the file is not JSON.')); return; }
    await awImportWorkflowsFile(file, rerender);
  };
  input.click();
}
// The preview and Import of a parsed workflows file (awImportWorkflows).
async function awImportWorkflowsFile(file, rerender){
  const r = await customSend('/api/agents/import-workflows', 'POST', {file, confirm: false});
  const s = sheet(T('Import a workflow'), 'aw-doc');
  const why = el('p', 'problem'); why.id = 'workflows-import-why'; why.setAttribute('role', 'alert');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
  if (!r || !r.ok || !r.preview) {
    s.body.append(el('p', null, T('This file cannot be imported. Nothing was written.')), why);
    why.textContent = customWhyAll(r) || T('It is not a workflows file.');
    s.foot.append(cancel); return;
  }
  const ul = el('ul'); ul.id = 'workflows-import-names';
  for (const n of r.preview.names || []) ul.append(el('li', null, n));
  s.body.append(ul);
  for (const x of r.preview.lines || []) s.body.append(el('p', 'dim', sentence(x)));
  s.body.append(why);
  const go = el('button', 'primary', T('Import')); go.type = 'button'; go.id = 'workflows-import-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const done = await customSend('/api/agents/import-workflows', 'POST', {file, confirm: true});
    if (!done || !done.ok) { go.disabled = false; why.textContent = customWhyAll(done) || T('Not imported.'); return; }
    s.close(); const n = (done.workflows || []).length;
    customNote(n === 1 ? T('{name} imported.', {name: done.workflows[0].name}) : T('{n} workflows imported.', {n}));
    awState.tab = 'workflows'; if (typeof rerender === 'function') rerender(); else render();
  };
  s.foot.append(cancel, go);
}

// Draws Agents & workflows into page.
async function drawAgentsAndWorkflows(page, rerender){
  page.dataset.part = 'agents-and-workflows';
  const [lib, gh] = await Promise.all([api('/api/agents/library').catch(e => ({error: String(e.message || e)})),
    awState.login === null ? api('/api/github').catch(() => ({})) : Promise.resolve(null)]);
  if (gh) awState.login = gh.connected && gh.login ? gh.login : '';
  if (lib.error) { page.append(el('div', 'problem', T('Could not load the agents: {error}', {error: lib.error}))); return; }
  // A tooltip left from the page drawn before goes with it.
  for (const t of document.querySelectorAll('.aw-tip')) t.remove();
  awState.agents = lib.agents;
  const head = el('div', 'aw-head');
  const tabs = el('div', 'tabs wf-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', T('Agents & workflows'));
  const panels = {agents: el('div', 'aw-grid'), workflows: el('div', 'aw-grid')};
  panels.agents.id = 'aw-agents'; panels.workflows.id = 'aw-workflows';
  const split = awSplit(page, rerender);
  const tab = (id, text, n) => { const b = el('button', null, text + ' (' + n + ')'); b.type = 'button'; b.id = 'aw-tab-' + id;
    b.setAttribute('role', 'tab'); b.setAttribute('aria-controls', panels[id].id); b.onclick = () => show(id); tabs.append(b); return b; };
  const ta = tab('agents', T('Agents'), lib.agents.length), tw = tab('workflows', T('Workflows'), lib.workflows.length);
  const show = id => { awState.tab = id; ta.setAttribute('aria-selected', String(id === 'agents')); tw.setAttribute('aria-selected', String(id === 'workflows'));
    ta.tabIndex = id === 'agents' ? 0 : -1; tw.tabIndex = id === 'workflows' ? 0 : -1;
    panels.agents.hidden = id !== 'agents'; panels.workflows.hidden = id !== 'workflows'; split.label(); };
  tabs.addEventListener('keydown', e => { if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return; e.preventDefault();
    const to = awState.tab === 'agents' ? 'workflows' : 'agents'; show(to); document.getElementById('aw-tab-' + to).focus(); });
  // The toolbar's right end: the button for all Spread models pills, then New agent.
  // What every agent does in a conversation (Spread models, group chats), in one place; then New.
  const tools = el('div', 'aw-tools'); tools.append(awTogether(), split.el);
  head.append(tabs, tools); page.append(head);
  for (const a of lib.agents) panels.agents.append(awCard(a, 'agent'));
  awWorkflowsInto(panels.workflows, lib.workflows);
  page.append(panels.agents, panels.workflows);
  show(awState.tab);
  const want = awState.show; awState.show = null;
  const one = want && lib.agents.find(x => x.id === want.id);
  if (one) setTimeout(() => awViewAgent(one, {model: want.model}), 0);
}
