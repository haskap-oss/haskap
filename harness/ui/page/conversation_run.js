// harness/ui/page/conversation_run.js
// Purpose: A run lives in the conversation it was started from. How it is doing is said by the Workspace
//   button in the page's top bar (page/workspace_panel.js; crFace: its words and mark), which opens the
//   panel beside the chat. Its Workflow tab is here: where the run is, how long, what it spent of its
//   limit, with Pause, Stop or Resume as the run allows; while it runs, the addresses its entries expose
//   to this computer, with Copy, and its live previews, each with Open; why it failed, with what can be
//   done; then its steps in order, Haskap's checks and your decision among them, each with its state's
//   mark, its model, its time, what it is doing now and what it made, or the same as a live graph
//   (Graph or Text, as the person looks at workflows: page/workflow_view.js). The run's progress
//   is also quiet one-line notes among the messages ("✓ gitleaks finished · 40 s"), with a divider where
//   it started and one for each later round ("Round 2": Ask for changes, a Fix it, or a new run of the
//   plan); where the run is now and what you can do is Haskap's last card, one per scenario, and the
//   finish card that follows its pull request (page/run_cards.js crCard); what Haskap showed (a
//   deliverable in its own viewer, with Open in Deliverables) and proposed (a change to the running plan, with
//   Apply and Not now) is drawn beneath its reply. A run started from an entry's page, with no
//   conversation, has a page of its own made of the same parts (page/entry_run.js renderEntryRun).
// Used by: page/new_planner.js (renderAgentConversation: crDraw, crAskPages, crOpenPanel),
//   page/workspace_panel.js (crFace; a run's workflow and made; crStop), page/activity_panel.js (a run's act and
//   v), page/entry_run.js (renderEntryRun: crRun, crNotes; erStatus: crStatus), page/plan.js (Open the
//   run: crOpenPanel), page/voice_call.js; reads GET /api/entry-runs/<id> and its live, deliverables,
//   change, graph and proposal (harness.ui.host_runs), and POSTs its pause, resume, stop, answer and
//   proposal; the card's presses go through page/run_cards.js.

const CONV_RUN_CSS = `
/* Where a run is: its state's mark and words, its facts, and what can be pressed. */
.cr-status{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;min-width:0;font-size:14px}
.cr-status .cr-what{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;min-width:0;flex:1 1 220px}
.cr-status .cr-what .st-ic{width:20px;height:20px}
.cr-status .cr-facts{color:var(--dim);overflow-wrap:anywhere;min-width:0;font-variant-numeric:tabular-nums}
.cr-status .cr-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center}.cr-status .cr-acts button{min-height:32px}
.cr-said:empty{display:none}.cr-said{font-size:13px;color:var(--dim);flex-basis:100%}
.cr-damaged{margin:0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.cr-live{flex-basis:100%;display:grid;gap:6px;min-width:0}
.cr-live-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;min-width:0}
.cr-live-row code{font-size:13px;overflow-wrap:anywhere;padding:1px 6px;border-radius:min(6px,var(--r-cap));background:var(--panel);border:1px solid var(--line-soft)}
.cr-live-row .dim{font-size:12.5px;flex-basis:100%}
.cr-live-acts{display:flex;flex-wrap:wrap;gap:6px}
/* Why it failed. */
.cr-why{display:grid;gap:8px;padding:12px;border:1px solid color-mix(in srgb,var(--st-failed) 50%,var(--line));border-radius:min(12px,var(--r-cap));background:color-mix(in srgb,var(--st-failed) 10%,var(--raised))}
.cr-why[hidden]{display:none}.cr-why[data-past="1"]{border-color:var(--line);background:var(--raised)}
/* On the step that failed: its reason and what can be done, beside a bar in its colour. */
.cr-steps .cr-why{margin:0 2px 14px 32px;padding:2px 0 2px 14px;border:0;border-inline-start:3px solid var(--st-failed);border-radius:0;background:none}[dir=rtl] .cr-steps .cr-why{margin:0 32px 14px 2px;padding:2px 14px 2px 0}
.cr-steps .cr-why [data-part=needs-you] > b{display:none}.cr-steps .cr-why .rc-acts{gap:6px 14px}.cr-steps .cr-why .rc-acts > .ghost{border:0;background:none;padding:0;color:var(--link);font-weight:400}.cr-steps .cr-why .rc-acts > .ghost:hover{text-decoration:underline;text-underline-offset:3px}.cr-why p{margin:0;overflow-wrap:anywhere}
/* Its steps. */
.cr-progress{display:grid;gap:14px;min-width:0}
.cr-steps{list-style:none;margin:0;padding:0}.cr-steps[hidden]{display:none}
/* Steps beside each other or an agent's team: under their heading, where a step's words begin. */
.cr-steps > .wf-group{padding:8px 2px 12px 32px}[dir=rtl] .cr-steps > .wf-group{padding:8px 32px 12px 2px}.cr-steps .wf-routes .wf-group{padding-inline-start:0}
/* One line from the first step to the last, the part that is done in the colour of done. */
.cr-steps > li{position:relative}.cr-steps > [data-part=run-step]:not(:last-child)::before{content:"";position:absolute;inset-inline-start:10px;top:33px;bottom:-9px;width:2px;border-radius:1px;background:var(--line)}.cr-steps > li[data-state=completed]:not(:last-child)::before{background:var(--st-completed)}
.cr-steps > li[data-state=not_reached] .cr-step,.cr-steps > li[data-state=skipped] .cr-step{color:var(--dim)}
.cr-step{display:grid;grid-template-columns:20px minmax(0,1fr) auto 14px;gap:1px 12px;width:100%;padding:10px 2px;border:0;background:none;color:inherit;font:inherit;text-align:start;align-items:start;min-height:0;border-radius:min(8px,var(--r-cap))}
button.cr-step{cursor:pointer}button.cr-step:hover{background:var(--panel)}
.cr-steps .cr-step .st-ic{width:18px;height:18px;margin-top:2px}
.cr-step-name{font-weight:600;overflow-wrap:anywhere;min-width:0}.cr-steps li[data-state=planned] .cr-step-name,.cr-steps li[data-state=not_reached] .cr-step-name,.cr-steps li[data-state=skipped] .cr-step-name{font-weight:500}
.cr-step-when{color:var(--dim);font-size:13px;font-variant-numeric:tabular-nums;white-space:nowrap}.cr-step-when .np-tl-timer{font-size:13px}
.cr-step > .ui-chev{margin-top:4px;color:var(--dim)}
.cr-step-asked{display:grid;gap:8px;justify-items:start;margin:0 2px 12px 32px;padding:10px 12px;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));background:var(--raised);font-size:13.5px;min-width:0;overflow-wrap:anywhere}[dir=rtl] .cr-step-asked{margin:0 32px 12px 2px}.cr-step-asked .md{min-width:0;max-width:100%}.cr-step-asked .md > :first-child{margin-top:0}.cr-step-asked .md > :last-child{margin-bottom:0}
.cr-steps > .cr-then{padding:11px 2px 4px 32px;color:var(--dim);font-size:13px}[dir=rtl] .cr-steps > .cr-then{padding:11px 32px 4px 2px}
.cr-step-model{grid-column:2 / -1;color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.cr-step-made{display:flex;flex-wrap:wrap;gap:6px;padding:0 2px 11px 32px}[dir=rtl] .cr-step-made{padding:0 32px 11px 2px}
.cr-made{display:inline-flex;align-items:center;gap:6px;min-height:24px;padding:0;margin-inline-end:8px;border:0;background:none;color:var(--link);font:inherit;font-size:13px;cursor:pointer;max-width:100%;overflow-wrap:anywhere;text-align:start}
.cr-made:hover{background:none;text-decoration:underline;text-underline-offset:3px}.cr-made .add{color:var(--st-completed)}.cr-made .del{color:var(--st-failed)}
.cr-versions{font-size:13px;min-width:0}.cr-versions[hidden]{display:none}.cr-versions summary{cursor:pointer;color:var(--dim);font-variant-numeric:tabular-nums}.cr-versions summary:hover{color:var(--ink)}
.cr-versions ol{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-direction:column;gap:8px}.cr-versions li{overflow-wrap:anywhere;border-inline-start:2px solid var(--line);padding-inline-start:10px}
.cr-on-map{margin:10px 0 0;font-size:13px}.cr-on-map[hidden]{display:none}
.cr-was{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;font-size:13px;margin:0 0 8px}
.cr-view{display:flex;gap:6px;align-items:center;margin-bottom:4px}.cr-view .ws-fold-all{margin-inline-start:auto}.cr-view .ws-fold-all[hidden]{display:none}
.cr-step-what{grid-column:2 / -1;color:var(--dim);font-size:13px;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow-wrap:anywhere}
.cr-step-moved{-webkit-line-clamp:4}
.cr-steps li[data-state=failed] .cr-step-what:not(.cr-step-moved){color:var(--st-failed);-webkit-line-clamp:4}
.cr-side-body .er-graph{max-height:min(calc(100dvh - 250px),760px)}
.cr-graph[hidden]{display:none}
@media (max-width:860px){.cr-made{min-height:38px}.cr-side-body .er-graph{max-height:min(calc(100dvh - 200px),680px)}}
/* A run's notes and its dividers look as the chat's (new_planner.js .np-quiet, .np-notice). */
.cr-note{margin:0;text-align:center;color:var(--dim);font-size:12.5px;line-height:1.5;overflow-wrap:anywhere}
.cr-note[data-tone=bad]{color:var(--st-failed)}.cr-note[data-tone=live]{color:var(--link)}
.cr-divider{display:flex;align-items:center;gap:12px;margin:6px 0;color:var(--dim);font-size:12.5px;text-align:center}
.cr-divider::before,.cr-divider::after{content:'';flex:1;height:1px;background:var(--line)}
.cr-card{border:1px solid var(--line);border-radius:min(10px,var(--r-cap));background:var(--raised);overflow:hidden;margin-top:8px;min-width:0}
.cr-card-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;padding:8px 12px;border-bottom:1px solid var(--line-soft);background:var(--panel)}
.cr-card-head .dim{font-size:12.5px}.cr-card-head .cr-open{margin-inline-start:auto;font-size:13px}
.cr-card-body{padding:10px 12px;max-height:440px;overflow:auto;min-width:0}
.cr-card-body .res-card{border:0;padding:0;background:none}.cr-card-body .res-card > .res-head{display:none}
.cr-prop{border:1px solid var(--line);border-radius:min(10px,var(--r-cap));background:var(--raised);padding:10px 12px;display:grid;gap:6px;margin-top:8px}
.cr-prop .cr-prop-changes{margin:0;padding-inline-start:18px;display:grid;gap:3px;overflow-wrap:anywhere}
.cr-prop .cr-prop-acts{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.cr-prop[data-status=approved]{border-color:var(--st-completed)}
`;
(() => { const s = document.createElement('style'); s.id = 'conversation-run-css'; s.textContent = CONV_RUN_CSS; document.head.append(s); })();

