// harness/ui/page/entry_run.js
// Purpose: A run on the LangGraph host (#entryrun/<id>). A plan's run lives in the conversation it
//   was started from, so its address opens that conversation with the run's panel beside the chat
//   (page/conversation_run.js). A run one of Haskap's own agents started with one entry (the
//   Researcher's engines, an entry's service) has no conversation: its page is its title in the
//   page's left gutter (page/title_gutter.js) and the same parts as a
//   conversation's run: the status strip, its quiet notes, your notes to a step through the
//   composer and Haskap's proposals to put one of your agents in (Apply, Not now), its questions
//   in the question panel, and last, Haskap's card for where the run is and what you can do (one
//   per scenario, and the finish card that follows its pull request: page/run_cards.js). Here
//   too are the panels both kinds of run open beside the chat: Workflow (its live graph),
//   Deliverables (by entry, sets with their progress, search and one Show menu, one viewer, Open
//   in a pop-up, Download; its results in their viewers, Haskap's checks of them, and publishing
//   an approved change to GitHub by hand: push the branch, open the pull request, mark it ready
//   and merge it, each only when you press it) and Activity (every signal of the run, newest
//   first: harness.entries.signals; its totals and the estimate against what it used; what
//   happened step by step; what it printed).
// Used by: index.html render (view kind "entryrun"), page/plan.js and page/entry_setup.js
//   (Open the run), page/conversation_run.js (the panels),
//   page/run_cards.js (entryRunAct); reads GET /api/entry-runs/<id> and POSTs its decide, pause,
//   resume and stop (harness.ui.host_runs); publishing reads GET /api/entry-runs/<id>/publish and POSTs one
//   step to it; results come from /api/run/<id>/results (page/results.js resultCard).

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
.er-status{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;font-size:14px}
.er-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));flex:none;background:var(--pend)}
.er-dot[data-state=working]{background:var(--link);animation:erPulse 1.6s ease-in-out infinite}.er-dot[data-state=waiting]{background:var(--st-warning)}
.er-dot[data-state=completed]{background:var(--st-completed)}.er-dot[data-state=failed]{background:var(--st-failed)}
@keyframes erPulse{50%{opacity:.35}}@media (prefers-reduced-motion:reduce){.er-dot{animation:none!important}}
/* The status line in a card of its own, and the tabs as the Catalog's (the mockup's run page). */
.er-status{padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised)}.cr-strip.er-status{position:static;margin:0}
.er-tabs{display:flex;flex-wrap:wrap;gap:4px;padding:5px;border:1px solid var(--line);border-radius:min(14px,var(--r-cap));background:var(--panel);max-width:100%;box-sizing:border-box}
.er-tab{border:0;border-radius:min(10px,var(--r-cap));background:transparent;padding:0 15px;min-height:36px;color:var(--dim);font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.er-tab[aria-selected=true]{background:var(--raised);color:var(--ink);box-shadow:var(--shadow-sm);font-weight:600}
.er-tab:hover{color:var(--ink)}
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
.er-panel{display:grid;gap:10px;min-width:0}
.er-chat{display:grid;gap:12px;padding:4px 2px}
.er-note{display:grid;gap:2px;margin-top:8px;padding:8px 10px;border-inline-start:2px solid var(--accent);background:var(--accent-soft);border-start-start-radius:0;border-start-end-radius:min(8px,var(--r-cap));border-end-end-radius:min(8px,var(--r-cap));border-end-start-radius:0;font-size:13px;overflow-wrap:anywhere}
.er-note b{font-size:13.5px}.er-note > span{color:var(--dim)}.er-note .er-actions{margin-top:6px;gap:6px}
/* A run's own page: its chat box at the foot, the question panel just above it. */
.er-page > .composer.cmp-own{position:sticky;bottom:0}
.er-page > .er-dock:empty{display:none}
.er-graph{height:min(640px,72vh);min-height:360px;display:flex;flex-direction:column;min-width:0}
.er-only{margin:0;font-size:13px}
.er-dv-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.er-dv-bar input[type=search]{flex:1 1 220px;min-width:0}
.er-dd{position:relative}.er-dd > summary{list-style:none;cursor:pointer;border:1px solid var(--line);border-radius:var(--r-ctl);padding:5px 10px;white-space:nowrap}
.er-dd > summary::-webkit-details-marker{display:none}
.er-dd > summary{display:inline-flex;align-items:center;gap:6px}
.er-dd-chev{width:12px;height:12px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;color:var(--dim);transition:transform .18s ease}
.er-dd[open] .er-dd-chev{transform:rotate(180deg)}
@media(prefers-reduced-motion:reduce){.er-dd-chev{transition:none}}
.er-dd-menu{position:absolute;inset-inline-end:0;top:calc(100% + 4px);z-index:30;display:grid;min-width:220px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-md)}
.er-dd-opt{display:block;text-align:start;border:0;background:transparent;padding:6px 10px;border-radius:min(6px,var(--r-cap));font:inherit;color:inherit;cursor:pointer}
.er-dd-opt[aria-checked=true]{background:var(--accent-soft)}.er-dd-opt[role=menuitemcheckbox]::before{content:'☐ '}.er-dd-opt[role=menuitemcheckbox][aria-checked=true]::before{content:'☑ '}
.er-totals{margin:0;font-size:13px}
.er-dv{display:grid;grid-template-columns:minmax(220px,1fr) 2fr;gap:12px;min-width:0}
.er-dv-list{display:grid;gap:4px;align-content:start;min-width:0;max-height:min(64dvh,640px);overflow:auto;border-inline-end:1px solid var(--line-soft);padding-inline-end:10px}
.er-dv-grp > summary{cursor:pointer;padding:6px 2px;font-size:13.5px}
.er-dv-row{display:grid;gap:1px;width:100%;justify-content:stretch;justify-items:start;text-align:start;border:0;border-radius:min(8px,var(--r-cap));padding:7px 10px;min-height:0;background:transparent;color:inherit;font:inherit;cursor:pointer;min-width:0}
.er-dv-row:hover{background:var(--panel)}.er-dv-row[aria-selected=true]{background:var(--accent-soft);box-shadow:inset 2px 0 0 var(--accent)}
.er-dv-name{font-size:14px;color:var(--ink);font-weight:500}.er-dv-row .er-dv-prog{justify-self:stretch}
.er-dv-row[data-pending] .er-dv-name{color:var(--dim)}.er-dv-meta{color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.er-dv-prog{display:block;height:4px;background:var(--line-soft);border-radius:min(2px,var(--r-cap));overflow:hidden}.er-dv-prog > span{display:block;height:100%;background:var(--accent)}
.er-dv-view{border:1px solid var(--line);border-radius:var(--r-card);padding:10px 12px;display:grid;gap:8px;align-content:start;min-width:0}
.er-dv-vhead{display:grid;gap:2px}.er-dv-vhead h3{margin:0;font-size:15px}.er-dv-items{margin:0;padding-inline-start:18px;font-size:13px;max-height:240px;overflow:auto}
.er-feed{list-style:none;margin:0;padding:0;max-height:min(62dvh,640px);overflow:auto;border-top:1px solid var(--line-soft);font-size:13px}
.er-feed li{display:grid;grid-template-columns:70px 120px 130px minmax(0,1fr);gap:10px;padding:6px 4px;border-bottom:1px solid var(--line-soft);align-items:baseline}
.er-feed time{font-family:var(--mono);color:var(--faint);font-size:12px}
.er-feed-kind{color:var(--link);font-weight:600;font-size:12.5px}.er-feed-who{color:var(--ink);font-weight:500;overflow-wrap:anywhere}
.er-feed-text{color:var(--dim);font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere;min-width:0}.er-feed li[data-refused] .er-feed-text{color:var(--st-failed)}
@media (max-width:700px){.er-feed li{grid-template-columns:62px minmax(0,1fr)}.er-feed-who,.er-feed-kind{grid-column:2}}
@media (max-width:640px){.er-dv{grid-template-columns:1fr}.er-dv-list{border-inline-end:0;padding-inline-end:0;max-height:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'entry-run-css'; s.textContent = ENTRY_RUN_CSS; document.head.append(s); })();

// A run's state in words (state from GET /api/entry-runs, outcome when it ended).
function entryRunStateWords(state, outcome){
  return {running: T('Running'), waiting: T('Waiting for your decision'), paused: T('Paused'),
    ended: outcome === 'completed' ? T('Finished') : T('Ended'), interrupted: T('Stopped unexpectedly'),
    stopped: T('Stopped by you'), starting: T('Starting'), not_started: T('Did not start')}[state] || state;
}

// How often the page reads the run again while something is under way, in milliseconds.
const ENTRY_RUN_POLL = 2000;

// #entryrun/<id>. A run lives in the conversation it was started from: a plan's run opens that
// conversation with the run's panel beside the chat (the one chosen for it last, else Workflow;
// page/conversation_run.js). A run started from an entry's page has no conversation, so its page
// is made of the same parts: its title, the status strip, its quiet notes and Haskap's card for
// where it is and what you can do, your notes to a step and Haskap's proposals (from the chat
// box: a note goes to the step working now, an @mention proposes putting that agent in), the
// question panel above the chat box, and Workflow, Deliverables and Activity beside it.
async function renderEntryRun(id){
  const mine = renderSeq;
  $('#title').textContent = T('Run');
  let v;
  try { v = await api('/api/entry-runs/' + encodeURIComponent(id)); }
  catch (err) { if (err.message !== 'locked' && mine === renderSeq) $('#thread').append(el('div', 'problem', T('Could not read this run: {error}', {error: err.message}))); return; }
  if (mine !== renderSeq) return;
  if (v && v.plan && v.plan.conversation) {
    let panel = 'workflow';
    try { panel = sessionStorage.getItem('er-tab:' + id) || 'workflow'; } catch (e) { /* private window */ }
    if (!CR_PANELS.some(([k]) => k === panel)) panel = 'workflow';
    const k = crConvs.get(v.plan.conversation) || {};
    k.want = {panel, run: id}; if (!crConvs.has(v.plan.conversation)) crConvs.set(v.plan.conversation, k);
    view = {kind: 'planner', id: v.plan.conversation, tab: panel, task: ''};
    history.replaceState(null, '', hashOf(view));
    render(); loadSidebar();
    return;
  }
  const page = el('div', 'er-page'); page.dataset.part = 'entry-run'; page.dataset.run = id;
  $('#thread').append(page);
  // Its title: the entry's name (as the page's title in the gutter).
  const head = el('h2', 'er-title'); head.dataset.part = 'entry-run-title';
  const strip = el('div', 'cr-strip'); strip.hidden = true;
  const list = el('div', 'er-chat np-msgs'); list.dataset.part = 'entry-run-chat'; list.setAttribute('aria-live', 'polite');
  const state = el('div'); state.dataset.part = 'run-state-holder';
  const dock = el('div', 'er-dock'); dock.dataset.part = 'run-ask-dock';
  page.append(head, strip, list, state, dock);
  let ctl = null, card = null;
  const chat = erChat(page, id, dock, () => ctl);
  ctl = crRun(id, {strip, alive: () => page.isConnected && mine === renderSeq, ask: text => chat.ask(text),
    stateInto: c => { card = c; state.textContent = ''; if (c) state.append(erHaskapMsg([c], 'run-state-card')); },
    changed: me => { strip.hidden = false;
      $('#title').textContent = head.textContent = (me.v.plan && me.v.plan.title) || (me.v.entry || {}).name || T('Run');
      chat.draw(me); },
    onPanel: name => { if (name) try { sessionStorage.setItem('er-tab:' + id, name); } catch (e) { /* private window */ } }});
  void card;
}

// The run's status in one line on a voice call's stage (page/voice_call.js): the status strip
// (page/conversation_run.js crStrip) without the panels' buttons.
function erStatus(box, v, activity, say, again){
  crStrip(box, v, activity, {panel: '', dvReady: 0, said: say, again, open: () => {}, close: () => {}});
  for (const b of box.querySelectorAll('[data-panel]')) b.remove();
  box.classList.add('er-status');
}

// One message of Haskap's on a run's own page: its logo, "Haskap", then body (elements).
function erHaskapMsg(body, part){
  const d = el('div', 'np-msg'); d.dataset.who = 'planner'; d.dataset.mark = ''; d.dataset.logo = '';
  if (part) d.dataset.part = part;
  d.append(el('div', 'np-who', 'Haskap'), ...body);
  const m = el('div', 'np-msgs'); m.append(d); return m;
}

// The estimate against what the run used (GET /api/entry-runs/<id>'s "estimate"), under the
// Activity totals when estimates are shown.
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

// The Workflow tab: the run's workflow as a live graph (page/graph.js, GET .../graph, read again
// while it runs); a step clicked shows in the graph's details panel what it is doing now, with
// Watch its output and Ask Haskap about it (hooks.watchStep, hooks.askAbout: the page's).
function erGraph(panel, id, hooks){
  if (panel.dataset.mounted === '1' || !window.HaskapGraph) return;
  panel.dataset.mounted = '1';
  panel.append(el('p', 'dim', T('Click a step for its details and what it is making right now.')));
  const box = el('div', 'er-graph'); box.dataset.part = 'entry-run-graph'; panel.append(box);
  const g = window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(id) + '/graph',
    {key: 'entry-run-graph-' + id, preview: false, poll: true, fill: true,
     watchStep: hooks && hooks.watchStep, askAbout: hooks && hooks.askAbout,
     headers: () => Object.assign({'X-Haskap-Session': SESSION}, VIEWER_ZONE ? {'X-Haskap-Time-Zone': VIEWER_ZONE} : {})});
  requestAnimationFrame(() => setTimeout(() => { if (document.contains(g.host)) g.fit(); }, 300));
}

