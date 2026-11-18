// harness/ui/page/entry_run.js
// Purpose: The page of a run on the LangGraph host (#entryrun/<id>), of a catalog entry started
//   from its page or of a plan started from its conversation with Haskap: its status line, then
//   its tabs: Chat (Haskap's updates, your notes to a step through the shared composer, Haskap's
//   proposals to put one of your agents in, with Approve and Not now), Workflow (its live graph),
//   Deliverables (by entry, sets with their progress, search and one Show menu, one viewer, Open
//   in a pop-up, Download) and Activity (every signal of the run, newest first: harness.entries
//   .signals); and, as before: where it is (running,
//   waiting for you, paused, ended), where its steps run (this computer or a machine), the
//   decision it waits for (approve, ask for changes, reject), pause, resume and stop (a resume
//   may move the steps still to run to this computer or a machine every one of them can
//   run on), its results in their viewers, Haskap's checks of them, what happened, and publishing an approved change to
//   GitHub: push the branch, open the pull request (its title and description, drafted from the
//   run's records, editable), mark it ready for review and merge it, each only when you press it.
// Used by: index.html render (view kind "entryrun"), page/catalog.js (opened after Start and from
//   the entry's runs), page/plan.js (opened after a plan's Start run and from its runs); reads GET
//   /api/entry-runs/<id> and POSTs its decide, pause, resume and stop (harness.ui.host_runs);
//   publishing reads GET /api/entry-runs/<id>/publish and POSTs one step to it; results come from
//   /api/run/<id>/results (page/results.js resultCard).

