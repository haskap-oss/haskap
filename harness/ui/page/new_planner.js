// harness/ui/page/new_planner.js
// Purpose: Conversations with Haskap and their group chat (harness.haskap_agents), the
//   conversation box's plan flow: #planner lists the conversations and starts one; #planner/<id>
//   is one conversation: its messages, with system lines for who joins and leaves, Haskap's
//   invitations and a rejected survey; every question for you in one panel above the chat box
//   (npAskPanel: Haskap's before a plan, and those its run's entries and agents ask, each page
//   tagged with who asks and the step; numbered answers and a typed Other on every question,
//   ‹ n of N ›, × to reject Haskap's, no skipping; Send and voice off while it is open; Haskap's
//   answers posted together as your message, an entry's at once to it), the run of its plan,
//   which lives here (page/conversation_run.js: its strip, panels, quiet notes, what Haskap
//   showed and proposed), the Proposed plan card (page/plan.js hostPlanCard: one document of the goal, the
//   steps, the workflow and its graph, one line of how it runs from your answers, the modifiers
//   for this run and Start run), agents brought in by @mention or Haskap and their replies (they
//   stay: the "In this chat" strip at the top has a chip for Haskap and each agent with its model
//   and ×, and who's on what from their claimed topics, npHere; an agent's words say the topic it
//   takes or that it joined in; quiet lines say when one stopped to let you speak or left; one not
//   used in a while is asked about in a quiet line in the conversation, with Remove and Keep,
//   npIdleLines), a chat box that takes voice (with Stop
//   while a turn runs), a turn that did not finish said plainly with its retry (a plan's usage
//   limit and when it resets, the conversation's model requests or spending limit, your Stop), a
//   guest that could not answer with its own retry (at a plan's limit: when it resets, in your
//   time), what the conversation started from (attached files, a workflow of yours, an
//   earlier conversation it continues), and an agent Haskap proposed, with Save agent (New agent
//   on Agent profiles opens a new conversation for that: npStartAgent; New workflow:
//   npStartWorkflow; both open with Haskap's own first message, npOpeningInto, and may come with a
//   skill pack chosen in the Catalog; Ask Haskap to use it: npAskToUse); and Haskap's own
//   workspace, with its Workspace button and panel, its work there said as quiet lines among
//   the messages (page/workspace_panel.js wsDraw, wsNote).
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
.np-ink-pic{display:block;max-width:100%;max-height:260px;border-radius:min(10px,var(--r-cap));border:1px solid var(--line-soft)}
.np-deck-md{white-space:pre-wrap;font-size:12.5px;max-height:220px;overflow:auto;background:var(--code);color:var(--code-ink);border-radius:min(8px,var(--r-cap));padding:8px}
.np-shared-card{background:var(--panel);border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:8px 10px;font-size:13px;color:var(--dim)}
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
.np-msgs > .np-msg[data-who=person]{justify-self:end;background:var(--bubble-me);border-color:transparent;border-radius:min(16px,var(--r-cap)) min(16px,var(--r-cap)) min(4px,var(--r-cap)) min(16px,var(--r-cap))}
.np-msgs > .np-msg[data-who=person] > .np-who{display:none}
.np-msgs > .np-msg[data-who=planner],.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{position:relative;margin-left:40px;max-width:min(680px,calc(88% - 40px));background:var(--raised);border:1px solid var(--line);border-radius:min(4px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap))}
.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{border-left:3px solid var(--st-warning)}
.np-msgs > .np-msg[data-mark]::before{content:attr(data-mark);position:absolute;left:-40px;top:0;width:30px;height:30px;box-sizing:border-box;border-radius:min(50%,var(--r-cap));display:grid;place-items:center;font-size:11.5px;font-weight:700;background:var(--accent-fill);color:var(--on-accent)}
.np-msgs > .np-msg[data-logo]::before{background:var(--raised) url("/assets/haskap.png") center/18px auto no-repeat;box-shadow:inset 0 0 0 1px var(--line)}
.np-msgs > .np-msg[data-who=guest]::before,.np-msgs > .np-msg[data-who=card]::before{background:var(--panel);color:var(--st-warning);border:1.5px solid var(--st-warning)}
.np-notice{display:flex;align-items:center;gap:12px;margin:2px 0;color:var(--link);font-size:13px;font-weight:600;text-align:center}
.np-notice::before,.np-notice::after{content:'';flex:1;height:1px;background:var(--accent-ring)}
.np-notice > span{padding:3px 12px;border:1px solid var(--accent-ring);border-radius:min(999px,var(--r-cap));background:var(--accent-soft)}
/* Who's here (the mockup's "In this chat" strip): at the top of a conversation with agents in it,
   kept in view as the chat scrolls; chips for Haskap and each agent with its model and ×, and who
   is on what. It wraps at phone width. */