// How often a run under way is read again, in milliseconds; and one whose pull request Haskap
// watches (the finish card's stages that can still change).
const CR_POLL = 2000, CR_POLL_PR = 4000;
const CR_WATCHED = ['approving', 'opening', 'open', 'draft', 'review', 'before', 'ready', 'failed', 'changes', 'conflict', 'fixing'];
// Each conversation's run parts, by conversation id: {cid, live (the latest run's crRun), past
// (rid -> {v, events, proposals}), page, msgs, state (Haskap's card's holder), want (a panel to open)}.
const crConvs = new Map();

// Returns: An ISO time or epoch seconds as epoch seconds (0 when it cannot be read).
function crSecs(t){
  if (typeof t === 'number') return t;
  const d = Date.parse(t || ''); return isNaN(d) ? 0 : d / 1000;
}

// Returns: A duration of s seconds in words: "40 s", "4 min", "1 h 5 min".
function crDur(s){
  s = Math.max(0, Math.round(s));
  if (s < 60) return T('{n} s', {n: s});
  const m = Math.round(s / 60); if (m < 60) return T('{n} min', {n: m});
  return m % 60 ? T('{h} h {m} min', {h: Math.floor(m / 60), m: m % 60}) : T('{h} h', {h: Math.floor(m / 60)});
}

// Returns: A model reference as it is said ("claude-code/claude-opus-5-5" -> "claude-opus-5-5").
function crModel(ref){ return String(ref || '').split('/').pop(); }

// Returns: The name a run's step (node id) is said by: its entry or agent, Haskap's own check by
// what it is.
function crStepName(v, node){
  const at = raceAttempt(v, node); if (at) return at.name; node = raceStepOf(v, node);
  const f = (v.flow || []).find(s => s.id === node) || (v.steps || []).find(s => s.id === node);
  if (f) return f.type === 'person' ? T('Your decision') : (f.entry || f.name || f.label || node);
  if (/^check-/.test(node || '')) return T('Haskap’s {name}', {name: node.slice(6).replace(/-\d+$/, '').replace(/-/g, ' ')});
  if (node === 'check') return T('Haskap’s checks');
  return node || T('A step');
}

// A proposal in one line, as its card's title says it (harness.ui.run_changes.title).
function crPropTitle(p){
  if ((p.kind || 'agent') === 'agent') return T('Add {name} after {after}', {name: p.name, after: p.after_name});
  if (p.kind === 'machine') return T('Run “{step}” on {machine}', {step: p.step_name, machine: p.machine_name});
  if (p.kind === 'plan') return T('Change the plan');
  if (p.kind === 'stop') return T('Stop the run here');
  return T('Run “{step}” on {model}', {step: p.step_name, model: crModel(p.model)});
}

// One change to a plan Haskap would make while it drives the run (harness.host.replan's), in a line.
function crPlanChange(c){
  const step = c.name || c.step;
  return c.kind === 'add' ? T('Add “{step}”', {step}) : c.kind === 'drop' ? T('Leave out “{step}”', {step})
    : c.kind === 'redo' ? T('Do “{step}” again: {note}', {step, note: c.note || ''})
    : c.kind === 'split' ? T('Split “{step}” into routes that run at the same time: {routes}', {step, routes: rcAnd((c.routes || []).map(r => r.title))})
    : T('Change “{step}”: {what}', {step, what: c.does || crModel(c.model)});
}
// What Haskap decided as it drove run v (v.driving: harness.host.live_driving), one quiet line; ''
// for what its own message in the chat says already.
function crDrove(v, d){
  const step = crStepName(v, d.at);
  if (d.kind === 'on') return '✓ ' + T('Haskap checked {step}: {why}', {step, why: d.words || ''});
  if (d.kind === 'note') return '✓ ' + T('Haskap left a note for {step}: “{note}”', {step: crStepName(v, d.to), note: d.note || ''});
  if (d.kind === 'limit') return '· ' + (d.what === 'changes' ? T('Haskap may now change this plan up to {n} times', {n: d.to}) : T('Haskap raised the spending limit to {max}', {max: money(d.to)}));
  if (d.kind === 'late' && d.why) return '· ' + T('Haskap could not check {step}, so the run went on', {step});
  return '';
}

// Returns: what version x of a run's plan changed (harness.ui.run_changes.versions), in words.
function crVersionWords(x){
  const p = x.change; if (!p) return T('As it was started');
  return p.kind === 'plan' ? (p.changes || []).map(crPlanChange).join(' · ') : crPropTitle(p);
}

// Draws the versions of run me's plan in box: the one it runs now, which opens the list of them all,
// newest first, each with what it changed, who changed it, when and why; an earlier one shows its
// graph (me.shown with me.was). A plan never changed is a line.
function crVersions(box, me){
  const all = me.v.versions || [], now = all[all.length - 1], key = JSON.stringify([all.length, me.was && me.was.n]);
  box.hidden = !now || !me.v.plan && all.length < 2; if (box.hidden || box.dataset.key === key) return;
  box.dataset.key = key; const open = !!(box.querySelector('details') || {}).open; box.textContent = '';
  const words = T('Plan version {n}', {n: now.version});
  if (all.length < 2) { box.append(el('span', 'dim', words)); return; }
  const d = el('details'), list = el('ol'); d.open = open; d.append(el('summary', null, words), list); box.append(d);
  for (const x of [...all].reverse()) {
    const li = el('li'), p = x.change; li.dataset.version = x.version; li.append(el('b', null, x.version), ' ', crVersionWords(x));
    if (p) li.append(el('div', 'dim', [p.decided_by === 'haskap' ? T('Changed by Haskap') : T('Changed by you'), paTime(p.decided_at), p.why ? sentence(p.why) : ''].filter(Boolean).join(' · ')));
    if (x !== now) { const b = el('button', 'link small', T('Show its graph')); b.type = 'button'; b.dataset.part = 'run-version-show'; b.setAttribute('aria-pressed', String(me.was === x));
      b.onclick = () => { me.was = x; me.shown(); }; li.append(' ', b); }
    list.append(li);
  }
}

