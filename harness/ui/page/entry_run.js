// harness/ui/page/entry_run.js
// Purpose: A run on the LangGraph host (#entryrun/<id>). A plan's run lives in the conversation it
//   was started from, so its address opens that conversation with the run's panel beside the chat
//   (page/conversation_run.js). A run one of Haskap's own agents started with one entry (a
//   cited report, an entry's service) has no conversation: its page is its title in the
//   page's left gutter (page/title_gutter.js) and the same parts as a conversation's run: the
//   Workspace button that says how it is doing, its quiet notes, your notes to a step through the
//   composer and Haskap's proposals to put one of your agents in (Apply, Not now), its questions
//   in the question panel, and last, Haskap's card for where the run is and what you can do (one
//   per scenario, and the finish card that follows its pull request: page/run_cards.js). Here too are
//   parts of the panel both kinds of run open beside the chat (page/workspace_panel.js): the run's
//   workflow as a live graph (Workflow, Graph), reading what it made for Deliverables
//   (page/deliverables_panel.js) and opening it (a code change as its diff, a set's files, each in its
//   viewer), Haskap's checks, and publishing an approved change to GitHub by hand: push the
//   branch, open the pull request, mark it ready and merge it, each only when you press it.
// Used by: index.html render (view kind "entryrun"), page/plan.js and page/entry_setup.js
//   (Open the run), page/conversation_run.js (the panel's parts), page/activity_panel.js
//   (entryRunEstimate, erSearches, erPages), page/changes_panel.js (erDiffFile), page/run_cards.js (entryRunAct), page/voice_call.js; reads
//   GET /api/entry-runs/<id> and POSTs its decide, pause, resume and stop (harness.ui.host_runs);
//   publishing reads GET /api/entry-runs/<id>/publish and POSTs one step to it; results come from
//   /api/run/<id>/results (page/results.js resultCard).

const ENTRY_RUN_CSS = `
.er-page{display:grid;gap:16px;width:100%}.er-page h2{margin:0}
.er-state{display:grid;gap:8px}.er-state p{margin:0}
.er-explained{font-size:13.5px;border-inline-start:2px solid var(--accent);padding-inline-start:8px}
/* The run's title under the breadcrumb, the status card close under it (the mockup's run page). */
.er-page .er-title{margin:12px 0 -12px;font-size:22px;line-height:1.4;font-weight:650;overflow-wrap:anywhere}
.er-page .er-title:empty{display:none}
.er-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.er-events{list-style:none;margin:0;padding:0;display:grid;gap:4px;font-size:13px}.er-events li{display:flex;gap:10px}.er-events time{color:var(--dim);flex:none;font-variant-numeric:tabular-nums}
.er-events li span{overflow-wrap:anywhere;min-width:0}
.er-publish{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px}.er-publish p{margin:0}
.er-publish input[type=text],.er-publish textarea{width:100%;box-sizing:border-box;font:inherit}.er-publish textarea{min-height:160px;font-size:13px}
.er-pre{list-style:none;margin:0;padding:0;display:grid;gap:2px;font-size:13px}.er-pre li[data-ok=false]{color:var(--st-failed)}
.er-checklist{list-style:none;margin:0;padding:0;display:grid;gap:8px}.er-checklist>li{border:1px solid var(--line);border-radius:var(--r-box);padding:8px 10px;display:grid;gap:4px}
.er-checklist>li>div{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}.er-checklist p{margin:0;font-size:13px;overflow-wrap:anywhere}
.er-checklist ul{margin:0;padding-inline-start:18px;font-size:13px;overflow-wrap:anywhere}.er-check-status{font-size:12px}
.er-checklist>li[data-status=passed] .er-check-status{color:var(--st-completed)}.er-checklist>li:not([data-status=passed]) .er-check-status{color:var(--st-failed)}
.er-output{max-height:300px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;padding:10px;background:var(--panel);border-radius:var(--r-box);font-size:12px}
.er-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));flex:none;background:var(--pend)}
.er-dot[data-state=working]{background:var(--link);animation:erPulse 1.6s ease-in-out infinite}.er-dot[data-state=waiting]{background:var(--st-warning)}
.er-dot[data-state=completed]{background:var(--st-completed)}.er-dot[data-state=failed]{background:var(--st-failed)}
@keyframes erPulse{50%{opacity:.35}}@media (prefers-reduced-motion:reduce){.er-dot{animation:none!important}}
/* A run's status in a card of its own (a voice call's stage), and the tabs as the Catalog's. */
.er-status{padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised)}
.er-tabs{display:flex;flex-wrap:wrap;gap:4px;max-width:100%;box-sizing:border-box}
.er-tab{border:0;border-radius:0;background:transparent;box-shadow:inset 0 -2px 0 transparent;padding:0 15px;min-height:36px;color:var(--dim);font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.er-tab[aria-selected=true]{color:var(--ink);box-shadow:inset 0 -2px 0 var(--accent);font-weight:600}
.er-tabs .er-tab:hover:not(:disabled){color:var(--ink);background:transparent}
/* A deliverable opened: the Catalog's pop-up, the name with Close beside it, the thing itself with
   no box round it. */
.modal.er-pop .sheet{border-radius:min(18px,var(--r-cap))}
.er-pop-head{display:flex;align-items:center;gap:12px;padding:18px 20px 0}
.modal.er-pop .er-pop-head h3{flex:1;min-width:0;padding:0;border:0;font-size:20px;overflow-wrap:anywhere}
.er-pop-by{margin:0;padding:6px 20px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.er-pop-by:empty{display:none}
.modal.er-pop .sheet>.body{padding:12px 20px 18px}
.modal.er-pop .foot2:empty{display:none}
.er-pop .res-card{border:0;padding:0;background:none}
.er-pop .res-card > .res-head{display:none}
.er-pop-meta{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline;padding:6px 20px 0;font-size:13px;color:var(--dim)}
/* A code change opened: as wide as its lines need (up to the window, less its margin), as tall as
   its files (scrolling inside); one section per file, its lines numbered, added and removed lines
   in the theme's own colours. Lines are text nodes; nothing here is markup. */
.modal.er-pop.er-diff-pop .sheet{width:auto;min-width:min(560px,100%);max-width:min(1180px,100%);max-height:min(86vh,100%)}
.er-diff-sum .add,.er-diff-file .add{color:var(--st-completed)}.er-diff-sum .del,.er-diff-file .del{color:var(--st-failed)}
.er-diff-file{border:1px solid var(--line);border-radius:var(--r-box);min-width:0;background:var(--raised);overflow:hidden}
.er-diff-file + .er-diff-file{margin-top:4px}
.er-diff-fhead{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;padding:8px 12px;border-bottom:1px solid var(--line-soft);background:var(--panel);border-radius:var(--r-box) var(--r-box) 0 0;font-size:13px}
button.er-diff-fhead{width:100%;border:0;border-bottom:1px solid var(--line-soft);color:inherit;font:inherit;font-size:13px;text-align:start;justify-content:flex-start;cursor:pointer;min-height:36px;align-items:center;scroll-margin-top:50px}button.er-diff-fhead:hover{background:var(--raised)}
.er-diff-file[data-open=false] .er-diff-fhead{border-bottom:0;border-radius:var(--r-box)}.er-diff-n:empty{display:none}button.er-diff-fhead .er-diff-n{margin-inline-start:auto}.er-diff-list{display:grid;grid-template-columns:minmax(0,1fr);gap:4px}.er-diff-list .er-diff-file{margin:0}
/* (In the panel an open file's name stays in view while its lines go by, so it can be folded from anywhere.) */
.cr-side .er-diff-file[data-open=true]{overflow:clip}.cr-side .er-diff-file[data-open=true] .er-diff-fhead{position:sticky;top:28px;z-index:1}
@media (max-width:620px){button.er-diff-fhead [data-part=diff-by]{order:1;flex-basis:100%;padding-inline-start:24px}}
.er-diff-path{font-family:var(--mono);font-size:12.5px;color:var(--ink);font-weight:600;overflow-wrap:anywhere;min-width:0}
.er-diff-state{color:var(--dim)}
.er-diff-lines{overflow-x:auto;font-family:var(--mono);font-size:12.5px;line-height:1.5;color:var(--code-ink);background:var(--code)}
.er-diff-lines > div{display:grid;grid-template-columns:4.5ch 4.5ch 2ch max-content;min-width:100%;width:max-content}
.er-diff-lines .n{color:var(--faint);text-align:end;padding-inline-end:8px;user-select:none;font-variant-numeric:tabular-nums}
.er-diff-lines .s{user-select:none;text-align:center}
.er-diff-lines .t{white-space:pre;padding-inline-end:14px}
.er-diff-lines .dl-add{background:color-mix(in srgb,var(--st-completed) 15%,transparent)}.er-diff-lines .dl-add .s{color:var(--st-completed)}
.er-diff-lines .dl-del{background:color-mix(in srgb,var(--st-failed) 15%,transparent)}.er-diff-lines .dl-del .s{color:var(--st-failed)}
.er-diff-lines .dl-hunk{color:var(--dim);background:var(--panel)}.er-diff-lines .dl-hunk .t{padding-block:2px;padding-inline:0 14px}
.er-diff-lines .dl-note .t{color:var(--dim);font-style:italic}
.er-diff-file > .er-diff-more,.er-diff-file > .er-diff-said{margin:0;padding:8px 12px;font-size:13px}
.er-diff-file > .er-diff-more{display:flex;gap:8px;align-items:center;border-top:1px solid var(--line-soft)}
.er-chat{display:grid;gap:12px;padding:4px 2px}
.er-note{display:grid;gap:2px;margin-top:8px;padding:8px 10px;border-inline-start:2px solid var(--accent);background:var(--accent-soft);border-start-start-radius:0;border-start-end-radius:min(8px,var(--r-cap));border-end-end-radius:min(8px,var(--r-cap));border-end-start-radius:0;font-size:13px;overflow-wrap:anywhere}
.er-note b{font-size:13.5px}.er-note > span{color:var(--dim)}.er-note .er-actions{margin-top:6px;gap:6px}
/* A run's own page: its chat box at the foot, the question panel just above it. */
.er-page > .composer.cmp-own{position:sticky;bottom:0}
.er-page > .er-dock:empty{display:none}
.er-graph{max-height:min(760px,78vh);display:flex;flex-direction:column;min-width:0}
.er-totals{margin:0;font-size:13px}
/* What Haskap's checks said of a deliverable (page/deliverables_panel.js). */
.er-dv-check{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--dim)}.er-dv-check .st-ic{width:14px;height:14px}
.er-items{list-style:none;margin:0;padding:0}.er-items li{display:flex;align-items:center;gap:10px;padding:6px 0;border-top:1px solid var(--line-soft)}
.er-items li > span:first-child{flex:1;min-width:0;overflow-wrap:anywhere}
`;
(() => { const s = document.createElement('style'); s.id = 'entry-run-css'; s.textContent = ENTRY_RUN_CSS; document.head.append(s); })();