// The kinds the Deliverables menu shows, by Haskap's viewer.
const ER_KINDS = [['all', T('All deliverables')], ['document', T('Documents')], ['image', T('Images')], ['video', T('Videos')],
  ['audio', T('Sound{#audio files}')], ['build', T('Builds')], ['code-diff', T('Code')], ['findings', T('Findings')], ['3d-model', T('3D models')], ['download', T('Files')]];

// One "Show: …" ⌄ menu: its choices (one picked) and its switches. onChange(value, switches).
// Returns the element.
function erShowMenu(choices, switches, onChange, part){
  const d = el('details', 'er-dd'); d.dataset.part = part;
  const sm = el('summary', 'er-dd-btn'); const lab = el('span', null, T('Show: {kind}', {kind: choices[0][1]})); const chev = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); chev.setAttribute('viewBox', '0 0 12 12'); chev.setAttribute('aria-hidden', 'true'); chev.setAttribute('class', 'er-dd-chev');
  chev.innerHTML = '<path d="M3 4.5l3 3 3-3"/>'; sm.append(lab, chev); d.append(sm);
  const menu = el('div', 'er-dd-menu'); menu.setAttribute('role', 'menu');
  let value = choices[0][0]; const sw = Object.fromEntries(switches.map(([k, , on]) => [k, on]));
  for (const [k, t] of choices) {
    const b = el('button', 'er-dd-opt', t); b.type = 'button'; b.setAttribute('role', 'menuitemradio'); b.setAttribute('aria-checked', String(k === value)); b.dataset.value = k;
    b.onclick = () => { value = k; lab.textContent = T('Show: {kind}', {kind: t}); for (const x of menu.querySelectorAll('[role=menuitemradio]')) x.setAttribute('aria-checked', String(x === b)); shut(); onChange(value, sw); };
    menu.append(b);
  }
  for (const [k, t] of switches) {
    const b = el('button', 'er-dd-opt', t); b.type = 'button'; b.setAttribute('role', 'menuitemcheckbox'); b.setAttribute('aria-checked', String(sw[k])); b.dataset.value = k;
    b.onclick = () => { sw[k] = !sw[k]; b.setAttribute('aria-checked', String(sw[k])); onChange(value, sw); };
    menu.append(b);
  }
  d.append(menu);
  // It opens and closes with the menus' motion (page/00_menu_motion.js): closing fades it, then
  // folds the <details>; a press on the button while it fades opens it again; the second click of
  // a double-click keeps it open.
  function shut() { if (d.open) uiMenuClose(menu, {done: () => { d.open = false; }}); }
  sm.addEventListener('click', e => {
    e.preventDefault();
    if (uiMenuRepeat(e)) return;
    if (!d.open) { d.open = true; uiMenuOpen(menu, sm); }
    else if (menu.dataset.uiMenu === 'closing') uiMenuOpen(menu, sm); else shut();
  });
  d.addEventListener('toggle', () => { if (d.open && !menu.dataset.uiMenu) uiMenuOpen(menu, sm); });
  return d;
}

