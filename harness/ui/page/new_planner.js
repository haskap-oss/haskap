// harness/ui/page/new_planner.js
// Purpose: Conversations with Haskap and their group chat (harness.haskap_agents), the
//   conversation box's plan flow: #planner lists the conversations and starts one; #planner/<id>
//   is one conversation: its messages, with system lines for who joins and leaves, Haskap's
//   invitations and a rejected survey; Haskap's questions before a plan in a panel above the
//   chat box (npSurvey: numbered answers and a typed Other on every question, ‹ n of N ›, ×
//   to reject, no skipping; Send and voice off while it is open; the answers posted as your
//   message), the Proposed plan card (page/plan.js hostPlanCard: one document of the goal, the
//   steps, the workflow and its graph, one line of how it runs from your answers, the modifiers
//   for this run and Start run), guests brought in by @mention or Haskap and their replies (no
//   panel of guests: they leave after their verdict), a chat box that takes voice (with Stop
//   while a turn runs), a turn that did not finish said plainly with its retry (a plan's usage
//   limit and when it resets, the conversation's model requests or spending limit, your Stop), a
//   guest that could not answer with its own retry (at a plan's limit: when it resets, in your
//   time), what the conversation started from (attached files, a workflow of yours, an
//   earlier conversation it continues), and an agent Haskap proposed, with Save agent (New agent
//   on Agent profiles opens a new conversation for that: npStartAgent; New workflow:
//   npStartWorkflow; both open with Haskap's own first message, npOpeningInto, and may come with a
//   skill pack chosen in the Catalog; Ask Haskap to use it: npAskToUse).
// Used by: index.html (render: renderNewPlanner; the conversation box opens a conversation here
//   after its first message, when Haskap's model is on a plan); reads and writes
//   /api/agents (harness.ui.agents_routes, harness.ui.plan_runs). A turn runs on the server in
//   the background; this page follows it by reading the conversation again every POLL_MS while
//   "speaking" is true.

const NEWPLAN_CSS = `
.np-page{display:grid;gap:16px;width:100%}.np-lead{color:var(--dim);margin:0}
.np-form{display:grid;gap:8px}.np-form textarea{min-height:70px;width:100%}.np-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.np-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}.np-list a{display:block;padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-box);text-decoration:none;color:inherit}
.np-msgs{display:grid;gap:10px}.np-msg{border-radius:var(--r-box);padding:8px 12px;background:var(--raised);border:1px solid var(--line-soft)}
.np-msg[data-who=person]{background:var(--panel)}.np-msg[data-who=haskap]{background:transparent;border-style:dashed;color:var(--dim);font-size:13px}
.np-who{font-size:12px;color:var(--dim);margin-bottom:3px}
.np-msgs > .np-msg[data-who=shared]{background:var(--raised);border:1px solid var(--line);border-left:3px solid var(--accent)}
.np-ink-pic{display:block;max-width:100%;max-height:260px;border-radius:10px;border:1px solid var(--line-soft)}
.np-deck-md{white-space:pre-wrap;font-size:12.5px;max-height:220px;overflow:auto;background:var(--code);color:var(--code-ink);border-radius:8px;padding:8px}
.np-shared-card{background:var(--panel);border:1px solid var(--line-soft);border-radius:10px;padding:8px 10px;font-size:13px;color:var(--dim)}
.np-q,.np-task,.np-guests{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px;background:var(--raised)}
.np-q h3,.np-task h3,.np-guests h3{margin:0;font-size:15px}
.np-opt{display:grid;text-align:left;gap:2px;padding:8px 10px}.np-opt small{color:var(--dim)}
.np-card{border:1px solid var(--line-soft);border-radius:var(--r-box);padding:8px 10px;display:grid;gap:4px}
.np-card[data-verdict=agree]{border-color:var(--st-completed)}.np-card[data-verdict=disagree]{border-color:var(--st-failed)}
.np-box{display:grid;gap:6px}.np-box textarea{width:100%;min-height:60px}
.np-problem{color:var(--st-failed)}
.np-agent{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px;background:var(--raised)}
.np-agent h3{margin:0;font-size:15px}.np-agent dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 14px;margin:0}
.np-agent dt{color:var(--dim)}.np-agent dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;min-width:0}
/* Who said what, at a glance (the mockup's group chat): you on the right; Haskap and guests on the
   left, each with its round mark and its name above its words. */
.np-msgs > .np-msg{justify-self:start;max-width:min(680px,88%);min-width:0;overflow-wrap:anywhere}
.np-msgs > .np-msg[data-who=person]{justify-self:end;background:var(--bubble-me);border-color:transparent;border-radius:16px 16px 4px 16px}
.np-msgs > .np-msg[data-who=person] > .np-who{display:none}
.np-msgs > .np-msg[data-who=planner],.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{position:relative;margin-left:40px;max-width:min(680px,calc(88% - 40px));background:var(--raised);border:1px solid var(--line);border-radius:4px 16px 16px 16px}
.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{border-left:3px solid var(--st-warning)}
.np-msgs > .np-msg[data-mark]::before{content:attr(data-mark);position:absolute;left:-40px;top:0;width:30px;height:30px;box-sizing:border-box;border-radius:50%;display:grid;place-items:center;font-size:11.5px;font-weight:700;background:var(--accent-fill);color:var(--on-accent)}
.np-msgs > .np-msg[data-logo]::before{background:var(--raised) url("/assets/haskap.png") center/18px auto no-repeat;box-shadow:inset 0 0 0 1px var(--line)}
.np-msgs > .np-msg[data-who=guest]::before,.np-msgs > .np-msg[data-who=card]::before{background:var(--panel);color:var(--st-warning);border:1.5px solid var(--st-warning)}
.np-notice{display:flex;align-items:center;gap:12px;margin:2px 0;color:var(--link);font-size:13px;font-weight:600;text-align:center}
.np-notice::before,.np-notice::after{content:'';flex:1;height:1px;background:var(--accent-ring)}
.np-notice > span{padding:3px 12px;border:1px solid var(--accent-ring);border-radius:999px;background:var(--accent-soft)}
/* Haskap's questions, above the box: the question in the display face, numbered rows with a line
   between them, Other as a row of its own. */
.np-survey{border:1px solid var(--line);border-radius:14px;background:var(--raised);box-shadow:var(--shadow-md);padding:10px;margin-bottom:8px;display:grid;gap:2px}
.np-survey-head{display:flex;align-items:center;gap:10px;justify-content:space-between;padding:2px 4px 8px}
.np-survey-head b{flex:1;font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:18px;color:var(--ink)}
.np-survey-nav{display:inline-flex;align-items:center;gap:6px;flex:none;color:var(--dim);font-size:12.5px;white-space:nowrap}
.np-survey-nav button{min-height:24px;width:24px;min-width:24px;padding:0;border:0;background:transparent;color:var(--dim);font-size:16px;border-radius:6px}
.np-survey-nav button:not(:disabled):hover{background:var(--accent-soft);color:var(--link)}
.np-survey-nav button:disabled{opacity:.35}
.np-survey-body{display:grid;gap:2px}
.np-survey-opt{display:flex;justify-content:flex-start;width:100%;gap:12px;align-items:center;text-align:left;min-height:42px;padding:4px 6px;border:0;border-top:1px solid var(--line-soft);border-radius:0;background:transparent;color:var(--ink);font:inherit;font-size:14px;font-weight:400;cursor:pointer}
.np-survey-opt:hover,.np-survey-opt[aria-pressed=true]{background:var(--accent-soft)}
.np-survey-opt small{display:block;color:var(--dim);font-size:12.5px}
.np-survey-num{display:inline-grid;place-items:center;flex:none;width:22px;height:22px;border-radius:6px;background:var(--panel);color:var(--link);font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}
.np-survey-other{display:flex;gap:12px;align-items:center;min-height:42px;padding:0 6px;border-top:1px solid var(--line-soft);cursor:text}
.np-survey-other:hover,.np-survey-other:focus-within{background:var(--accent-soft)}
.np-survey .np-survey-other input{flex:1;min-width:0;border:0;border-radius:0;background:transparent;height:40px;padding:0;font-size:14px;color:var(--ink);box-shadow:none;outline:none}
.np-survey-keys{color:var(--faint);font-size:11.5px;padding:6px 4px 0;text-align:center}
@media (max-width:640px){.np-agent dl{grid-template-columns:1fr}}
/* Haskap's opening of New agent and New workflow, on the new conversation's page: its message
   (Haskap's mark and name, as in a conversation) with three suggestions in the start page's style. */
.np-msgs.np-opening{margin:26px 0 0}
.np-msgs.np-opening > .np-msg[data-who=planner]{max-width:min(760px,calc(100% - 40px));color:var(--ink)}
.np-opening .np-opening-text{margin:0;max-width:none;font-size:15px;line-height:1.6;color:var(--ink)}
.np-opening .prompt-ideas.np-opening-ideas{margin:12px 0 2px}
.np-opening .prompt-ideas-list{grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:8px}
.np-opening .prompt-ideas .prompt-idea,.np-opening .prompt-ideas .prompt-idea:first-child{min-height:0;padding:8px 10px;border:1px solid var(--line-soft);border-radius:var(--r-box);background:var(--bg)}
.np-opening .prompt-ideas .prompt-idea:hover:not(:disabled){background:var(--accent-soft);border-color:var(--accent-ring)}
.np-opening .prompt-ideas .prompt-idea:focus-visible{outline:2px solid var(--link);outline-offset:1px}
`;
(() => { const s = document.createElement('style'); s.id = 'newplan-css'; s.textContent = NEWPLAN_CSS; document.head.append(s); })();