// A run's state in words (state from GET /api/entry-runs, outcome when it ended).
function entryRunStateWords(state, outcome){
  return {running: T('Running'), waiting: T('Waiting for your decision'), paused: T('Paused'),
    ended: outcome === 'completed' ? T('Finished') : T('Ended'), interrupted: T('Stopped unexpectedly'),
    stopped: T('Stopped by you'), starting: T('Starting'), not_started: T('Did not start')}[state] || state;
}

// #entryrun/<id>. A run lives in the conversation it was started from: a plan's run opens that
// conversation with the run's Workflow beside the chat (page/conversation_run.js). A run started from
// an entry's page has no conversation, so its page is made of the same parts: its title, the Workspace
// button in the top bar with the run's panel (Workflow, Deliverables, Activity, Changes), its quiet notes and Haskap's
// card for where it is and what you can do, your notes to a step and Haskap's proposals (from the chat
// box: a note goes to the step working now, an @mention proposes putting that agent in), and the
// question panel above the chat box.
async function renderEntryRun(id){
  const mine = renderSeq;
  $('#title').textContent = T('Run');
  let v;
  try { v = await uiWait($('#thread'), api('/api/entry-runs/' + encodeURIComponent(id))); }
  catch (err) { if (err.message !== 'locked' && mine === renderSeq) $('#thread').append(el('div', 'problem', T('Could not read this run: {error}', {error: err.message}))); return; }
  if (mine !== renderSeq) return;
  if (v && v.plan && v.plan.conversation) {
    const k = crConvs.get(v.plan.conversation) || {};
    k.want = {panel: 'workflow', run: id}; if (!crConvs.has(v.plan.conversation)) crConvs.set(v.plan.conversation, k);
    view = {kind: 'planner', id: v.plan.conversation, tab: 'workflow', task: ''};
    history.replaceState(null, '', hashOf(view));
    render(); loadSidebar();
    return;
  }
  const page = el('div', 'er-page'); page.dataset.part = 'entry-run'; page.dataset.run = id;
  $('#thread').append(page);
  // Its title: the entry's name (as the page's title in the gutter).
  const head = el('h2', 'er-title'); head.dataset.part = 'entry-run-title';
  const list = el('div', 'er-chat np-msgs'); list.dataset.part = 'entry-run-chat'; list.setAttribute('aria-live', 'polite');
  const state = el('div'); state.dataset.part = 'run-state-holder';
  const dock = el('div', 'er-dock'); dock.dataset.part = 'run-ask-dock';
  page.append(head, list, state, dock);
  let ctl = null;
  const chat = erChat(page, id, dock, () => ctl);
  ctl = crRun(id, {alive: () => page.isConnected && mine === renderSeq, ask: text => chat.ask(text),
    stateInto: c => { state.textContent = ''; if (c) state.append(erHaskapMsg([c], 'run-state-card')); },
    changed: me => {
      $('#title').textContent = head.textContent = (me.v.plan && me.v.plan.title) || (me.v.entry || {}).name || T('Run');
      chat.draw(me); }});
  wsRun(ctl);
}