// Returns: The run's quiet notes, [{at (epoch seconds), el}]: each step's end ("✓ gitleaks
// finished · 40 s"), Haskap's checks, a pause, stop or a step moved to another model, an
// answer you gave, a note that reached a step, each change you applied; then, for a run under
// way, the step working now and the questions it waits on. Round dividers are crRounds'.
function crNotes(v, events, proposals, live){
  const out = [], began = {}, ended = {};
  const note = (at, text, tone) => { const p = el('p', 'cr-note', text); p.dataset.part = 'run-note';
    if (tone) p.dataset.tone = tone; const n = {at: crSecs(at), el: p}; out.push(n); return n; };
  // (What a run took over from the attempt it went back in is that one's to say.)
  const since = v.back && v.back.from ? Number(v.back.from.at) || 0 : 0;
  for (const e of events || []) {
    if (since && crSecs(e.at) < since) continue;
    if (e.kind === 'step' && e.state === 'working') { began[e.node] = e.at; delete ended[e.node]; continue; }
    if (e.kind === 'step') {
      const took = began[e.node] ? ' · ' + crDur(crSecs(e.at) - crSecs(began[e.node])) : '';
      const ok = e.state === 'completed';
      const step = crStepName(v, e.node);
      ended[e.node] = note(e.at, (ok ? '✓ ' + T('{step} finished', {step}) : '✗ ' + (e.state ? T('{step} ended {state}', {step, state: e.state})
        : T('{step} ended early', {step}))) + took, ok ? '' : 'bad');
      delete began[e.node];
    } else if (e.kind === 'check' && e.check === 'checks') {
      note(e.at, e.verdict === 'passed' ? '✓ ' + T('Haskap’s checks passed') : '✗ ' + T('Haskap’s checks did not pass'), e.verdict === 'passed' ? '' : 'bad');
    } else if (e.kind === 'control') {
      const said = {pause: T('Paused before its next step'), resume: T('Resumed'), stop: T('Stopped'),
        spending_cap: T('Reached its limit')}[e.control];
      if (said) note(e.at, '· ' + said);
      else if (e.control === 'model_moved') {
        // (Its model did not do it, so that turn's "✓ … finished" is not said: this line says how it ended.)
        if (ended[e.node]) { out.splice(out.indexOf(ended[e.node]), 1); delete ended[e.node]; }
        note(e.at, '· ' + crStepName(v, e.node) + ': ' + sentence(e.text));
      }
      else if (e.control === 'question' && e.status === 'answered') note(e.at, '✓ ' + T('You answered {step}: “{answer}”', {step: crStepName(v, e.node), answer: e.answer || ''}));
      else if (e.control === 'question' && e.status === 'unanswered') note(e.at, '· ' + T('No answer came to {step}’s question, so it went on without one', {step: crStepName(v, e.node)}));
    } else if (e.kind === 'note') {
      const step = crStepName(v, e.node);
      note(e.at, '✓ ' + (e.via === 'proxy' ? T('Your note reached {step} in its next model request', {step}) : T('Your note reached {step}', {step})));
    }
  }
  // A step sent back by a check and fixed ("✗ 1 of 6 tests failed · sent back to Claude Code
  // (try 1 of 2)", then "✓ Claude Code fixed it": harness.ui.run_finish.retries_of).
  for (const r of v.retries || []) note(r.at, r.text, r.tone || '');
  for (const d of v.driving || []) { const said = crDrove(v, d); if (said) note(d.ts, said); }
  for (const p of proposals || []) {
    if (!p.decided_at || (p.status === 'not_now' && p.kind !== 'plan')) continue;
    if (p.kind === 'plan' && p.status !== 'refused') note(p.decided_at, p.status === 'not_now' ? '· ' + T('You kept the plan')
      : '✓ ' + (p.decided_by === 'haskap' ? T('Haskap changed the plan') : T('You changed the plan')) + ': ' + (p.changes || []).map(crPlanChange).join(' · '));
    else if (p.kind === 'stop' && p.status === 'approved') note(p.decided_at, '· ' + T('Stopped'));
    else if (p.status === 'approved') note(p.decided_at, '✓ ' + ((p.kind || 'agent') === 'agent' ? T('You added {name} after {after}', {name: p.name, after: p.after_name})
      : p.kind === 'machine' ? T('You moved “{step}” to {machine}', {step: p.step_name, machine: p.machine_name})
      : T('“{step}” now runs on {model}', {step: p.step_name, model: crModel(p.model)})));
    else if (p.status === 'refused') note(p.decided_at, '✗ ' + T('Not changed: {why}', {why: sentence(p.why)}), 'bad');
  }
  if (live && ['running', 'starting'].includes(v.state)) {
    const now = Date.now() / 1000 + 1;
    const asking = v.asking || [];
    if (asking.length) {
      const who = [...new Set(asking.map(q => q.asker))];
      note(now, '● ' + (who.length === 1 ? plural(asking.length, T('{who} has a question', {who: who[0]}), T('{who} has questions', {who: who[0]}))
        : T('{who} and {last} each have a question', {who: who.slice(0, -1).join(', '), last: who[who.length - 1]})) + ' · '
        + T('the run waits for your answers'), 'live');
    } else if (v.looking) note(now, '● ' + T('Haskap is checking what came out…'), 'live');
    else for (const [node] of Object.entries(began)) note(now, '● ' + T('{step} is working…', {step: crStepName(v, node)}), 'live');
  }
  return out;
}

// Returns: The rounds of a conversation's runs, as dividers [{at, el}]: "Run started" where the
// first began, "Round 2", "Round 3"… for each new run of the plan and each Ask for changes.
// starts: [{at (epoch seconds)}] of the runs; revises: [{at}] of the person's Ask for changes.
function crRounds(starts, revises){
  const all = [...starts.map(s => ({at: crSecs(s.at), run: true})), ...revises.map(r => ({at: crSecs(r.at)}))]
    .sort((a, b) => a.at - b.at);
  return all.map((r, i) => { const d = el('div', 'cr-divider', i === 0 ? T('Run started') : T('Round {n}', {n: i + 1}));
    d.dataset.part = 'run-divider'; d.setAttribute('role', 'separator'); return {at: r.at, el: d}; });
}

// Puts rows [{at, el}] among the messages of msgs (each with data-at, epoch seconds), by time;
// the rows put there before are taken out first.
function crPlace(msgs, rows){
  if (!msgs) return;
  for (const x of [...msgs.querySelectorAll(':scope > .cr-note, :scope > .cr-divider')]) x.remove();
  const kids = [...msgs.children].filter(k => k.dataset.at);
  for (const r of [...rows].sort((a, b) => a.at - b.at)) {
    const after = kids.find(k => Number(k.dataset.at) > r.at);
    if (after) msgs.insertBefore(r.el, after); else msgs.append(r.el);
  }
}

// Whether run v waits for the person: a decision, an answer, a page to approve, or something it needs
// before it can go on (its limit raised, its plan's limit, its machine, an account). A run the person
// paused is only paused.
function crWaits(v){
  return v.state === 'waiting' || (v.asking || []).length > 0 || !!v.browser_approval || (v.state === 'running' && !!v.plan_asked)
    || (v.state === 'paused' && !v.left && !v.scheduled && !!(v.budget || v.plan_limit || v.reason === 'machine' || v.plan_asked || (v.connect || []).length));
}

// Returns: run v's state as page/status.js draws it.
function crState(v){
  if (crWaits(v)) return 'waiting';
  if (v.state === 'ended') return v.outcome === 'completed' ? 'completed' : v.failure ? 'failed' : 'stopped';
  return {starting: 'running', not_started: 'failed'}[v.state] || v.state;
}

// Returns: what run v spent of its limit in words ("$1.84 of $5.00", "up to $5.00" while not known), or ''.
const crSpent = v => v.spent_usd != null ? (v.max_usd != null ? T('{spent} of {max}', {spent: money(v.spent_usd), max: money(v.max_usd)}) : money(v.spent_usd))
  : v.max_usd != null ? T('up to {max}', {max: money(v.max_usd)}) : '';

// Stops run v when the person says yes (b: the button pressed, not pressed twice; say, again: as
// entryRunAct takes them).
function crStop(v, b, say, again){
  if (!confirm(T('Stop this run now? Any question it asked is withdrawn. What it recorded stays, and you can resume it later.'))) return;
  b.disabled = true; entryRunAct(v, 'stop', {}, say, again);
}

// Returns: what the Workspace button says of run ctl: {state (its mark), words, of ("4 of 8", "2 files"),
// cost ("$1.84 of $5.00": what it spent so far, while it can spend more), tone ("wait": it needs you,
// "bad": it failed, or "")}.
function crFace(ctl){
  const v = ctl.v, state = crState(v), pr = v.progress || {};
  const words = {waiting: T('Needs you'), running: v.state === 'starting' ? T('Starting') : T('Running'), paused: T('Paused'),
    stopped: v.state === 'stopped' ? T('Run stopped') : T('Run ended'), interrupted: T('Run cut off'), completed: T('Run done'),
    failed: v.state === 'not_started' ? T('Run did not start') : T('Run failed')}[state] || T('Run');
  const n = ctl.dvReady;
  const of = ['running', 'paused'].includes(state) && pr.n && pr.of ? T('{n} of {of}', {n: pr.n, of: pr.of})
    : state === 'completed' && n ? plural(n, T('{n} file', {n}), T('{n} files', {n})) : '';
  const cost = ['running', 'waiting', 'paused'].includes(state) && v.spent_usd != null ? crSpent(v) : '';
  return {state, words, of, cost, tone: state === 'waiting' ? 'wait' : state === 'failed' || state === 'interrupted' ? 'bad' : ''};
}

