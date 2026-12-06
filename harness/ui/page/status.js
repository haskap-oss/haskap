// harness/ui/page/status.js
// Purpose: One table of operational states (colour token, glyph, word) and the marks drawn from it, as window.HaskapStatus.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html runHeader, candSt,
//   activityPanel, helperGroup; page/changes.js verdictLine, apvReviewLine; page/search.js
//   searchActivityRows; page/trust.js ckItem, reviewDashboard, reviewSections; page/graph.js
//   stateIcon (all through window.HaskapStatus).
//
// Operational status, the same everywhere: one table of states,
// each with its own colour token (index.html's --st-*, apart from the brand
// blue), its glyph (page/graph.js's, the graph's own) and its word. Colour is
// never the only signal: the page's dots, status words, Activity rows and run
// header draw the state's glyph as a shape and say its word (as text, or as
// the icon's accessible name where the sentence beside it already says it).
//
// Served inside the page after graph.js (harness.ui.server.page_bytes, name
// order), so window.HaskapGraph's glyphs exist when this runs.
(function () {
  'use strict';
  // state: [colour token, word, glyph, hollow (a ring: nothing has happened)]
  const STATES = {
    planned: ['--st-planned', T('Planned'), 'planned', true],
    queued: ['--st-planned', T('Queued'), 'queued', true],
    running: ['--st-running', T('Running'), 'working'],
    retrying: ['--st-retrying', T('Retrying'), 'retrying'],
    repeating: ['--st-retrying', T('Repeating'), 'repeating'],
    waiting: ['--st-waiting', T('Waiting'), 'waiting'],
    paused: ['--st-paused', T('Paused'), 'paused'],
    stopped: ['--st-paused', T('Stopped'), 'stopped'],
    completed: ['--st-completed', T('Completed'), 'completed'],
    warning: ['--st-warning', T('Warning'), 'warning'],
    blocked: ['--st-blocked', T('Blocked'), 'blocked'],
    failed: ['--st-failed', T('Failed'), 'failed'],
    interrupted: ['--st-interrupted', T('Interrupted'), 'interrupted'],
    not_reached: ['--st-not-reached', T('Not reached'), 'not_reached', true],
    skipped: ['--st-skipped', T('Skipped'), 'skipped', true],
    not_applicable: ['--st-not-reached', T('Not applicable'), 'not_applicable', true],
    // A historical record: neutral, read-only (harness/ui/standing.py); never a pass mark.
    record: ['--st-planned', T('Historical record'), 'record'],
    // An open conversation with nothing going on: ready for your next message (a speech bubble
    // in the theme's accent), never the hollow ring of "nothing has happened yet".
    open: ['--accent', T('Open{#a conversation’s status: not finished}'), 'open'],
  };
  // Glyphs of the states the graph does not draw: a record's lines of text.
  const OWN = {record: 'M-2.6 -1.9 H2.6 M-2.6 0 H2.6 M-2.6 1.9 H0.9',
    open: 'M-2.4 -2 H2.4 V1 H-0.4 L-1.9 2.4 V1 H-2.4 Z'};
  // Other names the page's records use for the same states.
  const ALIAS = {working: 'running', run: 'running', active: 'running', admitted: 'running',
    done: 'completed', passed: 'completed', ok: 'completed', finished: 'completed', replayed: 'completed',
    err: 'failed', error: 'failed', errored: 'failed', warn: 'warning', cancelled: 'stopped', ended: 'stopped',
    requested: 'waiting', awaiting: 'waiting', resumable: 'paused', cut: 'interrupted', dormant: 'not_reached',
    not_started: 'planned', refused: 'blocked', superseded: 'completed'};
  // The STATES key for a state or alias; 'planned' for anything unknown.
  const of = s => STATES[s] ? s : ALIAS[s] || 'planned';
  // page/graph.js's glyph paths (window.HaskapGraph.glyphs), or {} when the graph is not loaded.
  const glyphs = () => (window.HaskapGraph && window.HaskapGraph.glyphs) || {};

  // The state's mark as a mask: a disc with its glyph cut out, or for the hollow states a ring with
  // the glyph drawn in it. The element is painted in the state's colour through it, so the glyph is
  // the ground showing through (the colour's contrast with the ground is the glyph's).
  // Inputs: k is a STATES key. Returns: a CSS url("data:image/svg+xml,...") value.
  function maskUrl(k) {
    const [, , gk, hollow] = STATES[k];
    const d = glyphs()[gk] || OWN[gk] || '';
    const path = d ? `<path d='${d}' fill='none' stroke='#000' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/>` : '';
    const svg = hollow
      ? `<svg xmlns='http://www.w3.org/2000/svg' viewBox='-7 -7 14 14'><circle r='5.9' fill='none' stroke='#000' stroke-width='1.6'/>${path}</svg>`
      : `<svg xmlns='http://www.w3.org/2000/svg' viewBox='-7 -7 14 14'><mask id='m'><rect x='-7' y='-7' width='14' height='14' fill='#fff'/>${path}</mask><circle r='6.6' fill='#000' mask='url(#m)'/></svg>`;
    return 'url("data:image/svg+xml,' + encodeURIComponent(svg).replace(/'/g, '%27') + '")';
  }

  // The page's tone classes (ok, err, warn, run, phase-*) and the graph's
  // dot classes (p-*), each read as the state it stands for.
  const TONES = [['ok', 'completed'], ['err', 'failed'], ['warn', 'warning'], ['run', 'running'],
    ['phase-working', 'running'], ['phase-awaiting', 'waiting'], ['phase-blocked', 'failed'],
    ['phase-finished', 'completed'], ['phase-record', 'planned']];
  const GDOT = [['p-running', 'running'], ['p-working', 'running'], ['p-completed', 'completed'],
    ['p-failed', 'failed'], ['p-paused', 'paused'], ['p-waiting', 'waiting'], ['p-ended', 'stopped'],
    ['p-stopped', 'stopped'], ['p-blocked', 'blocked'], ['p-interrupted', 'interrupted'],
    ['p-not_reached', 'not_reached'], ['p-skipped', 'skipped']];
  // The CSS custom properties (--st-c colour, --st-m mask) for state k.
  const vars = k => `--st-c:var(${STATES[k][0]});--st-m:${maskUrl(k)}`;
  const MARKS = ':is(.dot,.g-dot,.st-ic)';
  // The status stylesheet: every mark class (.dot, .g-dot, .st-ic, .badge,
  // .status) painted in its state's colour through its glyph mask, and the
  // Activity row rules. Returns the CSS text.
  function css() {
    let out = `
${MARKS}{--st-c:var(--st-planned);--st-m:${maskUrl('planned')}}
${MARKS}[class]{width:12px;height:12px;background:var(--st-c);border-radius:0;
  -webkit-mask:var(--st-m) center/contain no-repeat;mask:var(--st-m) center/contain no-repeat}
.dot[class]{margin-top:5px}
.st-ic{display:inline-block;flex:none;vertical-align:-1.5px}
:is(.badge,.status){--st-c:var(--st-planned);--st-m:${maskUrl('planned')}}
:is(.badge,.status)[class]::before{width:12px;height:12px;background:var(--st-c);border-radius:0;
  -webkit-mask:var(--st-m) center/contain no-repeat;mask:var(--st-m) center/contain no-repeat}
`;
    for (const [cls, k] of TONES) out += `:is(.dot,.badge,.status).${cls}{${vars(k)}}\n`;
    for (const [cls, k] of GDOT) out += `.g-dot.${cls}{${vars(k)}}\n`;
    // An explicit state wins over a tone.
    for (const k of Object.keys(STATES))
      out += `:is(.dot,.g-dot,.badge,.status,.st-ic).st-${k}{${vars(k)}}\n:is(.badge,.status).st-${k}{color:var(${STATES[k][0]})}\n`;
    // Activity: a row's state as its glyph, its word where the sentence does
    // not say it, and a bar in its colour for work under way or stopped.
    out += `
.tl-what > .st-ic{margin-inline-end:6px}
.tl-tag[data-st]{color:var(--st-c)}
li.tl[data-st]{--st-c:var(--st-planned)}
${Object.keys(STATES).map(k => `li.tl[data-st=${k}]{--st-c:var(${STATES[k][0]})}`).join('\n')}
li.tl:is([data-st=running],[data-st=retrying],[data-st=repeating],[data-st=paused],[data-st=waiting],[data-st=interrupted],[data-st=blocked],[data-st=failed],[data-st=warning]){box-shadow:inset 3px 0 0 var(--st-c)}
li.tl:is([data-st=running],[data-st=retrying],[data-st=repeating]) .tl-what{color:var(--st-c)}
.run-head .headline > .st-ic{width:16px;height:16px;margin-inline-end:8px;vertical-align:-1px}
.activity .act-mark{${vars('planned')};border:0;width:12px;height:12px;border-radius:0;background:var(--st-c);
  -webkit-mask:var(--st-m) center/contain no-repeat;mask:var(--st-m) center/contain no-repeat}
.activity .act.done .act-mark{${vars('completed')};background:var(--st-c)}
.activity .act.going .act-mark{${vars('running')};background:var(--st-c);animation:act-going 1.15s ease-in-out infinite}
.activity .act.refused .act-mark{${vars('warning')};background:var(--st-c)}
/* The step under way pulses until it settles (its green check, or a warning); stilled for
   people who ask for less motion. */
@keyframes act-going{0%,100%{opacity:1}50%{opacity:.35}}
@media (prefers-reduced-motion:reduce){.activity .act.going .act-mark{animation:none}}
`;
    return out;
  }
  // Adds the status stylesheet (css()) to the page head once (#status-style).
  function styles() {
    if (document.getElementById('status-style')) return;
    const st = document.createElement('style'); st.id = 'status-style'; st.textContent = css();
    document.head.appendChild(st);
  }

  // Builds a state's mark: its glyph in its colour, named for a screen reader.
  // Inputs: state is a state or alias; word overrides the state's own word (e.g. "Repeating, round 2").
  // Returns: a span with role img. Side effects: adds the styles once.
  function icon(state, word) {
    styles();
    const k = of(state);
    const e = document.createElement('span');
    e.className = 'st-ic st-' + k; e.dataset.st = k;
    e.setAttribute('role', 'img'); e.setAttribute('aria-label', word || STATES[k][1]);
    e.title = word || STATES[k][1];
    return e;
  }

  // An Activity entry's state (harness/ui/story.py's timeline): work under way again is a retry (an
  // earlier try of the same step in the same round failed or was interrupted) or a repetition (the
  // same step in an earlier round).
  //
  // Whether two timeline entries are the same step: kind, role, builder and check (and candidate,
  // for a check).
  const sameStep = (a, b) => a.kind === b.kind && (a.role || '') === (b.role || '') && (a.builder_id || '') === (b.builder_id || '')
    && (a.check || '') === (b.check || '') && (a.kind !== 'check' || (a.candidate_id || '') === (b.candidate_id || ''));
  // Returns the state key for timeline entry o; ops (the whole timeline) tells a retry or a
  // repetition from a first run. An unknown state reads as 'completed'.
  function activity(o, ops) {
    if (o.event === 'not_reached') return 'not_reached';
    if (o.state === 'skipped') return 'skipped';
    if (o.state === 'failed') return 'failed';
    if (o.kind === 'agent' && (o.result || {}).verdict === 'block') return 'blocked';
    if (o.state === 'interrupted') return 'interrupted';
    if (o.paused) return 'paused';
    if (o.state === 'waiting' || (o.event === 'gate' && o.awaiting)) return 'waiting';
    if (o.state === 'running') {
      const before = (ops || []).filter(p => p !== o && p.kind !== 'event' && sameStep(p, o) && (p.start || '') < (o.start || '~'));
      if (before.some(p => (p.round || 0) === (o.round || 0) && ['failed', 'interrupted'].includes(p.state))) return 'retrying';
      if ((o.round || 0) > 1 && before.some(p => (p.round || 0) < o.round)) return 'repeating';
      return 'running';
    }
    return STATES[o.state] ? o.state : ALIAS[o.state] || 'completed';
  }

  // Returns the run header's state key, from its headline's tone, its phase and the run's facts.
  // Inputs: lv is the run view; tone the headline's tone; phase the run's phase ({phase}); st the
  //   page's run state (inFlight; canAct = waiting for your review).
  function run(lv, tone, phase, st) {
    lv = lv || {};
    if (lv.running || (st && st.inFlight)) return 'running';
    const d = lv.outcome || {}, ph = (phase && phase.phase) || '';
    // A loop's own endings: stopped by something outside the work is
    // blocked, not failed; below its target with the best result kept is a warning.
    if (d.status === 'blocked_external') return 'blocked';
    if (d.status === 'target_unmet') return 'warning';
    if (tone === 'ok') return 'completed';
    if (tone === 'err') return 'failed';
    if (lv.state === 'interrupted') return 'interrupted';
    if (/^paused/.test(d.status || '') || d.status === 'escalated_request_bound') return 'paused';
    // Stopped by you (not paused): its own mark, the one the sidebar row shows too (index.html
    // runItem).
    if (lv.state === 'stopped' && !(phase && phase.paused)) return 'stopped';
    if ((st && st.canAct) || ph === 'awaiting') return 'waiting';
    if (tone === 'warn') return 'warning';
    if (tone === 'run') return 'running';
    return 'planned';
  }

  // A candidate's state (index.html's CAND_STATE), as candSt marks it on the Review and Approve tabs.
  const CANDIDATE = {selected: 'completed', no_change: 'completed', eligible: 'planned', not_selected: 'planned',
    blocked: 'blocked', failed_check: 'failed', incomplete: 'warning', check_incomplete: 'warning',
    unreviewed: 'paused', in_review: 'running', checking: 'running', interrupted: 'interrupted',
    not_reached: 'not_reached', loop_verified: 'completed', loop_not_verified: 'warning', loop_not_selected: 'skipped',
    loop_measured: 'completed', loop_superseded: 'skipped'};
  // The state key for a candidate state (CANDIDATE), else for a general state or alias.
  const candidate = s => CANDIDATE[s] || of(s);

  // The public API; word(s) and token(s) give a state's word and colour token.
  window.HaskapStatus = {STATES, of, icon, activity, run, candidate, styles,
    word: s => STATES[of(s)][1], token: s => STATES[of(s)][0]};
  styles();
})();