// The run's status in one line on a voice call's stage (page/voice_call.js): where it is, the step it
// is on and who works (page/conversation_run.js crStatus).
function erStatus(box, v, activity, say, again){ crStatus(box, v, activity, {said: say, again, brief: true}); box.classList.add('er-status'); }

// One message of Haskap's on a run's own page: its logo, "Haskap", then body (elements).
function erHaskapMsg(body, part){
  const d = el('div', 'np-msg'); d.dataset.who = 'planner'; d.dataset.mark = ''; d.dataset.logo = '';
  if (part) d.dataset.part = part;
  d.append(el('div', 'np-who', 'Haskap'), ...body);
  const m = el('div', 'np-msgs'); m.append(d); return m;
}

// The estimate against what the run used (GET /api/entry-runs/<id>'s "estimate"), at the top of its
// Activity when estimates are shown.
function entryRunEstimate(p, v){
  const est = v.estimate || {};
  p.hidden = !(est.shown && est.before && est.before.total && est.before.total.requests);
  if (p.hidden) return;
  const r = est.before.total.requests, a = est.actual || {};
  const range = r.low === r.high ? String(r.median) : r.low + '–' + r.high;
  const used = (a.requests || 0) + (a.haskap ? ' ' + T('(Haskap’s own: {n})', {n: a.haskap}) : '') + (a.usd != null ? ', ' + money(a.usd) : '');
  p.textContent = v.state === 'ended'
    ? plural(r.high, T('Estimated {range} request; it used {used}.', {range, used}), T('Estimated {range} requests; it used {used}.', {range, used}))
    : plural(r.high, T('Estimated {range} request; used so far {used}.', {range, used}), T('Estimated {range} requests; used so far {used}.', {range, used}));
}

// The chat of a run started from an entry's page (it has no conversation with Haskap): its quiet
// notes (page/conversation_run.js crNotes), your notes to a step (each a card that says it goes
// into the step's next model request), Haskap's proposals to put one of your agents in after a
// step (Apply, Not now), and the composer (page/composer.js: voice, @ for an agent). A message
// goes to the step working now as a note (POST .../steer); one that @mentions an agent asks
// Haskap to put it in (POST .../propose). The run's questions are pages of the question panel in
// dock, above the composer. ctlOf() is the run's crRun. Returns {draw(ctl), ask(text) (puts text
// in the composer, not sent)}.
function erChat(page, id, dock, ctlOf){
  const list = page.querySelector('[data-part=entry-run-chat]');
  const said = el('p', 'dim'); said.setAttribute('role', 'status'); said.dataset.part = 'entry-run-said';
  page.append(said);
  const working = () => { const c = ctlOf(); return Object.entries((c && c.act.steps) || {}).filter(([, s]) => s.state === 'working').map(([k]) => k)[0] || ''; };
  const send = async text => {
    text = String(text || '').trim(); if (!text) return;
    const m = /(^|\s)@([\p{L}\p{M}\p{N}_-]+)/u.exec(text);
    const r = m ? await post('/api/entry-runs/' + encodeURIComponent(id) + '/propose', {handle: m[2], text}).catch(e => reachError(e))
      : await post('/api/entry-runs/' + encodeURIComponent(id) + '/steer', {text, step: working()}).catch(e => reachError(e));
    if (!r || r.error) { said.textContent = (r && r.error) || T('Not sent.'); return; }
    said.textContent = ''; cmp.clear();
    const c = ctlOf(); if (c) c.again();
  };
  const cmp = window.HaskapComposer ? window.HaskapComposer.create({
    placeholder: T('Tell a step something, or @ one of your agents'), label: T('Message for this run'), onSend: send,
    model: {label: () => { const v = (ctlOf() || {}).v || {}; return v.calls_model === false ? '' : crModel(v.model); },
      title: () => T('This run’s model: {model}', {model: ((ctlOf() || {}).v || {}).model || ''}),
      menu: holder => { const model = ((ctlOf() || {}).v || {}).model;
        holder.append(el('p', 'dim', model ? T('This run uses {model}. Its model was set when it started; a step you put in with @ runs on its own model.', {model})
          : T('This run uses no model. Its model was set when it started; a step you put in with @ runs on its own model.'))); }}}) : null;
  if (cmp) { cmp.el.dataset.part = 'entry-run-composer'; page.append(cmp.el); }
  const draw = ctl => {
    const v = ctl.v, act = ctl.act;
    const rows = crNotes(v, act.all, ctl.proposals, true);
    // Your notes still waiting for their step, each with where it goes.
    for (const n of act.notes || []) {
      const d = el('div', 'np-msg'); d.dataset.who = 'person'; d.append(el('div', null, n.text));
      rows.push({at: crSecs(n.posted), el: d});
      rows.push({at: crSecs(n.posted) + 0.001, el: erHaskapMsg([erNoteCard(n.step ? crStepName(v, n.step) : T('the next step'), n.text, T('goes into its next request · recorded'))])});
    }
    // Haskap's proposals (from an @mention), each a card.
    for (const p of ctl.proposals) {
      const card = crPropCache.get(id + ':' + p.id) || (() => { const c = el('div', 'cr-prop'); c.dataset.part = 'run-proposal';
        c.dataset.id = p.id; c.dataset.run = id; crPropCache.set(id + ':' + p.id, c); return c; })();
      crPropFill(card, p);
      if (p.text) { const d = el('div', 'np-msg'); d.dataset.who = 'person'; d.append(el('div', null, p.text)); rows.push({at: crSecs(p.at), el: d}); }
      rows.push({at: crSecs(p.at) + 0.001, el: erHaskapMsg([card])});
    }
    rows.push(...crRounds([{at: crSecs(v.started) || 0}], v.rounds || []));
    list.textContent = '';
    for (const r of rows.sort((a, b) => a.at - b.at)) list.append(r.el);
    if (!list.childElementCount) list.append(el('p', 'dim', T('Nothing yet.')));
    // Its questions: pages of the question panel above the chat box.
    npAskPanel(dock, v.state === 'running' ? crRunAskPages(v, ctl) : [], {key: 'run:' + id, send: async () => ({ok: false})});
    if (cmp) cmp.refresh();
  };
  // Puts text in the composer, ready to send or change, without sending it (the Workflow graph's
  // "Ask Haskap about it").
  const ask = text => {
    if (!cmp) return;
    cmp.input.value = text; cmp.input.dispatchEvent(new Event('input', {bubbles: true}));
    cmp.focus(); cmp.input.selectionStart = cmp.input.selectionEnd = text.length;
  };
  return {draw, ask};
}