// The Deliverables tab (GET .../deliverables): grouped by the entry that made them in the
// workflow's order; a set is one row with its progress; search and one "Show: …" ⌄ menu (kinds,
// and whether what is still to come is shown); one viewer beside the list. Open (only what Haskap
// can show; a code change as its diff) opens it in a centred pop-up; Download is always there.
const erDvState = new Map();
async function erDeliverables(box, id){
  let out;
  try { out = await api('/api/entry-runs/' + encodeURIComponent(id) + '/deliverables'); } catch (e) { return null; }
  const st = erDvState.get(id) || {q: '', kind: 'all', come: true, sel: ''}; erDvState.set(id, st);
  box.textContent = '';
  const bar = el('div', 'er-dv-bar');
  const q = el('input'); q.type = 'search'; q.placeholder = T('Search deliverables'); q.setAttribute('aria-label', T('Search deliverables')); q.value = st.q;
  q.dataset.part = 'entry-run-deliverables-search';
  const menu = erShowMenu(ER_KINDS, [['come', T('Show what is still to come'), st.come]], (k, sw) => { st.kind = k; st.come = sw.come; filter(); }, 'entry-run-deliverables-show');
  bar.append(q, menu);
  const working = (out.groups || []).filter(g => g.state === 'working').length;
  const sum = el('p', 'dim er-totals', T('{ready} of {total} deliverables so far', {ready: out.ready, total: out.total})
    + (working ? ' · ' + plural(working, T('{n} entry working', {n: working}), T('{n} entries working', {n: working})) : '') + ' · ' + T('latest versions shown'));
  sum.dataset.part = 'entry-run-deliverables-totals';
  const body = el('div', 'er-dv'), list = el('div', 'er-dv-list'), view = el('div', 'er-dv-view');
  list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', T('Deliverables')); view.dataset.part = 'entry-run-deliverable-view';
  const all = [];
  for (const g of out.groups || []) {
    const grp = el('details', 'er-dv-grp'); grp.open = true; grp.dataset.node = g.node;
    const sm = el('summary'); sm.append(el('b', null, g.entry_name), el('span', 'dim', ' · ' + ({working: T('Working'), completed: T('Done'), waiting: T('Waiting'), failed: T('Failed'), stopped: T('Stopped')}[g.state] || g.state) + (g.check ? ' · ' + g.check_words : '')));
    grp.append(sm);
    for (const d of g.deliverables || []) {
      const r = el('button', 'er-dv-row'); r.type = 'button'; r.setAttribute('role', 'option'); r.dataset.dv = d.id; r.dataset.kind = d.view;
      if (d.pending) r.dataset.pending = '1';
      const made = !d.pending && d.set && {made: d.progress.made, expected: d.progress.expected, kind: d.kind_name.toLowerCase()};
      const meta = d.pending ? T('Not made yet') : d.set ? (d.progress.expected
          ? (d.in_progress ? T('{made} of {expected} {kind} so far', made) : T('{made} of {expected} {kind}', made))
          : (d.in_progress ? T('{made} {kind} so far', made) : T('{made} {kind}', made)))
        : (d.items[0] ? d.items[0].name + ' · ' + resultBytes(d.items[0].size) : d.kind_name);
      r.append(el('span', 'er-dv-name', d.name), el('span', 'er-dv-meta', meta + (d.version ? ' · ' + T('Version {n}', {n: d.version}) : '')));
      if (d.set && d.progress.expected) { const pr = el('span', 'er-dv-prog'); const f = el('span'); f.style.width = Math.min(100, Math.round(100 * d.progress.made / d.progress.expected)) + '%'; pr.append(f); r.append(pr); }
      r.onclick = () => { st.sel = d.id; show(d, g); };
      grp.append(r); all.push([d, g, r]);
    }
    list.append(grp);
  }
  body.append(list, view);
  box.append(bar, sum, body);
  const show = (d, g) => {
    for (const [, , r] of all) r.setAttribute('aria-selected', String(r.dataset.dv === d.id));
    view.textContent = '';
    const h = el('div', 'er-dv-vhead'); h.append(el('h3', null, d.name), el('span', 'dim', g.entry_name + ' · ' + d.kind_name + (d.version ? ' · ' + T('Version {n}', {n: d.version}) : '') + (d.check_words ? ' · ' + d.check_words : '')));
    view.append(h);
    if (d.pending) { view.append(el('p', 'dim', T('Not made yet. It appears here as soon as {name} writes it, then Haskap checks it.', {name: g.entry_name}))); return; }
    const item = d.items[d.items.length - 1] || {};
    if (d.set) { const ul = el('ul', 'er-dv-items'); for (const x of d.items.slice(0, 200)) ul.append(el('li', null, x.name + ' · ' + resultBytes(x.size))); view.append(ul); }
    const acts = el('div', 'er-actions');
    if (d.view === 'code-diff' && d.items.length) {
      // A code change is shown as its diff, from what the run recorded.
      const o = el('button', 'ghost small', T('Open')); o.type = 'button'; o.dataset.part = 'entry-run-deliverable-open';
      o.onclick = () => erOpenDiff(id, d, g); acts.append(o);
    } else if (d.renderable && item.n != null) {
      const o = el('button', 'ghost small', T('Open')); o.type = 'button'; o.dataset.part = 'entry-run-deliverable-open';
      o.onclick = () => erOpen(id, d, item.n, item.name); acts.append(o);
    }
    if (item.n != null && typeof resultDownload === 'function') acts.append(resultDownload(id, {n: item.n, file: item.name}, T('Download')));
    else if (d.view === 'code-diff') acts.append(el('span', 'dim', T('The change is checked on the run’s working copy; it is put on a branch when you approve it.')));
    view.append(acts);
    if (d.earlier.length) { const o = el('details', 'er-more'); o.append(el('summary', null, T('Earlier versions ({n})', {n: d.earlier.length})));
      for (const x of d.earlier) o.append(el('p', 'dim', T('Version {n}: {files}', {n: x.version, files: x.items.map(i => i.name).join(', ')}))); view.append(o); }
  };
  const filter = () => {
    const text = q.value.trim().toLowerCase(); st.q = q.value;
    for (const [d, , r] of all) r.hidden = (st.kind !== 'all' && d.view !== st.kind) || (!st.come && d.pending) || (text && !r.textContent.toLowerCase().includes(text));
    for (const grp of list.querySelectorAll('.er-dv-grp')) grp.hidden = ![...grp.querySelectorAll('[data-dv]')].some(r => !r.hidden);
  };
  q.oninput = filter; filter();
  const first = all.find(([d]) => d.id === st.sel) || all.find(([d]) => !d.pending) || all[0];
  if (first) show(first[0], first[1]);
  else view.append(el('p', 'dim', T('Nothing yet.')));
  return out;
}

