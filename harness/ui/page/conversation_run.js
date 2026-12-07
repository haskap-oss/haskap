// harness/ui/page/conversation_run.js
// Purpose: A run lives in the conversation it was started from. While a run exists, a status
//   strip sits at the top of the conversation (a dot and where it is in words, "step 2 of 4",
//   the agent and model of that step, how long, what it spent of its limit, and Pause, Stop or
//   Resume as the run allows; amber while it waits for you; while it runs, the addresses its
//   entries expose to this computer, with Copy, and its live previews, each with Open); its Workflow (the live graph),
//   Deliverables and Activity open from the strip as a panel beside the chat, the chat staying in
//   view (a full-screen sheet with Close at phone width). The run's progress is quiet one-line
//   notes among the messages ("✓ gitleaks finished · 40 s"), with a divider where it started and
//   one for each later round ("Round 2": Ask for changes, a Fix it, or a new run of the plan);
//   where the run is now and what you can do is Haskap's last card, one per scenario, and the
//   finish card that follows its pull request (page/run_cards.js crCard); what Haskap showed (a deliverable in its own viewer, with Open in
//   Deliverables) and proposed (a change to the running plan, with Apply and Not now) is drawn
//   beneath its reply. A run started from an entry's page, with no conversation, has a page of
//   its own made of the same parts (page/entry_run.js renderEntryRun).
// Used by: page/new_planner.js (renderAgentConversation: crDraw, crAskPages, crOpenPanel),
//   page/entry_run.js (renderEntryRun: crRun, crNotes, crStrip), page/plan.js (Start run, Open
//   the run: crOpenPanel); reads GET /api/entry-runs/<id> and its live, deliverables, change,
//   graph and proposal (harness.ui.host_runs), and POSTs its pause, resume, stop, answer and
//   proposal; the card's presses go through page/run_cards.js. Opening a run's panel closes
//   Haskap's workspace panel (page/workspace_panel.js wsClose): one panel beside the chat.