// A note card: "Note for <step>", its words, and where it goes.
function erNoteCard(step, text, where){
  const c = el('div', 'er-note'); c.dataset.part = 'entry-run-note-card';
  c.append(el('b', null, T('Note for {step}', {step})), el('span', null, '“' + text + '” · ' + where));
  return c;
}

// Workflow as a graph (its requests with erGraphHeaders): the run's workflow as a live graph (page/graph.js, GET .../graph, read again
// while it runs); a step clicked shows in the graph's details panel what it is doing now, with
// Watch its output and Ask Haskap about it, and, once it finished, Go back to here (hooks.watchStep,
// hooks.askAbout, hooks.goBack; hooks.seeAttempt, hooks.takeAttempt for a step two agents tried: the page's). On a line
// before a step still to come, the person can leave that step a note (POST .../steer), have the run stop there and let
// it go on (POST .../hold), send the work back (hooks.goBack) and have a step put in (hooks.addStep).
const erGraphHeaders = () => Object.assign({'X-Haskap-Session': SESSION}, VIEWER_ZONE ? {'X-Haskap-Time-Zone': VIEWER_ZONE} : {});
function erGraph(panel, id, hooks){
  if (panel.dataset.mounted === '1' || !window.HaskapGraph) return;
  panel.dataset.mounted = '1';
  panel.append(el('p', 'dim', T('Click a step for its details, or the line before a step that has not started to see what you can do there.')));
  const box = el('div', 'er-graph'); box.dataset.part = 'entry-run-graph'; panel.append(box);
  const g = window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(id) + '/graph',
    {key: 'entry-run-graph-' + id, preview: false, poll: true, fill: true, read: hooks && hooks.read,
     watchStep: hooks && hooks.watchStep, askAbout: hooks && hooks.askAbout, goBack: hooks && hooks.goBack, seeAttempt: hooks && hooks.seeAttempt, takeAttempt: hooks && hooks.takeAttempt,
     addStep: hooks && hooks.addStep,
     steer: (step, text) => post('/api/entry-runs/' + encodeURIComponent(id) + '/steer', {text, step}),
     hold: (step, on) => post('/api/entry-runs/' + encodeURIComponent(id) + '/hold', {step, on}),
     headers: erGraphHeaders});
  requestAnimationFrame(() => setTimeout(() => { if (document.contains(g.host)) g.fit(); }, 300));
}

// Version ver (one of its view's versions) of run id's plan as a graph, as it was planned, into panel.
function erGraphOf(panel, id, ver){
  if (!window.HaskapGraph) return;
  const box = el('div', 'er-graph'); box.dataset.part = 'entry-run-graph-was'; panel.append(box);
  window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(id) + '/graph?version=' + ver.n,
    {key: 'entry-run-graph-' + id + '-v' + ver.n, preview: true, poll: false, fill: true, headers: erGraphHeaders});
}

// Reads what run me (its crRun) made and is still to make (GET .../deliverables), with its code change so
// far (GET .../change, again only when its files changed) and any result it recorded that none of them
// holds (GET /api/run/<id>/results). Returns: {groups, change, changeKey, others, results (n ->
// the recorded result)}, or null when it cannot
// be read.
async function erFilesRead(me){
  const e = encodeURIComponent(me.rid), v = me.v, was = me.dv || {};
  let out;
  try { out = await api('/api/entry-runs/' + e + '/deliverables'); } catch (err) { return null; }
  const all = (out.groups || []).flatMap(g => g.deliverables || []), code = all.filter(d => d.view === 'code-diff' && !d.pending);
  const key = JSON.stringify([v.state, v.applied, code.map(d => [d.id, d.version, d.in_progress]), (me.act.all.filter(x => x.kind === 'file').pop() || {}).id]);
  const change = !code.length ? null : was.changeKey === key && was.change ? was.change : await api('/api/entry-runs/' + e + '/change').catch(() => null);
  let others = [], results = new Map();
  if ((v.events || []).some(x => x.event === 'adapter_finished')) {
    const held = new Set(all.flatMap(d => [...d.items, ...d.earlier.flatMap(x => x.items)]).map(i => i.n).filter(n => n != null));
    const got = await api('/api/run/' + e + '/results').catch(() => ({}));
    results = new Map((got.results || []).map(x => [x.n, x]));
    others = (got.results || []).filter(x => !held.has(x.n) && x.present && x.inside !== false);
  }
  return {groups: out.groups || [], change, changeKey: key, others, results};
}
// Whether deliverable d is made (a set still being made is not).
const erReady = d => !d.pending && !d.in_progress && d.items.length > 0;

// Returns: which files of run me's code each step touched, by its signals: Map(path -> [node, ...]).
function erTouched(me){
  const out = new Map();
  for (const e of me.act.all) if (e.kind === 'file' && e.node && /^workspace\//.test(e.path || '')) {
    // (Of two attempts at a step, what the one whose work did not go on touched is not in the change.)
    const at = raceIn(me.v, e.node); if (at && at.stage.race.winner && !at.attempt.won) continue;
    const p = e.path.slice(10), node = at ? at.step : e.node; if (!out.has(p)) out.set(p, []); if (!out.get(p).includes(node)) out.get(p).push(node); }
  return out;
}
// Returns: step node's part of run me's code change: {files (the change's files it touched; null: which ones is
// not known), n (how many files), added, removed, lines (whether those lines are its alone: no other step
// touched the same files), shared}.
function erStepChange(me, node){
  const all = ((me.dv || {}).change || {}).files || [], touched = erTouched(me);
  const coders = ((me.dv || {}).groups || []).filter(g => g.deliverables.some(d => d.view === 'code-diff' && !d.pending));
  const by = f => [...(touched.get(f.path) || []), ...(touched.get(f.old_path) || [])];
  const files = coders.length === 1 ? all : all.filter(f => by(f).includes(node));
  const own = [...touched.values()].filter(x => x.includes(node)).length;
  if (!files.length) return {files: null, n: own, added: 0, removed: 0, lines: false, shared: false};
  const shared = coders.length > 1 && files.some(f => by(f).some(x => x !== node)), sum = k => files.reduce((a, f) => a + (f[k] || 0), 0);
  return {files, n: files.length, added: sum('added'), removed: sum('removed'), lines: !shared, shared};
}

