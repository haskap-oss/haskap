// harness/ui/page/entry_run.js
// Purpose: The page of a run on the LangGraph host (#entryrun/<id>), of a catalog entry started
//   from its page or of a plan started from its Task Planner conversation: where it is (running,
//   waiting for you, paused, ended), where its steps run (this computer or a saved machine), the
//   decision it waits for (approve, ask for changes, reject), pause, resume and stop (a resume
//   may move the steps still to run to this computer or a saved machine every one of them can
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

// Draws the run page for run id, then reads it again while it runs, redrawing what changed.
async function renderEntryRun(id){
  const mine = renderSeq;
  $('#title').textContent = 'Run';
  const page = el('div', 'er-page'); page.dataset.part = 'entry-run'; page.dataset.run = id;
  $('#thread').append(page);
  const back = el('button', 'ghost back', '← Back to the catalog'); back.type = 'button'; back.onclick = () => open('catalog');
  const head = el('div'), stateBox = el('section', 'er-state'), results = el('section'), happened = el('section'), output = el('section');
  const checksBox = el('section', 'er-checks'); checksBox.dataset.part = 'entry-run-checks'; checksBox.hidden = true;
  const helpBox = el('section'); helpBox.dataset.part = 'entry-run-help'; helpBox.hidden = true;
  const publishBox = el('section', 'er-publish'); publishBox.dataset.part = 'entry-run-publish'; publishBox.hidden = true;
  stateBox.dataset.part = 'entry-run-state'; results.dataset.part = 'entry-run-results'; happened.dataset.part = 'entry-run-events';
  output.dataset.part = 'entry-run-output';
  page.append(back, head, helpBox, stateBox, publishBox, results, checksBox, happened, output);
  let lastKey = '', resultsKey = null, note = '';
  // Reads the run and redraws the parts whose content changed; schedules the next read while it
  // is under way (running, starting, or a process of this window still at work).
  const tick = async () => {
    if (mine !== renderSeq) return;
    let v;
    try { v = await api('/api/entry-runs/' + encodeURIComponent(id)); }
    catch (err) { if (err.message !== 'locked' && mine === renderSeq) { stateBox.textContent = ''; stateBox.append(el('div', 'problem', 'Could not read this run: ' + err.message)); setTimeout(tick, ENTRY_RUN_POLL * 3); } return; }
    if (mine !== renderSeq) return;
    if (v.error) { stateBox.textContent = ''; stateBox.append(el('div', 'problem', v.error)); return; }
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
    const finished = v.events.filter(x => x.event === 'adapter_finished').length;
    if (finished !== resultsKey) {
      resultsKey = finished; results.textContent = '';
      results.append(el('h3', null, 'Results'));
      if (finished) resultsPanel({run_id: id}, results);
      else results.append(el('p', 'dim', v.state === 'running' || v.state === 'starting' ? 'Its results appear here when it finishes.' : 'No results yet.'));
    }
    if (['running', 'starting'].includes(v.state) || v.busy) setTimeout(tick, ENTRY_RUN_POLL);
  };
  await tick();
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
    // Where the steps still to run go: this computer, or a saved machine every one can run on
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