.np-here{position:sticky;top:0;z-index:3;display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:8px 12px;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-sm,none)}
.np-here-chips{display:flex;flex-wrap:wrap;align-items:center;gap:6px;min-width:0}
.np-here-label{font-size:12px;color:var(--dim);margin-right:2px}
.np-chip{display:inline-flex;align-items:center;gap:6px;min-height:28px;padding:2px 4px 2px 9px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));background:var(--panel);font-size:13px;color:var(--ink);max-width:100%;min-width:0}
.np-chip[data-agent=haskap]{padding-right:10px}
.np-chip > span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.np-chip-logo{width:16px;height:16px;flex:none;background:url("/assets/haskap.png") center/contain no-repeat}
.np-chip-mark{display:inline-grid;place-items:center;width:18px;height:18px;flex:none;border-radius:min(50%,var(--r-cap));font-size:11px;font-weight:700;background:var(--panel);color:var(--st-warning);border:1.5px solid var(--st-warning)}
.np-chip-model{color:var(--dim);font-size:12px}
.np-chip-x{display:inline-grid;place-items:center;min-width:24px;min-height:24px;width:24px;height:24px;padding:0;border:0;border-radius:min(50%,var(--r-cap));background:transparent;color:var(--dim);font-size:15px;line-height:1;cursor:pointer}
.np-chip-x:hover,.np-chip-x:focus-visible{background:var(--accent-soft);color:var(--ink)}
.np-on-what{margin-left:auto;font-size:12.5px;color:var(--dim);min-width:0;overflow-wrap:anywhere}
/* At phone width it scrolls with the chat: kept in view it would take a quarter of the screen. */
@media (max-width:640px){.np-on-what{margin-left:0;flex-basis:100%}.np-here{position:static}}
/* The quiet line about an agent not used in a while: its words, then Remove and Keep. Not a
   message: nothing in it is told to Haskap or the agents. */
.np-idle-line{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;margin:4px 0;padding:8px 12px;border:1px dashed var(--line);
  border-radius:min(10px,var(--r-cap));color:var(--dim);font-size:13px;line-height:1.4}
.np-idle-text{flex:1 1 260px;min-width:0;overflow-wrap:anywhere}
.np-idle-actions{display:flex;gap:8px;flex:none}
/* Haskap's questions, above the box: the question in the display face, numbered rows with a line
   between them, Other as a row of its own. */