// What Haskap's checks said of a deliverable, with its mark (check: passed, failed, not_reviewed or
// running), or null while they said nothing.
function erCheck(check, words){
  if (!check || !words) return null;
  const s = el('span', 'er-dv-check'); s.dataset.part = 'run-made-check'; s.dataset.check = check;
  const mk = window.HaskapStatus.icon({passed: 'completed', failed: 'failed', running: 'running'}[check] || 'warning', words); mk.setAttribute('aria-hidden', 'true');
  s.append(mk, words); return s;
}

// A centred pop-up titled name with Close beside it. Returns the sheet ({wrap, body, close, head}).
function erPop(name, cls){
  const s = sheet(name, cls || 'wide er-pop'); s.wrap.dataset.part = 'entry-run-deliverable-popup';
  const h = s.wrap.querySelector('.sheet > h3'), head = s.head = el('div', 'er-pop-head'); h.replaceWith(head);
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close); return s;
}

// Opens the files of set d (or, with old, deliverable d's earlier versions) in a pop-up: each with its
// size, Open in its viewer and Download.
function erOpenSet(id, d, old){
  const s = erPop(d.name);
  const list = items => { const ul = el('ul', 'er-items');
    for (const x of items) { const li = el('li'); li.append(el('span', null, x.name), el('span', 'dim', resultBytes(x.size)));
      if (x.n != null && d.renderable) { const o = el('button', 'ghost small', T('Open')); o.type = 'button'; o.onclick = () => erOpen(id, {name: x.name}, x.n); li.append(o); }
      if (x.n != null) li.append(wsIconButton(resultDownload(id, {n: x.n, file: x.name}), 'save', T('Download')));
      ul.append(li); }
    return ul; };
  if (old) for (const x of [...d.earlier].reverse()) s.body.append(el('h4', null, T('Version {n}', {n: x.version})), list(x.items));
  else { s.body.append(list(d.items)); if (d.more_items) s.body.append(el('p', 'dim', T('{n} more not listed.', {n: d.more_items}))); }
}

// Opens deliverable d (result n of run id) in a centred pop-up, in its viewer (page/results.js).
async function erOpen(id, d, n){
  const s = erPop(d.name);
  const by = el('p', 'er-pop-by'); by.dataset.part = 'pop-by'; s.head.after(by);
  try {
    const out = await uiWait(s.body, api('/api/run/' + encodeURIComponent(id) + '/results'));
    const x = (out.results || []).find(r => r.n === n);
    if (x) { const card = resultCard(id, x); const meta = card.querySelector('.res-head .dim'); if (meta) by.textContent = meta.textContent; s.body.append(card); }
    else s.body.append(el('p', 'dim', T('It cannot be shown here: download it.')));
  } catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); }
}

// How many lines of one file a code change's pop-up shows before "Show more", and how many more
// each press shows.
const ER_DIFF_FOLD = 300;
// A change of no more files than this shows their lines at once; a longer one starts as the list of its files.
const ER_DIFF_OPEN = 3;
// What each kind of file change is called.
const ER_DIFF_STATE = {added: T('New file'), removed: T('Deleted'), changed: T('Changed')};

// Returns: how many lines x added and removed, as "+12 −3"; a side with none is left out.
const erLines = x => [...(x.added ? [el('span', 'add', '+' + x.added)] : []), ...(x.added && x.removed ? [' '] : []), ...(x.removed ? [el('span', 'del', '−' + x.removed)] : [])];

// One file of a code change (GET .../change: {path, old_path, status, binary, added, removed,
// hunks: [{header, lines: [[kind, old, new, text]]}], cut}) as a section: its path, what happened
// to it and how many lines, then its lines numbered (the first fold of them, by default ER_DIFF_FOLD;
// "Show more" shows ER_DIFF_FOLD more at a time). by: who changed it, said beside it. With toggle its head is a
// button that calls it, and its lines are there only when open. Returns the element.
function erDiffFile(f, {fold = ER_DIFF_FOLD, by = '', open = true, toggle = null, key = ''} = {}){
  const sec = el('section', 'er-diff-file'); sec.dataset.part = 'entry-run-diff-file'; sec.dataset.path = f.path;
  const head = el(toggle ? 'button' : 'div', 'er-diff-fhead');
  if (toggle) { head.type = 'button'; head.dataset.part = 'diff-fold'; head.dataset.key = key; head.setAttribute('aria-expanded', String(open)); head.onclick = toggle; head.append(uiChevron()); sec.dataset.open = String(open); }
  const name = f.status === 'removed' ? f.old_path || f.path : f.path;
  head.append(el('span', 'er-diff-path', name), el('span', 'er-diff-state', ER_DIFF_STATE[f.status] || T('Changed')));
  if (by) { const b = el('span', 'er-diff-state', by); b.dataset.part = 'diff-by'; head.append(b); }
  if (!f.binary) { const n = el('span', 'er-diff-n'); n.append(...erLines(f)); head.append(n); }
  sec.append(head); if (!open) return sec;
  if (f.binary) { sec.append(el('p', 'dim er-diff-said', T('A binary file: it cannot be shown as lines.'))); return sec; }
  const rows = [];
  for (const h of f.hunks || []) {
    rows.push(['hunk', null, null, h.header]);
    for (const ln of h.lines || []) rows.push(ln);
  }
  if (!rows.length) { sec.append(el('p', 'dim er-diff-said', T('No lines changed (its mode or name only).'))); return sec; }
  const box = el('div', 'er-diff-lines'); box.dataset.part = 'entry-run-diff-lines';
  const sign = {add: '+', del: '−', ctx: '', hunk: '', note: ''};
  let shown = 0;
  const more = el('p', 'er-diff-more');
  const draw = upto => {
    for (; shown < Math.min(upto, rows.length); shown++) {
      const [kind, a, b, text] = rows[shown];
      const r = el('div', 'dl-' + kind); r.dataset.kind = kind;
      r.append(el('span', 'n', a == null ? '' : String(a)), el('span', 'n', b == null ? '' : String(b)), el('span', 's', sign[kind] || ''), el('span', 't', text));
      box.append(r);
    }
    more.textContent = '';
    const left = rows.length - shown;
    if (left > 0) {
      const b = el('button', 'ghost small', T('Show more')); b.type = 'button'; b.dataset.part = 'entry-run-diff-more';
      b.onclick = () => draw(shown + ER_DIFF_FOLD);
      more.append(b, el('span', 'dim', plural(left, T('{n} more line of this file', {n: left}), T('{n} more lines of this file', {n: left}))));
    }
    more.hidden = left <= 0;
  };
  draw(fold);
  sec.append(box, more);
  if (f.cut) sec.append(el('p', 'dim er-diff-said', plural(f.cut, T('{n} more line of this file are too many to show here.', {n: f.cut}),
    T('{n} more lines of this file are too many to show here.', {n: f.cut}))));
  return sec;
}