// Puts text in the conversation's chat box, ready to finish or send, not sent; the panel closes where it covers the
// chat (phone width).
function crSayInChat(text){
  if (matchMedia('(max-width:860px)').matches && typeof wsClose === 'function') wsClose(true);
  const i = document.getElementById('input'); if (!i) return;
  i.value = text; i.dispatchEvent(new Event('input', {bubbles: true}));
  i.focus(); i.selectionStart = i.selectionEnd = text.length;
}

// Shows where the person's part of the run is: Haskap's card, or the question panel, in the chat (the
// panel closes where it covers the chat).
function crShowAsk(){
  if (matchMedia('(max-width:860px)').matches && typeof wsClose === 'function') wsClose(true);
  const ask = document.getElementById('np-survey'), card = document.querySelector('[data-part=run-state-card]');
  const at = ask && ask.offsetHeight ? ask : card; if (!at) return;
  at.scrollIntoView({block: 'center'});
  const f = at.querySelector('button:not([disabled]),input,textarea'); if (f) f.focus({preventScroll: true});
}

// Draws where run v is in box (its live signals activity): its state's mark and words, how long, its
// spend of its limit, then Pause, Stop or Resume as the run allows, Show in the chat while it waits for
// you, and what it serves now (crLive). ctl: {said (the status line), again() (read the run again), brief
// (a voice call's stage: with the step it is on and who works, as no list of steps is below it), past (an
// earlier attempt, whose card is in the panel and not in the chat)}.
function crStatus(box, v, activity, ctl){
  box.textContent = '';
  box.className = 'cr-status'; box.dataset.part = 'run-status'; box.dataset.run = v.run_id; box.dataset.state = v.state;
  const state = crState(v), waits = state === 'waiting';
  if (waits) box.dataset.wait = '1'; else delete box.dataset.wait;
  const what = el('div', 'cr-what'), pr = v.progress || {}, flow = v.flow || [];
  const words = (v.asking || []).length || (v.state === 'running' && v.plan_asked) ? T('Waiting for your answer') : state === 'failed' && v.state === 'ended' ? T('Failed')
    : waits && v.state === 'paused' ? T('Paused, it needs you') : entryRunStateWords(v.state, v.outcome);
  const live = ['running', 'starting', 'waiting', 'paused'].includes(v.state);
  const mark = window.HaskapStatus.icon(state, words); mark.setAttribute('aria-hidden', 'true');
  const b = el('b', null, words + (ctl.brief && live && pr.n && pr.of ? ' · ' + T('step {n} of {of}', {n: pr.n, of: pr.of}) : ''));
  b.dataset.part = 'run-status-state';
  what.append(mark, b);
  const step = live && pr.n ? flow[pr.n - 1] : null;
  const evs = (activity && activity.all) || [];
  const first = v.back && v.back.from ? v.started : (evs[0] || {}).at || v.started;
  const last = v.state === 'running' ? new Date().toISOString() : ((evs[evs.length - 1] || {}).at || first);
  const mins = first ? Math.max(0, Math.round((new Date(last) - new Date(first)) / 60000)) : null;
  const model = v.calls_model === false ? '' : crModel((step && (step.model_now || step.model)) || v.model);
  const who = ctl.brief && step && step.type !== 'person' ? (model ? T('{name} on {model}', {name: step.entry || step.label, model}) : (step.entry || step.label)) : '';
  // How long is left (harness.host.step_time.left), no finer than an estimate is.
  const left = v.time_left ? {time: hostPlanTime(v.time_left.seconds)} : null;
  const facts = [who, mins != null ? T('{n} min', {n: mins}) : '', !left ? '' : v.time_left.at_least ? T('at least {time} left', left) : T('about {time} left', left),
    crSpent(v)].filter(Boolean);
  if (facts.length) { const f = el('span', 'cr-facts', facts.join(' · ')); f.dataset.part = 'run-status-facts'; what.append(f); }
  const acts = el('div', 'cr-acts'); acts.dataset.part = 'run-status-acts';
  const say = ctl.said;
  if (waits && !ctl.brief && !ctl.past) { const x = el('button', 'primary small', T('Show it in the chat')); x.type = 'button'; x.dataset.part = 'run-show-ask'; x.onclick = crShowAsk; acts.append(x); }
  if (v.can && v.can.pause) { const x = el('button', 'ghost small', T('Pause')); x.type = 'button'; x.dataset.control = 'pause';
    x.title = v.pause_asked ? T('It pauses when the step running now ends.') : T('Pauses it when the step running now ends.');
    x.disabled = !!v.pause_asked; x.onclick = () => { x.disabled = true; entryRunAct(v, 'pause', {}, say, ctl.again); }; acts.append(x); }
  if (v.can && v.can.resume) { const x = el('button', 'ghost small', T('Resume')); x.type = 'button'; x.dataset.control = 'resume';
    x.onclick = () => {
      // A new spending limit, or where the rest runs, is chosen on Haskap's card: its Resume
      // takes them.
      const usd = document.querySelector('[data-part=run-state-card] [data-part=entry-run-usd]');
      const there = document.querySelector('[data-part=run-state-card] [data-part=entry-run-state] [data-control=resume]');
      if (usd && !Number(usd.value)) { usd.scrollIntoView({block: 'center'}); usd.focus(); return; }
      if (there) { there.click(); return; }
      x.disabled = true; entryRunAct(v, 'resume', {}, say, ctl.again); };
    acts.append(x); }
  if (v.can && v.can.stop) { const x = el('button', 'ghost small danger', T('Stop')); x.type = 'button'; x.dataset.control = 'stop';
    x.title = T('Ends it now, with its whole sandbox. Its records stay.');
    x.onclick = () => crStop(v, x, say, ctl.again); acts.append(x); }
  const liveRow = crLive(v, say);
  const kept = ctl.brief ? null : protectedFacts(v);
  box.append(what, acts, ...(kept ? [kept] : []), ...(liveRow ? [liveRow] : []), say);
}

// Returns: a step of run v (one of v.stages) as it is named: its entry, Haskap's own check by what it
// is, your decision.
function crStageName(v, s){
  if (s.type === 'person') return T('Your decision');
  if (s.type === 'check') return /^check-/.test(s.id) ? crStepName(v, s.id) : T('Haskap’s checks');
  return s.entry || s.label || crStepName(v, s.id);
}
// The longest short name read off a step's instructions, in characters.
const CR_SHORT = 60;
// Returns: the first sentence of text, cut at a word where it is long.
function crShort(text){
  const t = String(text || '').trim().split(/[.!?](?=\s|$)|[。！？\n]/)[0].trim(); if (t.length <= CR_SHORT) return t;
  const cut = t.slice(0, CR_SHORT), at = cut.lastIndexOf(' '); return (at > CR_SHORT / 2 ? cut.slice(0, at) : cut).replace(/[\s,，、]+$/, '') + '…';
}
// Returns: how step s of run v heads its line in every tab: [what it is for, in a few words, who does it], as
// three steps of one agent are told apart by what they are for; [who, ''] for one with no words of its own.
function crStageHead(v, s){
  const name = crStageName(v, s), title = s.title || crShort(crStageFor(v, s)); return title ? [title, name] : [name, ''];
}
// Returns: the instructions step s of run v was given by its plan, or '' when they say no more than its name.
const crStageFor = (v, s) => s.label && s.label !== crStageName(v, s) && s.type !== 'check' && s.type !== 'person' ? s.label : '';

// Returns: the model step s of run v works on, as it is said: the one it was last given to (a move to
// another model included), else the one its last request went to, else the one it is set to (its own,
// or the run's); '' for a step that uses none.
function crStageModel(v, s, act){
  if (!s.calls_model) return '';
  if (s.model_now) return crModel(s.model_now);
  const last = act.all.filter(e => e.kind === 'model' && e.node === s.id && !e.safety && e.model).pop();
  return crModel((last && last.model) || s.model || v.model);
}