// Opens deliverable d (result n of run id) in a centred pop-up, in its viewer (page/results.js).
async function erOpen(id, d, n, file){
  const s = sheet(d.name, 'wide er-pop');
  s.wrap.dataset.part = 'entry-run-deliverable-popup';
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'er-pop-head'); h.replaceWith(head);
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close);
  const by = el('p', 'er-pop-by'); by.dataset.part = 'pop-by'; head.after(by);
  try {
    const out = await api('/api/run/' + encodeURIComponent(id) + '/results');
    const x = (out.results || []).find(r => r.n === n);
    if (x) { const card = resultCard(id, x); const meta = card.querySelector('.res-head .dim'); if (meta) by.textContent = meta.textContent; s.body.append(card); }
    else s.body.append(el('p', 'dim', T('It cannot be shown here: download it.')));
  } catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); }
}

// How many lines of one file a code change's pop-up shows before "Show more", and how many more
// each press shows.
const ER_DIFF_FOLD = 300;
// What each kind of file change is called.
const ER_DIFF_STATE = {added: T('New file'), removed: T('Deleted'), changed: T('Changed')};

// One file of a code change (GET .../change: {path, old_path, status, binary, added, removed,
// hunks: [{header, lines: [[kind, old, new, text]]}], cut}) as a section: its path, what happened
// to it and how many lines, then its lines numbered (the first ER_DIFF_FOLD; "Show more" shows the
// rest a fold at a time). Returns the element.
function erDiffFile(f){
  const sec = el('section', 'er-diff-file'); sec.dataset.part = 'entry-run-diff-file'; sec.dataset.path = f.path;
  const head = el('div', 'er-diff-fhead');
  const name = f.status === 'removed' ? f.old_path || f.path : f.path;
  head.append(el('span', 'er-diff-path', name), el('span', 'er-diff-state', ER_DIFF_STATE[f.status] || T('Changed')));
  if (!f.binary) head.append(el('span', 'add', '+' + f.added), el('span', 'del', '−' + f.removed));
  sec.append(head);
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
  draw(ER_DIFF_FOLD);
  sec.append(box, more);
  if (f.cut) sec.append(el('p', 'dim er-diff-said', plural(f.cut, T('{n} more line of this file are too many to show here.', {n: f.cut}),
    T('{n} more lines of this file are too many to show here.', {n: f.cut}))));
  return sec;
}

