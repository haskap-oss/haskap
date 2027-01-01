// harness/ui/page/activity_panel.js
// Purpose: The Workspace panel's Activity tab (page/workspace_panel.js): what happened in a conversation and
//   its run as one story, oldest first as the chat reads, with nothing between the chat and the run: what
//   the person asked, each turn of Haskap's or a guest's that did something (harness.haskap_agents.activity),
//   the run's own moments (started, paused, decided: harness.ui.host_runs.events_of) and each of its
//   steps, round by round. Each is one line: its mark, who, what they did in a few words ("2 model requests ·
//   3 commands · 8 files") and when; pressed, it opens everything in it: a turn's steps as in the chat's
//   Timeline, or a step's model requests, tool calls, commands, files, Haskap checks and notes (its live
//   signals, harness.entries.signals). A step that failed says why. Filters: Commands (what was run, whole,
//   with what it printed, and what was refused and why: page/changes_panel.js chCommands), Searches (with
//   their results, what they cost, and the pages a browser opened), Model requests and Problems, each with
//   how many, and a search; one step of the run can be shown alone.
// Used by: page/workspace_panel.js (paDraw, paAsk), page/conversation_run.js (paReader: a run's live
//   signals, GET /api/entry-runs/<id>/live; paWords), page/changes_panel.js (paTime); the chat's
//   steps are drawn by page/new_planner.js (npTlStep, npTlSummary), searches and pages by page/entry_run.js
//   (erSearches, erPages).

const PA_CSS = `
.pa-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;position:sticky;top:-14px;z-index:2;margin:-14px 0 0;padding:14px 0 10px;background:var(--bg)}
.pa-bar[hidden],.pa-find[hidden]{display:none}
.pa-chip{min-height:30px;padding:0;margin-inline-end:10px;border:0;background:transparent;color:var(--dim);font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.pa-chip:hover{color:var(--ink)}
.pa-bar .pa-chip:hover:not(:disabled){background:transparent}.pa-chip[aria-pressed=true]{color:var(--ink);font-weight:600}
.pa-chip[data-filter=problems]{color:var(--st-failed)}
.pa-bar .pa-find:not([hidden]){margin-inline:auto 0;width:32px;min-height:30px;padding:0;display:grid;place-items:center}
.pa-bar .ws-fold-all{margin-inline-start:auto}.pa-bar:has(.ws-fold-all) .pa-find:not([hidden]){margin-inline-start:0}
.pa-find svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round}
.pa-bar input[type=search]{flex:1 1 100%;min-width:0}.pa-bar input[hidden]{display:none}
.pa-only{margin:0;font-size:13px}.pa-only[hidden]{display:none}
/* One line after another on one rail, from the first message through the run. */
.pa-list{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;min-width:0}.pa-list[hidden]{display:none}
.pa-story{list-style:none;margin:0;padding:0;min-width:0}
.pa-line{display:grid;grid-template-columns:22px minmax(0,1fr);gap:0 11px;position:relative;padding-bottom:12px;min-width:0}
.pa-line:not(:last-child)::before{content:"";position:absolute;inset-inline-start:10.5px;top:25px;bottom:1px;width:1px;background:var(--line)}
.pa-mark{width:22px;height:24px;display:grid;place-items:center}.pa-line .pa-mark .st-ic{width:19px;height:19px}.pa-mark .np-here-mark{width:21px;height:21px}
.pa-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));background:var(--bg);border:2px solid var(--dim);box-sizing:border-box}
.pa-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:0 10px;align-items:baseline;width:100%;min-height:24px;padding:1px 0;border:0;background:none;color:inherit;font:inherit;font-size:14px;text-align:start;border-radius:min(6px,var(--r-cap))}
button.pa-head{cursor:pointer}button.pa-head:hover{background:none}button.pa-head:hover .pa-name b{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--dim)}
.pa-name{min-width:0;overflow-wrap:anywhere}.pa-name b{font-weight:600}.pa-name .dim{margin-inline-start:3px}
.pa-line[data-kind=you] .pa-name{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.pa-when{color:var(--dim);font-size:12.5px;white-space:nowrap;font-variant-numeric:tabular-nums}
.pa-sum{grid-column:1 / -1;color:var(--dim);font-size:13px;overflow-wrap:anywhere}.pa-sum .bad{color:var(--st-failed)}
.pa-body{grid-column:2;min-width:0;display:grid;gap:8px}
.pa-why{margin:3px 0 0;color:var(--st-failed);font-size:13px;overflow-wrap:anywhere}
.pa-rows{list-style:none;margin:6px 0 2px;padding:0;display:grid;gap:7px;font-size:13px}
.pa-rows li{display:grid;grid-template-columns:40px 72px minmax(0,1fr);gap:8px;align-items:baseline}
.pa-rows time{color:var(--dim);font-variant-numeric:tabular-nums;font-size:12.5px}.pa-kind{color:var(--dim);overflow-wrap:anywhere}
.pa-text{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere;min-width:0}.pa-text{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}.pa-text .add{color:var(--st-completed)}.pa-text .del{color:var(--st-failed)}
.pa-rows li[data-bad] .pa-text{color:var(--st-failed)}
.pa-rows li[data-kind=run]{grid-template-columns:40px minmax(0,1fr)}.pa-rows li[data-kind=run] .pa-text{font-family:inherit;font-size:13px}
.pa-in{display:grid;gap:8px;min-width:0;margin-top:6px}.pa-in .np-rail{margin:0}.pa-in [data-part=np-term-open]{display:none}
.pa-more{justify-self:start}
@media (max-width:560px){.pa-rows li{grid-template-columns:40px minmax(0,1fr)}.pa-kind{display:none}.pa-chip{min-height:38px}.pa-bar .pa-find:not([hidden]){width:38px;min-height:38px}}
`;
(() => { const s = document.createElement('style'); s.id = 'activity-panel-css'; s.textContent = PA_CSS; document.head.append(s); })();