// Fills list with the steps of run me (its crRun; v.stages): each its state's mark, its name, its model, how
// long it took (ticking while it works) or that it was not reached, what it is for, what it does now or why it
// failed, and what it made, each opening in Deliverables; those that run at the same time, and an agent's team,
// indented under a heading that says so. A step that did something opens its Activity.
function crSteps(list, me){
  const v = me.v, act = me.act, had = document.activeElement, focus = had && list.contains(had) ? had.dataset.key : '', inWhy = had && me.why && me.why.contains(had) && list.contains(had) ? had : null;
  if (me.why && list.contains(me.why)) me.whyAt.after(me.why);
  list.textContent = '';
  const did = new Set(), now = {};
  for (const x of act.all) if (x.node && !['step', 'control'].includes(x.kind)) { const e = {...x, node: raceStepOf(v, x.node)}; did.add(e.node); if (e.kind !== 'note') now[e.node] = paWords(e).map(w => w[0]).join(' '); }
  // (Haskap's checks and your decision are what follows the work: a line says so, and each is a step of its own
  // only once it is reached.)
  const ahead = s => ['check', 'person'].includes(s.type) && ['planned', 'not_reached', 'skipped'].includes(s.state);
  const key = s => 'w:' + me.rid + ':' + s.id, opens = [], again = () => crSteps(list, me);
  const line = s => {
    const [name, who] = crStageHead(v, s), asked = crStageFor(v, s), li = el('li'); li.dataset.part = 'run-step'; li.dataset.node = s.id; li.dataset.state = s.state;
    // Pressed, it shows its instructions whole; one with none of its own opens what it did.
    const row = el(asked || did.has(s.id) ? 'button' : 'div', 'cr-step'), shows = () => wsOpen('activity', {node: s.id, name}), open = !!asked && wsIsOpen(key(s), false);
    if (asked) { opens.push(key(s)); row.type = 'button'; row.dataset.key = key(s); row.setAttribute('aria-expanded', String(open)); row.onclick = () => { wsSetOpen(key(s), !open); again(); wsFocusKey(list, key(s)); }; }
    else if (did.has(s.id)) { row.type = 'button'; row.dataset.key = key(s); row.title = T('Show what it did'); row.onclick = shows; }
    const when = el('span', 'cr-step-when');
    if (s.state === 'running' && s.began) when.append(npTimer(crSecs(s.began)));
    else if (s.state === 'failed') when.textContent = T('Failed');
    else if (s.state === 'skipped') when.textContent = T('Skipped');
    else if (s.began && s.ended) when.textContent = crDur(crSecs(s.ended) - crSecs(s.began));
    row.append(window.HaskapStatus.icon(s.state), el('span', 'cr-step-name', name), when); if (asked) row.append(uiChevron());
    if (s.route) li.dataset.route = s.route;
    const model = (s.race ? [T('Two agents try it')] : [who, crStageModel(v, s, act)]).filter(Boolean).join(' · ');
    if (model) { const m = el('span', 'cr-step-model', model); m.dataset.part = 'run-step-model'; row.append(m); }
    // (Why the run failed is on the step that failed, with what can be done.)
    const why = wfView() === 'text' && me.why && !me.why.hidden && v.failure && v.failure.node === s.id ? me.why : null;
    const what = why ? '' : s.state === 'failed' && s.detail ? sentence(s.detail) : s.state === 'running' && now[s.id] ? now[s.id] : '';
    if (what) row.append(el('span', 'cr-step-what', what));
    // (Its model did not do it, so another one does, or you are asked: said once, on the step too.)
    if (s.moved) { const m = el('span', 'cr-step-what cr-step-moved', s.moved); m.dataset.part = 'run-step-moved'; row.append(m); }
    li.append(row);
    if (why) li.append(why);
    if (s.race && s.race.state !== 'planned') li.append(raceBox(me, s));
    if (open) { const b = el('div', 'cr-step-asked'); b.dataset.part = 'run-step-asked'; b.append(md(asked));
      if (did.has(s.id)) { const x = el('button', 'link small', T('Show what it did')); x.type = 'button'; x.dataset.part = 'run-step-did'; x.dataset.key = 'did:' + s.id; x.onclick = shows; b.append(x); }
      if (gbCan(v, s.id)) b.append(gbButton(me.rid, s.id, '', () => me.again()));
      li.append(b); }
    // (A step that opens nothing here has it under its line.)
    else if (!asked && gbCan(v, s.id)) { const b = el('div', 'cr-step-back'); b.append(gbButton(me.rid, s.id, '', () => me.again())); li.append(b); }
    const g = ((me.dv || {}).groups || []).find(x => x.node === s.id), made = g ? g.deliverables.filter(erReady) : [];
    if (made.length) {
      const box = el('div', 'cr-step-made');
      for (const d of made.length > CR_MADE + 1 ? made.slice(-CR_MADE) : made) {
        const b = el('button', 'cr-made'); b.type = 'button'; b.dataset.part = 'run-step-made'; b.dataset.dv = d.id; b.dataset.key = d.id; b.title = T('Open in Deliverables');
        b.append(dlName(d));
        if (d.view === 'code-diff') { const c = erStepChange(me, g.node); if (c.lines) b.append(el('span', 'add', '+' + c.added), el('span', 'del', '−' + c.removed)); }
        b.onclick = () => wsOpen('deliverables', {dv: d.id}); box.append(b);
      }
      if (made.length > CR_MADE + 1) { const b = el('button', 'cr-made', T('Show all {n}', {n: made.length})); b.type = 'button'; b.dataset.part = 'run-step-made-all'; b.dataset.key = 'all:' + s.id;
        b.onclick = () => wsOpen('deliverables', {dv: made[0].id}); box.append(b); }
      li.append(box);
    }
    return li;
  };
  // (Those that run beside each other, and an agent's team, under a heading of their own: page/workflow_view.js.)
  wfOutline(list, (v.stages || []).filter(x => !ahead(x)), s => s.in || [], line, s => crStageHead(v, s)[0]);
  const next = (v.stages || []).filter(x => ahead(x) && x.state === 'planned').map(x => x.type);
  if (next.length) { const li = el('li', 'cr-then', !next.includes('person') ? T('Then Haskap checks the work.') : next.includes('check') ? T('Then Haskap checks the work, and you decide.') : T('Then you decide.')); li.dataset.part = 'run-then'; list.append(li); }
  const bar = me.workflow && me.workflow.querySelector('[data-part=run-view]'), old = bar && bar.querySelector('[data-part=fold-all]'), every = bar && wsFoldAll(bar, opens, again);
  if (old) old.remove(); if (every) { every.hidden = wfView() !== 'text'; bar.append(every); }
  if (focus) { const f = [...list.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (f) f.focus({preventScroll: true}); }
  else if (inWhy) inWhy.focus({preventScroll: true});
}

// While run view v runs: the ports its entries expose to this computer for your own programs
// (v.exposed, harness.ui.previews.exposed_of: ZAP's proxy for your browser), each address with
// Copy, and its live previews (v.previews: each server listening in its jail now), each opened on
// the same port of this computer for this browser in a new tab (POST /api/run/<id>/preview);
// what went wrong said in say. Returns its element, or null when there is neither.
function crLive(v, say){
  const shown = v.exposed || [], pages = v.previews || [];
  if (!shown.length && !pages.length) return null;
  const box = el('div', 'cr-live'); box.dataset.part = 'run-live';
  for (const x of shown) {
    const row = el('div', 'cr-live-row'); row.dataset.part = 'run-exposed'; row.dataset.address = x.address;
    row.append(el('span', null, x.what ? T('{what} is at', {what: x.what}) : T('It is at')), el('code', null, x.address), copyBtn(x.address, T('Copy address')),
      el('span', 'dim', T('On this computer only, while this run lasts: point your own program at it (your browser’s proxy setting, for a proxy).')));
    box.append(row);
  }
  if (pages.length) {
    const row = el('div', 'cr-live-acts');
    for (const pv of pages) {
      const b = el('button', 'ghost small', T('Open live preview (port {port})', {port: pv.port})); b.type = 'button';
      b.dataset.control = 'preview'; b.dataset.port = String(pv.port);
      b.title = T('Opens what it serves on port {port} in its sandbox, in a new tab, while it runs.', {port: pv.port});
      b.onclick = async () => {
        const tab = window.nativeOpen('', '_blank');
        const out = await post('/api/run/' + encodeURIComponent(v.run_id) + '/preview', {step: pv.step, port: pv.port}).catch(err => reachError(err));
        if (out && out.url && tab) tab.location = out.url; else { if (tab) tab.close(); say.textContent = (out && out.error) || ''; }
      };
      row.append(b);
    }
    box.append(row);
  }
  return box;
}

// How many of the things a step made Workflow names, the newest; all of them are in Deliverables.
const CR_MADE = 3;

// One run, read while it is under way: its view (GET /api/entry-runs/<id>), its live signals,
// its proposals and its deliverables, with what the panel beside the chat shows of it
// (page/workspace_panel.js). hooks: {changed() (after each read that changed something),
// stateInto(el or null) (Haskap's card: where it is and what you can do; without it, an earlier run, whose card is in the panel),
// alive() (false once its page is gone), ask(text) (puts text in its own page's composer, not
// sent; without it, the conversation's)}. Returns {rid, v, act (its signals: page/activity_panel.js
// paReader), proposals, workflow and made (the elements of its Workflow and Deliverables), shown() (Workflow
// is on the page: its graph can be drawn), dv (what it made: page/entry_run.js erFilesRead), pick (a
// deliverable to show first), dvReady (how many it made), drawFiles(), again(), stop(), said}.
function crRun(rid, hooks){
  const me = {rid, v: null, proposals: [], dvReady: 0, dv: null, pick: '', said: el('span', 'cr-said'), stopped: false};
  me.act = paReader(rid, {alive: () => !me.stopped && (!hooks.alive || hooks.alive()), whole: () => { me.drawFiles(); soon(0); }});
  me.said.setAttribute('role', 'status'); me.said.dataset.part = 'run-said';
  // Says words where Haskap's card says what a press did.
  const tell = words => { me.said.textContent = words;
    if (!me.said.isConnected && hooks.stateInto) { const box = el('div', 'er-state rc-card'); box.dataset.part = 'entry-run-state'; box.append(me.said); hooks.stateInto(box); } };
  // Workflow: where it is, why it failed, then its graph or its steps in words.
  const flow = me.workflow = el('div', 'cr-progress'); flow.dataset.run = rid;
  const status = el('div', 'cr-status'), why = el('div', 'cr-why'), steps = el('ol', 'cr-steps'), graph = el('div', 'cr-graph');
  why.dataset.part = 'run-why'; why.hidden = true; steps.dataset.part = 'run-steps'; steps.setAttribute('aria-label', T('Steps'));
  // (Pressed, it also puts the run's own plan back in the place of an earlier version's.)
  const views = el('div', 'cr-view'), look = wfSwitch(); views.dataset.part = 'run-view'; views.append(look);
  look.addEventListener('click', e => { if (me.was && e.target.closest('[data-view]')) { me.was = null; me.shown(); } });
  // Its plan's versions, and an earlier one's graph while it is looked at (me.was) in place of the run's own.
  const vers = el('div', 'cr-versions'), was = el('div', 'cr-graph'); vers.dataset.part = 'run-versions'; was.dataset.part = 'run-was'; vers.hidden = was.hidden = true; me.was = null;
  const showWas = () => {
    const at = me.was ? String(me.was.n) : ''; was.hidden = !at; if (was.dataset.n === at) return;
    if (was.dataset.n && window.HaskapGraph) window.HaskapGraph.unmount('entry-run-graph-' + rid + '-v' + was.dataset.n);
    was.dataset.n = at; was.textContent = ''; if (!at) return;
    const p = el('p', 'cr-was', T('The plan as it was in version {n}.', {n: me.was.version})), b = el('button', 'link small', T('Show the plan now')); b.type = 'button'; b.dataset.part = 'run-version-now';
    b.onclick = () => { me.was = null; me.shown(); }; p.append(b); was.append(p); erGraphOf(was, rid, me.was);
  };
  // While steps of it run on other machines too, the way to the map of them all (page/machine_map.js).
  const onMap = el('p', 'cr-on-map'), mapLink = el('button', 'link small', T('See it on the map of your machines')); mapLink.type = 'button';
  mapLink.setAttribute('aria-haspopup', 'dialog'); mapLink.onclick = () => openMachineMap(me.v.away); onMap.dataset.part = 'run-on-map'; onMap.hidden = true; onMap.append(mapLink);
  me.shown = () => {
    onMap.hidden = !(me.v && me.v.away);
    if (me.v) crVersions(vers, me); showWas();
    const now = wfView(); for (const b of look.children) b.setAttribute('aria-pressed', String(!me.was && b.dataset.view === now));
    steps.hidden = now !== 'text'; graph.hidden = now !== 'graph'; if (me.v && views.dataset.on !== now) { views.dataset.on = now; crSteps(steps, me); }
    if (me.was) { steps.hidden = graph.hidden = true; return; }
    if (now === 'graph') erGraph(graph, rid, graphHooks);
  };
  // Which attempt it goes on from, and which went on from it (page/go_back.js).
  const lines = el('div', 'gb-lines'); lines.dataset.part = 'go-back-lines'; lines.hidden = true;
  // (A file of the run that cannot be read: its view or its graph, which reads more, says so.)
  const damaged = el('p', 'cr-damaged', T('Part of this run’s record cannot be read.')); damaged.dataset.part = 'run-damaged'; damaged.hidden = true;
  let graphDamaged = false;
  const drawDamaged = () => { damaged.hidden = !((me.v && me.v.damaged) || graphDamaged); };
  me.why = why; me.whyAt = lines; flow.append(status, damaged, lines, why, vers, views, steps, graph, was, onMap);
  // What a press in Workflow did, and what one in its failure did.
  const psaid = el('span', 'cr-said'), wsaid = el('span', 'cr-said');
  for (const x of [psaid, wsaid]) { x.setAttribute('role', 'status'); x.dataset.part = 'run-status-said'; }
  // Deliverables: what it made and what is still to come, publishing and Haskap's checks.
  const made = me.made = el('div', 'cr-progress'); made.dataset.run = rid; made.dataset.part = 'run-files';
  const delivered = el('div', 'cr-progress'), publishBox = el('section', 'er-publish'), checksBox = el('section', 'er-checks');
  delivered.dataset.part = 'entry-run-deliverable-list';
  publishBox.dataset.part = 'entry-run-publish'; publishBox.hidden = true; checksBox.dataset.part = 'entry-run-checks'; checksBox.hidden = true;
  made.append(delivered, publishBox, checksBox);
  // The graph's step buttons (page/graph.js): Watch its output opens Activity showing that step only;
  // Ask Haskap about it puts "Tell me about the <step> step" in the chat box, not sent (hooks.ask: a
  // run's own page's composer; else the conversation's), the panel closed where it covers the chat
  // (phone width).
  const graphHooks = {
    read: g => { graphDamaged = !!g.damaged; drawDamaged(); },
    goBack: node => gbOpen(rid, node, 0, () => me.again()),
    seeAttempt: a => raceSee(rid, a), takeAttempt: a => raceTake(rid, a, () => me.again()),
    watchStep: s => wsOpen('activity', {node: s.node, name: s.name}),
    askAbout: s => {
      if (hooks.ask) { if (matchMedia('(max-width:860px)').matches) wsClose(true); hooks.ask(s.text); return; }
      crSayInChat(s.text);
    },
    // (A run's own page has no conversation with Haskap to change its steps in.)
    addStep: hooks.ask ? null : s => crSayInChat(s.text)};
  // Whether the run can still make something.
  const going = () => ['running', 'starting', 'waiting', 'paused'].includes((me.v || {}).state);
  me.drawFiles = () => { if (!me.dv) return; me.dvReady = dlDraw(delivered, me, !going()); crSteps(steps, me); wsRunRead(me); };
  me.stop = () => { me.stopped = true; };
  let lastKey = '', liveKey = '', dvKey = '', note = '', proposed = null;
  // (One reading at a time, however often it is asked for: what is asked for during one is read right after it.)
  let timer = 0, busy = false, asked = false, anew = false;
  const soon = ms => { if (busy) { asked = true; return; } clearTimeout(timer); timer = setTimeout(tick, ms); };
  me.again = () => { anew = true; soon(300); };
  // (What it printed, when a step failed, is that step's.)
  const select = k => { const fl = k === 'activity' && me.v && me.v.failure; wsOpen(k, fl && fl.node ? {node: fl.node, name: fl.step} : {}); };
  const tick = async () => {
    busy = true;
    let ms = 0;
    // (Pressed: all is drawn again, also where the answers are the same.)
    if (anew) { anew = false; lastKey = ''; }
    try { ms = await readOnce(); } finally { busy = false; if (asked || ms) soon(asked ? 300 : ms); asked = false; }
  };
  // Reads the run and draws what changed. Returns: when it is to be read again, in ms (0: it can change no more).
  const readOnce = async () => {
    if (me.stopped || (hooks.alive && !hooks.alive())) { me.stopped = true; return 0; }
    let v;
    try { v = await api(asking('/api/entry-runs/' + encodeURIComponent(rid))); }
    catch (err) { if (err.message !== 'locked' && !me.stopped) { tell(T('Could not read this run: {error}', {error: err.message})); return CR_POLL * 3; } return 0; }
    if (me.stopped) return 0;
    if (v.error) { tell(v.error); return 0; }
    const live = await me.act.read().catch(() => null);
    const props = await api(asking('/api/entry-runs/' + encodeURIComponent(rid) + '/proposal')).catch(() => ({}));
    if (me.stopped) return 0;
    // (The very answers that are drawn: nothing changed, and they are not looked through.)
    if (v === me.v && props === proposed && live && live.same && lastKey) { crAfterRead(v, me); return next(v); }
    me.v = v; me.proposals = props.proposals || []; proposed = props; drawDamaged();
    const key = JSON.stringify([v.state, v.busy, v.can, v.question, v.detail, v.events.length, v.output, v.pause_asked, v.applied, v.refused, v.publish,
      (v.browser || []).length, v.browser_approval, (v.asking || []).map(q => q.id).join(','), (v.checks || []).map(c => c.check + c.status), v.needs_you,
      (v.explanations || []).length, (v.estimate || {}).actual, (v.connect || []).map(n => n.id || n.account.id), v.progress, v.rounds,
      me.proposals.map(p => p.id + p.status), v.finish, v.decision, v.budget, v.plan_limit, v.failure, v.replaced, v.left, v.scheduled, (v.retries || []).length]);
    const lk = JSON.stringify([v.state, v.spent_usd, live && live.count, live && (live.notes || []).map(n => n.id), v.progress, (v.stages || []).map(x => [x.state, x.model_now, x.moved]), v.time_left && hostPlanTime(v.time_left.seconds), v.back,
      (v.previews || []).map(p => p.step + ':' + p.port), (v.exposed || []).map(x => x.address)]);
    if (key !== lastKey) {
      lastKey = key;
      entryRunChecks(checksBox, v); entryRunPublish(publishBox, v, me.again);
      // Why it failed or did not start, with what can be done, as Haskap's card has it.
      const bad = ['failed', 'interrupted'].includes(crState(v)) && !v.left;
      why.textContent = ''; why.hidden = !bad;
      // (An earlier attempt has no card in the chat: what it still waits for, or its pull request, is here.)
      const past = !hooks.stateInto && !bad && (crWaits(v) || v.finish || v.replaced);
      if (past) { why.hidden = false; const card = crCard(v, {say: wsaid, again: me.again, select, getNote: () => note, setNote: n => { note = n; }}); if (card) why.append(card); }
      why.dataset.past = past ? '1' : '';
      if (bad) { const ctx = {say: wsaid, again: me.again, select, getNote: () => note, setNote: n => { note = n; }}, card = rcBody(v, ctx), replaced = rcReplaced(v, ctx);
        if (card) why.append(...card.childNodes); if (replaced) why.append(replaced); why.append(wsaid); }
      // Haskap's last card: one per scenario (page/run_cards.js).
      if (hooks.stateInto) hooks.stateInto(crCard(v, {say: me.said, again: me.again, select, getNote: () => note, setNote: n => { note = n; }}));
    }
    crAfterRead(v, me);
    // (Older events that arrive are nothing new.)
    const dk = JSON.stringify([live && live.last, v.state]);
    if (dk !== dvKey) { dvKey = dk; erFilesRead(me).then(got => { if (got && !me.stopped) { me.dv = got; me.drawFiles(); } }); }
    if (key + lk !== liveKey) {
      liveKey = key + lk;
      crStatus(status, v, me.act, {said: psaid, again: me.again, past: !hooks.stateInto}); gbLines(lines, v); crVersions(vers, me); crSteps(steps, me);
      wsRunRead(me); if (hooks.changed) hooks.changed(me);
    }
    return next(v);
  };
  // Returns: when it is read again, in ms, while it can still change (else 0).
  const next = v => {
    const works = going() || v.busy || (v.connect || []).length;
    // Its pull request, watched by Haskap, changes the finish card in place: read less often.
    const watching = (v.finish && CR_WATCHED.includes(v.finish.stage)) || v.scheduled;
    return works ? CR_POLL : watching ? CR_POLL_PR : 0;
  };
  tick();
  return me;
}

// Draws conversation view v's run parts on its page (page/new_planner.js draw: msgs, its
// messages with data-at): the latest run's state in the Workspace button, Haskap's card for it at
// the end, every run's quiet notes and round dividers among the messages, and what Haskap
// showed and proposed beneath its replies. Called after every draw of the conversation.
function crDraw(cid, v, page, msgs){
  let c = crConvs.get(cid);
  if (!c || c.page !== page) {
    if (c && c.live) c.live.stop();
    const state = el('div'); state.dataset.part = 'run-state-holder';
    page.append(state);
    c = {cid, page, state, live: null, past: new Map(), want: (crConvs.get(cid) || {}).want || null};
    crConvs.set(cid, c);
  }
  c.msgs = msgs;
  // The state card stays last, after what the conversation draws.
  if (c.state.nextSibling) page.append(c.state);
  const runs = (v.runs || []).filter(r => r && r.run_id);
  const latest = runs.length ? runs[runs.length - 1].run_id : '';
  if (latest && (!c.live || c.live.rid !== latest)) {
    if (c.live) { c.past.set(c.live.rid, {v: c.live.v, events: c.live.act.all, proposals: c.live.proposals}); c.live.stop(); }
    const mine = typeof renderSeq !== 'undefined' ? renderSeq : 0;
    c.live = crRun(latest, {alive: () => page.isConnected && (typeof renderSeq === 'undefined' || renderSeq === mine),
      stateInto: card => { c.state.textContent = ''; if (card) { const m = el('div', 'np-msgs'); const d = el('div', 'np-msg');
        d.dataset.who = 'planner'; d.dataset.mark = ''; d.dataset.logo = ''; d.dataset.part = 'run-state-card';
        d.append(el('div', 'np-who', 'Haskap'), card); m.append(d); c.state.append(m); } },
      changed: () => { crPlaceAll(c, v); if (typeof npAskDraw === 'function') npAskDraw(cid); crPropsRefresh(c);
        // (The chat box waits while a question does: Send and its words follow.)
        if (typeof updateComposer === 'function' && typeof view !== 'undefined' && view.kind === 'planner' && view.id === cid) updateComposer(); }});
    wsRun(c.live);
    // A panel asked for before its run was here (Open the run, an old run page's address).
    const want = c.want;
    c.want = null;
    if (want && want.panel) setTimeout(() => crOpenPanel(cid, want.panel, want.run, want.dv), 0);
  }
  // The earlier runs' notes, read once.
  for (const r of runs.slice(0, -1)) if (!c.past.has(r.run_id)) {
    c.past.set(r.run_id, {v: null, events: [], proposals: []});
    crReadOnce(r.run_id).then(got => { c.past.set(r.run_id, got); crPlaceAll(c, v); });
  }
  crPlaceAll(c, v);
}

// Reads run rid once (its view, the live signals its notes are made of, its proposals) for its notes.
// Returns: {v, events, proposals}.
async function crReadOnce(rid){
  const e = encodeURIComponent(rid);
  const v = await api('/api/entry-runs/' + e).catch(() => null);
  const got = await api('/api/entry-runs/' + e + '/live?want=notes').catch(() => null), events = (got && got.events) || [];
  const props = await api('/api/entry-runs/' + e + '/proposal').catch(() => ({}));
  return {v: v && !v.error ? v : null, events, proposals: (props || {}).proposals || []};
}

// Puts every run's notes and the round dividers among conversation c's messages (view v).
function crPlaceAll(c, v){
  if (!c.msgs || !c.msgs.isConnected) return;
  const runs = (v.runs || []).filter(r => r && r.run_id);
  const rows = [], revises = [];
  for (const r of runs) {
    const live = c.live && c.live.rid === r.run_id;
    const got = live ? {v: c.live.v, events: c.live.act.all, proposals: c.live.proposals} : c.past.get(r.run_id);
    if (!got || !got.v) continue;
    // (Never above where the run started, whatever clock its records were written by.)
    const from = crSecs(r.at) + 0.001;
    rows.push(...crNotes(got.v, got.events, got.proposals, live).map(x => ({at: Math.max(x.at, from), el: x.el})));
    revises.push(...(got.v.rounds || []).map(x => ({at: Math.max(crSecs(x.at), from)})));
  }
  rows.push(...crRounds(runs.map(r => ({at: r.at})), revises));
  crPlace(c.msgs, rows);
}

// Opens the Workspace panel of conversation cid on tab name (workflow, deliverables, activity
// or changes), about its run (rid: an earlier run's, when given; dv: a deliverable to show); asked before the run is
// read, it opens once it is.
function crOpenPanel(cid, name, rid, dv){
  const c = crConvs.get(cid);
  if (!c || !c.live) { const k = c || {}; k.want = {panel: name, run: rid, dv}; if (!c) crConvs.set(cid, k); return; }
  // An earlier run: shown in the panel in place of the latest's, until it is closed.
  if (rid && rid !== c.live.rid) { if (!wsNow.earlier || wsNow.earlier.rid !== rid) wsEarlier(crRun(rid, {alive: () => c.page.isConnected})); }
  else wsEarlier(null);
  wsOpen(name, {dv});
}

// The questions conversation cid's latest run waits on, as pages of the question panel
// (page/new_planner.js npAskDraw): each tagged with who asks and the step, answered on its own
// (POST /api/entry-runs/<id>/answer); [] while none.
function crAskPages(cid){
  const c = crConvs.get(cid);
  const v = c && c.live && c.live.v;
  if (!v || v.state !== 'running') return [];
  return crRunAskPages(v, c.live);
}

// Returns: run v's waiting questions as question-panel pages (ctl: its crRun, read again after an
// answer).
function crRunAskPages(v, ctl){
  return (v.asking || []).map(q => ({key: 'run:' + v.run_id + ':' + q.id, tag: q.asker ? T('{who} asks', {who: q.asker}) : T('The run asks'),
    sub: [q.asker === 'Haskap' ? '' : T('through Haskap'), q.step_n ? (q.step_name && q.step_name !== q.asker ? T('step {n} “{name}”', {n: q.step_n, name: q.step_name})
      : T('step {n}', {n: q.step_n})) : ''].filter(Boolean).join(' · '),
    question: q.question, options: q.choices || [], other: q.other !== false || !(q.choices || []).length,
    wait: q.max_s ? T('With no answer in {n} min, it goes on without one.', {n: Math.round(q.max_s / 60)}) : '',
    answer: async a => {
      const r = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/answer',
        {id: q.id, choice: a.choice == null ? null : a.choice, answer: a.other || ''}).catch(e => reachError(e));
      if (r && !r.error && ctl) ctl.again();
      return r && !r.error ? {ok: true} : {ok: false, error: (r && r.error) || T('Not sent.')};
    }}));
}