.np-survey{border:1px solid var(--line);border-radius:min(14px,var(--r-cap));background:var(--raised);box-shadow:var(--shadow-md);padding:10px;margin-bottom:8px;display:grid;gap:2px}
.np-survey-head{display:flex;align-items:center;gap:10px;justify-content:space-between;padding:2px 4px 8px}
.np-survey-head b{flex:1;font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:18px;color:var(--ink)}
.np-survey-nav{display:inline-flex;align-items:center;gap:6px;flex:none;color:var(--dim);font-size:12.5px;white-space:nowrap}
.np-survey-nav button{min-height:24px;width:24px;min-width:24px;padding:0;border:0;background:transparent;color:var(--dim);font-size:16px;border-radius:min(6px,var(--r-cap))}
.np-survey-nav button:not(:disabled):hover{background:var(--accent-soft);color:var(--link)}
.np-survey-nav button:disabled{opacity:.35}
.np-survey-body{display:grid;gap:2px}
.np-survey-opt{display:flex;justify-content:flex-start;width:100%;gap:12px;align-items:center;text-align:left;min-height:42px;padding:4px 6px;border:0;border-top:1px solid var(--line-soft);border-radius:0;background:transparent;color:var(--ink);font:inherit;font-size:14px;font-weight:400;cursor:pointer}
.np-survey-opt:hover,.np-survey-opt[aria-pressed=true]{background:var(--accent-soft)}
.np-survey-opt small{display:block;color:var(--dim);font-size:12.5px}
.np-survey-num{display:inline-grid;place-items:center;flex:none;width:22px;height:22px;border-radius:min(6px,var(--r-cap));background:var(--panel);color:var(--link);font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}
.np-survey-other{display:flex;gap:12px;align-items:center;min-height:42px;padding:0 6px;border-top:1px solid var(--line-soft);cursor:text}
.np-survey-other:hover,.np-survey-other:focus-within{background:var(--accent-soft)}
.np-survey .np-survey-other input{flex:1;min-width:0;border:0;border-radius:0;background:transparent;height:40px;padding:0;font-size:14px;color:var(--ink);box-shadow:none;outline:none}
.np-survey-keys{color:var(--faint);font-size:11.5px;padding:6px 4px 0;text-align:center}
/* Who asks, and for which step: a tag at the top of each page of the panel. */
.np-ask-who{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;padding:2px 4px 4px;font-size:12.5px;color:var(--dim)}
.np-ask-tag{padding:2px 8px;border-radius:min(999px,var(--r-cap));background:var(--accent-soft);color:var(--link);font-weight:600}
@media (max-width:640px){.np-agent dl{grid-template-columns:1fr}}
/* Haskap's opening of New agent and New workflow: its first message in an ordinary conversation
   (no heading, logo or suggestion cards), at the top of the page as a conversation's first
   message is. */