// Opens run id's code change d ({name, version, only (the paths of the step's files; null: all the run changed),
// shared (another step changed some of them too)}, made by g's entry_name) in a centred pop-up: its diff from
// what the run recorded (GET .../change; with attempt, that attempt's at a step two agents tried: page/race.js),
// one section per file; Escape or a click outside closes it.
async function erOpenDiff(id, d, g){
  const s = erPop(d.name, 'er-pop er-diff-pop');
  const meta = el('p', 'er-pop-meta er-diff-sum'); meta.dataset.part = 'entry-run-diff-summary'; s.head.after(meta);
  meta.append(el('span', null, g.entry_name + (d.version ? ' · ' + T('Version {n}', {n: d.version}) : '')));
  let out;
  const at = d.attempt, q = at ? '?step=' + encodeURIComponent(at.step) + '&attempt=' + encodeURIComponent(at.id) + '&visit=' + (at.visit || 0) : '';
  try { out = await uiWait(s.body, api('/api/entry-runs/' + encodeURIComponent(id) + '/change' + q)); }
  catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); return; }
  const files = (out.files || []).filter(f => !d.only || d.only.includes(f.path)), sum = k => files.reduce((a, f) => a + (f[k] || 0), 0);
  if (files.length) meta.append(el('span', null, plural(files.length, T('{n} file', {n: files.length}), T('{n} files', {n: files.length}))), el('span', 'add', '+' + sum('added')), el('span', 'del', '−' + sum('removed')));
  if (d.shared) meta.append(el('span', null, T('Other steps changed some of these files too; their lines are here as well.')));
  if (out.source_words) meta.append(el('span', null, out.source_words));
  for (const p of erLeftOut(out)) s.body.append(el('p', 'dim', p));
  if (!files.length) { if (out.why || !(out.left_out || []).length) s.body.append(el('p', 'dim', out.why || T('It changed no file.'))); return; }
  const key = f => 'p:' + id + ':' + f.path, kept = new Map();
  for (const f of files) wsSetOpen(key(f), files.length <= ER_DIFF_OPEN);
  const list = el('div', 'er-diff-list'); s.body.append(list);
  const draw = () => {
    const old = meta.querySelector('[data-part=fold-all]'), all = wsFoldAll(meta, files.map(key), draw); if (old) old.remove(); if (all) meta.append(all);
    list.textContent = '';
    for (const f of files) { const k = key(f), open = wsFolds.get(k), was = kept.get(k);
      const e = was && was.open === open ? was.e : erDiffFile(f, {open, key: k, toggle: () => { wsSetOpen(k, !open); draw(); wsFocusKey(list, k); }}); kept.set(k, {open, e}); list.append(e); }
  };
  draw();
  if (out.truncated) s.body.append(el('p', 'dim', T('The change is longer than Haskap shows here; the rest is in the run’s patch.')));
}