// What Haskap showed beneath one reply (m.shows, harness.haskap_agents.run_tools): each
// deliverable in its own viewer (page/results.js; a code change as its diff), with what it is
// and Open in Deliverables. cid: the conversation. Returns the elements (kept across redraws).
const crShownCache = new Map();
function crShown(cid, m){
  return (m.shows || []).map(s => {
    const key = cid + ':' + m.at + ':' + s.run_id + ':' + s.id;
    if (crShownCache.has(key)) return crShownCache.get(key);
    const card = el('div', 'cr-card'); card.dataset.part = 'run-shown'; card.dataset.dv = s.id; card.dataset.run = s.run_id;
    const head = el('div', 'cr-card-head'), meta = el('span', 'dim', [s.kind, s.version ? T('version {n}', {n: s.version}) : ''].filter(Boolean).join(' · '));
    const open = el('button', 'link small cr-open', T('Open in Deliverables')); open.type = 'button'; open.dataset.part = 'run-shown-open';
    open.onclick = () => crOpenPanel(cid, 'deliverables', s.run_id, s.id);
    head.append(el('b', null, s.name), meta, open);
    const body = el('div', 'cr-card-body'); body.dataset.part = 'run-shown-body';
    card.append(head, body);
    uiWait(body, crShowInto(body, meta, s), T('Loading…')).catch(e => { if (e.message !== 'locked') body.append(el('p', 'dim', T('It cannot be shown here: {error}', {error: e.message || e}))); });
    crShownCache.set(key, card);
    return card;
  });
}