// How often a running turn is followed, in milliseconds.
const NP_POLL_MS = 2000;
// What each open conversation with Haskap last read (GET /api/agents/c/<id>), by id: the composer
// is its chat box (index.html updateComposer: Send, or Stop while it speaks).
const agentViews = new Map();
// Reads the open conversation again now (set by renderAgentConversation; the composer calls it
// after sending or stopping).
let npRefresh = null;
// Conversations whose next message is the change Adjust plan asked for (the composer says so).
const npAdjusting = new Set();
// What the next new conversation is started for: 'agent' after New agent (the composer says so,
// and its first message asks Haskap to make an agent), 'edit_agent' after Edit with Haskap (with
// npNewAgent, the agent to change, and its name); '' otherwise. index.html updateComposer clears
// them once another page opens.
let npNewIntent = '', npNewAgent = {id: '', name: ''};
// The skill pack chosen in the Catalog for the next new conversation (its "Make an agent with it"
// or "Add to a workflow"), by entry id; '' otherwise. Cleared with npNewIntent.
let npNewPack = '';
// Haskap's opening shown on the new conversation's page: {intent, pack} it was assembled for, or
// null (GET /api/agents/opening; npOpeningInto).
let npOpening = null;

// New agent (Agents and workflows): agents are made through Haskap, never in a form. Opens a new
// conversation with Haskap's own first message (npOpeningInto); the person's first message
// describes the agent; Haskap asks what it needs and proposes it. With an agent of the person's
// ({id, name}: Edit with Haskap in its View agent), the conversation starts from that agent as
// saved, and Haskap proposes its changes, saved as a new version. With {pack} (a skill pack's
// "Make an agent with it" in the Catalog), the opening names that pack and its suggestions use it.
function npStartAgent(agent){
  npNewIntent = agent && agent.id ? 'edit_agent' : 'agent';
  npNewAgent = agent && agent.id ? {id: agent.id, name: agent.name || ''} : {id: '', name: ''};
  npNewPack = agent && agent.pack ? String(agent.pack) : '';
  open('none');
  if (typeof updateComposer === 'function') updateComposer();
  const box = $('#input'); if (box) box.focus();
}

// New workflow (Agents and workflows' Workflows tab, or a skill pack's "Add to a workflow" with
// {pack}): a new conversation with Haskap's own first message about workflows; Haskap plans one
// from catalog entries and skills, kept on the Workflows tab.
function npStartWorkflow(opts){
  npNewIntent = 'workflow'; npNewAgent = {id: '', name: ''};
  npNewPack = opts && opts.pack ? String(opts.pack) : '';
  open('none');
  if (typeof updateComposer === 'function') updateComposer();
  const box = $('#input'); if (box) box.focus();
}