// Returns: Name of a file, which a run chose, as text_words.named has it: in quotes it cannot end, unless it is one plain
// word, so that none of it reads as Haskap's own words.
function erNamed(name){
  const one = String(name).replace(/[\p{C}\p{Z}]+/gu, ' ').trim().replace(/[“”]/g, '"');
  return /^[\w./+@~=#%-]+$/.test(one) ? one : '“' + one + '”';
}

// Returns: What changed in the run's copy and is not in the change out shows (harness/host/own_view.py), a line for each
// reason.
function erLeftOut(out){
  const words = {ignored: names => T('Left out, as the project’s .gitignore says: {names}', {names}),
    own_repository: names => T('Left out, as a Git repository of its own inside the copy: {names}', {names}),
    unread: names => T('Changed too, but not shown here: {names}', {names}),
    not_taken: names => T('Changed in the run’s copy, but not part of this change: {names}', {names}),
    otherwise: names => T('Part of this change, but not as the run’s copy has it now: {names}', {names})};
  const by = {}; for (const x of (out && out.left_out) || []) (by[x.why] = by[x.why] || []).push(x.path);
  return Object.keys(words).filter(w => by[w]).map(w => { const more = by[w].length - 12;
    return words[w](by[w].slice(0, 12).map(erNamed).join(', ')) + (more > 0 ? ' ' + plural(more, T('and {n} more', {n: more}), T('and {n} more', {n: more})) : ''); })
    .concat(out && out.copied_base ? [T('Your project no longer holds the commit this run began from. Haskap compared with the one in the run’s own copy, which its agents can change.')] : []);
}

// POSTs action of run v (decide, pause, resume, stop) with body; says the answer in say and calls
// again() to read the run anew.
async function entryRunAct(v, action, body, say, again){
  uiSay(say, T('Working…'));
  const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/' + action, body || {}).catch(err => reachError(err));
  say.textContent = out.error || out.words || '';
  again();
}

// Haskap's checks of its results: each check (the review by another model family, quotations,
// a check step's findings, measuring again), how it ended, and the first of what it found.
function entryRunChecks(box, v){
  const rows = v.checks || [];
  box.textContent = ''; box.hidden = !rows.length;
  if (!rows.length) return;
  box.append(el('h3', null, T('Haskap’s checks')));
  const ul = el('ul', 'er-checklist');
  for (const c of rows) {
    const li = el('li'); li.dataset.check = c.check; li.dataset.status = c.status;
    const top = el('div'); top.append(el('strong', null, c.label), el('span', 'er-check-status', c.status_words));
    li.append(top);
    if (c.detail) li.append(el('p', 'dim', sentence(c.detail)));
    if (c.items.length) { const items = el('ul'); for (const x of c.items) items.append(el('li', null, x));
      if (c.more) items.append(el('li', 'dim', T('{n} more in the run’s records.', {n: c.more}))); li.append(items); }
    ul.append(li);
  }
  box.append(ul);
}

// The run's web searches, each with the results it returned (untrusted links) and what it was billed.
// Returns the element, or null when it made none.
function erSearches(v){
  const found = v.searches || [];
  if (!found.length) return null;
  const sec = el('section', 'ws-sec'); sec.dataset.part = 'entry-run-searches';
  const n = found.reduce((a, s) => a + (s.searches || 0), 0);
  const opened = found.filter(s => s.kind === 'fetch' && s.status === 'fetched').length;
  sec.append(wsHead(opened ? T('Web searches ({n}) and pages opened ({opened})', {n, opened}) : T('Web searches ({n})', {n})));
  if (v.paid_search) { const b = el('p', 'ws-facts', paidSearchWords(v.paid_search)); b.dataset.part = 'entry-run-paid-search'; sec.append(b); }
  const list = el('ul', 'er-events');
  for (const s of found) {
    const li = el('li'); li.dataset.status = s.status;
    const t = el('time', null, whenText(s.at).split(' ').pop()); t.dateTime = s.at; t.title = whenText(s.at);
    const what = el('span');
    if (s.kind === 'fetch') {
      let page = document.createTextNode(s.url);
      if (/^https?:\/\//i.test(s.url) && s.status === 'fetched') { page = el('a', null, s.title || s.url); page.href = s.url; page.target = '_blank'; page.rel = 'noopener noreferrer nofollow'; }
      what.append(...erParts(s.status === 'fetched' ? T('Opened {page}') : s.status === 'refused' ? T('Refused to open {page}') : T('Could not open {page}'), [page]));
    } else what.append((s.status === 'searched' ? T('Searched') : s.status === 'none' ? T('Asked, nothing run') : s.status === 'refused' ? T('Refused') : T('Failed')) + (s.query ? ': “' + s.query + '”' : ''));
    if (s.key) what.append(' · ' + (s.cost_usd == null ? T('billed to your {key} key, cost not known yet', {key: s.key})
      : s.cost_usd ? (s.cost_estimated ? T('about {cost} on your {key} key (estimated)', {cost: searchMoney(s.cost_usd), key: s.key})
        : T('{cost} on your {key} key', {cost: searchMoney(s.cost_usd), key: s.key})) : T('not billed')));
    if (s.why) what.append(' — ' + sentence(s.why));
    for (const r of s.results || []) { if (!/^https?:\/\//i.test(r.url)) continue; const a = el('a', null, r.title || r.url); a.href = r.url; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow'; what.append(' · ', a); }
    li.append(t, what); list.append(li);
  }
  sec.append(list); return sec;
}

// Each page the run's browser visited (counted against the run's page-visit limit), each frame,
// download and approval, and what Haskap refused. Returns the element, or null when it opened none.
function erPages(v){
  const pages = v.browser || [];
  if (!pages.length) return null;
  const sec = el('section', 'ws-sec'); sec.dataset.part = 'entry-run-browser';
  const n = pages.filter(p => p.kind === 'page' && p.status === 'opened').length;
  const lim = (pages.filter(p => p.limit).slice(-1)[0] || {}).limit;
  sec.append(wsHead(lim ? T('Pages its browser visited ({n} of the {limit} left to the run)', {n, limit: lim}) : T('Pages its browser visited ({n})', {n})));
  const list = el('ul', 'er-events');
  const said = {opened: T('Visited {page}'), refused: T('Refused {page}'), completed: T('Downloaded {page}'), canceled: T('Download cancelled: {page}'),
    asked: T('Stopped for your approval: {page}'), approved: T('You approved {page}'), declined: T('You declined {page}')};
  for (const p of pages) {
    const li = el('li'); li.dataset.status = p.status; li.dataset.kind = p.kind;
    const t = el('time', null, whenText(p.at).split(' ').pop()); t.dateTime = p.at; t.title = whenText(p.at);
    const what = el('span');
    let page = document.createTextNode(p.name || p.url);
    if (p.kind === 'command') page = document.createTextNode(p.method);
    else if (/^https?:\/\//i.test(p.url) && p.status === 'opened') { page = el('a', null, p.url); page.href = p.url; page.target = '_blank'; page.rel = 'noopener noreferrer nofollow'; }
    const target = p.kind === 'frame' ? erParts(T('a frame: {page}'), [page]) : p.action ? erParts(T('{action} on {page}', {action: p.action}), [page]) : [page];
    what.append(...erParts(said[p.status] || p.status + ' {page}', target));
    if (p.http_status) what.append(' (' + p.http_status + ')');
    if (p.why) what.append(' — ' + sentence(p.why));
    li.append(t, what); list.append(li);
  }
  sec.append(list); return sec;
}

// The pieces of a sentence with its {page} replaced by nodes (a link or a text node, appended as
// they are), the texts next to each other joined and empty ones left out: for append(...).
function erParts(text, nodes){
  const at = text.indexOf('{page}'), out = [];
  for (const x of at < 0 ? [text] : [text.slice(0, at), ...nodes, text.slice(at + 6)]) {
    if (x === '') continue;
    if (typeof x === 'string' && typeof out[out.length - 1] === 'string') out[out.length - 1] += x; else out.push(x);
  }
  return out;
}

// A request id for one publishing step (a repeated press of the same step is done once).
function entryRunRequestId(step){ return 'ui-' + step + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8); }

// Publishing the approved change to GitHub (v.publish: harness.host.publish.view): where it
// stands, and each step it can take now, done only when you press it and confirm.
function entryRunPublish(box, v, again){
  const p = v.publish;
  box.textContent = ''; box.hidden = !p;
  if (!p) return;
  box.append(el('h3', null, T('Publish to GitHub')));
  if (!p.github || p.why) { box.append(el('p', 'dim', sentence(p.why || T('Nothing here can be published.')))); return; }
  const say = el('p', 'dim'); say.dataset.part = 'entry-run-publish-said';
  box.append(el('p', null, T('Repository {repo} · branch {branch} · the approved commit {commit}', {repo: p.repo, branch: p.branch, commit: String(p.commit).slice(0, 12)})));
  if (p.done && p.done.length) box.append(el('p', 'dim', T('Done so far: {steps}.', {steps: p.done.join(', ')})));
  if (p.pr) { const line = el('p'); const a = el('a', null, T('Pull request #{n}', {n: p.pr.number})); a.href = p.pr.url || '#'; a.target = '_blank'; a.rel = 'noopener noreferrer';
    line.append(a, ' · ' + (p.pr.state === 'merged' ? T('merged') : p.pr.draft ? T('draft') : T('ready for review'))); box.append(line); }
  const f = p.last_failure;
  if (f && f.error) box.append(el('p', 'problem', T('Not done: {error}', {error: sentence(f.error)}) + (f.recovery ? ' ' + sentence(f.recovery) : '')));
  // Sends one step; says the answer and reads the run again.
  const send = async (body, buttons) => {
    for (const b of buttons) b.disabled = true;
    uiSay(say, T('Working…'));
    const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/publish',
      {confirm: true, commit: p.commit, request_id: entryRunRequestId(body.action), ...body}).catch(err => reachError(err));
    say.textContent = out.error ? T('Not done: {error}', {error: sentence(out.error)}) + (out.recovery ? ' ' + sentence(out.recovery) : '') : (out.words || '');
    again();
  };
  if (p.can.push || p.can.open_pr) {
    const d = p.draft || {};
    const branchLab = el('label', 'cat-field'); branchLab.append(el('span', null, T('Branch on GitHub')));
    const branch = el('input'); branch.type = 'text'; branch.value = p.branch; branch.dataset.part = 'entry-run-publish-branch'; branchLab.append(branch);
    const titleLab = el('label', 'cat-field'); titleLab.append(el('span', null, T('Pull request title')));
    const title = el('input'); title.type = 'text'; title.maxLength = 256; title.value = d.title || ''; title.dataset.part = 'entry-run-publish-title'; titleLab.append(title);
    const bodyLab = el('label', 'cat-field'); bodyLab.append(el('span', null, T('Description (what was asked, who did the work, what the checks found, the cost)')));
    const text = el('textarea'); text.value = d.body || ''; text.dataset.part = 'entry-run-publish-body'; bodyLab.append(text);
    const draftLab = el('label'); const draft = el('input'); draft.type = 'checkbox'; draft.checked = true; draft.dataset.part = 'entry-run-publish-draft';
    draftLab.append(draft, ' ' + T('Open it as a draft'));
    box.append(branchLab, titleLab, bodyLab, draftLab); const left = crLeftOut(d); if (left) box.append(left);
    let stale = null;
    if (f && f.kind === 'stale_base' && f.base_head) {
      const lab = el('label'); stale = el('input'); stale.type = 'checkbox'; stale.dataset.part = 'entry-run-publish-stale';
      lab.append(stale, ' ' + T('Publish against the base as it is now ({commit}): Haskap’s checks did not see its new commits', {commit: String(f.base_head).slice(0, 12)})); box.append(lab);
    }
    const row = el('div', 'er-actions'); const btns = [];
    const extra = () => ({branch: branch.value.trim(), ...(stale && stale.checked ? {accept_stale_base: f.base_head} : {})});
    if (p.can.push) { const b = el('button', 'ghost', T('Push the branch')); b.type = 'button'; b.dataset.publish = 'push';
      b.onclick = () => { if (!confirm(T('Push the approved change to {repo} as branch {branch}?', {repo: p.repo, branch: branch.value.trim()}))) return; send({action: 'push', ...extra()}, btns); };
      row.append(b); btns.push(b); }
    const o = el('button', 'primary', p.can.push ? T('Push and open the pull request') : T('Open the pull request')); o.type = 'button'; o.dataset.publish = 'open_pr';
    o.onclick = () => { if (!title.value.trim()) { say.textContent = T('Give the pull request a title.'); title.focus(); return; }
      if (!confirm(draft.checked ? T('Open a draft pull request on {repo} with this title and description?', {repo: p.repo})
        : T('Open a pull request on {repo} with this title and description?', {repo: p.repo}))) return;
      send({action: 'open_pr', title: title.value, body: text.value, draft: draft.checked, ...extra()}, btns); };
    row.append(o); btns.push(o); box.append(row);
  }
  if (p.can.mark_ready) { const row = el('div', 'er-actions'); const b = el('button', 'primary', T('Mark ready for review')); b.type = 'button'; b.dataset.publish = 'mark_ready';
    b.onclick = () => { if (!confirm(T('Mark pull request #{n} ready for review?', {n: p.pr.number}))) return; send({action: 'mark_ready'}, [b]); };
    row.append(b); box.append(row); }
  if (p.can.merge) {
    const row = el('div', 'er-actions'); const method = el('select'); method.dataset.part = 'entry-run-publish-method'; method.setAttribute('aria-label', T('Merge method'));
    for (const m of p.methods || []) { const opt = el('option', null, m.words); opt.value = m.id; method.append(opt); }
    // (What the chosen method does, under the menu.)
    const mSays = setSays(Object.fromEntries((p.methods || []).map(m => [m.id, m.says])), method.value);
    const mLine = el('p', 'dim'); mLine.dataset.part = 'entry-run-publish-method-says'; mLine.append(mSays);
    method.addEventListener('change', () => mSays.say(method.value));
    const look = el('button', 'ghost', T('Can it be merged?')); look.type = 'button'; look.dataset.publish = 'preconditions';
    const merge = el('button', 'primary', T('Merge')); merge.type = 'button'; merge.dataset.publish = 'merge'; merge.disabled = true;
    const pre = el('ul', 'er-pre'); pre.dataset.part = 'entry-run-publish-preconditions';
    const del = el('label'); const delBox = el('input'); delBox.type = 'checkbox'; del.append(delBox, ' ' + T('Delete the branch after merging'));
    let acks = [];
    look.onclick = async () => {
      pre.textContent = ''; uiSay(say, T('Working…')); merge.disabled = true; acks = [];
      const got = await api('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/publish?method=' + encodeURIComponent(method.value)).catch(err => reachError(err));
      say.textContent = got.error || got.live_error || '';
      const rows = (got.live || {}).preconditions || [];
      let ok = rows.length > 0;
      for (const r of rows) {
        const li = el('li', null, (r.ok === true ? '✓ ' : r.ok === false ? '✗ ' : '? ') + sentence(r.why)); li.dataset.ok = String(r.ok);
        if (r.ok === null && r.unknown && r.name !== 'conflicts') { const c = el('input'); c.type = 'checkbox'; c.onchange = () => { acks = c.checked ? [...acks, r.unknown] : acks.filter(x => x !== r.unknown); merge.disabled = !ok || rows.some(x => x.ok === null && x.unknown && x.name !== 'conflicts' && !acks.includes(x.unknown)); };
          const l = el('label'); l.append(c, ' ' + T('I accept that GitHub does not show this')); li.append(' ', l); }
        if (r.ok === false || (r.ok === null && (!r.unknown || r.name === 'conflicts'))) ok = false;
        pre.append(li);
      }
      merge.disabled = !ok || rows.some(x => x.ok === null && x.unknown && x.name !== 'conflicts');
    };
    merge.onclick = () => { if (!confirm(T('Merge pull request #{n} into its base on GitHub ({method})?', {n: p.pr.number, method: method.options[method.selectedIndex].text}))) return;
      send({action: 'merge', method: method.value, head: p.final_commit, acknowledge_unknown: acks, delete_branch: delBox.checked}, [look, merge]); };
    row.append(method, look, merge); box.append(row, mLine, del, pre);
  }
  box.append(say);
}
