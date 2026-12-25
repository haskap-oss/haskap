// harness/ui/page/race.js
// Purpose: A step two agents try at the same time (harness.host.race, harness.ui.race_view) on the page: the
//   line on its plan's card; and in a run the two attempts under their step, each with where it stands, what
//   Haskap's checks said of it, what it changed (its diff in a pop-up) and, for the one whose work did not
//   go on, taking it instead ("Go back to here" with that attempt: page/go_back.js).
// Used by: page/plan.js (a step of the plan), page/conversation_run.js (the Steps list, step names and the
//   graph's buttons), page/activity_panel.js (who a line is of). Reads GET
//   /api/entry-runs/<id>/change?step=&attempt=.

const RACE_CSS = `
.race{margin:-4px 2px 10px 32px;display:grid;gap:6px;min-width:0;font-size:13.5px}[dir=rtl] .race{margin:-4px 32px 10px 2px}
.race-why{margin:0;color:var(--dim);overflow-wrap:anywhere}
.race-two{margin:0;padding:0;list-style:none;display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px}
.race-one{display:grid;align-content:start;gap:4px;min-width:0;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:8px 10px}
.race-one[data-won=true]{border-color:var(--accent)}.race-one[data-kept=true]{border-style:dashed}
.race-head{display:flex;align-items:center;gap:7px;min-width:0}.race-head > span:last-child{overflow-wrap:anywhere;min-width:0;font-weight:600}
.race-one[data-kept=true] .race-head > span:last-child{color:var(--dim)}
.race-line{color:var(--dim);font-size:13px;overflow-wrap:anywhere}
.race-acts{display:flex;flex-wrap:wrap;gap:4px 12px}
`;
(() => { const s = document.createElement('style'); s.id = 'race-css'; s.textContent = RACE_CSS; document.head.append(s); })();

// Returns: {attempt, stage (its step's), step (the id of the step node does)} of the attempt at a step of run view v that
// node is, or is on the team of; null for any other node.
function raceIn(v, node){
  for (const stage of (v && v.stages) || []) for (const attempt of (stage.race && stage.race.attempts) || []) {
    const step = attempt.node === node ? stage.id : (attempt.team || {})[node];
    if (step) return {attempt, stage, step};
  }
  return null;
}
// Returns: the attempt itself that node is ({...attempt, stage}); null for any other node.
function raceAttempt(v, node){ const x = raceIn(v, node); return x && x.attempt.node === node ? {...x.attempt, stage: x.stage} : null; }
// Returns: the id of the step of run view v that node is, or does in an attempt.
const raceStepOf = (v, node) => (raceIn(v, node) || {step: node}).step;

// Returns: the line of plan step st that says who tries it, for its plan's card.
function racePlanLine(st){
  const n = st.race.names || [], d = el('div', 'plan-credit', n.length === 2
    ? T('Two agents try this step at the same time: {a} and {b}. Haskap’s checks help pick whose work goes on. It costs about twice as much.', {a: n[0], b: n[1]})
    : T('Two agents try this step at the same time, and Haskap’s checks help pick whose work goes on. It costs about twice as much.'));
  d.dataset.part = 'plan-step-race'; return d;
}

// Opens what attempt a ({step, id, name, visit}) at a step of run rid changed, as a diff.
const raceSee = (rid, a) => erOpenDiff(rid, {name: a.name, attempt: a}, {entry_name: T('Its attempt at this step')});

// Returns: the two attempts at step s of run me (its crRun), as they stand: why one's work went on, and for
// each its agent, where it stands and what can be done with it.
function raceBox(me, s){
  const r = s.race, box = el('div', 'race'), two = el('ul', 'race-two'); box.dataset.part = 'run-race'; box.dataset.state = r.state;
  // (While both work, the step's own line says that two agents try it.)
  if (r.words || r.said && r.state !== 'working') { const p = el('p', 'race-why', r.words || r.said); p.dataset.part = 'run-race-why'; box.append(p); }
  for (const a of r.attempts) {
    const li = el('li', 'race-one'), head = el('div', 'race-head'); li.dataset.part = 'run-attempt'; li.dataset.attempt = a.id;
    if (r.state === 'decided' && r.winner) li.dataset[a.won ? 'won' : 'kept'] = 'true';
    head.append(window.HaskapStatus.icon(a.state || 'planned'), el('span', null, a.name)); li.append(head);
    const bad = (a.checks || []).filter(c => c.status === 'failed');
    const line = a.state === 'failed' ? T('Did not finish') + (a.detail ? ': ' + a.detail : '') : a.line || {working: T('Working'), waiting: T('Waiting'), stopped: T('Stopped')}[a.state] || '';
    if (line) li.append(el('div', 'race-line', line));
    if (r.state !== 'working' && bad.length) li.append(el('div', 'race-line', bad.map(c => c.name + ': ' + c.words).join('. ')));
    const at = {...a, step: s.id, visit: r.visit}, acts = el('div', 'race-acts');
    const add = (part, words, fn) => { const b = el('button', 'link small', words); b.type = 'button'; b.dataset.part = part; b.dataset.key = part + ':' + a.node; b.onclick = fn; acts.append(b); };
    if (a.patch) add('run-attempt-changes', T('See what it changed'), () => raceSee(me.rid, at));
    if (a.take && gbCan(me.v, s.id)) add('run-attempt-take', T('Take this one instead'), () => raceTake(me.rid, at, () => me.again()));
    if (acts.childNodes.length) li.append(acts);
    two.append(li);
  }
  box.append(two); return box;
}

// Asks before attempt a ({step, id, visit}) at a step of run rid is taken instead of the one whose work went on,
// and starts it; started(out) as gbOpen's.
const raceTake = (rid, a, started) => gbOpen(rid, a.step, a.visit || 0, started, a.id);