const ENTRY_RUN_CSS = `
.er-page{display:grid;gap:16px;width:100%}.er-page h2{margin:0}
.er-state{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;background:var(--raised);display:grid;gap:8px}
.er-state[data-state=waiting]{border-color:var(--link)}.er-state p{margin:0}
.er-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.er-decide{display:grid;gap:8px}.er-decide textarea{min-height:70px;width:100%;box-sizing:border-box;font:inherit}
.er-events{list-style:none;margin:0;padding:0;display:grid;gap:4px;font-size:13px}.er-events li{display:flex;gap:10px}.er-events time{color:var(--dim);flex:none;font-variant-numeric:tabular-nums}
.er-events li span{overflow-wrap:anywhere;min-width:0}
.er-publish{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px}.er-publish p{margin:0}
.er-publish input[type=text],.er-publish textarea{width:100%;box-sizing:border-box;font:inherit}.er-publish textarea{min-height:160px;font-size:13px}
.er-pre{list-style:none;margin:0;padding:0;display:grid;gap:2px;font-size:13px}.er-pre li[data-ok=false]{color:var(--st-failed)}
.er-checklist{list-style:none;margin:0;padding:0;display:grid;gap:8px}.er-checklist>li{border:1px solid var(--line);border-radius:var(--r-box);padding:8px 10px;display:grid;gap:4px}
.er-checklist>li>div{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}.er-checklist p{margin:0;font-size:13px;overflow-wrap:anywhere}
.er-checklist ul{margin:0;padding-left:18px;font-size:13px;overflow-wrap:anywhere}.er-check-status{font-size:12px}
.er-checklist>li[data-status=passed] .er-check-status{color:var(--st-completed)}.er-checklist>li:not([data-status=passed]) .er-check-status{color:var(--st-failed)}
.er-output{max-height:300px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;padding:10px;background:var(--panel);border-radius:var(--r-box);font-size:12px}
.er-status{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.er-tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);overflow-x:auto}
.er-tab{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:8px 12px;color:var(--dim);font:inherit;cursor:pointer;white-space:nowrap}
.er-tab[aria-selected=true]{color:var(--ink);border-bottom-color:var(--accent);font-weight:600}
.er-panel{display:grid;gap:10px;min-width:0}
.er-chat{display:grid;gap:10px}.er-msg{display:grid;gap:6px}
.er-note{border:1px solid var(--line);border-radius:var(--r-box);padding:8px 10px;display:grid;gap:4px;background:var(--panel);font-size:13.5px;overflow-wrap:anywhere}
.er-panel > .composer.cmp-own{position:sticky;bottom:0}
/* (A hidden model picker, for a run that calls no model, leaves the round button on the right.) */
.er-panel .box-bar .cmp-model[hidden] + .send,.er-panel .box-bar .cmp-model[hidden] ~ .cmp-voice-ctl{margin-left:auto}
.er-graph{height:min(640px,72vh);min-height:360px;display:flex;flex-direction:column;min-width:0}
.er-dv-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.er-dv-bar input[type=search]{flex:1 1 220px;min-width:0}
.er-dd{position:relative}.er-dd > summary{list-style:none;cursor:pointer;border:1px solid var(--line);border-radius:var(--r-ctl);padding:5px 10px;white-space:nowrap}
.er-dd > summary::-webkit-details-marker{display:none}
.er-dd-menu{position:absolute;right:0;top:calc(100% + 4px);z-index:30;display:grid;min-width:220px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-md)}
.er-dd-opt{display:block;text-align:left;border:0;background:transparent;padding:6px 10px;border-radius:6px;font:inherit;color:inherit;cursor:pointer}
.er-dd-opt[aria-checked=true]{background:var(--accent-soft)}.er-dd-opt[role=menuitemcheckbox]::before{content:'☐ '}.er-dd-opt[role=menuitemcheckbox][aria-checked=true]::before{content:'☑ '}
.er-totals{margin:0;font-size:13px}
.er-dv{display:grid;grid-template-columns:minmax(220px,1fr) 2fr;gap:12px;min-width:0}
.er-dv-list{display:grid;gap:6px;align-content:start;min-width:0}.er-dv-grp > summary{cursor:pointer;padding:4px 0}
.er-dv-row{display:grid;gap:2px;width:100%;text-align:left;border:1px solid transparent;border-radius:var(--r-box);padding:6px 8px;background:transparent;color:inherit;font:inherit;cursor:pointer;min-width:0}
.er-dv-row[aria-selected=true],.er-dv-row:hover{background:var(--accent-soft);border-color:var(--line)}
.er-dv-row[data-pending] .er-dv-name{color:var(--dim)}.er-dv-meta{color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.er-dv-prog{display:block;height:4px;background:var(--line-soft);border-radius:2px;overflow:hidden}.er-dv-prog > span{display:block;height:100%;background:var(--accent)}
.er-dv-view{border:1px solid var(--line);border-radius:var(--r-card);padding:10px 12px;display:grid;gap:8px;align-content:start;min-width:0}
.er-dv-vhead{display:grid;gap:2px}.er-dv-vhead h3{margin:0;font-size:15px}.er-dv-items{margin:0;padding-left:18px;font-size:13px;max-height:240px;overflow:auto}
.er-feed{list-style:none;margin:0;padding:0;display:grid;gap:4px;font-size:13px}
.er-feed li{display:grid;grid-template-columns:auto auto auto 1fr;gap:10px;align-items:baseline}.er-feed time{color:var(--dim);font-variant-numeric:tabular-nums}
.er-feed-kind{color:var(--dim);white-space:nowrap}.er-feed-who{font-weight:600;white-space:nowrap}.er-feed-text{overflow-wrap:anywhere;min-width:0}
@media (max-width:640px){.er-dv{grid-template-columns:1fr}.er-feed li{grid-template-columns:auto 1fr}.er-feed-kind,.er-feed-who{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'entry-run-css'; s.textContent = ENTRY_RUN_CSS; document.head.append(s); })();

// A run's state in words (state from GET /api/entry-runs, outcome when it ended).
function entryRunStateWords(state, outcome){
  return {running: 'Running', waiting: 'Waiting for your decision', paused: 'Paused',
    ended: outcome === 'completed' ? 'Finished' : 'Ended', interrupted: 'Stopped unexpectedly',
    stopped: 'Stopped by you', starting: 'Starting', not_started: 'Did not start'}[state] || state;
}

// How often the page reads the run again while something is under way, in milliseconds.
const ENTRY_RUN_POLL = 2000;
// The tabs of the run page, in order.
const ER_TABS = [['chat', 'Chat'], ['workflow', 'Workflow'], ['deliverables', 'Deliverables'], ['activity', 'Activity']];

// Draws the run page for run id: the status line, then its tabs (Chat, Workflow, Deliverables,
// Activity), then reads it again while it runs, redrawing what changed.
async function renderEntryRun(id){
  const mine = renderSeq;
  $('#title').textContent = 'Run';
  const page = el('div', 'er-page'); page.dataset.part = 'entry-run'; page.dataset.run = id;
  $('#thread').append(page);
  const back = el('button', 'ghost back', '← Back to the catalog'); back.type = 'button'; back.onclick = () => open('catalog');
  const head = el('div'), stateBox = el('section', 'er-state'), results = el('section'), happened = el('section'), output = el('section');
  const status = el('div', 'er-status'); status.dataset.part = 'entry-run-status';
  const checksBox = el('section', 'er-checks'); checksBox.dataset.part = 'entry-run-checks'; checksBox.hidden = true;
  const helpBox = el('section'); helpBox.dataset.part = 'entry-run-help'; helpBox.hidden = true;
  const publishBox = el('section', 'er-publish'); publishBox.dataset.part = 'entry-run-publish'; publishBox.hidden = true;
  stateBox.dataset.part = 'entry-run-state'; results.dataset.part = 'entry-run-results'; happened.dataset.part = 'entry-run-events';
  output.dataset.part = 'entry-run-output';
  // The tabs and their panels; the one chosen is kept for this run while the page is open.
  const tabs = el('div', 'er-tabs'); tabs.setAttribute('role', 'tablist'); tabs.dataset.part = 'entry-run-tabs';
  const panels = {};
  let chosen = 'chat';
  try { chosen = sessionStorage.getItem('er-tab:' + id) || 'chat'; } catch (e) { /* private window */ }
  const select = t => {
    chosen = t;
    try { sessionStorage.setItem('er-tab:' + id, t); } catch (e) { /* private window */ }
    for (const b of tabs.children) b.setAttribute('aria-selected', String(b.dataset.tab === t));
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== t;
    if (t === 'workflow') erGraph(panels.workflow, id);
  };
  for (const [k, words] of ER_TABS) {
    const b = el('button', 'er-tab', words); b.type = 'button'; b.setAttribute('role', 'tab'); b.dataset.tab = k;
    b.id = 'er-tab-' + k; b.onclick = () => select(k);
    tabs.append(b);
    const p = el('section', 'er-panel'); p.setAttribute('role', 'tabpanel'); p.setAttribute('aria-labelledby', b.id);
    p.dataset.part = 'entry-run-' + k; panels[k] = p;
  }
  tabs.onkeydown = e => { if (!['ArrowRight', 'ArrowLeft'].includes(e.key)) return;
    const k = ER_TABS.findIndex(([t]) => t === chosen), n = ER_TABS[(k + (e.key === 'ArrowRight' ? 1 : ER_TABS.length - 1)) % ER_TABS.length][0];
    select(n); document.getElementById('er-tab-' + n).focus(); e.preventDefault(); };
  const chat = erChat(panels.chat, id);
  const delivered = el('div'); delivered.dataset.part = 'entry-run-deliverable-list';
  panels.deliverables.append(delivered, publishBox, checksBox, results);
  const activity = erActivity(panels.activity, id);
  panels.activity.append(happened, output);
  page.append(back, head, status, helpBox, stateBox, tabs, ...Object.values(panels));
  select(ER_TABS.some(([t]) => t === chosen) ? chosen : 'chat');
  let lastKey = '', resultsKey = null, note = '', liveKey = '', dvKey = '';
  // Reads the run and redraws the parts whose content changed; schedules the next read while it
  // is under way (running, starting, or a process of this window still at work).
  const tick = async () => {
    if (mine !== renderSeq) return;
    let v;
    try { v = await api('/api/entry-runs/' + encodeURIComponent(id)); }
    catch (err) { if (err.message !== 'locked' && mine === renderSeq) { stateBox.textContent = ''; stateBox.append(el('div', 'problem', 'Could not read this run: ' + err.message)); setTimeout(tick, ENTRY_RUN_POLL * 3); } return; }
    if (mine !== renderSeq) return;
    if (v.error) { stateBox.textContent = ''; stateBox.append(el('div', 'problem', v.error)); return; }
    // Its live signals (GET .../live), for the chat's updates, the Activity feed and the status line.
    const live = await activity.read().catch(() => null);
    if (mine !== renderSeq) return;
    const key = JSON.stringify([v.state, v.busy, v.can, v.question, v.detail, v.events.length, v.output, v.pause_asked, v.applied, v.refused, v.publish, (v.searches || []).length, (v.browser || []).length, v.browser_approval, (v.checks || []).map(c => c.check + c.status), v.needs_you, (v.explanations || []).length, (v.estimate || {}).actual]);
    if (key !== lastKey) {
      lastKey = key;
      // A run of a plan goes back to its conversation.
      if (v.plan && v.plan.conversation) { back.textContent = '← Back to the plan'; back.onclick = () => open('planner', v.plan.conversation); }
      entryRunHead(head, v);
      entryRunState(stateBox, v, () => note, n => { note = n; }, () => { lastKey = ''; setTimeout(tick, 300); });
      entryRunEvents(happened, v);
      entryRunChecks(checksBox, v);
      if (typeof entryRunHelp === 'function') entryRunHelp(helpBox, v, () => { lastKey = ''; setTimeout(tick, 300); });
      entryRunPublish(publishBox, v, () => { lastKey = ''; setTimeout(tick, 300); });
      output.textContent = '';
      if (v.output) output.append(el('h3', null, 'What it printed'), el('pre', 'er-output', v.output));
    }
    const lk = JSON.stringify([v.state, v.spent_usd, live && live.count, live && live.notes.length]);
    if (lk !== liveKey) { liveKey = lk; erStatus(status, v, activity); chat.draw(v, activity); }
    const dk = JSON.stringify([live && live.files, live && live.count, v.state]);
    if (dk !== dvKey) { dvKey = dk; erDeliverables(delivered, id); }
    const finished = v.events.filter(x => x.event === 'adapter_finished').length;
    if (finished !== resultsKey) {
      resultsKey = finished; results.textContent = '';
      // Every result each viewer shows, as before (the Deliverables above are the same files).
      const more = el('details', 'er-more'); more.append(el('summary', null, 'Every result in its viewer'));
      if (finished) resultsPanel({run_id: id}, more);
      else more.append(el('p', 'dim', 'Nothing yet.'));
      results.append(more);
    }
    if (['running', 'starting', 'waiting', 'paused'].includes(v.state) || v.busy) setTimeout(tick, ENTRY_RUN_POLL);
  };
  await tick();
}

// The status line: where the run is in words, then how many steps work now, how long it has run,
// its model requests and what it spent of its limit (from its live signals).
function erStatus(box, v, activity){
  box.textContent = '';
  const steps = Object.values(activity.steps || {}), working = steps.filter(s => s.state === 'working').length;
  const evs = activity.all || [];
  const requests = evs.filter(e => e.kind === 'model' && !e.safety).length;
  const first = (evs[0] || {}).at || v.started, last = v.state === 'running' ? new Date().toISOString() : ((evs[evs.length - 1] || {}).at || first);
  const mins = first ? Math.max(0, Math.round((new Date(last) - new Date(first)) / 60000)) : null;
  const parts = [working ? working + (working === 1 ? ' step working' : ' steps working') : '',
    mins != null ? mins + ' min' : '', requests ? requests + (requests === 1 ? ' request' : ' requests') : '',
    v.spent_usd != null ? money(v.spent_usd) + (v.max_usd != null ? ' of ' + money(v.max_usd) : '') : ''].filter(Boolean);
  const words = el('b', null, entryRunStateWords(v.state, v.outcome)); words.dataset.part = 'entry-run-state-words';
  box.append(words);
  if (parts.length) box.append(el('span', 'dim', parts.join(' · ')));
}

// The Chat tab: Haskap's updates on the run as messages (each step starting and ending, Haskap's
// checks, a step held, the run waiting for you or ended), your notes to a step (each a card that
// says it goes into the step's next model request, and then which request carried it), Haskap's
// proposals to put one of your agents in after a step (Approve, Not now), and the composer
// (page/composer.js: voice, @ for an agent, the model). A message goes to the step working now as a
// note (POST .../steer); one that @mentions an agent asks Haskap to put it in (POST .../propose).
// Returns {draw(v, activity)}.
function erChat(panel, id){
  panel.append(el('p', 'dim er-chat-lead', 'Haskap posts its updates here. Tell a step something, or put one of your agents in with @ and its name.'));
  const list = el('div', 'er-chat'); list.dataset.part = 'entry-run-chat'; list.setAttribute('aria-live', 'polite');
  const said = el('p', 'dim'); said.setAttribute('role', 'status');
  panel.append(list, said);
  let v = {}, act = {}, proposals = [];
  const working = () => Object.entries(act.steps || {}).filter(([, s]) => s.state === 'working').map(([k]) => k)[0] || '';
  const send = async text => {
    text = String(text || '').trim(); if (!text) return;
    const m = /(^|\s)@([\w-]+)/.exec(text);
    const r = m ? await post('/api/entry-runs/' + encodeURIComponent(id) + '/propose', {handle: m[2], text}).catch(e => reachError(e))
      : await post('/api/entry-runs/' + encodeURIComponent(id) + '/steer', {text, step: working()}).catch(e => reachError(e));
    if (!r || r.error) { said.textContent = (r && r.error) || 'Not sent.'; return; }
    said.textContent = ''; cmp.clear();
    await act.read(); draw(v, act);
  };
  const cmp = window.HaskapComposer ? window.HaskapComposer.create({
    placeholder: 'Tell a step something, or @ one of your agents', label: 'Message for this run', onSend: send,
    model: {label: () => v.calls_model === false ? '' : (v.model || '').split('/').pop(), title: () => 'This run’s model: ' + (v.model || ''),
      menu: holder => { holder.append(el('p', 'dim', 'This run uses ' + (v.model || 'no model') + '. Its model was set when it started; a step you put in with @ runs on its own model.')); }}}) : null;
  if (cmp) { cmp.el.dataset.part = 'entry-run-composer'; panel.append(cmp.el); }
  const msg = (who, at, ...body) => { const d = el('div', 'np-msg er-msg'); d.dataset.who = who;
    d.append(el('div', 'np-who', (who === 'person' ? 'You' : 'Haskap') + (at ? ' · ' + whenText(at).split(' ').pop() : ''))); d.append(...body); return d; };
  const draw = async (view, activity) => {
    v = view || v; act = activity || act;
    try { proposals = (await api('/api/entry-runs/' + encodeURIComponent(id) + '/proposal')).proposals || []; } catch (e) { proposals = []; }
    const rows = [];
    const steps = new Map((v.steps || []).map(s => [s.id || s.node, s]));
    // (Haskap's own check steps, such as check-security-review, by what they are.)
    const name = node => ((steps.get(node) || {}).name)
      || (/^check-/.test(node || '') ? 'Haskap’s ' + node.slice(6).replace(/-\d+$/, '').replace(/-/g, ' ') : node);
    for (const e of act.all || []) {
      if (e.kind === 'step') rows.push([e.at, 'haskap', el('div', null, e.state === 'working' ? name(e.node) + ' started in its sandbox.'
        : name(e.node) + (e.state === 'completed' ? ' finished.' : ' ended ' + e.state + '.'))]);
      else if (e.kind === 'check' && e.check === 'checks') rows.push([e.at, 'haskap', el('div', null, e.text + '.')]);
      else if (e.kind === 'control' && ['step_boundary', 'spending_cap', 'stop'].includes(e.control)) rows.push([e.at, 'haskap', el('div', null, sentence(e.text))]);
      else if (e.kind === 'note') {
        // (The person's own words first, when the note was theirs and is no longer waiting.)
        if (e.by === 'person' && !(act.notes || []).some(n => n.id === e.note_id)) rows.push([e.posted || e.at, 'person', el('div', null, e.note || '')]);
        rows.push([e.at, 'haskap', erNoteCard(name(e.node), e.note || '', (e.via === 'proxy' ? 'added to its model request ' + e.request_id
          : e.via === 'session' ? 'given as a message in its own session' : 'given before its next command') + ' · recorded')]);
      }
    }
    for (const n of act.notes || []) {
      rows.push([n.posted, 'person', el('div', null, n.text)]);
      rows.push([n.posted, 'haskap', el('div', null, n.step ? 'Done. Haskap will add your note to ' + name(n.step) + '’s next model request:'
        : 'Done. Haskap will give your note to the step that runs next, with its next model request:'),
        erNoteCard(n.step ? name(n.step) : 'the next step', n.text, 'goes into its next request · recorded')]);
    }
    for (const p of proposals) {
      const at = new Date((p.at || 0) * 1000).toISOString();
      rows.push([at, 'person', el('div', null, p.text || '@' + p.handle)]);
      rows.push([at, 'haskap', el('div', null, 'I can put ' + p.name + ' after ' + p.after_name + '. It looks at what that step made and passes it on, or sends it back with what to change, at most twice.'),
        erProposal(id, p, () => draw(v, act))]);
    }
    if (v.state === 'waiting') rows.push([new Date().toISOString(), 'haskap', el('div', null, 'It waits for your decision: ' + sentence(v.question || 'approve, ask for changes or reject') + ' Answer it above.')]);
    if (v.state === 'ended') rows.push([new Date().toISOString(), 'haskap', el('div', null, sentence(v.detail || entryRunStateWords(v.state, v.outcome)))]);
    rows.sort((a, b) => String(a[0]).localeCompare(String(b[0])));
    list.textContent = '';
    if (!rows.length) list.append(el('p', 'dim', 'Nothing yet.'));
    for (const [at, who, ...body] of rows) list.append(msg(who, at, ...body));
    if (cmp) cmp.refresh();
  };
  return {draw};
}

// A note card: "Note for <step>", its words, and where it goes.
function erNoteCard(step, text, where){
  const c = el('div', 'er-note'); c.dataset.part = 'entry-run-note-card';
  c.append(el('b', null, 'Note for ' + step), el('span', null, '“' + text + '” · ' + where));
  return c;
}

// Haskap's proposal p to put an agent in after a step: what, then Approve and Not now while it is
// open (POST .../proposal), else how it was answered. again() redraws.
function erProposal(id, p, again){
  const c = el('div', 'er-note er-proposal'); c.dataset.part = 'entry-run-proposal'; c.dataset.status = p.status;
  c.append(el('b', null, 'Put ' + p.name + ' after ' + p.after_name), el('span', 'dim', p.does || ''));
  if (p.status === 'open') {
    const row = el('div', 'er-actions'), out = el('span', 'dim');
    for (const [dec, words, cls] of [['approve', 'Approve', 'primary small'], ['not_now', 'Not now', 'ghost small']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = async () => { for (const x of row.querySelectorAll('button')) x.disabled = true;
        const r = await post('/api/entry-runs/' + encodeURIComponent(id) + '/proposal', {id: p.id, decision: dec}).catch(e => reachError(e));
        if (!r || r.error) { out.textContent = (r && r.error) || 'Not done.'; for (const x of row.querySelectorAll('button')) x.disabled = false; return; }
        again(); };
      row.append(b);
    }
    row.append(out); c.append(row);
  } else c.append(el('span', p.status === 'approved' ? null : 'dim', {approved: 'Approved: it goes in after ' + p.after_name + '.',
    not_now: 'Not now.', refused: 'Not put in: ' + sentence(p.why)}[p.status] || p.status));
  return c;
}

// The Workflow tab: the run's workflow as a live graph (page/graph.js, GET .../graph, read again
// while it runs); a step clicked shows in the graph's details panel what it is doing now.
function erGraph(panel, id){
  if (panel.dataset.mounted === '1' || !window.HaskapGraph) return;
  panel.dataset.mounted = '1';
  panel.append(el('p', 'dim', 'Click a step for its details and what it is making right now.'));
  const box = el('div', 'er-graph'); box.dataset.part = 'entry-run-graph'; panel.append(box);
  const g = window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(id) + '/graph',
    {key: 'entry-run-graph-' + id, preview: false, remember: false, poll: true, fill: true,
     headers: () => Object.assign({'X-Haskap-Session': SESSION}, VIEWER_ZONE ? {'X-Haskap-Time-Zone': VIEWER_ZONE} : {})});
  requestAnimationFrame(() => setTimeout(() => { if (document.contains(g.host)) g.fit(); }, 300));
}

// The kinds the Deliverables menu shows, by Haskap's viewer.
const ER_KINDS = [['all', 'All deliverables'], ['document', 'Documents'], ['image', 'Images'], ['video', 'Videos'],
  ['audio', 'Sound'], ['build', 'Builds'], ['code-diff', 'Code'], ['findings', 'Findings'], ['3d-model', '3D models'], ['download', 'Files']];

// One "Show: … ▾" menu: its choices (one picked) and its switches. onChange(value, switches).
// Returns the element.
function erShowMenu(choices, switches, onChange, part){
  const d = el('details', 'er-dd'); d.dataset.part = part;
  const sm = el('summary', 'er-dd-btn'); const lab = el('span', null, 'Show: ' + choices[0][1]); sm.append(lab, el('span', 'dim', ' ▾')); d.append(sm);
  const menu = el('div', 'er-dd-menu'); menu.setAttribute('role', 'menu');
  let value = choices[0][0]; const sw = Object.fromEntries(switches.map(([k, , on]) => [k, on]));
  for (const [k, t] of choices) {
    const b = el('button', 'er-dd-opt', t); b.type = 'button'; b.setAttribute('role', 'menuitemradio'); b.setAttribute('aria-checked', String(k === value)); b.dataset.value = k;
    b.onclick = () => { value = k; lab.textContent = 'Show: ' + t; for (const x of menu.querySelectorAll('[role=menuitemradio]')) x.setAttribute('aria-checked', String(x === b)); d.open = false; onChange(value, sw); };
    menu.append(b);
  }
  for (const [k, t] of switches) {
    const b = el('button', 'er-dd-opt', t); b.type = 'button'; b.setAttribute('role', 'menuitemcheckbox'); b.setAttribute('aria-checked', String(sw[k])); b.dataset.value = k;
    b.onclick = () => { sw[k] = !sw[k]; b.setAttribute('aria-checked', String(sw[k])); onChange(value, sw); };
    menu.append(b);
  }
  d.append(menu);
  return d;
}

// The Deliverables tab (GET .../deliverables): grouped by the entry that made them in the
// workflow's order; a set is one row with its progress; search and one "Show: … ▾" menu (kinds,
// and whether what is still to come is shown); one viewer beside the list. Open (only what Haskap
// can show) opens it in a centred pop-up; Download is always there.
const erDvState = new Map();
async function erDeliverables(box, id){
  let out;
  try { out = await api('/api/entry-runs/' + encodeURIComponent(id) + '/deliverables'); } catch (e) { return; }
  const st = erDvState.get(id) || {q: '', kind: 'all', come: true, sel: ''}; erDvState.set(id, st);
  box.textContent = '';
  const bar = el('div', 'er-dv-bar');
  const q = el('input'); q.type = 'search'; q.placeholder = 'Search deliverables'; q.setAttribute('aria-label', 'Search deliverables'); q.value = st.q;
  q.dataset.part = 'entry-run-deliverables-search';
  const menu = erShowMenu(ER_KINDS, [['come', 'Show what is still to come', st.come]], (k, sw) => { st.kind = k; st.come = sw.come; filter(); }, 'entry-run-deliverables-show');
  bar.append(q, menu);
  const working = (out.groups || []).filter(g => g.state === 'working').length;
  const sum = el('p', 'dim er-totals', out.ready + ' of ' + out.total + ' deliverables so far' + (working ? ' · ' + working + (working === 1 ? ' entry' : ' entries') + ' working' : '') + ' · latest versions shown');
  sum.dataset.part = 'entry-run-deliverables-totals';
  const body = el('div', 'er-dv'), list = el('div', 'er-dv-list'), view = el('div', 'er-dv-view');
  list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', 'Deliverables'); view.dataset.part = 'entry-run-deliverable-view';
  const all = [];
  for (const g of out.groups || []) {
    const grp = el('details', 'er-dv-grp'); grp.open = true; grp.dataset.node = g.node;
    const sm = el('summary'); sm.append(el('b', null, g.entry_name), el('span', 'dim', ' · ' + ({working: 'Working', completed: 'Done', waiting: 'Waiting', failed: 'Failed', stopped: 'Stopped'}[g.state] || g.state) + (g.check ? ' · ' + g.check_words : '')));
    grp.append(sm);
    for (const d of g.deliverables || []) {
      const r = el('button', 'er-dv-row'); r.type = 'button'; r.setAttribute('role', 'option'); r.dataset.dv = d.id; r.dataset.kind = d.view;
      if (d.pending) r.dataset.pending = '1';
      const meta = d.pending ? 'Not made yet' : d.set ? d.progress.made + (d.progress.expected ? ' of ' + d.progress.expected : '') + ' ' + d.kind_name.toLowerCase() + (d.in_progress ? ' so far' : '')
        : (d.items[0] ? d.items[0].name + ' · ' + resultBytes(d.items[0].size) : d.kind_name);
      r.append(el('span', 'er-dv-name', d.name), el('span', 'er-dv-meta', meta + (d.version ? ' · Version ' + d.version : '')));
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
    const h = el('div', 'er-dv-vhead'); h.append(el('h3', null, d.name), el('span', 'dim', g.entry_name + ' · ' + d.kind_name + (d.version ? ' · Version ' + d.version : '') + (d.check_words ? ' · ' + d.check_words : '')));
    view.append(h);
    if (d.pending) { view.append(el('p', 'dim', 'Not made yet. It appears here as soon as ' + g.entry_name + ' writes it, then Haskap checks it.')); return; }
    const item = d.items[d.items.length - 1] || {};
    if (d.set) { const ul = el('ul', 'er-dv-items'); for (const x of d.items.slice(0, 200)) ul.append(el('li', null, x.name + ' · ' + resultBytes(x.size))); view.append(ul); }
    const acts = el('div', 'er-actions');
    if (d.renderable && item.n != null) {
      const o = el('button', 'ghost small', 'Open'); o.type = 'button'; o.dataset.part = 'entry-run-deliverable-open';
      o.onclick = () => erOpen(id, d, item.n, item.name); acts.append(o);
    }
    if (item.n != null && typeof resultDownload === 'function') acts.append(resultDownload(id, {n: item.n, file: item.name}, 'Download'));
    else if (d.view === 'code-diff') acts.append(el('span', 'dim', 'The change is checked on the run’s working copy; it is put on a branch when you approve it.'));
    view.append(acts);
    if (d.earlier.length) { const o = el('details', 'er-more'); o.append(el('summary', null, 'Earlier versions (' + d.earlier.length + ')'));
      for (const x of d.earlier) o.append(el('p', 'dim', 'Version ' + x.version + ': ' + x.items.map(i => i.name).join(', '))); view.append(o); }
  };
  const filter = () => {
    const text = q.value.trim().toLowerCase(); st.q = q.value;
    for (const [d, , r] of all) r.hidden = (st.kind !== 'all' && d.view !== st.kind) || (!st.come && d.pending) || (text && !r.textContent.toLowerCase().includes(text));
    for (const grp of list.querySelectorAll('.er-dv-grp')) grp.hidden = ![...grp.querySelectorAll('[data-dv]')].some(r => !r.hidden);
  };
  q.oninput = filter; filter();
  const first = all.find(([d]) => d.id === st.sel) || all.find(([d]) => !d.pending) || all[0];
  if (first) show(first[0], first[1]);
  else view.append(el('p', 'dim', 'Nothing yet.'));
}

// Opens deliverable d (result n of run id) in a centred pop-up, in its viewer (page/results.js).
async function erOpen(id, d, n, file){
  const s = sheet(d.name, 'wide er-pop');
  s.wrap.dataset.part = 'entry-run-deliverable-popup';
  if (typeof resultDownload === 'function') s.foot.append(resultDownload(id, {n, file: file || d.name}, 'Download'));
  const close = el('button', 'primary', 'Close'); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
  try {
    const out = await api('/api/run/' + encodeURIComponent(id) + '/results');
    const x = (out.results || []).find(r => r.n === n);
    if (x) s.body.append(resultCard(id, x)); else s.body.append(el('p', 'dim', 'It cannot be shown here: download it.'));
  } catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); }
}

// The kinds the Activity menu shows.
const ER_ACT_KINDS = [['all', 'All'], ['model', 'Model requests'], ['tool', 'Tool calls'], ['command', 'Commands'], ['file', 'Files'], ['check', 'Haskap checks'], ['note', 'Steering']];

// The Activity tab: every model request, tool call, command check, file, Haskap check and note of
// the run (its live signals, GET .../live, read with its cursor so only what is new is fetched),
// newest first; search and one "Show: … ▾" menu; a totals line. Returns {read() (reads what is new;
// resolves to {count, files, notes}), all, steps, notes}.
function erActivity(panel, id){
  const st = {q: '', kind: 'all'};
  const bar = el('div', 'er-dv-bar');
  const q = el('input'); q.type = 'search'; q.placeholder = 'Search activity'; q.setAttribute('aria-label', 'Search activity'); q.dataset.part = 'entry-run-activity-search';
  const menu = erShowMenu(ER_ACT_KINDS, [], k => { st.kind = k; filter(); }, 'entry-run-activity-show');
  bar.append(q, menu);
  const totals = el('p', 'dim er-totals'); totals.dataset.part = 'entry-run-activity-totals';
  const feed = el('ul', 'er-feed'); feed.dataset.part = 'entry-run-activity-feed';
  panel.append(bar, totals, feed);
  const words = {model: 'Model request', tool: 'Tool call', command: 'Command', file: 'File', check: 'Haskap check', note: 'Steering', step: 'Step', control: 'Control'};
  const me = {all: [], steps: {}, notes: [], cursor: ''};
  const filter = () => {
    const text = q.value.trim().toLowerCase();
    for (const li of feed.children) li.hidden = (st.kind !== 'all' && li.dataset.kind !== st.kind) || (text && !li.textContent.toLowerCase().includes(text));
  };
  q.oninput = filter;
  const sumUp = () => {
    const a = me.all, n = k => a.filter(e => e.kind === k).length;
    const cmds = a.filter(e => e.kind === 'command'), refused = cmds.filter(e => e.allowed === false).length;
    totals.textContent = [n('model') + ' model requests', n('tool') + ' tool calls', cmds.length + ' commands checked' + (refused ? ', ' + refused + ' refused' : ''),
      n('file') + ' files written', n('check') + ' Haskap checks', n('note') ? n('note') + ' notes' : ''].filter(Boolean).join(' · ');
  };
  me.read = async () => {
    let got;
    do {
      got = await api('/api/entry-runs/' + encodeURIComponent(id) + '/live' + (me.cursor ? '?after=' + encodeURIComponent(me.cursor) : ''));
      me.cursor = got.next; me.steps = got.steps || {}; me.notes = got.notes || [];
      for (const e of got.events || []) {
        me.all.push(e);
        if (e.kind === 'step' || e.kind === 'control') continue;
        const li = el('li'); li.dataset.kind = e.kind; li.dataset.id = e.id;
        const t = el('time', null, whenText(e.at).split(' ').pop()); t.dateTime = e.at;
        li.append(t, el('span', 'er-feed-kind', words[e.kind] || e.kind), el('span', 'er-feed-who', e.entry || e.node || ''), el('span', 'er-feed-text', e.text));
        feed.prepend(li);
      }
    } while (got.more);
    sumUp(); filter();
    return {count: me.all.length, files: me.all.filter(e => e.kind === 'file').length, notes: me.notes};
  };
  return me;
}

// The run's heading: the entry's name, credit, the task and its connection; for a run of several
// steps (a plan's), each step's entry with its credit.
function entryRunHead(box, v){
  box.textContent = '';
  const e = v.entry || {}, steps = v.steps || [];
  if (steps.length > 1) {
    $('#title').textContent = 'Run';
    box.append(el('h2', null, v.plan ? 'Your plan, on the LangGraph host' : v.run_id));
    const ol = el('ol'); ol.dataset.part = 'entry-run-steps';
    for (const st of steps) { const li = el('li'); li.append(el('b', null, st.name), st.label ? ': ' + st.label : '');
      const c = st.credit; if (c) { const a = el('a', null, c.repo); a.href = c.repo; a.target = '_blank'; a.rel = 'noopener noreferrer';
        const p = el('span', 'dim'); p.append(' · ', a, ' · ' + c.version + ' · ' + c.licence + ' · run unmodified'); li.append(p); }
      ol.append(li); }
    box.append(ol);
  } else {
  $('#title').textContent = e.name || 'Run';
  box.append(el('h2', null, e.name || v.run_id));
  }
  if (e.credit && steps.length <= 1) {
    const a = el('a', null, e.credit.repo); a.href = e.credit.repo; a.target = '_blank'; a.rel = 'noopener noreferrer';
    const p = el('p', 'dim'); p.append(a, ' · ' + e.credit.version + ' · ' + e.credit.licence + ' · run unmodified'); box.append(p);
  }
  if (v.task) box.append(el('p', null, v.task.length > 600 ? v.task.slice(0, 600) + '…' : v.task));
  const facts = [v.calls_model === false ? 'Calls no model' : v.model ? 'On ' + v.model : '',
    v.max_usd != null ? 'Spending limit $' + Number(v.max_usd).toFixed(2) : '',
    v.spent_usd != null ? 'Spent ' + money(v.spent_usd) : '', v.started ? 'Started ' + whenText(v.started) : '',
    v.where ? 'Runs on ' + v.where.name : ''].filter(Boolean);
  if (facts.length) box.append(el('p', 'dim', facts.join(' · ')));
}

// POSTs action of run v (decide, pause, resume, stop) with body; says the answer in say and calls
// again() to read the run anew.
async function entryRunAct(v, action, body, say, again){
  say.textContent = '…';
  const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/' + action, body || {}).catch(err => reachError(err));
  say.textContent = out.error || out.words || '';
  again();
}

// The state box: where the run is in words, the decision it waits for, and pause, resume and stop.
function entryRunState(box, v, getNote, setNote, again){
  box.textContent = ''; box.dataset.state = v.state;
  box.append(el('h3', null, entryRunStateWords(v.state, v.outcome)));
  const say = el('p', 'dim'); say.dataset.part = 'entry-run-said';
  if (v.state === 'ended') {
    box.append(el('p', null, sentence(v.detail)));
    if (v.applied) box.append(el('p', null, 'The change is on branch ' + v.applied.branch + ' of ' + v.applied.repo + '. Your working tree was not touched.'));
  } else if (v.state === 'paused') {
    box.append(el('p', null, v.reason === 'budget' ? 'It reached its spending limit: ' + sentence(v.detail) + ' Raise the limit to go on.'
      : 'Paused before its next step. Resume it when you are ready.'));
  } else if (v.state === 'interrupted') box.append(el('p', null, 'It stopped without reaching a safe point. Resuming runs the step it was on again.'));
  else if (v.state === 'stopped') box.append(el('p', null, 'You stopped it, with its whole sandbox. Resuming runs the step it was on again.'));
  else if (v.state === 'not_started') box.append(el('p', 'problem', 'It did not start. What it printed is below.'));
  else if (v.state === 'running') box.append(el('p', null, v.pause_asked ? 'It pauses when the step running now ends.' : 'It is running in its sandbox under Haskap’s controls.'));
  else if (v.state === 'starting') box.append(el('p', null, 'Starting…'));
  if (v.busy && v.state !== 'running' && v.state !== 'starting') box.append(el('p', 'dim', 'Haskap is acting on your last choice…'));
  const ba = v.browser_approval;
  if (ba) {
    // Its browser was stopped before a login, a payment or a purchase: only your answer lets it
    // go on (no approval mode answers it).
    const d = el('div', 'er-decide'); d.dataset.part = 'entry-run-browser-approval';
    d.append(el('p', null, sentence(ba.question)));
    d.append(el('p', 'dim', 'The run is held until you answer. Declining sends nothing; the entry is told it was not done.'));
    const row = el('div', 'er-actions');
    for (const [dec, words, cls] of [['approve', 'Approve', 'primary'], ['decline', 'Decline', 'ghost danger']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = () => { for (const x of row.querySelectorAll('button')) x.disabled = true;
        entryRunAct(v, 'approve-action', {id: ba.id, decision: dec}, say, again); };
      row.append(b);
    }
    d.append(row); box.append(d);
  }
  if (v.refused) { const p = el('p', 'problem', 'Your last choice was refused: ' + sentence(v.refused)); p.dataset.part = 'entry-run-refused'; box.append(p); }
  if (v.can.decide) {
    const d = el('div', 'er-decide'); d.dataset.part = 'entry-run-decide';
    d.append(el('p', null, sentence(v.question || 'Approve this work?')));
    const am = v.approval_mode || {};
    if (am.why) d.append(el('p', 'dim', 'Your approval mode' + (am.mode_name ? ' (' + am.mode_name + ')' : '') + ': ' + sentence(am.why)));
    if (v.not_reviewed) { const nr = el('p', 'problem', 'Not reviewed: ' + sentence(v.not_reviewed)); nr.dataset.part = 'entry-run-not-reviewed'; d.append(nr); }
    d.append(el('p', 'dim', 'Its results are below: read them first.'));
    const lab = el('label', 'cat-field'); lab.append(el('span', null, 'Note (what to change, when you ask for changes)'));
    const ta = el('textarea'); ta.value = getNote(); ta.oninput = () => setNote(ta.value); ta.dataset.part = 'entry-run-note'; ta.maxLength = 4000;
    lab.append(ta); d.append(lab);
    const row = el('div', 'er-actions');
    for (const [dec, words, cls] of [['approve', 'Approve', 'primary'], ['revise', 'Ask for changes', 'ghost'], ['reject', 'Reject', 'ghost danger']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = () => {
        if (dec === 'revise' && !ta.value.trim()) { say.textContent = 'Say what to change in the note.'; ta.focus(); return; }
        for (const x of row.querySelectorAll('button')) x.disabled = true;
        entryRunAct(v, 'decide', {decision: dec, note: ta.value}, say, () => { setNote(''); again(); });
      };
      row.append(b);
    }
    d.append(row); box.append(d);
  }
  const ctl = el('div', 'er-actions'); ctl.dataset.part = 'entry-run-controls';
  if (v.can.pause) { const b = el('button', 'ghost', 'Pause'); b.type = 'button'; b.dataset.control = 'pause';
    b.title = 'It pauses when the step running now ends.'; b.onclick = () => { b.disabled = true; entryRunAct(v, 'pause', {}, say, again); }; ctl.append(b); }
  if (v.can.resume) {
    let usd = null;
    if (v.reason === 'budget') { usd = el('input'); usd.type = 'number'; usd.min = '0.01'; usd.step = '0.5'; usd.value = String((Number(v.max_usd) || 5) * 2);
      usd.setAttribute('aria-label', 'New spending limit (US dollars)'); usd.dataset.part = 'entry-run-usd'; ctl.append(usd); }
    // Where the steps still to run go: this computer, or a machine every one can run on
    // (the others say why); offered only when there is a choice.
    let where = null;
    const places = v.compute || [];
    if (places.length > 1) {
      const lab = el('label', 'cat-field'); lab.append(el('span', null, 'Where it runs'));
      where = el('select'); where.dataset.part = 'entry-run-compute'; where.setAttribute('aria-label', 'Where it runs');
      for (const c of places) { const o = el('option', null, c.name + (c.startable ? '' : ' (' + sentence(c.why).replace(/\.$/, '') + ')'));
        o.value = c.id; o.disabled = !c.startable; where.append(o); }
      const now = v.where ? v.where.id : 'local';
      where.value = places.some(c => c.id === now && c.startable) ? now : ((places.find(c => c.startable) || {}).id || '');
      lab.append(where); ctl.append(lab);
    }
    const b = el('button', 'primary', 'Resume'); b.type = 'button'; b.dataset.control = 'resume';
    b.onclick = () => { b.disabled = true;
      entryRunAct(v, 'resume', {...(usd ? {max_usd: usd.value} : {}), ...(where && where.value ? {compute: where.value} : {})}, say, again); };
    ctl.append(b);
  }
  if (v.can.stop) { const b = el('button', 'ghost danger', 'Stop'); b.type = 'button'; b.dataset.control = 'stop';
    b.title = 'Ends it now, with its whole sandbox. Its records stay.';
    b.onclick = () => { if (!confirm('Stop this run now? Its sandbox is ended; what it recorded stays, and you can resume it later.')) return;
      b.disabled = true; entryRunAct(v, 'stop', {}, say, again); }; ctl.append(b); }
  if (ctl.childElementCount) box.append(ctl);
  box.append(say);
}

// Haskap's checks of its results: each check (the review by another model family, quotations,
// a check step's findings, measuring again), how it ended, and the first of what it found.
function entryRunChecks(box, v){
  const rows = v.checks || [];
  box.textContent = ''; box.hidden = !rows.length;
  if (!rows.length) return;
  box.append(el('h3', null, 'Haskap’s checks'));
  const ul = el('ul', 'er-checklist');
  for (const c of rows) {
    const li = el('li'); li.dataset.check = c.check; li.dataset.status = c.status;
    const top = el('div'); top.append(el('strong', null, c.label), el('span', 'er-check-status', c.status_words));
    li.append(top);
    if (c.detail) li.append(el('p', 'dim', sentence(c.detail)));
    if (c.items.length) { const items = el('ul'); for (const x of c.items) items.append(el('li', null, x));
      if (c.more) items.append(el('li', 'dim', c.more + ' more in the run’s records.')); li.append(items); }
    ul.append(li);
  }
  box.append(ul);
}

// What happened: the run's events in words, oldest first.
function entryRunEvents(box, v){
  box.textContent = '';
  box.append(el('h3', null, 'What happened'));
  if (!v.events.length) { box.append(el('p', 'dim', 'Nothing yet.')); return; }
  const ul = el('ul', 'er-events');
  for (const x of v.events) { const li = el('li'); li.dataset.event = x.event; const t = el('time', null, whenText(x.at).split(' ').pop()); t.dateTime = x.at; t.title = whenText(x.at);
    li.append(t, el('span', null, x.text)); ul.append(li); }
  box.append(ul);
  const found = v.searches || [];
  if (found.length) {
    // Each web search its entries made, with the results it returned (untrusted links).
    const sec = el('div'); sec.dataset.part = 'entry-run-searches';
    const n = found.reduce((a, s) => a + (s.searches || 0), 0);
    const opened = found.filter(s => s.kind === 'fetch' && s.status === 'fetched').length;
    sec.append(el('h4', null, 'Web searches (' + n + ', within the run’s search limit)' + (opened ? ' and pages opened (' + opened + ')' : '')));
    const list = el('ul', 'er-events');
    for (const s of found) {
      const li = el('li'); li.dataset.status = s.status;
      const t = el('time', null, whenText(s.at).split(' ').pop()); t.dateTime = s.at; t.title = whenText(s.at);
      const what = el('span');
      if (s.kind === 'fetch') {
        what.append(s.status === 'fetched' ? 'Opened ' : s.status === 'refused' ? 'Refused to open ' : 'Could not open ');
        if (/^https?:\/\//i.test(s.url) && s.status === 'fetched') { const a = el('a', null, s.title || s.url); a.href = s.url; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow'; what.append(a); }
        else what.append(s.url);
      } else what.append((s.status === 'searched' ? 'Searched' : s.status === 'none' ? 'Asked, nothing run' : s.status === 'refused' ? 'Refused' : 'Failed') + (s.query ? ': “' + s.query + '”' : ''));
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
    sec.append(el('h4', null, 'Pages its browser visited (' + n + (lim ? ' of the ' + lim + ' left to the run' : '') + ')'));
    const list = el('ul', 'er-events');
    const said = {opened: 'Visited ', refused: 'Refused ', completed: 'Downloaded ', canceled: 'Download cancelled: ',
      asked: 'Stopped for your approval: ', approved: 'You approved ', declined: 'You declined '};
    for (const p of pages) {
      const li = el('li'); li.dataset.status = p.status; li.dataset.kind = p.kind;
      const t = el('time', null, whenText(p.at).split(' ').pop()); t.dateTime = p.at; t.title = whenText(p.at);
      const what = el('span');
      what.append((said[p.status] || (p.status + ' ')) + (p.kind === 'frame' ? 'a frame: ' : p.action ? p.action + ' on ' : ''));
      if (p.kind === 'command') what.append(p.method);
      else if (/^https?:\/\//i.test(p.url) && p.status === 'opened') { const a = el('a', null, p.url); a.href = p.url; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow'; what.append(a); }
      else what.append(p.name || p.url);
      if (p.http_status) what.append(' (' + p.http_status + ')');
      if (p.why) what.append(' — ' + sentence(p.why));
      li.append(t, what); list.append(li);
    }
    sec.append(list); box.append(sec);
  }
  if (v.changes && v.changes.count) box.append(el('p', 'dim', v.changes.count + ' file' + (v.changes.count === 1 ? '' : 's') + ' changed in its copy: '
    + [...(v.changes.added || []), ...(v.changes.changed || []), ...(v.changes.removed || [])].slice(0, 20).join(', ')
    + (v.changes.count > 20 ? '…' : '') + '.'));
}

// A request id for one publishing step (a repeated press of the same step is done once).
function entryRunRequestId(step){ return 'ui-' + step + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8); }

// Publishing the approved change to GitHub (v.publish: harness.host.publish.view): where it
// stands, and each step it can take now, done only when you press it and confirm.
function entryRunPublish(box, v, again){
  const p = v.publish;
  box.textContent = ''; box.hidden = !p;
  if (!p) return;
  box.append(el('h3', null, 'Publish to GitHub'));
  if (!p.github || p.why) { box.append(el('p', 'dim', sentence(p.why || 'Nothing here can be published.'))); return; }
  const say = el('p', 'dim'); say.dataset.part = 'entry-run-publish-said';
  box.append(el('p', null, 'Repository ' + p.repo + ' · branch ' + p.branch + ' · the approved commit ' + String(p.commit).slice(0, 12)));
  if (p.done && p.done.length) box.append(el('p', 'dim', 'Done so far: ' + p.done.join(', ') + '.'));
  if (p.pr) { const line = el('p'); const a = el('a', null, 'Pull request #' + p.pr.number); a.href = p.pr.url || '#'; a.target = '_blank'; a.rel = 'noopener noreferrer';
    line.append(a, ' · ' + (p.pr.state === 'merged' ? 'merged' : p.pr.draft ? 'draft' : 'ready for review')); box.append(line); }
  const f = p.last_failure;
  if (f && f.error) box.append(el('p', 'problem', 'Not done: ' + sentence(f.error) + (f.recovery ? ' ' + sentence(f.recovery) : '')));
  // Sends one step; says the answer and reads the run again.
  const send = async (body, buttons) => {
    for (const b of buttons) b.disabled = true;
    say.textContent = '…';
    const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/publish',
      {confirm: true, commit: p.commit, request_id: entryRunRequestId(body.action), ...body}).catch(err => reachError(err));
    say.textContent = out.error ? 'Not done: ' + sentence(out.error) + (out.recovery ? ' ' + sentence(out.recovery) : '') : (out.words || '');
    again();
  };
  if (p.can.push || p.can.open_pr) {
    const d = p.draft || {};
    const branchLab = el('label', 'cat-field'); branchLab.append(el('span', null, 'Branch on GitHub'));
    const branch = el('input'); branch.type = 'text'; branch.value = p.branch; branch.dataset.part = 'entry-run-publish-branch'; branchLab.append(branch);
    const titleLab = el('label', 'cat-field'); titleLab.append(el('span', null, 'Pull request title'));
    const title = el('input'); title.type = 'text'; title.maxLength = 256; title.value = d.title || ''; title.dataset.part = 'entry-run-publish-title'; titleLab.append(title);
    const bodyLab = el('label', 'cat-field'); bodyLab.append(el('span', null, 'Description (what was asked, who did the work, what the checks found, the cost)'));
    const text = el('textarea'); text.value = d.body || ''; text.dataset.part = 'entry-run-publish-body'; bodyLab.append(text);
    const draftLab = el('label'); const draft = el('input'); draft.type = 'checkbox'; draft.checked = true; draft.dataset.part = 'entry-run-publish-draft';
    draftLab.append(draft, ' Open it as a draft');
    box.append(branchLab, titleLab, bodyLab, draftLab);
    let stale = null;
    if (f && f.kind === 'stale_base' && f.base_head) {
      const lab = el('label'); stale = el('input'); stale.type = 'checkbox'; stale.dataset.part = 'entry-run-publish-stale';
      lab.append(stale, ' Publish against the base as it is now (' + String(f.base_head).slice(0, 12) + '): Haskap’s checks did not see its new commits'); box.append(lab);
    }
    const row = el('div', 'er-actions'); const btns = [];
    const extra = () => ({branch: branch.value.trim(), ...(stale && stale.checked ? {accept_stale_base: f.base_head} : {})});
    if (p.can.push) { const b = el('button', 'ghost', 'Push the branch'); b.type = 'button'; b.dataset.publish = 'push';
      b.onclick = () => { if (!confirm('Push the approved change to ' + p.repo + ' as branch ' + branch.value.trim() + '?')) return; send({action: 'push', ...extra()}, btns); };
      row.append(b); btns.push(b); }
    const o = el('button', 'primary', p.can.push ? 'Push and open the pull request' : 'Open the pull request'); o.type = 'button'; o.dataset.publish = 'open_pr';
    o.onclick = () => { if (!title.value.trim()) { say.textContent = 'Give the pull request a title.'; title.focus(); return; }
      if (!confirm('Open a ' + (draft.checked ? 'draft ' : '') + 'pull request on ' + p.repo + ' with this title and description?')) return;
      send({action: 'open_pr', title: title.value, body: text.value, draft: draft.checked, ...extra()}, btns); };
    row.append(o); btns.push(o); box.append(row);
  }
  if (p.can.mark_ready) { const row = el('div', 'er-actions'); const b = el('button', 'primary', 'Mark ready for review'); b.type = 'button'; b.dataset.publish = 'mark_ready';
    b.onclick = () => { if (!confirm('Mark pull request #' + p.pr.number + ' ready for review?')) return; send({action: 'mark_ready'}, [b]); };
    row.append(b); box.append(row); }
  if (p.can.merge) {
    const row = el('div', 'er-actions'); const method = el('select'); method.dataset.part = 'entry-run-publish-method'; method.setAttribute('aria-label', 'Merge method');
    for (const m of p.methods || []) { const opt = el('option', null, m.words); opt.value = m.id; method.append(opt); }
    const look = el('button', 'ghost', 'Can it be merged?'); look.type = 'button'; look.dataset.publish = 'preconditions';
    const merge = el('button', 'primary', 'Merge'); merge.type = 'button'; merge.dataset.publish = 'merge'; merge.disabled = true;
    const pre = el('ul', 'er-pre'); pre.dataset.part = 'entry-run-publish-preconditions';
    const del = el('label'); const delBox = el('input'); delBox.type = 'checkbox'; del.append(delBox, ' Delete the branch after merging');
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
          const l = el('label'); l.append(c, ' I accept that GitHub does not show this'); li.append(' ', l); }
        if (r.ok === false || (r.ok === null && (!r.unknown || r.name === 'conflicts'))) ok = false;
        pre.append(li);
      }
      merge.disabled = !ok || rows.some(x => x.ok === null && x.unknown && x.name !== 'conflicts');
    };
    merge.onclick = () => { if (!confirm('Merge pull request #' + p.pr.number + ' into its base on GitHub (' + method.options[method.selectedIndex].text + ')?')) return;
      send({action: 'merge', method: method.value, head: p.final_commit, acknowledge_unknown: acks, delete_branch: delBox.checked}, [look, merge]); };
    row.append(method, look, merge); box.append(row, del, pre);
  }
  box.append(say);
}