// How many rows an open line shows before "N earlier", and how many more each press shows.
const PA_ROWS = 20, PA_MORE = 100;
// How many lines the story shows, the latest, and how many more each press of "N earlier" shows.
const PA_LINES = 60;
// What is shown: {filter (all, commands, searches, model or problems), q (the search), find (whether its box shows),
// node and name (one step of the run alone), open (line key -> whether it is open, as the person left it), more
// (line key -> rows shown)}; whose it is in paOf; the filter asked for before it was drawn in
// paWant.
let paSt = {filter: 'all', q: '', find: false, node: '', name: '', open: {}, more: {}}, paOf = '', paWant = '';
const PA_FILTERS = [['all', T('Everything')], ['commands', T('Commands')], ['searches', T('Searches')], ['model', T('Model requests')], ['problems', T('Problems')]];
// A run's row by its signal's kind.
const PA_KIND = {model: T('Model'), tool: T('Tool'), command: T('Command'), file: T('File'), check: T('Check'), note: T('Note')};

// Sets what Activity shows as it is opened (o: {node, name}: one step alone; commands: only what was run;
// without, everything).
function paAsk(o){
  if (o.commands) paWant = 'commands';
  if (o.node || paSt.node) paSt = {...paSt, filter: 'all', q: '', find: false, node: o.node || '', name: o.name || ''};
}

// The live signals of run id, read with a cursor so only what is new is fetched. The last of them come first, with the few
// before them that the notes and each step's times are made of; all before them then come by themselves, a part at a time
// (loading: they are still to come), and are put in their place at once when they are whole. alive(): whether the run is still
// shown; whole(): they are all here. Returns {read() (resolves to {count, last (the last event's id), notes, same: nothing is new
// since the last read}), all (the events there are, oldest first), steps, notes, loading}.
function paReader(id, {alive, whole}){
  const me = {all: [], steps: {}, notes: [], cursor: '', loading: false}, path = '/api/entry-runs/' + encodeURIComponent(id) + '/live';
  let last = null, seen = null;
  const older = async (before, early) => {
    const parts = [];
    while (before && alive()) {
      const got = await api(path + '?before=' + encodeURIComponent(before)).catch(e => ({lost: e.message}));
      if (got.lost === 'locked') return;
      // (Not reached: asked again in a while, from where it was.)
      if (!got.events) { await new Promise(r => setTimeout(r, CR_POLL * 3)); continue; }
      parts.unshift(got.events); before = got.earlier;
    }
    if (before) return;
    me.all = [].concat(...parts, me.all.slice(early)); me.loading = false; whole();
  };
  me.read = async () => {
    let got; const was = last;
    do {
      got = last = await api(me.cursor ? asking(path + '?after=' + encodeURIComponent(me.cursor), path) : path + '?want=newest');
      if (!me.cursor && got.earlier) { me.all = got.early.slice(); me.loading = true; older(got.earlier, got.early.length); }
      me.cursor = got.next; me.steps = got.steps || {}; me.notes = got.notes || [];
      me.all.push(...(got.events || []));
    } while (got.more);
    const same = got === was && seen === me.all; seen = me.all;
    return {count: me.all.length, last: (me.all[me.all.length - 1] || {}).id, notes: me.notes, same};
  };
  return me;
}