// Opens code change d of run id (made by group g's entry) in a centred pop-up: its diff from what
// the run recorded (GET .../change), one section per file; Escape or a click outside closes it.
async function erOpenDiff(id, d, g){
  const s = sheet(d.name, 'er-pop er-diff-pop');
  s.wrap.dataset.part = 'entry-run-deliverable-popup';
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'er-pop-head'); h.replaceWith(head);
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close);
  const meta = el('p', 'er-pop-meta er-diff-sum'); meta.dataset.part = 'entry-run-diff-summary'; head.after(meta);
  meta.append(el('span', null, g.entry_name + (d.version ? ' · ' + T('Version {n}', {n: d.version}) : '')));
  let out;
  try { out = await api('/api/entry-runs/' + encodeURIComponent(id) + '/change'); }
  catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); return; }
  const files = out.files || [];
  if (files.length) meta.append(el('span', null, plural(files.length, T('{n} file', {n: files.length}), T('{n} files', {n: files.length}))), el('span', 'add', '+' + out.added), el('span', 'del', '−' + out.removed));
  if (out.source_words) meta.append(el('span', null, out.source_words));
  if (!files.length) { s.body.append(el('p', 'dim', out.why || T('It changed no file.'))); return; }
  for (const f of files) s.body.append(erDiffFile(f));
  if (out.truncated) s.body.append(el('p', 'dim', T('The change is longer than Haskap shows here; the rest is in the run’s patch.')));
}

