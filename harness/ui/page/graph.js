// harness/ui/page/graph.js
// Purpose: Renders a catalog entry's graph, a Haskap plan's or saved workflow's graph and a host
//   run's live Workflow graph as interactive SVG (layout, pan and zoom, details panel, PNG export).
// Used by: inlined into the page by harness.ui.server.page_bytes; window.HaskapGraph's mountGraph
//   and unmount: page/catalog.js (an entry's graph, GET /api/catalog/<id>/graph), page/plan.js,
//   page/new_planner.js and page/myagents.js (a workflow's graph, harness/ui/plan_graph.py),
//   page/entry_run.js and page/conversation_run.js (a host run's live Workflow graph,
//   GET /api/entry-runs/<id>/graph, with its step buttons), page/voice_call.js (exportSvg: a
//   plan's graph as a picture on the call's slides); page/plan.js (askedWords, timeBasis);
//   page/status.js (HaskapGraph.glyphs).
//
// The graphs it draws are made by harness/entries/entry_graph.py (an entry's own steps with
// Haskap's ring around them) and harness/ui/plan_graph.py (a workflow of entries, each a group
// that folds into one card; a live run's states and step details from harness/ui/host_runs.py and
// harness/ui/step_details.py). Rows of stages, rounds as a loop box, a step that repeats as a box
// round its card, revisions as lanes back; pan, zoom, fit, keyboard and touch. Read-only: nothing
// here dispatches work, edits a workflow or reaches a provider.
//
// Kept in its own file (served inside the page, harness/ui/server.py page_bytes).
(function () {
  'use strict';
  const SVG = 'http://www.w3.org/2000/svg';
  // Card sizes by kind.
  // (Any other kind, as plan_graph's "tool" card, is drawn at an agent's size.)
  const SIZE = {agent: [220, 72], check: [156, 40], io: [252, 58], human: [156, 40], group: [252, 66]};
  const STATE_WORD = {planned: T('Planned'), queued: T('Queued'), working: T('Working'), waiting: T('Waiting'),
    paused: T('Paused'), completed: T('Completed'), failed: T('Failed'), stopped: T('Stopped'),
    skipped: T('Skipped'), not_reached: T('Not reached'), superseded: T('Replaced'), blocked: T('Blocked'),
    interrupted: T('Interrupted'), retrying: T('Retrying'), repeating: T('Repeating'), running: T('Running'),
    warning: T('Warning'), refused: T('Refused'), not_applicable: T('Not applicable')};
  // One glyph per state, so a state is never told by colour alone (the
  // Activity rows, dots and status words draw the same ones: page/status.js).
  // Working: a play mark; a retry or repetition: a circular arrow;
  // interrupted: a break; skipped: passed over; not reached: a dash.
  const GLYPH = {
    completed: 'M-3.2 0.2 L-1 2.5 L3.4 -2.3', failed: 'M-2.6 -2.6 L2.6 2.6 M2.6 -2.6 L-2.6 2.6',
    paused: 'M-1.6 -2.8 L-1.6 2.8 M1.6 -2.8 L1.6 2.8', stopped: 'M-2.4 -2.4 H2.4 V2.4 H-2.4 Z',
    waiting: 'M0 -3 V0 L2.2 1.6', queued: 'M-2.6 0 H-1.6 M-0.5 0 H0.5 M1.6 0 H2.6',
    skipped: 'M-2.9 -2.4 L-0.5 0 L-2.9 2.4 M0.3 -2.4 L2.7 0 L0.3 2.4', not_reached: 'M-2.8 0 H2.8',
    working: 'M-1.3 -2.7 L2.7 0 L-1.3 2.7 Z', planned: '',
    retrying: 'M2.7 1.2 A2.9 2.9 0 1 1 1.7 -2.4 M1.9 -4.3 L1.7 -2.3 L-0.3 -2.1',
    repeating: 'M2.7 1.2 A2.9 2.9 0 1 1 1.7 -2.4 M1.9 -4.3 L1.7 -2.3 L-0.3 -2.1',
    warning: 'M0 -3.2 V0.6 M0 2.6 V2.8',
    blocked: 'M-2.4 2.4 L2.4 -2.4', interrupted: 'M0.9 -3.3 L-1.6 0.3 H1.6 L-0.9 3.3'};
  GLYPH.running = GLYPH.working;
  // A step a historical record cannot take (its approval): a dash struck
  // through, its own shape (never told from Not reached by its word alone).
  GLYPH.not_applicable = 'M-2.8 0 H2.8 M-1.3 2.6 L1.3 -2.6';
  // A historical record: lines of text, neutral (the same mark as page/status.js).
  GLYPH.record = 'M-2.6 -1.9 H2.6 M-2.6 0 H2.6 M-2.6 1.9 H0.9';
  // Refused (a helper the delegation limits did not start): Activity's mark for it (page/status.js).
  GLYPH.refused = GLYPH.blocked;
  // Mounted graphs by key: each one's state object (st).
  const graphs = new Map();
  let measureCtx = null, fontFamily = '';
  // While an export is drawn: every text whole (fitFull), how much wider than
  // its room the widest one was (fitNeed), and the card widths that makes
  // (wide, by node id; sizeOf).
  let fitFull = false, fitNeed = 0, wide = null;

  // ------------------------------------------------------------ small helpers
  // An HTML element with an optional class and text.
  function h(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  // An SVG element with the given attributes (null ones left out), appended to parent when given.
  // Returns: the element.
  function s(tag, attrs, parent) {
    const e = document.createElementNS(SVG, tag);
    for (const k in attrs || {}) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  // The DOM id of node id's card in graph st (its prefix plus a sanitised id).
  const domId = (st, id) => (st.pfx || '') + 'gnode-' + String(id).replace(/[^A-Za-z0-9_-]/g, '_');
  // Returns text shortened with "…" to fit max pixels at the given font size and weight (measured on
  // a canvas). While an export is drawn (fitFull) it is kept whole and the overflow is recorded in
  // fitNeed.
  function fit(text, px, weight, max) {
    text = String(text || '');
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = (weight || 400) + ' ' + px + 'px ' + (fontFamily || 'sans-serif');
    if (measureCtx.measureText(text).width <= max) return text;
    if (fitFull) { fitNeed = Math.max(fitNeed, measureCtx.measureText(text).width - max); return text; }
    let lo = 0, hi = text.length;
    while (lo < hi) { const m = (lo + hi + 1) >> 1;
      if (measureCtx.measureText(text.slice(0, m) + '…').width <= max) lo = m; else hi = m - 1; }
    return text.slice(0, lo).trimEnd() + '…';
  }
  // A duration in seconds in words, as a step's details say it ("45 s", "3 min 12 s", "1 h 4 min");
  // '' when unknown.
  function durWords(sec) {
    if (sec == null || !isFinite(sec)) return '';
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return T('{n} s', {n: sec});
    const m = Math.floor(sec / 60), r = sec % 60;
    if (m < 60) return r ? T('{m} min {s} s', {m, s: r}) : T('{n} min', {n: m});
    return m % 60 ? T('{h} h {m} min', {h: Math.floor(m / 60), m: m % 60}) : T('{n} h', {n: Math.floor(m / 60)});
  }
  const MONTH_NAMES = [T('January'), T('February'), T('March'), T('April'), T('May'), T('June'), T('July'), T('August'), T('September'),
    T('October'), T('November'), T('December')];
  const DAY_NAMES = [T('Sunday'), T('Monday'), T('Tuesday'), T('Wednesday'), T('Thursday'), T('Friday'), T('Saturday')];
  // When a standing request was said (its local date, "YYYY-MM-DD"), as the reason beside the setting
  // it decided: "you asked today", "you asked yesterday", "you asked on Tuesday" within the last 7
  // days, else "you asked on 3 November" (with the year when it is not this one). Several requests:
  // the latest. '' when none has a date. now: the time it is said at (tests).
  function askedWords(asked, now) {
    const days = (asked || []).map(a => /^(\d{4})-(\d{2})-(\d{2})$/.exec(String((a && a.said) || '')))
      .filter(Boolean).map(m => new Date(+m[1], +m[2] - 1, +m[3]));
    if (!days.length) return '';
    const d = days.reduce((a, b) => (b > a ? b : a));
    const t = now ? new Date(now) : new Date(), today = new Date(t.getFullYear(), t.getMonth(), t.getDate());
    const ago = Math.round((today - d) / 86400000);
    if (ago <= 0) return T('you asked today');
    if (ago === 1) return T('you asked yesterday');
    if (ago < 7) return T('you asked on {day}', {day: DAY_NAMES[d.getDay()]});
    return d.getFullYear() !== today.getFullYear() ? T('you asked on {date} {month} {year}', {date: d.getDate(), month: MONTH_NAMES[d.getMonth()], year: d.getFullYear()})
      : T('you asked on {date} {month}', {date: d.getDate(), month: MONTH_NAMES[d.getMonth()]});
  }

  // ------------------------------------------------------------------ styles
  // Adds the graph's stylesheet to the page head once (#graph-style).
  function styles() {
    if (document.getElementById('graph-style')) return;
    const st = document.createElement('style'); st.id = 'graph-style';
    st.textContent = `
/* Graph-only neutral, loop and state colours derive from the active workspace palette.
   CSS references keep an already-mounted graph live during custom colour edits;
   they never capture the page's initial light/dark tokens. States keep their
   distinct glyphs, words and line patterns; the graph does not import fixed
   red/blue status frames from the app's separate operational palette. */
.g-host{position:relative;display:flex;flex-direction:column;gap:8px;margin-top:6px;
  --pend:color-mix(in srgb,var(--dim) 26%,var(--bg));--skip:var(--dim);
  --round:var(--accent);--round-bg:color-mix(in srgb,var(--accent) 8%,var(--bg));
  --line-soft:color-mix(in srgb,var(--line) 50%,var(--bg));
  --st-running:var(--accent);--st-retrying:var(--accent);--st-warning:var(--accent);
  --st-waiting:var(--dim);--st-paused:var(--dim);--st-interrupted:var(--dim);
  --st-failed:var(--ink);--st-blocked:var(--ink);--st-completed:var(--dim);
  --st-planned:var(--dim);--st-not-reached:var(--dim);--st-skipped:var(--dim);--st-on:var(--bg);
  --gw:max(100%,min(1240px,calc(100vw - 344px)));width:var(--gw);margin-inline-start:calc((100% - var(--gw)) / 2)}
@media (max-width:860px){.g-host{width:100%;margin-inline-start:0}}
.g-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;justify-content:space-between}
.g-status{display:flex;align-items:center;gap:8px;font-size:13.5px;color:var(--ink);min-width:0;flex-wrap:wrap}
.g-status .g-chip{font-weight:600}
.g-tools{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.g-tools button{min-height:32px;padding:0 10px;font-size:13.5px}
.g-tools button.g-icon{width:34px;padding:0;font-size:17px;line-height:1}
.g-tools .g-short{display:none;width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.g-chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:var(--r-pill);padding:2px 10px;font-size:12.5px;background:var(--raised)}
.g-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));background:var(--pend);display:inline-block;flex:none}
.g-dot.p-running,.g-dot.p-working{background:var(--st-running)} .g-dot.p-completed{background:var(--st-completed)}
.g-dot.p-record{background:var(--dim)} .g-dot.p-failed{background:var(--st-failed)} .g-dot.p-paused,.g-dot.p-waiting,.g-dot.p-ended,.g-dot.p-stopped{background:var(--st-warning)}
.g-canvas{position:relative;height:min(70vh,760px);min-height:420px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--bg);overflow:hidden;overflow:clip;
  background-image:radial-gradient(var(--line-soft) 1px,transparent 1px);background-size:22px 22px}
.g-canvas svg{width:100%;height:100%;display:block;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none}
/* A graph is drawn left to right on every page: on a right-to-left page its drawing (and its
   map) stays left to right, each label still reading its own way (unicode-bidi:plaintext), while
   the toolbar, the overview column, the stages list and the details panel are mirrored with the
   page (the column on the left, the panel at the left edge). */
.g-canvas svg,.g-mini svg{direction:ltr}
.g-canvas svg text{unicode-bidi:plaintext}
.g-canvas svg.g-dragging{cursor:grabbing}
.g-canvas svg:focus{outline:none}
.g-legend{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--dim);align-items:center}
.g-legend span{display:inline-flex;align-items:center;gap:5px}
.g-legend svg{overflow:visible}
.g-legend details summary{cursor:pointer}
.g-row-label{font-size:11px;letter-spacing:.08em;text-transform:uppercase;font-weight:700;fill:var(--faint)}
.g-loop{fill:var(--round-bg);stroke:var(--round);stroke-width:1.2;opacity:.85}
.g-loop-label{font-size:11.5px;font-weight:600;fill:var(--round)}
.g-repeat-glyph{fill:none;stroke:var(--round);stroke-width:1.3;stroke-linecap:round;stroke-linejoin:round}
.g-edge{fill:none;stroke:var(--faint);stroke-width:1.5}
.g-edge.e-planned{stroke:var(--pend);stroke-width:1.3}
.g-edge.k-revision{stroke:var(--st-warning);stroke-width:1.6}
.g-edge.k-revision.e-planned{stroke:var(--skip)}
.g-elabel{font-size:11px;fill:var(--dim);paint-order:stroke;stroke:var(--bg);stroke-width:4px;stroke-linejoin:round}
.g-elabel.k-revision{fill:var(--st-warning)}
.g-node{cursor:pointer;outline:none}
.g-node .g-card{fill:var(--raised);stroke:var(--line);stroke-width:1.2;filter:drop-shadow(0 1px 1.5px color-mix(in srgb,var(--ink) 9%,transparent))}
.g-node .g-bar-l{fill:var(--pend)}
.g-node .g-title{font-size:13px;font-weight:650;fill:var(--ink)}
.g-node .g-model{font-size:12px;fill:var(--dim)}
.g-node .g-meta{font-size:11px;fill:var(--faint)}
.g-node.s-working .g-meta{fill:var(--st-running);font-weight:650}
.g-node .g-word{font-size:11px;font-weight:650;fill:var(--dim)}
.g-node .g-glyph circle{fill:var(--pend)} .g-node .g-glyph path{fill:none;stroke:var(--st-on);stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.g-node:is(.s-working,.s-running,.s-retrying,.s-repeating,.s-warning,.s-refused) .g-glyph path{stroke:var(--on-accent)}
.g-node .g-ring{fill:none;stroke:var(--st-running);stroke-width:2;opacity:0}
.g-node .g-focus{fill:none;stroke:var(--accent);stroke-width:2.4;opacity:0}
.g-node:focus-visible .g-focus{opacity:1}
.g-node.g-sel .g-focus{opacity:1;stroke-width:2.8}
.g-node.s-working .g-card{stroke:var(--st-running);stroke-width:1.6}
.g-node.s-working .g-glyph circle,.g-node.s-working .g-bar-l{fill:var(--st-running)}
.g-node.s-working .g-ring{opacity:.5;animation:g-pulse 1.6s ease-out infinite;transform-box:fill-box;transform-origin:center}
@keyframes g-pulse{0%{transform:scale(.7);opacity:.6}100%{transform:scale(1.8);opacity:0}}
.g-node .g-halo{fill:none;stroke:var(--st-running);stroke-width:5;opacity:0}
.g-node.s-working .g-halo{opacity:.28;animation:g-breathe 2.4s ease-in-out infinite}
@keyframes g-breathe{0%,100%{opacity:.1}50%{opacity:.42}}
.g-node.s-working .g-title{fill:var(--ink)}
.g-node.s-waiting .g-halo{opacity:.22;stroke:var(--st-warning)}
.g-node.s-completed .g-glyph circle,.g-node.s-completed .g-bar-l{fill:var(--st-completed)}
.g-node.s-failed .g-glyph circle,.g-node.s-failed .g-bar-l{fill:var(--st-failed)} .g-node.s-failed .g-card{stroke:var(--st-failed);stroke-opacity:.55}
.g-node.s-paused .g-glyph circle,.g-node.s-paused .g-bar-l,.g-node.s-waiting .g-glyph circle,.g-node.s-waiting .g-bar-l,
.g-node.s-stopped .g-glyph circle,.g-node.s-stopped .g-bar-l{fill:var(--st-warning)}
.g-node.s-paused .g-card,.g-node.s-waiting .g-card{stroke:var(--st-warning);stroke-opacity:.6}
.g-node.s-queued .g-glyph circle{fill:var(--skip)}
.g-node.s-planned .g-glyph circle,.g-node.s-not_reached .g-glyph circle,.g-node.s-skipped .g-glyph circle{fill:none;stroke:var(--skip);stroke-width:1.4}
.g-node.s-not_reached .g-glyph path,.g-node.s-skipped .g-glyph path{stroke:var(--skip)}
.g-node.s-planned .g-card,.g-node.s-not_reached .g-card,.g-node.s-skipped .g-card,.g-node.s-queued .g-card{fill:var(--bg);filter:none}
.g-node.s-not_reached,.g-node.s-skipped{opacity:.72}
/* A workflow's boundary (what it uses, what it produces) and Haskap's shared gates: drawn at full
   strength, set apart by shape and fill, never by fading. */
.g-node.k-io .g-card{fill:var(--accent-soft);stroke:var(--accent);stroke-width:1.2;stroke-dasharray:none}
.g-node.k-io .g-bar-l,.g-node.k-io .g-glyph{display:none}
.g-node.k-io .g-title{font-weight:700}
.g-node.g-haskap .g-card{fill:var(--panel);stroke-dasharray:none}
.g-panel{position:absolute;top:10px;inset-inline-end:10px;bottom:10px;width:340px;max-width:calc(100% - 20px);overflow:auto;background:var(--raised);
  border:1px solid var(--line);border-radius:var(--r-card);box-shadow:var(--shadow-lg);padding:14px 16px;font-size:13.5px;z-index:3}
.g-panel[hidden]{display:none}
.g-panel h3{margin:0;font-size:16px;display:flex;align-items:center;gap:8px;padding-inline-end:34px}
.g-panel .g-close{position:absolute;top:8px;inset-inline-end:8px;width:32px;min-height:32px;padding:0;font-size:18px;line-height:1}
.g-panel dl{display:grid;grid-template-columns:96px 1fr;gap:6px 10px;margin:12px 0 0}
.g-panel dt{color:var(--dim);font-size:12.5px} .g-panel dd{margin:0;min-width:0;overflow-wrap:anywhere}
.g-panel .g-sub{color:var(--dim);font-size:12.5px;margin-top:3px}
.g-panel .g-note{margin-top:10px;padding:8px 10px;border-radius:var(--r-box);background:var(--panel);border-inline-start:3px solid var(--pend);font-size:13px;white-space:pre-line}
.g-panel .g-stops{margin:0;padding-inline-start:18px}
.g-panel .g-stops li{margin:2px 0}
.g-panel .g-note.t-err{border-inline-start-color:var(--st-failed)} .g-panel .g-note.t-warn{border-inline-start-color:var(--st-warning)}
.g-panel .g-why{color:var(--dim);font-size:12.5px}
.g-panel .g-step-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.g-panel .g-step-acts button{min-height:32px;font-size:13px}
.g-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media (max-width:640px){
  .g-canvas{height:62vh;min-height:360px}
  .g-panel{position:fixed;inset-inline:0;bottom:0;top:auto;width:auto;max-width:none;max-height:58vh;border-radius:min(16px,var(--r-cap)) min(16px,var(--r-cap)) 0 0;z-index:40;padding:14px 16px 20px}
  .g-tools button{min-height:36px} .g-tools .g-long{display:none} .g-tools .g-short{display:block}
}
@media (prefers-reduced-motion: reduce){
  .g-node.s-working .g-ring{animation:none;opacity:.45}
  .g-node.s-working .g-halo{animation:none;opacity:.32}
}
.g-empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--dim);font-size:14px;pointer-events:none;padding:20px;text-align:center}
.g-more{position:absolute;z-index:2;display:inline-flex;align-items:center;gap:4px;min-height:30px;padding:0 10px;font-size:12.5px;font-weight:600;
  border:1px solid var(--line);border-radius:var(--r-pill);background:var(--raised);color:var(--ink);box-shadow:0 1px 6px color-mix(in srgb,var(--ink) 12%,transparent);cursor:pointer}
.g-more[hidden]{display:none}
.g-more[data-dir=right]{right:calc(8px + var(--g-side,0px));top:50%;transform:translateY(-50%)} .g-more[data-dir=left]{left:8px;top:50%;transform:translateY(-50%)}
.g-more[data-dir=down]{bottom:8px;left:calc((100% - var(--g-side,0px)) / 2);transform:translateX(-50%)}
.g-more{direction:ltr}
.g-canvas:has(.g-more[data-dir=right]:not([hidden]))::after{content:'';position:absolute;top:0;right:var(--g-side,0px);bottom:0;width:36px;pointer-events:none;
  background:linear-gradient(to right,transparent,color-mix(in srgb,var(--ink) 9%,transparent))}
/* Right to left, the overview column is on the left: the drawing's right edge is the canvas's. */
[dir=rtl] .g-more[data-dir=right]{right:8px} [dir=rtl] .g-more[data-dir=left]{left:calc(8px + var(--g-side,0px))}
[dir=rtl] .g-more[data-dir=down]{left:calc(var(--g-side,0px) + (100% - var(--g-side,0px)) / 2)}
[dir=rtl] .g-canvas:has(.g-more[data-dir=right]:not([hidden]))::after{right:0}
.g-empty[hidden]{display:none}
/* The overview of a graph too large to read whole (placeOverview), never over
   the drawing: on a wide view a column beside it (its map, "Whole graph" and
   its stages in order), shown or hidden by the toolbar's Overview; on a narrow
   one a line above it naming the stage in view, the ones before and after a
   press away, and its stages as a list in place of the drawing when asked for. */
.g-canvas{display:flex}
.g-canvas.g-sided{--g-side:196px}
.g-side{flex:0 0 196px;box-sizing:border-box;display:flex;flex-direction:column;gap:6px;padding:8px;min-height:0;overflow:hidden auto;
  border-inline-start:1px solid var(--line);background:var(--raised)}
.g-side[hidden],.g-olist[hidden],.g-nav[hidden]{display:none}
.g-side-row{display:flex;align-items:center;justify-content:space-between;gap:4px}
.g-canvas .g-mini svg{display:block;width:auto;height:auto;margin:0 auto;overflow:hidden;cursor:pointer;touch-action:none}
.g-whole{min-height:28px;padding:0 8px;font-size:12.5px;border:0;background:none;color:var(--accent);font-weight:600;cursor:pointer}
.g-mini .m-box{fill:var(--panel);stroke:var(--line);stroke-width:1;vector-effect:non-scaling-stroke}
.g-mini .m-card{fill:var(--pend)} .g-mini .m-card.s-completed{fill:var(--st-completed)} .g-mini .m-card.s-working{fill:var(--st-running)}
.g-mini .m-card.s-failed{fill:var(--st-failed)}
.g-mini .m-card.s-paused,.g-mini .m-card.s-waiting,.g-mini .m-card.s-stopped,.g-mini .m-card.s-warning{fill:var(--st-warning)}
.g-mini .m-card.s-planned,.g-mini .m-card.s-not_reached,.g-mini .m-card.s-skipped,.g-mini .m-card.s-queued{fill:var(--line)}
.g-mini .m-view{fill:color-mix(in srgb,var(--accent) 14%,transparent);stroke:var(--accent);stroke-width:1.6;vector-effect:non-scaling-stroke}
.g-stages{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px}
.g-stages button{display:grid;grid-template-columns:14px 1fr;column-gap:7px;align-items:start;width:100%;min-height:0;padding:5px 6px;text-align:start;
  border:0;border-inline-start:3px solid transparent;border-radius:var(--r-box);background:none;color:var(--ink);font-size:12.5px;line-height:1.3;cursor:pointer}
.g-stages button:hover{background:var(--panel)}
.g-stages button[aria-current=true]{background:var(--accent-soft);border-inline-start-color:var(--accent)}
.g-stages .st-ic,.g-stages .g-dot{margin-top:2px} .g-stages .g-sname{font-weight:650;min-width:0;overflow-wrap:anywhere}
.g-stages .g-sline{grid-column:2;color:var(--dim);font-size:12px;min-width:0;overflow-wrap:anywhere}
.g-side .g-sline{white-space:normal}
.g-olist{position:absolute;inset:0;z-index:4;overflow:auto;background:var(--bg);padding:10px 10px 14px;display:flex;flex-direction:column;gap:8px}
.g-olist .g-stages{gap:6px}
.g-olist .g-stages button{grid-template-columns:16px 1fr;padding:9px 10px;font-size:15px;border:1px solid var(--line);border-inline-start-width:4px;background:var(--raised)}
.g-olist .g-stages button[aria-current=true]{border-inline-start-color:var(--accent);background:var(--accent-soft)}
.g-olist .g-stages .g-sname{white-space:normal} .g-olist .g-stages .g-sline{font-size:13px;white-space:normal}
.g-olist .g-whole{align-self:center;font-size:13px}
.g-nav{display:flex;align-items:stretch;gap:6px}
.g-nav button{min-height:40px;font-size:14px}
.g-nav .g-step{width:44px;padding:0;font-size:20px;line-height:1}
.g-nav .g-where{flex:1 1 auto;min-width:0;display:flex;align-items:center;gap:7px;padding:0 10px;text-align:start}
.g-nav .g-where b{min-width:0;overflow-wrap:anywhere;font-weight:650}
.g-nav .g-where span{margin-inline-start:auto;color:var(--dim);font-size:12.5px;white-space:nowrap}
.g-nav .g-where[aria-expanded=true]{background:var(--accent-soft);border-color:var(--accent)}
.g-tools button[disabled]{opacity:.45;cursor:default}
.g-exported{font-size:12.5px;color:var(--dim)}
.g-host.g-preview .g-canvas{min-height:300px;height:min(56vh,620px)}
/* A host that fills its container (a dialog: opts.fill) or the window (Full
   screen): toolbar, canvas and key one under the other, the canvas taking
   the room left; the page never scrolls behind it. */
.g-host.g-fill{width:100%;margin:0;flex:1 1 auto;min-height:0}
/* The graph's own focus ring (.g-focus) stands for the page's outline. */
.g-node:focus-visible{outline:none!important}
body.g-full-open{overflow:hidden}
.g-host.g-full{position:fixed;inset:0;z-index:80;width:auto;margin:0;background:var(--bg);padding:14px 18px 12px;gap:10px}
.g-host.g-fill .g-canvas,.g-host.g-full .g-canvas{flex:1 1 auto;height:auto;min-height:240px}
.g-bar{row-gap:8px}
.g-tools button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent)}
.g-legend{row-gap:6px}
.g-legend details{width:100%} .g-legend details > .g-legend{margin-top:6px}
.g-legend details summary{width:max-content;border-radius:var(--r-ctl);padding:2px 4px;margin-inline-start:-4px}
.g-chip.g-preview-chip{border-color:var(--accent);color:var(--ink);background:var(--accent-soft)}
.g-edge.e-planned{stroke:var(--skip)}
@media (forced-colors:active){
  .g-host{--pend:GrayText;--skip:CanvasText;--round:Highlight;--round-bg:Canvas;--line-soft:Canvas;
    --st-running:Highlight;--st-retrying:Highlight;--st-warning:CanvasText;--st-waiting:CanvasText;
    --st-paused:CanvasText;--st-interrupted:CanvasText;--st-failed:CanvasText;--st-blocked:CanvasText;
    --st-completed:CanvasText;--st-planned:CanvasText;--st-not-reached:CanvasText;--st-skipped:CanvasText;--st-on:Canvas;--on-accent:HighlightText}
  .g-canvas{background-image:none}.g-node .g-card{filter:none}
  .g-node:is(.s-warning,.s-refused) .g-glyph path{stroke:Canvas}
}
@media (max-width:640px){.g-host.g-full{padding:10px 10px 8px}.g-host.g-fill .g-canvas,.g-host.g-full .g-canvas{min-height:200px}}`;
    document.head.appendChild(st);
  }

  // What execution means on a card: blocked (finished, verdict blocked),
  // interrupted (started, never finished), each state's colours, and the
  // export's key. Its own sheet, beside the layout's, so the two are edited apart.
  function execStyles() {
    if (document.getElementById('graph-exec-style')) return;
    const st = document.createElement('style'); st.id = 'graph-exec-style';
    st.textContent = `
.g-node.s-blocked .g-glyph circle,.g-node.s-blocked .g-bar-l{fill:var(--st-failed)}
.g-dot.p-blocked{background:var(--st-blocked)} .g-dot.p-interrupted{background:var(--st-interrupted)} .g-dot.p-not_reached,.g-dot.p-skipped{background:var(--st-not-reached)}
.g-node.s-interrupted .g-glyph circle,.g-node.s-interrupted .g-bar-l{fill:var(--st-warning)}
.g-node.s-interrupted .g-card{stroke:var(--st-warning);stroke-width:1.6}
.g-node.s-skipped .g-glyph circle{fill:none;stroke:var(--skip);stroke-width:1.4}
/* Status: each state in its own colour (index.html's --st-*), never the
   brand's, and always with its glyph and word. */
.g-node .g-glyph path{stroke:var(--st-on)}
.g-node.s-working .g-card{stroke:var(--st-running)}
.g-node.s-working .g-glyph circle,.g-node.s-working .g-bar-l{fill:var(--st-running)}
.g-node.s-working .g-ring,.g-node.s-working .g-halo{stroke:var(--st-running)} .g-node.s-working .g-meta{fill:var(--st-running)}
.g-node.s-waiting :is(.g-glyph circle,.g-bar-l){fill:var(--st-waiting)} .g-node.s-waiting :is(.g-card,.g-halo){stroke:var(--st-waiting)}
.g-node:is(.s-paused,.s-stopped) :is(.g-glyph circle,.g-bar-l){fill:var(--st-paused)} .g-node.s-paused .g-card{stroke:var(--st-paused)}
.g-node.s-completed :is(.g-glyph circle,.g-bar-l){fill:var(--st-completed)}
.g-node.s-failed :is(.g-glyph circle,.g-bar-l){fill:var(--st-failed)} .g-node.s-failed .g-card{stroke:var(--st-failed)}
.g-node.s-blocked :is(.g-glyph circle,.g-bar-l){fill:var(--st-blocked)} .g-node.s-blocked .g-card{stroke:var(--st-blocked);stroke-opacity:.55}
/* Refused: Activity's slash mark in the warning tone, dashed as work that never started. */
.g-node.s-refused :is(.g-glyph circle,.g-bar-l){fill:var(--st-warning)} .g-node.s-refused .g-card{stroke:var(--st-warning);stroke-opacity:.6}
.g-node.s-refused .g-word{fill:var(--st-warning)}
.g-dot.p-refused.st-blocked{--st-c:var(--st-warning)}
.g-node.s-interrupted :is(.g-glyph circle,.g-bar-l){fill:var(--st-interrupted)} .g-node.s-interrupted .g-card{stroke:var(--st-interrupted)}
.g-node.s-warning :is(.g-glyph circle,.g-bar-l){fill:var(--st-warning)} .g-node.s-warning .g-card{stroke:var(--st-warning)} .g-node.s-warning .g-word{fill:var(--st-warning)}
.g-node.s-queued .g-glyph circle{fill:var(--st-planned)}
.g-node.s-planned .g-glyph :is(circle,path){fill:none;stroke:var(--st-planned)}
.g-node.s-not_reached .g-glyph :is(circle,path){fill:none;stroke:var(--st-not-reached)}
.g-node.s-skipped .g-glyph :is(circle,path){fill:none;stroke:var(--st-skipped)}
.g-node.s-failed .g-word{fill:var(--st-failed)} .g-node.s-blocked .g-word{fill:var(--st-blocked)}
.g-node.s-interrupted .g-word{fill:var(--st-interrupted)} .g-node.s-waiting .g-word{fill:var(--st-waiting)}
.g-node:is(.s-paused,.s-stopped) .g-word{fill:var(--st-paused)}
.g-node:is(.s-not_reached,.s-skipped){opacity:1}
.g-edge.k-revision:not(.e-planned){stroke:var(--st-retrying)} .g-elabel.k-revision{fill:var(--st-retrying)}
.g-xkey .g-xkw{font-size:11px;fill:var(--ink)} .g-xkey .g-xkt{font-size:11px;font-weight:700;fill:var(--dim)}`;
    document.head.appendChild(st);
  }

  // One visual language for an entry's graph, a workflow and a live run:
  // a solid line is a move from one step to another, with its condition on it,
  // always neutral; a dashed card is a step that runs only on a condition (its
  // rule on the card); a step that did not happen is faint. An entry of a
  // workflow as a labelled region that folds into one card. Its own sheet.
  function procStyles() {
    if (document.getElementById('graph-proc-style')) return;
    const st = document.createElement('style'); st.id = 'graph-proc-style';
    st.textContent = `
.g-edge.k-handoff.e-planned{stroke:var(--skip);stroke-width:1.4}
.g-node.g-cond .g-card{stroke-dasharray:5 4}
.g-node.g-cond:is(.s-planned,.s-not_reached,.s-skipped,.s-completed,.s-queued) .g-card{stroke:var(--skip)}
.g-node:is(.s-not_reached,.s-skipped) .g-card{stroke:var(--line);fill:var(--bg);filter:none}
.g-node:is(.s-not_reached,.s-skipped) :is(.g-title,.g-model){fill:var(--dim)}
.g-node .g-line{font-size:11.5px}
.g-group .g-gbox{fill:var(--accent-soft);stroke:var(--accent);stroke-opacity:.45;stroke-width:1.2}
.g-group .g-ghead{font-size:12.5px;font-weight:650;fill:var(--ink)}
.g-group .g-gfold{cursor:pointer;fill:var(--link);font-weight:700} .g-group .g-gfold:hover{text-decoration:underline}
.g-group .g-gfold:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.g-node.k-group .g-card{fill:var(--accent-soft);stroke:var(--accent);stroke-opacity:.7;stroke-dasharray:none;filter:none}
.g-node.k-group .g-gopen{fill:var(--accent)}
/* Routes that run at the same time: a quiet band each; the ones at work in the accent. */
.g-route .g-band{fill:var(--panel,var(--bg));fill-opacity:.55;stroke:var(--line);stroke-width:1.2}
.g-route:is(.s-working,.s-running) .g-band{stroke:var(--accent);stroke-width:1.6}
.g-route:is(.s-failed,.s-waiting) .g-band{stroke:var(--ink);stroke-dasharray:6 4}
.g-route .g-bname{font-size:12.5px;font-weight:650;fill:var(--ink)}
.g-route .g-btail{font-size:11.5px;fill:var(--dim)}
.g-route .g-glyph .g-ring{fill:var(--bg);stroke:var(--dim);stroke-width:1.3}
.g-route .g-glyph path{fill:none;stroke:var(--ink);stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round}
.g-host.g-process:not(.g-full):not(.g-fill) .g-canvas{height:min(calc(100vh - 110px),980px)}
@media (max-width:640px){.g-host.g-process:not(.g-full):not(.g-fill) .g-canvas{height:calc(100vh - 150px);min-height:420px}}`;
    document.head.appendChild(st);
  }

  // ------------------------------------------------------------------ layout
  // A workflow of entries (harness/ui/plan_graph.py: its entries are `groups`) draws its cards a
  // little smaller and closer (`small`, set by layout from the data), and the same size whatever
  // happened: a Haskap step always has its second line, so a workflow and its run line up card
  // for card.
  const SMALL = {agent: [200, 66], check: [158, 48], human: [158, 48], io: [240, 56], group: [236, 62]};
  let small = false, tight = false;
  // Whether g is a workflow of entries (it has groups).
  const isProcess = g => !!(g && ((g.groups || []).length || (g.routes || []).length));
  // A node's card size [w, h]: by kind (smaller in a workflow of entries), a check or human card
  // with a line a line taller outside one, and an export's widened width (wide) when set.
  const sizeOf = n => { const z0 = (small ? SMALL : SIZE)[n.kind] || (small ? SMALL : SIZE).agent;
    const z = (n.kind === 'check' || n.kind === 'human') && n.line && !small ? [172, 52] : z0;
    return wide && wide.has(n.id) ? [wide.get(n.id), z[1]] : z; };
  // Measures how wide each card of st's graph must be for every word on it to show whole (no
  // card's words are cut with "…", in any language): each card drawn once at its usual size with
  // nothing shortened, widened by what did not fit, twice (a wider card can lay its words out
  // differently). A card's width only grows while the graph is shown (its state and time change
  // as it runs), so a live graph does not shift back and forth. Kept as st.wide, which sizeOf
  // reads while st is laid out and drawn (useWidths).
  // Returns: whether any card's width changed (the graph is then laid out afresh).
  function measureWidths(st) {
    const g = st.data;
    if (!g || !g.nodes) return false;
    fontFamily = getComputedStyle(document.body).fontFamily || 'sans-serif';
    const before = st.wide || new Map(), keep = wide, wasSmall = small;
    wide = new Map(before); small = isProcess(g);
    const scratch = {data: g, pfx: 'w-' + st.pfx, opts: st.opts || {}, sel: '', _ext: [], layers: {nodes: s('g', {})}};
    try {
      for (let pass = 0; pass < 2; pass++) {
        for (const n of g.nodes) {
          const [w, hh] = sizeOf(n);
          fitNeed = 0; fitFull = true;
          try { drawNode(scratch, n, {x: 0, y: 0, w, h: hh}); } catch (e) { /* drawn at its usual size */ } finally { fitFull = false; }
          // (Any overflow at all: on screen even a fraction of a pixel would cut the words.)
          if (fitNeed > 0) wide.set(n.id, Math.ceil(w + fitNeed + 4));
        }
      }
    } finally { fitFull = false; }
    const out = wide;
    wide = keep; small = wasSmall;
    st.wide = out;
    return out.size !== before.size || [...out].some(([k, v]) => before.get(k) !== v);
  }
  // Has sizeOf use st's card widths (measureWidths) for what follows.
  const useWidths = st => { wide = st.wide || null; };

  // The deterministic layout of the whole graph, in sections stacked top to
  // bottom (the steps before the rounds, the rounds, the steps after; a long
  // run of steps wraps every MAXCOL). Inside a section each stage is a column,
  // left to right; steps side by side in one row stand one under the other in
  // their column. A column moves left as far as nothing it holds touches
  // what is already placed.
  const COLGAP = 60, STACK = 22, SECGAP = 54, SECHEAD = 52, MAXCOL = 4, NEAR = 30, GHEAD = 34, RHEAD = 30, RFOOT = 12, LABELW = 124, BLANE = 12;
  // The lanes of a section's moves back when one of them carries words: that far apart (a line of
  // words is 16 units tall), so no two moves' words are stacked on each other; LBLROOM more room
  // over the top lane for its words.
  const WLANE = 20, LBLROOM = 20;
  // A step that repeats on its own (a catalog graph's `repeats`: a part at a time, a try again): a
  // loop box round its card, REPAD out from it, with the loop's words in REPH under the card.
  const REPAD = 6, REPH = 24;
  // A small graph with no rounds on a phone-width canvas: one stage under another, so the whole
  // of it opens fitted and readable, as it does on a desktop.
  const COMPACT_W = 640, COMPACT_ROWS = 6, COMPACT_CARDS = 8;
  // Whether graph g (default st.data) opens compact on this canvas: a canvas no wider than COMPACT_W,
  // no rows within others, no loops, and at most COMPACT_ROWS stages and COMPACT_CARDS cards.
  // A stage's parallel cards stack in its column, so they do not count as extra stages.
  function compact(st, g) {
    g = g || st.data;
    if (!g || box(st).w > COMPACT_W || (g.rows || []).some(r => r.within) || (g.loops || []).length) return false;
    return (g.rows || []).length <= COMPACT_ROWS && g.nodes.length <= COMPACT_CARDS;
  }
  // Places every node of graph `g` (see the layout notes above); `maxcol` the stage columns per
  // row, `opts.tight` the narrow view.
  // Returns: {pos, byId, colOf (each node's [section, column]), sections (each section's extent,
  //   lanes and columns), tight}.
  // Side effects: sets the module's `small` and `tight` for the drawing.
  function layout(g, maxcol = MAXCOL, opts) {
    small = isProcess(g);
    // A narrow view (a phone): one stage under another, close together,
    // without the stage names over each (its cards name them).
    tight = !!(opts && opts.tight);
    const colgap = small ? 40 : COLGAP, secgap = tight ? 32 : small ? 34 : SECGAP, sechead = tight ? 20 : SECHEAD;
    const byId = new Map(g.nodes.map(n => [n.id, n]));
    // The size of node `n`'s block: its card, and under it the words of a step that repeats on
    // its own (REPH more).
    const measure = n => { const [w, hgt] = sizeOf(n); return {w, h: hgt + (n.repeats ? REPH : 0), card: [w, hgt]}; };
    const pos = new Map();
    // Records the position of node `n`'s card, its top left at x, y.
    const place = (n, x, y) => { const m = measure(n); pos.set(n.id, {x, y, w: m.card[0], h: m.card[1]}); };
    // Sections: rows of one loop together; the rest in runs of at most MAXCOL.
    const cols = [];
    for (const row of g.rows || []) {
      const top = g.nodes.filter(n => n.row === row.id).sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : 1));
      if (top.length) cols.push({row, top});
    }
    // A stage whose incoming branches carry words gets the room for them
    // before it (routeEdge puts a branch's words just before the card it
    // leads to): the words are never under a card. Whole in an export.
    const gapBefore = new Map();
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = '400 11px ' + (fontFamily || 'sans-serif');
    // Their width from their letters, not the font as loaded so far: the same
    // drawing before and after the page's font arrives (a little more room in a workflow of entries).
    const est = x => String(x).length * 6.1;
    const roomFor = small ? est(' ×88') : 0;
    for (const e of g.edges || []) {
      const a = byId.get(e.from), b = byId.get(e.to);
      if (!e.label || !a || !b || e.kind === 'revision' || a.row === b.row) continue;
      const w = Math.min(est(e.label), LABELW) + roomFor;
      gapBefore.set(b.row, Math.max(gapBefore.get(b.row) || 0, w + 26));
    }
    const sections = [];
    // An open entry of a workflow (grouped): its stages in sections of their own, under its
    // group's header.
    const grpOf = row => (g.rowGroup && g.rowGroup.get(row.id)) || '';
    // Routes that run at the same time: each one's stages in sections of their own, in a band under
    // its name (render). A route's band holds the bands of the routes inside it.
    const rtOf = row => row.route || '';
    const bandsOf = id => (g.routes || []).filter(r => sections.some(sec => sec.route === id && r.rows.includes(sec.cols[0].row.id))).map(r => r.id);
    // A stage that runs only on a condition right after a single card: under that card, not a
    // column of its own (the graph stays narrow enough to read).
    const into = new Map();
    for (const e of g.edges || []) { if (!into.has(e.to)) into.set(e.to, []); into.get(e.to).push(e.from); }
    const under = new Set();
    for (const c of cols) {
      const last = sections[sections.length - 1];
      const prev = last && last.cols[last.cols.length - 1];
      if (prev && prev.top.length === 1 && last.within === (c.row.within || '') && last.group === grpOf(c.row) && last.route === rtOf(c.row)
          && c.top.every(n => n.conditional && (into.get(n.id) || []).length && (into.get(n.id) || []).every(f => f === prev.top[0].id))) {
        under.add(c.top[0].id); prev.top.push(...c.top); continue;
      }
      if (last && last.within === (c.row.within || '') && last.group === grpOf(c.row) && last.route === rtOf(c.row)
          && (c.row.within || last.cols.length < maxcol)) last.cols.push(c);
      else sections.push({within: c.row.within || '', group: grpOf(c.row), route: rtOf(c.row), cols: [c]});
    }
    for (const sec of sections) sec.bands = sec.route ? bandsOf(sec.route) : [];
    const colOf = new Map(), secs = [];
    // The connectors from one section on to a later one run in the gap
    // below it, 7 units apart (routeEdge), one lane for each card they leave:
    // the gap grows with their number, so none runs into the next section or
    // the rounds' border.
    const secOfRow = new Map(), lanes = sections.map(() => new Set());
    sections.forEach((sec, si) => { for (const c of sec.cols) { secOfRow.set(c.row.id, si); for (const n of c.top) secOfRow.set(n.row, si); } });
    // The section index of a node; -1 when none.
    const secOfNode = id => { const n = byId.get(id); return n && secOfRow.has(n.row) ? secOfRow.get(n.row) : -1; };
    for (const e of g.edges || []) {
      const a = secOfNode(e.from), b = secOfNode(e.to);
      if (a >= 0 && b > a) lanes[a].add(e.from);
    }
    // Moves back to an earlier stage run in lanes over the top of their
    // section (routeEdge, BLANE units apart): room for them above it.
    // A move back to an earlier section leaves by the same lanes.
    // One lane for each card moved back to (moves back into one card share it).
    const backs = sections.map(() => new Set()), worded = sections.map(() => false);
    {
      const colIn = new Map();
      sections.forEach(sec => sec.cols.forEach((c, ci) => { colIn.set(c.row.id, ci); for (const n of c.top) colIn.set(n.row, ci); }));
      // The column index of a node within its section; -1 when none.
      const colOfNode = id => { const n = byId.get(id); return n && colIn.has(n.row) ? colIn.get(n.row) : -1; };
      for (const e of g.edges || []) {
        const a = secOfNode(e.from), b = secOfNode(e.to);
        if (a >= 0 && ((a === b && colOfNode(e.to) < colOfNode(e.from) && colOfNode(e.to) >= 0) || (small && b >= 0 && b < a))) {
          backs[a].add(e.to);
          if (e.label) worded[a] = true;
        }
      }
    }
    let y = sechead;
    sections.forEach((sec, si) => {
      if (sec.group && (!si || sections[si - 1].group !== sec.group)) y += GHEAD;
      // Room for the name of each band that starts here.
      const before = si ? sections[si - 1].bands : [];
      y += RHEAD * sec.bands.filter(id => !before.includes(id)).length;
      const bl = worded[si] ? WLANE : BLANE;
      if (small) y += bl * backs[si].size + (worded[si] ? LBLROOM : 0);
      else if (backs[si].size) y += bl * Math.max(0, backs[si].size - 1) + (worded[si] ? LBLROOM : 0);
      let hgt = 0, prevCards = -Infinity;
      const placed = [];                     // what this section holds so far
      sec.cols.forEach((c, ci) => {
        const ms = c.top.map(measure);
        // The column's footprint at x = 0: its cards, left-aligned.
        const cards = [];
        let cy = y;
        c.top.forEach((n, i) => {
          const m = ms[i];
          // Room for the stage's name over a stage drawn under another.
          if (under.has(n.id)) cy += 18;
          cards.push({x: 0, y: cy, w: m.card[0], h: m.card[1]});
          n._by = cy;
          cy += m.h + STACK;
        });
        // As far left as it goes: after the cards of the stage before it, and
        // clear of anything beside it at the same height.
        const gap = Math.max(colgap, gapBefore.get(c.row.id) || 0);
        let x = ci ? prevCards + gap : 0;
        for (const r of cards) for (const p of placed) {
          if (r.y < p.y + p.h + NEAR && p.y < r.y + r.h + NEAR) x = Math.max(x, p.x + p.w + gap - r.x);
        }
        c.top.forEach(n => { place(n, x, n._by); colOf.set(n.id, [si, ci]); delete n._by; });
        for (const r of cards) placed.push({x: r.x + x, y: r.y, w: r.w, h: r.h});
        prevCards = Math.max(...cards.map(r => r.x + r.w + x));
        hgt = Math.max(hgt, cy - STACK - y);
      });
      const after = (sections[si + 1] || {}).bands || [];
      secs.push({within: sec.within, group: sec.group, route: sec.route, bands: sec.bands, top: y, h: hgt, backs: backs[si].size, cols: sec.cols.map(c => c.row.id),
        blane: worded[si] ? WLANE : BLANE, worded: worded[si]});
      y += hgt + secgap + sechead - 20 + (sec.within || (sections[si + 1] || {}).within ? 30 : 0) + 7 * Math.max(0, lanes[si].size - 1)
        + (sec.group && (sections[si + 1] || {}).group !== sec.group ? 18 : 0)
        + RFOOT * sec.bands.filter(id => !after.includes(id)).length;
    });
    // A node in no row drawn: under everything.
    for (const n of g.nodes) if (!pos.has(n.id)) {
      const [w, hgt] = sizeOf(n); pos.set(n.id, {x: 0, y, w, h: hgt}); y += hgt + 18;
    }
    return {pos, byId, colOf, sections: secs, tight};
  }

  // ------------------------------------------------------------- workflows
  // A workflow of catalog entries (a Haskap plan's, harness.ui.plan_graph: groups of kind
  // "entry"): each entry a labelled group of its own steps that folds into one card with its
  // one-line credit, the moves into and out of a folded one meeting that card. Each entry opens
  // (its folded card pressed) and folds (^ Fold in its box's header) on its own, and the view
  // refits each time.
  // Whether graph st is drawn on a real canvas narrower than COMPACT_W (a phone).
  const narrow = st => !!(st.svg && box(st).real && box(st).w < COMPACT_W);
  // Every entry folded on a narrow view: its cards one under another, close.
  const tightOf = st => narrow(st) && !!((st.data || {}).groups || []).length && !((st.data || {}).rowGroup || new Map()).size;
  // Whether entry group gr is drawn open (st.openEntries): at first a planned workflow shows each
  // entry folded, a live one its working entries open (or the ids mountGraph's opts.open names).
  function groupOpen(st, gr) {
    if (!st.openEntries) {
      const given = st.opts && Array.isArray(st.opts.open) ? st.opts.open : null;
      st.openEntries = new Set(given || ((st.base || st.data || {}).groups || [])
        .filter(x => ['working', 'waiting', 'paused'].includes(x.state)).map(x => x.id));
    }
    return st.openEntries.has(gr.id);
  }
  // Graph `g` with every folded entry group replaced by one card, and its edges merged onto that
  // card. Returns `g` unchanged when it has no groups; `rowGroup` maps the rows of each open group
  // to it.
  function grouped(st, g) {
    const groups = (g && g.groups) || [];
    if (!groups.length) return g;
    st.wasNarrow = narrow(st);
    const byId = new Map(g.nodes.map(n => [n.id, n]));
    const home = new Map(), rowGroup = new Map(), open = new Set(groups.filter(gr => groupOpen(st, gr)).map(gr => gr.id));
    for (const gr of groups) {
      // A row entries share (side by side) is under none of them: each one's own rows are boxed
      // under that entry only.
      if (open.has(gr.id)) { for (const r of gr.rows) if (r !== gr.shared) rowGroup.set(r, gr.id); }
      else for (const id of gr.nodes) home.set(id, gr.id);
    }
    if (!home.size) return Object.assign({}, g, {rowGroup});
    const nodes = [], placed = new Set();
    for (const n of g.nodes) {
      const gid = home.get(n.id);
      if (!gid) { nodes.push(n); continue; }
      if (placed.has(gid)) continue;
      placed.add(gid);
      const gr = groups.find(x => x.id === gid);
      nodes.push({id: gid, kind: 'group', label: gr.label, sub: gr.summary, state: gr.state, row: gr.rows[0], order: 0, group: gid});
    }
    const seen = new Set(), edges = [];
    for (const e of g.edges) {
      const a = home.get(e.from) || e.from, b = home.get(e.to) || e.to;
      if (a === b || !(placed.has(a) || byId.has(a)) || !(placed.has(b) || byId.has(b))) continue;
      if (a === e.from && b === e.to) { edges.push(e); continue; }
      const id = e.kind + ':' + a + '->' + b;
      if (seen.has(id)) continue;
      // A branch's condition inside a folded entry is not said on the card's move.
      seen.add(id); edges.push(Object.assign({}, e, {id, from: a, to: b, label: ''}));
    }
    const shutRows = new Set();
    for (const gr of groups) if (!open.has(gr.id)) gr.rows.slice(1).forEach(r => shutRows.add(r));
    const rows = g.rows.filter(r => !shutRows.has(r.id)).map(r => {
      const gr = groups.find(x => !open.has(x.id) && x.rows[0] === r.id);
      // A folded entry is one card in the flow, in no rounds.
      return gr ? Object.assign({}, r, {label: gr.rowLabel || T('Entry'), within: ''}) : r;
    });
    return Object.assign({}, g, {nodes, edges, rows, rowGroup});
  }
  // Opens (`open`) or folds entry `id` of the workflow; from the keyboard (`keyboard`), focus goes
  // to its first step shown, or to its folded card.
  // Side effects: closes the details panel when folding, lays the graph out again, fitted, and says
  // the view in the live region.
  function toggleGroups(st, open, id, keyboard) {
    const one = ((st.base || st.data).groups || []).find(x => x.id === id); if (!one) return;
    groupOpen(st, one);
    if (open) st.openEntries.add(id); else st.openEntries.delete(id);
    if (!open && st.sel) closePanel(st, false);
    st.pos = new Map(); st.auto = 'fit';
    relayout(st);
    st.live.textContent = open ? T('{name}: every step shown', {name: one.label}) : T('{name}: folded into one card', {name: one.label});
    if (keyboard) {
      const at = open ? (one.nodes || []).find(n => st.pos.has(n)) : id;
      const e = at && document.getElementById(domId(st, at)); if (e) e.focus({preventScroll: true});
    }
  }

  // The columns a section holds, for a workflow of entries: the number that lets Fit show the whole
  // graph largest in this view (a wide desktop takes long sections, a phone short ones). Tries 1 to
  // 10. Returns: the count (MAXCOL for a graph that is not a workflow of entries). Side effects: sets st.maxcol and
  //   clears st.pos when the count changes.
  function columns(st) {
    const g = st.data;
    if (!isProcess(g)) return MAXCOL;
    useWidths(st);
    // (The canvas's whole width: the overview column beside a large graph never changes its layout.)
    const {h: hh, real} = box(st), w = areaW(st);
    if (!real) return st.maxcol || MAXCOL;
    // Of two about as large at Fit, the shorter: Fit's estimate here leaves
    // out the lanes and regions, which a taller drawing has more of.
    let best = MAXCOL, bestK = -1, bestH = Infinity;
    // (Routes that run at the same time on a phone: one card under another, so only down is scrolled.)
    for (let m = 1; m <= ((g.routes || []).length && tightOf(st) ? 1 : 10); m++) {
      const lay = layout(g, m, {tight: tightOf(st)});
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const p of lay.pos.values()) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x + p.w); y1 = Math.max(y1, p.y + p.h); }
      const k = Math.min((w - 2 * MARGIN) / (x1 - x0 + 90), (hh - 2 * MARGIN) / (y1 - y0 + 110));
      if (k > bestK + 0.005 || (k > bestK - 0.005 && y1 - y0 < bestH - 1)) { bestK = Math.max(k, bestK); best = m; bestH = y1 - y0; }
    }
    if (st.maxcol !== best) st.pos = new Map();
    st.maxcol = best;
    return best;
  }

  // Keeps what is on screen where it was: a node placed before stays where it is; a new node goes
  // where the layout puts it relative to the node nearest it, and only a collision moves
  // anything, the rows below first, never what is above.
  // Returns: a new Map of positions by node id.
  function stabilise(st, lay) {
    const prev = st.pos, out = new Map();
    if (!prev.size) { for (const [k, v] of lay.pos) out.set(k, {...v}); return out; }
    const fresh = lay.pos;
    for (const [k, v] of fresh) if (prev.has(k)) { const p = prev.get(k); out.set(k, {x: p.x, y: p.y, w: v.w, h: v.h}); }
    const added = [...fresh.keys()].filter(k => !prev.has(k));
    for (const k of added) {
      const v = fresh.get(k);
      const anchor = [...fresh.keys()].filter(o => prev.has(o)).sort((a, b) => dist(fresh.get(a), v) - dist(fresh.get(b), v))[0];
      let dx = 0, dy = 0;
      if (anchor) { dx = prev.get(anchor).x - fresh.get(anchor).x; dy = prev.get(anchor).y - fresh.get(anchor).y; }
      const p = {x: v.x + dx, y: v.y + dy, w: v.w, h: v.h};
      for (let i = 0; i < 60; i++) {
        const hit = [...out.entries()].find(([, o]) => overlap(p, o, 10));
        if (!hit) break;
        const [oid, o] = hit;
        // A node's [section, column] in the new layout ([-1, -1] when not placed).
        const sec = id => (lay.colOf.get(id) || [-1, -1]);
        if (o.y >= p.y + p.h * 0.5) {
          // Below it: everything from there down makes room.
          const shift = p.y + p.h + 22 - o.y;
          for (const q of out.values()) if (q.y >= o.y - 1) q.y += shift;
        } else {
          // Beside it: the columns from the one in the way (or its own, when
          // what is in the way is to its left) move right, in its section only.
          const right = o.x + o.w / 2 > p.x + p.w / 2;
          const [si, ci] = right ? sec(oid) : sec(k);
          const shift = right ? p.x + p.w + 24 - o.x : o.x + o.w + 24 - p.x;
          for (const [qid, q] of out) { const [qs, qc] = sec(qid); if (qs === si && qc >= ci) q.x += shift; }
          if (!right) p.x += shift;
        }
      }
      out.set(k, p);
    }
    return out;
  }
  // The distance between two boxes' top-left corners.
  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  // Whether two boxes overlap or come within margin m of each other.
  const overlap = (a, b, m) => a.x < b.x + b.w + m && b.x < a.x + a.w + m && a.y < b.y + b.h + m && b.y < a.y + a.h + m;

  // Graphs mounted so far: numbers their keys (when none is given) and id prefixes.
  let mounts = 0;
  // One renderer and one set of controls for every graph: an entry's, a workflow's (given once)
  //   and a host run's live Workflow graph (polled from its URL). Mounting a key again reuses its
  //   state (new options, data or source) instead of building a second graph.
  // Inputs: container receives the host (optional); source is a URL (read with GET and
  //   If-None-Match) or the graph itself; opts is {key (the graph's name), headers(), poll
  //   (default: for a URL; every 2 s while the run runs, at most every 15 s after), preview, fill,
  //   fit (the first view is Fit's, made again by Fit whenever the canvas changes size until a
  //   person moves it: a pop-up's or a card's graph opens fitted once it has its final size), open
  //   (the ids of the entries drawn open at first), watchStep(step) and askAbout(step) (a run's
  //   step's buttons in its details)}.
  // Returns: a handle {host, key, fit(), destroy()}.
  // Side effects: starts a 2 s poll timer (when polling) and a 1 s clock timer. This module sends
  //   only GET requests (the URL source, the page's fonts for an export).
  function mountGraph(container, source, opts) {
    styles(); execStyles(); procStyles();
    opts = Object.assign({}, opts || {});
    const key = opts.key || (typeof source === 'string' ? source : 'graph-' + (++mounts));
    let st = graphs.get(key);
    if (st) {
      st.opts = Object.assign(st.opts, opts);
      // (In its place first: what is drawn is measured there.)
      if (container && st.host.parentNode !== container) container.append(st.host);
      if (source && typeof source === 'object') update(st, source);
      else if (source && source !== st.source) { st.source = source; st.version = ''; fetchGraph(st); }
      startTimers(st);
      // Mounted again with fit (a pop-up opened again): fitted again once it has its size, though
      // that is the size it had (its canvas's ResizeObserver then says nothing). With keep, the view
      // stays as it is.
      if (opts.fit && !opts.keep && st.placed) { st.auto = 'fit'; requestAnimationFrame(() => { if (st.data && box(st).real) fitView(st, true); }); }
      return handle(st);
    }
    st = {key, source, opts, data: null, version: '', pos: new Map(),
      sel: '', t: {x: 0, y: 0, k: 1}, placed: false, timer: 0, tick: 0, lastFetch: 0, busy: false, error: '',
      pfx: 'g' + (++mounts) + '-', polls: opts.poll != null ? !!opts.poll : typeof source === 'string'};
    graphs.set(key, st);
    build(st);
    if (container) container.append(st.host);
    if (source && typeof source === 'object') update(st, source); else fetchGraph(st);
    startTimers(st);
    return handle(st);
  }
  // A graph's 2 s poll (when it polls) and 1 s clock. They stop once the graph has been off the
  // page for ten seconds (a panel closed: the graph is kept for when it is shown again, without
  // its timers waking the page), and a mount that shows it again starts them again.
  function startTimers(st) {
    st.offTicks = 0;
    if (st.polls && !st.timer) st.timer = setInterval(() => poll(st), 2000);
    if (!st.tick) st.tick = setInterval(() => ticks(st), 1000);
  }
  function stopTimers(st) {
    clearInterval(st.timer); clearInterval(st.tick); st.timer = 0; st.tick = 0;
  }
  // The handle mountGraph returns for graph state st (see mountGraph).
  function handle(st) {
    return {host: st.host, key: st.key, fit: () => fitView(st, true), destroy: () => unmount(st.key)};
  }
  // Stops the graph's timers and observers, removes it and forgets its state.
  function unmount(key) {
    const st = graphs.get(key); if (!st) return;
    stopTimers(st);
    if (st.resize) st.resize.disconnect();
    if (st.host.parentNode) st.host.remove();
    graphs.delete(key);
    if (!document.querySelector('.g-host.g-full')) document.body.classList.remove('g-full-open');
  }
  // Whether the graph is on screen: connected, displayed, and the page not hidden.
  const visible = st => st.host.isConnected && st.host.offsetParent !== null && !document.hidden;
  // Fetches again while the graph is visible: each time while the run runs,
  // at most every 15 s otherwise.
  function poll(st) {
    if (!st.host.isConnected) { if (++st.offTicks > 10) stopTimers(st); return; }
    st.offTicks = 0;
    if (!visible(st)) return;
    const running = !st.data || (st.data.run || {}).running;
    if (!running && Date.now() - st.lastFetch < 15000) return;
    fetchGraph(st);
  }
  // Reads the graph from its URL and draws it. One fetch at a time (a call
  // meanwhile fetches once more after it); a 304 keeps what is drawn; an error
  // is drawn in place, never thrown.
  async function fetchGraph(st) {
    const src = st.source;
    if (typeof src !== 'string') { if (src) update(st, src); return; }
    if (st.busy) { st.again = true; return; }
    st.busy = true; st.lastFetch = Date.now();
    try {
      const headers = Object.assign({}, (st.opts.headers && st.opts.headers()) || {});
      if (st.version) headers['If-None-Match'] = '"' + st.version + '"';
      const r = await fetch(src, {headers, cache: 'no-store'});
      if (r.status === 304) return;
      const body = await r.json().catch(() => ({}));
      if (!r.ok) { st.error = body.error || T('The graph could not be read ({status}).', {status: r.status}); drawError(st); return; }
      st.error = '';
      update(st, body);
    } catch (e) {
      st.error = T('Could not reach Haskap to read the graph.'); drawError(st);
    } finally {
      st.busy = false;
      if (st.again) { st.again = false; fetchGraph(st); }
    }
  }

  // Builds the graph's host element once: the toolbar, the SVG canvas and its
  // layers, the details panel, the key and the overview, with their listeners.
  function build(st) {
    const host = h('div', 'g-host'); host.dataset.part = 'graph'; host.dataset.run = st.key;
    const bar = h('div', 'g-bar');
    const status = h('div', 'g-status'); status.setAttribute('role', 'status'); status.dataset.part = 'graph-status';
    const tools = h('div', 'g-tools');
    // A toolbar button with its id, accessible name and title, appended to the tools; returns it.
    const btn = (id, text, label, fn, cls) => { const b = h('button', cls || '', text); b.type = 'button'; b.id = st.pfx + id; b.setAttribute('aria-label', label); b.title = label; b.onclick = fn; tools.append(b); return b; };
    btn('graph-zoom-out', '−', T('Zoom out'), () => zoomBy(st, 1 / 1.25), 'g-icon');
    btn('graph-zoom-in', '+', T('Zoom in'), () => zoomBy(st, 1.25), 'g-icon');
    btn('graph-fit', T('Fit'), T('Fit the graph in view at a readable size (a large one: its current workflow; the overview shows the rest)'), () => fitView(st, true));
    // A graph Fit shows as a part, on a wide view: its overview beside it, or not (placeOverview).
    st.ovBtn = btn('graph-overview', T('Hide side panel'), T('Hide the side panel: the map and the steps'), () => setOverview(st, !overviewOn));
    st.ovBtn.hidden = true; st.ovBtn.setAttribute('aria-pressed', 'false');
    st.exportBtn = btn('graph-export', '', T('Export graph → PNG, 300 DPI: the whole graph, not just what is in view'), () => exportPng(st));
    st.exportBtn.append(h('span', 'g-long', T('Export') + ' '), document.createTextNode('PNG'));
    // The workflow it draws, as a file, where the page gives one (opts.download: {title, part, run()}):
    // its words, or on a narrow screen its mark.
    if (st.opts.download) {
      const d = btn('graph-download', '', T('Download workflow'), () => st.opts.download.run()); d.title = st.opts.download.title; d.dataset.part = st.opts.download.part;
      d.append(h('span', 'g-long', T('Download workflow')));
      s('path', {d: 'M12 4v11M7.5 11 12 15.5 16.5 11M5 19.5h14'}, s('svg', {class: 'g-short', viewBox: '0 0 24 24', 'aria-hidden': 'true'}, d));
    }
    // Full screen: the same graph over the whole window (Escape, or the
    // button again, brings it back); the view is fitted again for the size.
    st.fullBtn = btn('graph-full', T('Full screen'), T('Show the graph over the whole window'), () => setFull(st, !st.host.classList.contains('g-full')));
    st.fullBtn.setAttribute('aria-pressed', 'false');
    bar.append(status, tools);
    const canvas = h('div', 'g-canvas');
    const svg = s('svg', {role: 'group', 'aria-label': T('Run graph. Tab or the arrow keys move between agents; Enter opens one; plus and minus zoom; 0 fits.'), tabindex: '-1'});
    const vp = canvasLayers(st, svg);
    const empty = h('div', 'g-empty', ''); empty.hidden = true; empty.dataset.part = 'graph-empty';
    const panel = h('div', 'g-panel'); panel.hidden = true; panel.setAttribute('role', 'region'); panel.setAttribute('aria-label', T('Agent details')); panel.dataset.part = 'graph-details'; panel.id = st.pfx + 'graph-details';
    // More of the graph beyond an edge of the view: said, and one press away.
    st.more = {};
    for (const [dir, label] of [['right', T('More of the graph to the right: show it')],
      ['left', T('More of the graph to the left: show it')], ['down', T('More of the graph below: show it')]]) {
      const b = h('button', 'g-more', MORE_WORDS[dir][0]); b.type = 'button'; b.hidden = true; b.dataset.dir = dir; b.dataset.part = 'graph-more-' + dir;
      b.setAttribute('aria-label', label); b.title = label;
      b.onclick = () => { const {w, h: hh} = box(st), d = dir === 'down' ? hh * 0.7 : w * 0.7;
        st.t = {...st.t, x: st.t.x + (dir === 'right' ? -d : dir === 'left' ? d : 0), y: st.t.y + (dir === 'down' ? -d : 0)};
        st.placed = true; st.auto = ''; apply(st); };
      st.more[dir] = b;
    }
    // The overview of a graph too large to read whole (placeOverview): on a
    // wide view a column beside the drawing, its map (pressed or dragged on,
    // the view goes there), "Whole graph" (all of it, small) and its stages
    // in order (pressed, the view goes to one, readable); on a narrow view a
    // line above the drawing naming the stage in view, with the stages before
    // and after, which pressed shows the stages as a list in place of the drawing.
    const side = h('div', 'g-side'); side.hidden = true; side.dataset.part = 'graph-overview';
    side.setAttribute('role', 'region'); side.setAttribute('aria-label', T('Overview of the graph'));
    const mini = h('div', 'g-mini'), map = s('svg', {'aria-hidden': 'true'}, mini);
    s('title', {}, map).textContent = T('The whole graph; the outlined part is in view. Press or drag to move there.');
    const whole = h('button', 'g-whole', T('Whole graph')); whole.type = 'button'; whole.id = st.pfx + 'graph-whole'; whole.dataset.part = 'graph-whole';
    whole.onclick = () => { openList(st, false); fitView(st, true, true); st.live.textContent = T('The whole graph, small. Fit shows it at a readable size.'); };
    const stages = h('ol', 'g-stages'); stages.dataset.part = 'graph-stages'; stages.setAttribute('aria-label', T('Stages of the graph, in order'));
    const row = h('div', 'g-side-row'); side.id = st.pfx + 'graph-overview-side';
    row.append(whole);
    side.append(mini, row, stages);
    const olist = h('div', 'g-olist'); olist.hidden = true; olist.dataset.part = 'graph-stage-list'; olist.id = st.pfx + 'graph-stage-list';
    const nav = h('div', 'g-nav'); nav.hidden = true; nav.dataset.part = 'graph-nav';
    // A narrow view's previous or next stage button.
    const step = (dir, text) => { const b = h('button', 'g-step', text); b.type = 'button'; b.dataset.part = 'graph-' + dir; b.onclick = () => stepStage(st, dir === 'next' ? 1 : -1); return b; };
    const where = h('button', 'g-where'); where.type = 'button'; where.dataset.part = 'graph-where';
    where.setAttribute('aria-controls', olist.id); where.setAttribute('aria-expanded', 'false');
    where.onclick = () => openList(st, olist.hidden);
    nav.append(step('prev', '‹'), where, step('next', '›'));
    st.mini = {el: mini, svg: map};
    st.ov = {side, row, whole, stages, olist, nav, where, prev: nav.firstChild, next: nav.lastChild, list: []};
    canvas.append(svg, side, empty, panel, st.more.left, st.more.right, st.more.down, olist);
    // Focus moving to a card never scrolls the canvas itself (the view pans instead).
    canvas.addEventListener('scroll', () => { canvas.scrollTop = 0; canvas.scrollLeft = 0; });
    const legend = h('div', 'g-legend'); legend.dataset.part = 'graph-legend';
    const live = h('div', 'g-sr'); live.setAttribute('aria-live', 'polite');
    host.append(bar, nav, canvas, legend, live);
    Object.assign(st, {host, svg, vp, panel, status, canvas, legend, live, empty});
    if (st.opts.preview) host.classList.add('g-preview');
    if (st.opts.fill) host.classList.add('g-fill');
    drawLegend(st);
    interact(st);
    miniInteract(st);
    if (window.ResizeObserver) {
      let last = '';
      st.resize = new ResizeObserver(() => {
        const r = canvas.getBoundingClientRect(), key = Math.round(r.width) + 'x' + Math.round(r.height);
        if (key === last) return;
        last = key; resized(st);
      });
      st.resize.observe(canvas);
    }
  }

  // The arrowheads and the layers a graph is drawn in (the page's and an export's).
  function canvasLayers(st, svg) {
    const defs = s('defs', {}, svg);
    for (const [k, col] of [['def', 'var(--dim)'], ['planned', 'var(--skip)']]) {
      const m = s('marker', {id: st.pfx + 'g-arrow-' + k, viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '7', markerHeight: '7', orient: 'auto-start-reverse', markerUnits: 'userSpaceOnUse'}, defs);
      s('path', {d: 'M0 0 L10 5 L0 10 z', style: 'fill:' + col}, m);
    }
    const vp = s('g', {class: 'g-vp'}, svg);
    st.layers = {regions: s('g', {}, vp), edges: s('g', {}, vp), labels: s('g', {}, vp), nodes: s('g', {}, vp)};
    return vp;
  }

  // The key: the states its cards are in, in the order a run goes through
  // them, its kinds of line and its marks, each only when the graph draws it
  // (the page's key under the canvas and an export's own alike).
  const KEY_STATES = ['working', 'waiting', 'queued', 'paused', 'completed', 'blocked', 'failed', 'interrupted', 'stopped', 'refused', 'skipped', 'not_reached', 'planned'];
  // How many cards are in a state, in the status line ("2 working").
  const STATE_COUNT = {working: n => T('{n} working', {n}), waiting: n => T('{n} waiting', {n}), queued: n => T('{n} queued', {n}),
    paused: n => T('{n} paused', {n}), failed: n => T('{n} failed', {n}), refused: n => T('{n} refused', {n})};
  // Lines: [key, words, the class a sample is drawn with].
  const KEY_LINES = [
    ['move', T('A move from one step to another (its condition on it)'), 'g-edge k-handoff e-planned'],
    ['revision', T('Revision (a round repeated)'), 'g-edge k-revision']];
  const KEY_MARKS = [['cond', T('Runs on a condition (its rule on the card)')], ['repeat', T('A step that repeats (how many times, or until what)')]];
  // The key entry ('move' or 'revision') a drawn edge path stands for.
  const lineKey = p => /\bk-revision\b/.test(p.getAttribute('class') || '') ? 'revision' : 'move';
  // What a drawing (its layers) shows, for its key: {states, lines, marks}, each in the key's order.
  function keyOf(layers) {
    const shown = new Set([...layers.nodes.querySelectorAll('.g-node')].map(e => e.dataset.state));
    const lines = new Set([...layers.edges.querySelectorAll('path.g-edge')].map(lineKey));
    return {states: KEY_STATES.filter(k => shown.has(k)),
      lines: KEY_LINES.filter(([k]) => lines.has(k)),
      marks: KEY_MARKS.filter(([k]) => k === 'cond' ? !!layers.nodes.querySelector('.g-node.g-cond')
        : !!(layers.regions && layers.regions.querySelector('.g-repeat')))};
  }
  // Builds the folded "Key" under the canvas (open on a wide window); fillKey fills it.
  function drawLegend(st) {
    const wrap = h('details'); wrap.open = window.innerWidth > 640;
    wrap.append(h('summary', null, T('Key')));
    st.keyRow = h('div', 'g-legend');
    wrap.append(st.keyRow); st.legend.append(wrap);
  }
  // The key as the graph is now drawn (after every render); rebuilt only when what it shows changed.
  function fillKey(st) {
    const row = st.keyRow; if (!row || !st.layers) return;
    const k = keyOf(st.layers), sig = JSON.stringify([k.states, k.lines.map(x => x[0]), k.marks.map(x => x[0])]);
    if (row.dataset.sig === sig) return;
    row.dataset.sig = sig; row.textContent = '';
    for (const key of k.states) {
      const span = h('span'); const sv = s('svg', {width: 14, height: 14, viewBox: '-7 -7 14 14', 'aria-hidden': 'true'});
      const g = s('g', {class: 'g-node s-' + key}, sv); const gl = s('g', {class: 'g-glyph'}, g);
      s('circle', {r: 6}, gl); if (GLYPH[key]) s('path', {d: GLYPH[key]}, gl);
      span.dataset.k = key; span.append(sv, h('span', 'g-kw', STATE_WORD[key])); row.append(span);
    }
    for (const [key, word, cls] of k.lines) {
      const span = h('span'); const sv = s('svg', {width: 26, height: 8, 'aria-hidden': 'true'});
      // (`data-k` is a state's entry; a line's is `data-line`, a mark's `data-mark`.)
      s('path', {d: 'M1 4 H25', class: cls}, sv); span.dataset.line = key;
      span.append(sv, document.createTextNode(word)); row.append(span);
    }
    for (const [key, word] of k.marks) {
      const span = h('span'); span.dataset.mark = key;
      const sv = s('svg', key === 'cond' ? {width: 22, height: 14, 'aria-hidden': 'true'} : {width: 24, height: 14, 'aria-hidden': 'true'});
      if (key === 'cond') { const g = s('g', {class: 'g-node g-cond s-planned'}, sv); s('rect', {class: 'g-card', x: 1, y: 1, width: 20, height: 12, rx: 3}, g); }
      else { s('rect', {class: 'g-loop', x: 1, y: 1, width: 22, height: 12, rx: 5}, sv);
        s('path', {class: 'g-repeat-glyph', d: GLYPH.repeating, transform: 'translate(12,7)'}, sv); }
      span.append(sv, document.createTextNode(word)); row.append(span);
    }
  }

  // Says st.error: in the status line while nothing is drawn, else only as data-error on it (what is
  // drawn stays).
  function drawError(st) {
    if (st.data) { st.status.dataset.error = st.error; return; }
    st.status.textContent = st.error;
  }

  // ------------------------------------------------------------------ update
  // Draws new graph data g into st: applies the entries' fold view, lays it out keeping cards where
  //   they were, renders, fills the status line and key, and sets or keeps the view (a view nobody moved is
  //   made again when the drawing's bounds changed: refit). An open details panel is redrawn in
  //   place with its focus kept.
  function update(st, g) {
    const first = !st.data, shape = st.bounds;
    g = Object.assign({nodes: [], edges: [], rows: [], loops: []}, g || {});
    st.base = g; st.data = grouped(st, g); st.version = g.version || '';
    // A live workflow of entries: a taller canvas, so Fit shows all of it larger.
    st.host.classList.toggle('g-process', isProcess(g) && !st.opts.preview && !(g.run || {}).preview);
    st.host.dataset.version = st.version;
    st.host.dataset.phase = (g.run || {}).phase || '';
    const ids = new Set(g.nodes.map(n => n.id));
    if (st.sel && !ids.has(st.sel)) st.sel = '';
    const was = st.compact;
    st.compact = compact(st, g);
    if (was !== undefined && was !== st.compact) st.pos = new Map();   // laid out afresh
    // (Cards as wide as their words: one that grew is laid out afresh, never over its neighbour.)
    if (measureWidths(st) && !first) st.pos = new Map();
    useWidths(st);
    const lay = layout(st.data, st.compact ? 1 : columns(st), {tight: st.compact || tightOf(st)});
    st.lay = lay;
    st.pos = stabilise(st, lay);
    render(st);
    drawStatus(st);
    fillKey(st);
    // A view nobody moved (the first view, or Fit) is made again for a graph whose shape
    // changed (a poll): it never keeps a place that cuts the new drawing at an edge. One a
    // person moved stays where it is, within the limits. (Not shown now: made again when its
    // canvas has a size, resized.)
    const reshaped = st.placed && ['initial', 'fit', 'whole'].includes(st.auto) && !sameBounds(shape, st.bounds);
    if (reshaped && visible(st) && box(st).real) refit(st);
    else if (first) {
      if (!st.placed && visible(st)) firstView(st);
      apply(st);
    } else if (clampView(st)) apply(st);
    else controls(st);
    if (st.sel) {
      // Redrawn in place: its scroll and the control that had focus stay.
      const act = document.activeElement, keep = act && st.panel.contains(act) ? act.id : '';
      openPanel(st, st.sel, false);
      const back = keep && document.getElementById(keep); if (back) back.focus({preventScroll: true});
    }
  }
  // Whether two drawing bounds are the same (within one unit); false when either is missing.
  const sameBounds = (a, b) => !!a && !!b && ['minX', 'maxX', 'minY', 'maxY'].every(k => Math.abs((a[k] || 0) - (b[k] || 0)) < 1);

  // Fills the status line above the graph: the chip (Preview, Running or the run's state) and
  // the counts of agents by state.
  function drawStatus(st) {
    const g = st.data, r = g.run || {};
    st.status.textContent = '';
    const chip = h('span', 'g-chip'); chip.dataset.phase = r.phase || '';
    const preview = !!(r.preview || st.opts.preview);
    st.host.classList.toggle('g-preview', preview);
    // A preview says so once, in one word; its title (the dialog's) says what of.
    if (preview) chip.classList.add('g-preview-chip');
    chip.append(h('span', 'g-dot p-' + (r.phase || '')), document.createTextNode(preview ? T('Preview') : r.running ? T('Running')
      : r.label || r.status || ''));
    if (preview) chip.title = T('A plan: nothing has run.');
    st.status.append(chip);
    const counts = {};
    for (const n of g.nodes) if (n.kind === 'agent') counts[n.state] = (counts[n.state] || 0) + 1;
    const parts = ['working', 'waiting', 'queued', 'paused', 'failed', 'refused'].filter(k => counts[k]).map(k => STATE_COUNT[k](counts[k]));
    if (parts.length) st.status.append(h('span', 'g-sub', parts.join(' · ')));
  }

  // ------------------------------------------------------------------ render
  // Draws graph st from st.data and st.pos into its SVG layers: rounds, open entries' regions,
  //   stage names, repeats, edges with their labels, and the cards; then the overview. Focus on a
  //   drawn element is given back to the element drawn again with the same id.
  // Side effects: replaces the contents of every layer.
  function render(st) {
    useWidths(st);
    const g = st.data, L = st.layers, pos = st.pos, lay = st.lay;
    // What had focus is drawn again with the same id, and given it back.
    const act = document.activeElement;
    const had = act && st.svg.contains(act) && act.id ? act.id
      : act && st.svg.contains(act) && act.dataset && act.dataset.groupToggle ? 'gt:' + act.dataset.groupToggle : '';
    st._ext = []; st._back = {}; st._lane = {}; st._lbl = []; st._cards = []; st._borders = []; st._gboxes = [];
    fontFamily = getComputedStyle(document.body).fontFamily || 'sans-serif';
    for (const k in L) L[k].textContent = '';
    const shownIds = g.nodes.filter(n => pos.has(n.id)).map(n => n.id);
    const shownSet = new Set(shownIds);
    const secBox = new Map(), colRight = new Map();
    // Extends the bounding box kept under key in map to include rectangle r.
    const grow = (key, map, r) => { const o = map.get(key);
      map.set(key, o ? {x0: Math.min(o.x0, r.x), y0: Math.min(o.y0, r.y), x1: Math.max(o.x1, r.x + r.w), y1: Math.max(o.y1, r.y + r.h)}
        : {x0: r.x, y0: r.y, x1: r.x + r.w, y1: r.y + r.h}); };
    for (const id of shownIds) { const [si, ci] = lay.colOf.get(id) || [0, 0]; grow(si, secBox, pos.get(id)); grow(si + ':' + ci, colRight, pos.get(id)); }
    // A step that repeats on its own: its loop box round its card, its words under the card. The box
    // counts in its section's and column's extents, so lines on pass round it.
    const repBoxes = [];
    for (const id of shownIds) {
      const n = lay.byId.get(id), p = pos.get(id); if (!n.repeats || !p) continue;
      if (measureCtx) measureCtx.font = '600 11.5px ' + (fontFamily || 'sans-serif');
      const tw = (measureCtx ? measureCtx.measureText(n.repeats).width : n.repeats.length * 6.5) + 24;
      const r = {x: p.x - REPAD, y: p.y - REPAD, w: Math.max(p.w + 2 * REPAD, tw + 12), h: p.h + REPAD + REPH, n};
      repBoxes.push(r);
      const [si, ci] = lay.colOf.get(id) || [0, 0]; grow(si, secBox, r); grow(si + ':' + ci, colRight, r);
    }
    st.secBox = secBox; st.colBox = colRight;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const r of secBox.values()) { minX = Math.min(minX, r.x0); maxX = Math.max(maxX, r.x1); minY = Math.min(minY, r.y0); maxY = Math.max(maxY, r.y1); }
    // The rounds: one dashed region, named with how far they have got. Its
    // top clears the lanes of the edges back to an earlier stage of a round
    // (routeEdge: BLANE units apart above the cards, one for each card moved
    // back to), so none runs on its border.
    const backs = new Map((lay.sections || []).map((sec, si) => [si, sec.backs || 0]));
    (lay.sections || []).forEach((sec, si) => {
      const r = secBox.get(si); if (!r || !sec.within) return;
      const lp = (g.loops || []).find(l => l.id === sec.within) || {label: T('Rounds')};
      const top = Math.min(r.y0 - 50, r.y0 - 20 - (sec.blane || BLANE) * (backs.get(si) || 0) - 18 - (sec.worded ? LBLROOM : 0));
      s('rect', {class: 'g-loop', x: r.x0 - 28, y: top, width: r.x1 - r.x0 + 56, height: r.y1 - top + 22, rx: 16}, L.regions);
      st._borders.push({x: r.x0 - 28, y: top, w: r.x1 - r.x0 + 56, h: r.y1 - top + 22});
      // Over the stages' names, clear of the connectors coming in down its left margin.
      const t = s('text', {class: 'g-loop-label', x: r.x0, y: top + 18}, L.regions); t.textContent = lp.label;
      // No line's words over the rounds' name.
      if (measureCtx) { measureCtx.font = '600 11.5px ' + (fontFamily || 'sans-serif'); st._lbl.push([r.x0, top + 5, r.x0 + measureCtx.measureText(lp.label).width + 6, top + 22]); }
      minY = Math.min(minY, top); minX = Math.min(minX, r.x0 - 28); maxX = Math.max(maxX, r.x1 + 28); maxY = Math.max(maxY, r.y1 + 22);
    });
    // An open entry of a workflow: its region, its name and credit in one line, and its ^ Fold.
    st.regionBox = new Map(); st.groupBox = new Map();
    for (const gr of (g.groups || [])) {
      let r = null, first = -1;
      (lay.sections || []).forEach((sec, si) => {
        const b = secBox.get(si); if (sec.group !== gr.id || !b) return;
        if (first < 0) first = si;
        r = r ? {x0: Math.min(r.x0, b.x0), y0: Math.min(r.y0, b.y0), x1: Math.max(r.x1, b.x1), y1: Math.max(r.y1, b.y1)} : {...b};
      });
      if (!r) continue;
      const fs = (lay.sections || [])[first] || {};
      const head0 = gr.label + (gr.summary ? ' · ' + gr.summary : '');
      if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
      measureCtx.font = '650 12.5px ' + (fontFamily || 'sans-serif');
      // (As wide as its name and credit, so they show whole beside its ^ Fold.)
      const top = r.y0 - 40 - (fs.blane || BLANE) * (backs.get(first) || 0) - 30 - (fs.worded ? LBLROOM : 0), x0 = r.x0 - 22,
        wd = Math.max(r.x1 - r.x0 + 56, 320, Math.ceil(measureCtx.measureText(head0).width) + 100);
      st.regionBox.set(gr.id, {x: x0, y: top, w: wd, h: 32});
      // The whole entry: a large graph's readable Fit (focusOf).
      st.groupBox.set(gr.id, {x0, y0: top, x1: x0 + wd, y1: r.y1 + 18});
      const reg = s('g', {class: 'g-group', 'data-group': gr.id, 'data-state': gr.state}, L.regions);
      s('rect', {class: 'g-gbox', x: x0, y: top, width: wd, height: r.y1 - top + 18, rx: 14}, reg);
      st._borders.push({x: x0, y: top, w: wd, h: r.y1 - top + 18});
      st._gboxes.push({x: x0, y: top, w: wd, h: r.y1 - top + 18});
      const t = s('text', {class: 'g-ghead', x: x0 + 14, y: top + 21}, reg);
      const head = gr.label + (gr.summary ? ' · ' + gr.summary : '');
      // "^ Fold" at the right of its header folds it alone.
      t.textContent = fit(head, 12.5, 650, wd - 96);
      if (t.textContent !== head) s('title', {}, t).textContent = head;
      // No line's words over the box's name or its ^ Fold.
      st._lbl.push([x0 + 8, top + 6, x0 + wd - 8, top + 27]);
      const fb = s('text', {class: 'g-ghead g-gfold', x: x0 + wd - 14, y: top + 21, 'text-anchor': 'end', role: 'button', tabindex: '0',
        'data-group-toggle': gr.id, 'aria-label': T('Fold {name} into one card', {name: gr.label})}, reg);
      fb.textContent = '^ ' + T('Fold');
      const go = ev => { ev.stopPropagation(); ev.preventDefault(); toggleGroups(st, false, gr.id, ev.type === 'keydown'); };
      fb.addEventListener('click', go);
      fb.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') go(ev); });
      minY = Math.min(minY, top); minX = Math.min(minX, x0); maxX = Math.max(maxX, x0 + wd); maxY = Math.max(maxY, r.y1 + 18);
    }
    // Routes that run at the same time: a band each, as wide as the widest of those beside it, under
    // its name, its machine and where it stands. The outermost first, so an inner one lies on it.
    st.bandBox = new Map();
    const bandR = new Map();
    for (const rt of (g.routes || []).slice().reverse()) {
      let r = null, first = -1;
      (lay.sections || []).forEach((sec, si) => {
        const b = secBox.get(si); if (!b || !(sec.bands || []).includes(rt.id)) return;
        if (first < 0) first = si;
        const gb = sec.group && st.groupBox.get(sec.group);
        const q = gb ? {x0: Math.min(b.x0, gb.x0), y0: Math.min(b.y0, gb.y0), x1: Math.max(b.x1, gb.x1), y1: Math.max(b.y1, gb.y1)} : b;
        r = r ? {x0: Math.min(r.x0, q.x0), y0: Math.min(r.y0, q.y0), x1: Math.max(r.x1, q.x1), y1: Math.max(r.y1, q.y1)} : {...q};
      });
      if (!r) continue;
      for (const [id, q] of bandR) if ((g.routes || []).some(x => x.id === id && x.depth > rt.depth && x.rows.every(y => rt.rows.includes(y))))
        r = {x0: Math.min(r.x0, q.x0), y0: Math.min(r.y0, q.y0), x1: Math.max(r.x1, q.x1), y1: Math.max(r.y1, q.y1)};
      const fs = lay.sections[first];
      // (Over the stages' names and the lanes of moves back, which run above the cards.)
      const lanes = (backs.get(first) || 0) ? (fs.blane || BLANE) * backs.get(first) + 12 + (fs.worded ? LBLROOM : 0) : 0;
      const top = Math.min(r.y0, secBox.get(first).y0 - (lay.tight ? 4 : 24) - lanes) - 26;
      bandR.set(rt.id, {x0: r.x0 - 26, y0: top, x1: r.x1 + 26, y1: r.y1 + 14});
    }
    for (const rt of g.routes || []) {
      const r = bandR.get(rt.id); if (!r) continue;
      for (const x of g.routes) if (x.node === rt.node && bandR.has(x.id)) { r.x0 = Math.min(r.x0, bandR.get(x.id).x0); r.x1 = Math.max(r.x1, bandR.get(x.id).x1); }
      const word = STATE_WORD[rt.state] || rt.state, tail = [rt.machine, rt.state === 'planned' ? '' : word].filter(Boolean).join(' · ');
      if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
      measureCtx.font = '650 12.5px ' + (fontFamily || 'sans-serif');
      const nw = Math.ceil(measureCtx.measureText(rt.label).width);
      measureCtx.font = '400 11.5px ' + (fontFamily || 'sans-serif');
      const tw = tail ? Math.ceil(measureCtx.measureText(tail).width) + 10 : 0;
      r.x1 = Math.max(r.x1, r.x0 + 50 + nw + tw);
      const w = r.x1 - r.x0, hgt = r.y1 - r.y0;
      const rg = s('g', {class: 'g-route s-' + rt.state, 'data-route': rt.id, 'data-state': rt.state}, L.regions);
      s('rect', {class: 'g-band', x: r.x0, y: r.y0, width: w, height: hgt, rx: 14}, rg);
      const gl = s('g', {class: 'g-glyph', transform: `translate(${r.x0 + 18},${r.y0 + 15})`}, rg);
      s('circle', {class: 'g-ring', r: 6}, gl);
      if (GLYPH[rt.state]) s('path', {d: GLYPH[rt.state], transform: 'scale(.86)'}, gl);
      const t = s('text', {class: 'g-bname', x: r.x0 + 30, y: r.y0 + 19.5}, rg); t.textContent = rt.label;
      if (tail) s('text', {class: 'g-btail', x: r.x0 + 40 + nw, y: r.y0 + 19.5}, rg).textContent = tail;
      st._borders.push({x: r.x0, y: r.y0, w, h: hgt});
      st._lbl.push([r.x0 + 8, r.y0 + 6, r.x0 + 34 + nw + tw, r.y0 + 24]);
      st.bandBox.set(rt.id, r);
      minY = Math.min(minY, r.y0); minX = Math.min(minX, r.x0); maxX = Math.max(maxX, r.x1); maxY = Math.max(maxY, r.y1);
    }
    // Each stage's name above its column (moved along it, off the lines, once they are routed).
    const rowLabels = [];
    for (const row of g.rows) {
      if (lay.tight) break;
      const ids = shownIds.filter(id => lay.byId.get(id).row === row.id);
      if (!ids.length) continue;
      const x = Math.min(...ids.map(id => pos.get(id).x)), y = Math.min(...ids.map(id => pos.get(id).y));
      const t = s('text', {class: 'g-row-label', x, y: y - 11}, L.regions); t.textContent = row.label;
      // A line's words are never printed over a stage's name.
      if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
      if (measureCtx) {
        measureCtx.font = '700 11px ' + (fontFamily || 'sans-serif');
        // (As drawn: in capitals, each letter 0.08em = 0.88 units further apart, g-row-label.)
        const up = row.label.toUpperCase(), w = measureCtx.measureText(up).width + up.length * 0.88 + 2,
          b = [x, y - 22, x + w, y - 8];
        st._lbl.push(b);
        rowLabels.push({t, b, w, x1: Math.max(...ids.map(id => pos.get(id).x + pos.get(id).w))});
      }
      minY = Math.min(minY, y - 26);
    }
    for (const r of repBoxes) {
      const rg = s('g', {class: 'g-repeat', 'data-repeats': r.n.id}, L.regions);
      s('rect', {class: 'g-loop', x: r.x, y: r.y, width: r.w, height: r.h, rx: 14}, rg);
      st._borders.push({x: r.x, y: r.y, w: r.w, h: r.h});
      // The repeat glyph, then how many times or until what, in the loop's own colour.
      const gy = r.y + r.h - REPH / 2 - 2;
      s('path', {class: 'g-repeat-glyph', d: GLYPH.repeating, transform: `translate(${r.x + 14},${gy}) scale(1.25)`}, rg);
      const t = s('text', {class: 'g-loop-label', x: r.x + 24, y: gy + 4}, rg); t.textContent = r.n.repeats;
      // No line's words over it.
      st._lbl.push([r.x, gy - 9, r.x + r.w, gy + 8]);
      minX = Math.min(minX, r.x); maxX = Math.max(maxX, r.x + r.w); minY = Math.min(minY, r.y); maxY = Math.max(maxY, r.y + r.h);
    }
    // The cards, so an edge's words are never printed under one (edgeLabel).
    st._cards = shownIds.map(id => pos.get(id)).filter(Boolean);
    // Edges under the nodes.
    st._in = {}; st._backIn = {};
    const drawnEdges = g.edges.filter(e => shownSet.has(e.from) && shownSet.has(e.to));
    const routes = drawnEdges.map(e => routeEdge(st, e, pos.get(e.from), pos.get(e.to), minX));
    for (const r of routes) drawEdge(st, r);
    // Every line's straight stretches, so words are placed off them.
    const segs = [];
    for (const r of routes) for (let i = 0; i + 1 < r.pts.length; i++) segs.push({e: r.e, s: [...r.pts[i], ...r.pts[i + 1]]});
    // A stage's name that a line runs through moves along its row, just past the lines, while it
    // stays above the row's cards and off other words; else it stays where it was.
    for (const rl of rowLabels) {
      const [bx0, by0, , by1] = rl.b;
      const crosses = x0 => segs.filter(({s: [x1, y1, x2, y2]}) => Math.min(x1, x2) - 3 < x0 + rl.w && x0 < Math.max(x1, x2) + 3
        && Math.min(y1, y2) - 3 < by1 && by0 < Math.max(y1, y2) + 3);
      if (!crosses(bx0).length) continue;
      const others = st._lbl.filter(q => q !== rl.b);
      const free = x0 => !crosses(x0).length && !others.some(q => x0 < q[2] && q[0] < x0 + rl.w && by0 < q[3] && q[1] < by1);
      const xs = [...new Set(segs.map(({s: [x1, , x2]}) => Math.max(x1, x2) + 6))].filter(x0 => x0 > bx0 && x0 + rl.w <= rl.x1).sort((a, b) => a - b);
      const to = xs.find(free);
      if (to == null) continue;
      rl.t.setAttribute('x', to); rl.b[0] = to; rl.b[2] = to + rl.w;
    }
    for (const r of routes) edgeLabel(st, r, segs);
    // Nodes in the order the work flows: Tab follows the picture.
    // A node's [section, column] for the tab order; unplaced nodes last.
    const key = id => lay.colOf.get(id) || [99, 99];
    const order = shownIds.slice().sort((a, b) => { const [sa, ca] = key(a), [sb, cb] = key(b), p = pos.get(a), q = pos.get(b);
      return sa - sb || ca - cb || (Math.abs(p.y - q.y) > 20 ? p.y - q.y : p.x - q.x); });
    for (const id of order) drawNode(st, lay.byId.get(id), pos.get(id));
    // Everything drawn, connectors and their words included, with a margin.
    for (const [x0, y0, x1, y1] of st._ext) { minX = Math.min(minX, x0); maxX = Math.max(maxX, x1); minY = Math.min(minY, y0); maxY = Math.max(maxY, y1); }
    st.bounds = shownIds.length ? {minX: minX - 16, maxX: maxX + 16, minY: minY - 16, maxY: maxY + 16} : null;
    drawStages(st);
    placeOverview(st);
    drawMini(st);
    if (st.empty) {
      st.empty.hidden = !!shownIds.length;
      st.empty.textContent = shownIds.length ? '' : st.error || (st.data.run || {}).preview ? T('This plan has no stages to draw.') : T('Nothing to draw yet: no agent or stage is recorded for this run.');
    }
    if (had) {
      const back = had.startsWith('gt:') ? L.regions.querySelector(`[data-group-toggle="${CSS.escape(had.slice(3))}"]`)
        : document.getElementById(had);
      if (back) back.focus({preventScroll: true});
    }
  }

  // An orthogonal path through pts with corners rounded to radius r (less on short stretches).
  // Returns: the SVG path data.
  function rounded(pts, r) {
    let d = `M${pts[0][0]} ${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [px, py] = pts[i - 1], [x, y] = pts[i], [nx, ny] = pts[i + 1];
      const r1 = Math.min(r, Math.hypot(x - px, y - py) / 2, Math.hypot(nx - x, ny - y) / 2);
      const ax = x - Math.sign(x - px) * r1, ay = y - Math.sign(y - py) * r1;
      const bx = x + Math.sign(nx - x) * r1, by = y + Math.sign(ny - y) * r1;
      d += ` L${ax} ${ay} Q${x} ${y} ${bx} ${by}`;
    }
    const last = pts[pts.length - 1];
    return d + ` L${last[0]} ${last[1]}`;
  }
  // A revision's way up from card c (or down into it) at about x, past the stages' names drawn over
  // the cards (st._lbl) between the card and the lane: just right of a name it would cross, inside
  // the card. Returns the x.
  function clearOfNames(st, c, lane, x) {
    for (const [x0, y0, x1, y1] of st._lbl || []) {
      if (y1 < lane || y0 > c.y || x < x0 - 2 || x > x1 + 2) continue;
      if (x1 + 12 < c.x + c.w - 4) x = x1 + 12;
    }
    return x;
  }
  // The way up from card a to `lane` for a move back: straight up from its top at x when no other
  // card stands in the way; else out of its right side into the gutter right of its column (at
  // gx), and up there. Returns the points, from the card to the lane.
  function upFrom(st, a, x, lane, gx) {
    // (A stage's name above the card that the way up would cross, when clearOfNames found no room
    // past it on the card's top, also sends it out of the side.)
    const inWay = (st._cards || []).some(q => q !== a && x > q.x - 4 && x < q.x + q.w + 4 && q.y + q.h > lane && q.y < a.y - 1)
      || (st._lbl || []).some(([x0, y0, x1, y1]) => x > x0 - 2 && x < x1 + 2 && y1 > lane && y0 < a.y);
    return inWay ? [[a.x + a.w, a.y + a.h / 2], [gx, a.y + a.h / 2], [gx, lane]] : [[x, a.y], [x, lane]];
  }
  // The way down from `lane` into card b: straight down at x when no other card stands in the way;
  // else down the gutter left of its column (at gx) and into its left side. Returns the points.
  function downInto(st, b, x, lane, gx) {
    // (Also round by the side when a stage's name over the card is in the way down.)
    const inWay = (st._cards || []).some(q => q !== b && x > q.x - 4 && x < q.x + q.w + 4 && q.y < b.y - 1 && q.y + q.h > lane)
      || (st._lbl || []).some(([x0, y0, x1, y1]) => x > x0 - 2 && x < x1 + 2 && y1 > lane && y0 < b.y);
    return inWay ? [[gx, lane], [gx, b.y + b.h / 2], [b.x - 2, b.y + b.h / 2]] : [[x, lane], [x, b.y - 2]];
  }
  // Whether the straight stretch from (x0, y0) to (x1, y1) runs clear of every card but a and b, and
  // of every open workflow's box that holds neither a nor b.
  function clearRun(st, x0, y0, x1, y1, a, b) {
    const lo = [Math.min(x0, x1) - 3, Math.min(y0, y1) - 3, Math.max(x0, x1) + 3, Math.max(y0, y1) + 3];
    const hit = q => lo[0] < q.x + q.w && q.x < lo[2] && lo[1] < q.y + q.h && q.y < lo[3];
    const holds = (q, p) => p && p.x >= q.x && p.y >= q.y && p.x + p.w <= q.x + q.w && p.y + p.h <= q.y + q.h;
    if ((st._cards || []).some(q => q !== a && q !== b && !holds(a, q) && !holds(b, q) && hit(q))) return false;
    return !(st._gboxes || []).some(q => !holds(q, a) && !holds(q, b) && hit(q));
  }
  // Whether a route's points run clear (clearRun) from a to b.
  const clearPath = (st, pts, a, b) => pts.every((p, i) => !i || clearRun(st, pts[i - 1][0], pts[i - 1][1], p[0], p[1], a, b));
  // A way from card a to card b that no card or box stands in, for a move whose usual route is
  // blocked: across at the nearest clear height (a move on), down the gutter left of their column
  // (a move down), or round the right of everything between (a move back). Returns its points, or
  // null when none is clear.
  function clearWay(st, e, a, b, pts0) {
    const ay = a.y + a.h / 2, by = b.y + b.h / 2, tries = [];
    const things = [...(st._cards || []), ...(st._gboxes || [])];
    if (b.x > a.x + a.w) {
      // Across: out of a, along at a free height, down (or up) just before b, and in.
      const x1 = a.x + a.w + 12, x2 = b.x - 18, ys = new Set([ay]);
      for (const q of things) if (q.x < x2 && q.x + q.w > x1) { ys.add(q.y - 8); ys.add(q.y + q.h + 8); }
      for (const y of [...ys].sort((u, v) => Math.abs(u - ay) - Math.abs(v - ay)))
        tries.push([[a.x + a.w, ay], [x1, ay], [x1, y], [x2, y], [x2, by], [b.x - 2, by]]);
    }
    if (b.y > a.y + a.h && b.x < a.x + a.w && b.x + b.w > a.x) {
      // Down: by the gutter left of their column.
      const gx = Math.min(a.x, b.x) - 12;
      tries.push([[a.x, ay], [gx, ay], [gx, by], [b.x - 2, by]]);
    }
    {
      // Back (or round): up out of a, round the right of everything between, and into b's right
      // side, else over its top.
      const lane = pts0 && pts0.length > 1 ? pts0[1][1] : Math.min(a.y, b.y) - 14;
      const y0 = Math.min(by, lane, ay), y1 = Math.max(by, lane, ay);
      let right = Math.max(a.x + a.w, b.x + b.w);
      for (const q of things) if (q.y < y1 && q.y + q.h > y0) right = Math.max(right, q.x + q.w);
      const mx = right + 16, top = b.y - 9, bx = b.x + b.w / 2;
      // Out of a's side, or first up out of its top to its lane (when something is beside it).
      const outs = [[[a.x + a.w, ay], [mx, ay]]];
      if (pts0 && pts0.length > 1 && pts0[1][0] === pts0[0][0]) outs.push([pts0[0], pts0[1], [mx, lane]]);
      for (const o of outs) {
        const ox = o[o.length - 1][0];
        tries.push([...o, [mx, by], [b.x + b.w + 2, by]]);
        tries.push([...o, [ox, top], [bx, top], [bx, b.y - 2]]);
      }
    }
    return tries.find(p => clearPath(st, p, a, b)) || null;
  }
  // A connector's route (drawn by drawEdge, its words placed by edgeLabel once every route is known,
  // so no words are printed over another line).
  // Inputs: e is the edge; a and b the boxes it joins; minX the drawing's left edge (lanes run left of it).
  // Returns: {e, d (the path data), pts (its points), lx, ly, anchor, one, slide} (the words' place)
  //   for drawEdge and edgeLabel.
  function routeEdge(st, e, a, b, minX) {
    const lay = st.lay;
    const [sa, ca] = lay.colOf.get(e.from) || [0, 0], [sb, cb] = lay.colOf.get(e.to) || [0, 0];
    const ax = a.x + a.w / 2, bx = b.x + b.w / 2, ay = a.y + a.h / 2, by = b.y + b.h / 2;
    // `slide`: a lane's words may sit anywhere along it (from, to).
    let d, pts, lx, ly, anchor = 'middle', one = false, slide = null;
    const secA = lay.sections[sa] || {}, secB = lay.sections[sb] || {};
    // One lane per card a move leaves from, one way in per card it reaches: moves from one card share
    // their lane, moves into one card their last stretch, so parallel lines are drawn as one.
    // slot() numbers id within bag[key] from 1, the same number for the same id.
    const slot = (bag, key, id) => { const m = bag[key] || (bag[key] = new Map()); if (!m.has(id)) m.set(id, m.size + 1); return m.get(id); };
    // The bands (routes that run at the same time) one end of the move is in and the other is not,
    // and those between the two: such a move runs outside them, never across another route.
    const bands = sec => sec.bands || [], bandAt = id => (st.bandBox || new Map()).get(id);
    const into = bands(secB).find(id => !bands(secA).includes(id) && bandAt(id)), outOf = bands(secA).find(id => !bands(secB).includes(id) && bandAt(id));
    const passed = sb < sa ? [...new Set((lay.sections || []).slice(sb, sa + 1).flatMap(bands))].filter(id => bandAt(id) && !(bands(secA).includes(id) && bands(secB).includes(id))) : [];
    if (sb > sa && into && !outOf) {
      // Into a route: below its own stages, down the left of the bands, and in. The routes that
      // start together share one line.
      const k = slot(st._lane, sa, e.from), r = st.secBox.get(sa) || {y1: a.y + a.h}, col = st.colBox.get(sa + ':' + ca) || {x1: a.x + a.w};
      const x0 = bandAt(into).x0 - 12, out = col.x1 + 16 + k * 6, lane = r.y1 + 20 + (k - 1) * 7;
      pts = [[a.x + a.w, ay], [out, ay], [out, lane], [x0, lane], [x0, by], [b.x - 2, by]];
      return {e, d: rounded(pts, 12), pts, lx: (out + x0) / 2, ly: lane - 5, anchor, one, slide: [out, x0]};
    }
    if (sb > sa && outOf && !into) {
      // Out of a route: down the right of the bands, below the last of them, and in from the left.
      const q = bandAt(outOf), g = st.data, me = (g.routes || []).find(x => x.id === outOf);
      const beside = (g.routes || []).filter(x => me && x.node === me.node && bandAt(x.id)).map(x => bandAt(x.id));
      const x1 = q.x1 + 12, low = Math.max(...beside.map(x => x.y1)) + 12, inx = b.x - 16;
      pts = [[a.x + a.w, ay], [x1, ay], [x1, low], [inx, low], [inx, by], [b.x - 2, by]];
      return {e, d: rounded(pts, 12), pts, lx: (x1 + inx) / 2, ly: low - 5, anchor, one, slide: [x1, inx]};
    }
    if (passed.length) {
      // Back past routes: over its own section, up the right of the bands and of every card
      // between, and along below the stage it goes back to.
      const k = slot(st._back, sa, e.to), kin = slot(st._backIn, sb, e.to), r = st.secBox.get(sa) || {y0: a.y}, rb = st.secBox.get(sb) || {y1: b.y + b.h};
      const lane = r.y0 - 20 - k * (secA.blane || BLANE), sx = clearOfNames(st, a, lane, ax + k * 8);
      const between = (st._cards || []).filter(q => q.y < lane && q.y + q.h > rb.y1).map(q => q.x + q.w);
      const right = Math.max(...passed.map(id => bandAt(id).x1), rb.x1 || 0, ...between) + 24 + k * 6;
      const col = st.colBox.get(sb + ':' + cb) || {x1: b.x + b.w}, colA = st.colBox.get(sa + ':' + ca) || {x1: a.x + a.w};
      const gx = col.x1 + 10 + kin * 4, low = rb.y1 + 10;
      pts = [...upFrom(st, a, sx, lane, colA.x1 + 10 + k * 6), [right, lane], [right, low], [gx, low], [gx, by], [b.x + b.w + 2, by]];
      return {e, d: rounded(pts, 12), pts, lx: (sx + right) / 2, ly: lane - 5, anchor, one, slide: [sx, right]};
    }
    if (sa === sb && ca === cb && b.y >= a.y + a.h - 1) {
      // Down the column, to the next card below; into the card past its stage's name when that is
      // over it.
      const top = a.y + a.h, dy = Math.max(18, (b.y - top) * 0.5);
      const bx = clearOfNames(st, b, top, b.x + b.w / 2);
      // (Moved past the name: straight down from there when the card above reaches that far.)
      const ax = bx !== b.x + b.w / 2 && bx > a.x + 4 && bx < a.x + a.w - 4 ? bx : a.x + a.w / 2;
      d = `M${ax} ${top} C${ax} ${top + dy}, ${bx} ${b.y - dy}, ${bx} ${b.y - 2}`;
      pts = [[ax, top], [ax, top + dy], [bx, b.y - dy], [bx, b.y - 2]];
      lx = (ax + bx) / 2 + 6; ly = (top + b.y) / 2 + 4; anchor = 'start';
      // Its words in the gap between the two cards: one line.
      one = true;
    } else if (sa === sb && cb >= ca) {
      // Forward across the section (or up its column).
      const left = bx < ax;
      const sx = left ? a.x : a.x + a.w, ex = left ? b.x + b.w + 2 : b.x - 2, mx = (sx + ex) / 2;
      if (Math.abs(ay - by) < 3 || left) {
        d = `M${sx} ${ay} C${mx} ${ay}, ${mx} ${by}, ${ex} ${by}`;
        pts = [[sx, ay], [mx, ay], [mx, by], [ex, by]];
        lx = mx; ly = Math.min(ay, by) - 7;
      } else {
        // A branch: along, then down (or up) in the gap just before the
        // stage it goes to, so branches to one stage split from one line
        // and nothing beside the path is crossed.
        const lane = Math.max(sx + 14, ex - 22);
        pts = [[sx, ay], [lane, ay], [lane, by], [ex, by]];
        d = rounded(pts, 10);
        // Its words just before the card it leads to, so they name that branch.
        lx = ex - 6; ly = by - 6; anchor = 'end';
      }
    } else if (sa === sb && cb < ca) {
      // Back to an earlier stage of the section: over the top of the section.
      // Numbered per section, so the region above them knows how many there are.
      const k = slot(st._back, sa, e.to), r = st.secBox.get(sa) || {y0: Math.min(a.y, b.y)};
      const lane = r.y0 - 20 - k * (secA.blane || BLANE);
      const sx = clearOfNames(st, a, lane, ax + k * 8);
      const ex = clearOfNames(st, b, lane, bx + 16 + k * 8);
      const colA = st.colBox.get(sa + ':' + ca) || {x1: a.x + a.w}, colB = st.colBox.get(sb + ':' + cb) || {x0: b.x};
      const up = upFrom(st, a, sx, lane, colA.x1 + 10 + k * 6), down = downInto(st, b, ex, lane, colB.x0 - 12 - k * 6);
      pts = [...up, ...down];
      d = rounded(pts, 12);
      lx = (sx + ex) / 2; ly = lane - 5; slide = [sx, ex];
    } else if (sb > sa) {
      // On to a later section: out through the column gap (inside a
      // region's own margin, never along its border), along the gap below
      // the section, and in from the left. Past a section between them: down
      // the graph's left margin and along the gap above the section it goes
      // to, so no line runs through the stages between.
      const k = slot(st._lane, sa, e.from), kin = slot(st._in, sb, e.to);
      const col = st.colBox.get(sa + ':' + ca) || {x1: a.x + a.w}, r = st.secBox.get(sa) || {y1: a.y + a.h};
      const boxed = secA.within || secA.group, lastCol = col.x1 >= (r.x1 || 0) - 1;
      const out = boxed && lastCol ? col.x1 + 8 + Math.min(k, 4) * 3 : col.x1 + 16 + k * 6;
      const endsGroup = secA.group && secB.group !== secA.group;
      const lane = r.y1 + (secA.within ? 44 : endsGroup ? 28 : 20) + (k - 1) * 7;
      const inx = secB.within || secB.group ? b.x - 10 - Math.min(kin, 3) * 3 : b.x - 16 - kin * 5;
      const rb = st.secBox.get(sb) || {y0: b.y};
      // Down past the sections between, when a straight way past their cards is
      // free; else round by the margin.
      const clear = (x, y0, y1) => !(st._cards || []).some(q => x > q.x - 8 && x < q.x + q.w + 8 && y1 > q.y - 4 && y0 < q.y + q.h + 4);
      const between = (lay.sections || []).slice(sa + 1, sb).some((x, i) => st.secBox.has(sa + 1 + i)) && !clear(inx, lane, by);
      // The margin a long way round takes: the nearer side, past every
      // section between (inside a workflow's region, its own right margin).
      let right = -Infinity;
      for (let i = sa; i <= sb; i++) { const q = st.secBox.get(i); if (q) right = Math.max(right, q.x1); }
      const mxL = minX - 14 - k * 6, mxR = right + 12 + Math.min(k, 5) * 4;
      const mx = Math.abs(out - mxR) + Math.abs(mxR - inx) < Math.abs(out - mxL) + Math.abs(mxL - inx) ? mxR : mxL;
      if (between) {
        const top = rb.y0 - 30 - kin * 5;
        pts = [[a.x + a.w, ay], [out, ay], [out, lane], [mx, lane], [mx, top], [inx, top], [inx, by], [b.x - 2, by]];
        lx = (out + mx) / 2; ly = lane - 5; slide = [out, mx];
      } else {
        pts = [[a.x + a.w, ay], [out, ay], [out, lane], [inx, lane], [inx, by], [b.x - 2, by]];
        lx = (out + inx) / 2; ly = lane - 5; slide = [out, inx];
      }
      d = rounded(pts, 12);
    } else if (sb < sa && sb >= 0) {
      // Back to an earlier section: up over the top of its own section, along
      // to the gap right of the stage it goes back to, and into it from there.
      const k = slot(st._back, sa, e.to), r = st.secBox.get(sa) || {y0: a.y};
      const kin = slot(st._backIn, sb, e.to);
      const col = st.colBox.get(sb + ':' + cb) || {x1: b.x + b.w};
      const lane = r.y0 - 20 - k * (secA.blane || BLANE);
      const sx = clearOfNames(st, a, lane, ax + k * 8), gx = col.x1 + 10 + kin * 6;
      const colA = st.colBox.get(sa + ':' + ca) || {x1: a.x + a.w};
      pts = [...upFrom(st, a, sx, lane, colA.x1 + 10 + k * 6), [gx, lane], [gx, by], [b.x + b.w + 2, by]];
      d = rounded(pts, 12);
      lx = (sx + gx) / 2; ly = lane - 5; slide = [sx, gx];
    } else {
      const top = a.y, dy = Math.max(30, (top - b.y - b.h) * 0.5);
      d = `M${ax} ${top} C${ax} ${top - dy}, ${bx} ${b.y + b.h + dy}, ${bx} ${b.y + b.h + 2}`;
      pts = [[ax, top], [ax, top - dy], [bx, b.y + b.h + dy], [bx, b.y + b.h + 2]];
      lx = (ax + bx) / 2; ly = (top + b.y + b.h) / 2;
    }
    // A route a card or an open workflow's box stands in: the clear way round instead (its words
    // at the middle of its longest stretch across).
    if (pts && b && !clearPath(st, pts, a, b)) {
      const way = clearWay(st, e, a, b, pts);
      if (way) {
        pts = way; d = rounded(pts, 10); one = false; slide = null; anchor = 'middle';
        let best = null;
        for (let i = 1; i < pts.length; i++) if (pts[i][1] === pts[i - 1][1] && (!best || Math.abs(pts[i][0] - pts[i - 1][0]) > best.w))
          best = {w: Math.abs(pts[i][0] - pts[i - 1][0]), x: (pts[i][0] + pts[i - 1][0]) / 2, y: pts[i][1]};
        if (best) { lx = best.x; ly = best.y - 5; slide = [pts[0][0], pts[pts.length - 1][0]]; }
      }
    }
    return {e, d, pts, lx, ly, anchor, one, slide};
  }
  // Draws one routed edge r (see routeEdge) with the arrowhead for its state, and records its
  // extent for the bounds. Every move is a solid line, neutral; a step's condition is on its card.
  function drawEdge(st, r) {
    const L = st.layers, e = r.e, d = r.d;
    const marker = e.state === 'planned' ? 'planned' : 'def';
    const p = s('path', {d, class: `g-edge k-${e.kind} e-${e.state}`, 'marker-end': `url(#${st.pfx}g-arrow-${marker})`,
      'data-edge': e.id, 'data-from': e.from, 'data-to': e.to, 'data-state': e.state}, L.edges);
    p.setAttribute('aria-hidden', 'true');
    let ex0 = Infinity, ey0 = Infinity, ex1 = -Infinity, ey1 = -Infinity;
    for (const [x, y] of r.pts) { ex0 = Math.min(ex0, x); ex1 = Math.max(ex1, x); ey0 = Math.min(ey0, y); ey1 = Math.max(ey1, y); }
    st._ext.push([ex0 - 6, ey0 - 6, ex1 + 6, ey1 + 6]);
  }
  // A line's words: only where the data has them (a move's condition, a
  // revision's reason), never a generic one. Never over other words, a
  // card or another line: two branches into one card, or two lanes side by
  // side, put theirs on the next free line.
  function edgeLabel(st, r, segs) {
    const e = r.e, label = e.label || '';
    if (!label) return;
    const anchor = r.anchor;
    // At most two lines (one in the gap between two cards, r.one), never cut: a long condition
    // takes the width it needs for that, so a branch's words stay a small block beside the card
    // they lead to.
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = '400 11px ' + (fontFamily || 'sans-serif');
    // wOf: the width of a text in the label font; maxw: the words' widest line for this kind of edge.
    const wOf = x => measureCtx.measureText(x).width, maxw = e.kind === 'revision' ? 340 : r.one ? LABELW + 60 : LABELW;
    // The words wrapped at width m (a word wider than m stands whole on a line of its own).
    const wrap = m => { const out = []; let line = '';
      for (const w of label.split(' ')) { const x = line ? line + ' ' + w : w;
        if (!line || wOf(x) <= m) line = x; else { out.push(line); line = w; } }
      if (line) out.push(line); return out; };
    let lines = [label];
    // (A move back's words lie on its lane in one line when the lane is long enough: two lines
    // there reach across its own turns.)
    const lane = r.slide ? Math.max(...r.slide) - Math.min(...r.slide) - 12 : 0;
    if (!r.one && wOf(label) > maxw && !(e.kind === 'revision' && wOf(label) <= lane)) {
      let m = maxw;
      lines = wrap(m);
      while (lines.length > 2) { m += 16; lines = wrap(m); }
    }
    let tw = Math.max(...lines.map(wOf)), up = (lines.length - 1) * 12;
    let lx = r.lx, tx0 = 0;
    // The left edge of the words when their anchor point is at x.
    const at = x => anchor === 'start' ? x : anchor === 'end' ? x - tw : x - tw / 2;
    // The block of words whose last line sits at `y` (its left at `tx0`).
    const box = y => [tx0 - 3, y - 12 - up, tx0 + tw + 3, y + 4];
    // Whether the words' block, with its last line at y, overlaps rectangle q [x0, y0, x1, y1].
    const over = (q, y) => { const [x0, y0, x1, y1] = box(y); return x0 < q[2] && q[0] < x1 && y0 < q[3] && q[1] < y1; };
    // Whether the words at y would lie across a rounds' or a box's border (inside or outside it is fine).
    const across = (q, y) => { const [x0, y0, x1, y1] = box(y);
      return over([q.x, q.y, q.x + q.w, q.y + q.h], y) && !(x0 >= q.x + 2 && y0 >= q.y + 2 && x1 <= q.x + q.w - 2 && y1 <= q.y + q.h - 2); };
    // Whether the words at y would cover other words or a card, or cross a border (never allowed).
    const hard = y => st._lbl.some(q => over(q, y))
      || (st._cards || []).some(q => over([q.x, q.y, q.x + q.w, q.y + q.h], y))
      || (st._borders || []).some(q => across(q, y));
    // Other lines' straight stretches, and this line's own stretches up or down: its words sit on
    // it, never across it (a short stub's words that reach past its turn would be crossed by it).
    const others = segs.filter(x => x.e !== e || (Math.abs(x.s[0] - x.s[2]) <= 1 && Math.abs(x.s[1] - x.s[3]) > 1)).map(x => x.s);
    // Whether the words at y would cover other words, a card, or another line's straight stretch.
    const hits = y => hard(y) || others.some(([x1, y1, x2, y2]) => over([Math.min(x1, x2) - 1, Math.min(y1, y2) - 1, Math.max(x1, x2) + 1, Math.max(y1, y2) + 1], y));
    // Never over other words or a card; off other lines when a free place is
    // near: a line or two away, or (on a long lane) further along it. Words
    // far from their own line would name the wrong one.
    // The places tried for the words as they are now shaped (tw wide).
    const xsNow = () => { const xs = [r.lx];
    if (r.slide) {
      const [a0, a1] = [Math.min(...r.slide) + tw / 2 + 6, Math.max(...r.slide) - tw / 2 - 6];
      if (a1 > a0) for (const f of [0.25, 0.75, 0.1, 0.9, 0, 1, 0.4, 0.6, 0.5, 0.2, 0.8, 0.05, 0.95]) xs.push(a0 + (a1 - a0) * f);
    }
    // A one-line label right of its line may sit left of it instead (its words end there).
    const flip = r.one && anchor === 'start' ? r.lx - 12 - tw : null;
    if (flip != null) xs.push(flip);
    // Just clear of another line running up or down through where the words would be: their left
    // end past it, or their right end before it (never further than their own width away).
    const fromLeft = left => anchor === 'start' ? left : anchor === 'end' ? left + tw : left + tw / 2;
    for (const [x1, y1, x2, y2] of others) {
      if (Math.abs(x1 - x2) > 1 || Math.max(y1, y2) < r.ly - 64 || Math.min(y1, y2) > r.ly + 64) continue;
      for (const left of [x1 + 6, x1 - 6 - tw]) { const x = fromLeft(left); if (Math.abs(x - r.lx) <= tw) xs.push(x); }
    }
    return xs; };
    const ys = [r.ly, r.ly - 16, r.ly + 16, r.ly - 32, r.ly + 32, r.ly + 48, r.ly - 48];
    // The first place where the words pass test.
    const search = test => { for (const x of xsNow()) { lx = x; tx0 = at(x); const y = ys.find(v => !test(v)); if (y != null) return [x, y]; } return null; };
    // A place clear of every other line for the words as shaped, else narrower (two, three or four
    // lines: never cut), else as shaped somewhere clear of words, cards and borders.
    const shape = ls => { lines = ls; tw = Math.max(...lines.map(wOf)); up = (lines.length - 1) * 12; };
    const first = lines, shapes = [first];
    for (const parts of [2, 3, 4]) {
      const w = wrap(Math.ceil(wOf(label) / parts) + 8);
      if (w.length >= 2 && !shapes.some(x => x.join('\n') === w.join('\n'))) shapes.push(w);
    }
    // A place further from the line, a line at a time (down first, as a loop-back's words read
    // below it), where the words pass test.
    const away = test => { lx = r.lx; tx0 = at(lx);
      for (let i = 1; i <= 10; i++) { const u = r.ly - 16 * i, dn = r.ly + 16 * i;
        if (!test(dn)) return [lx, dn]; if (!test(u)) return [lx, u]; }
      return null; };
    let found = null;
    for (const ls of shapes) { shape(ls); found = search(hits); if (found) break; }
    if (!found) for (const ls of shapes) { shape(ls); found = away(hits); if (found) break; }
    if (!found) { shape(first); found = search(hard) || away(hard); }
    if (!found) {
      lx = r.lx; tx0 = at(lx); let y = r.ly;
      // Step away from the line (down first, as a loop-back's words read below it): to a spot clear
      // of other lines when one is within reach, else at least clear of words, cards and borders.
      for (const test of [hits, hard]) {
        if (!test(r.ly)) { y = r.ly; break; }
        let got = null;
        for (let i = 1; i <= 10 && got == null; i++) { const u = r.ly - 16 * i, dn = r.ly + 16 * i;
          if (!test(dn)) got = dn; else if (!test(u)) got = u; }
        if (got != null) { y = got; break; }
      }
      found = [lx, y];
    }
    [lx] = found; tx0 = at(lx);
    const ly = found[1];
    const t = s('text', {class: 'g-elabel k-' + e.kind + ' e-' + e.state, x: lx, y: ly - up, 'text-anchor': anchor, 'data-to': e.to, 'data-label-of': e.id}, st.layers.labels);
    if (lines.length === 1) t.textContent = lines[0];
    // (A space between the lines, so the words read whole as text.)
    else lines.forEach((x, i) => { const sp = s('tspan', {x: lx, dy: i ? 12 : 0}, t); sp.textContent = i ? x : x + ' '; });
    const b = box(ly);
    st._lbl.push(b);
    // The whole condition, when the words on the edge are its short form.
    if (lines.join(' ') !== label) s('title', {}, t).textContent = label;
    st._ext.push([b[0] - 1, b[1] - 1, b[2] + 1, b[3] + 1]);
  }

  // Draws node n's card at position p: its title, its second line, its state glyph and word, as one
  // focusable SVG group (role button). A folded entry is drawn by drawGroupCard.
  // Returns: the group element.
  function drawNode(st, n, p) {
    const L = st.layers;
    const word = STATE_WORD[n.state] || n.state;
    const g = s('g', {class: `g-node k-${n.kind} s-${n.state}` + (n.state === 'not_applicable' ? ' s-not_reached' : '') + (st.sel === n.id ? ' g-sel' : '')
      + (n.haskap ? ' g-haskap' : '')
      // A step that runs only on a condition: its card dashed (never a line).
      + (n.conditional && n.kind !== 'io' && n.kind !== 'group' ? ' g-cond' : ''), id: domId(st, n.id),
      tabindex: '0', role: 'button', 'data-node': n.id, 'data-state': n.state, 'data-kind': n.kind,
      transform: `translate(${p.x},${p.y})`}, L.nodes);
    // A step that runs on a condition says its rule, in the plan's words.
    const rule = n.condition && n.state === 'planned' ? n.condition.tag || n.condition.short || '' : '';
    if (n.kind === 'group') return drawGroupCard(st, n, p, g, word);
    g.setAttribute('aria-label', [n.label, word, n.line || '', n.condition ? T('runs {rule}', {rule: String(n.condition.rule || '').replace(/^When/, 'when').replace(/\.$/, '')}) : '']
      .filter(Boolean).join(', '));
    g.setAttribute('aria-haspopup', 'dialog');
    // A step done by one of the person's saved agents (harness/ui/plan_graph.py): an agent card
    // like any other, naming the agent and "Your agent" ("Your agent · missing" when it is gone).
    if (n.saved_agent) { g.dataset.savedAgent = n.saved_agent.id || ''; if (n.saved_agent.missing) g.dataset.missing = 'true'; }
    const round = n.kind === 'check' || n.kind === 'human' ? 20 : 10;
    s('rect', {class: 'g-halo', x: -3, y: -3, width: p.w + 6, height: p.h + 6, rx: round + 2}, g);
    s('rect', {class: 'g-focus', x: -4, y: -4, width: p.w + 8, height: p.h + 8, rx: round + 3}, g);
    s('rect', {class: 'g-card', width: p.w, height: p.h, rx: round}, g);
    if (n.kind !== 'check' && n.kind !== 'human') s('rect', {class: 'g-bar-l', x: 0, y: 8, width: 3.5, height: p.h - 16, rx: 1.75}, g);
    // A Haskap step's second line (what it is: "Haskap's checks of what the steps made").
    const line = n.line || '';
    const gy = (n.kind === 'check' || n.kind === 'human') && !line ? p.h / 2 : 19;
    const gl = s('g', {class: 'g-glyph', transform: `translate(18,${gy})`}, g);
    s('circle', {class: 'g-ring', r: 7}, gl);
    s('circle', {r: 7}, gl);
    if (GLYPH[n.state]) s('path', {d: GLYPH[n.state]}, gl);
    const title = s('text', {class: 'g-title', x: n.kind === 'io' ? 14 : 32, y: gy + 4.5}, g);
    if (n.kind === 'check' || n.kind === 'human') {
      title.textContent = fit(n.label, 12.5, 650, p.w - 44);
      title.setAttribute('style', 'font-size:12.5px');
      if (line) { const l2 = s('text', {class: 'g-model g-line', x: 32, y: p.h - 10}, g); l2.textContent = fit(line, 11.5, 400, p.w - 42);
        if (l2.textContent !== line) s('title', {}, l2).textContent = line; }
      return g;
    }
    title.textContent = fit(n.label, 13, 650, p.w - 44);
    if (n.kind === 'io') {
      const sub = s('text', {class: 'g-model', x: 14, y: 41}, g); sub.textContent = fit(n.line || n.sub || '', 12, 400, p.w - 26);
      return g;
    }
    // Its second line: what it is ("Haskap's own step", "Your agent, version 2").
    const line2 = s('text', {class: 'g-model', x: 14, y: 39}, g);
    line2.textContent = fit(n.sub || '', 12, 400, p.w - 26);
    // Bottom line: where it stands.
    const by = p.h - 21;
    let x = 12;
    // Words that run past their line: the rest on the bottom line, before where it stands, never
    // cut short.
    const said = n.sub || '';
    if (said && line2.textContent !== said) {
      const words = said.split(' '), max = p.w - 26, room = max - 60; let a = '';
      while (words.length && fit(a + (a ? ' ' : '') + words[0], 12, 400, max) === a + (a ? ' ' : '') + words[0]) a += (a ? ' ' : '') + words.shift();
      // A condition ("... when ...") starts the second line when it fits there.
      const at = said.indexOf(' when ');
      if (at > 0 && fit(said.slice(0, at), 12, 400, max) === said.slice(0, at)
          && fit(said.slice(at + 1), 12, 400, room) === said.slice(at + 1)) {
        a = said.slice(0, at); words.splice(0, words.length, ...said.slice(at + 1).split(' '));
      }
      if (a && words.length) {
        line2.textContent = a;
        const l3 = s('text', {class: 'g-model', x: 14, y: by + 11.5}, g); l3.dataset.part = 'graph-sub-rest';
        l3.textContent = fit(words.join(' '), 12, 400, room);
        if (l3.textContent !== words.join(' ')) s('title', {}, l3).textContent = said;
        x = 14 + (measureCtx ? (measureCtx.font = '400 12px ' + (fontFamily || 'sans-serif'), measureCtx.measureText(l3.textContent).width) : l3.textContent.length * 6) + 8;
      }
    }
    const meta = rule ? rule : n.line && n.state !== 'working' ? n.line : n.kind === 'agent' ? word : '';
    const right = s('text', {class: n.state === 'working' ? 'g-meta' : 'g-word', x: p.w - 10, y: by + 11.5, 'text-anchor': 'end'}, g);
    // The state word, whole when it fits.
    const room = Math.max(30, p.w - x - 14);
    const whole = fit(meta, 11, 650, room);
    right.textContent = whole === meta || !n.state ? whole : fit(n.state === 'working' ? word : meta, 11, 650, room);
    if (right.textContent !== meta && meta) s('title', {}, right).textContent = meta;
    return g;
  }

  // A folded entry: its name, its credit, and that it opens ("Show every step").
  // Draws into g; returns g.
  function drawGroupCard(st, n, p, g, word) {
    g.classList.add('g-gcard');
    g.setAttribute('aria-expanded', 'false');
    g.setAttribute('aria-label', [n.label, word, n.sub || '', T('folded: Enter shows every step')].filter(Boolean).join(', '));
    g.removeAttribute('aria-haspopup');
    s('rect', {class: 'g-halo', x: -3, y: -3, width: p.w + 6, height: p.h + 6, rx: 12}, g);
    s('rect', {class: 'g-focus', x: -4, y: -4, width: p.w + 8, height: p.h + 8, rx: 13}, g);
    s('rect', {class: 'g-card', width: p.w, height: p.h, rx: 10}, g);
    s('rect', {class: 'g-bar-l', x: 0, y: 8, width: 3.5, height: p.h - 16, rx: 1.75}, g);
    const gl = s('g', {class: 'g-glyph', transform: 'translate(18,19)'}, g);
    s('circle', {class: 'g-ring', r: 7}, gl); s('circle', {r: 7}, gl);
    if (GLYPH[n.state]) s('path', {d: GLYPH[n.state]}, gl);
    const t = s('text', {class: 'g-title', x: 32, y: 23.5}, g); t.textContent = fit(n.label, 13, 650, p.w - 44);
    const sub = s('text', {class: 'g-model', x: 14, y: 41}, g); sub.textContent = fit(n.sub || word, 11.5, 400, p.w - 26);
    if ((n.sub || '') !== sub.textContent) s('title', {}, g).textContent = n.label + ': ' + n.sub;
    const more = s('text', {class: 'g-word g-gopen', x: p.w - 10, y: p.h - 9, 'text-anchor': 'end'}, g);
    more.textContent = T('Show every step') + ' ›';
    return g;
  }

  // ---------------------------------------------------------------- viewport
  // The zoom and pan limits, from the graph's bounds and the view's size:
  // zoomed out, the graph still fills at least MINFILL of the view in its
  // longer direction (a small graph never shrinks below KSMALL, where its
  // cards stay readable); zoomed in, never past KMAX; panned, at least half
  // the view (or the whole graph, when it is smaller than that) stays graph.
  // Every way of moving the view goes through clampView: wheel, pinch, drag,
  // buttons, keys, Fit, and a graph that grew or shrank.
  // MARGIN is the screen room Fit leaves around the graph (with the bounds'
  // own 16 units, about 40 px), and a graph smaller than the view is never
  // panned closer than that to an edge.
  const KMAX = 3, KSMALL = 0.75, MINFILL = 0.6, FITMAX = 1.25, KEEP = 0.5, MARGIN = 24;
  // The canvas's size on screen {w, h, r, real}; real is false while it has no size (a hidden tab),
  // when 800 x 500 stands in.
  function box(st) { const r = st.svg.getBoundingClientRect(); return {w: r.width || 800, h: r.height || 500, r, real: r.width > 0 && r.height > 0}; }
  // The zoom limits and fit scales for the current bounds and view {kMin, kMax, kFit, kFill, w, h,
  // bw, bh, b, real}, or null when nothing is drawn.
  function limits(st) {
    const b = st.bounds; if (!b) return null;
    const {w, h: hh, real} = box(st);
    const bw = Math.max(1, b.maxX - b.minX), bh = Math.max(1, b.maxY - b.minY);
    const kFill = Math.min(w / bw, hh / bh);
    const kFit = Math.min(Math.max(1, w - 2 * MARGIN) / bw, Math.max(1, hh - 2 * MARGIN) / bh);
    const kMin = Math.min(kFill * MINFILL, KSMALL);
    const kMax = Math.max(KMAX, kMin);
    return {kMin, kMax, kFit, kFill, w, h: hh, bw, bh, b, real};
  }
  // View transform t held inside the zoom and pan limits. Returns a new {k, x, y} (t when nothing is drawn).
  function clamped(st, t) {
    const L = limits(st); if (!L) return t;
    const k = Math.min(L.kMax, Math.max(L.kMin, t.k)), b = L.b;
    const keepX = Math.min(L.bw * k + MARGIN, L.w * KEEP), keepY = Math.min(L.bh * k + MARGIN, L.h * KEEP);
    const x = Math.min(L.w - keepX - b.minX * k, Math.max(keepX - b.maxX * k, t.x));
    const y = Math.min(L.h - keepY - b.minY * k, Math.max(keepY - b.maxY * k, t.y));
    return {k, x, y};
  }
  // Brings the view within the limits; true when that moved it. A graph
  // with no size on screen (a hidden tab) is left as it is until shown.
  function clampView(st) {
    if (!st.bounds || !box(st).real) return false;
    const c = clamped(st, st.t);
    if (Math.abs(c.k - st.t.k) < 1e-9 && Math.abs(c.x - st.t.x) < 1e-6 && Math.abs(c.y - st.t.y) < 1e-6) return false;
    st.t = c; return true;
  }
  // Applies the current view: clamps it, sets the transform, updates the
  // controls, edge hints and overview.
  function apply(st) {
    clampView(st);
    st.vp.setAttribute('transform', `translate(${st.t.x},${st.t.y}) scale(${st.t.k})`);
    st.host.dataset.zoom = st.t.k.toFixed(3);
    controls(st);
    beyond(st);
    viewMini(st);
  }
  // Which edges of the view the graph runs past (by more than a few pixels):
  // each says so with its "More" button, and host[data-more] lists them.
  function beyond(st) {
    if (!st.more) return;
    const b = st.bounds, {w, h: hh, real} = box(st), k = st.t.k, out = [];
    if (b && real) {
      if (b.maxX * k + st.t.x > w + 6) out.push('right');
      if (b.minX * k + st.t.x < -6) out.push('left');
      if (b.maxY * k + st.t.y > hh + 6) out.push('down');
    }
    for (const [dir, btn] of Object.entries(st.more)) btn.hidden = !out.includes(dir);
    st.host.dataset.more = out.join(' ');
    if (out.length) placeMore(st, out);
  }
  // The words of each "More" button, and its arrow alone where the words have no room.
  const MORE_WORDS = {right: [T('More') + ' →', '→'], left: ['← ' + T('More'), '←'], down: [T('More') + ' ↓', '↓']};
  // Places each shown "More" button where it covers no card and no words: the left and right
  // ones along their edge (a little further in when the edge has no room), the one below along
  // the bottom (higher up, still in the lower half, when the bottom has no room), each at the
  // free place nearest the middle of its edge, and never over another one. Where its words
  // have no room its arrow alone is shown (its name keeps the words); where neither has, its
  // arrow stands over a card's empty part, clear of every word; where even that has none, in
  // the middle of its edge.
  function placeMore(st, out) {
    const {w, h: hh, r} = box(st), k = st.t.k, gap = 3, edge = 8;
    const cr = st.canvas.getBoundingClientRect();
    const ox = r.left - cr.left - st.canvas.clientLeft, oy = r.top - cr.top - st.canvas.clientTop;
    // On screen now, in the drawing's own pixels: the boxes of these elements.
    const boxes = els => els.map(e => e.getBoundingClientRect()).filter(b => b.width && b.right > r.left && b.left < r.right && b.bottom > r.top && b.top < r.bottom)
      .map(b => [b.left - r.left, b.top - r.top, b.right - r.left, b.bottom - r.top]);
    const L = st.layers, placed = [], cards = [];
    for (const p of st.pos.values()) cards.push([p.x * k + st.t.x, p.y * k + st.t.y, (p.x + p.w) * k + st.t.x, (p.y + p.h) * k + st.t.y]);
    // The words drawn beside the cards (an entry's heading, a line's words, a stage's name); the
    // words on the cards only when they are needed.
    const words = L ? boxes([...L.labels.querySelectorAll('text'), ...L.regions.querySelectorAll('text')]) : [];
    let onCards = null;
    const clear = (list, x0, y0, x1, y1) => !list.some(([a, b, c, d]) => x0 - gap < c && x1 + gap > a && y0 - gap < d && y1 + gap > b);
    // free(x0, y0, x1, y1) in tier 0 (clear of cards and words) or 1 (clear of every word).
    const freeIn = tier => (x0, y0, x1, y1) => clear(placed, x0, y0, x1, y1) && clear(words, x0, y0, x1, y1)
      && (tier ? clear(onCards || (onCards = L ? boxes([...L.nodes.querySelectorAll('text')]) : []), x0, y0, x1, y1) : clear(cards, x0, y0, x1, y1));
    // The free place on a line nearest its middle: the centre along [lo, hi] at which
    // fits(centre) holds, or undefined.
    const nearest = (mid, lo, hi, fits) => {
      for (let d = 0; d <= Math.max(mid - lo, hi - mid); d += 4) {
        const c = [mid - d, mid + d].find(v => v >= lo && v <= hi && fits(v));
        if (c !== undefined) return c;
      }
      return undefined;
    };
    // Where a button of [bw, bh] in direction dir has room by free: [left, top] of its box, or null.
    const room = (dir, [bw, bh], free) => {
      if (dir === 'down') {
        const lo = bw / 2 + edge, hi = w - lo, mid = Math.min(Math.max(w / 2, lo), hi);
        for (let top = hh - edge - bh; top >= hh / 2; top -= 6) {
          const x = nearest(mid, lo, hi, v => free(v - bw / 2, top, v + bw / 2, top + bh));
          if (x !== undefined) return [x - bw / 2, top];
        }
        return null;
      }
      // Along its side, then a little further in (at most a fifth of the width).
      const lo = bh / 2 + edge, hi = hh - lo, mid = Math.min(Math.max(hh / 2, lo), hi);
      for (let inset = 0; inset <= w / 5; inset += 6) {
        const x0 = dir === 'left' ? edge + inset : w - edge - bw - inset;
        const y = nearest(mid, lo, hi, v => free(x0, v - bh / 2, x0 + bw, v + bh / 2));
        if (y !== undefined) return [x0, y - bh / 2];
      }
      return null;
    };
    st.moreSize = st.moreSize || {};
    for (const dir of ['right', 'left', 'down'].filter(d => out.includes(d))) {
      const btn = st.more[dir];
      // Its size with its words (0) or its arrow alone (1), measured once each.
      const size = i => {
        const key = dir + i;
        if (!st.moreSize[key]) { btn.textContent = MORE_WORDS[dir][i]; if (btn.offsetWidth) st.moreSize[key] = [btn.offsetWidth, btn.offsetHeight]; }
        return st.moreSize[key] || [i ? 32 : 90, 30];
      };
      let tight = 0, sz = size(0), at = null;
      for (const [i, tier] of [[0, 0], [1, 0], [1, 1]]) {
        at = room(dir, size(i), freeIn(tier));
        if (at) { tight = i; sz = size(i); break; }
      }
      const [bw, bh] = sz;
      if (!at) at = dir === 'down' ? [w / 2 - bw / 2, hh - edge - bh] : [dir === 'left' ? edge : w - edge - bw, hh / 2 - bh / 2];
      btn.textContent = MORE_WORDS[dir][tight];
      if (dir === 'down') { btn.style.left = (ox + at[0] + bw / 2) + 'px'; btn.style.top = (oy + at[1]) + 'px'; btn.style.bottom = 'auto'; }
      else {
        btn.style.top = (oy + at[1] + bh / 2) + 'px';
        if (dir === 'left') btn.style.left = (ox + at[0]) + 'px';
        else btn.style.right = (st.canvas.clientWidth - ox - at[0] - bw) + 'px';
      }
      placed.push([at[0], at[1], at[0] + bw, at[1] + bh]);
    }
  }
  // ------------------------------------------------------------ overview
  // A graph Fit shows as a part, not whole (partOf), has an overview, never over
  // its drawing. A view at least SIDE_MIN wide: a column beside the drawing
  // (.g-side, the drawing narrower by as much), unless the toolbar's Overview
  // hid it (remembered on this browser). A narrower view (a phone): the line
  // above the drawing (the stage in view, the ones before and after), its
  // stages as a list in place of the drawing when that line is pressed.
  const SIDE_MIN = 600, OVERVIEW_KEY = 'haskap.graph.overview';
  let overviewOn = (() => { try { return localStorage.getItem(OVERVIEW_KEY) !== 'off'; } catch (e) { return true; } })();
  // The canvas's width, the overview column's included (what decides the layout and whether a graph is large).
  const areaW = st => (st.canvas && st.canvas.clientWidth) || box(st).w;
  // Whether the graph has cards off-screen at a readable size, so an overview helps: fitted whole in
  // the canvas (no margin reserved) its smallest words would be smaller than readable. Then Fit shows
  // the current workflow readable with the rest past the edge (fitView) and the overview beside it. A
  // graph that fits the canvas whole at a readable size — a short few-step one, or one whose cards all
  // sit in view even where Fit's margin would not — has every card in view, so no overview. This uses
  // no margin (unlike fitK), so a graph that only the margin pushes past readable keeps none. Compact:
  // never.
  function partOf(st) {
    const b = st.bounds; if (!b || st.compact) return false;
    const fit = Math.min(FITMAX, areaW(st) / Math.max(1, b.maxX - b.minX), box(st).h / Math.max(1, b.maxY - b.minY));
    return fit < readK(st) - 1e-6;
  }
  // Shows the overview the graph and the view call for (before a view is made for the drawing's
  // room): the side column (or its strip of marks) on a wide view, the stage line on a narrow one,
  // or neither; moves the stage list and "Whole graph" to where that view shows them.
  function placeOverview(st) {
    const o = st.ov; if (!o || !box(st).real) return;
    // Every graph (not a compact one) on a view at least SIDE_MIN wide shows the side panel (its
    // map and its stages by name) beside the drawing, unless the toolbar's Hide side panel hid
    // it (overviewOn, remembered on this browser); a narrower view (a phone) shows the stage line
    // above it when the graph is too large to read whole (partOf).
    const wide = areaW(st) >= SIDE_MIN, part = !st.compact;
    const side = part && wide && overviewOn, nav = partOf(st) && !wide;
    o.side.hidden = !side; st.canvas.classList.toggle('g-sided', side);
    o.nav.hidden = !nav;
    st.ovBtn.hidden = !(part && wide); st.ovBtn.setAttribute('aria-pressed', String(side));
    st.ovBtn.textContent = side ? T('Hide side panel') : T('Show side panel');
    const said = side ? T('Hide the side panel: the map and the steps') : T('Show the side panel: the map and the steps');
    st.ovBtn.title = said; st.ovBtn.setAttribute('aria-label', said);
    // The stages and "Whole graph": in the column, or in the list a narrow view shows.
    const home = nav ? o.olist : o.side;
    if (o.stages.parentNode !== home) { if (nav) home.append(o.stages, o.whole); else { o.row.prepend(o.whole); home.append(o.stages); } }
    o.whole.textContent = nav ? T('The whole drawing, small') : T('Whole graph');
    o.whole.title = T('Show the whole graph, small (Fit shows it at a readable size again)'); o.whole.setAttribute('aria-label', o.whole.title);
    if (!nav) openList(st, false);
    st.host.dataset.overview = side ? 'side' : nav ? 'nav' : '';
  }
  // The toolbar's Hide side panel / Show side panel: the whole panel, on every graph, remembered.
  function setOverview(st, on) {
    overviewOn = !!on;
    try { localStorage.setItem(OVERVIEW_KEY, on ? 'on' : 'off'); } catch (e) { /* private window */ }
    placeOverview(st);
    st.live.textContent = on ? T('Side panel shown beside the graph.') : T('Side panel hidden.');
    refit(st);
  }
  // The stages of the graph as drawn, in the order the work flows: each
  // workflow of a plan of several (its name, state and how it went), and each
  // stage outside them (its card's name and line; several cards: the stage's
  // name and theirs). `box`: what it covers (graph units); `from`: its top left.
  // A stage of several cards is completed only when all of them are (or were skipped): one
  // completed beside one not reached is not reached, never a green mark over steps that did not run.
  const STAGE_RANK = ['working', 'waiting', 'failed', 'blocked', 'interrupted', 'paused', 'stopped', 'warning', 'refused',
    'queued', 'planned', 'not_reached', 'completed', 'skipped', 'not_applicable'];
  // Returns: the stages as drawn [{id, label, state, line, box, from}], in row order.
  function stagesOf(st) {
    const g = st.data, out = [], seen = new Set(), groups = (st.base || g).groups || [], rowGroup = g.rowGroup || new Map(), byRow = new Map();
    for (const n of g.nodes) {
      if (!st.pos.has(n.id)) continue;
      if (!byRow.has(n.row)) byRow.set(n.row, []);
      byRow.get(n.row).push(n);
    }
    // The bounding box of the given nodes' cards.
    const around = ns => { const ps = ns.map(n => st.pos.get(n.id));
      return {x0: Math.min(...ps.map(p => p.x)), y0: Math.min(...ps.map(p => p.y)), x1: Math.max(...ps.map(p => p.x + p.w)), y1: Math.max(...ps.map(p => p.y + p.h))}; };
    for (const r of g.rows || []) {
      const ns = byRow.get(r.id) || [], top = ns;
      const gid = rowGroup.get(r.id) || (top.find(n => n.kind === 'group') || {}).id;
      if (gid) {
        if (seen.has(gid)) continue;
        seen.add(gid);
        const gr = groups.find(x => x.id === gid); if (!gr) continue;
        // Its region (a workflow drawn without one, as a plan's research: its cards), or its card folded.
        const open = st.groupBox && st.groupBox.get(gid), reg = st.regionBox && st.regionBox.get(gid), card = st.pos.get(gid);
        const own = (gr.rows || []).flatMap(x => byRow.get(x) || []);
        const b = open || (card && {x0: card.x, y0: card.y, x1: card.x + card.w, y1: card.y + card.h}) || (own.length && around(own)); if (!b) continue;
        out.push({id: gid, label: gr.label, state: gr.state || 'planned', line: gr.summary || '', box: b, from: open && reg ? {x: reg.x, y: reg.y} : null});
        continue;
      }
      if (!top.length) continue;
      const one = top.length === 1 ? top[0] : null, states = top.map(n => n.state);
      // One agent in several stages (a loop's Builder): each named by its stage, the agent in its line.
      const twice = one && r.label && r.label !== one.label && (g.nodes || []).some(n => n !== one && n.label === one.label && n.row !== one.row);
      out.push({id: one ? one.id : r.id, label: twice ? r.label : one ? one.label : r.label || top[0].label,
        line: twice ? [one.label, one.line].filter(Boolean).join(' · ') : one ? one.line || '' : top.map(n => n.label).join(' · '),
        state: one ? states[0] : STAGE_RANK.find(x => states.includes(x)) || states[0], box: around(ns), from: null});
    }
    return out;
  }
  // A state's mark beside the drawing: the page's own (page/status.js), its glyph in its colour, hidden
  // from screen readers; a plain dot when status.js is not loaded. Returns the element.
  function stateIcon(state) {
    const S = window.HaskapStatus;
    if (S) { const e = S.icon(state, STATE_WORD[state]); e.setAttribute('aria-hidden', 'true'); return e; }
    return h('span', 'g-dot p-' + state);
  }
  // The overview's stages, drawn again with the graph (render): one button per stage (stagesOf), which
  // shows that stage readable (focusStage).
  function drawStages(st) {
    const o = st.ov; if (!o) return;
    // (A stage that had the keyboard's focus keeps it, drawn again.)
    const had = o.stages.contains(document.activeElement) ? document.activeElement.dataset.stage : '';
    o.list = st.data ? stagesOf(st) : [];
    o.stages.textContent = '';
    o.list.forEach((x, i) => {
      const li = h('li'), b = h('button'); b.type = 'button'; b.dataset.stage = x.id; b.dataset.state = x.state;
      const word = STATE_WORD[x.state] || x.state, gl = stateIcon(x.state);
      // Its state in words when its line does not begin with them.
      const line = x.line && x.line.toLowerCase().startsWith(word.toLowerCase()) ? x.line : [word, x.line].filter(Boolean).join(' · ');
      b.append(gl, h('span', 'g-sname', x.label), h('span', 'g-sline', line));
      b.title = x.label + ': ' + line; b.setAttribute('aria-label', T('{n} of {total}: {name}, {state}', {n: i + 1, total: o.list.length, name: x.label, state: line}));
      b.onclick = () => { openList(st, false); focusStage(st, x.id); };
      li.append(b); o.stages.append(li);
      if (had === x.id) b.focus({preventScroll: true});
    });
    o.at = '';
  }
  // A stage brought into view at a readable size, as Fit shows a large
  // graph's current workflow (focusView); a small one no larger than its
  // cards' own size, so going from stage to stage keeps about one size.
  function focusStage(st, id) {
    const x = (st.ov.list || []).find(y => y.id === id); if (!x) return;
    focusView(st, readK(st), x, Math.max(readK(st), 1));
    st.placed = true; st.auto = ''; apply(st);
    st.ov.held = {id, t: {...st.t}}; markStage(st);
    st.live.textContent = T('{name} in view.', {name: x.label});
  }
  // The stage before or after the one in view (the line above a narrow view).
  function stepStage(st, by) {
    const o = st.ov, i = o.list.findIndex(x => x.id === o.at), j = i + by;
    if (i >= 0 && j >= 0 && j < o.list.length) focusStage(st, o.list[j].id);
  }
  // The stages list in place of a narrow view's drawing, or the drawing again.
  function openList(st, on) {
    const o = st.ov; if (!o) return;
    on = !!on && !o.nav.hidden;
    if (o.olist.hidden === !on) return;
    o.olist.hidden = !on; o.where.setAttribute('aria-expanded', String(on));
    st.host.dataset.list = on ? 'open' : '';
    if (on) {
      const cur = o.stages.querySelector('[aria-current=true]') || o.stages.querySelector('button');
      if (cur) { cur.scrollIntoView({block: 'nearest'}); cur.focus({preventScroll: true}); }
      st.live.textContent = T('The stages of the graph, in order. Choose one to show it.');
    }
  }
  // The stage in view: the one a press brought there while the view stays
  // put, else the one the view shows most of. The column's and the list's
  // entry for it marked, the line above a narrow view naming it.
  function markStage(st) {
    const o = st.ov; if (!o || !o.list.length || !st.bounds) return;
    const {w, h: hh} = box(st), k = st.t.k, vx0 = -st.t.x / k, vy0 = -st.t.y / k, vx1 = (w - st.t.x) / k, vy1 = (hh - st.t.y) / k;
    const held = o.held && Math.abs(o.held.t.x - st.t.x) < 0.5 && Math.abs(o.held.t.y - st.t.y) < 0.5 && Math.abs(o.held.t.k - k) < 1e-6 && o.list.find(x => x.id === o.held.id);
    let at = held || null, most = 0;
    if (!at) for (const x of o.list) {
      const a = Math.max(0, Math.min(vx1, x.box.x1) - Math.max(vx0, x.box.x0)) * Math.max(0, Math.min(vy1, x.box.y1) - Math.max(vy0, x.box.y0));
      if (a > most + 1e-6) { most = a; at = x; }
    }
    at = at || o.list[0];
    if (o.at === at.id) return;
    o.at = at.id;
    for (const b of o.stages.querySelectorAll('button')) b.setAttribute('aria-current', String(b.dataset.stage === at.id));
    // In the column, its entry scrolled into the column's view (never the page).
    const cur = !o.side.hidden && o.stages.querySelector('[aria-current=true]');
    if (cur) { const sr = o.side.getBoundingClientRect(), cr = cur.getBoundingClientRect();
      if (cr.top < sr.top) o.side.scrollTop -= sr.top - cr.top + 4; else if (cr.bottom > sr.bottom) o.side.scrollTop += cr.bottom - sr.bottom + 4; }
    const i = o.list.indexOf(at), word = STATE_WORD[at.state] || at.state;
    o.where.textContent = '';
    o.where.append(stateIcon(at.state), h('b', '', at.label), h('span', '', T('{n} of {total}', {n: i + 1, total: o.list.length})));
    o.where.dataset.stage = at.id;
    o.where.setAttribute('aria-label', T('In view: {name}, {state} ({n} of {total}). Show every stage', {name: at.label, state: word, n: i + 1, total: o.list.length}));
    o.where.title = T('Every stage of the graph, as a list');
    const prev = o.list[i - 1], next = o.list[i + 1];
    o.prev.disabled = !prev; o.next.disabled = !next;
    for (const [b, x, t] of [[o.prev, prev, prev ? T('Previous: {name}', {name: prev.label}) : T('No previous stage')],
      [o.next, next, next ? T('Next: {name}', {name: next.label}) : T('No next stage')]]) { b.title = t; b.setAttribute('aria-label', t); }
  }
  // The map: the whole graph drawn small (its workflows' regions and its
  // cards in their states' colours), the part in view outlined. Drawn again
  // with the graph (render), its outline moved with the view (apply); the
  // export never includes it.
  const MAP_W = 164, MAP_H = 150;
  // Draws the overview's map for the current bounds (see above) and moves its outline to the view.
  function drawMini(st) {
    const m = st.mini, b = st.bounds; if (!m) return;
    m.svg.textContent = ''; m.view = null;
    s('title', {}, m.svg).textContent = T('The whole graph; the outlined part is in view. Press or drag to move there.');
    if (!b) return;
    const bw = b.maxX - b.minX, bh = b.maxY - b.minY;
    const sc = Math.min(MAP_W / bw, MAP_H / bh);
    m.svg.setAttribute('viewBox', `${b.minX} ${b.minY} ${bw} ${bh}`);
    m.svg.setAttribute('width', Math.round(bw * sc)); m.svg.setAttribute('height', Math.round(bh * sc));
    for (const r of (st.groupBox || new Map()).values()) s('rect', {class: 'm-box', x: r.x0, y: r.y0, width: r.x1 - r.x0, height: r.y1 - r.y0, rx: 14}, m.svg);
    for (const e of st.layers.nodes.querySelectorAll('.g-node[data-node]')) {
      const p = st.pos.get(e.dataset.node); if (!p) continue;
      s('rect', {class: 'm-card s-' + (e.dataset.state || 'planned'), x: p.x, y: p.y, width: p.w, height: p.h, rx: 6}, m.svg);
    }
    m.view = s('rect', {class: 'm-view'}, m.svg);
    m.b = b; m.sc = sc;
    viewMini(st);
  }
  // Moves the overview's outline to the part of the graph in view.
  function viewMini(st) {
    markStage(st);
    const m = st.mini; if (!m || !m.view || !st.bounds) return;
    const {w, h: hh} = box(st), k = st.t.k, b = m.b;
    const x0 = Math.max(b.minX, -st.t.x / k), y0 = Math.max(b.minY, -st.t.y / k);
    const x1 = Math.min(b.maxX, (w - st.t.x) / k), y1 = Math.min(b.maxY, (hh - st.t.y) / k);
    for (const [a, v] of [['x', x0], ['y', y0], ['width', Math.max(0, x1 - x0)], ['height', Math.max(0, y1 - y0)]]) m.view.setAttribute(a, v);
  }
  // Pressed or dragged on, the map brings that point of the graph to the middle of the view.
  function miniInteract(st) {
    const el = st.mini.svg;
    let on = false;
    // Centres the view on the graph point under the pointer.
    const go = ev => {
      const m = st.mini, r = m.svg.getBoundingClientRect(); if (!m.b || !r.width) return;
      const gx = m.b.minX + (ev.clientX - r.left) / m.sc, gy = m.b.minY + (ev.clientY - r.top) / m.sc;
      const {w, h: hh} = box(st), k = st.t.k;
      st.t = {k, x: w / 2 - gx * k, y: hh / 2 - gy * k}; st.placed = true; st.auto = ''; apply(st);
    };
    el.addEventListener('pointerdown', ev => { ev.preventDefault(); ev.stopPropagation(); on = true; try { el.setPointerCapture(ev.pointerId); } catch (e) { /* not capturable */ } go(ev); });
    el.addEventListener('pointermove', ev => { if (on) go(ev); });
    const end = () => { on = false; };
    el.addEventListener('pointerup', end); el.addEventListener('pointercancel', end); el.addEventListener('lostpointercapture', end);
  }
  // Buttons that would do nothing are off: at a limit, or with nothing drawn.
  function controls(st) {
    const L = limits(st), on = (b, ok) => { if (b) b.disabled = !ok; };
    // The toolbar button with this id in this graph.
    const q = id => st.host.querySelector('#' + CSS.escape(st.pfx + id));
    on(q('graph-zoom-in'), L && st.t.k < L.kMax - 1e-6);
    on(q('graph-zoom-out'), L && st.t.k > L.kMin + 1e-6);
    on(q('graph-fit'), !!L);
    on(st.exportBtn, !!L && !st.exportBusy);
  }
  // Fit's zoom: the whole graph in view with its margin, no larger than FITMAX, within the limits
  // (1 when nothing is drawn).
  function fitK(st) {
    const L = limits(st); if (!L) return 1;
    return Math.min(L.kMax, Math.max(L.kMin, Math.min(L.kFit, FITMAX)));
  }
  // Readable: the smallest words a graph draws are MINTEXT units; Fit never
  // shows them smaller than READPX on screen (a phone-width view: its own,
  // larger, as a phone is held further from reading size). A graph that
  // would be smaller whole is fitted at its current workflow instead (focusView),
  // the overview beside or above it showing the whole of it (placeOverview).
  const MINTEXT = 11, READPX = 9, READPX_NARROW = 11, READ_FIRST = 0.92, BUSY = ['working', 'waiting', 'failed', 'paused'];
  // The smallest readable zoom for this view's width.
  const readK = st => (areaW(st) < COMPACT_W ? READPX_NARROW : READPX) / MINTEXT;
  // Fit: the whole graph centred at fitK, or, when that is not readable, its current workflow at a
  // readable zoom (focusView) with no card cut at an edge (clearEdges). `whole`: the whole graph
  // however small (the overview's button). With `all` the view is applied and marked (data-fit);
  // without it only st.t is set.
  function fitView(st, all, whole) {
    if (!st.bounds) return;
    placeOverview(st);
    const {w, h: hh} = box(st), b = st.bounds;
    const bw = b.maxX - b.minX, bh = b.maxY - b.minY;
    const k = fitK(st), part = !whole && !st.compact && k < readK(st) - 1e-6;
    if (part) { focusView(st, readK(st)); clearEdges(st, readK(st)); }
    else st.t = {k, x: w / 2 - (b.minX + bw / 2) * k, y: hh / 2 - (b.minY + bh / 2) * k};
    if (!all) return;
    st.host.dataset.fit = part ? 'readable' : 'whole';
    st.placed = true; st.auto = whole ? 'whole' : 'fit'; apply(st);
  }
  // What a large graph's readable view shows: {box, at, from}. In a workflow
  // of entries, the entry of the work going on (or paused, failed, waiting:
  // BUSY), else the latest one that ran, else the first (`box`: its region
  // when open); otherwise (work going on outside every entry, as your
  // approval waiting; a graph of no entries) the whole graph. When the box
  // is larger than the view: `at`, the point shown in the middle (the work
  // going on, or the latest step that ran), or `from`, the point shown at
  // the top left (the workflow's own region, or where the flow starts).
  function focusOf(st) {
    const b = st.bounds, all = {x0: b.minX, y0: b.minY, x1: b.maxX, y1: b.maxY};
    const shown = (st.data.nodes || []).filter(n => st.pos.has(n.id));
    // The centre point of a card box.
    const centre = p => ({x: p.x + p.w / 2, y: p.y + p.h / 2});
    const busy = shown.find(n => BUSY.includes(n.state));
    // ran: whether a workflow group has started; inGroup: the group holding a node.
    const groups = (st.data.groups || []), ran = gr => gr.state && !['planned', 'not_reached', 'skipped', 'queued'].includes(gr.state);
    const inGroup = id => groups.find(gr => (gr.nodes || []).includes(id) || gr.id === id);
    const gr = busy ? inGroup(busy.id) : groups.filter(ran).pop() || groups[0];
    if (gr) {
      const open = st.groupBox && st.groupBox.get(gr.id), card = st.pos.get(gr.id);
      const at = busy && st.pos.has(busy.id) ? centre(st.pos.get(busy.id)) : !open && card ? centre(card) : null;
      const reg = st.regionBox.get(gr.id);
      return {box: open || all, at, from: !at && reg ? {x: reg.x, y: reg.y} : null};
    }
    if (busy) return {box: all, at: centre(st.pos.get(busy.id))};
    // The latest step that ran, in the order the work flows; else where the flow starts.
    const key = id => st.lay.colOf.get(id) || [99, 99];
    const done = shown.filter(n => n.state && !['planned', 'not_reached', 'skipped', 'queued'].includes(n.state))
      .sort((p, q) => { const [a, c] = key(p.id), [d, e] = key(q.id); return a - d || c - e || st.pos.get(p.id).y - st.pos.get(q.id).y; });
    if (done.length) return {box: all, at: centre(st.pos.get(done[done.length - 1].id))};
    // Nothing ran (a plan): from its first agent's column, so a narrow view opens on the work
    // itself (focusView starts there only when Haskap's checks before it take much of the view).
    const lead = shown.filter(n => n.kind === 'agent').sort((p, q) => { const [a, c] = key(p.id), [d, e] = key(q.id); return a - d || c - e; })[0];
    return {box: all, from: {x: lead ? st.pos.get(lead.id).x : all.x0, y: all.y0}};
  }
  // A readable view (zoom at least `kLow`) of what focusOf names (or
  // `aim`, a stage the overview names): the whole of it fitted when that is
  // readable (at most `kHigh`), else at `kLow`; a box larger than the view
  // shown from its `at` or `from` point, never past its own edges.
  const USES_ROOM = 0.3;
  // Sets st.t (does not apply it) to the readable view described above.
  function focusView(st, kLow, aim, kHigh = FITMAX) {
    const L = limits(st); if (!L) return;
    const {w, h: hh} = box(st), {box: t, at, from} = aim || focusOf(st), tw = t.x1 - t.x0, th = t.y1 - t.y0;
    const k = Math.min(L.kMax, Math.max(kLow, Math.min(kHigh, (w - 2 * MARGIN) / Math.max(1, tw), (hh - 2 * MARGIN) / Math.max(1, th))));
    // From its region's left, or from what it uses (its column to the left) when that takes little of the view.
    const fx = from && (from.x - t.x0) * k > USES_ROOM * w ? from.x : t.x0;
    const px = at ? w / 2 - at.x * k : MARGIN - fx * k, py = at ? hh * 0.4 - at.y * k : MARGIN - (from || {y: t.y0}).y * k;
    const x = tw * k <= w - 2 * MARGIN ? w / 2 - (t.x0 + tw / 2) * k : Math.min(MARGIN - t.x0 * k, Math.max(w - MARGIN - t.x1 * k, px));
    const y = th * k <= hh - 2 * MARGIN ? hh / 2 - (t.y0 + th / 2) * k : Math.min(MARGIN - t.y0 * k, Math.max(hh - MARGIN - t.y1 * k, py));
    st.t = {k, x, y};
  }
  // A graph's first view: Fit's for a graph mounted with opts.fit (kept as Fit, so each later size
  // of its canvas is fitted again: resized), else initialView's.
  function firstView(st) { if (st.opts.fit) fitView(st, true); else initialView(st); }
  // The first view: the whole graph when it is readable at that size;
  // otherwise readable, as Fit shows a large graph (focusView), a little
  // larger on a desktop.
  function initialView(st) {
    if (!st.bounds) return;
    // A workflow of entries not yet run: the whole of it, however small.
    if (isProcess(st.base || st.data) && (st.data.run || {}).preview) {
      fitView(st, true, true); st.placed = true; st.auto = 'whole'; apply(st); return;
    }
    fitView(st, false);
    const kLow = Math.max(READ_FIRST, readK(st));
    if (!st.compact && fitK(st) < kLow - 1e-6) { focusView(st, kLow); clearEdges(st, kLow); }
    st.placed = true; st.auto = 'initial'; apply(st);
  }
  // A card is whole in view when clear of an edge by CUT_PAD px (its outline and shadow are drawn past its box).
  const CUT_PAD = 6;
  // The least room a view moved for whole cards or words leaves between the drawing and the
  // canvas's left border.
  const LEFT_GAP = 12;
  // How many cards of `cards` in view at transform t (a view w x hh px) its left or right edge cuts.
  const cut = (cards, t, w, hh) => cards.filter(p => {
    const a = p.x * t.k + t.x, e = (p.x + p.w) * t.k + t.x, y0 = p.y * t.k + t.y, y1 = (p.y + p.h) * t.k + t.y;
    if (y0 >= hh || y1 <= 0) return false;
    return !(e <= 0 || a >= w || (a >= CUT_PAD && e <= w - CUT_PAD) || (a < CUT_PAD && e > w - CUT_PAD));
  }).length;
  // A large graph's readable view cuts no card at the drawing's left or
  // right edge where a little less zoom, or a move left into the drawing's
  // margin, avoids it: a card cut where the overview column begins reads as
  // covered by it (the first view, and Fit at its readable zoom). The view is made again (focusView, the same place) at a
  // zoom a little smaller each time, never below readable (readK), until no
  // card it shows crosses an edge; when none does, or work is going on (its
  // view is centred on that work), it stays as it was. Then a line's words
  // cut at the left edge are made whole (clearWords).
  function clearEdges(st, kHigh) {
    clearCards(st, kHigh);
    clearWords(st);
  }
  // Sets st.t to the view above that cuts no card (see clearEdges).
  function clearCards(st, kHigh) {
    const L = limits(st); if (!L || !st.data) return;
    const {w, h: hh} = box(st), was = {...st.t}, read = readK(st);
    const shown = (st.data.nodes || []).filter(n => st.pos.has(n.id));
    if (shown.some(n => ['working', 'waiting'].includes(n.state))) return;
    const cards = shown.map(n => st.pos.get(n.id)), PAD = CUT_PAD;
    // Whether no card in view at transform t is cut by the left or right edge.
    const clean = t => !cut(cards, t, w, hh);
    // The view at zoom t, moved left just enough that a card cut at the right
    // edge is whole, when that leaves every card shown whole on the left
    // whole and the drawing's left end in view (the room left of the first
    // card is the drawing's margin).
    const nudged = t => {
      let need = 0;
      for (const p of cards) {
        if (p.y * t.k + t.y >= hh || (p.y + p.h) * t.k + t.y <= 0) continue;
        const a = p.x * t.k + t.x, e = (p.x + p.w) * t.k + t.x;
        if (a < w && e > w - PAD && !(a < PAD)) need = Math.max(need, e - (w - PAD));
      }
      const u = {...t, x: t.x - need};
      // Nothing of the drawing goes past the left edge (no More to the left).
      const kept = st.bounds.minX * u.k + u.x >= -PAD
        && cards.every(p => p.x * t.k + t.x < PAD || p.x * u.k + u.x >= PAD);
      return need && kept && clean(u) ? u : null;
    };
    if (clean(st.t)) return;
    for (let i = 0; i <= 4; i++) {
      const k = kHigh - (kHigh - read) * i / 4;
      if (i) focusView(st, k, undefined, k);
      if (i && clean(st.t)) return;
      const u = nudged(st.t);
      if (u) { st.t = u; return; }
    }
    st.t = was;
  }
  // A line's words cut at the view's left edge (a revision's words in the
  // lanes left of the cards) read as broken, not as more beyond the edge: the
  // view moves right just enough to show them whole, or else left just enough
  // to leave them out, when every card and words it shows whole stay whole;
  // else right, when the card it is centred on (focusOf) stays whole (what it
  // pushes past the right edge reads as more there, More).
  // Sets st.t (not applied); nothing while work is going on.
  function clearWords(st) {
    if (!st.data || !st.bounds) return;
    const {w, h: hh} = box(st), t = st.t, PAD = CUT_PAD;
    const shown = (st.data.nodes || []).filter(n => st.pos.has(n.id));
    if (shown.some(n => ['working', 'waiting'].includes(n.state))) return;
    const words = (st._lbl || []).map(([x0, y0, x1, y1]) => ({x: x0, y: y0, w: x1 - x0, h: y1 - y0}));
    const all = shown.map(n => st.pos.get(n.id)).concat(words);
    // Whether p is across the view's height, and whether it is whole across its width, at view v.
    const level = p => p.y * t.k + t.y < hh && (p.y + p.h) * t.k + t.y > 0;
    const whole = (p, v) => p.x * v.k + v.x >= PAD && (p.x + p.w) * v.k + v.x <= w - PAD;
    const cutLeft = words.filter(p => level(p) && p.x * t.k + t.x < PAD && (p.x + p.w) * t.k + t.x > 0);
    if (!cutLeft.length) return;
    const kept = all.filter(p => level(p) && whole(p, t));
    const right = Math.max(...cutLeft.map(p => LEFT_GAP - (p.x * t.k + t.x)));
    const left = Math.max(...cutLeft.map(p => (p.x + p.w) * t.k + t.x));
    for (const x of [t.x + right, t.x - left]) {
      const u = {...t, x};
      // What stays shown stays whole, LEFT_GAP clear of the left border.
      if (kept.every(p => whole(p, u) && p.x * u.k + u.x >= Math.min(LEFT_GAP, p.x * t.k + t.x))
          && cutLeft.every(p => whole(p, u) || (p.x + p.w) * u.k + u.x <= 0)) { st.t = u; return; }
    }
    const at = (focusOf(st) || {}).at;
    const card = at && all.find(p => Math.abs(p.x + p.w / 2 - at.x) < 1 && Math.abs(p.y + p.h / 2 - at.y) < 1);
    const u = {...t, x: t.x + right};
    if (card && whole(card, u) && cutLeft.every(p => whole(p, u))) st.t = u;
  }
  // The canvas changed size (a window resized, a phone turned, the tab
  // shown): a view nobody has moved is made again for the new size, the same
  // way as before; one a person moved keeps its place within the new limits.
  function resized(st) {
    if (!st.data || !st.bounds || !box(st).real) return;
    placeOverview(st);
    if (compact(st) !== !!st.compact) { st.pos = new Map(); relayout(st); return; }
    if (((st.base || {}).groups || []).length && narrow(st) !== !!st.wasNarrow) { st.pos = new Map(); relayout(st); return; }
    if (isProcess(st.data)) { const was = st.maxcol; if (columns(st) !== was) { relayout(st); return; } }
    if (!st.placed) firstView(st);
    else if (st.auto === 'initial') initialView(st);
    else if (st.auto === 'fit' || st.auto === 'whole') fitView(st, true, st.auto === 'whole');
    else apply(st);
  }
  // Zooms by `factor` around the screen point (px, py), within the limits.
  function zoomAt(st, factor, px, py) {
    const L = limits(st); if (!L) return;
    const k = Math.min(L.kMax, Math.max(L.kMin, st.t.k * factor)), f = k / st.t.k;
    st.t = {k, x: px - (px - st.t.x) * f, y: py - (py - st.t.y) * f};
    st.placed = true; st.auto = ''; apply(st);
  }
  // Zooms by factor around the middle of the view.
  function zoomBy(st, factor) { const {w, h: hh} = box(st); zoomAt(st, factor, w / 2, hh / 2); }
  // Pans just enough to bring node `id` into view, clear of the open
  // details panel (a sheet at the bottom on a phone).
  function ensureVisible(st, id) {
    const p = st.pos.get(id); if (!p) return;
    const {w, h: hh0, r} = box(st), k = st.t.k;
    const open = !st.panel.hidden, sheet = open && window.innerWidth <= 640;
    // The details beside: what of the drawing they cover (the overview column under them), at its
    // right edge, or at its left on a right-to-left page (the panel is at the inline end).
    const pr = open && !sheet ? st.panel.getBoundingClientRect() : null;
    const onLeft = pr && pr.left + pr.width / 2 < r.left + r.width / 2;
    const panelW = pr && !onLeft ? Math.max(0, r.right - pr.left + 10) : 0;
    const panelL = pr && onLeft ? Math.max(0, pr.right - r.left + 10) : 0;
    // On a phone the details are a sheet over the bottom of the screen: the node stays above it.
    const hh = sheet ? Math.max(120, Math.min(hh0, st.panel.getBoundingClientRect().top - r.top)) : hh0;
    const x0 = p.x * k + st.t.x, y0 = p.y * k + st.t.y, x1 = x0 + p.w * k, y1 = y0 + p.h * k;
    let dx = 0, dy = 0;
    if (x0 < panelL + 16) dx = panelL + 16 - x0; else if (x1 > w - panelW - 16) dx = (w - panelW - 16) - x1;
    if (y0 < 16) dy = 16 - y0; else if (y1 > hh - 16) dy = (hh - 16) - y1;
    if (dx || dy) { st.t = {k, x: st.t.x + dx, y: st.t.y + dy}; st.auto = ''; apply(st); }
  }

  // ------------------------------------------------------------ interaction
  // Wires the canvas's pointer, wheel, focus and keyboard handling: drag to pan, pinch and wheel to
  // zoom, a click or Enter opens a card's details (a folded workflow's card shows every step),
  // arrow keys move between cards, + / - zoom, 0 fits, Escape closes the stage list, the details
  // or full screen.
  function interact(st) {
    const svg = st.svg, ptrs = new Map();
    let drag = null, pinch = null, moved = false, downOn = null;
    svg.addEventListener('pointerdown', ev => {
      if (ev.button !== undefined && ev.button !== 0 && ev.pointerType === 'mouse') return;
      // What the press began on: the click is for it, whatever has captured the pointer since.
      downOn = ev.target.closest ? ev.target.closest('.g-node, .g-gfold') : null;
      if (ptrs.size && ev.pointerType === 'mouse') { ptrs.clear(); pinch = null; }
      ptrs.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
      // Captured from the press, so a drag that leaves the canvas still ends
      // here; the click is resolved from `downOn`.
      try { svg.setPointerCapture(ev.pointerId); } catch (e) { /* not capturable */ }
      moved = false;
      if (ptrs.size === 1) drag = {x: ev.clientX, y: ev.clientY, t: {...st.t}};
      if (ptrs.size === 2) {
        const [p, q] = [...ptrs.values()];
        pinch = {d: Math.hypot(p.x - q.x, p.y - q.y), t: {...st.t}, mx: (p.x + q.x) / 2, my: (p.y + q.y) / 2};
        drag = null;
      }
    });
    svg.addEventListener('pointermove', ev => {
      if (!ptrs.has(ev.pointerId)) return;
      // A mouse with no button held is not dragging, whatever was missed before.
      if (ev.pointerType === 'mouse' && ev.buttons === 0) { end(ev); return; }
      ptrs.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
      if (pinch && ptrs.size >= 2) {
        const [p, q] = [...ptrs.values()], r = box(st).r;
        const d = Math.hypot(p.x - q.x, p.y - q.y);
        const L = limits(st); if (!L) return;
        const k = Math.min(L.kMax, Math.max(L.kMin, pinch.t.k * d / pinch.d)), f = k / pinch.t.k;
        const mx = pinch.mx - r.left, my = pinch.my - r.top;
        st.t = {k, x: mx - (mx - pinch.t.x) * f, y: my - (my - pinch.t.y) * f};
        moved = true; st.placed = true; st.auto = ''; apply(st); return;
      }
      if (!drag) return;
      const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true; svg.classList.add('g-dragging');
      st.t = {k: drag.t.k, x: drag.t.x + dx, y: drag.t.y + dy}; st.placed = true; st.auto = ''; apply(st);
    });
    // Ends a pointer's drag or pinch.
    const end = ev => { ptrs.delete(ev.pointerId); if (ptrs.size < 2) pinch = null; if (!ptrs.size) { drag = null; svg.classList.remove('g-dragging'); } };
    svg.addEventListener('pointerup', end); svg.addEventListener('pointercancel', end);
    svg.addEventListener('lostpointercapture', end);
    svg.addEventListener('click', ev => {
      if (moved) { moved = false; return; }
      const node = (ev.target.closest && ev.target.closest('.g-node')) || (downOn && downOn.matches('.g-node') ? downOn : null);
      if (!node && downOn) { downOn.dispatchEvent(new MouseEvent('click', {bubbles: false})); return; }
      if (node && node.dataset.kind === 'group') { toggleGroups(st, true, node.dataset.node, ev.detail === 0); return; }
      if (node && node.dataset.node) openPanel(st, node.dataset.node, true);
    });
    svg.addEventListener('wheel', ev => {
      ev.preventDefault();
      const r = box(st).r;
      zoomAt(st, Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0016)), ev.clientX - r.left, ev.clientY - r.top);
    }, {passive: false});
    svg.addEventListener('focusin', ev => {
      const node = ev.target.closest && ev.target.closest('.g-node');
      if (node) ensureVisible(st, node.dataset.node);
    });
    st.host.addEventListener('keydown', ev => {
      if (ev.target.closest('input, textarea, select')) return;
      const inPanel = st.panel.contains(ev.target);
      if (ev.key === 'Escape') {
        if (!st.ov.olist.hidden) { ev.preventDefault(); openList(st, false); st.ov.where.focus({preventScroll: true}); }
        else if (!st.panel.hidden) { ev.preventDefault(); closePanel(st, true); }
        else if (st.host.classList.contains('g-full')) { ev.preventDefault(); setFull(st, false); }
        return;
      }
      if (inPanel) return;
      if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); zoomBy(st, 1.25); return; }
      if (ev.key === '-' || ev.key === '_') { ev.preventDefault(); zoomBy(st, 1 / 1.25); return; }
      if (ev.key === '0') { ev.preventDefault(); fitView(st, true); return; }
      const node = ev.target.closest && ev.target.closest('.g-node');
      if (!node) {
        if (ev.key.startsWith('Arrow') && ev.target === st.svg) { ev.preventDefault(); const f = st.svg.querySelector('.g-node'); if (f) f.focus(); }
        return;
      }
      if ((ev.key === 'Enter' || ev.key === ' ') && node.dataset.kind === 'group') { ev.preventDefault(); toggleGroups(st, true, node.dataset.node, true); return; }
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); openPanel(st, node.dataset.node, true); return; }
      const dir = {ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1]}[ev.key];
      if (!dir) return;
      ev.preventDefault();
      const next = nearest(st, node.dataset.node, dir);
      if (next) { const e = document.getElementById(domId(st, next)); if (e) { e.focus({preventScroll: true}); ensureVisible(st, next); } }
    });
  }
  // The node nearest `id` in the direction (dx, dy), for the arrow keys;
  // "" when there is none.
  function nearest(st, id, [dx, dy]) {
    const p = st.pos.get(id); if (!p) return '';
    const cx = p.x + p.w / 2, cy = p.y + p.h / 2;
    let best = '', score = Infinity;
    for (const el of st.layers.nodes.querySelectorAll('.g-node')) {
      const o = el.dataset.node; if (o === id) continue;
      const q = st.pos.get(o); if (!q) continue;
      const ox = q.x + q.w / 2 - cx, oy = q.y + q.h / 2 - cy;
      const along = ox * dx + oy * dy, across = Math.abs(ox * dy) + Math.abs(oy * dx);
      if (along <= 4) continue;
      const sc = along + across * 2.2;
      if (sc < score) { score = sc; best = o; }
    }
    return best;
  }
  // Full screen on or off. Entering, the graph fitted to the window as Fit does (a large one at a
  // readable size); leaving, the view as it was. Focus goes to the full-screen button; the live
  // region says the change.
  function setFull(st, on) {
    const pre = st._preFull;
    if (on && !st.host.classList.contains('g-full')) st._preFull = {t: {...st.t}, auto: st.auto, placed: st.placed};
    st.host.classList.toggle('g-full', on);
    document.body.classList.toggle('g-full-open', on && document.querySelectorAll('.g-host.g-full').length > 0);
    if (st.fullBtn) {
      st.fullBtn.setAttribute('aria-pressed', String(on));
      st.fullBtn.textContent = on ? T('Exit full screen') : T('Full screen');
      st.fullBtn.title = on ? T('Back to the normal size (Escape)') : T('Show the graph over the whole window');
      st.fullBtn.setAttribute('aria-label', st.fullBtn.title);
      st.fullBtn.focus({preventScroll: true});
    }
    st.live.textContent = on ? T('Full screen. Escape returns.') : T('Normal size.');
    if (on) fitView(st, true);
    else if (pre) { st._preFull = null; st.t = pre.t; st.auto = pre.auto; st.placed = pre.placed; resized(st); }
    else resized(st);
  }
  // Lays the graph out again (folded entries, columns) and redraws it, keeping
  // positions stable where it can.
  function relayout(st) {
    st.compact = compact(st);
    st.data = grouped(st, st.base || st.data);
    if (measureWidths(st)) st.pos = new Map();
    useWidths(st);
    st.lay = layout(st.data, st.compact ? 1 : columns(st), {tight: st.compact || tightOf(st)});
    st.pos = stabilise(st, st.lay);
    render(st); drawStatus(st); fillKey(st);
    refit(st);                 // the bounds and limits of the graph as it now is
  }
  // The graph changed shape (an entry opened or folded, the side panel shown or hidden):
  // a view nobody moved is made again the same way (Fit, or the first view)
  // for the new bounds; one a person moved stays where it is, within them.
  function refit(st) {
    if (!st.data || !st.bounds) return;
    if (st.auto === 'fit' || st.auto === 'whole') fitView(st, true, st.auto === 'whole');
    else if (st.auto === 'initial' && box(st).real) initialView(st);
    else apply(st);
  }

  // ---------------------------------------------------------------- details
  // A run's step state as its details say it now.
  const NOW_WORD = {working: T('Running'), planned: T('Not started yet'), completed: T('Finished'), waiting: T('Waiting'),
    not_reached: T('Not reached'), failed: T('Failed'), stopped: T('Stopped'), paused: T('Paused')};
  // A usage window's name as the limit it is ("5-hour window" -> "5-hour limit", "Weekly window" ->
  // "weekly limit").
  const limitWords = w => { const t = String(w || 'usage').replace(/\bwindow\b/i, 'limit'); return /^[A-Z][a-z]/.test(t) ? t[0].toLowerCase() + t.slice(1) : t; };
  // A dim reason or note after a fact's value ("· you asked on Tuesday").
  const quiet = (text, part) => { const e = h('span', 'g-why', text); if (part) e.dataset.part = part; return e; };
  // Where a step's expected time (harness.host.step_time.expected) comes from, in words.
  const timeBasis = u => u.basis === 'your runs' ? plural(u.runs, T('From your {n} earlier run of it', {n: u.runs}), T('From your {n} earlier runs of it', {n: u.runs}))
    : u.basis !== 'Haskap\'s estimate' ? T('From Haskap’s own tests of it')
    : !u.runs ? T('Haskap’s own estimate of this step')
    : plural(u.runs, T('Haskap’s estimate of this step, corrected by how long your last {n} step really took', {n: u.runs}), T('Haskap’s estimate of this step, corrected by how long your last {n} steps really took', {n: u.runs}));
  // The facts of a run's step, from its "details" (harness/ui/step_details.py), in the order the
  // details panel shows them: Now (its state, its time so far or what it took, how long it usually
  // takes when Haskap knows), Runs on (the machine, and "you asked on ..." when a standing request
  // decided it), Agent, Model (the model on the connection paying for it, and Spread's reason when
  // Spread chose it), Spent (money billed, its requests, the plan's usage limit used while it
  // works), Using (the pinned tool and its progress), Takes and Makes ("not made yet" until it is).
  // fact(k, v, part) appends one; runsWho is the agent the card names when the details name none.
  function stepFacts(s, n, runsWho, fact) {
    const now = h('span'); now.append(h('b', 'g-now', NOW_WORD[s.state] || STATE_WORD[s.state] || s.state));
    const running = !!s.start && !s.end;
    if (running && !isNaN(Date.parse(s.start))) {
      const t = h('span', null, durWords((Date.now() - Date.parse(s.start)) / 1000)); t.dataset.sinceWords = s.start;
      // (The time stands where {time} is in the words.)
      const [before, after] = T('{time} so far').split('{time}');
      now.append(' · ', ...[before, t, after].filter(x => x));
    } else if (s.end && s.elapsed_s != null) now.append(' · ' + T('took {time}', {time: durWords(s.elapsed_s)}));
    if (s.usual && s.usual.seconds) {
      const mins = {n: Math.max(1, Math.round(s.usual.seconds / 60))};
      const u = h('span', null, ' · ' + (s.usual.basis === 'Haskap\'s estimate' ? T('expected to take about {n} min', mins)
        : s.usual.seconds < 60 ? T('usually under a minute') : T('usually about {n} min', mins)));
      u.title = timeBasis(s.usual);
      u.dataset.part = 'graph-step-usual'; now.append(u);
    }
    fact(T('Now'), now, 'graph-step-now');
    const on = h('span', null, (s.machine || {}).name || T('This computer'));
    const asked = askedWords(s.asked);
    if (asked) { const r = quiet(' · ' + asked, 'graph-step-asked'); r.title = (s.asked || []).map(a => '“' + a.text + '”').join('; '); on.append(r); }
    fact(T('Runs on'), on, 'graph-step-machine');
    fact(T('Agent'), s.agent || runsWho, 'graph-step-agent');
    if (s.model && s.model.ref) {
      const md = h('span', null, s.connection && s.connection.name ? T('{model} on {name}', {model: s.model.name, name: s.connection.name}) : s.model.name);
      if (s.spread && s.model_why) md.append(quiet(' · ' + s.model_why, 'graph-step-spread'));
      fact(T('Model'), md, 'graph-model').dataset.ref = s.model.ref;
    }
    const plan = s.billing === 'plan';
    let spent;
    if (!s.calls_model) spent = T('Nothing: it calls no model');
    else if (s.requests == null) spent = T('Nothing yet');
    else spent = [plan ? T('{usd} billed', {usd: '$0.00'}) : s.usd != null ? T('{usd} billed', {usd: '$' + Number(s.usd).toFixed(2)}) : '',
      plan ? plural(s.requests, T('{n} request on your plan', {n: s.requests}), T('{n} requests on your plan', {n: s.requests}))
        : plural(s.requests, T('{n} request', {n: s.requests}), T('{n} requests', {n: s.requests})),
      s.limit ? T('plan at {percent}% of its {limit}', {percent: s.limit.percent, limit: limitWords(s.limit.window)}) : ''].filter(Boolean).join(' · ');
    fact(T('Spent'), spent, 'graph-step-spent');
    if (s.using) fact(T('Using'), [s.using.name + (s.using.version ? ' ' + s.using.version : '') + ' ' + T('(pinned)'), s.using.progress, s.using.now].filter(Boolean).join(' · '), 'graph-step-using');
    if ((n.takes || []).length) fact(T('Takes'), n.takes.join('; '), 'graph-takes');
    if ((s.makes || []).length) {
      const mk = h('span');
      s.makes.forEach((d, i) => {
        if (i) mk.append('; ');
        mk.append(d.name);
        if (!d.made) mk.append(quiet(' ' + (d.in_progress && d.count ? (d.expected ? T('(being made: {n} of {total} so far)', {n: d.count, total: d.expected}) : T('(being made: {n} so far)', {n: d.count}))
          : T('(not made yet)'))));
      });
      fact(T('Makes'), mk, 'graph-makes');
    }
  }
  // Opens (or redraws) the details panel for node id: its state, note, facts (a run's step's own,
  //   or its agent; assignment, takes, result, outcome, repeats, rule) and a run's step's buttons.
  //   Closes the panel when the node is gone.
  // Inputs: user is true when a person opened it: the card is brought into view, the close button
  //   focused and the live region says it.
  // Side effects: selects the card.
  function openPanel(st, id, user) {
    const n = st.lay && st.lay.byId.get(id);
    if (!n) { closePanel(st, false); return; }
    const was = st.sel; st.sel = id;
    for (const e of st.layers.nodes.querySelectorAll('.g-sel')) e.classList.remove('g-sel');
    const ne = document.getElementById(domId(st, id)); if (ne) ne.classList.add('g-sel');
    const p = st.panel, scroll = was === id ? p.scrollTop : 0;
    p.textContent = '';
    p.dataset.node = id;
    const close = h('button', 'g-close', '×'); close.type = 'button'; close.setAttribute('aria-label', T('Close details')); close.id = st.pfx + 'graph-details-close';
    close.onclick = () => closePanel(st, true);
    const h3 = h('h3'); const dot = h('span', 'g-dot p-' + n.state + (n.state === 'refused' ? ' st-blocked' : '')); h3.append(dot, document.createTextNode(n.label));
    p.append(close, h3);
    const word = STATE_WORD[n.state] || n.state;
    p.append(h('div', 'g-sub', [word, n.sub,
      // One of a run's step's own cards: whose step its details are.
      n.details && id.includes('/') && n.details.name ? T('part of the {name} step', {name: n.details.name}) : ''].filter(Boolean).join(' · ')));
    if (n.detail && n.detail !== n.assignment) { const tone = ['failed', 'blocked'].includes(n.state) ? 't-err' : ['paused', 'waiting', 'stopped', 'queued', 'interrupted', 'refused'].includes(n.state) ? 't-warn' : '';
      const d = h('div', 'g-note ' + tone, n.detail); d.dataset.part = 'graph-detail-note'; p.append(d); }
    const dl = h('dl');
    // Appends a dt/dd pair (text or a node) unless v is empty; returns the dd, or null.
    const fact = (k, v, part) => { if (v == null || v === '') return null; const dd = h('dd'); if (v instanceof Node) dd.append(v); else dd.textContent = v;
      if (part) dd.dataset.part = part; dl.append(h('dt', null, k), dd); return dd; };
    // Who runs this step: an agent card's own name, when its details name none.
    const runsWho = n.kind === 'agent' ? n.label : '';
    // A run's step (harness/ui/step_details.py): Now, Runs on, Agent, Model, Spent, Using, Takes and
    // Makes first, read again on every poll; the facts below that would repeat one are left out.
    const s = n.details;
    if (s) stepFacts(s, n, runsWho, fact);
    else if (runsWho) fact(T('Agent'), runsWho, 'graph-step-agent');
    if (n.assignment) fact(T('Assignment'), n.assignment, 'graph-assignment');
    // A planned task's decision: its reasons to stop, one a line (harness/ui/plan_graph.py stops).
    if ((n.stops || []).length) { const ul = h('ul', 'g-stops'); for (const k of n.stops) ul.append(h('li', null, k)); fact(T('Stop if'), ul, 'graph-stops'); }
    if (!s && (n.takes || []).length) fact(T('Takes'), n.takes.join('; '), 'graph-takes');
    if (n.result) fact(T('Result'), n.result, 'graph-result');
    // Completion apart from outcome: a step that finished and blocked, or whose result is no pass.
    if (n.state === 'blocked') fact(T('Outcome'), T('Finished; its verdict blocked the candidate'), 'graph-outcome');
    else if (n.state === 'warning') fact(T('Outcome'), T('Finished; its result is not a pass'), 'graph-outcome');
    // A step that repeats on its own: how many times, or until what.
    if (n.repeats) fact(T('Repeats'), n.repeats, 'graph-repeats');
    if (n.condition) {
      const zero = (n.condition.rounds || {})['0'];
      fact(T('Runs'), String(n.condition.rule || '') + (n.condition.required ? ' ' + T('A required stage of this plan.') : '')
        + (zero && zero.reason ? ' ' + T('In this run: {what}', {what: zero.reason}) : ''), 'graph-condition');
    }
    p.append(dl);
    // A run's step: watch what it does in Activity, or ask Haskap about it (the page's own
    // handlers, opts.watchStep and opts.askAbout: the question is put in its chat box, not sent).
    // One that finished, on a run that is not at work, can be gone back to (n.back: the step; opts.goBack).
    if (s && (st.opts.watchStep || st.opts.askAbout) || n.back && st.opts.goBack) {
      const acts = h('div', 'g-step-acts'); acts.dataset.part = 'graph-step-actions';
      const about = s ? {node: s.node, name: s.name, card: id} : {node: n.back, name: n.label, card: id};
      for (const [k, words, fn] of [['watch', T('Watch its output'), s && st.opts.watchStep],
        ['ask', T('Ask Haskap about it'), s && st.opts.askAbout], ['back', T('Go back to here'), n.back && st.opts.goBack && (() => st.opts.goBack(n.back))]]) {
        if (typeof fn !== 'function') continue;
        const b = h('button', 'ghost small', words); b.type = 'button'; b.id = st.pfx + 'graph-step-' + k; b.dataset.part = 'graph-step-' + k;
        b.onclick = () => fn(k === 'ask' ? Object.assign({text: T('Tell me about the {name} step', {name: s.name})}, about) : about);
        acts.append(b);
      }
      p.append(acts);
    }
    p.hidden = false;
    p.scrollTop = scroll;
    if (user) { ensureVisible(st, id); close.focus({preventScroll: true}); st.live.textContent = n.label + ': ' + word; }
  }
  // Hides the details panel; closed by the person (`user`), focus goes back
  // to the node.
  function closePanel(st, user) {
    const id = st.sel;
    st.panel.hidden = true; st.sel = '';
    for (const e of st.layers.nodes.querySelectorAll('.g-sel')) e.classList.remove('g-sel');
    if (user && id) { const e = document.getElementById(domId(st, id)); if (e) e.focus({preventScroll: true}); }
  }
  // Every second while the graph is visible: the details panel's running times, counted on.
  function ticks(st) {
    if (!st.host.isConnected) { if (++st.offTicks > 10) stopTimers(st); return; }
    st.offTicks = 0;
    if (!visible(st)) return;
    for (const e of st.panel.querySelectorAll('[data-since-words]')) e.textContent = durWords((Date.now() - Date.parse(e.dataset.sinceWords)) / 1000);
  }

  // ------------------------------------------------------------------ export
  // Export graph → PNG, 300 DPI: the complete graph (whatever is in view), drawn by the browser from the same SVG at print
  // size, so a card's smallest text (11 units) prints at 8.8 pt: 0.8 pt per
  // unit, 3.33 pixels per unit at 300 DPI. The PNG carries a pHYs chunk of
  // 11811 pixels per metre (300 DPI). Made here and downloaded: the file is
  // sent nowhere (only the page's own fonts are read, to embed them). A graph
  // too big for the browser's canvas is drawn smaller, and the result says at
  // what text size.
  const DPI = 300, PPM = 11811, PT_PER_UNIT = 0.8, MAXSIDE = 16384, MAXAREA = 120e6, XMARGIN = 24;
  const fontCss = new Map();
  // The page's @font-face rules with their fonts inlined as data: URLs, for
  // the export (read once, then cached); only family's when one is named.
  async function embeddedFonts(family) {
    const want = String(family || '').toLowerCase();
    if (fontCss.has(want)) return fontCss.get(want);
    const out = [];
    for (const sheet of document.styleSheets) {
      let rules = []; try { rules = sheet.cssRules || []; } catch (e) { continue; }
      for (const r of rules) {
        if (!(r instanceof CSSFontFaceRule)) continue;
        if (want && r.style.getPropertyValue('font-family').replace(/["']/g, '').trim().toLowerCase() !== want) continue;
        let css = r.cssText;
        for (const m of [...css.matchAll(/url\(["']?([^"')]+)["']?\)/g)]) {
          if (m[1].startsWith('data:')) continue;
          try {
            const buf = new Uint8Array(await (await fetch(m[1], {cache: 'force-cache'})).arrayBuffer());
            let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
            css = css.split(m[0]).join('url("data:font/woff2;base64,' + btoa(bin) + '")');
          } catch (e) { /* the system font stands in */ }
        }
        out.push(css);
      }
    }
    fontCss.set(want, out.join('\n'));
    return fontCss.get(want);
  }
  // The export is always in the light theme, whatever the page's: a figure
  // for a document or a printer, dark ink on a light ground. The page's own
  // light values are read from an element that carries them
  // (`.light-theme-vars` beside `:root` in index.html), so the colours
  // are the light theme's exactly; without it, the page's current values.
  function lightValues(names) {
    const probe = document.createElement('div'); probe.className = 'light-theme-vars'; probe.hidden = true;
    document.body.append(probe);
    const light = getComputedStyle(probe), page = getComputedStyle(document.documentElement);
    const out = {};
    for (const v of names) out[v] = light.getPropertyValue(v).trim() || page.getPropertyValue(v).trim();
    probe.remove();
    return out;
  }
  // The stylesheet an export carries: the graph's layout, execution and
  // process sheets, the fonts and the light theme's colour values; with
  // o.page, the page's own colours (its theme, light or dark) and only the
  // font its words are drawn in (a picture for the voice call's slides).
  async function exportCss(st, o) {
    o = o || {};
    // The layout's sheet, the execution sheet (states) and the process sheet
    // (moves, conditions, groups): the export keeps every marking the page
    // shows on a card.
    const own = ((document.getElementById('graph-style') || {}).textContent || '') + '\n'
      + ((document.getElementById('graph-exec-style') || {}).textContent || '') + '\n'
      + ((document.getElementById('graph-proc-style') || {}).textContent || '');
    const cs = getComputedStyle(st.host);
    const vars = new Set([...own.matchAll(/var\((--[\w-]+)\)/g)].map(m => m[1]).concat(['--faint', '--pend', '--st-running', '--st-failed', '--st-warning', '--accent', '--bg']));
    const page = getComputedStyle(document.documentElement);
    const vals = o.page ? Object.fromEntries([...vars].map(v => [v, page.getPropertyValue(v).trim()])) : lightValues([...vars]);
    const decl = [...vars].map(v => v + ':' + (vals[v] || 'initial')).join(';');
    const family = fontFamily || cs.fontFamily;
    const fonts = await embeddedFonts(o.page ? family.split(',')[0].replace(/["']/g, '').trim() || '-' : '');
    return fonts + '\nsvg{' + decl + ';color-scheme:' + (o.page && o.dark ? 'dark' : 'light') + ';font-family:' + family + '}\n' + own
      + '\n*{animation:none!important;transition:none!important}.g-focus,.g-ring{display:none}'
      + '.g-node.s-working .g-halo{opacity:.3}.g-node,.g-node.s-not_reached,.g-node.s-skipped{opacity:1}';
  }
  // The CRC-32 table (polynomial 0xEDB88320) and checksum, for the pHYs chunk written into the PNG.
  const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
  function crc32(bytes) { let c = 0xffffffff; for (const b of bytes) c = CRC[(c ^ b) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; }
  // The PNG with its pixel density: a pHYs chunk right after IHDR (any other dropped).
  function withPhys(png, ppm) {
    const dv = new DataView(png.buffer, png.byteOffset, png.byteLength), parts = [png.subarray(0, 8)];
    let at = 8;
    while (at < png.length) {
      const len = dv.getUint32(at), type = String.fromCharCode(...png.subarray(at + 4, at + 8)), end = at + 12 + len;
      if (type !== 'pHYs') parts.push(png.subarray(at, end));
      if (type === 'IHDR') {
        const c = new Uint8Array(21), cv = new DataView(c.buffer);
        cv.setUint32(0, 9); c.set([0x70, 0x48, 0x59, 0x73], 4); cv.setUint32(8, ppm); cv.setUint32(12, ppm); c[16] = 1;
        cv.setUint32(17, crc32(c.subarray(4, 17)));
        parts.push(c);
      }
      at = end;
    }
    const out = new Uint8Array(parts.reduce((t, p) => t + p.length, 0));
    let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
    return out;
  }
  // The export's own key, under the graph: each state the file draws (as
  // its card shows it) with its glyph and word, each kind of line in it and
  // its marks (keyOf: the page's key draws the same). Extends `b` to hold it.
  function exportKey(ex, b) {
    const k = keyOf(ex.layers), states = k.states, edges = k.lines, marks = k.marks;
    if (!states.length && !edges.length && !marks.length) return null;
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = '400 11px ' + (fontFamily || 'sans-serif');
    const g = s('g', {class: 'g-xkey'}, ex.vp), x0 = b.minX, inset = 40, room = Math.max(b.maxX - b.minX, 560);
    let x = x0 + inset, y = b.maxY + 34, right = b.maxX;
    s('text', {class: 'g-xkt', x: x0, y: y + 4}, g).textContent = T('Key');
    // Places a key entry w wide on the current line (wrapping to the next) and returns its x.
    const place = w => { if (x + w > x0 + room && x > x0 + inset) { x = x0 + inset; y += 22; }
      const at = x; x += w + 18; right = Math.max(right, at + w); return at; };
    for (const key of states) {
      const word = STATE_WORD[key], at = place(18 + measureCtx.measureText(word).width);
      const gg = s('g', {class: 'g-node s-' + key, transform: `translate(${at + 7},${y})`}, g); gg.dataset.k = key;
      const gl = s('g', {class: 'g-glyph'}, gg); s('circle', {r: 6}, gl); if (GLYPH[key]) s('path', {d: GLYPH[key]}, gl);
      s('text', {class: 'g-xkw', x: at + 18, y: y + 4}, g).textContent = word;
    }
    for (const [, word, cls] of edges) {
      const at = place(32 + measureCtx.measureText(word).width);
      s('path', {d: `M${at} ${y} H${at + 26}`, class: cls}, g);
      s('text', {class: 'g-xkw', x: at + 32, y: y + 4}, g).textContent = word;
    }
    for (const [key, word] of marks) {
      const at = place(32 + measureCtx.measureText(word).width);
      if (key === 'cond') { const gg = s('g', {class: 'g-node g-cond s-planned'}, g); s('rect', {class: 'g-card', x: at, y: y - 6, width: 24, height: 12, rx: 3}, gg); }
      else { s('rect', {class: 'g-loop', x: at, y: y - 6, width: 24, height: 12, rx: 5}, g);
        s('path', {class: 'g-repeat-glyph', d: GLYPH.repeating, transform: `translate(${at + 12},${y})`}, g); }
      s('text', {class: 'g-xkw', x: at + 32, y: y + 4}, g).textContent = word;
    }
    b.maxY = y + 12; b.maxX = Math.max(b.maxX, right);
    return {states, words: states.map(x => STATE_WORD[x]), edges: edges.map(e => e[0]), marks: marks.map(m => m[0])};
  }
  // Draws the complete graph for an export into a new SVG element: every word whole (a card whose words the screen shortens is
  // drawn as wide as they need, measured by drawing it once with nothing
  // shortened; the connectors' and groups' words are not shortened either);
  // with withKey, the file's own key under it (the page's is outside the
  // drawing). Its viewBox is its bounds with a margin. maxcol: the columns a section holds (the
  // view's, by default).
  // Returns: {svg, ex (the drawing's state), b (its bounds), key, uw, uh, x0, y0}.
  function exportDrawing(st, withKey, maxcol) {
    const ex = {data: st.data, pfx: 'x-' + st.pfx, sel: '', opts: {}, pos: new Map()};
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('xmlns', SVG);
    ex.svg = svg; ex.vp = canvasLayers(ex, svg);
    try {
      wide = new Map(); small = isProcess(st.data); tight = false;
      const scratch = {data: st.data, pfx: 'w-' + st.pfx, opts: {}, sel: '', _ext: [], layers: {nodes: s('g', {})}};
      for (let pass = 0; pass < 2; pass++) {
        for (const n of st.data.nodes) {
          const [w, hh] = sizeOf(n);
          fitNeed = 0; fitFull = true;
          try { drawNode(scratch, n, {x: 0, y: 0, w, h: hh}); } catch (e) { /* drawn at its usual size */ } finally { fitFull = false; }
          if (fitNeed > 0.5) wide.set(n.id, Math.ceil(w + fitNeed + 4));
        }
      }
      ex.lay = layout(st.data, maxcol || st.maxcol || MAXCOL);
      small = isProcess(st.data);
      ex.pos = new Map([...ex.lay.pos].map(([k, v]) => [k, {...v}]));
      fitFull = true;
      render(ex);
    } finally { fitFull = false; wide = null; }
    const b = Object.assign({}, ex.bounds), key = withKey ? exportKey(ex, b) : null;
    const uw = b.maxX - b.minX + 2 * XMARGIN, uh = b.maxY - b.minY + 2 * XMARGIN;
    const x0 = b.minX - XMARGIN, y0 = b.minY - XMARGIN;
    svg.setAttribute('viewBox', `${x0} ${y0} ${uw} ${uh}`);
    return {svg, ex, b, key, uw, uh, x0, y0};
  }
  // The whole graph as an SVG picture for the voice call's slides (page/voice_call.js): drawn as
  // the export draws it (every word whole, no key), in the page's own colours
  // (its theme, o.dark saying which) and font, on no ground (the slide's), a unit a pixel; with
  // o.box ([w, h]), its sections as long as lets it show largest in a box of that shape. Its
  // nodes' and open groups' boxes are measured as drawn, so ink can be laid out on them.
  // Returns: {svg (its text), width, height, boxes: {node or group id: [x, y, w, h]}}, or null
  //   when nothing is drawn yet.
  async function exportSvg(st, o) {
    o = o || {};
    if (!st.data || !st.bounds) return null;
    let maxcol = 0;
    if (Array.isArray(o.box) && isProcess(st.data)) {
      let bestK = -1;
      for (let m = 1; m <= 10; m++) {
        const lay = layout(st.data, m);
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (const p of lay.pos.values()) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x + p.w); y1 = Math.max(y1, p.y + p.h); }
        const k = Math.min(o.box[0] / (x1 - x0 + 90), o.box[1] / (y1 - y0 + 110));
        if (k > bestK + 0.005) { bestK = k; maxcol = m; }
      }
    }
    const {svg, ex, uw, uh} = exportDrawing(st, false, maxcol);
    const W = Math.ceil(uw), H = Math.ceil(uh);
    svg.setAttribute('width', W); svg.setAttribute('height', H);
    const style = document.createElementNS(SVG, 'style'); style.textContent = await exportCss(st, {page: true, dark: !!o.dark});
    svg.insertBefore(style, svg.firstChild);
    // Measured where it is drawn at its own size, out of sight.
    const hold = h('div'); hold.setAttribute('aria-hidden', 'true');
    hold.style.cssText = 'position:fixed;left:-100000px;top:0;width:' + W + 'px;height:' + H + 'px;overflow:hidden;visibility:hidden;pointer-events:none';
    hold.append(svg); document.body.append(hold);
    const boxes = {};
    try {
      const at = svg.getBoundingClientRect();
      const put = (id, e) => { const r = e.getBoundingClientRect(); if (id && r.width && r.height) boxes[id] = [r.left - at.left, r.top - at.top, r.width, r.height].map(v => Math.round(v * 10) / 10); };
      for (const e of ex.layers.nodes.querySelectorAll('.g-node[data-node]')) put(e.dataset.node, e);
      for (const e of svg.querySelectorAll('.g-group[data-group]')) { const r = e.querySelector('.g-gbox'); if (r) put(e.dataset.group, r); }
    } finally { hold.remove(); }
    return {svg: new XMLSerializer().serializeToString(svg), width: W, height: H, boxes};
  }
  // Draws the whole graph as a 300 DPI PNG (see above) and downloads it unless
  // `o.download` is false. Resolves to {blob, width, height, ...the drawing's
  // facts}, or null when there is nothing to export, an export is under way,
  // or drawing failed (said under the graph).
  async function exportPng(st, o) {
    o = o || {};
    if (!st.data || !st.bounds || st.exportBusy) return null;
    st.exportBusy = true; controls(st);
    try {
      // The file carries its own key (the page's is outside the drawing), within its bounds.
      const {svg, ex, b, key, uw, uh, x0, y0} = exportDrawing(st, true);
      const full = PT_PER_UNIT / 72 * DPI;
      const shrink = Math.min(1, MAXSIDE / (uw * full), MAXSIDE / (uh * full), Math.sqrt(MAXAREA / (uw * uh * full * full)));
      const ppu = full * shrink, W = Math.round(uw * ppu), H = Math.round(uh * ppu);
      svg.setAttribute('width', W); svg.setAttribute('height', H);
      const style = document.createElementNS(SVG, 'style'); style.textContent = await exportCss(st);
      svg.insertBefore(style, svg.firstChild);
      const bg = lightValues(['--bg'])['--bg'] || '#fff';
      ex.vp.insertBefore(s('rect', {x: x0, y: y0, width: uw, height: uh, fill: bg}), ex.vp.firstChild);
      const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(svg)], {type: 'image/svg+xml'}));
      let png;
      try {
        const img = new Image(); img.src = url; await img.decode();
        const canvas = document.createElement('canvas'); canvas.width = W; canvas.height = H;
        const ctx = canvas.getContext('2d'); ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
        ctx.drawImage(img, 0, 0, W, H);
        const blob = await new Promise((res, rej) => canvas.toBlob(x => x ? res(x) : rej(new Error('too large')), 'image/png'));
        png = withPhys(new Uint8Array(await blob.arrayBuffer()), PPM);
        canvas.width = canvas.height = 0;
      } finally { URL.revokeObjectURL(url); }
      const file = new Blob([png], {type: 'image/png'});
      const meta = {width: W, height: H, dpi: DPI, ppm: PPM, widthIn: +(W / DPI).toFixed(2), heightIn: +(H / DPI).toFixed(2),
        pxPerUnit: ppu, origin: [x0, y0], minTextPt: +(11 * PT_PER_UNIT * shrink).toFixed(2), bytes: png.length,
        nodes: ex.layers.nodes.querySelectorAll('.g-node').length,
        // Every node's words as drawn (its whole label, model and state), for checking.
        texts: Object.fromEntries([...ex.layers.nodes.querySelectorAll('.g-node')].map(e => [e.dataset.node,
          [...e.querySelectorAll('text')].map(t => t.textContent)])),
        edgeLabels: [...ex.layers.labels.querySelectorAll('text')].map(t => t.textContent),
        // Each node's state as drawn.
        states: Object.fromEntries([...ex.layers.nodes.querySelectorAll('.g-node')].map(e => [e.dataset.node, e.dataset.state])),
        // The key drawn under the graph: its states (each a glyph and a word) and connectors.
        key: key || {states: [], edges: []},
        // The drawing's own geometry (graph units): its cards are as wide as their words.
        bounds: {...b}, pos: Object.fromEntries([...ex.pos].map(([k, v]) => [k, [Math.round(v.x), Math.round(v.y)]])),
        size: Object.fromEntries([...ex.pos].map(([k, v]) => [k, [v.w, v.h]])),
        name: 'haskap-graph-' + String(st.key).replace(/[^A-Za-z0-9_.-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) + '-300dpi.png'};
      if (o.download !== false) {
        const a = document.createElement('a'); a.href = URL.createObjectURL(file); a.download = meta.name;
        a.hidden = true; document.body.append(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      }
      st.host.dataset.exported = JSON.stringify(meta);
      const size = {w: W.toLocaleString(viewerLocale()), h: H.toLocaleString(viewerLocale()), win: meta.widthIn, hin: meta.heightIn, pt: meta.minTextPt};
      const said = shrink < 1 ? T('Exported {w} × {h} px: {win} × {hin} in at 300 DPI, text at {pt} pt (the largest the browser can draw).', size)
        : T('Exported {w} × {h} px: {win} × {hin} in at 300 DPI.', size);
      if (!st.exportNote) { st.exportNote = h('div', 'g-exported'); st.exportNote.dataset.part = 'graph-exported'; st.legend.after(st.exportNote); }
      st.exportNote.textContent = said; st.live.textContent = said;
      return Object.assign({blob: file}, meta);
    } catch (e) {
      const said = T('The graph could not be exported here.');
      if (!st.exportNote) { st.exportNote = h('div', 'g-exported'); st.legend.after(st.exportNote); }
      st.exportNote.textContent = said; st.live.textContent = said;
      return null;
    } finally { st.exportBusy = false; controls(st); }
  }

  // What is drawn (view, selection, limits, positions), for tests, Troubleshooting and the voice
  // call (its bounds: drawn).
  function stateOf(st) {
    const L = limits(st);
    return {t: {...st.t}, sel: st.sel, version: st.version,
      limits: L ? {kMin: L.kMin, kMax: L.kMax, kFit: L.kFit, kFill: L.kFill, margin: MARGIN} : null, bounds: st.bounds ? {...st.bounds} : null,
      view: (() => { const r = box(st); return [r.w, r.h]; })(), fit: st.host.dataset.fit || '', read: readK(st),
      pos: Object.fromEntries([...st.pos].map(([k, v]) => [k, [Math.round(v.x), Math.round(v.y)]])),
      size: Object.fromEntries([...st.pos].map(([k, v]) => [k, [v.w, v.h]]))};
  }
  // The public API (see the file header): mountGraph and unmount; exportSvg and state, by graph
  // key; askedWords; timeBasis; glyphs and words, the shared tables.
  window.HaskapGraph = {mountGraph, unmount, askedWords, timeBasis,
    exportSvg: (id, o) => { const st = graphs.get(id); return st ? exportSvg(st, o) : Promise.resolve(null); },
    // What is drawn, by graph key (see stateOf).
    state: id => { const st = graphs.get(id); return st ? stateOf(st) : null; },
    // Each state's glyph and word, for the page's other status marks (page/status.js).
    glyphs: GLYPH, words: STATE_WORD};
})();
