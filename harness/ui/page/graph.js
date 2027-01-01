// harness/ui/page/graph.js
// Purpose: Renders a catalog entry's graph, a Haskap plan's or saved workflow's graph and a host
//   run's live Workflow graph as interactive SVG (layout, pan and zoom, details panel, what can be done on a
//   line, PNG export).
// Used by: the page, as one of its parts (harness.ui.server.page_script); window.HaskapGraph's mountGraph
//   and unmount: page/catalog.js (an entry's graph, GET /api/catalog/<id>/graph), page/plan.js,
//   page/new_planner.js and page/myagents.js (a workflow's graph, harness/ui/plan_graph.py),
//   page/entry_run.js and page/conversation_run.js (a host run's live Workflow graph,
//   GET /api/entry-runs/<id>/graph, with its step buttons), page/voice_call.js (exportSvg: a
//   plan's graph as a picture on the call's slides); page/plan.js (askedWords, timeBasis);
//   page/status.js (HaskapGraph.glyphs).
//
// Every graph is drawn the same way (drawFlow), from its "flow": what runs one after another, at the same time, inside a
// step that leads it, and again and again. harness/entries/entry_graph.py makes an entry's (its own steps between
// what it uses and what it makes, with Haskap's checks), harness/ui/plan_graph.py a workflow's (a card each step;
// an entry's own steps for its card to be opened to in place); harness/ui/host_runs.py adds a live run's states, what Haskap did ("did") and what can be done
// ("can"), harness/ui/step_details.py a step's details. Pan, zoom, fit, keyboard and touch. Nothing here changes a
// workflow or reaches a provider: what a line's menu offers is done by the page's own functions (mountGraph's options).
//
// Kept in its own file (served as one of the page's parts, harness/ui/server.py page_script).
(function () {
  'use strict';
  const SVG = 'http://www.w3.org/2000/svg';
  const STATE_WORD = {planned: T('Planned'), queued: T('Queued'), working: T('Working'), waiting: T('Waiting'),
    paused: T('Paused'), completed: T('Completed'), failed: T('Failed'), stopped: T('Stopped'),
    skipped: T('Skipped'), not_reached: T('Not reached'), not_seen: T('Not seen'), superseded: T('Replaced'), blocked: T('Blocked'),
    interrupted: T('Interrupted'), retrying: T('Retrying'), repeating: T('Repeating'), running: T('Running'),
    warning: T('Warning'), refused: T('Refused'), not_applicable: T('Not applicable')};
  // One glyph per state, so a state is never told by colour alone (the
  // Activity rows, dots and status words draw the same ones: page/status.js).
  // Working: a play mark; a retry or repetition: a circular arrow;
  // interrupted: a break; skipped: passed over; not reached: a dash; not seen: an eye struck through.
  const GLYPH = {
    completed: 'M-3.2 0.2 L-1 2.5 L3.4 -2.3', failed: 'M-2.6 -2.6 L2.6 2.6 M2.6 -2.6 L-2.6 2.6',
    paused: 'M-1.6 -2.8 L-1.6 2.8 M1.6 -2.8 L1.6 2.8', stopped: 'M-2.4 -2.4 H2.4 V2.4 H-2.4 Z',
    waiting: 'M0 -3 V0 L2.2 1.6', queued: 'M-2.6 0 H-1.6 M-0.5 0 H0.5 M1.6 0 H2.6',
    skipped: 'M-2.9 -2.4 L-0.5 0 L-2.9 2.4 M0.3 -2.4 L2.7 0 L0.3 2.4', not_reached: 'M-2.8 0 H2.8',
    not_seen: 'M-3.2 0 Q0 -3.4 3.2 0 Q0 3.4 -3.2 0 Z M-2.4 2.8 L2.4 -2.8',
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
  // a canvas).
  function fit(text, px, weight, max) {
    text = String(text || '');
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = (weight || 400) + ' ' + px + 'px ' + (fontFamily || 'sans-serif');
    if (measureCtx.measureText(text).width <= max) return text;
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
  // The graph's own colours. What a step is part of (one after another, at the same time, an agent that leads others,
  // steps that repeat) and how a step is going are the theme's own graph colours (page/appearance_studio.js GRAPH_COLORS);
  // the rest is mixed from its others. A box and the lines to and from it take the same one: --k, by the class t-*.
  // Said on the host, and again in a picture of the graph (exportCss).
  const TINTS = `--pend:color-mix(in srgb,var(--dim) 26%,var(--bg));--skip:var(--dim);--line-soft:color-mix(in srgb,var(--line) 50%,var(--bg));
  --together:var(--g-split,var(--accent));--inside:var(--g-team,var(--accent));--round:var(--g-loop,var(--accent));
  --plain:var(--g-step,var(--dim));--rail:color-mix(in srgb,var(--plain) 72%,var(--bg));--k:var(--plain)`;
  // Adds the graph's stylesheet to the page head once (#graph-style).
  function styles() {
    if (document.getElementById('graph-style')) return;
    const st = document.createElement('style'); st.id = 'graph-style';
    st.textContent = `
/* Every colour derives from the active workspace palette: CSS references keep an already-mounted graph live
   during custom colour edits; they never capture the page's initial light/dark tokens. A state has the colour
   it has everywhere in the app (index.html's --st-*, readable on every built-in
   theme: tests/ui_refresh/check_appearance.js), beside its mark or word. */
.g-host{position:relative;display:flex;flex-direction:column;gap:8px;margin-top:6px;
  ${TINTS};
  --gw:max(100%,min(1240px,calc(100vw - 344px)));width:var(--gw);margin-inline-start:calc((100% - var(--gw)) / 2)}
@media (max-width:860px){.g-host{width:100%;margin-inline-start:0}}
.g-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;justify-content:space-between}
.g-status{display:flex;align-items:center;gap:8px;font-size:13.5px;color:var(--ink);min-width:0;flex-wrap:wrap}
.g-status .g-chip{font-weight:600}
.g-tools{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.g-tools button{min-height:32px;padding:0 10px;font-size:13.5px}
.g-tools button.g-icon{width:34px;padding:0;font-size:17px;line-height:1}
/* On a narrow host (g-slim: a side panel, a phone) the toolbar is one row: its mark for each button's words,
   and the counts said to a screen reader (the cards show them). */
.g-slim .g-bar{flex-wrap:nowrap;gap:6px} .g-slim .g-tools{gap:4px;flex-wrap:nowrap}
.g-slim .g-tools button{width:32px;padding:0;display:inline-flex;align-items:center;justify-content:center}
.g-slim .g-tools button[hidden]{display:none}
.g-slim .g-tools .g-long{display:none} .g-host.g-slim .g-tools .g-short{display:block}
.g-slim .g-status .g-sub{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.g-tools .g-short{display:none;width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.g-chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:var(--r-pill);padding:2px 10px;font-size:12.5px;background:var(--raised)}
.g-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));background:var(--pend);display:inline-block;flex:none}
.g-dot.p-running,.g-dot.p-working{background:var(--st-running)} .g-dot.p-completed{background:var(--st-completed)}
.g-dot.p-record{background:var(--dim)} .g-dot.p-failed{background:var(--st-failed)} .g-dot.p-paused,.g-dot.p-waiting,.g-dot.p-ended,.g-dot.p-stopped{background:var(--st-warning)}
.g-canvas{position:relative;display:flex;height:clamp(150px,var(--flow-h,420px),calc(100vh - 110px));border:1px solid var(--line);border-radius:var(--r-card);background:var(--bg);overflow:hidden;overflow:clip;
  background-image:radial-gradient(var(--line-soft) 1px,transparent 1px);background-size:22px 22px}
.g-canvas svg{width:100%;height:100%;display:block;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none}
/* A drawing's places are its own (drawFlow mirrors them on a right-to-left page), so the browser mirrors nothing in
   it again; each label still reads its own way. The toolbar, the map's column and the details follow the page. */
.g-canvas svg,.g-mini svg{direction:ltr}
.g-canvas svg text{unicode-bidi:plaintext}
.g-canvas svg.g-dragging{cursor:grabbing}
.g-canvas svg:focus{outline:none}
.g-still .g-canvas svg{touch-action:pan-y;cursor:default}
.g-node{cursor:pointer;outline:none}
.t-together{--k:var(--together);--rail:var(--together)} .t-inside{--k:var(--inside);--rail:var(--inside)} .t-again{--k:var(--round);--rail:var(--round)}
.g-node .g-card{fill:color-mix(in srgb,var(--k) 5%,var(--raised));stroke:color-mix(in srgb,var(--k) 42%,var(--raised));stroke-width:1.3}
.g-node:is(.t-together,.t-inside,.t-again) .g-card{fill:color-mix(in srgb,var(--k) 13%,var(--raised));stroke:color-mix(in srgb,var(--k) 78%,var(--raised));stroke-width:1.5}
.g-node .g-title{font-size:13px;font-weight:600;fill:var(--ink)}
.g-node .g-line{font-size:11.5px;font-weight:500;fill:var(--dim)}
.g-node .g-line.g-now{fill:var(--ink);font-weight:600}
.g-node .g-glyph circle{fill:var(--pend)} .g-node .g-glyph path{fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.g-node:is(.s-warning,.s-refused) .g-glyph path{stroke:var(--on-accent)}
.g-node .g-focus{fill:none;stroke:var(--accent);stroke-width:2.4;opacity:0}
.g-node:focus-visible .g-focus,.g-node.g-sel .g-focus{opacity:1}
/* The graph's own focus ring (.g-focus) stands for the page's outline. */
.g-node:focus-visible,.g-open:focus-visible,.g-plus:focus-visible{outline:none!important}
.g-node.k-io .g-card{fill:var(--bg);stroke:var(--line)} .g-node.k-io .g-title{fill:var(--dim)}
/* What a step works, and how far along it should be by its expected time; with none known, only that it works. */
.g-prog{fill:color-mix(in srgb,var(--faint) 32%,transparent)} .g-prog.on{fill:var(--st-running)}
.g-prog.g-any{animation:g-work 1.8s ease-in-out infinite alternate}
@keyframes g-work{from{transform:translateX(0)}to{transform:translateX(var(--far))}}
/* The control on a card that has steps of its own: they are shown in its place, and put away again. */
.g-open{cursor:pointer;outline:none} .g-open rect{fill:transparent} .g-open path{fill:none;stroke:var(--dim);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.g-open:is(:hover,:focus-visible) rect{fill:color-mix(in srgb,var(--ink) 9%,transparent)} .g-open:is(:hover,:focus-visible) path{stroke:var(--ink)}
.g-open:focus-visible rect{stroke:var(--accent);stroke-width:2}
.g-panel{flex:0 0 auto;padding:12px 0 0;border-top:1px solid var(--line);font-size:13px}
.g-panel[hidden]{display:none}
.g-host .g-panel h3{margin:0;padding:0;padding-inline-end:34px;border:0;font-size:14.5px;display:flex;align-items:center;gap:8px}
.g-panel .g-close{position:absolute;margin-top:-7px;inset-inline-end:10px;width:32px;min-height:32px;padding:0;font-size:18px;line-height:1}
.g-panel dl{display:grid;gap:1px;margin:12px 0 0}
.g-panel dt{color:var(--dim);font-size:12.5px} .g-panel dd{margin:0 0 8px;min-width:0;overflow-wrap:anywhere}
.g-panel .g-sub{color:var(--dim);font-size:12.5px;margin-top:3px}
.g-panel .g-note{margin-top:10px;padding:8px 10px;border-radius:var(--r-box);background:var(--panel);border-inline-start:3px solid var(--pend);font-size:13px;white-space:pre-line}
.g-panel .g-stops{margin:0;padding-inline-start:18px}
.g-panel .g-stops li{margin:2px 0}
.g-panel .g-note.t-err{border-inline-start-color:var(--st-failed)} .g-panel .g-note.t-warn{border-inline-start-color:var(--st-warning)}
.g-panel .g-why{color:var(--dim);font-size:12.5px}
.g-panel .g-step-acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.g-panel .g-step-acts button{min-height:32px;font-size:13px}
.g-panel .g-own{list-style:none;margin:0;padding:0;display:grid;gap:4px} .g-panel .g-own li{display:grid;grid-template-columns:16px 1fr;gap:6px;align-items:start}
.g-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media (max-width:640px){
  .g-tools button{min-height:36px}
}
.g-empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--dim);font-size:14px;pointer-events:none;padding:20px;text-align:center}
.g-more{position:absolute;z-index:2;display:inline-flex;align-items:center;gap:4px;min-height:30px;padding:0 10px;font-size:12.5px;font-weight:600;
  border:1px solid var(--line);border-radius:var(--r-pill);background:var(--raised);color:var(--ink);box-shadow:0 1px 6px color-mix(in srgb,var(--ink) 12%,transparent);cursor:pointer}
.g-more[hidden]{display:none}
.g-more[data-dir=right]{right:calc(8px + var(--g-side,0px));top:50%;transform:translateY(-50%)} .g-more[data-dir=left]{left:8px;top:50%;transform:translateY(-50%)}
.g-more[data-dir=down]{bottom:8px;left:calc((100% - var(--g-side,0px)) / 2);transform:translateX(-50%)}
.g-more{direction:ltr}
/* Right to left, the map's column is on the left: the drawing's right edge is the canvas's. */
[dir=rtl] .g-more[data-dir=right]{right:8px} [dir=rtl] .g-more[data-dir=left]{left:calc(8px + var(--g-side,0px))}
[dir=rtl] .g-more[data-dir=down]{left:calc(var(--g-side,0px) + (100% - var(--g-side,0px)) / 2)}
.g-empty[hidden]{display:none}
/* Beside the drawing (g-stack: under it), never over it: the whole of it small, how its steps connect and go in words, what
   Haskap did, and its steps or one's details. */
.g-canvas.g-sided:not(.g-stack){--g-side:var(--side-w)}
.g-canvas.g-stack{flex-direction:column} .g-canvas.g-stack>svg{flex:1 1 auto;min-height:0}
.g-canvas.g-stack .g-side{flex:0 0 auto;max-height:52%;border-inline-start:0;border-top:1px solid var(--line)}
.g-steps{list-style:none;margin:0;padding:10px 0 0;border-top:1px solid var(--line);display:grid;grid-template-columns:minmax(0,1fr);gap:1px} .g-steps[hidden]{display:none}
.g-steps button{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:1px 0;width:100%;min-height:0;padding:6px 8px;border:0;border-radius:min(8px,var(--r-cap));background:none;box-shadow:none;color:var(--ink);text-align:start;font-size:13px;font-weight:600;line-height:1.3;cursor:pointer}
.g-steps button:hover{background:var(--accent-soft)} .g-steps button>span{min-width:0;overflow-wrap:anywhere}
.g-steps small{color:var(--dim);font-size:12px;font-weight:400;white-space:nowrap} .g-steps .g-name{grid-column:2/-1} .g-steps .g-name.g-alone{grid-column:2} .g-steps .g-by{white-space:normal} .g-steps .g-under{grid-column:2/-1;display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:0 8px} .g-steps button>small{grid-column:3;margin-inline-start:8px}
.g-steps li button{padding-inline-start:calc(8px + 12px*var(--deep,0))} .g-steps .g-dot{margin-top:4px;margin-inline-end:8px}
.g-side{flex:0 0 var(--side-w,264px);position:relative;box-sizing:border-box;display:flex;flex-direction:column;gap:12px;padding:14px;min-height:0;overflow:hidden auto;
  border-inline-start:1px solid var(--line);background:var(--bg)}
.g-side[hidden]{display:none}
.g-canvas .g-mini svg{display:block;width:auto;height:auto;margin:0 auto;overflow:hidden;cursor:pointer;touch-action:none}
.g-mini .m-line{fill:none;stroke:color-mix(in srgb,var(--ink) 34%,var(--bg));stroke-width:1;vector-effect:non-scaling-stroke}
.g-mini .m-line:is(.t-together,.t-inside,.t-again){stroke:var(--k);stroke-width:1.5}
.g-whole{align-self:flex-start;min-height:24px;padding:0;font-size:12.5px;border:0;background:none;color:var(--accent);font-weight:600;cursor:pointer} .g-whole[hidden]{display:none}
.g-words{list-style:none;margin:0;padding:0;display:grid;gap:10px;font-size:12.5px;line-height:1.35} .g-words[hidden]{display:none}
.g-words li{display:grid;grid-template-columns:22px 1fr;gap:9px;align-items:start;line-height:1.4;overflow-wrap:anywhere} .g-words small{display:block;color:var(--dim);font-size:12px}
.g-words i{width:12px;height:12px;margin:3px 5px 0;box-sizing:border-box;border-radius:min(4px,var(--r-cap))} .g-words img{width:15px;height:15px;object-fit:contain;margin:1px 3px 0}
.g-words i.w-pic{width:22px;height:18px;margin:0;display:grid;place-items:center;border-radius:min(5px,var(--r-cap));background:color-mix(in srgb,var(--k) 13%,var(--raised));border:1.5px solid color-mix(in srgb,var(--k) 78%,var(--raised))} .g-words i.k-some{border-style:dashed}
.g-words i svg{display:block;width:12px;height:12px;fill:none;stroke:var(--k);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.g-words .w-hid{border:2px dashed var(--faint)} .g-words .w-planned{background:var(--raised);border:1px solid color-mix(in srgb,var(--ink) 38%,var(--bg))}
.g-words .w-completed{background:var(--st-completed)} .g-words .w-working{background:var(--st-running)} .g-words .w-failed{background:var(--st-failed)} .g-words :is(.w-waiting,.w-paused){background:var(--st-warning)}
.g-did:not([hidden]){border-top:1px solid var(--line);padding-top:12px}
.g-mini .m-card{fill:var(--raised);stroke:color-mix(in srgb,var(--ink) 38%,var(--bg));stroke-width:1.1;vector-effect:non-scaling-stroke} .g-mini .m-card:is(.t-together,.t-inside,.t-again){fill:color-mix(in srgb,var(--k) 30%,var(--raised));stroke:var(--k)}
.g-mini .m-frame{fill:none;stroke:color-mix(in srgb,var(--k) 45%,var(--bg));stroke-width:1;vector-effect:non-scaling-stroke} .g-mini .m-card.s-completed{fill:var(--st-completed)} .g-mini .m-card.s-working{fill:var(--st-running)}
.g-mini .m-card:is(.s-failed,.s-blocked){fill:var(--st-failed)}
.g-mini .m-card:is(.s-paused,.s-waiting,.s-stopped,.s-warning){fill:var(--st-warning)}
.g-mini .m-card:is(.s-not_reached,.s-not_seen,.s-skipped){fill:var(--line)}
.g-mini .m-view{fill:none;stroke:var(--accent);stroke-width:1.6;vector-effect:non-scaling-stroke}
.g-tools button[disabled]{opacity:.45;cursor:default}
.g-exported{font-size:12.5px;color:var(--dim)}
/* A host that fills its container (a dialog: opts.fill) or the window (Full
   screen): toolbar and canvas one under the other, the canvas taking
   the room left; the page never scrolls behind it. */
.g-host.g-fill{width:100%;margin:0;flex:1 1 auto;min-height:0}
body.g-full-open{overflow:hidden}
.g-host.g-full{position:fixed;inset:0;z-index:80;width:auto;margin:0;background:var(--bg);padding:14px 18px 12px;gap:10px}
.g-host.g-fill .g-canvas,.g-host.g-full .g-canvas{flex:1 1 var(--flow-h,320px);height:auto;min-height:150px}
.g-host.g-full .g-canvas{flex-basis:auto}
.g-bar{row-gap:8px}
.g-tools button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent)}
.g-tools button:not(:hover):not(:focus-visible):not([aria-pressed=true]){border-color:transparent;background:none;box-shadow:none;color:var(--dim)}
.g-chip.g-preview-chip{border-color:var(--accent);color:var(--ink);background:var(--accent-soft)}
@media (prefers-reduced-motion:reduce){.g-prog.g-any{animation:none}}
@media (forced-colors:active){
  .g-host{--pend:GrayText;--skip:CanvasText;--round:Highlight;--line-soft:Canvas;--together:CanvasText;--inside:CanvasText;--plain:CanvasText;--rail:CanvasText;
    --st-running:Highlight;--st-retrying:Highlight;--st-warning:CanvasText;--st-waiting:CanvasText;
    --st-paused:CanvasText;--st-interrupted:CanvasText;--st-failed:CanvasText;--st-blocked:CanvasText;
    --st-completed:CanvasText;--st-planned:CanvasText;--st-not-reached:CanvasText;--st-skipped:CanvasText;--st-on:Canvas;--on-accent:HighlightText}
  .g-canvas{background-image:none}
  .g-node:is(.s-warning,.s-refused) .g-glyph path{stroke:Canvas}
}
@media (max-width:640px){.g-host.g-full{padding:10px 10px 8px}}`;
    document.head.appendChild(st);
  }

  // How a step's state shows on its card: its mark and edge in the state's own colour, beside its word. Its own
  // sheet, beside the layout's, so the two are edited apart.
  function execStyles() {
    if (document.getElementById('graph-exec-style')) return;
    const st = document.createElement('style'); st.id = 'graph-exec-style';
    st.textContent = `
.g-dot.p-blocked{background:var(--st-blocked)} .g-dot.p-interrupted{background:var(--st-interrupted)} .g-dot.p-not_reached,.g-dot.p-not_seen,.g-dot.p-skipped{background:var(--st-not-reached)}
.g-dot.p-refused.st-blocked{--st-c:var(--st-warning)}
/* Status: each state in its own colour (index.html's --st-*), never the
   brand's, and always with its glyph or word. */
.g-node .g-glyph path{stroke:var(--st-on)}
.g-node.s-completed .g-glyph circle{fill:var(--st-completed)}
.g-node.s-waiting .g-glyph circle{fill:var(--st-waiting)}
.g-node:is(.s-paused,.s-stopped) .g-glyph circle{fill:var(--st-paused)}
.g-node.s-failed .g-glyph circle{fill:var(--st-failed)} .g-node.s-blocked .g-glyph circle{fill:var(--st-blocked)}
.g-node:is(.s-refused,.s-warning) .g-glyph circle{fill:var(--st-warning)}
.g-node.s-interrupted .g-glyph circle{fill:var(--st-interrupted)}
.g-node:is(.s-retrying,.s-repeating) .g-glyph circle{fill:var(--st-retrying)}
.g-node.s-planned .g-glyph :is(circle,path){fill:none;stroke:var(--st-planned)}
.g-node.s-not_reached .g-glyph :is(circle,path){fill:none;stroke:var(--st-not-reached)}
.g-node:is(.s-skipped,.s-not_applicable) .g-glyph :is(circle,path){fill:none;stroke:var(--st-skipped)}
/* What needs a look (--c), and what works. */
.g-flow .s-waiting{--c:var(--st-waiting)} .g-flow .s-failed{--c:var(--st-failed)} .g-flow .s-blocked{--c:var(--st-blocked)}
.g-flow :is(.s-refused,.s-warning){--c:var(--st-warning)} .g-flow .s-interrupted{--c:var(--st-interrupted)}
.g-node:is(.s-waiting,.s-failed,.s-blocked,.s-refused,.s-interrupted) .g-card{stroke:var(--c);stroke-width:2}
.g-node.s-paused .g-card{stroke:var(--st-paused)}
.g-node:is(.s-working,.s-running,.s-retrying) .g-card{stroke:var(--st-running);stroke-width:2}
/* What Haskap has no way to see, and what never ran: quiet. */
.g-node.s-not_seen .g-card{fill:var(--bg);stroke-dasharray:4 4}
.g-node:is(.s-not_reached,.s-skipped,.s-not_applicable) .g-card{fill:var(--bg)}
.g-node:is(.s-not_seen,.s-not_reached,.s-skipped,.s-not_applicable) .g-title{fill:var(--dim);font-weight:500}
.g-tag rect{fill:var(--c,var(--ink))} .g-tag text{fill:var(--st-on);font-size:11px;font-weight:650}
.g-node:not(:is(.s-waiting,.s-failed,.s-blocked,.s-refused,.s-warning,.s-interrupted)) .g-tag text{fill:var(--bg)}
.g-node .g-tag.g-quiet rect{fill:none;stroke:var(--line);stroke-width:1.2} .g-node .g-tag.g-quiet text{fill:var(--dim)}
.g-node .g-tag.g-rounds rect{fill:none;stroke:var(--round);stroke-width:1.3} .g-node .g-tag.g-rounds text{fill:var(--ink)}
/* Two attempts at a step, once one's work went on: that one stands out, the other is quiet. */
.g-node.g-won .g-card{stroke:var(--accent);stroke-width:2.2} .g-node.g-won .g-tag.g-quiet rect{fill:var(--accent);stroke:none} .g-node.g-won .g-tag.g-quiet text{fill:var(--on-accent)}
.g-node.g-kept .g-title{fill:var(--dim)} .g-node.g-kept .g-glyph{opacity:.55}
.g-xlink{fill:none;stroke:var(--k);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.g-xkey .g-xkw{font-size:11px;fill:var(--ink)} .g-xkey .g-xkt{font-size:11px;font-weight:700;fill:var(--dim)}`;
    document.head.appendChild(st);
  }

  // What stands between the cards: the lines, in the colour of the steps they join (--k), the line back of a loop, what Haskap did
  // on them, and the small plus where a line can be acted on; and round them, only a step's own steps once it is opened.
  // What belongs together has a box all the same (g-together, g-inside, g-loop, g-some), which is not drawn: it says where
  // that is (returnLine, the tests). Its own sheet.
  function procStyles() {
    if (document.getElementById('graph-proc-style')) return;
    const st = document.createElement('style'); st.id = 'graph-proc-style';
    st.textContent = `
.g-together,.g-inside,.g-loop,.g-some{fill:none;stroke:none}
.g-fline,.g-again-line{fill:none;stroke:var(--rail);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
:is(.g-fline,.g-again-line):is(.t-together,.t-inside,.t-again){stroke-width:2} .g-fline.f-some{stroke-dasharray:2 6}
.g-ah,.g-again-head{fill:var(--rail);stroke:var(--rail);stroke-width:1;stroke-linejoin:round}
.g-own-steps{fill:none;stroke:color-mix(in srgb,var(--k) 42%,var(--raised));stroke-width:1.4} .g-own-steps:is(.t-together,.t-inside,.t-again){stroke:color-mix(in srgb,var(--k) 78%,var(--raised))} .g-own-steps.s-working{stroke:var(--st-running);stroke-width:2}
.g-own-line{stroke:color-mix(in srgb,var(--k) 26%,var(--bg));stroke-width:1.2}
.g-own-steps:is(.s-waiting,.s-failed,.s-blocked,.s-refused,.s-interrupted){stroke:var(--c);stroke-width:2}
.g-inside.g-won{stroke:var(--accent);stroke-width:2.2} .g-inside.g-kept{stroke:var(--line)}
.g-node:is(.s-working,.s-running,.s-retrying) .g-card{fill:color-mix(in srgb,var(--st-running) 13%,var(--raised))}
.g-node:is(.s-waiting,.s-failed,.s-blocked,.s-refused,.s-interrupted) .g-card{fill:color-mix(in srgb,var(--c) 12%,var(--raised))}
.g-node.g-head .g-card{fill:transparent;stroke:none!important}
.g-pname{font-size:12px;font-weight:600;fill:var(--ink)}
:is(.g-loop-label,.g-again-text){font-size:12px;font-weight:600;fill:var(--ink)}
.g-back{fill:none;stroke:var(--accent);stroke-width:2;stroke-dasharray:6 5}
.g-said rect{fill:var(--panel);stroke:var(--berry);stroke-width:1.5} .g-said text{font-size:11.5px;font-weight:600;fill:var(--ink)}
.g-said.d-now rect{stroke-dasharray:3 3}
.g-way{cursor:pointer} .g-hit{fill:none;stroke:transparent;stroke-width:22;pointer-events:stroke}
.g-plus{opacity:0;outline:none} .g-way:is(:hover,:focus-within,.g-on) .g-plus{opacity:1}
.g-plus circle{fill:var(--accent-fill,var(--accent));stroke:var(--bg);stroke-width:2} .g-plus path{fill:none;stroke:var(--on-accent);stroke-width:2;stroke-linecap:round}
.g-plus:focus-visible circle{stroke:var(--accent);stroke-width:3}
.g-menu{position:absolute;z-index:6;width:max-content;max-width:min(280px,100%);background:var(--raised);border:1px solid var(--line);border-radius:min(10px,var(--r-cap));box-shadow:var(--shadow-lg);padding:5px;font-size:13px}
.g-menu [role=menuitem]{display:block;width:100%;min-height:32px;padding:6px 11px;border:0;border-radius:min(6px,var(--r-cap));background:none;box-shadow:none;color:var(--ink);font-size:13px;font-weight:500;text-align:start}
.g-menu [role=menuitem]:is(:hover,:focus-visible){background:var(--accent-soft)}
.g-menu form{display:grid;gap:8px;padding:7px;width:250px;max-width:100%;margin:0} .g-menu label{font-weight:600} .g-menu textarea{width:100%;box-sizing:border-box;min-height:64px;font-size:13px;resize:vertical}
.g-menu p{margin:0;padding:6px 11px;color:var(--dim)} .g-menu form p{padding:0} .g-menu form button{justify-self:end;min-height:32px}
@media (forced-colors:active){.g-own-steps{stroke:CanvasText}.g-tag rect,.g-said rect{fill:CanvasText}.g-node .g-tag text,.g-said text{fill:Canvas}
  .g-node .g-tag:is(.g-quiet,.g-rounds) rect{fill:Canvas}.g-node .g-tag:is(.g-quiet,.g-rounds) text{fill:CanvasText}}`;
    document.head.appendChild(st);
  }

  // --------------------------------------------------------------- the drawing
  // A graph's "flow" (harness/ui/plan_graph.py, harness/entries/entry_graph.py) from left to right, as text runs (from
  // the right on a right-to-left page), in rows that fit its canvas. Work at the same time stands as lanes over each other,
  // what a step leads beside it, steps that repeat with a line back from the last to the first, and a step's own steps in a
  // frame, once its card was opened in place; how steps connect is the colour of the lines between them. A team inside a team
  // is one card on a pile until it is opened. In a very narrow place it all runs from top to bottom instead.
  // What the colours say is said in words beside the drawing (drawWords), not on it.
  //
  // A block is a measured piece: {w, h, i and o (where the line goes in and out: how far down its side, or across
  // it in a narrow place), a and z (how far inside it the line in ends, at its first card, and the line out begins),
  // draw(x, y)}. F is the drawing under way: {st, by (node id -> node), narrow, rtl, still
  // (a picture: nothing of the moment on it), over (a word was wider than its card), last (such a word is broken
  // instead), W (the whole drawing's width: X mirrors places in it)}.
  const CARDS = [172, 160, 148, 136], TRUNK = 214, NARROW_CARDS = [214, 200, 186, 172, 160, 148, 136, 124, 112, 102, 95];
  const ROW = 60, GAP = 42, DOWN = 34, PAD = 14, LANE = 12, MARGINS = 16;
  // Narrower than NARROW the toolbar is one row of marks; narrower than COLUMN the drawing runs down the page. PICTURE:
  // the room of a drawing that is no part of the page (an export).
  const NARROW = 540, COLUMN = 330, PICTURE = 1130;
  // The states of work going on, or stopped for someone.
  const BUSY = ['working', 'waiting', 'failed', 'paused'];
  const AHEAD = ['planned', 'queued', 'not_reached', 'not_seen', 'skipped', 'not_applicable'];
  // The states no mark says: the card's edge and bar, or nothing at all, do.
  const UNMARKED = ['planned', 'queued', 'working', 'running', 'not_seen'];
  // The room a drawing has across its canvas (its bounds leave MARGINS on each side).
  const flowRoom = st => box(st).w - 2 * MARGINS;
  // Draws st.data into its layers. Sets st.pos (each card's box, by its node's id), st.regions (each region: {kind,
  // x, y, w, h, title, small}), st.ways (each line that can be acted on, by its id), st.bounds, st.room and st.down.
  function drawFlow(st) {
    const F = {st, by: st.byId, still: !!st.still, over: false, last: false,
      rtl: getComputedStyle(st.host || document.documentElement).direction === 'rtl'};
    const room = st.room = F.still ? PICTURE : flowRoom(st);
    F.did = (st.data.did || []).filter(d => !F.still || d.kind !== 'now');
    st.pos = new Map(); st.regions = []; st.ways = new Map();
    // The whole with cards W wide (inner: what stands inside a region may run in rows too); null when a word does
    // not fit its card.
    const at = (W, inner, last) => {
      F.over = false; F.last = !!last;
      const b = seqBlock(F, flowItems(F, st.data.flow), {W, lim: room, inner, outer: true, depth: 0});
      return F.over ? null : b;
    };
    let b = null;
    F.narrow = !F.still && room + 2 * MARGINS < COLUMN;
    // (The widest cards, or slimmer ones where the whole takes a row less.)
    for (const inner of F.narrow ? [] : [false, true]) if (!b) for (const W of CARDS) {
      const x = at(W, inner); if (x && x.w <= room + 0.5 && (!b || x.h < b.h - ROW)) b = x;
    }
    // (Too deep for that here, a team in a team in a route: slimmer cards, then down the page too.)
    for (const W of F.narrow ? [] : [124, 112, 102]) if (!b) { const x = at(W, true); if (x && x.w <= room + 0.5) b = x; }
    if (!b) { F.narrow = true;
      for (const W of NARROW_CARDS) { const x = at(W); if (x && x.w <= room) { b = x; break; } }
      b = b || at(NARROW_CARDS.find(W => at(W, false, true).w <= room) || 95, false, true); }
    F.W = b.w;
    F.after = []; b.draw(0, 0); F.after.forEach(f => f());
    st.down = F.narrow;
    st.bounds = {minX: -MARGINS, minY: -MARGINS, maxX: b.w + MARGINS, maxY: b.h + MARGINS};
    // (Where a view with nothing at work starts across: the drawing's own start, or the line down.)
    st.trunk = F.narrow ? X(F, b.i) : F.rtl ? b.w : 0;
    if (st.sel) showBack(st, st.sel);
  }

  // ---- measuring
  // How wide `text` is at `px` pixels and weight wt.
  function textW(text, px, wt) {
    if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
    measureCtx.font = wt + ' ' + px + 'px ' + (fontFamily || 'sans-serif');
    return measureCtx.measureText(text).width;
  }
  // The pieces a text may be broken between: its words, and each character of a script written without spaces.
  const PIECES = /\s*(?:[\u2e80-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef][\u3001\u3002\uff0c\uff09\uff1a]*|[^\s\u2e80-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]+)/g;
  // Returns: `text` over the lines it needs, each at most w wide, none cut. A word wider than w: F.over, or
  //   (F.last) broken.
  function linesOf(F, text, px, wt, w) {
    const out = []; let line = '';
    for (const piece of String(text || '').match(PIECES) || []) {
      if (!line || textW(line + piece, px, wt) <= w) line += line ? piece : piece.trimStart();
      else { out.push(line + (/^\s/.test(piece) ? ' ' : '')); line = piece.trimStart(); }
      while (textW(line, px, wt) > w) {
        if (!F.last) { F.over = true; break; }
        let n = line.length - 1; while (n > 1 && textW(line.slice(0, n), px, wt) > w) n--;
        out.push(line.slice(0, n)); line = line.slice(n);
      }
    }
    if (line) out.push(line);
    return out;
  }
  // Minutes in words, as a step's expected time is said ("20 min", "1 h 10 min"); at least one.
  const minWords = sec => durWords(Math.max(1, Math.round(sec / 60)) * 60);
  // Who does step n, said on its card only when another step of the same name is one of several with it. Returns '' otherwise.
  function twinOf(st, n) {
    if (!n.who || !st.data) return '';
    if (st.twinsOf !== st.data) {
      st.twinsOf = st.data; st.twins = new Set();
      const look = flow => flow.forEach(it => {
        if (it.loop) return look(it.flow);
        if (!it.parts) return;
        const first = it.parts.map(p => { const f = p.flow[0]; return f && st.byId.get(f.card || f.lead); }).filter(Boolean);
        first.forEach(a => { if (first.some(b => b !== a && b.label === a.label && b.who !== a.who)) st.twins.add(a.id); });
        it.parts.forEach(p => look(p.flow));
      });
      look(st.data.flow || []);
    }
    return st.twins.has(n.id) ? n.who : '';
  }
  // What the card of node n says, in as few words as it can: {name, who, machine, twin (who does it, when another card of its name
  //   stands beside it: two agents at one step), now (what it does this moment), time: {text, since}, tag (what needs a person, or went wrong), mark (how one of two attempts at a step did), round, again (how often it repeats), only (when it runs)}.
  function wordsOf(F, n) {
    const word = STATE_WORD[n.state] || n.state, began = !F.still && BUSY.includes(n.state) && n.start && !n.end ? Date.parse(n.start) : NaN;
    const time = !isNaN(began) ? {text: durWords((Date.now() - began) / 1000), since: n.start}
      : n.state === 'completed' ? {text: n.elapsed_s != null ? T('took {time}', {time: n.elapsed_s < 60 ? durWords(n.elapsed_s) : minWords(n.elapsed_s)}) : ''}
      : ['skipped', 'not_reached', 'not_seen', 'stopped', 'paused', 'queued', 'retrying', 'repeating'].includes(n.state) ? {text: word, word: true}
      : {text: n.state === 'planned' && n.seconds ? minWords(n.seconds) : ''};
    return {id: n.id, name: n.label, mark: n.mark || '', who: n.who || '', machine: n.machine || '', twin: twinOf(F.st, n), now: F.still || n.state !== 'working' ? '' : n.now || '', time,
      tag: n.state === 'waiting' ? T('Waiting for you') : ['failed', 'blocked', 'refused', 'interrupted', 'warning'].includes(n.state) ? word : '',
      round: n.round > 1 ? T('Round {n}', {n: n.round}) : '', again: n.repeats || '', only: n.only || ''};
  }
  // How wide the words of `time` (wordsOf) are; a clock has a digit's room to grow in, so its card stands still.
  const timeW = time => textW(time.since ? time.text.replace(/\d+/g, d => '8'.repeat(d.length)) + '8' : time.text, 11.5, 600);
  // The quiet lines under a card's name, each at most w wide: [[{text, since, whole, now}]]: the clock of a step at work,
  // or the word of a state no colour of its own says (t.time.word), after who does it where that tells two cards apart (on all the lines it needs); then what it does this moment (now), on two lines
  // at most, with the rest on hover.
  function quietLines(F, t, w) {
    const px = 11.5, wt = 600, out = t.time.since ? [[t.time]] : t.time.word ? linesOf(F, t.time.text, px, wt, w).map(text => [{text}]) : [];
    if (t.twin) out.unshift(...linesOf({last: true}, t.twin, px, wt, w).map(text => [{text}]));
    // (A card that took two lines keeps them, so it does not jump as the words change.)
    if (t.now) {
      const all = linesOf({last: true}, t.now, px, wt, w), had = F.st.nowLines || (F.st.nowLines = new Map()), key = t.id + ' ' + Math.round(w);
      const n = Math.max(Math.min(2, all.length), had.get(key) || 1); had.set(key, n);
      const two = all.length > 2 ? [all[0], fit(all.slice(1).join(''), px, wt, w)] : all;
      for (let i = 0; i < n; i++) out.push([{text: two[i] || '', now: true, whole: i || all.length < 3 ? '' : t.now}]);
    }
    return out;
  }

  // ---- drawing at places counted from the page's start side
  // A place across the drawing, mirrored on a right-to-left page.
  const X = (F, x) => F.rtl ? F.W - x : x;
  // A rectangle in `layer`. Returns its element.
  const rect = (F, layer, cls, x, y, w, h, rx, more) => s('rect', {class: cls, x: F.rtl ? F.W - x - w : x, y, width: w, height: h, rx, ...more}, F.st.layers[layer]);
  // Words starting at x (or round it: middle) in `into`. Returns the element.
  function words(F, into, cls, x, y, text, middle) {
    const e = s('text', {class: cls, x: X(F, x), y, 'text-anchor': middle ? 'middle' : F.rtl ? 'end' : 'start'}, into);
    e.textContent = text; return e;
  }
  // The path through pts: straight runs with round corners (two points not on one line: turned halfway between them).
  function through(F, pts) {
    let p = pts.map(([x, y]) => [X(F, x), y]);
    if (p.length === 2 && Math.abs(p[0][0] - p[1][0]) > 0.5 && Math.abs(p[0][1] - p[1][1]) > 0.5) {
      const [[ax, ay], [bx, by]] = p, mx = (ax + bx) / 2, my = (ay + by) / 2;
      p = F.narrow ? [[ax, ay], [ax, my], [bx, my], [bx, by]] : [[ax, ay], [mx, ay], [mx, by], [bx, by]];
    }
    return p;
  }
  // The arrowhead every line has, its tip at x, y, pointing the way (dx, dy) goes.
  const headAt = (L, cls, x, y, dx, dy) => s('path', {class: cls, d: 'M0 0 L-7 -3.8 L-7 3.8 Z', transform: `translate(${x},${y}) rotate(${Math.round(Math.atan2(dy, dx) * 180 / Math.PI)})`}, L);
  // A line through pts in the colour of the steps it joins (tone; arrow: with a head at its end; some: only what applies
  // goes this way). Returns its path data.
  function flowLine(F, pts, arrow, tone, some) {
    const p = through(F, pts), L = F.st.layers.edges, cls = tone ? ' t-' + tone : '', n = p.length - 1, [x, y] = p[n], dx = Math.sign(x - p[n - 1][0]), dy = Math.sign(y - p[n - 1][1]);
    if (arrow) { p[n] = [x - dx * 5, y - dy * 5]; }
    const d = rounded(p, 9);
    s('path', {class: 'g-fline' + cls + (some ? ' f-some' : ''), d}, L);
    if (arrow) headAt(L, 'g-ah' + cls, x, y, dx, dy);
    return d;
  }
  // The round mark of `state` at x, y, in g.
  function stateMark(g, state, x, y) {
    const gl = s('g', {class: 'g-glyph', transform: `translate(${x},${y})`}, g);
    s('circle', {r: 7}, gl);
    if (GLYPH[state]) s('path', {d: GLYPH[state]}, gl);
  }

  // ---- cards
  // Node n's card, at most W wide: its state's mark and its name; while it works its clock, what it does and, at its
  // foot, a bar; and only then a mark that needs reading (waiting for you, failed, its round). Who does it and how long it
  // should take are said beside the drawing (drawSteps, openPanel).
  // (In a run under way a card has the room it will take at work, and keeps the most it took, so nothing moves as steps
  // start and end.)
  function cardBlock(F, n, W, o) {
    const st = F.st, t = wordsOf(F, n), io = n.kind === 'io', opens = !F.still && !io && (inside(n) || o.folded || o.closable);
    const live = !io && !F.still && !!(st.data.run || {}).running, had = st.had || (st.had = new Map()), key = n.id + ' ' + W, was = live && had.get(key) || {w: 0, h: 0};
    // (A slim card's words stand a little closer to its edge.)
    const slim = W < 130, inset = slim ? 9 : 12, marked = !io && !UNMARKED.includes(n.state), from = marked ? (slim ? 26 : 31) : inset;
    const name = linesOf(F, t.name, 13, 600, W - (live ? (slim ? 26 : 31) : from) - inset - (opens ? 14 : 0)), said = Math.max(...name.map(l => textW(l, 13, 600)));
    const w = io ? Math.min(W, said + 36) : F.narrow ? W : Math.min(W, Math.max(live ? 136 : 104, o.wide || 0, was.w, said + (live ? 31 : from) + inset + (opens ? 16 : 0), t.time.since || t.time.word ? timeW(t.time) + 2 * inset : 0, t.twin ? textW(t.twin, 11.5, 600) + 2 * inset + 2 : 0,
      ...[t.tag, t.mark, t.round, t.again].filter(Boolean).map(x => textW(x, 11, 650) + 40)));
    const quietly = io ? [] : quietLines(F, t, w - 2 * inset);
    // The marks, side by side while they fit: [{lines, w, h, x, y, cls}].
    const marks = []; let mx = 0, my = 0;
    for (const [text, cls] of [[t.tag, 'g-tag'], [t.mark, 'g-tag g-quiet'], [t.round, 'g-tag g-rounds'], [t.again, 'g-tag g-rounds']]) {
      if (!text) continue;
      const lines = linesOf(F, text, 11, 650, w - 2 * inset - 14), mw = Math.max(...lines.map(l => textW(l, 11, 650))) + 14, mh = 6 + lines.length * 13;
      if (mx && mx + mw > w - 20) { mx = 0; my += 23; }
      marks.push({lines, w: mw, h: mh, x: mx, y: my, cls}); mx += mw + 6; my += mh - 19;
    }
    const works = n.state === 'working' && !io, y1 = 11 + name.length * 16 + (quietly.length ? 3 + quietly.length * 14.5 : 0);
    const h = io ? 14 + name.length * 16 : y1 + (marks.length ? my + 25 : 0) + (works ? 19 : 10);
    const within = v => F.rtl ? w - v : v, start = F.rtl ? 'end' : 'start';
    // (A pile: more cards behind this one, on the side the line leaves it.)
    const pile = o.folded ? 8 : 0, room = live && !F.narrow ? Math.max(was.h, h, 62 + name.length * 16) : h, H = Math.max(room, h + pile), cross = F.narrow ? w / 2 : room / 2;
    if (live) had.set(key, {w: o.wide ? was.w : w, h: room});
    return {w: w + pile, h: H, i: cross, o: cross, top: w / 2, up: (room - h) / 2, foot: (room + h) / 2, card: w, draw(x0, y0) {
      const x = F.rtl ? F.W - x0 - w : x0, y = y0 + (room - h) / 2;
      st.pos.set(n.id, {x, y, w, h});
      const g = cardGroup(F, n, t, x, y, o.part), round = io ? h / 2 : 10;
      if (o.leads) g.classList.add('g-lead');
      if (o.tone && !io) g.classList.add('t-' + o.tone);
      if (o.folded) for (const k of [2, 1]) s('rect', {class: 'g-card g-pile', x: F.rtl ? -k * 4 : k * 4, y: k * 4, width: w, height: h, rx: round}, g);
      s('rect', {class: 'g-card', width: w, height: h, rx: round}, g);
      s('rect', {class: 'g-focus', x: -4, y: -4, width: w + 8, height: h + 8, rx: round + 3}, g);
      if (io) { sayLines(F, g, 'g-title', name.map(text => [{text}]), w / 2, 19.5, 16, 'middle'); return; }
      if (marked) stateMark(g, n.state, within(slim ? 15 : 18), 19);
      sayLines(F, g, 'g-title', name.map(text => [{text}]), within(from), 23.5, 16, start);
      quietly.forEach((l, i) => sayLines(F, g, 'g-line' + (l[0].now ? ' g-now' : ''), [l], within(inset), 24 + name.length * 16 + i * 14.5, 0, start));
      for (const m of marks) {
        const e = s('g', {class: m.cls}, g), at = inset - 1 + m.x, yy = y1 + 6 + m.y;
        s('rect', {x: F.rtl ? w - at - m.w : at, y: yy, width: m.w, height: m.h, rx: Math.min(9.5, m.h / 2)}, e);
        m.lines.forEach((l, i) => { s('text', {x: within(at + 7), y: yy + 13.5 + i * 13, 'text-anchor': start}, e).textContent = l; });
      }
      if (works) bar(F, g, n, inset, h - 11, w - 2 * inset, w);
      if (opens) opener(F, n, x + within(w - 13), y + 18, !!o.closable);
    }};
  }
  // The bar of working node n in g: as far as its time so far of the time it should take, else a part of it that moves.
  function bar(F, g, n, x, y, w, whole) {
    const far = progress(n), on = far == null ? w * 0.35 : w * far;
    s('rect', {class: 'g-prog', x, y, width: w, height: 3, rx: 1.5}, g);
    const e = s('rect', {class: 'g-prog on' + (far == null && !F.still ? ' g-any' : ''), x: F.rtl && far != null ? whole - x - on : x, y, width: on, height: 3, rx: 1.5}, g);
    if (far == null) e.style.setProperty('--far', (w - on) + 'px');
  }
  // How far a working step should be, by its time so far and what it should take: 0 to 0.95; null when either is unknown.
  function progress(n) {
    const began = n.start && !n.end ? Date.parse(n.start) : NaN;
    return isNaN(began) || !n.seconds ? null : Math.min(0.95, Math.max(0.03, (Date.now() - began) / 1000 / n.seconds));
  }
  // The element of node n's card at x, y (its button), with what it says aloud. part: the name of the part it is in.
  function cardGroup(F, n, t, x, y, part) {
    const st = F.st, word = STATE_WORD[n.state] || n.state;
    const g = s('g', {class: `g-node k-${n.kind} s-${n.state}` + (st.sel === n.id ? ' g-sel' : '') + (n.won == null ? '' : n.won ? ' g-won' : ' g-kept'),
      id: domId(st, n.id), tabindex: '0', role: 'button', 'data-node': n.id, 'data-state': n.state, 'data-kind': n.kind,
      'aria-label': [t.name, word, part, t.who, t.machine, t.now, t.time.text === word ? '' : t.time.text, t.mark, t.round, t.again, t.only].filter(Boolean).join(', '),
      'aria-haspopup': 'dialog', transform: `translate(${x},${y})`}, st.layers.nodes);
    if (n.saved_agent) { g.dataset.savedAgent = n.saved_agent.id || ''; if (n.saved_agent.missing) g.dataset.missing = 'true'; }
    return g;
  }
  // The words of `lines` ([[segment]]) in card g, a line every `dy`.
  // (Right to left, each segment keeps its own direction and they follow one another from the right.)
  function sayLines(F, g, cls, lines, at, y0, dy, anchor) {
    const e = s('text', {class: cls, x: at, y: y0, 'text-anchor': anchor}, g);
    const mark = c => { if (F.rtl) s('tspan', {}, e).textContent = c; };
    lines.forEach((l, i) => l.forEach((x, k) => {
      if (F.rtl) s('tspan', k ? {} : {x: at, dy: i ? dy : 0}, e).textContent = k ? '\u2068' : '\u200f\u2068';
      const sp = s('tspan', k || F.rtl ? {} : {x: at, dy: i ? dy : 0}, e); sp.textContent = x.text; mark('\u2069');
      if (x.since) sp.dataset.sinceWords = x.since; if (x.whole) s('title', {}, e).textContent = x.whole; }));
  }
  // The steps of node n's own its card can be opened to ({nodes, flow}), or null.
  const inside = n => n.inside && n.inside.flow.length ? n.inside : null;
  // The control that shows node n's own steps in its place, or (open) puts them away, round the point x, y.
  function opener(F, n, x, y, open) {
    const said = open ? T('Hide the steps of {name}', {name: n.label}) : T('Show the steps of {name}', {name: n.label});
    const g = s('g', {class: 'g-open', id: domId(F.st, n.id) + '-open', tabindex: '0', role: 'button', 'aria-expanded': String(open), 'aria-label': said, 'data-open': n.id, transform: `translate(${x},${y})`}, F.st.layers.nodes);
    s('title', {}, g).textContent = said;
    s('rect', {x: -11, y: -11, width: 22, height: 22, rx: 6}, g);
    s('path', {d: open ? 'M-4 2 L0 -2 L4 2' : 'M-4 -2 L0 2 L4 -2'}, g);
  }

  // ---- the parts of a flow
  // The items of `flow` with their nodes: {card} | {fork, how, parts} | {lead (its node), parts} | {loop, title, why, flow} |
  // {open (a node whose own steps are shown in its place), flow}. deep: inside a team, where a card that leads others is
  // one card (folded) until it is opened.
  function flowItems(F, flow, deep) {
    return flow.flatMap(it => {
      if (it.loop) return [{...it, flow: flowItems(F, it.flow, deep)}];
      const team = it.lead && deep && !F.st.still;
      if (team && !F.st.opened.has(it.lead)) return [{card: F.by.get(it.lead), folded: true}];
      if (it.card) { const n = F.by.get(it.card), own = !F.still && F.st.opened.has(n.id) && inside(n);
        return [own ? {open: n, flow: flowItems(F, ownFlow(n.id, own.flow))} : {card: n}]; }
      const n = F.by.get(it.lead || it.fork), parts = it.parts.map(p => ({...p, flow: flowItems(F, p.flow, deep || !!it.lead)}));
      return it.lead ? [{lead: n, closable: team, how: it.how, parts}] : [{fork: it.fork, how: it.how, parts, joined: it.join}, ...(it.join ? [{card: n, join: true}] : [])];
    });
  }
  // `flow` (an entry's own) with its cards' ids as step id's own nodes have them (allNodes).
  function ownFlow(id, flow) {
    const mine = x => x && id + '/' + x;
    return flow.map(it => ({...it, ...(it.card ? {card: mine(it.card)} : {}), ...(it.lead ? {lead: mine(it.lead)} : {}), ...(it.fork ? {fork: mine(it.fork)} : {}),
      ...(it.flow ? {flow: ownFlow(id, it.flow)} : {}), ...(it.parts ? {parts: it.parts.map(p => ({...p, flow: ownFlow(id, p.flow)}))} : {})}));
  }
  // Graph g's nodes and, for each step that has steps of its own, those ({..., within: the step's id}), each in the
  // state the step says.
  function allNodes(g) {
    return g.nodes.flatMap(n => { const own = inside(n); if (!own) return [n];
      const states = new Map((n.own || []).map(x => ['own:' + x.id, x.state]));
      return [n, ...own.nodes.map(x => ({...x, id: n.id + '/' + x.id, within: n.id, state: states.get(x.id) || 'planned',
        ...Object.fromEntries(['goes_back', 'goes_on'].map(k => [k, (x[k] || []).map(b => ({...b, to: n.id + '/' + b.to}))]))}))]; });
  }
  // The ids of the cards a line into item it leads to, and of those a line out of it leaves.
  // (Work at the same time is left by its own step's id, except where that step's card stands after it.)
  const firstOf = it => it.join ? [] : it.card ? [it.card.id] : it.open ? [it.open.id] : it.lead ? [it.lead.id] : it.loop ? firstOf(it.flow[0]) : [...it.parts.flatMap(p => firstOf(p.flow[0])), it.fork];
  const lastOf = it => it.card ? [it.card.id] : it.open ? [it.open.id] : it.lead ? [it.lead.id] : it.loop ? lastOf(it.flow[it.flow.length - 1]) : it.joined ? [] : [it.fork];

  // ---- what Haskap did, on the line it did it on
  // What a tag says. (The person's own note is on its way or given.)
  const DID = {note: T('Passed a note on'), yours: T('Your note'), plan: T('Changed the plan'), stop: T('Stopped it'), hold: T('Waiting for you'), back: T('Sent back'), now: T('Looking')};
  // (A stop the person asked for ahead of the work: it has not come to it yet.)
  const didWords = (st, d) => d.kind === 'hold' && d.before && (st.byId.get(d.before) || {}).state === 'planned' && st.data.nodes.some(n => n.state === 'working') ? T('Stops here') : DID[d.kind];
  const LOGO = '/assets/haskap-oss.svg';
  // What was done last on the line from the cards `after` to those `before`, or undefined.
  const didOn = (F, after, before) => F.did.filter(d => DID[d.kind] && (d.after ? after.includes(d.after) : before.includes(d.before))).pop();
  const tagW = (F, d) => d ? textW(didWords(F.st, d), 11.5, 600) + 37 : 0;
  // The tag of what was done, d, round the point x, y: Haskap's berry and a few words.
  function drawTag(F, d, x, y) {
    const w = tagW(F, d), g = s('g', {class: 'g-said d-' + d.kind, 'data-did': d.kind}, F.st.layers.nodes), x0 = x - w / 2;
    if (d.text) s('title', {}, g).textContent = d.text;
    s('rect', {x: X(F, x) - w / 2, y: y - 13, width: w, height: 26, rx: 13}, g);
    s('image', {href: LOGO, x: X(F, x0 + 15) - 7.5, y: y - 7.5, width: 15, height: 15}, g);
    words(F, g, '', x0 + 27, y + 4, didWords(F.st, d));
  }
  // The room the line between two neighbours takes along the flow: more where it has a tag. (A line keeps what it
  // had, so the cards after it do not step back and forth as Haskap looks.)
  // (down: they stand one under the other, though the drawing runs across.)
  function gapOf(F, a, b, small, down) {
    const V = F.narrow || down, plain = V ? DOWN - (down ? 4 : 0) : small ? 34 : GAP, d = didOn(F, lastOf(a), firstOf(b));
    if (F.still) return d ? (down ? 58 : tagW(F, d) + 34) : plain;
    const had = F.st.gaps || (F.st.gaps = new Map()), key = V + ' ' + lastOf(a) + '>' + firstOf(b);
    if (d) had.set(key, Math.max(had.get(key) || 0, V ? 58 : tagW(F, d) + 34));
    return had.get(key) || plain;
  }
  // The line from item a to item b through pts, with the tag of what was done on it round the point at, and, where
  // the person can act on it, the small plus that says so once it is pointed at.
  function drawWay(F, a, b, pts, at, tone) {
    // (Into work at the same time the arrows are at its first steps.)
    const after = lastOf(a), before = firstOf(b), d = didOn(F, after, before), path = flowLine(F, pts, !(b.fork || F.narrow && b.loop), tone);
    if (d) drawTag(F, d, ...at);
    if (F.still) return;
    const way = {id: after.join(' ') + '>' + before.join(' '), after, before};
    if (!waysOn(F.st, way).length) return;
    const st = F.st, side = d ? (F.narrow ? [tagW(F, d) / 2 + 2, 0] : [tagW(F, d) / 2, 0]) : [0, 0], x = X(F, at[0] + side[0]), y = at[1] + side[1];
    const names = after.map(id => (st.byId.get(id) || {}).label).filter(Boolean).join(', ');
    const g = s('g', {class: 'g-way', 'data-way': way.id}, st.layers.nodes);
    s('path', {class: 'g-hit', d: path}, g);
    const plus = s('g', {class: 'g-plus', id: domId(st, 'way-' + way.id), tabindex: '0', role: 'button', 'aria-haspopup': 'menu', 'aria-label': names ? T('What you can do after {name}', {name: names}) : T('What you can do here'), transform: `translate(${x},${y})`}, g);
    s('circle', {r: 11}, plus); s('path', {d: 'M-4.5 0 H4.5 M0 -4.5 V4.5'}, plus);
    st.ways.set(way.id, {...way, x, y});
  }

  // ---- blocks
  // The box of `kind` round what belongs together, and what the words beside the drawing say of it (title, small).
  function region(F, kind, cls, x, y, w, h, title, small, more) {
    const {ports, ...on} = more || {}, e = rect(F, 'regions', cls, x, y, w, h, on.rx || 14, on);
    if (title) { s('title', {}, e).textContent = [title, small].filter(Boolean).join('\n');
      F.st.regions.push({kind, x: F.rtl ? F.W - x - w : x, y, w, h, title, small: small || '', ...(more && more.ports)}); }
    return e;
  }
  // One item of a flow as a block.
  function block(F, it, o) {
    if (it.card) return cardBlock(F, it.card, it.card.kind !== 'io' && F.narrow && !o.depth ? Math.max(o.W, Math.min(TRUNK, o.lim)) : o.W, {...o, folded: it.folded});
    return it.fork ? forkBlock(F, it, o) : it.lead ? leadBlock(F, it, o) : it.loop ? loopBlock(F, it, o) : openBlock(F, it, o);
  }
  // Items one after another on one line, `o.lim` wide at most (in rows, where it may be; o.outer: the whole graph), or one
  // under the other inside a step or a part that has no room for them side by side (columnBlock).
  function seqBlock(F, items, o) {
    if (o.stack && !F.narrow) { const c = columnBlock(F, items, o); if (c) return c; }
    const bs = items.map(it => block(F, it, {...o, stack: false})), n = bs.length, gaps = items.slice(1).map((it, i) => gapOf(F, items[i], it, o.depth)).concat(0);
    const V = F.narrow, along = V ? 'h' : 'w', across = V ? 'w' : 'h', m = Math.max(...bs.map(b => b.i)), rest = Math.max(...bs.map(b => b[across] - b.i));
    const len = bs.reduce((a, b, i) => a + b[along] + gaps[i], 0), z = bs[n - 1];
    if (!V && len > o.lim && n > 1 && (o.outer || o.inner)) return !o.outer && columnBlock(F, items, o) || rowsBlock(F, items, items.map(it => block(F, it, {...o, stack: false, lim: o.lim - 2 * SIDE})), gaps, o);
    return {[along]: len, [across]: m + rest, i: m, o: m - z.i + z.o, a: bs[0].a, z: z.z, lift: m - bs[0].i + lifted(bs[0]), ...(n === 1 ? {top: z.top, up: z.up, foot: z.foot, card: z.card} : {}), draw(x, y) {
      let at = V ? y : x;
      bs.forEach((b, i) => {
        if (V) b.draw(x + m - b.i, at); else b.draw(at, y + m - b.i);
        at += b[along]; if (i === n - 1) return;
        const out = m - b.i + b.o, g = gaps[i], a = (bs[i + 1].a || 0) - 2, from = at - (b.z || 0), p = V ? [[x + out, from], [x + m, at + g + a]] : [[from, y + out], [at + g + a, y + m]];
        drawWay(F, items[i], items[i + 1], p, V ? [x + m, at + g / 2 - 2] : [at + g / 2 - 3, y + (out + m) / 2], o.tone);
        at += g;
      });
    }};
  }
  // How far down in block b its first card begins.
  const lifted = b => b.lift != null ? b.lift : b.up || 0;
  // The same one under the other, their cards as wide as the widest: a straight line down through them. A block that can
  // stand so says where that line meets it: top (how far across), up and foot (how far down it begins and ends), card (how
  // wide its cards are). Returns null where one of them cannot (work at the same time, a team: they are entered from the side).
  function columnBlock(F, items, o) {
    if (!items.every(it => it.card || it.open || it.loop && it.flow.every(x => x.card || x.open))) return null;
    const make = wide => items.map((it, i) => block(F, it, {...o, stack: true, end: i === items.length - 1, wide}));
    let bs = make(0); bs = make(Math.max(...bs.map(b => b.card || 0)));
    if (bs.some(b => b.top == null)) return null;
    const gaps = items.slice(1).map((it, i) => gapOf(F, items[i], it, 1, true)).concat(0), n = bs.length, c = Math.max(...bs.map(b => b.top)), w = c + Math.max(...bs.map(b => b.w - b.top));
    const ys = []; let h = 0;
    bs.forEach((b, i) => { ys.push(h); h += (i === n - 1 ? b.h : b.foot) + gaps[i]; });
    const f = bs[0], z = bs[n - 1], left = b => c - b.top;
    return {w, h, i: f.i, o: ys[n - 1] + z.o, a: left(f) + (f.a || 0), z: w - left(z) - z.w + (z.z || 0), top: c, up: f.up, foot: ys[n - 1] + z.foot, card: Math.max(...bs.map(b => b.card || 0)), column: n > 1, draw(x, y) {
      bs.forEach((b, i) => {
        b.draw(x + left(b), y + ys[i]); if (i === n - 1) return;
        const y0 = y + ys[i] + b.foot, y1 = y + ys[i + 1] + bs[i + 1].up;
        drawWay(F, items[i], items[i + 1], [[x + c, y0], [x + c, y1 - 2]], [x + c, (y0 + y1) / 2 - 1], o.tone);
      });
    }};
  }
  // The same in rows, as text is: a row's end leads round to the start of the next one.
  const SIDE = 20, TURN = 40;
  // The most room the line back and its words take beside steps one under the other.
  const BACK = 132;
  function rowsBlock(F, items, bs, gaps, o) {
    const lim = o.lim - 2 * SIDE, rs = [[]]; let w = 0;
    bs.forEach((b, i) => {
      // (Steps one under the other end lower than they begin: what follows them starts a row.)
      if (w && (w + b.w > lim || Math.abs(bs[i - 1].o - bs[i - 1].i) > 1)) { rs.push([]); w = 0; }
      rs[rs.length - 1].push(i); w += b.w + gaps[i];
    });
    const wide = ix => ix.reduce((a, i, j) => a + bs[i].w + (j < ix.length - 1 ? gaps[i] : 0), 0);
    // (A last card alone in its row takes one more from the row before.)
    const z = rs.length - 1;
    if (z && rs[z].length === 1 && rs[z - 1].length > 2 && wide([rs[z - 1][rs[z - 1].length - 1], ...rs[z]]) <= lim) rs[z].unshift(rs[z - 1].pop());
    const R = rs.map(ix => { const m = Math.max(...ix.map(i => bs[i].i)); return {ix, m, w: wide(ix), h: m + Math.max(...ix.map(i => bs[i].h - bs[i].i))}; });
    const W = Math.max(...R.map(r => r.w)); let H = 0;
    R.forEach(r => { r.y = H; H += r.h + TURN; });
    const end = bs[R[z].ix[R[z].ix.length - 1]];
    return {w: W + 2 * SIDE, h: H - TURN, i: R[0].m, o: R[z].y + R[z].m - end.i + end.o, a: SIDE + (bs[0].a || 0), draw(x, y) {
      R.forEach((r, k) => {
        let at = x + SIDE; const my = y + r.y + r.m;
        r.ix.forEach((i, j) => {
          const b = bs[i], oy = my - b.i + b.o; b.draw(at, my - b.i); at += b.w; const out = at - (b.z || 0);
          if (j < r.ix.length - 1) { const g = gaps[i]; drawWay(F, items[i], items[i + 1], [[out, oy], [at + g - 2 + (bs[r.ix[j + 1]].a || 0), my]], [at + g / 2 - 3, (oy + my) / 2], o.tone); at += g; }
          else if (k < z) {
            const far = Math.max(at, x + SIDE + r.w) + 14, ty = y + r.y + r.h + TURN / 2, near = x + 6, ny = y + R[k + 1].y + R[k + 1].m;
            drawWay(F, items[i], items[i + 1], [[out, oy], [far, oy], [far, ty], [near, ty], [near, ny], [x + SIDE - 2 + (bs[R[k + 1].ix[0]].a || 0), ny]], [x + SIDE + r.w / 2, ty], o.tone);
          } else if (!o.outer && !o.framed) flowLine(F, [[out, oy], [x + W + 2 * SIDE, oy]], false, o.tone);
        });
      });
    }};
  }
  // Parts as lanes over each other, each with its name and machine over its steps: a line from `from` splits into them
  // and comes together at `to` (on the page's far side); in a narrow place, where they stand one under the other in full, the line
  // goes down one side of them, into each, and out of each down the other side. What was done on a lane's last line, or on
  // the one into it (o.led: a step leads them), is on that line in the lane. o.some: only what applies runs.
  function lanesBlock(F, parts, o) {
    const V = F.narrow, split = o.led ? 13 : 0, rail = V ? 22 : split + 24, gap = V ? LANE : LANE + 6;
    const all = parts.map(p => {
      const a = p.flow[0], z = p.flow[p.flow.length - 1], into = o.led && didOn(F, [], firstOf(a)), out = didOn(F, lastOf(z), []);
      const pre = into ? (V ? 34 : tagW(F, into) + 22) : 0, post = out ? (V ? 34 : tagW(F, out) + 22) : 0;
      const b = seqBlock(F, p.flow, {...o, outer: false, framed: false, depth: o.depth + 1, part: p.label, lim: o.lim - 2 * rail - (V ? 0 : pre + post)});
      const said = a.card && a.card.label === p.label || a.lead && a.lead.label === p.label || a.open && a.open.label === p.label ? '' : p.label;
      const name = linesOf(F, [said, p.machine].filter(Boolean).join(' · '), 12, 600, Math.max(b.w, o.W));
      const up = name.length ? 6 + name.length * 15 : 0, w = V ? b.w : b.w + pre + post;
      return {p, b, a, z, into, out, pre, post, name, up, w: Math.max(w, ...name.map(l => textW(l, 12, 600))), h: up + b.h + (V ? pre + post : 0)};
    });
    const W = Math.max(...all.map(l => l.w)), H = all.reduce((a, l) => a + l.h, 0) + gap * (all.length - 1);
    // (Where the lines part, halfway between its first steps, and where they meet: there too, or as near as its last steps are.)
    const ins = [], outs = []; let down = 0;
    for (const l of all) { ins.push(down + l.up + l.b.i); outs.push(down + l.up + l.b.o); down += l.h + gap; }
    // (Straight on into a part that is almost there.)
    const near = (ys, y) => ys.find(v => Math.abs(v - y) < 16) || y;
    const i = near(ins, (ins[0] + ins[ins.length - 1]) / 2), out = near(outs, Math.min(Math.max(i, Math.min(...outs)), Math.max(...outs)));
    return {w: W + rail + (V ? rail : 16), h: H, i, o: out, draw(x, y, from, to) {
      let at = y; const meet = x + rail + W + (V ? rail - 6 : 16);
      for (const l of all) {
        const lx = x + rail, b = l.b, top = at + l.up + (V ? l.pre : 0), bx = lx + (V ? 0 : l.pre);
        l.name.forEach((t, i) => words(F, F.st.layers.labels, 'g-pname', lx + 1, at + 12 + (V ? 0 : lifted(b)) + i * 15, t));
        if (V) {
          // (Into its first card, and out of its last, at the side; where it begins or ends with work of its own, over or under that.)
          const c = bx + b.i, e = bx + b.o, foot = top + b.h, side = [from, ...(from[0] === x + 6 ? [] : [[from[0], y - 9], [x + 6, y - 9]])], end = y + H + 8;
          const home = [[meet, end], ...(to[0] === meet ? [] : [[to[0], end]]), to];
          b.draw(bx, top);
          const first = F.st.pos.get(firstOf(l.a)[0]), last = F.st.pos.get(lastOf(l.z)[0]), lead = q => F.rtl ? F.W - q.x - q.w : q.x;
          if (l.into) { flowLine(F, [...side, [x + 6, top - 34], [c, top - 34], [c, top - 2]], true, o.tone, o.some); drawTag(F, l.into, c, top - 18); }
          else if (l.a.fork || l.a.loop || !first) flowLine(F, [...side, [x + 6, top], [c, top]], false, o.tone, o.some);
          else flowLine(F, [...side, [x + 6, first.y + first.h / 2], [lead(first) - 2, first.y + first.h / 2]], true, o.tone, o.some);
          if (l.out) { flowLine(F, [[e, foot], [e, foot + 34], [meet, foot + 34], ...home], false, o.tone, o.some); drawTag(F, l.out, e, foot + 18); }
          else if (l.z.fork || l.z.loop || l.z.lead || !last) flowLine(F, [[e, foot], [meet, foot], ...home], false, o.tone, o.some);
          else flowLine(F, [[lead(last) + last.w, last.y + last.h / 2], [meet, last.y + last.h / 2], ...home], false, o.tone, o.some);
          at += l.h + gap; continue;
        } else {
          const iy = top + b.i, oy = top + b.o, turn = (px, py, y0) => Math.abs(py - y0) < 0.5 ? [] : [[px, y0], [px, py]];
          flowLine(F, [...(split || Math.abs(iy - from[1]) < 0.5 ? [from] : []), ...turn(x + split, iy, from[1]), [bx + (b.a || 0) - 2, iy]], true, o.tone, o.some);
          flowLine(F, [[bx + b.w - (b.z || 0), oy], ...(Math.abs(oy - to[1]) < 0.5 ? [to] : turn(meet, oy, to[1]).reverse())], false, o.tone, o.some);
          if (l.into) drawTag(F, l.into, lx + 4 + tagW(F, l.into) / 2, iy);
          if (l.out) drawTag(F, l.out, bx + b.w + 14 + tagW(F, l.out) / 2, oy);
        }
        b.draw(bx, top); at += l.h + gap;
      }
    }};
  }
  // The names of `parts`, for the words beside the drawing.
  const namesOf = parts => parts.map(p => p.label || firstOf(p.flow[0]).length === 1 && labelOf(p.flow[0])).filter(Boolean).join(', ');
  const labelOf = it => (it.card || it.lead || it.open || {}).label || '';
  // Work at the same time (it.how 'some': only what applies runs), or the ways out of a step that each run on a condition.
  function forkBlock(F, it, o) {
    const some = it.how === 'some', kind = some ? 'some' : 'together', V = F.narrow, side = 0, up = V ? 18 : 6, low = V ? PAD : 6;
    const L = lanesBlock(F, it.parts, {...o, wide: 0, led: false, some, tone: some ? o.tone : 'together', lim: o.lim - 2 * side}), w = L.w + 2 * side, h = L.h + up + low, c = V ? w / 2 : up + L.i, e = V ? c : up + L.o;
    return {w, h, i: c, o: e, draw(x, y) {
      region(F, kind, 'g-' + kind, x, y, w, h, some ? T('Only what applies') : T('{n} at the same time', {n: it.parts.length}), namesOf(it.parts), {'data-fork': it.fork, ports: {in: y + c, out: y + e}});
      if (!F.st.pos.has(it.fork)) F.st.pos.set(it.fork, {x: F.rtl ? F.W - x - w : x, y, w, h});
      L.draw(x + side, y + up, V ? [x + c, y] : [x, y + c], V ? [x + c, y + h] : [x + w, y + e]);
    }};
  }
  // Work inside a step ({lead: its node, parts}): its card, and what it leads beside it (under it, in a
  // narrow place): an agent's team or tools, the two attempts at a step two agents try, and any other step with work
  // of its own inside.
  function leadBlock(F, it, o) {
    const n = it.lead, V = F.narrow, pad = V ? (o.W < 130 ? 6 : 9) : 0, race = !!n.race, once = it.how !== 'uses' && it.parts.length > 1,
      c = cardBlock(F, n, o.W, {...o, wide: 0, leads: !race, tone: race ? 'together' : 'inside', closable: it.closable});
    // (Whoever leads them, steps at the same time look the same; its tools, or a single helper, are in its own colour.)
    const L = lanesBlock(F, it.parts, {...o, wide: 0, led: true, some: false, tone: once ? 'together' : 'inside', lim: o.lim - pad * (V ? 2 : 1) - (V ? 0 : c.w)});
    const w = V ? Math.max(c.w, L.w) + 2 * pad : pad + c.w + L.w, // (Its card stands where the lines to what it leads part.)
      over = V ? 0 : Math.max(0, c.i - L.i), h = V ? c.h + L.h + 2 * pad + 22 : Math.max(over + L.h, over + L.i - c.i + c.h) + 12, m = V ? pad + c.i : 6 + over + L.i, e = V ? m : 6 + over + L.o;
    return {w, h, i: m, o: e, a: pad, draw(x, y) {
      const won = n.won == null ? '' : n.won ? ' g-won' : ' g-kept', box = {'data-lead': n.id, ports: {in: y + m, out: y + e}};
      region(F, race ? 'together' : 'inside', 'g-inside' + won, x, y, w, h, n.race ? T('Two agents try {name}', {name: n.label}) : it.how === 'uses' ? T('{name} uses {n}', {name: n.label, n: it.parts.length}) : T('{name} leads {n}', {name: n.label, n: it.parts.length}), namesOf(it.parts), box);
      if (once && !race) F.st.regions.push({kind: 'together', x: 0, y: 0, w: 0, h: 0, title: T('{n} at the same time', {n: it.parts.length}), small: namesOf(it.parts)});
      if (V) { c.draw(x + pad, y + pad); L.draw(x + pad, y + pad + c.h + 16, [x + pad + 6, y + pad + c.h], [x + e, y + h]); return; }
      c.draw(x + pad, y + m - c.i);
      L.draw(x + pad + c.w, y + 6 + over, [x + pad + c.w, y + m], [x + w, y + e]);
    }};
  }
  // The line from the last step of a loop (its card `last`) back to its first, with one arrow at its end; loop: {x, y, w, h, title
  // (its words, a line each, [] : none), beside (they stand one under the other: the line goes up beside them, `far` from the
  // drawing's start, its words after it), side (in a narrow place: up beside them there)}. Else it goes under them (where the first is a row above, up the side), its words under it.
  function returnLine(F, first, last, loop) {
    const st = F.st, L = st.layers.edges, lx = F.rtl ? F.W - loop.x - loop.w : loop.x, way = F.rtl ? -1 : 1;
    const line = pts => { const n = pts.length - 1, [x, y] = pts[n], dx = Math.sign(x - pts[n - 1][0]), dy = Math.sign(y - pts[n - 1][1]);
      pts[n] = [x - dx * 5, y - dy * 5]; s('path', {class: 'g-again-line t-again', d: rounded(pts, 9)}, L); headAt(L, 'g-again-head t-again', x, y, dx, dy); };
    const say = (x, y, anchor) => loop.title.forEach((t, i) => { s('text', {class: 'g-again-text', x, y: y + i * 15, 'text-anchor': anchor}, L).textContent = t; });
    if (loop.beside) {
      const a = st.pos.get(last), b = st.pos.get(first), far = X(F, loop.far); if (!a || !b) return;
      const edge = q => F.rtl ? q.x : q.x + q.w, y0 = a.y + (a === b ? a.h * 0.75 : Math.min(a.h * 0.3, 14)), y1 = b.y + (a === b ? b.h * 0.25 : b.h / 2);
      line([[edge(a), y0], [far, y0], [far, y1], [edge(b) + way * 2, y1]]);
      say(far + way * 8, (y0 + y1) / 2 + 4 - (loop.title.length - 1) * 7.5, F.rtl ? 'end' : 'start'); return;
    }
    // What stands round card `id` inside the loop (work at the same time, a team): the line goes round all of it.
    const holds = (r, q) => q.x >= r.x && q.y >= r.y && q.x + q.w <= r.x + r.w && q.y + q.h <= r.y + r.h, box = {x: lx, y: loop.y, w: loop.w, h: loop.h};
    const whole = id => { const q = st.pos.get(id); return q && st.regions.filter(r => r.w && !['again', 'own'].includes(r.kind) && r.w < loop.w && holds(box, r) && holds(r, q)).sort((a, b) => b.w * b.h - a.w * a.h)[0] || q; };
    const to = whole(first), from = whole(last); if (!from || !to) return;
    const mid = q => q.x + q.w / 2, y = loop.y + loop.h - 8 - 15 * loop.title.length;
    // (Work at the same time: from where its lines meet, back to where they part.)
    const parts = q => !!q.kind, start = q => F.rtl ? q.x + q.w : q.x, end = q => F.rtl ? q.x : q.x + q.w;
    if (loop.side) {
      // (Work at the same time, or a team: from under it, back to over it.)
      const far = X(F, loop.side), right = q => F.rtl ? q.x : q.x + q.w, a = parts(from) ? [[mid(from), from.y + from.h], [far, from.y + from.h]] : [[right(from), from.y + from.h * 0.7], [far, from.y + from.h * 0.7]], y1 = parts(to) ? to.y : to.y + to.h * (from === to ? 0.3 : 0.5);
      line([...a, [far, y1], [(parts(to) ? mid(to) : right(to)) + way * 2, y1]]); return;
    }
    if (from.y > to.y + to.h) {
      const side = F.rtl ? lx + loop.w - 6 : lx + 6, into = start(to) - way * 2, at = to.y + Math.min(to.h - 9, to.h * 0.75);
      line([[mid(from), from.y + from.h], [mid(from), y], [side, y], [side, at], [into, at]]);
      say((side + mid(from)) / 2, y + 16, 'middle'); return;
    }
    const one = from === to && !parts(from), out = parts(from) ? end(from) + way * 12 : one ? from.x + from.w * (F.rtl ? 0.25 : 0.75) : mid(from), back = parts(to) ? start(to) - way * 12 : one ? from.x + from.w * (F.rtl ? 0.75 : 0.25) : mid(to);
    line([...(parts(from) ? [[end(from), from.out], [out, from.out]] : [[out, from.y + from.h]]), [out, y], [back, y], ...(parts(to) ? [[back, to.in], [start(to) - way, to.in]] : [[back, to.y + to.h + 2]])]);
    const half = Math.max(0, ...loop.title.map(t => textW(t, 12, 600))) / 2;
    say(Math.min(lx + loop.w - half - 4, Math.max(lx + half + 4, (out + back) / 2)), y + 17, 'middle');
  }
  // Steps that repeat ({loop, title, why, flow}): the line back with how often they do. Where they stand one under the other
  // the line goes up beside them.
  function loopBlock(F, it, o) {
    const V = F.narrow, pad = V ? 9 : PAD, on = {...o, outer: false, framed: false, tone: 'again', depth: o.depth + 1}, box = {'data-loop': it.loop};
    const draws = (x, y, w, h) => region(F, 'again', 'g-loop', x, y, w, h, it.title, it.why, box);
    const ends = loop => F.after.push(() => returnLine(F, firstOf(it.flow[0])[0], lastOf(it.flow[it.flow.length - 1])[0], loop));
    if (!V) {
      const c = seqBlock(F, it.flow, {...on, lim: o.lim - BACK});
      if (c.top != null && (c.column || o.stack && !o.end)) {
        const title = linesOf(F, it.title, 12, 600, BACK - 30), words = Math.max(0, ...title.map(l => textW(l, 12, 600))), w = c.w + 26 + words + 4, h = Math.max(c.h, title.length * 15 + 8), low = (h - c.h) / 2;
        return {...c, w, h, i: low + c.i, o: low + c.o, z: (c.z || 0) + w - c.w, up: low + c.up, foot: low + c.foot, draw(x, y) {
          draws(x, y, w, h); ends({x, y, w, h, title, beside: true, far: x + c.w + 16}); c.draw(x, y + low);
        }};
      }
    }
    const b = seqBlock(F, it.flow, {...on, stack: false, lim: o.lim - 2 * pad});
    // (In a narrow place its words stand on the line in, and the line back goes up beside its steps.)
    const title = linesOf(F, it.title, 12, 600, Math.max(b.w - 20, V ? 90 : 150)), up = V ? 32 + title.length * 15 : 0, wide = Math.max(b.w, ...title.map(l => textW(l, 12, 600) + 8)), w = wide + (V ? 36 : 2 * pad);
    const h = b.h + up + (V ? 12 : 26 + title.length * 15), bx = (w - b.w) / 2;
    return {w, h, i: V ? bx + b.i : up + b.i, o: V ? bx + b.o : up + b.o, a: V ? 0 : bx + (b.a || 0), z: V ? 0 : bx + (b.z || 0), draw(x, y) {
      draws(x, y, w, h); ends({x, y, w, h, title: V ? [] : title, side: V ? x + w - 6 : 0});
      if (V) {
        const c = x + bx + b.i, e = x + bx + b.o;
        flowLine(F, [[c, y], [c, y + 6]], false, o.tone); title.forEach((l, i) => words(F, F.st.layers.labels, 'g-loop-label', c, y + 19 + i * 15, l, true));
        flowLine(F, [[c, y + up - 20], [c, y + up - (it.flow[0].fork || it.flow[0].loop ? 0 : 2 - (b.a || 0))]], !(it.flow[0].fork || it.flow[0].loop), 'again');
        flowLine(F, [[e, y + up + b.h], [e, y + h]], false, o.tone);
      }
      b.draw(x + bx, y + up);
    }};
  }
  // A step with its own steps shown in its place ({open: its node, flow}): its card, grown to hold them. The lines to and from
  // it stay where they were, at its name; inside, its first step has no line to it.
  function openBlock(F, it, o) {
    const n = it.open, V = F.narrow, pad = V ? 9 : PAD, b = seqBlock(F, it.flow, {...o, inner: true, outer: false, framed: true, stack: false, end: false, wide: 0, depth: o.depth + 1, W: V ? o.W : Math.min(o.W, 150), lim: o.lim - 2 * pad});
    const t = wordsOf(F, n), marked = !UNMARKED.includes(n.state), from = marked ? 31 : 12, who = t.who || '';
    const name = linesOf(F, t.name, 13, 600, Math.max(b.w - from, 110)), nameW = Math.max(...name.map(l => textW(l, 13, 600))), beside = name.length === 1 && who && from + nameW + 10 + textW(who, 11.5, 500) + 34 <= b.w + 2 * pad;
    const head = 22 + name.length * 16, top = head + pad, w = Math.max(b.w + 2 * pad, from + nameW + 34), h = top + b.h + pad, bx = (w - b.w) / 2, cross = V ? w / 2 : head / 2, tone = o.tone ? ' t-' + o.tone : '';
    return {w, h, i: cross, o: cross, top: w / 2, up: 0, foot: h, draw(x, y) {
      region(F, 'own', 'g-own-steps s-' + n.state + tone, x, y, w, h, T('Inside {name}', {name: n.label}), T('Its own steps'), {'data-inside': n.id, rx: 12});
      const x0 = F.rtl ? F.W - x - w : x, within = v => F.rtl ? w - v : v;
      s('path', {class: 'g-own-line' + tone, d: `M${x0 + 1} ${y + head}H${x0 + w - 1}`}, F.st.layers.regions);
      F.st.pos.set(n.id, {x: x0, y, w, h: head});
      const g = cardGroup(F, n, t, x0, y, o.part); g.classList.add('g-head');
      s('rect', {class: 'g-card', width: w, height: head, rx: 12}, g);
      s('rect', {class: 'g-focus', x: -4, y: -4, width: w + 8, height: h + 8, rx: 15}, g);
      if (marked) stateMark(g, n.state, within(18), 19);
      sayLines(F, g, 'g-title', name.map(text => [{text}]), within(from), 23.5, 16, F.rtl ? 'end' : 'start');
      if (beside) sayLines(F, g, 'g-line', [[{text: who}]], within(from + nameW + 10), 23.5, 0, F.rtl ? 'end' : 'start');
      opener(F, n, x0 + within(w - 15), y + 19, true);
      b.draw(x + bx, y + top);
    }};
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
  // The moves back node id is an end of, that a run did make (sent_back): each a dashed arc over the cards' tops (beside
  // them, in a narrow place), under the cards, only while that card is pointed at, focused or selected ('' : none).
  function showBack(st, id) {
    const L = st.layers.back, seen = new Set();
    L.textContent = '';
    for (const m of st.data.sent_back || []) {
      const a = st.pos.get(m.from), b = st.pos.get(m.to);
      if (!id || !a || !b || (m.from !== id && m.to !== id) || seen.has(m.from + ' ' + m.to)) continue;
      seen.add(m.from + ' ' + m.to);
      const mid = p => p.x + p.w / 2, low = b.y + b.h < a.y;
      let d;
      if (st.down) { const x = Math.max(a.x + a.w, b.x + b.w), far = x + 26; d = `M${a.x + a.w} ${a.y + a.h / 2} C${far} ${a.y + a.h / 2} ${far} ${b.y + b.h / 2} ${b.x + b.w + 3} ${b.y + b.h / 2}`; }
      else if (low) { const y = (a.y + b.y + b.h) / 2; d = `M${mid(a)} ${a.y} C${mid(a)} ${y} ${mid(b)} ${y} ${mid(b)} ${b.y + b.h + 3}`; }
      else { const y = Math.min(a.y, b.y) - 34; d = `M${mid(a)} ${a.y} C${mid(a)} ${y} ${mid(b)} ${y} ${mid(b)} ${b.y - 3}`; }
      s('path', {class: 'g-back', 'data-from': m.from, 'data-to': m.to, d, 'marker-end': `url(#${st.pfx}g-arrow-on)`}, L);
    }
  }

  // Graphs mounted so far: numbers their keys (when none is given) and id prefixes.
  let mounts = 0;
  // One renderer and one set of controls for every graph: an entry's, a workflow's (given once)
  //   and a host run's live Workflow graph (polled from its URL). Mounting a key again reuses its
  //   state (new options, data or source) instead of building a second graph.
  // Inputs: container receives the host (optional); source is a URL (read with GET and
  //   If-None-Match) or the graph itself; opts is {key (the graph's name), headers(), poll
  //   (default: for a URL; every 2 s while the run runs, at most every 15 s after), preview, fill,
  //   fit (mounted again, its view is made again: a pop-up's or a card's graph opens fitted once it has its size),
  //   read(g) (each time it was read anew), download, watchStep(step), askAbout(step), goBack(step), seeAttempt and takeAttempt (a run's step's
  //   buttons in its details), and what a line's menu can do: addStep({text}: the words for Haskap's chat box),
  //   steer(step, text) and hold(step, on) (each promises the answer's {words, error})}.
  // Returns: a handle {host, key, fit(), destroy()}.
  // Side effects: starts a 2 s poll timer (when polling) and a 1 s clock timer. This module sends
  //   only GET requests (the URL source, the page's fonts and Haskap's mark for an export).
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
      if (opts.fit && !opts.keep && st.placed) { st.auto = 'fit'; requestAnimationFrame(() => { if (st.data && box(st).real) fitView(st); }); }
      return handle(st);
    }
    st = {key, source, opts, data: null, version: '', pos: new Map(), regions: [], ways: new Map(), opened: new Set(),
      sel: '', t: {x: 0, y: 0, k: 1}, placed: false, timer: 0, tick: 0, lastFetch: 0, busy: false, error: '',
      pfx: 'g' + (++mounts) + '-', polls: opts.poll != null ? !!opts.poll : typeof source === 'string'};
    graphs.set(key, st);
    build(st);
    if (container) container.append(st.host);
    if (source && typeof source === 'object') update(st, source); else fetchGraph(st);
    startTimers(st);
    return handle(st);
  }
  // Once a font of the page has arrived (it is fetched when it is first used, and until then the words are measured in
  // another one), every graph is measured again at its next tick.
  let hears = false;
  function hearFonts() {
    if (hears || !document.fonts) return; hears = true;
    document.fonts.addEventListener('loadingdone', () => { for (const st of graphs.values()) st.stale = true; });
  }
  // A graph's 2 s poll (when it polls) and 1 s clock. They stop once the graph has been off the
  // page for ten seconds (a panel closed: the graph is kept for when it is shown again, without
  // its timers waking the page), and a mount that shows it again starts them again.
  function startTimers(st) {
    hearFonts();
    st.offTicks = 0;
    if (st.polls && !st.timer) st.timer = setInterval(() => poll(st), 2000);
    if (!st.tick) st.tick = setInterval(() => ticks(st), 1000);
  }
  function stopTimers(st) {
    clearInterval(st.timer); clearInterval(st.tick); st.timer = 0; st.tick = 0;
  }
  // The handle mountGraph returns for graph state st (see mountGraph).
  function handle(st) {
    return {host: st.host, key: st.key, fit: () => fitView(st), destroy: () => unmount(st.key)};
  }
  // Stops the graph's timers and observers, removes it and forgets its state.
  function unmount(key) {
    const st = graphs.get(key); if (!st) return;
    closeMenu(st); stopTimers(st);
    if (st.resize) st.resize.disconnect();
    if (st.host.parentNode) st.host.remove();
    graphs.delete(key);
    if (!document.querySelector('.g-host.g-full')) document.body.classList.remove('g-full-open');
  }
  // Whether the graph is on screen: connected, displayed, and the page not hidden.
  // (By its boxes: in full screen the host is fixed, and a fixed element has no offsetParent.)
  const visible = st => st.host.isConnected && st.host.getClientRects().length > 0 && !document.hidden;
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
      if (st.opts.read) st.opts.read(body);
    } catch (e) {
      st.error = T('Could not reach Haskap to read the graph.'); drawError(st);
    } finally {
      st.busy = false;
      if (st.again) { st.again = false; fetchGraph(st); }
    }
  }

  // Builds the graph's host element once: the toolbar, the SVG canvas and its
  // layers, the details panel and what stands beside the drawing, with their listeners.
  function build(st) {
    const host = h('div', 'g-host'); host.dataset.part = 'graph'; host.dataset.run = st.key;
    const bar = h('div', 'g-bar');
    const status = h('div', 'g-status'); status.setAttribute('role', 'status'); status.dataset.part = 'graph-status';
    const tools = h('div', 'g-tools');
    // A toolbar button with its id, accessible name and title, appended to the tools; returns it.
    const btn = (id, text, label, fn, cls) => { const b = h('button', cls || '', text); b.type = 'button'; b.id = st.pfx + id; b.setAttribute('aria-label', label); b.title = label; b.onclick = fn; tools.append(b); return b; };
    btn('graph-zoom-out', '−', T('Zoom out'), () => zoomBy(st, 1 / 1.25), 'g-icon');
    btn('graph-zoom-in', '+', T('Zoom in'), () => zoomBy(st, 1.25), 'g-icon');
    // A tool's words, and the mark that stands for them on a narrow host (path d in 24 x 24).
    const words = (b, text, d) => { b.replaceChildren(h('span', 'g-long', text)); s('path', {d}, s('svg', {class: 'g-short', viewBox: '0 0 24 24', 'aria-hidden': 'true'}, b)); return b; };
    words(btn('graph-fit', '', T('Fit the graph in view at a readable size'), () => { fitView(st); if (!st.panel.hidden) ensureVisible(st, st.sel); }),
      T('Fit'), 'M4 8.5V4h4.5M15.5 4H20v4.5M20 15.5V20h-4.5M8.5 20H4v-4.5M9 9h6v6H9z');
    // The map and the words beside the drawing, or not (placeOverview).
    st.ovBtn = btn('graph-overview', T('Hide side panel'), T('Hide side panel'), () => setOverview(st, !overviewOn));
    st.ovBtn.hidden = true;
    st.exportBtn = btn('graph-export', '', T('Export graph → PNG, 300 DPI: the whole graph, not just what is in view'), () => exportPng(st));
    words(st.exportBtn, T('Export') + ' PNG', 'M4 5h16v14H4zM4 16.5l4.5-4.5 4 4 3-3 4.5 4M15.6 8.8h.1');
    // The workflow it draws, as a file, where the page gives one (opts.download: {title, part, run()}):
    // its words, or on a narrow host its mark.
    if (st.opts.download) {
      const d = btn('graph-download', '', T('Download workflow'), () => st.opts.download.run()); d.title = st.opts.download.title; d.dataset.part = st.opts.download.part;
      words(d, T('Download workflow'), 'M12 4v11M7.5 11 12 15.5 16.5 11M5 19.5h14');
    }
    // Full screen: the same graph over the whole window (Escape, or the
    // button again, brings it back); the view is fitted again for the size.
    st.fullBtn = btn('graph-full', '', T('Show the graph over the whole window'), () => setFull(st, !st.host.classList.contains('g-full')));
    words(st.fullBtn, T('Full screen'), 'M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7');
    st.fullBtn.setAttribute('aria-pressed', 'false');
    bar.append(status, tools);
    const canvas = h('div', 'g-canvas');
    const svg = s('svg', {role: 'group', 'aria-label': T('Graph of the steps. Tab or the arrow keys move between them; Enter opens one; plus and minus zoom; 0 fits.'), tabindex: '-1'});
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
    // Beside the drawing (placeOverview): its map (pressed or dragged on, the view goes there), "Whole graph" while
    // some of it is out of view, what its colours hold and what Haskap did.
    const side = h('div', 'g-side'); side.hidden = true; side.dataset.part = 'graph-overview'; side.id = st.pfx + 'graph-overview-side';
    side.setAttribute('role', 'region'); side.setAttribute('aria-label', T('Overview of the graph'));
    const mini = h('div', 'g-mini'), map = s('svg', {'aria-hidden': 'true'}, mini);
    const whole = h('button', 'g-whole', T('Whole graph')); whole.type = 'button'; whole.id = st.pfx + 'graph-whole'; whole.dataset.part = 'graph-whole'; whole.hidden = true;
    whole.title = T('Show the whole graph, small (Fit shows it at a readable size again)'); whole.setAttribute('aria-label', whole.title);
    whole.onclick = () => { fitView(st, true); st.live.textContent = T('The whole graph, small. Fit shows it at a readable size.'); };
    // The way to the colours themselves: the theme's own (page/theme_wizard.js openGraph).
    const tint = h('button', 'g-whole', T('Change colors')); tint.type = 'button'; tint.id = st.pfx + 'graph-tint'; tint.dataset.part = 'graph-tint'; tint.hidden = true;
    tint.title = T('Change graph colors'); tint.setAttribute('aria-haspopup', 'dialog'); tint.onclick = () => window.HaskapThemeWizard.openGraph();
    // A list of words beside the drawing, its part's name and what it is to a screen reader.
    const list = (cls, part, label) => { const ul = h('ul', cls); ul.dataset.part = part; ul.setAttribute('aria-label', label); ul.hidden = true; return ul; };
    st.mini = {el: mini, svg: map};
    st.ov = {side, whole, tint, words: list('g-words', 'graph-words', T('What the colours hold')), did: list('g-words g-did', 'graph-did', T('What Haskap did'))};
    st.ov.steps = list('g-steps', 'graph-steps', T('Steps'));
    side.append(mini, whole, st.ov.words, tint, st.ov.did, st.ov.steps, panel);
    canvas.append(svg, side, empty, st.more.left, st.more.right, st.more.down);
    // Focus moving to a card never scrolls the canvas itself (the view pans instead).
    canvas.addEventListener('scroll', () => { canvas.scrollTop = 0; canvas.scrollLeft = 0; });
    const live = h('div', 'g-sr'); live.setAttribute('aria-live', 'polite');
    host.append(bar, canvas, live);
    Object.assign(st, {host, svg, vp, panel, status, canvas, live, empty});
    if (st.opts.preview) host.classList.add('g-preview');
    if (st.opts.fill) host.classList.add('g-fill');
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

  // The arrowhead of a move back and the layers a graph is drawn in (the page's and an export's).
  function canvasLayers(st, svg) {
    const m = s('marker', {id: st.pfx + 'g-arrow-on', viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '7', markerHeight: '7', orient: 'auto-start-reverse', markerUnits: 'userSpaceOnUse'}, s('defs', {}, svg));
    s('path', {d: 'M0 0 L10 5 L0 10 z', style: 'fill:var(--accent)'}, m);
    const vp = s('g', {class: 'g-vp g-flow'}, svg);
    st.layers = {regions: s('g', {}, vp), edges: s('g', {}, vp), back: s('g', {'aria-hidden': 'true'}, vp), labels: s('g', {}, vp), nodes: s('g', {}, vp)};
    return vp;
  }

  // The order the states stand in, in an export's key: as a run goes through them.
  const KEY_STATES = ['working', 'waiting', 'queued', 'paused', 'completed', 'blocked', 'failed', 'interrupted', 'stopped', 'refused', 'skipped', 'not_reached', 'not_seen', 'planned'];
  // How many cards are in a state, in the status line ("2 working").
  const STATE_COUNT = {working: n => T('{n} working', {n}), waiting: n => T('{n} waiting', {n}), queued: n => T('{n} queued', {n}),
    paused: n => T('{n} paused', {n}), failed: n => T('{n} failed', {n}), refused: n => T('{n} refused', {n})};

  // Says st.error: in the status line while nothing is drawn, else only as data-error on it (what is
  // drawn stays).
  function drawError(st) {
    if (st.data) { st.status.dataset.error = st.error; return; }
    st.status.textContent = st.error;
  }

  // ------------------------------------------------------------------ update
  // Draws new graph data g into st (place), and sets or keeps the view (one nobody moved is made again when the
  //   drawing's bounds changed, and follows the work going on: refit). An open details panel is redrawn in
  //   place with its focus kept. Data that says what is drawn already draws nothing.
  function update(st, g) {
    g = Object.assign({nodes: [], flow: []}, g || {});
    const first = !st.data, shape = st.bounds, was = st.work;
    const sig = JSON.stringify([{...g, version: ''}, Object.keys(st.opts).filter(k => typeof st.opts[k] === 'function')]);
    st.version = g.version || ''; st.host.dataset.version = st.version;
    if (!first && sig === st.sig && st.placed) { apply(st); return; }
    st.sig = sig; st.data = g;
    st.host.classList.toggle('g-live', !(st.opts.preview || (g.run || {}).preview));
    st.host.dataset.phase = (g.run || {}).phase || '';
    st.byId = new Map(allNodes(g).map(n => [n.id, n]));
    st.work = g.nodes.filter(n => BUSY.includes(n.state)).map(n => n.id).join(' ');
    if (st.sel && !st.byId.has(st.sel)) st.sel = '';
    place(st);
    // A view nobody moved (Fit's) is made again for a graph whose shape
    // changed (a poll): it never keeps a place that cuts the new drawing at an edge. One a
    // person moved stays where it is, within the limits. (Not shown now: made again when its
    // canvas has a size, resized.)
    const reshaped = st.placed && st.auto && (!sameBounds(shape, st.bounds) || was !== st.work);
    if (reshaped && visible(st) && box(st).real) refit(st);
    else if (first) {
      if (!st.placed && visible(st)) fitView(st);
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
  // Lays st.data out in its canvas as it is now and draws it, with its status line and what stands beside it.
  function place(st) { placeOverview(st); render(st); drawStatus(st); }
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
    for (const n of g.nodes) if (n.kind !== 'io') counts[n.state] = (counts[n.state] || 0) + 1;
    const parts = ['working', 'waiting', 'queued', 'paused', 'failed', 'refused'].filter(k => counts[k]).map(k => STATE_COUNT[k](counts[k]));
    if (parts.length) st.status.append(h('span', 'g-sub', parts.join(' · ')));
  }

  // ------------------------------------------------------------------ render
  // Draws graph st from st.data into its SVG layers (drawFlow), and what stands beside it. Focus on a drawn
  //   element is given back to the element drawn again with the same id; cards that moved go to their new place in a moment.
  // Side effects: replaces the contents of every layer, and sets what drawFlow does.
  function render(st) {
    const L = st.layers, act = document.activeElement, had = act && st.svg.contains(act) ? act.id : '', was = st.pos, room = st.room, down = st.down;
    st.font = fontFamily = getComputedStyle(document.body).fontFamily || 'sans-serif';
    for (const k in L) L[k].textContent = '';
    if (st.data.flow.length) drawFlow(st); else { st.pos = new Map(); st.regions = []; st.ways = new Map(); st.bounds = null; }
    if (st.still) return;
    if (was.size && room === st.room && down === st.down) moveCards(st, was);
    drawWords(st); drawMini(st); setHeight(st); markWay(st);
    st.empty.hidden = !!st.bounds;
    st.empty.textContent = st.bounds ? '' : st.error || ((st.data.run || {}).preview ? T('This plan has no stages to draw.') : T('Nothing to draw yet: no agent or stage is recorded for this run.'));
    const back = had && document.getElementById(had); if (back) back.focus({preventScroll: true});
  }
  // Lets each card go from where it was (`was`: st.pos before) to where it now is; at once when the person wants less motion.
  function moveCards(st, was) {
    if (!visible(st) || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    for (const g of st.layers.nodes.querySelectorAll('.g-node')) {
      const a = was.get(g.dataset.node), b = st.pos.get(g.dataset.node);
      if (a && b && Math.hypot(a.x - b.x, a.y - b.y) > 1) g.animate([{transform: `translate(${a.x}px,${a.y}px)`}, {transform: `translate(${b.x}px,${b.y}px)`}], {duration: 180, easing: 'ease-out'});
    }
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
    // A graph shown whole in its page has nowhere to be moved to: the wheel and a finger move the page past it.
    st.host.classList.toggle('g-still', st.auto === 'fit' && st.host.dataset.fit === 'whole' && !st.host.classList.contains('g-full'));
    controls(st);
    beyond(st);
    viewMini(st);
    placeMenu(st);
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
    if (st.ov) st.ov.whole.hidden = !b || !real || !out.length && b.minY * k + st.t.y >= -6;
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
    // The words drawn beside the cards (a lane's name, how often steps repeat); the
    // words on the cards only when they are needed.
    const words = L ? boxes([...L.labels.querySelectorAll('text'), ...L.nodes.querySelectorAll('.g-said')]) : [];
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
  // The smallest zoom at which the whole of a graph is shown rather than a part of it at its own size.
  const WHOLE_K = 0.86;
  // A graph's view: all of it when that is readable, else its width, from its start, or where work goes on
  // or waits; a view nobody moved follows that work. `calm`: a view that shows it already stays; `whole`: all of it,
  // however small.
  function flowView(st, calm, whole) {
    const {w, h: hh} = box(st), b = st.bounds, bw = b.maxX - b.minX, bh = b.maxY - b.minY, most = st.host.classList.contains('g-full') ? FITMAX : 1;
    const all = Math.min(most, w / bw, hh / bh), across = Math.min(most, w / bw), part = !whole && all < WHOLE_K, k = part ? (across < WHOLE_K ? 1 : across) : all;
    const at = id => st.pos.get(id), on = (st.work || '').split(' ').filter(at), ps = on.map(at), t = st.t;
    const seen = p => p.x * k + t.x >= 0 && p.y * k + t.y >= 0 && (p.x + p.w) * k + t.x <= w && (p.y + p.h) * k + t.y <= hh;
    const stay = calm && st.placed && part && Math.abs(t.k - k) < 1e-6 && (ps.length ? ps.every(seen) : (st.data.run || {}).running);
    // (As wide as the canvas or less, it is always in the middle of it.)
    if (stay && bw * k <= w + 1) t.x = w / 2 - (b.minX + b.maxX) / 2 * k;
    if (!stay) {
      // Along each way: the middle of all the work going on, else (wider or taller than the view) of the step that
      // needs the person first, else of the first at work; with none, where the drawing starts.
      const one = at(on.find(id => ['waiting', 'failed'].includes(st.byId.get(id).state)) || on[0]);
      const aim = (p, size, room, none) => { if (!one) return none; const a = Math.min(...ps.map(q => q[p])), z = Math.max(...ps.map(q => q[p] + q[size])); return (z - a) * k <= room - 32 ? (a + z) / 2 : one[p] + one[size] / 2; };
      // Where the view starts so that `mid` is in its middle, never past the drawing's ends.
      const from = (lo, hi, room, mid) => (hi - lo) * k <= room + 1 ? room / 2 - (lo + hi) / 2 * k : Math.min(-lo * k, Math.max(room - hi * k, room / 2 - mid * k));
      st.t = {k, x: from(b.minX, b.maxX, w, aim('x', 'w', w, st.trunk)), y: from(b.minY, b.maxY, hh, aim('y', 'h', hh, 0))};
    }
    st.host.dataset.fit = part ? 'readable' : 'whole';
    st.placed = true; st.auto = whole ? 'whole' : 'fit'; apply(st);
  }
  // ---------------------------------------------------------------- beside it
  // Every graph has a column on the page's far side (.g-side; under the drawing where the canvas is slimmer than
  // STACK): the whole graph small, how its steps connect and go in words, what Haskap did, and every step, or the details
  // of the one that is open. Never over the drawing. The toolbar's button hides it, remembered on this browser; the
  // details of a card bring it back while they are open.
  const STACK = 520, OVERVIEW_KEY = 'haskap.graph.overview';
  let overviewOn = (() => { try { return localStorage.getItem(OVERVIEW_KEY) !== 'off'; } catch (e) { return true; } })();
  // The canvas's width, the column's included.
  const areaW = st => (st.canvas && st.canvas.clientWidth) || box(st).w;
  // Shows or hides the column (before the drawing is made for the room left).
  function placeOverview(st) {
    const o = st.ov; if (!o || !box(st).real) return;
    st.host.classList.toggle('g-slim', st.host.clientWidth < NARROW);
    const aw = areaW(st), can = !!st.data && st.data.flow.length > 0, side = can && (overviewOn || !st.panel.hidden), under = aw < STACK;
    st.canvas.style.setProperty('--side-w', Math.round(Math.max(176, Math.min(272, aw * 0.32))) + 'px');
    o.side.hidden = !side; st.canvas.classList.toggle('g-sided', side); st.canvas.classList.toggle('g-stack', side && under);
    st.ovBtn.hidden = !can; st.ovBtn.setAttribute('aria-expanded', String(side));
    const said = side ? T('Hide side panel') : T('Show side panel');
    sideButton(st.ovBtn, said); st.ovBtn.title = said; st.ovBtn.setAttribute('aria-label', said);
    st.host.dataset.overview = side ? 'side' : '';
  }
// The words of the column's button, and its mark for a slim toolbar.
  function sideButton(b, text) {
    b.replaceChildren(h('span', 'g-long', text));
    s('path', {d: 'M4 5h16v14H4zM14.5 5v14'}, s('svg', {class: 'g-short', viewBox: '0 0 24 24', 'aria-hidden': 'true'}, b));
  }
  // The toolbar's Hide side panel / Show side panel, on every graph, remembered.
  function setOverview(st, on) {
    overviewOn = !!on; if (!on && !st.panel.hidden) closePanel(st, false);
    try { localStorage.setItem(OVERVIEW_KEY, on ? 'on' : 'off'); } catch (e) { /* private window */ }
    relayout(st);
    st.live.textContent = on ? T('Side panel shown beside the graph.') : T('Side panel hidden.');
  }
  // A state's mark beside the drawing: the page's own (page/status.js), its glyph in its colour, hidden
  // from screen readers; a plain dot when status.js is not loaded. Returns the element.
  function stateIcon(state) {
    const S = window.HaskapStatus;
    if (S) { const e = S.icon(state, STATE_WORD[state]); e.setAttribute('aria-hidden', 'true'); return e; }
    return h('span', 'g-dot p-' + state);
  }
  // How the steps of a drawing connect (st.regions), each kind with the same words once.
  const regionsOf = st => { const seen = new Set(); return st.regions.filter(r => { const k = [r.kind, r.title, r.small].join('\n'); return !seen.has(k) && seen.add(k); }); };
  // How many of the things Haskap did are listed: the latest.
  const DID_SHOWN = 5;
  // How steps connect, drawn small as their lines are: at the same time, only what applies, an agent that leads others, a step's own
  // steps, and again.
  const LINKS = {together: 'M1.5 3.5h13M1.5 8h13M1.5 12.5h13', some: 'M1.5 3.5h13M1.5 8h5M1.5 12.5h5', inside: 'M1.5 8h13M5.5 8c3 0 2-5 5-5h4M5.5 8c3 0 2 5 5 5h4',
    own: 'M2 2.5h12v11H2zM5 6.5h6M5 9.5h6', again: 'M13.5 4v4.5a3 3 0 0 1-3 3H3M6 8.3L2.8 11.5 6 14.7'};
  // The states a run's list of colours names, in this order.
  const NAMED = ['completed', 'working', 'waiting', 'paused', 'failed', 'planned'];
  // How the steps of the drawing connect and, in a run, how they are going, in words with their colours; and what Haskap did.
  function drawWords(st) {
    const o = st.ov; if (!o || !st.data) return;
    // One line of a list: its mark, its words and what is quieter.
    const line = (mark, text, small) => { const li = h('li'), said = h('span', null, text); if (small) said.append(h('small', null, small)); li.append(mark, said); return li; };
    const pic = k => { const i = h('i', 'w-pic k-' + k + ' t-' + k); s('path', {d: LINKS[k]}, s('svg', {viewBox: '0 0 16 16', 'aria-hidden': 'true'}, i)); return i; };
    const rows = regionsOf(st).filter(r => r.kind !== 'own').map(r => { const li = line(pic(r.kind), r.title, ''); li.dataset.kind = r.kind; return li; });
    if (st.data.nodes.some(n => n.state === 'not_seen')) rows.push(line(h('i', 'w-hid'), T('Haskap can’t see these')));
    const there = new Set(st.data.nodes.filter(n => n.kind !== 'io').map(n => n.state));
    if ([...there].some(x => x !== 'planned')) for (const k of NAMED) if (there.has(k)) rows.push(line(h('i', 'w-' + k), STATE_WORD[k] || k));
    drawSteps(st);
    o.words.replaceChildren(...rows); o.words.hidden = !rows.length;
    o.tint.hidden = !rows.length || !(window.HaskapThemeWizard || {}).openGraph;
    const name = id => (st.byId.get(id) || {}).label || '';
    const did = (st.data.did || []).filter(d => DID[d.kind] && name(d.after || d.before));
    o.did.replaceChildren(...did.slice(-DID_SHOWN).map(d => {
      const img = h('img'); img.src = LOGO; img.alt = '';
      const li = line(img, didWords(st, d), d.kind === 'back' && name(d.to) ? T('{name} to {other}', {name: name(d.after), other: name(d.to)})
        : d.after ? T('After {name}', {name: name(d.after)}) : T('Before {name}', {name: name(d.before)}));
      if (d.text) li.title = d.text;
      li.dataset.did = d.kind; return li; }));
    o.did.hidden = !o.did.childElementCount;
  }
  // Every step under the map, in the order they run: its name, how it is going, how long it takes and who does it. A press opens
  // its details there. (Its name has the row to itself; who and how long are under it.)
  function drawSteps(st) {
    const o = st.ov, rows = [], live = st.data.nodes.some(n => n.kind !== 'io' && n.state !== 'planned');
    // The row of step `id` (deep: how many agents lead it, one over another).
    const add = (id, deep) => {
      const n = st.byId.get(id); if (!n || n.kind === 'io') return;
      const t = wordsOf({st}, n), li = h('li'), b = h('button'), name = h('span', 'g-name'), by = [t.who, t.machine, t.only].filter(Boolean).join(' · ');
      b.type = 'button'; b.dataset.step = id; if (deep) li.style.setProperty('--deep', deep);
      if (live) { b.append(h('i', 'g-dot p-' + n.state)); b.setAttribute('aria-label', [t.name, STATE_WORD[n.state] || n.state, t.time.word ? '' : t.time.text, by].filter(Boolean).join(', ')); }
      name.append(t.name); b.append(name);
      // (Who does it and how long it takes share a row; the time goes under it where both do not fit.)
      const under = by ? h('span', 'g-under') : b; if (by) { under.append(h('small', 'g-by', by)); b.append(under); } else name.classList.add('g-alone');
      if (t.time.text) { const time = h('small', null, t.time.text); if (t.time.since) time.dataset.sinceWords = t.time.since; under.append(time); }
      b.onclick = () => openPanel(st, id, true); li.append(b); rows.push(li);
    };
    const go = (flow, deep) => flow.forEach(it => {
      if (it.loop) return go(it.flow, deep);
      if (it.card) return add(it.card, deep);
      if (it.lead) add(it.lead, deep);
      it.parts.forEach(p => go(p.flow, deep + (it.lead ? 1 : 0)));
      if (it.join) add(it.fork, deep);
    });
    go(st.data.flow, 0);
    // (Drawn again under the person's keyboard: the row that had the focus has it still.)
    const had = o.steps.contains(document.activeElement) ? document.activeElement.dataset.step : null;
    o.steps.replaceChildren(...rows); o.steps.hidden = !rows.length || !st.panel.hidden;
    const again = had && rows.map(li => li.firstChild).find(b => b.dataset.step === had); if (again) again.focus({preventScroll: true});
  }
  // The canvas as high as its drawing, or as the column beside it when that is more (then at most SIDE_H); with the column
  // under it, as both (at most STACK_H of the column: it scrolls).
  const SIDE_H = 460, STACK_H = 280;
  function setHeight(st) {
    if (!st.canvas || !st.bounds) return;
    const o = st.ov, kids = o && !o.side.hidden ? [...o.side.children].filter(e => !e.hidden) : [];
    const side = kids.length ? kids.reduce((a, e) => a + e.offsetHeight, 0) + 12 * (kids.length - 1) + 30 : 0;
    const drawn = st.bounds.maxY - st.bounds.minY + 2, stacked = st.canvas.classList.contains('g-stack');
    st.canvas.style.setProperty('--flow-h', Math.ceil(stacked ? drawn + Math.min(STACK_H, side) : Math.max(drawn, Math.min(SIDE_H, side))) + 'px');
  }
  // The map: the whole graph drawn small (its lines, and its cards in their states' colours), the part in view outlined.
  // Drawn again with the graph (render), its outline moved with the view (apply); an export never includes it.
  const MAP_W = 184, MAP_H = 132;
  // Draws the map for the current bounds (see above) and moves its outline to the view.
  function drawMini(st) {
    const m = st.mini, b = st.bounds; if (!m) return;
    m.svg.textContent = ''; m.view = null;
    s('title', {}, m.svg).textContent = T('The whole graph; the outlined part is in view. Press or drag to move there.');
    if (!b) return;
    const bw = b.maxX - b.minX, bh = b.maxY - b.minY;
    const sc = Math.min(((st.ov.side.clientWidth || MAP_W + 28) - 28) / bw, MAP_H / bh);
    m.svg.setAttribute('viewBox', `${b.minX} ${b.minY} ${bw} ${bh}`);
    m.svg.setAttribute('width', Math.round(bw * sc)); m.svg.setAttribute('height', Math.round(bh * sc));
    for (const e of st.layers.edges.querySelectorAll('.g-fline,.g-again-line')) s('path', {class: e.getAttribute('class').replace('g-fline', 'm-line').replace('g-again-line', 'm-line'), d: e.getAttribute('d')}, m.svg);
    // (The class of what a card is part of.)
    const tone = e => [...e.classList].find(c => c.startsWith('t-')) || '';
    for (const e of st.layers.regions.querySelectorAll('.g-own-steps')) s('rect', {class: 'm-frame ' + tone(e), x: e.getAttribute('x'), y: e.getAttribute('y'), width: e.getAttribute('width'), height: e.getAttribute('height'), rx: 12}, m.svg);
    for (const e of st.layers.nodes.querySelectorAll('.g-node[data-node]:not(.g-head)')) {
      const p = st.pos.get(e.dataset.node); if (!p) continue;
      s('rect', {class: 'm-card s-' + (e.dataset.state || 'planned') + ' ' + tone(e), x: p.x, y: p.y, width: p.w, height: p.h, rx: 10}, m.svg);
    }
    m.view = s('rect', {class: 'm-view'}, m.svg);
    m.b = b; m.sc = sc;
    viewMini(st);
  }
  // Moves the map's outline to the part of the graph in view.
  function viewMini(st) {
    const m = st.mini; if (!m || !m.view || !st.bounds) return;
    const {w, h: hh} = box(st), k = st.t.k, b = m.b;
    const x0 = Math.max(b.minX, -st.t.x / k), y0 = Math.max(b.minY, -st.t.y / k);
    const x1 = Math.min(b.maxX, (w - st.t.x) / k), y1 = Math.min(b.maxY, (hh - st.t.y) / k);
    for (const [a, v] of [['x', x0], ['y', y0], ['width', Math.max(0, x1 - x0)], ['height', Math.max(0, y1 - y0)]]) m.view.setAttribute(a, v);
    // (All of it in view: nothing to outline.)
    m.view.style.display = x1 - x0 > (b.maxX - b.minX) * 0.98 && y1 - y0 > (b.maxY - b.minY) * 0.98 ? 'none' : '';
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
  // Fit: flowView's view, once something is drawn; `whole`: the whole graph however small (the button beside it);
  // `calm`: as little moved as it can.
  function fitView(st, whole, calm) { if (st.bounds) flowView(st, calm, whole); }
  // The canvas changed size (a window resized, a phone turned, the tab
  // shown): a view nobody has moved is made again for the new size, the same
  // way as before; one a person moved keeps its place within the new limits.
  function resized(st) {
    if (!st.data || !st.bounds || !box(st).real) return;
    placeOverview(st);
    // (Laid out for another width.)
    if (Math.abs(st.room - flowRoom(st)) > 1) { relayout(st); return; }
    if (!st.placed) fitView(st);
    else if (st.auto === 'fit' || st.auto === 'whole') fitView(st, st.auto === 'whole', true);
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
  // Pans just enough to bring node (or line) `id` into view.
  function ensureVisible(st, id) {
    const way = st.ways.get(id), p = way ? {x: way.x - 12, y: way.y - 12, w: 24, h: 24} : st.pos.get(id); if (!p) return;
    const {w, h: hh} = box(st), k = st.t.k, x0 = p.x * k + st.t.x, y0 = p.y * k + st.t.y, x1 = x0 + p.w * k, y1 = y0 + p.h * k;
    let dx = 0, dy = 0;
    if (x0 < 16) dx = 16 - x0; else if (x1 > w - 16) dx = w - 16 - x1;
    if (y0 < 16) dy = 16 - y0; else if (y1 > hh - 16) dy = hh - 16 - y1;
    if (dx || dy) { st.t = {k, x: st.t.x + dx, y: st.t.y + dy}; st.auto = ''; apply(st); }
  }

  // ------------------------------------------------------------ interaction
  // Wires the canvas's pointer, wheel, focus and keyboard handling: drag to pan, pinch and wheel to
  // zoom, a click or Enter opens a card's details, its own steps in its place (its small control) or the menu of a line,
  // arrow keys move between cards, + / - zoom, 0 fits, Escape closes the details or full screen.
  function interact(st) {
    const svg = st.svg, ptrs = new Map();
    let drag = null, pinch = null, moved = false, downOn = null;
    svg.addEventListener('pointerdown', ev => {
      if (ev.button !== undefined && ev.button !== 0 && ev.pointerType === 'mouse') return;
      // What the press began on: the click is for it, whatever has captured the pointer since.
      downOn = ev.target.closest ? ev.target.closest('.g-node,.g-open,.g-way') : null;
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
      press((ev.target.closest && ev.target.closest('.g-node,.g-open,.g-way')) || downOn);
    });
    // What a press on `e` (a card, the control that shows its own steps, a line) does. Returns: whether it did.
    const press = e => {
      if (!e) return false;
      if (e.dataset.open) toggleInside(st, e.dataset.open);
      else if (e.dataset.way) openMenu(st, e.dataset.way);
      else openPanel(st, e.dataset.node, true);
      return true;
    };
    svg.addEventListener('wheel', ev => {
      if (st.host.classList.contains('g-still') && !ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      const r = box(st).r;
      zoomAt(st, Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0016)), ev.clientX - r.left, ev.clientY - r.top);
    }, {passive: false});
    svg.addEventListener('focusin', ev => {
      const node = ev.target.closest && ev.target.closest('.g-node');
      if (node) { ensureVisible(st, node.dataset.node); showBack(st, node.dataset.node); }
      const way = ev.target.closest && ev.target.closest('.g-way'); if (way) ensureVisible(st, way.dataset.way);
    });
    svg.addEventListener('focusout', () => showBack(st, st.sel));
    svg.addEventListener('pointerover', ev => { const node = ev.target.closest && ev.target.closest('.g-node'); showBack(st, node ? node.dataset.node : st.sel); });
    svg.addEventListener('pointerleave', () => showBack(st, st.sel));
    st.host.addEventListener('keydown', ev => {
      if (ev.target.closest('input, textarea, select')) return;
      const inPanel = st.panel.contains(ev.target);
      if (ev.key === 'Escape') {
        if (st.menu) { ev.preventDefault(); closeMenu(st, true); }
        else if (!st.panel.hidden) { ev.preventDefault(); closePanel(st, true); }
        else if (st.host.classList.contains('g-full')) { ev.preventDefault(); setFull(st, false); }
        return;
      }
      if (inPanel) return;
      if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); zoomBy(st, 1.25); return; }
      if (ev.key === '-' || ev.key === '_') { ev.preventDefault(); zoomBy(st, 1 / 1.25); return; }
      if (ev.key === '0') { ev.preventDefault(); fitView(st); return; }
      const node = ev.target.closest && ev.target.closest('.g-node'), other = ev.target.closest && ev.target.closest('.g-open,.g-way');
      if (!node) {
        if (other && (ev.key === 'Enter' || ev.key === ' ')) { ev.preventDefault(); press(other); return; }
        if (ev.key.startsWith('Arrow') && ev.target === st.svg) { ev.preventDefault(); const f = st.svg.querySelector('.g-node'); if (f) f.focus(); }
        return;
      }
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
      st.fullBtn.querySelector('.g-long').textContent = on ? T('Exit full screen') : T('Full screen');
      st.fullBtn.title = on ? T('Back to the normal size (Escape)') : T('Show the graph over the whole window');
      st.fullBtn.setAttribute('aria-label', st.fullBtn.title);
      st.fullBtn.focus({preventScroll: true});
    }
    st.live.textContent = on ? T('Full screen. Escape returns.') : T('Normal size.');
    if (on) fitView(st);
    else if (pre) { st._preFull = null; st.t = pre.t; st.auto = pre.auto; st.placed = pre.placed; resized(st); }
    else resized(st);
  }
  // Lays the graph out again for its canvas (place), the view made again when nobody moved it.
  function relayout(st) { if (!st.data) return; place(st); if (st.placed) refit(st); else fitView(st); }
  // The graph changed shape (the side panel shown or hidden, work gone on):
  // a view nobody moved is made again the same way
  // for the new bounds; one a person moved stays where it is, within them.
  function refit(st) {
    if (!st.data || !st.bounds) return;
    if (st.auto === 'fit' || st.auto === 'whole') fitView(st, st.auto === 'whole', true);
    else apply(st);
  }

  // ---------------------------------------------------------------- on a line
  // What the person can do on the line of `way` ({after, before}: the ids of the cards it leaves and leads to), each only
  // where the page gave a way to do it (opts) and the graph's cards say it would (their "can", harness/ui/host_runs.py):
  // [{key, words, run} | {key, words, note: true}] (run() does it and says how it went, or nothing).
  function waysOn(st, way) {
    const o = st.opts, at = ids => ids.map(id => st.byId.get(id)).filter(n => n && !n.within), A = at(way.after), B = at(way.before);
    const can = (ns, what) => ns.filter(n => (n.can || []).includes(what)), step = n => n.id.replace(/^wf:/, ''), out = [];
    const preview = !!(o.preview || (st.data.run || {}).preview), ahead = B.length > 0 && B.every(n => AHEAD.includes(n.state));
    // (A plan's steps are changed by asking Haskap: the words go in its chat box, not sent.)
    const from = A.find(n => n.kind === 'agent'), to = B.find(n => n.kind === 'agent');
    if (o.addStep && ahead && (from || to) && (preview || can(A, 'add').length))
      out.push({key: 'add', words: T('Add a step here'), run: () => o.addStep({text: from ? T('Add a step after “{name}”:', {name: from.label}) + ' ' : T('Add a step before “{name}”:', {name: to.label}) + ' '})});
    const notes = can(B, 'note'), held = B.filter(n => n.held), holds = can(B, 'hold').filter(n => !n.held);
    if (o.steer && notes.length) out.push({key: 'note', note: true, words: T('Leave a note for the next step'), run: text => each(notes, n => o.steer(step(n), text))});
    if (o.hold && held.length) out.push({key: 'go', words: T('Let it go on'), run: () => each(held, n => o.hold(step(n), false))});
    else if (o.hold && holds.length) out.push({key: 'hold', words: T('Stop here and ask me'), run: () => each(holds, n => o.hold(step(n), true))});
    const back = A.find(n => n.back);
    if (o.goBack && back) out.push({key: 'back', words: T('Send it back'), run: () => o.goBack(back.back)});
    return out;
  }
  // Does fn for each of `list`, one after another. Returns: the last answer, or the first that is an error.
  async function each(list, fn) { let r; for (const x of list) { r = await fn(x); if (r && r.error) break; } return r; }
  // Opens the menu of the line `id` beside its plus: what can be done there. The first of it has the focus; Escape and a
  // press elsewhere close it, and the focus goes back to the plus.
  function openMenu(st, id) {
    closeMenu(st);
    const way = st.ways.get(id), items = way ? waysOn(st, way) : []; if (!items.length) return;
    const m = h('div', 'g-menu'), said = document.getElementById(domId(st, 'way-' + id)); m.dataset.part = 'graph-menu';
    // A line of the menu that says something, in place of what was there.
    const tell = words => { m.setAttribute('role', 'group'); const p = h('p', null, words); p.setAttribute('role', 'status'); m.replaceChildren(p); placeMenu(st); st.live.textContent = words; };
    // Does item x (with the note's words) and says what came of it; the graph is read again.
    const act = async (x, text) => {
      if (x.key === 'add' || x.key === 'back') { closeMenu(st, x.key === 'back'); x.run(); return; }
      m.setAttribute('aria-busy', 'true'); for (const b of m.querySelectorAll('button,textarea')) b.disabled = true;
      let r; try { r = await x.run(text); } catch (e) { r = {error: String((e && e.message) || e)}; }
      m.removeAttribute('aria-busy');
      if (r && r.error) tell(r.error); else if (x.key === 'note' && r && r.words) tell(r.words); else closeMenu(st, true);
      if (typeof st.source === 'string') fetchGraph(st);
    };
    m.setAttribute('role', 'menu'); m.setAttribute('aria-label', said ? said.getAttribute('aria-label') : '');
    for (const x of items) {
      const b = h('button', null, x.words); b.type = 'button'; b.setAttribute('role', 'menuitem'); b.dataset.do = x.key; b.tabIndex = -1;
      b.onclick = () => { if (x.note) noteForm(st, m, text => act(x, text)); else act(x); };
      m.append(b);
    }
    m.addEventListener('keydown', ev => {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); closeMenu(st, true); return; }
      const all = [...m.querySelectorAll('[role=menuitem]')], i = all.indexOf(document.activeElement); if (i < 0) return;
      const to = {ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1}[ev.key];
      if (to !== undefined) { ev.preventDefault(); ev.stopPropagation(); all[(to + all.length) % all.length].focus(); }
      else if (ev.key === 'Tab') closeMenu(st, true);
    });
    st.menu = {el: m, id, off: ev => { if (!m.contains(ev.target) && !(ev.target.closest && ev.target.closest('.g-way.g-on'))) closeMenu(st); }};
    st.host.append(m); document.addEventListener('pointerdown', st.menu.off, true);
    markWay(st); placeMenu(st); m.querySelector('[role=menuitem]').focus({preventScroll: true});
  }
  // A note's box in menu m, in place of what it offered; send(text) sends it.
  function noteForm(st, m, send) {
    const f = h('form'), box = h('textarea'), label = h('label', null, T('Your note for the next step')), b = h('button', 'primary small', T('Leave it')); b.type = 'submit';
    box.id = st.pfx + 'graph-note'; box.rows = 3; box.maxLength = 4000; label.htmlFor = box.id;
    f.append(label, box, b);
    f.onsubmit = ev => { ev.preventDefault(); const text = box.value.trim(); if (text) send(text); else box.focus(); };
    box.addEventListener('keydown', ev => { if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); f.requestSubmit(); } });
    m.setAttribute('role', 'group'); m.replaceChildren(f); placeMenu(st); box.focus({preventScroll: true});
  }
  // The open menu under its line's plus (over it where there is no room), inside the graph; closed when that line is gone.
  function placeMenu(st) {
    if (!st.menu) return;
    const way = st.ways.get(st.menu.id), m = st.menu.el; if (!way) { closeMenu(st); return; }
    const H = st.host.getBoundingClientRect(), {r} = box(st), k = st.t.k, x = way.x * k + st.t.x + r.left - H.left, y = way.y * k + st.t.y + r.top - H.top;
    const w = m.offsetWidth, hh = m.offsetHeight, up = y + 16 + hh > H.height && y - 16 - hh >= 0;
    m.style.left = Math.max(4, Math.min(H.width - w - 4, x - w / 2)) + 'px'; m.style.top = (up ? y - 16 - hh : y + 16) + 'px';
  }
  // Keeps the plus of the line whose menu is open shown (drawn again too).
  function markWay(st) {
    for (const g of st.layers.nodes.querySelectorAll('.g-way')) { const on = !!st.menu && g.dataset.way === st.menu.id; g.classList.toggle('g-on', on); g.querySelector('.g-plus').setAttribute('aria-expanded', String(on)); }
  }
  // Closes the open menu; back: the focus goes to its line's plus.
  function closeMenu(st, back) {
    const m = st.menu; if (!m) return;
    st.menu = null; document.removeEventListener('pointerdown', m.off, true); m.el.remove(); markWay(st);
    const plus = back && document.getElementById(domId(st, 'way-' + m.id)); if (plus) plus.focus({preventScroll: true});
  }
  // Shows node id's own steps in its card's place, or puts them away again.
  function toggleInside(st, id) {
    const n = st.byId.get(id); if (!n) return;
    const on = !st.opened.has(id); if (on) st.opened.add(id); else st.opened.delete(id);
    if (st.sel && (st.byId.get(st.sel) || {}).within === id) closePanel(st, false);
    relayout(st);
    const e = document.getElementById(domId(st, id) + '-open'); if (e) e.focus({preventScroll: true});
    ensureVisible(st, id); if (on && st.auto === '') st.auto = 'fit';
    st.live.textContent = on ? T('The steps of {name} are shown.', {name: n.label}) : T('The steps of {name} are put away.', {name: n.label});
  }

  // ---------------------------------------------------------------- details
  // A run's step state as its details say it now.
  const NOW_WORD = {working: T('Running'), planned: T('Not started yet'), completed: T('Finished'), waiting: T('Waiting'),
    not_reached: T('Not reached'), not_seen: T('Not seen'), failed: T('Failed'), stopped: T('Stopped'), paused: T('Paused')};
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
  // The facts of a step that its card leaves to its details: the entry doing it, unmodified (its version and
  // licence), that entry's own steps and where each stands, when it runs, and what it goes back to.
  function flowFacts(st, n, fact) {
    if (n.credit) fact(T('Entry'), n.credit, 'graph-credit');
    if (n.only && !n.condition) fact(T('Runs'), n.only, 'graph-condition');
    if ((n.own || []).length) {
      const ul = h('ul', 'g-own');
      for (const x of n.own) { const li = h('li'), said = h('span', null, x.label); li.dataset.own = x.id; li.dataset.state = x.state; li.title = STATE_WORD[x.state] || x.state;
        if (x.line) said.append(quiet(' · ' + x.line)); li.append(stateIcon(x.state), said); ul.append(li); }
      fact(n.id === 'haskap:checks' ? T('Haskap’s checks') : T('Steps'), ul, 'graph-own');
    }
    for (const [k, word, part] of [['goes_on', T('Goes on to'), 'graph-goes-on'], ['goes_back', T('Goes back to'), 'graph-goes-back']]) for (const x of n[k] || []) {
      const to = st.byId.get(x.to), dd = h('span', null, to ? to.label : ''); if (x.words) dd.append(quiet(' · ' + x.words));
      fact(word, dd, part);
    }
  }
  // Opens (or redraws) the details panel for node id: its state, note, facts (a run's step's own,
  //   or its agent; assignment, takes, result, outcome, repeats, rule) and a run's step's buttons.
  //   Closes the panel when the node is gone.
  // Inputs: user is true when a person opened it: the card is brought into view, the close button
  //   focused and the live region says it.
  // Side effects: selects the card.
  function openPanel(st, id, user) {
    const n = st.byId && st.byId.get(id);
    if (!n) { closePanel(st, false); return; }
    const was = st.sel; st.sel = id;
    for (const e of st.layers.nodes.querySelectorAll('.g-sel')) e.classList.remove('g-sel');
    const ne = document.getElementById(domId(st, id)); if (ne) ne.classList.add('g-sel');
    const p = st.panel, scroll = was === id ? st.ov.side.scrollTop : 0;
    p.textContent = '';
    p.dataset.node = id;
    const close = h('button', 'g-close', '×'); close.type = 'button'; close.setAttribute('aria-label', T('Close details')); close.id = st.pfx + 'graph-details-close';
    close.onclick = () => closePanel(st, true);
    const h3 = h('h3'); const dot = h('span', 'g-dot p-' + n.state + (n.state === 'refused' ? ' st-blocked' : '')); h3.append(dot, document.createTextNode(n.label));
    p.append(close, h3);
    const word = STATE_WORD[n.state] || n.state;
    p.append(h('div', 'g-sub', [word, n.round > 1 ? T('Round {n}', {n: n.round}) : '', n.who, n.mark].filter(Boolean).join(' · ')));
    if (n.line && n.line !== n.who) p.append(h('div', 'g-sub', n.line));
    if (n.detail && n.detail !== n.assignment) { const tone = ['failed', 'blocked'].includes(n.state) ? 't-err' : ['paused', 'waiting', 'stopped', 'queued', 'interrupted', 'refused'].includes(n.state) ? 't-warn' : '';
      const d = h('div', 'g-note ' + tone, n.detail); d.dataset.part = 'graph-detail-note'; p.append(d); }
    const dl = h('dl');
    // Appends a dt/dd pair (text or a node) unless v is empty; returns the dd, or null.
    const fact = (k, v, part) => { if (v == null || v === '') return null; const dd = h('dd'); if (v instanceof Node) dd.append(v); else dd.textContent = v;
      if (part) dd.dataset.part = part; dl.append(h('dt', null, k), dd); return dd; };
    // Who runs this step: an agent card's own name, when its details name none (an entry is named above, with
    // its credit below).
    // (An attempt's agent is its card's name; a step two agents try has none of its own.)
    const at = n.attempt, runsWho = n.race ? '' : at ? n.label : n.kind === 'agent' && !n.credit ? n.who || n.label : '';
    // A run's step (harness/ui/step_details.py): Now, Runs on, Agent, Model, Spent, Using, Takes and
    // Makes first, read again on every poll; the facts below that would repeat one are left out.
    const s = n.details;
    if (s) stepFacts(s, n, runsWho, fact);
    else if (runsWho) fact(T('Agent'), runsWho, 'graph-step-agent');
    if (n.assignment) fact(T('Assignment'), n.assignment, 'graph-assignment');
    // A planned task's decision: its reasons to stop, one a line (harness/ui/plan_graph.py stops).
    if ((n.stops || []).length) { const ul = h('ul', 'g-stops'); for (const k of n.stops) ul.append(h('li', null, k)); fact(T('Stop if'), ul, 'graph-stops'); }
    if (!s && (n.takes || []).length) fact(T('Takes'), n.takes.join('; '), 'graph-takes');
    // One of two attempts at a step (harness/ui/race_view.py): what the checks said of it and the files it changed;
    // and on their step, why one's work went on.
    if (n.race && n.race.words) fact(T('Why'), n.race.words, 'graph-attempt-why');
    if (at) {
      const ul = (rows, line) => { const e = h('ul', 'g-stops'); for (const r of rows) e.append(h('li', null, line(r))); return e; };
      if ((at.checks || []).length) fact(T('Haskap’s checks'), ul(at.checks, c => c.name + ': ' + c.words), 'graph-attempt-checks');
      if ((at.files || []).length) fact(T('Files it changed'), ul([...at.files, ...(at.more_files ? [T('and {n} more', {n: at.more_files})] : [])], f => f), 'graph-attempt-files');
    }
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
    flowFacts(st, n, fact);
    p.append(dl);
    // A run's step: watch what it does in Activity, or ask Haskap about it (the page's own
    // handlers, opts.watchStep and opts.askAbout: the question is put in its chat box, not sent).
    // One that finished, on a run that is not at work, can be gone back to (n.back: the step; opts.goBack).
    if (s && (st.opts.watchStep || st.opts.askAbout) || n.back && st.opts.goBack || at && at.patch && st.opts.seeAttempt) {
      const acts = h('div', 'g-step-acts'); acts.dataset.part = 'graph-step-actions';
      const about = s ? {node: s.node, name: s.name, card: id} : {node: n.back, name: n.label, card: id};
      for (const [k, words, fn] of [['watch', T('Watch its output'), s && st.opts.watchStep],
        ['take', T('Take this one instead'), at && at.take && st.opts.takeAttempt && (() => st.opts.takeAttempt(at))],
        ['changes', T('See what it changed'), at && at.patch && st.opts.seeAttempt && (() => st.opts.seeAttempt(at))],
        ['ask', T('Ask Haskap about it'), s && st.opts.askAbout], ['back', T('Go back to here'), n.back && st.opts.goBack && (() => st.opts.goBack(n.back))]]) {
        if (typeof fn !== 'function') continue;
        const b = h('button', 'ghost small', words); b.type = 'button'; b.id = st.pfx + 'graph-step-' + k; b.dataset.part = 'graph-step-' + k;
        b.onclick = () => fn(k === 'ask' ? Object.assign({text: T('Tell me about the {name} step', {name: s.name})}, about) : about);
        acts.append(b);
      }
      p.append(acts);
    }
    p.hidden = false; st.ov.steps.hidden = true;
    if (user && st.ov.side.hidden) relayout(st);
    const side = st.ov.side;
    if (user) requestAnimationFrame(() => { side.scrollTop = p.offsetTop - 12; }); else side.scrollTop = scroll;
    showBack(st, id);
    if (user) { ensureVisible(st, id); close.focus({preventScroll: true}); st.live.textContent = n.label + ': ' + word; }
  }
  // Hides the details, with the column they stand in where the person had put it away; closed by the person (`user`),
  // the focus goes back to the card.
  function closePanel(st, user) {
    const id = st.sel;
    st.panel.hidden = true; st.ov.steps.hidden = !st.ov.steps.childElementCount; st.sel = ''; showBack(st, '');
    for (const e of st.layers.nodes.querySelectorAll('.g-sel')) e.classList.remove('g-sel');
    if (user && !overviewOn) relayout(st);
    if (user && id) { const e = document.getElementById(domId(st, id)); if (e) e.focus({preventScroll: true}); }
  }
  // Every second while the graph is visible: the running times on the cards and in the details panel, counted on, and
  // the bars of the steps at work; a graph whose page took another font, or got one it was waiting for, is measured again.
  function ticks(st) {
    if (!st.host.isConnected) { if (++st.offTicks > 10) stopTimers(st); return; }
    st.offTicks = 0;
    if (!visible(st)) return;
    for (const e of st.host.querySelectorAll('[data-since-words]')) e.textContent = durWords((Date.now() - Date.parse(e.dataset.sinceWords)) / 1000);
    for (const g of st.layers.nodes.querySelectorAll('.g-node.s-working')) {
      const n = st.byId.get(g.dataset.node), far = n && progress(n), [all, on] = g.querySelectorAll('.g-prog'); if (far == null || !on) continue;
      const w = all.width.baseVal.value * far; if (getComputedStyle(st.host).direction === 'rtl') on.setAttribute('x', all.x.baseVal.value + all.width.baseVal.value - w); on.setAttribute('width', w);
    }
    if (st.data && st.font && (st.stale || getComputedStyle(document.body).fontFamily !== st.font)) { st.stale = false; relayout(st); }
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
    // (lines, frames, what Haskap did): the export keeps every marking the page
    // shows. (The graph's own colours, TINTS, are said on the svg, as on the page's .g-host.)
    const own = ((document.getElementById('graph-style') || {}).textContent || '') + '\n'
      + ((document.getElementById('graph-exec-style') || {}).textContent || '') + '\n'
      + ((document.getElementById('graph-proc-style') || {}).textContent || '');
    const cs = getComputedStyle(st.host), mine = new Set([...TINTS.matchAll(/(--[\w-]+):/g)].map(m => m[1]));
    const vars = new Set([...own.matchAll(/var\((--[\w-]+)[,)]/g)].map(m => m[1]).filter(v => !mine.has(v)));
    const page = getComputedStyle(document.documentElement);
    const vals = o.page ? Object.fromEntries([...vars].map(v => [v, page.getPropertyValue(v).trim()])) : lightValues([...vars]);
    const decl = [...vars].map(v => v + ':' + (vals[v] || 'initial')).join(';');
    const family = fontFamily || cs.fontFamily, corners = document.documentElement.dataset.corners;
    const fonts = await embeddedFonts(o.page ? family.split(',')[0].replace(/["']/g, '').trim() || '-' : '');
    return fonts + '\nsvg{' + decl + ';' + TINTS + ';color-scheme:' + (o.page && o.dark ? 'dark' : 'light') + ';font-family:' + family + '}\n' + own
      + '\n*{animation:none!important;transition:none!important}.g-focus{display:none}svg text{unicode-bidi:plaintext}'
      + (corners === 'sharp' ? 'rect{rx:0;ry:0}' : corners === 'slight' ? 'rect{rx:3px;ry:3px}' : '');
  }
  // Puts Haskap's mark itself into svg (an exported picture fetches nothing) in place of its address.
  async function inlineLogo(svg) {
    const all = [...svg.querySelectorAll('image')]; if (!all.length) return;
    let url = ''; try { url = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(await (await fetch(LOGO, {cache: 'force-cache'})).text()); } catch (e) { /* the tag's words say it */ }
    for (const e of all) if (url) e.setAttribute('href', url); else e.remove();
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
  // The export's own key, under the graph: each state the file draws (as its card shows it) and how its steps connect,
  // which the page says beside the drawing. Extends `b` to hold it.
  // Returns: {states, words, regions}, or null when there is nothing to say.
  function exportKey(ex, b) {
    const shown = new Set([...ex.layers.nodes.querySelectorAll('.g-node')].map(e => e.dataset.state));
    const states = KEY_STATES.filter(k => shown.has(k)), links = regionsOf(ex).filter(r => r.kind !== 'own');
    if (!states.length && !links.length) return null;
    const g = s('g', {class: 'g-xkey'}, ex.vp), x0 = b.minX, inset = 40, room = Math.max(b.maxX - b.minX, 560);
    let x = x0 + inset, y = b.maxY + 34, right = b.maxX;
    s('text', {class: 'g-xkt', x: x0, y: y + 4}, g).textContent = T('Key');
    // Places a key entry w wide on the current line (wrapping to the next) and returns its x.
    const place = w => { if (x + w > x0 + room && x > x0 + inset) { x = x0 + inset; y += 22; }
      const at = x; x += w + 18; right = Math.max(right, at + w); return at; };
    for (const key of states) {
      const word = STATE_WORD[key], at = place(24 + textW(word, 11, 400));
      const gg = s('g', {class: 'g-node s-' + key}, g); gg.dataset.k = key;
      if (UNMARKED.includes(key)) s('rect', {class: 'g-card', x: at, y: y - 6, width: 18, height: 12, rx: 3}, gg); else stateMark(gg, key, at + 9, y);
      s('text', {class: 'g-xkw', x: at + 24, y: y + 4}, g).textContent = word;
    }
    for (const r of links) {
      const lines = linesOf({last: true}, r.title, 11, 400, room - inset - 24), at = place(24 + Math.max(...lines.map(l => textW(l, 11, 400))));
      s('path', {class: 'g-xlink t-' + r.kind, d: LINKS[r.kind], transform: `translate(${at},${y - 8})`}, g);
      lines.forEach((l, i) => { s('text', {class: 'g-xkw', x: at + 24, y: y + 4 + i * 14}, g).textContent = l; });
      if (lines.length > 1) { y += (lines.length - 1) * 14; }
    }
    b.maxY = y + 12; b.maxX = Math.max(b.maxX, right);
    return {states, words: states.map(x => STATE_WORD[x]), regions: links.map(r => [r.kind, r.title])};
  }
  // Draws the complete graph for an export into a new SVG element, at a page's width with every word whole; with withKey, the file's own key under it.
  // Its viewBox is its bounds with a margin.
  // Returns: {svg, ex (the drawing's state), b (its bounds), key, uw, uh, x0, y0}.
  function exportDrawing(st, withKey) {
    const ex = {data: st.data, byId: st.byId, pfx: 'x-' + st.pfx, sel: '', opts: {}, pos: new Map(), opened: new Set(), still: true};
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('xmlns', SVG);
    ex.svg = svg; ex.vp = canvasLayers(ex, svg);
    render(ex);
    const b = Object.assign({}, ex.bounds), key = withKey ? exportKey(ex, b) : null;
    const uw = b.maxX - b.minX + 2 * XMARGIN, uh = b.maxY - b.minY + 2 * XMARGIN;
    const x0 = b.minX - XMARGIN, y0 = b.minY - XMARGIN;
    svg.setAttribute('viewBox', `${x0} ${y0} ${uw} ${uh}`);
    return {svg, ex, b, key, uw, uh, x0, y0};
  }
  // The whole graph as an SVG picture for the voice call's slides (page/voice_call.js): drawn as
  // the export draws it (every word whole, no key), in the page's own colours
  // (its theme, o.dark saying which) and font, on no ground (the slide's), a unit a pixel. Its
  // nodes' boxes are measured as drawn, so ink can be laid out on them.
  // Returns: {svg (its text), width, height, boxes: {node id: [x, y, w, h]}}, or null
  //   when nothing is drawn yet.
  async function exportSvg(st, o) {
    o = o || {};
    if (!st.data || !st.bounds) return null;
    const {svg, ex, uw, uh} = exportDrawing(st, false); await inlineLogo(svg);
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
      const {svg, ex, b, key, uw, uh, x0, y0} = exportDrawing(st, true); await inlineLogo(svg);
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
        // The key drawn under the graph: its states and its regions, with their words.
        key: key || {states: [], regions: []},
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
      if (!st.exportNote) { st.exportNote = h('div', 'g-exported'); st.exportNote.dataset.part = 'graph-exported'; st.canvas.after(st.exportNote); }
      st.exportNote.textContent = said; st.live.textContent = said;
      return Object.assign({blob: file}, meta);
    } catch (e) {
      const said = T('The graph could not be exported here.');
      if (!st.exportNote) { st.exportNote = h('div', 'g-exported'); st.canvas.after(st.exportNote); }
      st.exportNote.textContent = said; st.live.textContent = said;
      return null;
    } finally { st.exportBusy = false; controls(st); }
  }

  // What is drawn (view, selection, limits, positions, regions, what can be done on its lines), for tests, Troubleshooting and the voice
  // call (its bounds: drawn).
  function stateOf(st) {
    const L = limits(st);
    return {t: {...st.t}, sel: st.sel, version: st.version,
      limits: L ? {kMin: L.kMin, kMax: L.kMax, kFit: L.kFit, kFill: L.kFill, margin: MARGIN} : null, bounds: st.bounds ? {...st.bounds} : null,
      view: (() => { const r = box(st); return [r.w, r.h]; })(), fit: st.host.dataset.fit || '',
      pos: Object.fromEntries([...st.pos].map(([k, v]) => [k, [Math.round(v.x), Math.round(v.y)]])),
      size: Object.fromEntries([...st.pos].map(([k, v]) => [k, [v.w, v.h]])),
      regions: st.regions.map(r => ({...r})), ways: [...st.ways.values()].map(w => ({id: w.id, x: w.x, y: w.y, can: waysOn(st, w).map(x => x.key)})), down: !!st.down, room: st.room};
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