.main:has([data-part=welcome][data-opening]) .chat{align-items:flex-start}
.main:has([data-part=welcome][data-opening]) .thread{max-width:930px}
.empty[data-opening]{padding-top:12px}
.np-msgs.np-opening{margin:0}
.np-opening .np-opening-text{color:var(--ink)}
`;
(() => { const s = document.createElement('style'); s.id = 'newplan-css'; s.textContent = NEWPLAN_CSS; document.head.append(s); })();

// How often a running turn is followed, in milliseconds; and a conversation with agents in it
// while nothing runs.
const NP_POLL_MS = 2000;
const NP_IDLE_POLL_MS = 30000;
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
// logo, "Haskap" above it), never as the person's. Its words, examples included, come whole from
// GET /api/agents/opening, which the server assembles from the catalog and the repository's file
// names with no model call (scripted: drawn at once, no typing dots). The person's reply is the
// conversation's next message; from there it is a normal conversation. Returns: whether it drew one.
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
    // The whole message, examples included, drawn as any message of Haskap's (Markdown).
    const text = md(o.text || ''); text.classList.add('np-opening-text'); text.dataset.part = 'np-opening-text';
    said.append(text);
  }).catch(e => { if (said.isConnected && e.message !== 'locked') said.append(el('p', 'np-problem', 'Haskap could not open this: ' + e.message)); });
  return true;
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
  $('#title').textContent = '';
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
  // Haskap's work in its own workspace: a quiet line (page/workspace_panel.js).
  if (m.who === 'system' && m.workspace && typeof wsNote === 'function') return wsNote(m);
  if (m.who === 'system') { const n = el('div', 'np-notice'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    n.append(el('span', null, m.text || '')); return n; }
  const d = el('div', 'np-msg'); d.dataset.who = m.who;
  // A guest speaks by its name, as anyone in the conversation does: no tag, no verdict badge.
  const who = {person: 'You', planner: 'Haskap', guest: m.name || '', card: m.name || '', haskap: 'Haskap'}[m.who] || m.who;
  // Its round mark beside the words (drawn by the CSS): Haskap's logo for Haskap, a guest's
  // first letter.
  if (m.who === 'planner') { d.dataset.mark = ''; d.dataset.logo = ''; }
  else if (m.who === 'guest' || m.who === 'card') d.dataset.mark = (who || '?')[0].toUpperCase();
  // An agent of the group chat says what it does: the topic it takes (the first time it says it),
  // or that it joined in by itself because something landed in its area.
  const doing = m.who !== 'guest' ? '' : m.joined_in ? ' · joined in (it saw something in its area)'
    : m.takes && m.topic ? ' · takes “' + m.topic + '”' : '';
  // Said on a voice call: marked spoken, with the voice that said it.
  d.append(el('div', 'np-who', who + doing + (m.spoken ? ' · spoken' + (m.voice ? ' · ' + m.voice : '') : '')), md(m.who === 'card' ? ((m.card || {}).summary || '') : (m.text || '')));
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
  sec.append(el('h3', null, 'Guests'), el('p', 'dim', 'Invite a guest, then mention it with @ and its name (or type /invite Critic). A guest reads the task fresh, on the first model of its own list that’s available (with its Spread models pill on, one of a family no other agent here uses), and only its verdict reaches Haskap.'));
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

// The question panel's place in each list of pages, by its key (a conversation's id, or a run's
// page): {i (the page shown), answers (Haskap's answers so far, by page key), done (pages of a
// run answered here, by key), sig (the pages it was drawn for)}.
const npAsks = new Map();
// Each conversation's refresh (renderAgentConversation), for the panel drawn from a run's read.
const npAskRefresh = new Map();

// Haskap's open questions before a plan (v.surveys' last, neither answered nor rejected) as
// question-panel pages: tagged "Haskap asks"; answered together (the last answer posts them all,
// POST /api/agents/c/<id>/survey, which Haskap reads as your message); × rejects them (POST
// .../survey-reject: a system line, then Haskap asks what was wrong).
function npSurveyPages(cid, v){
  const s = (v.surveys || []).slice(-1)[0];
  if (!s || s.answers != null || s.rejected || v.speaking) return [];
  return (s.questions || []).map((q, k) => ({key: 'survey:' + s.n + ':' + k, group: 'survey:' + s.n, tag: 'Haskap asks', sub: '',
    question: q.question, options: q.options || [], other: true, reject: true, k}));
}

// Returns: Whether conversation cid's question panel is open now (the chat box's Send and voice
// are off): Haskap's questions, or a question its run's entry or agent asked.
function npSurveyOpen(cid){
  const v = agentViews.get(cid) || {};
  return npSurveyPages(cid, v).length > 0 || (typeof crAskPages === 'function' && crAskPages(cid).length > 0);
}

// Draws conversation cid's question panel above its chat box from its last view and its run.
function npAskDraw(cid){
  if (typeof view === 'undefined' || view.kind !== 'planner' || view.id !== cid) return;
  const v = agentViews.get(cid) || {};
  const pages = [...npSurveyPages(cid, v), ...(typeof crAskPages === 'function' ? crAskPages(cid) : [])];
  const refresh = npAskRefresh.get(cid) || (() => {});
  const survey = pages.filter(p => p.group);
  npAskPanel(document.querySelector('#composer .inner'), pages, {key: cid,
    // Haskap's questions are answered together: the last one posts them all.
    send: async (path, body) => {
      const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/' + path, body).catch(e => reachError(e));
      if (!r || !r.accepted) return {ok: false, error: (r && r.error) || 'Not sent.'};
      setTimeout(refresh, 200); return {ok: true};
    }, survey});
}

// Kept for callers of the earlier name: draws conversation cid's question panel (view v).
function npSurvey(cid, v, refresh){ agentViews.set(cid, v); npAskRefresh.set(cid, refresh); npAskDraw(cid); }

// The question panel above a chat box (holder: #composer .inner, or a run page's own dock): every
// question for you in one place, each page tagged with who asks ("Haskap asks", "gitleaks asks")
// and the step it is for; several at once are pages of one panel ("‹ 1 of 2 ›"), answered in
// any order, each answer going back to whoever asked (a run's question at once, POST
// .../answer; Haskap's together, once each of them has its answer). Numbered answers and, on
// every page, a typed Other (1 to N+1 choose, ← → move between pages); × rejects Haskap's
// questions; no skipping. While it is open, the chat box's Send and voice are off. Removed when
// no page is left. opts: {key (where its place is kept), send(path, body) (Haskap's answers or
// rejection), survey (Haskap's pages)}.
function npAskPanel(holder, pages, opts){
  const old = document.getElementById('np-survey');
  const voice = document.querySelector('[data-part=composer-voice]');
  const setOff = on => {
    if (voice) for (const b of voice.querySelectorAll('button')) b.disabled = on;
    const box = document.getElementById('box'), h = box && box.haskapComposer;
    if (typeof updateComposer === 'function') updateComposer();
    if (h) { if (on) h.endVoice && h.endVoice(); h.setBusy(on); }
  };
  let st = npAsks.get(opts.key);
  if (!st) { st = {i: 0, answers: {}, done: {}, sig: ''}; npAsks.set(opts.key, st); }
  // (A page answered here stays answered until the read that no longer has it.)
  const qs = pages.filter(p => !st.done[p.key]);
  for (const k of Object.keys(st.done)) if (!pages.some(p => p.key === k)) delete st.done[k];
  if (!holder || !qs.length) {
    if (old) { old.remove(); npSurveyKeys = null; setOff(false); }
    return;
  }
  const sig = qs.map(p => p.key).join('|');
  if (old && st.sig === sig && old.parentElement === holder) return;
  // Where it was: the same page when it is still there.
  const was = st.want || (st.sig ? st.sig.split('|')[st.i] : '');
  delete st.want;
  st.sig = sig; st.i = Math.max(0, qs.findIndex(p => p.key === was));
  const panel = old || el('div', 'np-survey');
  panel.id = 'np-survey'; panel.dataset.part = 'np-survey'; panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', 'Questions for you');
  if (panel.parentElement !== holder) holder.prepend(panel);
  const survey = qs.filter(p => p.group);
  const lock = on => { for (const b of panel.querySelectorAll('button,input')) b.disabled = on; };
  const problem = why => { const p = panel.querySelector('.np-problem') || el('p', 'np-problem'); p.textContent = why; panel.append(p); };
  // Haskap's answers in its questions' order, once each has one; else null.
  const together = () => survey.every(p => st.answers[p.key]) ? survey.map(p => st.answers[p.key]) : null;
  const next = () => qs.findIndex(p => p.group ? !st.answers[p.key] : !st.done[p.key]);
  const pick = async a => {
    const q = qs[st.i];
    if (q.group) {
      st.answers[q.key] = a;
      const all = together();
      if (all) {
        lock(true);
        const r = await opts.send('survey', {answers: all});
        if (!r.ok) { lock(false); problem(r.error); return; }
        for (const p of survey) delete st.answers[p.key];
        npAsks.delete(opts.key); panel.remove(); npSurveyKeys = null; setOff(false); return;
      }
    } else {
      lock(true);
      const r = await q.answer(a);
      if (!r.ok) { lock(false); problem(r.error); return; }
      st.done[q.key] = true;
      const left = qs.filter(p => !st.done[p.key]);
      if (!left.length) { panel.remove(); npSurveyKeys = null; setOff(false); return; }
      // The pages left, counted again ("1 of 1"), on the next one still to answer.
      st.want = (left.find(p => p.group ? !st.answers[p.key] : true) || left[0]).key;
      st.sig = '';
      npAskPanel(holder, left, opts);
      return;
    }
    const n = next();
    st.i = n === -1 ? Math.min(st.i + 1, qs.length - 1) : n;
    draw('next');
  };
  const draw = dir => {
    let q = qs[st.i];
    if (!q.group && st.done[q.key]) { const n = next(); if (n >= 0) { st.i = n; q = qs[n]; } }
    panel.textContent = '';
    const tag = el('div', 'np-ask-who'); tag.dataset.part = 'np-ask-who';
    const pill = el('span', 'np-ask-tag', q.tag || 'Haskap asks'); pill.dataset.part = 'np-ask-tag';
    tag.append(pill); if (q.sub) tag.append(el('span', null, q.sub));
    const head = el('div', 'np-survey-head'); head.append(el('b', null, q.question));
    const nav = el('span', 'np-survey-nav');
    const prev = el('button', 'ghost small', '‹'); prev.type = 'button'; prev.disabled = st.i === 0;
    prev.setAttribute('aria-label', 'Previous question'); prev.onclick = () => { st.i--; draw('prev'); };
    const nx = el('button', 'ghost small', '›'); nx.type = 'button'; nx.disabled = st.i === qs.length - 1;
    nx.setAttribute('aria-label', 'Next question'); nx.onclick = () => { st.i++; draw('next'); };
    const count = el('span', null, (st.i + 1) + ' of ' + qs.length); count.dataset.part = 'np-survey-count';
    nav.append(prev, count, nx);
    if (q.reject) {
      const x = el('button', 'ghost small', '×'); x.type = 'button'; x.dataset.part = 'np-survey-reject';
      x.setAttribute('aria-label', 'Reject Haskap’s questions'); x.title = 'Reject Haskap’s questions';
      x.onclick = async () => { lock(true); const r = await opts.send('survey-reject', {});
        if (!r.ok) { lock(false); problem(r.error); return; }
        for (const p of survey) delete st.answers[p.key];
        panel.remove(); npSurveyKeys = null; setOff(false); };
      nav.append(x);
    }
    head.append(nav); panel.append(tag, head);
    const body = el('div', 'np-survey-body'); if (dir) body.dataset.dir = dir;
    const given = q.group ? st.answers[q.key] : null;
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
    const n = (q.options || []).length + 1;
    const after = qs[st.i + 1];
    const keys = el('div', 'np-survey-keys', (after ? 'Next: ' + after.tag + ': “' + after.question + '” · ' : '')
      + '1–' + n + ' to choose · ← → to move' + (q.wait ? ' · ' + q.wait : ''));
    panel.append(body, keys);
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
// The open panel's keys (npAskPanel), on the whole page.
let npSurveyKeys = null;
document.addEventListener('keydown', e => { if (npSurveyKeys) npSurveyKeys(e); });

// Who's here (v.here, harness.haskap_agents.groupchat.here): the strip at the top of a conversation
// with agents in it: "In this chat", a chip for Haskap and one for each agent with its model and ×
// (POST /api/agents/c/<id>/dismiss: it leaves, said as a quiet line "Critic left · you removed
// it"), and the "who's on what" line from the topics the agents claimed. Returns the element, or
// null when no agent is here.
function npHere(cid, v, refresh){
  const h = v.here || {}, agents = h.agents || [];
  if (!agents.length) return null;
  const bar = el('div', 'np-here'); bar.dataset.part = 'np-here';
  bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', 'In this chat');
  const chips = el('div', 'np-here-chips');
  chips.append(el('span', 'np-here-label', 'In this chat'));
  const hk = el('span', 'np-chip'); hk.dataset.agent = 'haskap'; hk.dataset.part = 'np-chip';
  const logo = el('span', 'np-chip-logo'); logo.setAttribute('aria-hidden', 'true');
  hk.append(logo, el('span', null, 'Haskap'));
  if ((h.haskap || {}).model) hk.append(el('span', 'np-chip-model', '· ' + h.haskap.model));
  chips.append(hk);
  for (const a of agents) {
    const c = el('span', 'np-chip'); c.dataset.agent = a.id; c.dataset.part = 'np-chip';
    const mark = el('b', 'np-chip-mark', (a.name || '?')[0].toUpperCase()); mark.setAttribute('aria-hidden', 'true');
    c.append(mark, el('span', null, a.name));
    if (a.model) c.append(el('span', 'np-chip-model', '· ' + a.model));
    const x = el('button', 'np-chip-x', '×'); x.type = 'button'; x.dataset.part = 'np-chip-remove';
    x.setAttribute('aria-label', 'Remove ' + a.name + ' from this chat'); x.title = 'Remove ' + a.name + ' from this chat';
    x.onclick = async () => {
      x.disabled = true;
      const r = await post('/api/agents/c/' + cid + '/dismiss', {guest: a.id}).catch(e => reachError(e));
      if (!r || r.error) { x.disabled = false; if (typeof announce === 'function') announce('Not removed: ' + ((r && r.error) || 'something went wrong')); }
      refresh();
    };
    c.append(x); chips.append(c);
  }
  bar.append(chips);
  if (h.on_what) { const w = el('span', 'np-on-what', h.on_what); w.dataset.part = 'np-on-what'; bar.append(w); }
  return bar;
}

// The idle agents already noted shown on this page (conversation:agent), and those the person
// answered here (their line goes at once, before the conversation is read again).
const npIdleAsked = new Set(), npIdleAnswered = new Set();
// The quiet lines in the conversation for each agent of view v not used in a while (v.here.idle:
// twenty minutes with nothing in its area and no @ to it): "You haven't used Critic in a while.
// Keeping it up to date uses your plan's usage. Remove it?" with Remove and Keep. Not a message and
// not a card: nothing in it is told to Haskap or the agents. Until it is answered or the agent is
// active again (the server notes it shown: POST /api/agents/c/<id>/idle {op: shown}); Remove makes
// it leave as × on its chip does; Keep keeps it. Nothing is removed without the person.
// Returns: a box with the lines, or null when there is none.
function npIdleLines(cid, v, refresh){
  const all = (v.here || {}).idle || [];
  // One no longer idle can be asked about again when it is idle again.
  for (const k of [...npIdleAnswered]) if (k.startsWith(cid + ':') && !all.some(a => cid + ':' + a.id === k)) npIdleAnswered.delete(k);
  const idle = all.filter(a => !npIdleAnswered.has(cid + ':' + a.id));
  if (!idle.length) return null;
  const box = el('div', 'np-idle-lines'); box.dataset.part = 'np-idle-lines';
  for (const a of idle) {
    const k = cid + ':' + a.id;
    const say = op => post('/api/agents/c/' + cid + '/idle', {guest: a.id, op}).catch(() => ({}));
    if (!npIdleAsked.has(k)) { npIdleAsked.add(k); say('shown'); }
    const line = el('div', 'np-idle-line'); line.setAttribute('role', 'status'); line.dataset.part = 'np-idle-line'; line.dataset.agent = a.id;
    const words = 'You haven’t used ' + a.name + ' in a while. Keeping it up to date uses your plan’s usage. Remove it?';
    line.append(el('span', 'np-idle-text', words));
    const row = el('div', 'np-idle-actions');
    const rm = el('button', 'small', 'Remove'); rm.type = 'button'; rm.dataset.part = 'np-idle-remove';
    const keep = el('button', 'ghost small', 'Keep'); keep.type = 'button'; keep.dataset.part = 'np-idle-keep';
    rm.onclick = async () => { npIdleAnswered.add(k); line.remove(); await say('remove'); refresh(); };
    keep.onclick = async () => { npIdleAnswered.add(k); line.remove(); await say('keep'); refresh(); };
    row.append(rm, keep); line.append(row); box.append(line);
  }
  return box;
}
// While an agent of the group chat speaks, the chat box sends again as soon as something is typed:
// the person goes first (index.html updateComposer).
document.addEventListener('input', e => {
  if (!e.target || e.target.id !== 'input' || typeof plannerHere !== 'function' || !plannerHere()) return;
  const v = agentViews.get(view.id) || {};
  if (v.speaking && v.floor && v.floor.busy && typeof updateComposer === 'function') updateComposer();
});

// #planner/<id>: one conversation, drawn from GET /api/agents/c/<id>, read again while a turn runs.
async function renderAgentConversation(cid){
  const mine = renderSeq;
  $('#title').textContent = '';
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
    // Agents in the chat: read again now and then, for an agent joining in on a step that
    // finished and for one not used in a while (its quiet line, npIdleLines).
    else if (!following && ((v.here || {}).agents || []).length) {
      following = true; setTimeout(() => { following = false; refresh(); }, NP_IDLE_POLL_MS); }
    // An answer drawn here has been seen: no card says it a moment later (page/notifications.js).
    if (!v.speaking && typeof notifSeen === 'function') notifSeen(cid);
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
    // Who's here: the chips strip and who's on what, at the top (npHere).
    const here = npHere(cid, v, refresh); if (here) body.append(here);
    const msgs = el('div', 'np-msgs'); msgs.dataset.part = 'np-messages';
    const all = v.messages || [];
    const took = new Map();   // the topic each agent was last shown taking
    all.forEach((m, i) => {
      if (m.who === 'guest' && m.topic && took.get(m.guest) !== m.topic) { took.set(m.guest, m.topic); m = {...m, takes: true}; }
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
        d.dataset.at = String(m.at || 0); msgs.append(d); return;
      }
      const d = m.who === 'sources' ? npSources(m, v) : npMessage(m);
      // What Haskap showed of its run (a deliverable in its viewer) and proposed (a change to the
      // running plan, as a card), beneath its reply (page/conversation_run.js).
      if (m.who === 'planner' && typeof crShown === 'function') d.append(...crShown(cid, m), ...crProposals(cid, m));
      // (Each message's time, so the run's quiet notes go between them.)
      d.dataset.at = String(m.at || 0);
      msgs.append(d);
    });
    body.append(msgs);
    // An agent not used in a while: a quiet line here, with Remove and Keep (npIdleLines).
    const idle = npIdleLines(cid, v, refresh); if (idle) body.append(idle);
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
      const card = hostPlanCard(v, {
        say: async text => { const r = await post('/api/agents/c/' + cid + '/say', {text}).catch(e => reachError(e));
          if (!r.accepted) body.append(el('p', 'np-problem', r.error || 'Not sent.')); setTimeout(refresh, 200); }});
      // Once this version of the plan was started, its card stays where it was started, above
      // the run's divider; the conversation (and the run) go on below it.
      const started = (v.runs || []).filter(r => r && r.run_id && r.task_version === (v.task || {}).version);
      if (started.length) {
        card.dataset.at = String(Number(started[0].at || 0) - 0.01);
        const after = [...msgs.children].find(k => Number(k.dataset.at) > Number(card.dataset.at));
        if (after) msgs.insertBefore(card, after); else msgs.append(card);
      } else body.append(card);
    } else if (v.task) body.append(npTask(v));
    if (v.agent && v.agent.fields) body.append(npAgent(cid, v, refresh));
    // (Project memory and guests are asked in Haskap's questions and by @mention, not here.)
    send.disabled = !!v.speaking;
    stop.hidden = !v.speaking; stop.disabled = false; stop.textContent = 'Stop';
    // Haskap's own workspace: its button at the top, and its panel kept up to date
    // (page/workspace_panel.js).
    if (typeof wsDraw === 'function') wsDraw(cid, v, body);
    // The run of its plan lives here: its strip, its notes and Haskap's card for it.
    if (typeof crDraw === 'function') crDraw(cid, v, page, msgs);
  };
  await refresh();
}