const CONV_RUN_CSS = `
.cr-strip{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;padding:9px 12px;margin:0 0 14px;
  background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-sm);font-size:14px;min-width:0}
.cr-strip[data-wait]{border-color:var(--st-warning);background:color-mix(in srgb,var(--st-warning) 13%,var(--raised))}
.cr-strip .cr-what{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;min-width:0;flex:1 1 280px}
.cr-strip .cr-what b{white-space:nowrap}
.cr-strip .cr-facts{color:var(--dim);overflow-wrap:anywhere;min-width:0}
.cr-strip .cr-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.cr-strip .cr-acts button{min-height:32px}
.cr-strip .cr-acts button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent-ring);color:var(--ink)}
.cr-strip .cr-said:empty{display:none}.cr-strip .cr-said{font-size:13px;color:var(--dim);flex-basis:100%}
.cr-strip .cr-live{flex-basis:100%;display:grid;gap:6px;min-width:0;padding-top:6px;border-top:1px solid var(--line-soft)}
.cr-live-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;min-width:0}
.cr-live-row code{font-size:13px;overflow-wrap:anywhere;padding:1px 6px;border-radius:min(6px,var(--r-cap));background:var(--panel);border:1px solid var(--line-soft)}
.cr-live-row .dim{font-size:12.5px;flex-basis:100%}
.cr-live-acts{display:flex;flex-wrap:wrap;gap:6px}
.cr-note{margin-block:0;margin-inline:40px 0;color:var(--dim);font-size:13px;line-height:1.45;overflow-wrap:anywhere}
.cr-note[data-tone=bad]{color:var(--st-failed)}.cr-note[data-tone=live]{color:var(--link)}
.cr-divider{display:flex;align-items:center;gap:10px;margin-block:4px;margin-inline:40px 0;color:var(--dim);font-size:13px}
.cr-divider::before,.cr-divider::after{content:'';flex:1;height:1px;background:var(--line)}
.cr-card{border:1px solid var(--line);border-radius:min(10px,var(--r-cap));background:var(--raised);overflow:hidden;margin-top:8px;min-width:0}
.cr-card-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;padding:8px 12px;border-bottom:1px solid var(--line-soft);background:var(--panel)}
.cr-card-head .dim{font-size:12.5px}.cr-card-head .cr-open{margin-inline-start:auto;font-size:13px}
.cr-card-body{padding:10px 12px;max-height:440px;overflow:auto;min-width:0}
.cr-card-body .res-card{border:0;padding:0;background:none}.cr-card-body .res-card > .res-head{display:none}
.cr-prop{border:1px solid var(--line);border-radius:min(10px,var(--r-cap));background:var(--raised);padding:10px 12px;display:grid;gap:6px;margin-top:8px}
.cr-prop .cr-prop-acts{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.cr-prop[data-status=approved]{border-color:var(--st-completed)}
.main.cr-open{padding-inline-end:var(--cr-w)}
.cr-side{--cr-pad:14px;position:absolute;top:0;inset-inline-end:0;bottom:0;width:var(--cr-w);box-sizing:border-box;display:flex;flex-direction:column;
  background:var(--bg);border-inline-start:1px solid var(--line);z-index:30;min-width:0}
.cr-side[hidden]{display:none}
.cr-side-head{display:flex;align-items:center;gap:8px;padding:10px var(--cr-pad);border-bottom:1px solid var(--line-soft)}
.cr-side-head .er-tabs{flex:1;min-width:0}
.cr-side-body{flex:1;min-height:0;overflow:auto;padding:12px var(--cr-pad) 18px;display:grid;align-content:start;gap:12px}
.cr-side-body > section{display:grid;gap:10px;min-width:0}
.cr-side-body .er-graph{height:min(calc(100dvh - 190px),760px);min-height:320px}
.cr-side-body .er-dv{grid-template-columns:1fr}.cr-side-body .er-dv-list{border-inline-end:0;padding-inline-end:0;max-height:260px}
.cr-side-body .er-feed li{grid-template-columns:62px minmax(0,1fr)}.cr-side-body .er-feed-who,.cr-side-body .er-feed-kind{grid-column:2}
:root{--cr-w:clamp(360px,40vw,620px)}
@media (max-width:860px){.main.cr-open{padding-inline-end:0}
  .cr-side{position:fixed;inset:0;width:auto;z-index:80;border-inline-start:0}
  .cr-side-body .er-graph{height:min(calc(100dvh - 140px),680px)}}
@media (max-width:560px){.cr-note,.cr-divider{margin-inline-start:0}.cr-strip{padding:8px 10px}.cr-strip .cr-acts{width:100%}}
`;
(() => { const s = document.createElement('style'); s.id = 'conversation-run-css'; s.textContent = CONV_RUN_CSS; document.head.append(s); })();

// How often a run under way is read again, in milliseconds; and one whose pull request Haskap
// watches (the finish card's stages that can still change).
const CR_POLL = 2000, CR_POLL_PR = 4000;
const CR_WATCHED = ['approving', 'opening', 'open', 'draft', 'review', 'ready', 'failed', 'changes', 'conflict', 'fixing'];
// The panels beside the chat, in order.
const CR_PANELS = [['workflow', T('Workflow')], ['deliverables', T('Deliverables')], ['activity', T('Activity')]];
// Each conversation's run parts, by conversation id: {cid, live (the latest run's crRun), past
// (rid -> {v, events, proposals}), page, msgs, strip, state (holders), want (a panel to open)}.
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
  return T('Run “{step}” on {model}', {step: p.step_name, model: crModel(p.model)});
}