// The kinds the Activity menu shows.
const ER_ACT_KINDS = [['all', T('All')], ['model', T('Model requests')], ['tool', T('Tool calls')], ['command', T('Commands')], ['file', T('Files')], ['check', T('Haskap checks')], ['note', T('Steering')]];

// The Activity tab: every model request, tool call, command check, file, Haskap check and note of
// the run (its live signals, GET .../live, read with its cursor so only what is new is fetched),
// newest first; search and one "Show: …" ⌄ menu; a totals line. Returns {read() (reads what is new;
// resolves to {count, files, notes}), only(node, name) (one step's activity only; '' for all),
// all, steps, notes}.
function erActivity(panel, id){
  const st = {q: '', kind: 'all'};
  const bar = el('div', 'er-dv-bar');
  const q = el('input'); q.type = 'search'; q.placeholder = T('Search activity'); q.setAttribute('aria-label', T('Search activity')); q.dataset.part = 'entry-run-activity-search';
  const menu = erShowMenu(ER_ACT_KINDS, [], k => { st.kind = k; filter(); }, 'entry-run-activity-show');
  bar.append(q, menu);
  const totals = el('p', 'dim er-totals'); totals.dataset.part = 'entry-run-activity-totals';
  const feed = el('ul', 'er-feed'); feed.dataset.part = 'entry-run-activity-feed';
  // One step's activity only (the Workflow graph's Watch its output), said, with Show everything.
  const onlyBar = el('p', 'er-only'); onlyBar.dataset.part = 'entry-run-activity-only'; onlyBar.hidden = true;
  panel.append(bar, onlyBar, totals, feed);
  const words = {model: T('Model request'), tool: T('Tool call'), command: T('Command'), file: T('File'), check: T('Haskap check'), note: T('Steering'), step: T('Step'), control: T('Control')};
  const me = {all: [], steps: {}, notes: [], cursor: ''};
  const filter = () => {
    const text = q.value.trim().toLowerCase();
    for (const li of feed.children) li.hidden = (st.kind !== 'all' && li.dataset.kind !== st.kind) || (text && !li.textContent.toLowerCase().includes(text))
      || (!!st.node && li.dataset.node !== st.node);
  };
  // Shows only step node's activity (name: what the step is called), or everything again (node '').
  me.only = (node, name) => {
    st.node = node || '';
    onlyBar.textContent = ''; onlyBar.hidden = !st.node;
    if (st.node) {
      const all = el('button', 'link small', T('Show everything')); all.type = 'button'; all.dataset.part = 'entry-run-activity-all';
      all.onclick = () => { me.only(''); q.focus(); };
      onlyBar.append(el('span', null, (name ? T('Showing {name} only.', {name}) : T('Showing one step only.')) + ' '), all);
      all.focus();
    }
    filter();
  };
  q.oninput = filter;
  const sumUp = () => {
    const a = me.all, n = k => a.filter(e => e.kind === k).length;
    const cmds = a.filter(e => e.kind === 'command'), refused = cmds.filter(e => e.allowed === false).length;
    totals.textContent = [T('{n} model requests', {n: n('model')}), T('{n} tool calls', {n: n('tool')}),
      T('{n} commands checked', {n: cmds.length}) + (refused ? ', ' + T('{n} refused', {n: refused}) : ''),
      T('{n} files written', {n: n('file')}), T('{n} Haskap checks', {n: n('check')}), n('note') ? T('{n} notes', {n: n('note')}) : ''].filter(Boolean).join(' · ');
  };
  me.read = async () => {
    let got;
    do {
      got = await api('/api/entry-runs/' + encodeURIComponent(id) + '/live' + (me.cursor ? '?after=' + encodeURIComponent(me.cursor) : ''));
      me.cursor = got.next; me.steps = got.steps || {}; me.notes = got.notes || [];
      for (const e of got.events || []) {
        me.all.push(e);
        // (A step moved to another model is Activity too: a control the person should see.)
        if (e.kind === 'step' || (e.kind === 'control' && e.control !== 'model_moved')) continue;
        const li = el('li'); li.dataset.kind = e.kind; li.dataset.id = e.id; li.dataset.node = e.node || '';
        const t = el('time', null, whenText(e.at).split(' ').pop()); t.dateTime = e.at;
        // (Haskap's own check steps by what they are; the others by their entry.)
        const who = /^check-/.test(e.node || '') ? T('Haskap’s {check}', {check: e.node.slice(6).replace(/-\d+$/, '').replace(/-/g, ' ')})
          : e.kind === 'check' && !e.entry ? 'Haskap' : e.entry || e.node || '';
        if (/^Refused/.test(e.text || '')) li.dataset.refused = '1';
        li.append(t, el('span', 'er-feed-kind', words[e.kind] || e.kind), el('span', 'er-feed-who', who), el('span', 'er-feed-text', e.text));
        feed.prepend(li);
      }
    } while (got.more);
    sumUp(); filter();
    return {count: me.all.length, files: me.all.filter(e => e.kind === 'file').length, notes: me.notes};
  };
  return me;
}