// "Ask Haskap to use it" (a skill pack in the Catalog): a new conversation with "Use <name> to "
// typed in the box and the cursor at its end; nothing is sent. A draft already in the box is kept,
// the words put after it on a line of their own.
function npAskToUse(name){
  npNewIntent = ''; npNewAgent = {id: '', name: ''}; npNewPack = '';
  open('none');
  const box = $('#input'); if (!box) return;
  const words = 'Use ' + name + ' to ';
  const had = box.value.replace(/\s+$/, '');
  box.value = had ? had + '\n\n' + words : words;
  box.dispatchEvent(new Event('input', {bubbles: true}));
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

// Whether the new conversation's page shows Haskap's opening for the intent now (the composer
// sends opening: true, and the server keeps it as the first message).
function npOpeningShown(){
  return !!(npOpening && npOpening.intent === npNewIntent && npOpening.pack === npNewPack
    && document.querySelector('#thread [data-part=np-opening] [data-part=np-opening-text]'));
}

// Haskap's own first message on the new conversation's page, for New agent and New workflow
// (npNewIntent 'agent' or 'workflow'): put into box (the welcome page) as a Haskap message (its
// logo, "Haskap" above it), never as the person's; its words and three suggestions come from GET
// /api/agents/opening, which the server assembles from the catalog and the repository's file names
// with no model call. A suggestion sends its request as the person's message (the composer's own
// Send, with the intent); from there it is a normal conversation. Returns: whether it drew one.
function npOpeningInto(box){
  const intent = typeof npNewIntent === 'string' ? npNewIntent : '';
  if (intent !== 'agent' && intent !== 'workflow') { npOpening = null; return false; }
  const pack = npNewPack;
  npOpening = {intent, pack};
  const msgs = el('div', 'np-msgs np-opening'); msgs.dataset.part = 'np-opening';
  const m = el('div', 'np-msg'); m.dataset.who = 'planner'; m.dataset.mark = ''; m.dataset.logo = '';
  m.append(el('div', 'np-who', 'Haskap'));
  const said = el('div', 'np-opening-body'); said.setAttribute('aria-live', 'polite');
  m.append(said); msgs.append(m); box.append(msgs);
  const q = '/api/agents/opening?for=' + intent + (pack ? '&pack=' + encodeURIComponent(pack) : '');
  api(q).then(o => {
    if (!said.isConnected || npNewIntent !== intent || npNewPack !== pack) return;
    if (!o || o.error) { said.append(el('p', 'np-problem', (o && o.error) || 'Haskap could not open this.')); return; }
    const text = el('p', 'np-opening-text', o.text); text.dataset.part = 'np-opening-text';
    const ideas = el('div', 'prompt-ideas np-opening-ideas'); ideas.dataset.part = 'np-opening-ideas';
    ideas.setAttribute('aria-label', 'Suggestions');
    const list = el('div', 'prompt-ideas-list');
    for (const s of o.suggestions || []) {
      const b = el('button', 'prompt-idea'); b.type = 'button'; b.dataset.part = 'np-opening-suggestion';
      b.append(el('span', 'prompt-idea-label', s.label), el('span', 'prompt-idea-detail', s.request));
      b.onclick = () => npSuggest(s.request);
      list.append(b);
    }
    ideas.append(list); said.append(text, ideas);
  }).catch(e => { if (said.isConnected && e.message !== 'locked') said.append(el('p', 'np-problem', 'Haskap could not open this: ' + e.message)); });
  return true;
}

// Sends a suggestion of Haskap's opening as the person's first message: the request goes in the
// box and the composer's Send sends it, with the intent and pack. A box that is held (the start
// page's steps not done) says why and sends nothing; a draft already in the box is kept and
// nothing is sent (as the start page's ideas keep one), so nothing typed is lost.
function npSuggest(request){
  const box = $('#input'), send = $('#send');
  if (!box || !send) return;
  if (box.readOnly || send.disabled) { announce(box.readOnly ? box.placeholder : 'Haskap cannot take a message yet.'); return; }
  if (box.value.trim()) { announce('Your draft is kept. Clear it first to send a suggestion.'); box.focus(); return; }
  box.value = request; box.dispatchEvent(new Event('input', {bubbles: true}));
  send.click();
}

// The agent Haskap proposed (v.agent: {version, fields, tools, skills, saved, edit_of}): its name,
// what it is for, its instructions, tools and skills (each with its pack, licence and risk), and
// Save agent (POST /api/agents/c/<id>/save-agent with the
// version read); once saved, a link to its View agent in Agents and workflows. Changes to an agent
// of the person's (edit_of: Edit with Haskap) are "Proposed changes", saved as its new version,
// its limits kept as they are. Returns the element.
function npAgent(cid, v, refresh){
  const a = v.agent || {}, f = a.fields || {}, sec = el('section', 'np-agent'); sec.dataset.part = 'np-agent';
  sec.dataset.version = String(a.version || 0);
  if (a.edit_of) sec.dataset.editOf = a.edit_of;
  sec.append(el('h3', null, (a.edit_of ? 'Proposed changes: ' : 'Proposed agent: ') + (f.name || '')));
  const dl = el('dl');
  const row = (k, x) => { if (!String(x || '').trim()) return; dl.append(el('dt', null, k), el('dd', null, x)); };
  row('Description', f.description); row('Purpose', f.purpose); row('Instructions', f.instructions);
  row('Tools', (a.tools || []).map(t => t.label).join(', ') || 'None');
  // The skills it carries from installed skill packs: each with its pack, licence and risk.
  if ((a.skills || []).length) {
    row('Skills', a.skills.map(s => s.skill + ' from ' + s.pack + (s.licence ? ' · ' + s.licence : '')
      + (s.risk ? ' · Risk: ' + s.risk : '')).join('\n'));
    dl.lastElementChild.dataset.part = 'np-agent-skills';
  }
  sec.append(dl);
  if (a.edit_of) { const k = el('p', 'dim', 'Limits are kept as they are. Saving makes a new version of the same agent.'); k.dataset.part = 'np-agent-limits'; sec.append(k); }
  sec.append(el('p', 'dim', 'Its tools alone decide what it may do; its words never grant anything. Saving approves no spending.'));
  const out = el('div'); out.setAttribute('role', 'status');
  if (a.saved) {
    const go = el('a', null, 'Open ' + a.saved.name + ' in Agents and workflows'); go.href = '#agent-profiles';
    go.dataset.part = 'np-agent-open'; go.onclick = e => { e.preventDefault(); awOpenAgent(a.saved.id); };
    out.append(el('span', null, a.edit_of && a.saved.version ? 'Saved as version ' + a.saved.version + '. ' : 'Saved. '), go);
  } else {
    const save = el('button', 'primary', 'Save agent'); save.type = 'button'; save.id = 'np-save-agent';
    save.disabled = !!v.speaking;
    save.onclick = async () => { save.disabled = true; out.textContent = 'Saving…';
      const r = await post('/api/agents/c/' + cid + '/save-agent', {version: a.version}).catch(e => reachError(e));
      if (r && r.agent && r.agent.saved) { if (typeof customAgentsData !== 'undefined') customAgentsData = null; refresh(); return; }
      save.disabled = false; out.textContent = ''; out.append(el('p', 'np-problem', (r && r.error) || 'Not saved.')); };
    sec.append(save);
  }
  sec.append(out);
  return sec;
}

// A text box with voice input (page/voice.js) that remembers whether its text came from speech.
// Returns {box (the element), input, spoken () (true when voice put text in), clear ()}.
function npBox(placeholder){
  const box = el('div', 'np-box'), input = el('textarea'); input.placeholder = placeholder; input.rows = 2;
  let spoken = false, voice = null;
  const bar = el('div', 'np-row');
  if (window.HaskapVoice) { voice = window.HaskapVoice.attach(input, {onText: () => { spoken = true; }}); bar.append(voice.el); }
  box.append(input, bar);
  return {box, input, bar, spoken: () => spoken, clear: () => { input.value = ''; spoken = false; }};
}

// Follows a job that starts a conversation until it has an id, then opens it.
async function npFollowJob(job, out){
  for (;;) {
    const j = await api('/api/agents/job/' + encodeURIComponent(job)).catch(e => reachError(e));
    if (j.state === 'done' && j.id) { open('planner', j.id); return; }
    if (j.state === 'failed' || j.error) { out.textContent = ''; out.append(el('p', 'np-problem', j.error || 'It could not start.')); return; }
    await new Promise(r => setTimeout(r, NP_POLL_MS));
    if (view.kind !== 'planner') return;
  }
}

// #planner: what Haskap does, a form to start a conversation (request, connection, voice), and
// the conversations so far.
async function renderNewPlanner(id){
  if (id) return renderAgentConversation(id);
  const mine = renderSeq;
  $('#title').textContent = 'Haskap';
  const page = el('div', 'np-page'); page.dataset.part = 'new-planner';
  page.append(el('h2', null, 'Plan with Haskap'),
    el('p', 'np-lead', 'Haskap runs on your plan’s own client. It asks at most five questions, '
      + 'proposes a task and a plan made only of catalog entries, with the workflow that runs it, and you can invite guests such as the Critic. '
      + 'Start the plan and it runs on the LangGraph host under Haskap’s controls. The conversation box plans here too '
      + 'when Haskap’s model is on a plan.'));
  $('#thread').append(page);
  let o;
  try { o = await api('/api/agents'); } catch (e) { if (e.message !== 'locked') page.append(el('div', 'problem', 'Could not load: ' + e.message)); return; }
  if (mine !== renderSeq) return;
  const form = el('section', 'np-form'); form.dataset.part = 'new-planner-form';
  const b = npBox('What do you want done?');
  const sel = el('select'); sel.id = 'np-connection'; sel.setAttribute('aria-label', 'Connection');
  for (const c of o.connections || []) { const opt = el('option', null, c); opt.value = c; sel.append(opt); }
  const go = el('button', 'primary', 'Start'); go.type = 'button'; go.id = 'np-start';
  const out = el('div');
  if (!(o.connections || []).length) { go.disabled = true; out.append(el('p', 'dim', 'Connect a model in Settings, Models first.')); }
  b.bar.append(sel, go);
  go.onclick = async () => {
    if (!b.input.value.trim()) { b.input.focus(); return; }
    go.disabled = true; out.textContent = ''; out.append(el('p', 'dim', 'Haskap is reading your request…'));
    const r = await post('/api/agents/planner', {request: b.input.value, connection: sel.value, spoken: b.spoken()}).catch(e => reachError(e));
    if (!r.job) { go.disabled = false; out.textContent = ''; out.append(el('p', 'np-problem', r.error || 'It could not start.')); return; }
    // The conversation is made at once (its first turn runs on): opened now, it follows the turn.
    if (r.id) open('planner', r.id); else npFollowJob(r.job, out);
  };
  form.append(el('h3', null, 'Start'), b.box, out);
  page.append(form);
  const rows = o.planner || [];
  if (rows.length) {
    const ul = el('ul', 'np-list'); ul.dataset.part = 'np-planner-list';
    for (const r of rows) { const a = el('a', null, r.title || r.id); a.href = '#planner/' + r.id; a.onclick = e => { e.preventDefault(); open('planner', r.id); }; const li = el('li'); li.append(a); ul.append(li); }
    page.append(el('h3', null, 'Conversations with Haskap'), ul);
  }
}

// One message of the conversation: who said it, and its text (Markdown drawn safely by md()).
function npMessage(m){
  // A system line: who joined or left, whom Haskap invited, a rejected survey.
  // Something a member showed on a voice call's stage (harness.voice.call): a card.
  if (m.who === 'system' && m.shared) { const d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-shared';
    d.append(el('div', 'np-who', (m.shared.by || '') + ' · shared on the call'), el('div', 'np-shared-card', 'Shared: ' + (m.shared.title || ''))); return d; }
  // A deck Haskap presented on a call: its title, its outline, and Present (again, here).
  if (m.who === 'system' && m.deck) { const k = m.deck, d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-deck';
    d.append(el('div', 'np-who', (k.by || 'Haskap') + ' · presented on the call'));
    const c = el('div', 'np-shared-card'); c.append(el('b', null, k.title || 'Slides'), ' · ' + (k.slides || 1) + ((k.slides || 1) === 1 ? ' slide' : ' slides'));
    const more = el('details'); more.append(el('summary', null, 'Its outline'), el('pre', 'np-deck-md', k.markdown || ''));
    const go = el('button', 'ghost small', 'Present'); go.type = 'button'; go.dataset.part = 'np-deck-present';
    go.onclick = () => { if (window.HaskapCall && window.HaskapCall.presentDeck) window.HaskapCall.presentDeck((typeof view !== 'undefined' && view && view.id) || '', k); };
    d.append(c, more, go); return d; }
  // Ink drawn on the stage of a call: a picture of it.
  if (m.who === 'system' && m.ink) { const d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-ink';
    d.append(el('div', 'np-who', m.text || 'Ink'));
    if (/^data:image\/png;base64,/.test(m.ink.png || '')) { const img = el('img', 'np-ink-pic'); img.src = m.ink.png; img.alt = m.text || 'Ink'; d.append(img); }
    else d.append(el('div', 'np-shared-card', (m.ink.count || 0) + ' marks'));
    return d; }
  if (m.who === 'system') { const n = el('div', 'np-notice'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    n.append(el('span', null, m.text || '')); return n; }
  const d = el('div', 'np-msg'); d.dataset.who = m.who;
  // A guest speaks by its name, as anyone in the conversation does: no tag, no verdict badge.
  const who = {person: 'You', planner: 'Haskap', guest: m.name || '', card: m.name || '', haskap: 'Haskap'}[m.who] || m.who;
  // Its round mark beside the words (drawn by the CSS): Haskap's logo for Haskap, a guest's
  // first letter.
  if (m.who === 'planner') { d.dataset.mark = ''; d.dataset.logo = ''; }
  else if (m.who === 'guest' || m.who === 'card') d.dataset.mark = (who || '?')[0].toUpperCase();
  // Said on a voice call: marked spoken, with the voice that said it.
  d.append(el('div', 'np-who', who + (m.spoken ? ' · spoken' + (m.voice ? ' · ' + m.voice : '') : '')), md(m.who === 'card' ? ((m.card || {}).summary || '') : (m.text || '')));
  if ((m.files || []).length) { const f = el('div', 'dim', 'Attached: ' + m.files.join(', ')); f.dataset.part = 'np-files'; d.append(f); }
  return d;
}

// The Researcher's answer: its Sources card (page/sources.js), by its name and mark as a guest
// speaks, its card found in the conversation's answers (v.answers) by the message's id.
function npSources(m, v){
  const d = el('div', 'np-msg'); d.dataset.who = 'guest'; d.dataset.part = 'np-sources'; d.dataset.mark = 'R';
  const c = ((v && v.answers) || []).find(x => x.id === m.answer) || {status: 'answered', answer: m.text || ''};
  d.append(el('div', 'np-who', (m.name || 'Researcher') + (m.spoken ? ' · spoken' : '')),
    typeof hostSourcesCard === 'function' ? hostSourcesCard(c) : md(m.text || ''));
  return d;
}

// The open question: its text, each option as a button (the recommended one first and marked,
// with why), and a note sent with the choice.
function npQuestion(cid, q, refresh){
  const sec = el('section', 'np-q'); sec.dataset.part = 'np-question';
  sec.append(el('h3', null, 'Question ' + q.n + ': ' + q.question));
  const note = el('input'); note.type = 'text'; note.placeholder = 'Add a note (optional)'; note.setAttribute('aria-label', 'Note');
  (q.options || []).forEach((o, i) => {
    const b = el('button', i === (q.recommended || 0) ? 'primary np-opt' : 'ghost np-opt'); b.type = 'button'; b.dataset.choice = String(i);
    b.append(el('b', null, o.label + (i === (q.recommended || 0) ? ' (recommended)' : '')));
    if (o.detail) b.append(el('small', null, o.detail));
    b.onclick = async () => { for (const x of sec.querySelectorAll('button')) x.disabled = true;
      const r = await post('/api/agents/c/' + cid + '/answer', {choice: i, note: note.value}).catch(e => reachError(e));
      if (!r.accepted) sec.append(el('p', 'np-problem', r.error || 'Not sent.')); refresh(); };
    sec.append(b);
  });
  if (q.why_recommended) sec.append(el('p', 'dim', 'Why the recommended one: ' + q.why_recommended));
  sec.append(note);
  return sec;
}

// The proposed task and plan: goal, when it is done, kill criteria, numbered assumptions, each
// step's entry with its credit and whether it works here, and the alternatives.
function npTask(v){
  const t = v.task, sec = el('section', 'np-task'); sec.dataset.part = 'np-task';
  sec.append(el('h3', null, 'Proposed task: ' + (t.title || '')), el('p', null, t.goal || ''));
  const list = (title, xs) => { if (!(xs || []).length) return; const ul = el('ul'); for (const x of xs) ul.append(el('li', null, typeof x === 'string' ? x : (x.n ? x.n + '. ' : '') + (x.text || ''))); sec.append(el('b', null, title), ul); };
  list('Done when', t.done_when); list('Stop if', t.kill_criteria); list('Assumptions', t.assumptions);
  if ((v.plan || []).length) {
    const ol = el('ol'); ol.dataset.part = 'np-plan';
    for (const p of v.plan) { const li = el('li'); li.append(el('b', null, p.entry + (p.entry_point ? ' · ' + p.entry_point : '')), ': ' + (p.does || ''));
      const c = p.credit || {}; if (c.repo || c.version) li.append(el('span', 'dim', ' (' + [c.repo, c.version, c.licence_line || c.licence].filter(Boolean).join(', ') + ')'));
      if (p.works_here === false) li.append(el('span', 'np-problem', ' Does not work on this connection here.'));
      // Its planned model declined this entry before (its safety rules): said before it runs.
      if (p.refused_before) li.append(el('span', 'np-problem', ' ' + p.refused_before));
      if ((p.memory || []).length) li.append(el('span', 'dim', ' Given ' + p.memory.length + (p.memory.length === 1 ? ' remembered fact.' : ' remembered facts.')));
      ol.append(li); }
    sec.append(el('b', null, 'Plan'), ol);
  }
  for (const a of v.alternatives || []) sec.append(el('p', 'dim', 'Alternative: ' + a.summary + (a.tradeoff ? ' (' + a.tradeoff + ')' : '')));
  return sec;
}

// Guests: the roster (invite with a chosen connection, or dismiss), Haskap's suggestions,
// and every verdict card (verdict, summary, points, where it ran, whether of another family).
function npGuests(cid, v, conns, refresh){
  const sec = el('section', 'np-guests'); sec.dataset.part = 'np-guests';
  sec.append(el('h3', null, 'Guests'), el('p', 'dim', 'Invite a guest, then mention it with @ and its name (or type /invite Critic). A guest reads the task cold, on another model family where one is connected, and only its verdict reaches Haskap.'));
  for (const s of v.suggestions || []) sec.append(el('p', null, 'Haskap suggests the ' + s.name + ': ' + s.why));
  for (const g of v.roster || []) {
    const row = el('div', 'np-row'); row.dataset.guest = g.id;
    row.append(el('b', null, g.name), el('span', 'dim', g.does));
    if (g.invited) {
      const where = g.guest || {}; row.append(el('span', 'dim', 'on ' + (where.connection || '') + (where.cross_family ? ', another family' : ', Haskap’s family')));
      const d = el('button', 'ghost small', 'Dismiss'); d.type = 'button'; d.dataset.part = 'np-dismiss';
      d.onclick = async () => { d.disabled = true; const r = await post('/api/agents/c/' + cid + '/dismiss', {guest: g.id}).catch(e => reachError(e)); if (r.error) row.append(el('span', 'np-problem', r.error)); refresh(); };
      row.append(d);
    } else {
      const sel = el('select'); sel.setAttribute('aria-label', 'Connection for the ' + g.name);
      const auto = el('option', null, 'Another family if connected'); auto.value = ''; sel.append(auto);
      for (const c of conns || []) { const o = el('option', null, c); o.value = c; sel.append(o); }
      const i = el('button', 'ghost small', 'Invite'); i.type = 'button'; i.dataset.part = 'np-invite';
      i.onclick = async () => { i.disabled = true; const r = await post('/api/agents/c/' + cid + '/invite', {guest: g.id, connection: sel.value}).catch(e => reachError(e)); if (r.error) row.append(el('span', 'np-problem', r.error)); refresh(); };
      row.append(sel, i);
    }
    sec.append(row);
  }
  for (const c of v.cards || []) {
    const d = el('div', 'np-card'); d.dataset.part = 'np-verdict'; d.dataset.verdict = c.verdict;
    d.append(el('b', null, c.name + ': ' + (c.failed ? 'could not answer' : c.verdict)), el('span', null, c.summary || ''));
    if ((c.points || []).length) { const ul = el('ul'); for (const p of c.points) ul.append(el('li', null, p)); d.append(ul); }
    d.append(el('span', 'dim', 'On ' + (c.connection || '') + (c.cross_family ? ' (another model family)' : ' (Haskap’s own family)')));
    if (c.failed && !c.retried && !v.speaking) d.append(npGuestRetry(cid, c, refresh));
    else if (c.retried) d.append(el('span', 'dim', 'Asked again below.'));
    sec.append(d);
  }
  return sec;
}

// A guest's card that says it could not answer (c, a card of v.cards): at a plan's usage limit, when
// the limit resets (in this browser's own time) and what to do, as Haskap's own stop says it;
// Retry (POST /api/agents/c/<id>/retry-guest {card}; nothing is sent while the limit still stands)
// and, for a limit with no reset time, Try again (one attempt allowed, then the retry). Returns the
// element.
function npGuestRetry(cid, c, refresh){
  const box = el('div', 'np-row'); box.dataset.part = 'np-guest-retry';
  const t = c.stop || {};
  if (t.kind === 'plan_limit' && t.reset_at) { const w = el('span', 'dim', 'Resets ' + whenText(new Date(t.reset_at * 1000).toISOString()) + '.'); w.dataset.part = 'np-guest-reset'; box.append(w); }
  if (t.recovery) box.append(el('span', 'dim', t.recovery));
  const said = el('span');
  const retry = el('button', 'ghost small', 'Retry'); retry.type = 'button'; retry.dataset.part = 'np-guest-retry-button';
  retry.onclick = async () => { retry.disabled = true; retry.textContent = 'Starting…';
    const r = await post('/api/agents/c/' + cid + '/retry-guest', {card: c.id}).catch(e => reachError(e));
    if (!r.accepted) { retry.disabled = false; retry.textContent = 'Retry'; said.textContent = r.error || 'Not sent.'; return; }
    setTimeout(refresh, 200); };
  const held = (c.limit_now || {}).limit;
  if (t.kind === 'plan_limit' && held && held.unknown_reset && typeof tryAgain === 'function') {
    const ta = tryAgain(c.limit_now.route, c.limit_now.route_name, held, {id: 'guest-try-again-' + c.id, cls: 'ghost small',
      after: async res => { if (res && res.ok) retry.click(); }});
    if (ta) box.append(ta);
  }
  box.append(retry, said);
  return box;
}

// A turn that did not finish, v.stop (harness.haskap_agents.conversation._stop): what happened, when
// a plan's limit resets (in this browser's own time), what to do, and the one action that fits:
// Retry this saved message (POST /api/agents/c/<id>/retry; nothing is sent while the limit still
// stands), Try again on a limit with no reset time (one attempt allowed, then the retry), Approve
// the larger budget at the request allowance (POST .../approve-more), Reconnect, or Agent profiles.
// Returns the element (#failed-turn).
function npStop(cid, v, refresh){
  const t = v.stop;
  const m = el('div', 'np-stop'); m.id = 'failed-turn'; m.dataset.state = t.kind;
  const box = el('div', 'turn-error'); box.setAttribute('role', 'status'); box.dataset.part = 'turn-failure';
  box.append(el('b', null, t.error));
  if (t.kind === 'plan_limit' && t.reset_at) {
    const when = el('div', 'dim', 'Resets ' + whenText(new Date(t.reset_at * 1000).toISOString()) + '.'); when.id = 'plan-reset';
    box.append(when);
  }
  box.append(el('div', null, t.recovery));
  const row = el('div', 'row turn-error-actions'), said = el('div');
  // Sends one action (retry or approve-more) and follows the turn it starts.
  const act = (btn, what, label) => async () => {
    btn.disabled = true; btn.textContent = 'Starting…';
    const r = await post('/api/agents/c/' + cid + '/' + what, {}).catch(e => reachError(e));
    if (!r.accepted) { btn.disabled = false; btn.textContent = label; said.textContent = ''; said.append(el('p', 'np-problem', r.error || 'Not sent.')); return; }
    setTimeout(refresh, 200);
  };
  if (t.kind === 'plan_auth') {
    const go = el('button', 'primary', 'Reconnect ' + (t.route_name || 'the plan')); go.type = 'button'; go.id = 'manage-key';
    go.onclick = () => open('settings', 'models', t.card || ''); row.append(go);
  }
  if (t.kind === 'plan_limit') {
    const prof = el('button', 'ghost', 'Change its models'); prof.type = 'button'; prof.id = 'open-planner-profile';
    // Its View agent in Agents and workflows, with its model menu open (page/myagents.js).
    prof.onclick = () => awOpenAgent('haskap', {model: true}); row.append(prof);
  }
  let retry;
  if (t.kind === 'planning_requests' || t.kind === 'planning_spend') {
    retry = el('button', 'primary', 'Approve the larger budget'); retry.type = 'button'; retry.dataset.part = 'planning-approve';
    retry.onclick = act(retry, 'approve-more', 'Approve the larger budget');
  } else {
    retry = el('button', null, 'Retry this saved message'); retry.type = 'button'; retry.id = 'retry-turn';
    retry.onclick = act(retry, 'retry', 'Retry this saved message');
  }
  // A limit with no reset time: Try again allows one attempt (nothing is sent by the click), then retries.
  const held = (v.limit_now || {}).limit;
  if (t.kind === 'plan_limit' && held && held.unknown_reset && typeof tryAgain === 'function') {
    const ta = tryAgain(v.limit_now.route, v.limit_now.route_name, held, {id: 'turn-try-again', cls: 'primary',
      after: async res => { if (res && res.ok) retry.click(); }});
    if (ta) row.append(ta);
  }
  row.append(retry, el('span', 'dim', 'Your message is kept and not sent twice.'));
  box.append(row, said);
  m.append(box);
  return m;
}

// Haskap's open questions before a plan (v.surveys' last, neither answered nor rejected), by
// conversation: {n (the survey), i (the question shown), answers}.
const npSurveys = new Map();

// Returns: Whether conversation cid's questions are open now (the chat box's Send and voice are off).
function npSurveyOpen(cid){
  const v = agentViews.get(cid) || {}, s = (v.surveys || []).slice(-1)[0];
  return !!(s && s.answers == null && !s.rejected && !v.speaking);
}

// The panel of Haskap's questions above the chat box (#composer .inner), drawn for view v, or
// removed when none is open: one question at a time with "‹ n of N ›" and × (reject them); its
// numbered answers and, on every question, a typed Other (1 to N+1 choose, ← → move); no skip.
// Each answer moves on; the last posts them all (POST /api/agents/c/<id>/survey), which Haskap
// reads as your message. × posts the rejection (POST .../survey-reject): a system line, then Haskap
// asks what was wrong. While it is open, Send and voice are off.
function npSurvey(cid, v, refresh){
  const inner = document.querySelector('#composer .inner');
  const old = document.getElementById('np-survey');
  const s = (v.surveys || []).slice(-1)[0];
  const voice = document.querySelector('[data-part=composer-voice]');
  // Send and voice are off while it is open: the shared composer (page/composer.js) is busy, so
  // its round button is not voice, and index.html updateComposer (npSurveyOpen) greys out Send.
  const setOff = on => {
    if (voice) for (const b of voice.querySelectorAll('button')) b.disabled = on;
    const box = document.getElementById('box'), h = box && box.haskapComposer;
    if (typeof updateComposer === 'function') updateComposer();
    if (h) { if (on) h.endVoice && h.endVoice(); h.setBusy(on); }
  };
  if (!inner || !s || s.answers != null || s.rejected || v.speaking) {
    if (old) { old.remove(); setOff(false); }
    return;
  }
  let st = npSurveys.get(cid);
  if (!st || st.n !== s.n) { st = {n: s.n, i: 0, answers: []}; npSurveys.set(cid, st); }
  const panel = old || el('div', 'np-survey');
  panel.id = 'np-survey'; panel.dataset.part = 'np-survey'; panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', 'Questions from Haskap');
  if (!old) inner.prepend(panel);
  const qs = s.questions || [];
  const send = async (path, body) => {
    for (const b of panel.querySelectorAll('button,input')) b.disabled = true;
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/' + path, body).catch(e => reachError(e));
    if (!r || !r.accepted) { for (const b of panel.querySelectorAll('button,input')) b.disabled = false;
      panel.append(el('p', 'np-problem', (r && r.error) || 'Not sent.')); return; }
    npSurveys.delete(cid); panel.remove(); setOff(false); setTimeout(refresh, 200);
  };
  const pick = a => {
    st.answers[st.i] = a;
    const next = qs.findIndex((_q, k) => st.answers[k] == null);
    if (next === -1) { send('survey', {answers: st.answers}); return; }
    st.i = next > st.i || st.i >= qs.length - 1 ? next : st.i + 1; draw('next');
  };
  const draw = dir => {
    const q = qs[st.i]; panel.textContent = '';
    const head = el('div', 'np-survey-head'); head.append(el('b', null, q.question));
    const nav = el('span', 'np-survey-nav');
    const prev = el('button', 'ghost small', '‹'); prev.type = 'button'; prev.disabled = st.i === 0;
    prev.setAttribute('aria-label', 'Previous question'); prev.onclick = () => { st.i--; draw('prev'); };
    const nx = el('button', 'ghost small', '›'); nx.type = 'button'; nx.disabled = st.i === qs.length - 1;
    nx.setAttribute('aria-label', 'Next question'); nx.onclick = () => { st.i++; draw('next'); };
    const x = el('button', 'ghost small', '×'); x.type = 'button'; x.dataset.part = 'np-survey-reject';
    x.setAttribute('aria-label', 'Reject these questions'); x.title = 'Reject these questions';
    x.onclick = () => send('survey-reject', {});
    const count = el('span', null, (st.i + 1) + ' of ' + qs.length); count.dataset.part = 'np-survey-count';
    nav.append(prev, count, nx, x); head.append(nav); panel.append(head);
    const body = el('div', 'np-survey-body'); if (dir) body.dataset.dir = dir;
    const given = st.answers[st.i];
    (q.options || []).forEach((o, k) => {
      const b = el('button', 'np-survey-opt'); b.type = 'button'; b.dataset.n = String(k + 1);
      b.setAttribute('aria-pressed', String(!!given && given.choice === k));
      const words = el('span'); words.append(el('span', null, o.label)); if (o.detail) words.append(el('small', null, o.detail));
      b.append(el('span', 'np-survey-num', String(k + 1)), words); b.onclick = () => pick({choice: k}); body.append(b);
    });
    // Every question ends with Other: your own answer, typed.
    const other = el('div', 'np-survey-other'); other.dataset.n = String((q.options || []).length + 1);
    const f = el('input'); f.type = 'text'; f.placeholder = 'Other: type your own answer'; f.setAttribute('aria-label', 'Other: your own answer');
    f.dataset.part = 'np-survey-other';
    if (given && given.other) f.value = given.other;
    f.onkeydown = e => { if (e.key === 'Enter' && f.value.trim()) { e.preventDefault(); pick({other: f.value.trim()}); } };
    other.append(el('span', 'np-survey-num', String((q.options || []).length + 1)), f); body.append(other);
    panel.append(body, el('div', 'np-survey-keys', '1–' + ((q.options || []).length + 1) + ' to choose · ← → to move'));
  };
  // Keys work wherever focus is, but in a text box (the Other answer, the chat box).
  panel.keys = e => {
    if (!document.contains(panel) || ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
    const q = qs[st.i], n = parseInt(e.key, 10);
    if (n >= 1 && n <= (q.options || []).length) { pick({choice: n - 1}); e.preventDefault(); }
    else if (n === (q.options || []).length + 1) { const f = panel.querySelector('[data-part=np-survey-other]'); if (f) f.focus(); e.preventDefault(); }
    else if (e.key === 'ArrowRight' && st.i < qs.length - 1) { st.i++; draw('next'); e.preventDefault(); }
    else if (e.key === 'ArrowLeft' && st.i > 0) { st.i--; draw('prev'); e.preventDefault(); }
  };
  panel.tabIndex = -1;
  npSurveyKeys = panel.keys;
  draw();
  setOff(true);
}
// The open panel's keys (npSurvey), on the whole page.
let npSurveyKeys = null;
document.addEventListener('keydown', e => { if (npSurveyKeys) npSurveyKeys(e); });

// #planner/<id>: one conversation, drawn from GET /api/agents/c/<id>, read again while a turn runs.
async function renderAgentConversation(cid){
  const mine = renderSeq;
  $('#title').textContent = 'Haskap';
  const page = el('div', 'np-page'); page.dataset.part = 'agent-conversation'; page.dataset.id = cid;
  $('#thread').append(page);
  const conns = (await api('/api/agents').catch(() => ({}))).connections || [];
  // The conversation's chat box is the composer (index.html).
  const b = {box: el('div'), bar: el('div'), input: $('#input'), spoken: () => false, clear: () => {}};
  let last = '', following = false;
  // Reads the conversation and draws it when it changed; reads again while a turn runs.
  const refresh = async () => {
    if (mine !== renderSeq) return;
    const v = await api('/api/agents/c/' + cid).catch(e => reachError(e));
    if (mine !== renderSeq) return;
    const key = JSON.stringify(v);
    if (key !== last) { last = key; draw(v); }
    agentViews.set(cid, v); if (typeof updateComposer === 'function') updateComposer();
    if (v.speaking && !following) { following = true; setTimeout(() => { following = false; refresh(); }, NP_POLL_MS); }
    // The Researcher's research in depth runs for minutes: read again now and then until its
    // report is in (the server takes it from its run when it ends).
    else if (!following && (v.answers || []).some(a => a.status === 'researching')) {
      following = true; setTimeout(() => { following = false; refresh(); }, NP_POLL_MS * 5); }
  };
  npRefresh = () => { if (mine === renderSeq) setTimeout(refresh, 200); };
  const body = el('div', 'np-page');
  page.append(body);
  const send = el('button', 'primary', 'Send'); send.type = 'button'; send.id = 'np-send';
  // Stop, while a turn runs: the runtime is interrupted and the message kept to retry.
  const stop = el('button', 'ghost', 'Stop'); stop.type = 'button'; stop.id = 'np-stop'; stop.hidden = true;
  stop.onclick = async () => { stop.disabled = true; stop.textContent = 'Stopping…';
    const r = await post('/api/agents/c/' + cid + '/stop', {}).catch(e => reachError(e));
    if (!r.stopping) { stop.disabled = false; stop.textContent = 'Stop'; }
    setTimeout(refresh, 200); };
  b.bar.append(send, stop);
  send.onclick = async () => {
    const text = b.input.value.trim(); if (!text) return;
    send.disabled = true;
    const r = await post('/api/agents/c/' + cid + '/say', {text, spoken: b.spoken()}).catch(e => reachError(e));
    send.disabled = false;
    if (r.accepted) { b.clear(); setTimeout(refresh, 200); } else body.append(el('p', 'np-problem', r.error || 'Not sent.'));
  };
  // Draws view v into body.
  const draw = v => {
    body.textContent = '';
    if (v.error && !v.messages) { body.append(el('div', 'problem', v.error)); return; }
    // (No lines about which client it runs on or which project: the sidebar says the project.)
    if (v.spending) body.append(el('p', 'dim', 'Billed to the connection’s key: ' + money(v.spending.usd) + ' of its ' + money(v.spending.limit) + ' spending limit used.'));
    // What it started from: a workflow of yours, or a conversation with the earlier planner.
    if (v.starting_workflow) { const w = el('p', 'dim', 'Starts from your workflow ' + (v.starting_workflow.name || v.starting_workflow.id) + '.'); w.dataset.part = 'np-starting-workflow'; body.append(w); }
    if (v.continues && v.continues.session) { const p = el('p', 'dim'); p.dataset.part = 'np-continues';
      const a = el('a', null, v.continues.title || 'the earlier conversation'); a.href = '#session/' + v.continues.session;
      a.onclick = e => { e.preventDefault(); open('session', v.continues.session); };
      p.append('Continues ', a, ', which Haskap read.'); body.append(p); }
    const msgs = el('div', 'np-msgs'); msgs.dataset.part = 'np-messages';
    const all = v.messages || [];
    all.forEach((m, i) => {
      // A turn that did not finish is said once: by its card below, with its retry, not also as
      // Haskap's last message.
      if (v.stop && !v.speaking && m.who === 'haskap' && m.stop && i === all.length - 1) return;
      if (m.who === 'card') {
        // A guest's verdict reaches Haskap; in the chat its reply says it. Only a guest that could
        // not answer (or gave no reply) is shown here, with its retry.
        const c = (v.cards || []).find(x => x.id === (m.card || {}).id) || m.card || {};
        const replied = i > 0 && all[i - 1].who === 'guest' && all[i - 1].guest === m.guest;
        if (replied && !c.failed) return;
        const d = npMessage(m); d.dataset.part = c.failed ? 'np-guest-failed' : 'np-guest-said';
        if (c.failed && !c.retried && !v.speaking) d.append(npGuestRetry(cid, c, refresh));
        msgs.append(d); return;
      }
      if (m.who === 'sources') { msgs.append(npSources(m, v)); return; }
      msgs.append(npMessage(m));
    });
    body.append(msgs);
    if (v.speaking) { const w = uiWorkingLine('p', 'Working…'); w.dataset.part = 'np-working'; body.append(w); }
    // A turn that did not finish (a plan's limit, the request allowance, your Stop, a failure):
    // said plainly where the reply would have been, with what to do and a retry of the saved message.
    if (v.stop && !v.speaking) body.append(npStop(cid, v, refresh));
    else if (v.error && !v.speaking) body.append(el('p', 'np-problem', 'The last turn failed: ' + v.error));
    const q = (v.questions || []).slice(-1)[0];
    if (q && q.answer == null && !v.speaking) body.append(npQuestion(cid, q, refresh));
    // Haskap's questions before a plan: a panel above the chat box (npSurvey).
    npSurvey(cid, v, refresh);
    // Haskap's task and plan: the Proposed plan card (page/plan.js) with the workflow that runs
    // it, to start on the host.
    if (v.task && typeof hostPlanCard === 'function') {
      body.append(hostPlanCard(v, {
        say: async text => { const r = await post('/api/agents/c/' + cid + '/say', {text}).catch(e => reachError(e));
          if (!r.accepted) body.append(el('p', 'np-problem', r.error || 'Not sent.')); setTimeout(refresh, 200); }}));
    } else if (v.task) body.append(npTask(v));
    if (v.agent && v.agent.fields) body.append(npAgent(cid, v, refresh));
    // (Project memory and guests are asked in Haskap's questions and by @mention, not here.)
    send.disabled = !!v.speaking;
    stop.hidden = !v.speaking; stop.disabled = false; stop.textContent = 'Stop';
  };
  await refresh();
}