// Returns: signal e of a run in a few words, as [words, class or ''] pieces: a file's path with its
// lines added and removed, a command that was let through as itself, anything else as it is said.
function paWords(e){
  if (e.kind === 'file' && e.path) return [[String(e.path).replace(/^(workspace|outputs)\//, ''), ''], ...(e.change === 'removed' ? [[T('Deleted'), 'del']] : []),
    ...(e.lines_added ? [['+' + e.lines_added, 'add']] : []), ...(e.lines_removed ? [['−' + e.lines_removed, 'del']] : [])];
  if (e.kind === 'command' && e.allowed !== false && e.command) return [[e.command, '']];
  return [[e.text || '', '']];
}

// Whether signal e of a run is a row of its step's. (A step's start and end, Haskap's own checks of the change
// and what was decided are said by the run's events, in words.)
const paRow = e => !['step', 'control'].includes(e.kind) && !(e.kind === 'check' && e.check === 'checks');
// Whether row e of a step went wrong.
const paBad = e => !!e.bad || (e.kind === 'command' && e.allowed === false) || (e.kind === 'model' && Number(e.status) >= 400)
  || (e.kind === 'check' && ['failed', 'blocked'].includes(e.verdict)) || (!e.event && /^Refused/.test(e.text || ''));
// Whether row r of a run's step (or, with chat, step r of a turn in the chat) is under filter f.
function paUnder(f, r, chat){
  if (f === 'all') return true;
  if (f === 'problems') return chat ? r.state === 'failed' || r.state === 'refused' : paBad(r);
  if (f === 'searches') return chat ? r.group === 'web' || r.kind === 'deep_research' : !!r.web;
  return !chat && r.kind === 'model';
}

// The time of day of epoch seconds s ("14:07").
function paTime(s){ const d = new Date(Number(s || 0) * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); }

// Returns: what run (its crRun) did by step and round, in the order they began: [{key, node, name, label, state,
// began, ended, at, why, now (in the round under way), rows (its signals and events, oldest first)}], and
// the run's own events and signals that are no step's: {steps, loose}.
function paRounds(run){
  const v = run.v, stages = v.stages || [], turns = (v.rounds || []).map(r => crSecs(r.at)).sort((a, b) => a - b), by = new Map(), loose = [];
  const of = (node, at) => {
    const n = turns.filter(t => t <= at).length, key = 'step:' + node + (n ? ':' + n : '');
    if (!by.has(key)) by.set(key, {key, node, now: n === turns.length, rows: [], began: 0, ended: 0, state: ''});
    return by.get(key);
  };
  const failed = new Set();
  for (const e of run.act.all) {
    const at = crSecs(e.at);
    if (e.kind === 'check' && e.check === 'checks' && e.verdict !== 'passed') failed.add(e.node + at);
    if (e.kind === 'step' && e.node) { const g = of(e.node, at); if (e.state === 'working') { g.began = g.began || at; g.ended = 0; g.state = 'running'; } else { g.ended = at; g.state = e.state; } }
    else if (paRow(e)) { if (e.node) of(e.node, at).rows.push(e); else loose.push(e); }
  }
  for (const x of v.events || []) {
    const r = {...x, event: x.event || 'run'}, at = crSecs(x.at);
    if (x.node && stages.some(s => s.id === raceStepOf(v, x.node))) { if (failed.has(x.node + at)) r.bad = true; of(x.node, at).rows.push(r); } else loose.push(r);
  }
  // (A step that failed before it did anything is said all the same.)
  for (const s of stages) if (s.state === 'failed' && ![...by.values()].some(g => g.node === s.id && g.now)) of(s.id, crSecs(s.ended) || crSecs(s.began) || Date.now() / 1000);
  for (const g of by.values()) {
    const s = stages.find(x => x.id === g.node) || {}, fl = v.failure && v.failure.node === g.node ? v.failure : null;
    g.rows.sort((a, b) => crSecs(a.at) - crSecs(b.at));
    // (One of two attempts at a step: its agent, and the step it tries.)
    const at = raceAttempt(v, g.node);
    [g.name, g.label] = s.id ? crStageHead(v, s) : at ? [at.name, crStageHead(v, at.stage)[0]] : [crStepName(v, g.node), ''];
    if (g.now && s.state) { g.state = s.state; g.ended = g.ended || crSecs(s.ended); }
    g.state = {working: 'running', blocked: 'failed'}[g.state] || g.state || 'completed';
    g.why = g.now && s.state === 'failed' ? sentence((fl && fl.reason) || s.detail) : '';
    g.at = g.began || crSecs((g.rows[0] || {}).at) || crSecs(s.began) || crSecs(s.ended) || Date.now() / 1000;
  }
  return {steps: [...by.values()].sort((a, b) => a.at - b.at), loose};
}

// Returns: what rows (a step's) come to, in words: ["2 model requests", "3 commands", "8 files"].
function paCounts(rows){
  const of = k => rows.filter(r => r.kind === k), n = of('model').length, c = of('command').length || rows.filter(r => r.kind === 'tool' && r.command).length;
  const f = new Set(of('file').map(r => r.path)).size, w = rows.filter(r => r.web).length, k = of('check').length, m = of('note').length;
  return [n && plural(n, T('{n} model request', {n}), T('{n} model requests', {n})), c && plural(c, T('{n} command', {n: c}), T('{n} commands', {n: c})),
    f && plural(f, T('{n} file', {n: f}), T('{n} files', {n: f})), w && plural(w, T('{n} web lookup', {n: w}), T('{n} web lookups', {n: w})),
    k && plural(k, T('{n} Haskap check', {n: k}), T('{n} Haskap checks', {n: k})), m && plural(m, T('{n} note', {n: m}), T('{n} notes', {n: m}))].filter(Boolean);
}

// Returns: the lines of on ({cid, v, run}: page/workspace_panel.js), oldest first: what the person said {key,
// you, at}, a turn {key, turn, at, rows (its steps)}, a step of the run (paRounds), a moment of the run
// {key, text, at}.
function paLines(on){
  const out = [];
  for (const m of on.v.messages || []) if (m.who === 'person' && m.at && String(m.text || '').trim()) out.push({key: 'you:' + m.at, you: String(m.text).trim(), at: crSecs(m.at), rows: []});
  for (const t of (on.v.activity || {}).turns || []) if ((t.actions || []).length)
    out.push({key: 'turn:' + (t.id || t.t0), turn: t, at: Number(t.t0 || 0), rows: npTlCorrected(t.actions)});
  if (on.run && on.run.v) {
    const {steps, loose} = paRounds(on.run), mine = [...steps], begun = (on.v.runs || []).find(r => r && r.run_id === on.run.rid);
    let started = false;
    loose.forEach((e, i) => { mine.push({key: 'run:' + i + e.at, text: e.event === 'host_started' && !started ? T('Run started') : e.text, event: e.event, at: crSecs(e.at), rows: [], kind: e.kind, web: e.web, bad: paBad(e)}); started = started || e.event === 'host_started'; });
    // (Each change to its plan, as the version it made.)
    for (const x of on.run.v.versions || []) if (x.change) mine.push({key: 'version:' + x.version, text: T('Plan version {n}: {what}', {n: x.version, what: crVersionWords(x)}), event: 'plan_version', at: crSecs(x.change.decided_at), rows: []});
    // (Never before the chat started it, whatever clock its records were written by.)
    const from = begun ? crSecs(begun.at) : 0;
    for (const x of mine.sort((a, b) => a.at - b.at)) out.push({...x, by: Math.max(x.at, from)});
  }
  const by = x => x.by || x.at;
  return out.map((x, i) => [x, i]).sort((a, b) => by(a[0]) - by(b[0]) || a[1] - b[1]).map(x => x[0]);
}

// Draws Activity in box for on ({cid, v (the conversation's view), run (the run shown's crRun, or null)}),
// again only when what it shows changed; its search and the keyboard's place are kept.
function paDraw(box, on){
  const of = (on.cid || '') + '|' + (on.run ? on.run.rid : '');
  if (paOf.split('|')[0] !== on.cid) paSt = {filter: 'all', q: '', find: false, node: paSt.node, name: paSt.name, open: {}, more: {}};
  paOf = of;
  if (paWant) { paSt = {...paSt, filter: paWant, q: '', find: false, node: '', name: ''}; paWant = ''; }
  if (!box.pa) {
    const bar = el('div', 'pa-bar'); bar.dataset.part = 'activity-filters';
    const chips = el('span'); chips.style.display = 'contents';
    const find = el('button', 'pa-chip pa-find'); find.type = 'button'; find.dataset.part = 'activity-find'; find.setAttribute('aria-label', T('Search activity')); find.title = T('Search activity');
    find.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6"/><path d="m15 15 5 5"/></svg>';
    const q = el('input'); q.type = 'search'; q.placeholder = T('Search activity'); q.setAttribute('aria-label', T('Search activity')); q.dataset.part = 'activity-search';
    const only = el('p', 'pa-only'); only.dataset.part = 'activity-only';
    const est = el('p', 'dim er-totals'); est.dataset.part = 'estimate-actual'; est.hidden = true;
    const list = el('div', 'pa-list'), cmds = el('div', 'pa-list'); list.dataset.part = 'activity-list'; cmds.dataset.part = 'activity-commands';
    bar.append(chips, find, q); box.append(bar, only, est, list, cmds);
    box.pa = {bar, chips, find, q, only, est, list, cmds, sig: ''};
  }
  const b = box.pa, st = paSt, rv = on.run && on.run.v;
  const again = () => { b.sig = ''; paDraw(box, on); };
  const lines = paLines(on), n = {all: 0, commands: chCount(on, lines), searches: 0, model: 0, problems: 0}, text = st.q.trim().toLowerCase();
  for (const g of lines) { n.all += g.rows.length || 1; for (const k of ['searches', 'model', 'problems']) n[k] += g.rows.filter(r => paUnder(k, r, !!g.turn)).length + (g.text && paUnder(k, g) ? 1 : 0); if (g.why && !g.rows.some(paBad)) n.problems += 1; }
  // (The run's searches and pages are listed with what they found.)
  if (rv) n.searches += (rv.searches || []).length + (rv.browser || []).length - on.run.act.all.filter(e => e.web).length;
  const loading = !!on.run && on.run.act.loading;
  const sig = JSON.stringify([of, st, loading, lines.map(g => [g.key, g.state, g.rows.length, g.ended, g.why, g.turn]), n, rv && [rv.searches, rv.browser, rv.estimate, rv.state]]);
  const only = st.filter === 'commands', commands = () => chCommands(b.cmds, on, lines, {text, node: st.node, bar: b.chips});
  if (b.sig === sig) { if (only) commands(); return; }
  b.sig = sig; b.list.hidden = only; b.cmds.hidden = !only;
  b.find.hidden = !lines.length; b.find.setAttribute('aria-expanded', String(st.find)); b.q.hidden = !st.find; if (b.q.value !== st.q) b.q.value = st.q;
  b.find.onclick = () => { st.find = !st.find; st.q = ''; again(); if (st.find) b.q.focus(); };
  b.q.oninput = () => { st.q = b.q.value; again(); };
  // The filters there is something under (the one chosen stays); none when there is only Everything.
  const kinds = PA_FILTERS.filter(([k]) => k === 'all' || n[k] > 0 || st.filter === k), had = document.activeElement, focus = had && box.contains(had) ? had.dataset.key : '';
  b.chips.textContent = '';
  if (kinds.length > 1) for (const [k, words] of kinds) {
    const c = el('button', 'pa-chip', k === 'all' ? words : words + ' ' + n[k]); c.type = 'button'; c.dataset.filter = k; c.dataset.key = 'f:' + k; c.setAttribute('aria-pressed', String(st.filter === k));
    // (Commands read as a terminal does: from its end.)
    c.onclick = () => { st.filter = k; again(); if (k === 'commands' && wsPanel) wsPanel.body.scrollTop = wsPanel.body.scrollHeight; }; b.chips.append(c);
  }
  b.bar.hidden = b.find.hidden && !b.chips.childElementCount;
  b.only.textContent = ''; b.only.hidden = !st.node;
  if (st.node) { const all = el('button', 'link small', T('Show everything')); all.type = 'button'; all.dataset.part = 'activity-all'; all.dataset.key = 'all'; all.onclick = () => { st.node = st.name = ''; again(); };
    b.only.append((st.name ? T('Showing {name} only.', {name: st.name}) : T('Showing one step only.')) + ' ', all); }
  if (rv) entryRunEstimate(b.est, rv); else b.est.hidden = true;
  b.list.textContent = '';
  const story = el('ol', 'pa-story');
  if (st.filter === 'searches' && rv && !st.node) for (const x of [erSearches(rv), erPages(rv)]) if (x && (!text || x.textContent.toLowerCase().includes(text))) b.list.append(x);
  const refocus = () => { const f = focus && [...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (f) f.focus({preventScroll: true}); };
  if (only) { b.cmds.chSig = ''; commands(); refocus(); return; }
  // (Found from the latest back, so a long story is drawn only as far as it is shown.)
  const most = st.filter !== 'all' || text ? Infinity : st.more.story || PA_LINES, under = lines.filter(g => !(st.node && g.node !== st.node && !(rv && raceStepOf(rv, g.node) === st.node)) && !(st.filter === 'searches' && !g.turn && !st.node));
  let i = under.length;
  while (i > 0 && story.childElementCount < most) { const x = paLine(under[--i], on, text, again); if (x) story.prepend(x); }
  if (i > 0) { const e = el('button', 'link small pa-more', T('{n} earlier', {n: i})); e.type = 'button'; e.dataset.part = 'activity-earlier'; e.dataset.key = 'm:story';
    e.onclick = () => wsMoreAbove(() => { st.more.story = most + PA_LINES; again(); }); b.list.append(e); }
  // Everything opened or folded at once (what a filter or a search found is open as it is).
  const opens = st.filter === 'all' && !text ? under.slice(i).filter(g => g.rows.length) : [];
  if (opens.length > 1) { const isOpen = g => st.open[g.key] == null ? !!st.node : st.open[g.key], every = opens.every(isOpen), a = el('button', 'link small ws-fold-all', every ? T('Collapse all') : T('Expand all'));
    a.type = 'button'; a.dataset.part = 'fold-all'; a.dataset.key = 'fold-all'; a.onclick = () => { for (const g of opens) st.open[g.key] = !every; again(); }; b.chips.append(a); }
  // (What it did before that is on its way: its counts are not whole yet, and it can hold what is looked for.)
  if (loading) { const w = uiWorkingLine('p', T('Loading…')); w.dataset.part = 'activity-loading'; b.list.append(w); }
  if (story.childElementCount) b.list.append(story);
  if (!b.list.childElementCount) b.list.append(el('p', 'ws-facts', lines.length ? T('Nothing here matches.') : T('Nothing yet. Each call Haskap or a guest makes is listed here as it runs.')));
  refocus();
}

// Returns: line g of on as it is shown under the filter and the search text, or null when none of it is;
// again() draws Activity anew. Under a filter or a search the rows that match show by themselves.
function paLine(g, on, text, again){
  const st = paSt, f = st.filter, name = g.you ? T('You') : g.turn ? g.turn.name || 'Haskap' : g.text || g.name;
  let rows = f === 'all' ? g.rows : g.rows.filter(r => paUnder(f, r, !!g.turn));
  const words = r => g.turn ? [r.target, r.meta, r.why, r.kind, r.name].join(' ') : (r.text || '') + ' ' + (PA_KIND[r.kind] || '');
  const titled = !!text && [name, g.label, g.you, g.why].join(' ').toLowerCase().includes(text);
  if (text && !titled) rows = rows.filter(r => words(r).toLowerCase().includes(text));
  if (text && !titled && !rows.length) return null;
  if (f !== 'all' && !rows.length && !(f === 'problems' && g.why) && !(g.text && paUnder(f, g))) return null;
  const opens = rows.length > 0, forced = f !== 'all' || (!!text && !titled), open = opens && (forced || (st.open[g.key] == null ? !!st.node : st.open[g.key]));
  const li = el('li', 'pa-line'); li.dataset.part = 'activity-line'; li.dataset.line = g.key; li.dataset.kind = g.you ? 'you' : g.turn ? 'turn' : g.node ? 'step' : 'run'; if (g.node) li.dataset.node = g.node; if (g.event) li.dataset.event = g.event;
  const mark = el('span', 'pa-mark'), live = g.turn ? g.turn.state === 'working' : g.state === 'running';
  mark.append(g.turn ? npHereMark({id: g.turn.who || 'haskap', name}, on.v) : g.you ? npHereMark({id: 'you', name}, on.v) : g.node ? window.HaskapStatus.icon(g.state) : el('span', 'pa-dot'));
  const head = el(opens && !forced ? 'button' : 'div', 'pa-head'), title = el('span', 'pa-name'), when = el('span', 'pa-when'), sum = el('span', 'pa-sum');
  if (opens && !forced) { head.type = 'button'; head.dataset.part = 'activity-open'; head.dataset.key = 'o:' + g.key; head.setAttribute('aria-expanded', String(open)); head.onclick = () => { st.open[g.key] = !open; again(); }; }
  if (g.text) { title.textContent = g.text; if (g.bad) title.classList.add('pa-why'); } else title.append(el('b', null, name));
  if (g.you) title.append(' ', el('span', 'dim', g.you.slice(0, 300))); else if (g.label) title.append(' ', el('span', 'dim', g.label));
  if (live) when.append(npTimer(g.turn ? g.turn.t0 : g.began || g.at)); else { when.textContent = paTime(g.at); when.title = whenText(new Date(g.at * 1000).toISOString()); }
  const bad = g.rows.filter(r => paUnder('problems', r, !!g.turn)).length, took = !g.turn && !live && g.began && g.ended ? crDur(g.ended - g.began) : '';
  const said = g.turn ? [npTlSummary(g.rows)] : g.node ? [...paCounts(g.rows), took] : [];
  if (g.state === 'waiting') said.unshift(T('Waiting for you'));
  sum.textContent = said.filter(Boolean).join(' · ');
  if (bad) { const p = el('span', 'bad', plural(bad, T('{n} problem', {n: bad}), T('{n} problems', {n: bad}))); p.dataset.part = 'activity-bad'; if (sum.textContent) sum.append(' · '); sum.append(p); }
  head.append(title, when); if (sum.textContent) head.append(sum);
  const body = el('div', 'pa-body'); body.append(head);
  if (g.why) { const p = el('p', 'pa-why', g.why); p.dataset.part = 'activity-why'; body.append(p); }
  if (open) {
    const most = st.more[g.key] || PA_ROWS, shown = rows.slice(-most), left = rows.length - shown.length;
    if (left > 0) { const b = el('button', 'link small pa-more', T('{n} earlier', {n: left})); b.type = 'button'; b.dataset.part = 'activity-more'; b.dataset.key = 'm:' + g.key;
      b.onclick = () => { st.more[g.key] = most + PA_MORE; again(); }; body.append(b); }
    if (g.turn) { const into = el('div', 'pa-in'), ol = el('ol', 'np-rail'); ol.setAttribute('aria-label', name); for (const a of shown) ol.append(npTlStep(a, {cid: on.cid, key: on.cid + ':ws:'})); into.append(ol); body.append(into); }
    else { const ul = el('ul', 'pa-rows'); for (const r of shown) ul.append(paRowOf(r)); body.append(ul); }
  }
  li.append(mark, body); return li;
}

// Returns: row r of a step (a signal, or an event of the run's about it) as a list item.
function paRowOf(r){
  const li = el('li'), t = el('time', null, paTime(crSecs(r.at))); t.dateTime = r.at; t.title = whenText(r.at);
  li.dataset.kind = r.event ? 'run' : r.kind; if (r.event) li.dataset.event = r.event; if (r.id) li.dataset.id = r.id; if (paBad(r)) li.dataset.bad = '1';
  const text = el('span', 'pa-text'); text.title = r.text;
  for (const [w, cls] of r.event ? [[r.text, '']] : paWords(r)) text.append(...(text.childNodes.length ? [' '] : []), cls ? el('span', cls, w) : w);
  li.append(t, ...(r.event ? [] : [el('span', 'pa-kind', PA_KIND[r.kind] || r.kind)]), text); return li;
}