// POSTs action of run v (decide, pause, resume, stop) with body; says the answer in say and calls
// again() to read the run anew.
async function entryRunAct(v, action, body, say, again){
  say.textContent = '…';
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

// What happened: the run's events in words, oldest first.
function entryRunEvents(box, v){
  // (Open or closed as the person left it, across redraws.)
  const was = box.querySelector(':scope > details.er-more');
  box.textContent = '';
  if (!v.events.length) return;
  const more = el('details', 'er-more'); more.open = !!(was && was.open);
  more.append(el('summary', null, T('What happened, step by step')));
  const ul = el('ul', 'er-events');
  for (const x of v.events) { const li = el('li'); li.dataset.event = x.event; const t = el('time', null, whenText(x.at).split(' ').pop()); t.dateTime = x.at; t.title = whenText(x.at);
    li.append(t, el('span', null, x.text)); ul.append(li); }
  more.append(ul); box.append(more);
  const found = v.searches || [];
  if (found.length) {
    // Each web search its entries made, with the results it returned (untrusted links).
    const sec = el('div'); sec.dataset.part = 'entry-run-searches';
    const n = found.reduce((a, s) => a + (s.searches || 0), 0);
    const opened = found.filter(s => s.kind === 'fetch' && s.status === 'fetched').length;
    sec.append(el('h4', null, opened ? T('Web searches ({n}) and pages opened ({opened})', {n, opened}) : T('Web searches ({n})', {n})));
    if (v.paid_search) { const b = el('p', null, paidSearchWords(v.paid_search)); b.dataset.part = 'entry-run-paid-search'; sec.append(b); }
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
    sec.append(list); box.append(sec);
  }
  const pages = v.browser || [];
  if (pages.length) {
    // Each page its browser visited (counted against the run's page-visit limit), each frame,
    // download and approval, and what Haskap refused.
    const sec = el('div'); sec.dataset.part = 'entry-run-browser';
    const n = pages.filter(p => p.kind === 'page' && p.status === 'opened').length;
    const lim = (pages.filter(p => p.limit).slice(-1)[0] || {}).limit;
    sec.append(el('h4', null, lim ? T('Pages its browser visited ({n} of the {limit} left to the run)', {n, limit: lim}) : T('Pages its browser visited ({n})', {n})));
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
    sec.append(list); box.append(sec);
  }
  if (v.changes && v.changes.count) {
    const c = {n: v.changes.count, files: [...(v.changes.added || []), ...(v.changes.changed || []), ...(v.changes.removed || [])].slice(0, 20).join(', ')
      + (v.changes.count > 20 ? '…' : '')};
    box.append(el('p', 'dim', plural(c.n, T('{n} file changed in its copy: {files}.', c), T('{n} files changed in its copy: {files}.', c))));
  }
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
    say.textContent = '…';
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
    box.append(branchLab, titleLab, bodyLab, draftLab);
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
      pre.textContent = ''; say.textContent = '…'; merge.disabled = true; acks = [];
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