// Draws deliverable s ({run_id, id}) of its run in body, in its own viewer; meta says its kind,
// version and checks.
async function crShowInto(body, meta, s){
  const rid = encodeURIComponent(s.run_id);
  const out = await api('/api/entry-runs/' + rid + '/deliverables');
  const d = (out.groups || []).flatMap(g => g.deliverables || []).find(x => x.id === s.id);
  if (!d) { body.append(el('p', 'dim', T('It is not among the run’s deliverables any more.'))); return; }
  meta.textContent = [d.kind_name, d.version ? T('version {n}', {n: d.version}) : '', d.check_words].filter(Boolean).join(' · ');
  if (d.view === 'code-diff') {
    const ch = await api('/api/entry-runs/' + rid + '/change');
    const files = ch.files || [];
    if (!files.length) { body.append(el('p', 'dim', ch.why || T('It changed no file.'))); return; }
    meta.textContent += ' · ' + plural(files.length, T('{n} file', {n: files.length}), T('{n} files', {n: files.length})) + ' · +' + ch.added + ' −' + ch.removed;
    for (const f of files.slice(0, 3)) body.append(erDiffFile(f));
    if (files.length > 3) body.append(el('p', 'dim', T('{n} more in Deliverables.', {n: files.length - 3})));
    return;
  }
  const item = (d.items || [])[d.items.length - 1] || {};
  if (!d.renderable || item.n == null) { body.append(el('p', 'dim', T('Haskap cannot show this kind here: open it in Deliverables to download it.'))); return; }
  const res = await api('/api/run/' + rid + '/results');
  const x = (res.results || []).find(r => r.n === item.n);
  if (!x) { body.append(el('p', 'dim', T('It cannot be shown here: download it from Deliverables.'))); return; }
  body.append(resultCard(s.run_id, x));
}