// Returns: The run's quiet notes, [{at (epoch seconds), el}]: each step's end ("✓ gitleaks
// finished · 40 s"), Haskap's checks, a pause, stop or a step moved to another model, an
// answer you gave, a note that reached a step, each change you applied; then, for a run under
// way, the step working now and the questions it waits on. Round dividers are crRounds'.
function crNotes(v, events, proposals, live){
  const out = [], began = {};
  const note = (at, text, tone) => { const p = el('p', 'cr-note', text); p.dataset.part = 'run-note';
    if (tone) p.dataset.tone = tone; out.push({at: crSecs(at), el: p}); };
  for (const e of events || []) {
    if (e.kind === 'step' && e.state === 'working') { began[e.node] = e.at; continue; }
    if (e.kind === 'step') {
      const took = began[e.node] ? ' · ' + crDur(crSecs(e.at) - crSecs(began[e.node])) : '';
      const ok = e.state === 'completed';
      const step = crStepName(v, e.node);
      note(e.at, (ok ? '✓ ' + T('{step} finished', {step}) : '✗ ' + (e.state ? T('{step} ended {state}', {step, state: e.state})
        : T('{step} ended early', {step}))) + took, ok ? '' : 'bad');
      delete began[e.node];
    } else if (e.kind === 'check' && e.check === 'checks') {
      note(e.at, e.verdict === 'passed' ? '✓ ' + T('Haskap’s checks passed') : '✗ ' + T('Haskap’s checks did not pass'), e.verdict === 'passed' ? '' : 'bad');
    } else if (e.kind === 'control') {
      const said = {pause: T('Paused before its next step'), resume: T('Resumed'), stop: T('Stopped'),
        spending_cap: T('Reached its limit')}[e.control];
      if (said) note(e.at, '· ' + said);
      else if (e.control === 'model_moved') note(e.at, '· ' + sentence(e.text));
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
  for (const p of proposals || []) {
    if (!p.decided_at || p.status === 'not_now') continue;
    if (p.status === 'approved') note(p.decided_at, '✓ ' + ((p.kind || 'agent') === 'agent' ? T('You added {name} after {after}', {name: p.name, after: p.after_name})
      : p.kind === 'machine' ? T('You moved “{step}” to {machine} · the Workflow shows it there', {step: p.step_name, machine: p.machine_name})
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
    } else for (const [node] of Object.entries(began)) note(now, '● ' + T('{step} is working…', {step: crStepName(v, node)}), 'live');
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

// The status strip of run v (its live signals activity): a dot and where it is in words with the
// step it is on of all, the agent and model of that step, how long, its spend of its limit; the
// panels' buttons (aria-pressed for the open one) and Pause, Stop or Resume as the run allows.
// Amber (data-wait) while it waits for you. ctl: its crRun.
function crStrip(box, v, activity, ctl){
  box.textContent = '';
  box.className = 'cr-strip'; box.dataset.part = 'run-strip'; box.dataset.run = v.run_id; box.dataset.state = v.state;
  const waits = v.state === 'waiting' || v.state === 'paused' || (v.asking || []).length > 0 || !!v.browser_approval;
  if (waits) box.dataset.wait = '1'; else delete box.dataset.wait;
  const what = el('div', 'cr-what');
  const dot = el('span', 'er-dot'); dot.setAttribute('aria-hidden', 'true');
  dot.dataset.state = waits ? 'waiting' : v.state === 'running' || v.state === 'starting' ? 'working'
    : v.state === 'ended' && v.outcome === 'completed' ? 'completed' : v.state === 'ended' ? 'failed' : 'planned';
  const pr = v.progress || {}, flow = v.flow || [];
  const words = (v.asking || []).length ? T('Waiting for your answer') : entryRunStateWords(v.state, v.outcome);
  const live = ['running', 'starting', 'waiting', 'paused'].includes(v.state);
  const b = el('b', null, words + (live && pr.n && pr.of ? ' · ' + T('step {n} of {of}', {n: pr.n, of: pr.of}) : ''));
  b.dataset.part = 'run-strip-state';
  what.append(dot, b);
  const step = live && pr.n ? flow[pr.n - 1] : null;
  const evs = (activity && activity.all) || [];
  const first = (evs[0] || {}).at || v.started;
  const last = v.state === 'running' ? new Date().toISOString() : ((evs[evs.length - 1] || {}).at || first);
  const mins = first ? Math.max(0, Math.round((new Date(last) - new Date(first)) / 60000)) : null;
  const model = v.calls_model === false ? '' : crModel((step && step.model) || v.model);
  const who = step && step.type !== 'person' ? (model ? T('{name} on {model}', {name: step.entry || step.label, model}) : (step.entry || step.label)) : '';
  const facts = [who, mins != null ? T('{n} min', {n: mins}) : '',
    v.spent_usd != null ? (v.max_usd != null ? T('{spent} of {max}', {spent: money(v.spent_usd), max: money(v.max_usd)}) : money(v.spent_usd))
      : v.max_usd != null ? T('up to {max}', {max: money(v.max_usd)}) : ''].filter(Boolean);
  if (facts.length) { const f = el('span', 'cr-facts', facts.join(' · ')); f.dataset.part = 'run-strip-facts'; what.append(f); }
  const acts = el('div', 'cr-acts'); acts.dataset.part = 'run-strip-acts';
  for (const [k, label] of CR_PANELS) {
    const n = k === 'deliverables' && ctl.dvReady ? ' (' + ctl.dvReady + ')' : '';
    const p = el('button', 'ghost small', label + n); p.type = 'button'; p.dataset.panel = k;
    p.setAttribute('aria-pressed', String(ctl.panel === k));
    p.onclick = () => ctl.panel === k ? ctl.close() : ctl.open(k);
    acts.append(p);
  }
  const say = ctl.said;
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
    x.onclick = () => { if (!confirm(T('Stop this run now? Any question it asked is withdrawn. What it recorded stays, and you can resume it later.'))) return;
      x.disabled = true; entryRunAct(v, 'stop', {}, say, ctl.again); }; acts.append(x); }
  const liveRow = crLive(v, say);
  box.append(what, acts, ...(liveRow ? [liveRow] : []), say);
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

// One run, read while it is under way: its view (GET /api/entry-runs/<id>), its live signals,
// its proposals and its deliverables, with its panels beside the chat (built when first
// opened). hooks: {strip (the strip's element), changed() (after each read that changed
// something), stateInto(el or null) (Haskap's card: where it is and what you can do), poll
// (false: read once), alive() (false once its page is gone), onPanel(name) (a panel opened
// or closed), ask(text) (puts text in its own page's composer, not sent; without it, the
// conversation's)}. Returns {rid, v, act, proposals, panel, dvReady, open(name, dv), close(), again(),
// stop(), said}.
function crRun(rid, hooks){
  const me = {rid, v: null, proposals: [], panel: '', dvReady: 0, said: el('span', 'cr-said'), stopped: false};
  me.said.setAttribute('role', 'status'); me.said.dataset.part = 'run-strip-said';
  // The panels, built off the page: their parts are entry_run.js's own.
  const side = el('aside', 'cr-side'); side.dataset.part = 'run-side'; side.hidden = true;
  side.setAttribute('aria-label', T('Run')); side.dataset.run = rid;
  const head = el('div', 'cr-side-head'), tabs = el('div', 'er-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', T('Run'));
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'run-side-close';
  close.onclick = () => me.close();
  head.append(tabs, close);
  const body = el('div', 'cr-side-body'), panels = {};
  for (const [k, words] of CR_PANELS) {
    const t = el('button', 'er-tab', words); t.type = 'button'; t.setAttribute('role', 'tab'); t.dataset.tab = k; t.id = 'er-tab-' + k;
    t.onclick = () => me.open(k); tabs.append(t);
    const p = el('section', 'er-panel'); p.setAttribute('role', 'tabpanel'); p.setAttribute('aria-labelledby', t.id);
    p.dataset.part = 'entry-run-' + k; p.hidden = true; panels[k] = p; body.append(p);
  }
  side.append(head, body);
  // On the page from the start, hidden: its tabs are there to be pressed (page/index.html's
  // render takes it off with the page).
  { const main = document.querySelector('.main'); if (main && hooks.strip) main.append(side); }
  side.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); me.close(); } });
  const delivered = el('div'); delivered.dataset.part = 'entry-run-deliverable-list';
  const publishBox = el('section', 'er-publish'); publishBox.dataset.part = 'entry-run-publish'; publishBox.hidden = true;
  const checksBox = el('section', 'er-checks'); checksBox.dataset.part = 'entry-run-checks'; checksBox.hidden = true;
  const results = el('section'); results.dataset.part = 'entry-run-results';
  panels.deliverables.append(delivered, publishBox, checksBox, results);
  me.act = erActivity(panels.activity, rid);
  const estimate = el('p', 'dim er-totals'); estimate.dataset.part = 'estimate-actual'; estimate.hidden = true;
  panels.activity.querySelector('[data-part=entry-run-activity-totals]').after(estimate);
  const happened = el('section'), output = el('section');
  happened.dataset.part = 'entry-run-events'; output.dataset.part = 'entry-run-output';
  panels.activity.append(happened, output);
  // The Workflow graph's step buttons (page/graph.js): Watch its output opens Activity showing
  // that step only; Ask Haskap about it puts "Tell me about the <step> step" in the chat box, not
  // sent (hooks.ask: a run's own page's composer; else the conversation's), the panel closed
  // where it covers the chat (phone width).
  const graphHooks = {
    watchStep: s => { me.open('activity'); me.act.only(s.node, s.name); },
    askAbout: s => {
      if (matchMedia('(max-width:860px)').matches) me.close();
      if (hooks.ask) { hooks.ask(s.text); return; }
      const i = document.getElementById('input'); if (!i) return;
      i.value = s.text; i.dispatchEvent(new Event('input', {bubbles: true}));
      i.focus(); i.selectionStart = i.selectionEnd = s.text.length;
    }};
  // Opens panel name beside the chat (with deliverable dv chosen in Deliverables).
  me.open = (name, dv) => {
    if (!panels[name]) return;
    // One panel beside the chat at a time: Haskap's workspace closes (page/workspace_panel.js).
    if (typeof wsClose === 'function') wsClose(true);
    if (!side.isConnected) { const main = document.querySelector('.main'); if (main) main.append(side); }
    me.panel = name; side.hidden = false;
    const main = document.querySelector('.main'); if (main) main.classList.add('cr-open');
    for (const t of tabs.children) t.setAttribute('aria-selected', String(t.dataset.tab === name));
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== name;
    if (dv) { const st = erDvState.get(rid) || {q: '', kind: 'all', come: true, sel: ''}; st.sel = dv; erDvState.set(rid, st); dvKey = ''; }
    if (name === 'workflow') erGraph(panels.workflow, rid, graphHooks);
    if (name === 'deliverables' && dvKey === '') { dvKey = 'x'; erDeliverables(delivered, rid).then(o => { if (o) me.dvReady = o.ready || 0; }); }
    if (hooks.onPanel) hooks.onPanel(name);
    if (me.v && hooks.strip) crStrip(hooks.strip, me.v, me.act, me);
    const t = tabs.querySelector('[aria-selected=true]'); if (t && !side.contains(document.activeElement)) t.focus({preventScroll: true});
  };
  me.close = () => {
    me.panel = ''; side.hidden = true;
    const main = document.querySelector('.main'); if (main) main.classList.remove('cr-open');
    if (hooks.onPanel) hooks.onPanel('');
    if (me.v && hooks.strip) crStrip(hooks.strip, me.v, me.act, me);
  };
  me.stop = () => { me.stopped = true; me.close(); side.remove(); };
  let lastKey = '', liveKey = '', dvKey = '', resultsKey = null, note = '';
  me.again = () => { lastKey = ''; setTimeout(tick, 300); };
  const select = k => me.open(k);
  const tick = async () => {
    if (me.stopped || (hooks.alive && !hooks.alive())) { me.stop(); return; }
    let v;
    try { v = await api('/api/entry-runs/' + encodeURIComponent(rid)); }
    catch (err) { if (err.message !== 'locked' && !me.stopped) { me.said.textContent = T('Could not read this run: {error}', {error: err.message}); setTimeout(tick, CR_POLL * 3); } return; }
    if (me.stopped) return;
    if (v.error) { me.said.textContent = v.error; return; }
    const live = await me.act.read().catch(() => null);
    const props = await api('/api/entry-runs/' + encodeURIComponent(rid) + '/proposal').catch(() => ({}));
    if (me.stopped) return;
    me.v = v; me.proposals = props.proposals || [];
    const key = JSON.stringify([v.state, v.busy, v.can, v.question, v.detail, v.events.length, v.output, v.pause_asked, v.applied, v.refused, v.publish,
      (v.browser || []).length, v.browser_approval, (v.asking || []).map(q => q.id).join(','), (v.checks || []).map(c => c.check + c.status), v.needs_you,
      (v.explanations || []).length, (v.estimate || {}).actual, (v.connect || []).map(n => n.id || n.account.id), v.progress, v.rounds,
      me.proposals.map(p => p.id + p.status), v.finish, v.decision, v.budget, v.plan_limit, v.failure, v.left, v.scheduled, (v.retries || []).length]);
    const lk = JSON.stringify([v.state, v.spent_usd, live && live.count, live && (live.notes || []).map(n => n.id), v.progress,
      (v.previews || []).map(p => p.step + ':' + p.port), (v.exposed || []).map(x => x.address)]);
    if (key !== lastKey) {
      lastKey = key;
      entryRunEvents(happened, v); entryRunChecks(checksBox, v); entryRunEstimate(estimate, v); entryRunPublish(publishBox, v, me.again);
      output.textContent = '';
      if (v.output) output.append(el('h3', null, T('What it printed')), el('pre', 'er-output', v.output));
      // Haskap's last card: one per scenario (page/run_cards.js).
      if (hooks.stateInto) hooks.stateInto(crCard(v, {say: me.said, again: me.again, select, getNote: () => note, setNote: n => { note = n; }}));
    }
    crAfterRead(v, me);
    const dk = JSON.stringify([live && live.files, live && live.count, v.state]);
    if (dk !== dvKey) { dvKey = dk; erDeliverables(delivered, rid).then(o => { if (o && o.ready !== me.dvReady) { me.dvReady = o.ready || 0; if (hooks.strip) crStrip(hooks.strip, me.v, me.act, me); } }); }
    const finished = v.events.filter(x => x.event === 'adapter_finished').length;
    if (finished !== resultsKey) {
      resultsKey = finished; results.textContent = '';
      const more = el('details', 'er-more'); more.append(el('summary', null, T('Every result in its viewer')));
      if (finished) resultsPanel({run_id: rid}, more); else more.append(el('p', 'dim', T('Nothing yet.')));
      results.append(more);
    }
    if (key + lk !== liveKey) { liveKey = key + lk; if (hooks.strip) crStrip(hooks.strip, v, me.act, me); if (hooks.changed) hooks.changed(me); }
    const going = ['running', 'starting', 'waiting', 'paused'].includes(v.state) || v.busy || (v.connect || []).length;
    // Its pull request, watched by Haskap, changes the finish card in place: read less often.
    const watching = (v.finish && CR_WATCHED.includes(v.finish.stage)) || v.scheduled;
    if (hooks.poll !== false && (going || watching)) setTimeout(tick, going ? CR_POLL : CR_POLL_PR);
  };
  me.tick = tick;
  tick();
  return me;
}

// Draws conversation view v's run parts on its page (page/new_planner.js draw: msgs, its
// messages with data-at): the latest run's strip at the top of page and Haskap's card for it at
// the end, every run's quiet notes and round dividers among the messages, and what Haskap
// showed and proposed beneath its replies. Called after every draw of the conversation.
function crDraw(cid, v, page, msgs){
  let c = crConvs.get(cid);
  if (!c || c.page !== page) {
    if (c && c.live) c.live.stop();
    const strip = el('div', 'cr-strip'); strip.hidden = true;
    const state = el('div'); state.dataset.part = 'run-state-holder';
    page.prepend(strip); page.append(state);
    c = {cid, page, strip, state, live: null, past: new Map(), want: (crConvs.get(cid) || {}).want || null};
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
    c.live = crRun(latest, {strip: c.strip, alive: () => page.isConnected && (typeof renderSeq === 'undefined' || renderSeq === mine),
      stateInto: card => { c.state.textContent = ''; if (card) { const m = el('div', 'np-msgs'); const d = el('div', 'np-msg');
        d.dataset.who = 'planner'; d.dataset.mark = ''; d.dataset.logo = ''; d.dataset.part = 'run-state-card';
        d.append(el('div', 'np-who', 'Haskap'), card); m.append(d); c.state.append(m); } },
      changed: () => { c.strip.hidden = false; crPlaceAll(c, v); if (typeof npAskDraw === 'function') npAskDraw(cid); crPropsRefresh(c);
        // (The chat box waits while a question does: Send and its words follow.)
        if (typeof updateComposer === 'function' && typeof view !== 'undefined' && view.kind === 'planner' && view.id === cid) updateComposer(); },
      onPanel: name => { if (typeof view !== 'undefined' && view.kind === 'planner' && view.id === cid) {
        view.tab = name; const want = hashOf(view); if (location.hash !== want) history.replaceState(null, '', want); } }});
    // A panel asked for (an old run page's address, Open the run, #planner/<id>/<panel>).
    const want = c.want || (typeof view !== 'undefined' && view.kind === 'planner' && view.id === cid && view.tab ? {panel: view.tab} : null);
    c.want = null;
    if (want && want.panel) setTimeout(() => crOpenPanel(cid, want.panel, want.run, want.dv), 0);
  }
  // The earlier runs' notes, read once.
  for (const r of runs.slice(0, -1)) if (!c.past.has(r.run_id)) {
    c.past.set(r.run_id, {v: null, events: [], proposals: []});
    crReadOnce(r.run_id).then(got => { c.past.set(r.run_id, got); crPlaceAll(c, v); });
  }
  c.strip.hidden = !c.live || !c.live.v;
  crPlaceAll(c, v);
}

// Reads run rid once (its view, every live signal, its proposals) for its notes.
// Returns: {v, events, proposals}.
async function crReadOnce(rid){
  const e = encodeURIComponent(rid);
  const v = await api('/api/entry-runs/' + e).catch(() => null);
  const events = [];
  let cur = '', got;
  do { got = await api('/api/entry-runs/' + e + '/live' + (cur ? '?after=' + encodeURIComponent(cur) : '')).catch(() => null);
    if (!got) break; events.push(...(got.events || [])); cur = got.next; } while (got.more);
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

// Opens panel name of conversation cid's run (rid: an earlier run's, when given; dv: a
// deliverable to show in Deliverables) beside the chat; asked before the run is read, it opens
// once it is.
function crOpenPanel(cid, name, rid, dv){
  const c = crConvs.get(cid);
  if (!c || !c.live) { const k = c || {}; k.want = {panel: name, run: rid, dv}; if (!c) crConvs.set(cid, k); return; }
  if (rid && rid !== c.live.rid) {
    // An earlier run: its panels in place of the latest's, read once.
    const was = c.live; c.past.set(was.rid, {v: was.v, events: was.act.all, proposals: was.proposals}); was.stop();
    const mine = typeof renderSeq !== 'undefined' ? renderSeq : 0;
    c.live = crRun(rid, {strip: c.strip, poll: false, alive: () => c.page.isConnected && (typeof renderSeq === 'undefined' || renderSeq === mine),
      changed: () => { c.strip.hidden = false; }});
    setTimeout(() => c.live.open(name, dv), 0);
    return;
  }
  c.live.open(name, dv);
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
    sub: T('through Haskap') + (q.step_n ? ' · ' + (q.step_name && q.step_name !== q.asker ? T('step {n} “{name}”', {n: q.step_n, name: q.step_name})
      : T('step {n}', {n: q.step_n})) : ''),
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
    crShowInto(body, meta, s).catch(e => { if (e.message !== 'locked') body.append(el('p', 'dim', T('It cannot be shown here: {error}', {error: e.message || e}))); });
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
  if (!rec) { card.append(el('span', 'dim', T('Reading the proposal…'))); return; }
  card.dataset.status = rec.status;
  card.append(el('b', null, crPropTitle(rec)));
  const why = (rec.kind || 'agent') === 'agent' ? T('It looks at what that step made and passes it on, or sends it back with what to change, at most twice.')
    : rec.kind === 'machine' ? T('Same controls there; what it makes comes back checked.') : T('The rest of the plan stays as it is.');
  card.append(el('span', 'dim', (rec.why ? sentence(rec.why) + ' ' : '') + why));
  if (rec.status === 'open') {
    const row = el('div', 'cr-prop-acts'), out = el('span', 'dim'); out.setAttribute('role', 'status');
    for (const [dec, words, cls] of [['approve', T('Apply'), 'primary small'], ['not_now', T('Not now'), 'ghost small']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = async () => { for (const x of row.querySelectorAll('button')) x.disabled = true;
        const r = await post('/api/entry-runs/' + encodeURIComponent(card.dataset.run) + '/proposal', {id: rec.id, decision: dec}).catch(e => reachError(e));
        if (!r || r.error) { out.textContent = (r && r.error) || T('Not done.'); for (const x of row.querySelectorAll('button')) x.disabled = false; return; }
        crPropFill(card, r.proposal);
        const c = crConvs.get(card.dataset.cid); if (c && c.live) c.live.again(); };
      row.append(b);
    }
    row.append(out); card.append(row);
  } else card.append(el('span', rec.status === 'refused' ? 'problem' : 'dim', {approved: T('Applied.'), not_now: T('Not now.'),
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