// What Haskap proposed beneath one reply (m.proposals): each change to the running plan as a
// card with Apply and Not now while it is open (POST /api/entry-runs/<id>/proposal), else how it
// was answered. Returns the elements (kept across redraws, refreshed by crPropsRefresh).
const crPropCache = new Map();
function crProposals(cid, m){
  return (m.proposals || []).map(p => {
    const key = p.run_id + ':' + p.id;
    let card = crPropCache.get(key);
    if (!card) { card = el('div', 'cr-prop'); card.dataset.part = 'run-proposal'; card.dataset.id = p.id; card.dataset.run = p.run_id;
      card.dataset.cid = cid; crPropCache.set(key, card); crPropFill(card, null); }
    const c = crConvs.get(cid), live = c && c.live && c.live.rid === p.run_id ? c.live.proposals : (c && c.past.get(p.run_id) || {}).proposals;
    const rec = (live || []).find(x => x.id === p.id);
    if (rec) crPropFill(card, rec);
    return card;
  });
}

// Fills proposal card with rec (its record; null while it is read).
function crPropFill(card, rec){
  const sig = rec ? rec.status + (rec.why || '') : '';
  if (card.dataset.sig === sig && card.childElementCount) return;
  card.dataset.sig = sig; card.textContent = '';
  if (!rec) { card.append(uiWorkingLine('span', T('Reading the proposal…'), 'ui-in dim')); return; }
  card.dataset.status = rec.status;
  card.append(el('b', null, crPropTitle(rec)));
  // (Haskap's own while it drives the run: its message above says why.)
  const drives = rec.kind === 'plan' || rec.kind === 'stop';
  if (rec.kind === 'plan') { const ul = el('ul', 'cr-prop-changes'); ul.dataset.part = 'plan-changes'; for (const c of rec.changes || []) ul.append(el('li', null, crPlanChange(c))); card.append(ul); }
  const why = (rec.kind || 'agent') === 'agent' ? T('It looks at what that step made and passes it on, or sends it back with what to change, at most twice.')
    : rec.kind === 'machine' ? T('Same controls there; what it makes comes back checked.') : T('The rest of the plan stays as it is.');
  if (!drives) card.append(el('span', 'dim', (rec.why ? sentence(rec.why) + ' ' : '') + why));
  else if (rec.status === 'open') card.append(el('span', 'dim', rec.kind === 'plan' && (rec.look || {}).route
    ? T('The route {route} waits for your answer.', {route: rec.look.route}) : T('The run is paused until you answer.')));
  if (rec.status === 'open') {
    const row = el('div', 'cr-prop-acts'), out = el('span', 'dim'); out.setAttribute('role', 'status');
    for (const [dec, words, cls] of rec.kind === 'plan' ? [['approve', T('Change it'), 'primary small'], ['not_now', T('Keep the plan'), 'ghost small']]
      : rec.kind === 'stop' ? [['approve', T('Stop here'), 'primary small'], ['not_now', T('Go on'), 'ghost small']]
      : [['approve', T('Apply'), 'primary small'], ['not_now', T('Not now'), 'ghost small']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = async () => { for (const x of row.querySelectorAll('button')) x.disabled = true;
        const r = await post('/api/entry-runs/' + encodeURIComponent(card.dataset.run) + '/proposal', {id: rec.id, decision: dec}).catch(e => reachError(e));
        if (!r || r.error) { out.textContent = (r && r.error) || T('Not done.'); for (const x of row.querySelectorAll('button')) x.disabled = false; return; }
        crPropFill(card, r.proposal);
        const c = crConvs.get(card.dataset.cid); if (c && c.live) c.live.again(); };
      row.append(b);
    }
    row.append(out); card.append(row);
  } else card.append(el('span', rec.status === 'refused' ? 'problem' : 'dim', {approved: rec.kind === 'stop' ? T('Stopped') : T('Applied.'), not_now: drives ? T('The plan was kept.') : T('Not now.'),
    refused: T('Not changed: {why}', {why: sentence(rec.why)})}[rec.status] || rec.status));
}

// Brings conversation c's proposal cards up to the run's proposals as last read.
function crPropsRefresh(c){
  for (const card of document.querySelectorAll('[data-part=run-proposal]')) {
    if (card.dataset.cid !== c.cid) continue;
    const list = c.live && c.live.rid === card.dataset.run ? c.live.proposals : (c.past.get(card.dataset.run) || {}).proposals;
    const rec = (list || []).find(x => x.id === card.dataset.id);
    if (rec) crPropFill(card, rec);
  }
}
