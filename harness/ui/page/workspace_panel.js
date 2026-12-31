// harness/ui/page/workspace_panel.js
// Purpose: The Workspace button in the page's top bar and the one panel it opens beside the chat (a
//   full-screen sheet at phone width). The button is there for as long as a conversation with Haskap
//   is open, the empty one too, and on a run's own page. With no run it is "Workspace", with
//   "working" while a turn runs and "14 files" once Haskap's workspace (harness.haskap_agents.workspace)
//   has files, tinted briefly when there are more. With a run it keeps its name and says how the run is
//   doing, with the state's own mark (page/status.js) and what it spent of its limit: "Workspace ·
//   Running 4 of 8 · $1.84 of $5.00", "Needs you", "Paused", "Run failed", "Run done 2 files"; Stop is
//   beside it while the run can be stopped. At phone width it is the mark and the count, with the
//   state's words only when it needs you or failed.
//   The panel has a tab for each question. Workflow, with a run only: where it is, with Pause, Resume and
//   Stop, and its steps or their graph (page/conversation_run.js). Deliverables: what each step made and
//   what is still to come (page/deliverables_panel.js), then, folded, Haskap's notes: the files it keeps
//   for itself, by folder, newest first, each marked New, Changed or Deleted by what Haskap did, with its
//   kind, size and age, Open in the page's own viewers (page/results.js resultViewer), Download and Delete.
//   With a plan and no run yet, Plan: the workflow as it is now, as its card has it: its graph
//   (page/plan.js hostWorkflowGraphInto) or its text (page/workflow_view.js), then the plan's versions, newest first, each with what it
//   changed and Open in chat, which opens its card there; once a run is there they are at the end of Workflow.
//   With no run that tab is Haskap's notes alone. Activity: what happened, from the first message through
//   the run, with the commands that were run as one of its filters (page/activity_panel.js). Changes: what
//   changed in the code (page/changes_panel.js). Haskap's work in its workspace is also a quiet one-line note among the
//   messages ("Extracted budget.zip · 14 files") where a turn has no Timeline.
// Used by: index.html (render: wsHeader, wsLeave); page/new_planner.js (npMessage: wsNote;
//   renderAgentConversation's draw: wsDraw; the Timeline's chips and terminals: wsOpen);
//   page/conversation_run.js (crDraw, crRun, crOpenPanel: wsRun, wsRunRead, wsEarlier, wsOpen);
//   page/entry_run.js (renderEntryRun: wsRun); page/voice_call.js (wsOpen). Reads GET
//   /api/agents/c/<id>/workspace and its file, and POSTs its delete (harness.ui.workspace_routes).

const WS_CSS = `
.hdr .ws-open{display:inline-flex;align-items:center;gap:7px;white-space:nowrap;min-height:32px}
.hdr .ws-open[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent-ring);color:var(--ink)}
.hdr .ws-open[data-tone=wait]{border-color:var(--st-waiting);background:color-mix(in srgb,var(--st-waiting) 14%,var(--raised));color:var(--ink)}
.hdr .ws-open[data-tone=bad]{border-color:color-mix(in srgb,var(--st-failed) 55%,var(--line));background:color-mix(in srgb,var(--st-failed) 12%,var(--raised));color:var(--ink)}
.ws-open .ws-icon{width:15px;height:15px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linejoin:round}
.ws-open .ws-mk{display:inline-flex}.hdr .ws-open .ws-mk .st-ic{width:16px;height:16px}
.ws-open .ws-live{display:inline-flex;align-items:center;gap:5px;color:var(--link)}
.ws-open .ws-live .ui-twin-mini{width:14px;height:14px}.ws-open .ws-live .ui-twin-mini .ui-arc-a{width:14px;height:14px}.ws-open .ws-live .ui-twin-mini .ui-arc-b{width:9px;height:9px}
.ws-open .ws-sep{color:var(--dim)}.ws-open .ws-state,.ws-open .ws-word{font-weight:inherit}
.ws-open .ws-of{color:var(--dim);font-weight:400;font-variant-numeric:tabular-nums}
.ws-open .ws-count{padding:0 8px;border:1px solid var(--line);border-radius:min(999px,var(--r-cap));background:var(--panel);color:var(--dim);font-size:12px;line-height:18px;transition:background .5s ease,color .5s ease,border-color .5s ease}
.ws-open .ws-count[data-up]{background:color-mix(in srgb,var(--berry) 28%,var(--panel));border-color:color-mix(in srgb,var(--berry) 45%,var(--line));color:var(--ink);transition:none}
.ws-open [hidden],.hdr .ws-stop[hidden]{display:none}.ws-open .ws-cost{color:var(--dim);font-weight:400;font-variant-numeric:tabular-nums}
.hdr .ws-stop{min-height:32px;flex:none}
/* Beside the open panel there is little room, and Workflow says what it spent and has its own Stop. */
.main.cr-open .ws-open .ws-cost,.main:has(> .cr-side[data-tab=workflow]) .hdr .ws-stop{display:none}
.cr-side .add,.cr-side .del{direction:ltr;unicode-bidi:isolate}
/* The bar is a row of its own above the conversation there (title_gutter.js lets a page without it
   run to the top), so the button covers nothing of what scrolls; beside an open panel, not under it. */
@media (min-width:861px){.main.gutter-title:has(> .hdr > :where(#hdrright) > .ws-open) > .hdr{position:relative}}
.main.cr-open{padding-inline-end:var(--cr-w)}
/* (The chat beside it is narrow: its margins are a phone's, so its words and its box keep the room.) */
@media (min-width:861px){.main.cr-open .thread,.main.cr-open .composer{padding-inline:20px}.main.cr-open .er-page > .composer{padding-inline:0}}
.cr-side{--cr-pad:14px;position:absolute;top:0;inset-inline-end:0;bottom:0;width:var(--cr-w);box-sizing:border-box;display:flex;flex-direction:column;
  background:var(--bg);border-inline-start:1px solid var(--line);z-index:30;min-width:0}
.cr-side-head{display:flex;align-items:stretch;gap:8px;padding:0 var(--cr-pad);border-bottom:1px solid var(--line-soft)}
.cr-side-head .er-tabs{flex:1;min-width:0;gap:4px;margin-inline-start:-9px}.cr-side-head .er-tab{padding:0 9px;min-height:50px;font-size:13.5px}
.cr-side-head .ws-x{width:36px;min-height:36px;padding:0;display:grid;place-items:center;flex:none;align-self:center;border-color:transparent;background:none}.ws-x svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round}
.cr-side-body{flex:1;min-height:0;overflow:auto;padding:14px var(--cr-pad) 76px;display:grid;align-content:start;gap:12px;font-size:14px}
.cr-side-body > section{display:grid;gap:14px;min-width:0}.cr-side-body > section[hidden]{display:none}
:root{--cr-w:clamp(360px,40vw,620px)}
/* On the bar's other side, with its button. */
@media (min-width:861px){html[data-workspace-side=left] .main.cr-open{padding-inline:var(--cr-w) 0}
html[data-workspace-side=left] .cr-side{inset-inline:0 auto;border-inline-start:0;border-inline-end:1px solid var(--line)}html[data-workspace-side=left] .ws-grip{inset-inline:auto -6px}}
/* Its edge, dragged to make it wider or narrower. */
.ws-grip{position:absolute;top:0;bottom:0;inset-inline-start:-6px;width:12px;cursor:ew-resize;touch-action:none;display:grid;place-items:center;z-index:3}
.ws-grip::before{content:"";width:4px;height:44px;border-radius:min(2px,var(--r-cap));background:var(--line);transition:background .15s,height .15s}
.ws-grip:hover::before,.ws-grip:focus-visible::before,.ws-grip[data-on]::before{background:var(--accent);height:72px}.ws-grip:focus-visible{outline:none}
body.ws-sizing,body.ws-sizing *{cursor:ew-resize;user-select:none}
@media (max-width:860px){.ws-grip{display:none}.main.cr-open{padding-inline-end:0}.cr-side{position:fixed;inset:0;width:auto;z-index:80;border-inline-start:0}}
/* A quiet note, as every note of the chat (new_planner.js .np-quiet). */
.ws-note{margin:0;text-align:center;color:var(--dim);font-size:12.5px;line-height:1.5;overflow-wrap:anywhere}
.ws-note[data-ok=false]{color:var(--st-failed)}
/* One list of the panel: a heading with how many, then rows in one box. */
.ws-sec{display:grid;gap:8px;min-width:0}.ws-sec[hidden]{display:none}
.ws-h{margin:0;font-size:13.5px;font-weight:600;display:flex;align-items:baseline;gap:8px}.ws-h span{color:var(--dim);font-weight:400}
.ws-fold{display:flex;align-items:center;gap:10px}.ws-fold .ws-h{flex:1;min-width:0}
[data-part=ws-own][data-fold]{border-top:1px solid var(--line-soft);padding-top:14px}.ws-list[hidden]{display:none}
.ws-fold-head{display:flex;align-items:center;justify-content:flex-start;gap:8px;width:100%;min-height:28px;padding:2px 0;border:0;background:none;color:inherit;font:inherit;text-align:start;cursor:pointer;scroll-margin-top:50px}.ws-fold-head:hover{background:none}.ws-fold-head:hover b{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--dim)}
.ws-fold-head > :not(b){flex:none}.ws-fold-head b{min-width:0}
.ws-fold-head .ws-fold-n{margin-inline-start:auto;white-space:nowrap;font-size:12.5px;font-variant-numeric:tabular-nums}.ws-fold-all{flex:none;white-space:nowrap}
/* What a long tab holds, with Expand all, stays in view above it. */
.ws-bar{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;position:sticky;top:-14px;z-index:2;margin:-14px 0 0;padding:14px 0 8px;background:var(--bg)}.ws-bar .ws-fold-all{margin-inline-start:auto}
.ws-facts{margin:0;color:var(--dim);font-size:13px}.ws-facts:empty{display:none}
.ws-list{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));background:var(--raised);overflow:hidden}
.ws-list:empty{display:none}
.ws-list > * + *{border-top:1px solid var(--line-soft)}
.ws-folder{font-size:12.5px;color:var(--dim);margin:0;padding:6px 12px;font-family:var(--mono);overflow-wrap:anywhere;background:var(--panel)}
.ws-row{display:grid;grid-template-columns:34px minmax(0,1fr) auto;gap:2px 12px;align-items:center;padding:10px 12px}
.ws-row > .ws-ic{grid-row:1 / span 2;width:34px;height:34px;border-radius:min(9px,var(--r-cap));background:var(--panel);display:grid;place-items:center;color:var(--dim)}
.ws-ic svg,.ws-ib svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.ws-name{font-size:14px;overflow-wrap:anywhere;min-width:0}
.ws-mark{display:inline-flex;align-items:center;margin-inline-start:6px;padding:0 7px;border-radius:min(999px,var(--r-cap));border:1px solid var(--line);font-size:11.5px;line-height:18px;background:var(--panel);color:var(--dim);vertical-align:1px}
.ws-mark[data-tone=new]{color:var(--st-completed);border-color:color-mix(in srgb,var(--st-completed) 45%,var(--line))}
.ws-mark[data-tone=changed]{color:var(--link);border-color:var(--accent-ring)}
.ws-mark[data-tone=deleted]{color:var(--st-failed)}
.ws-meta{grid-column:2;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.ws-acts{grid-column:3;grid-row:1 / span 2;display:flex;gap:4px;justify-content:flex-end;align-items:center}
.ws-acts button{min-height:32px}.ws-ib{display:inline-grid;place-items:center;min-width:34px;padding:0 8px}
.ws-view{grid-column:1 / -1;min-width:0;margin-top:8px}
.ws-view .res-card{border:0;padding:0;background:none}
.ws-empty,.ws-gone{color:var(--dim);font-size:12.5px;margin:0;padding:8px 12px;overflow-wrap:anywhere}
@media (max-width:620px){.hdr .ws-open{min-width:44px;min-height:44px;padding:0 10px;justify-content:center;gap:6px}.ws-open .ws-icon,.hdr .ws-open .ws-mk .st-ic{width:18px;height:18px}
  .ws-open .ws-word,.ws-open .ws-sep,.ws-open[data-state] .ws-icon,.ws-open:not([data-tone]) .ws-state,.ws-open .ws-count-word,.ws-open .ws-live-word,.ws-open .ws-cost{display:none}.hdr .ws-stop{min-height:44px}
  /* (The five tabs on one line, the rest a swipe away in a longer language.) */
  .cr-side{--cr-pad:10px}.cr-side-head{gap:6px}.cr-side-head .er-tabs{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;gap:0;margin-inline-start:-5px}.cr-side-head .er-tab{padding:0 5px;font-size:12.5px;min-height:40px}.cr-side-head .ws-x{width:40px;min-height:44px}.ws-open .ws-count{padding:0 6px}.ws-acts button{min-height:40px;min-width:40px}}
.ws-plan{display:grid;gap:12px;min-width:0}.ws-plan h3{margin:0;font-size:14px;font-weight:600;overflow-wrap:anywhere}
.ws-plan > ol{list-style:none;margin:0;padding:0;display:grid;gap:14px}.ws-plan > ol > li{display:grid;gap:4px;min-width:0;padding-inline-start:12px;border-inline-start:2px solid var(--line);overflow-wrap:anywhere}
.ws-plan > ol > li[data-now]{border-color:var(--accent)}.ws-plan-top{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 8px}.ws-plan-top button{margin-inline-start:auto}
.ws-plan-flow{min-width:0;margin-bottom:14px}
.ws-plan-what{margin:0;padding:0;list-style:none;font-size:13px;color:var(--dim)}
.cr-progress ~ .ws-plan{border-top:1px solid var(--line-soft);padding-top:14px}
`;
(() => { const s = document.createElement('style'); s.id = 'workspace-panel-css'; s.textContent = WS_CSS; document.head.append(s); })();

// What the page is about: {cid (its conversation, '' on a run's own page), v (the conversation's last
// view), run (its run's crRun, or null), earlier (an earlier run's, shown in the panel instead), fresh
// (whether a panel named by the address is still to be opened)}.
const wsNow = {cid: '', v: {}, run: null, earlier: null, fresh: true};
// The open panel: {side, tabs, body, parts (each tab's section), tab, opened (the workspace file open in
// a viewer), list, facts, sig, count}; null while closed.
let wsPanel = null;
// The tab the panel opens on, as the person left it ('': Workflow with a run, Plan with a plan, else Activity).
let wsTab = '';
// Whether Haskap's notes are open under a run's deliverables, as the person left them.
let wsNotes = false;
const WS_TABS = [['workflow', T('Workflow')], ['deliverables', T('Deliverables')], ['activity', T('Activity')], ['changes', T('Changes')]];
// How many rows (deliverables, notes, commands) a tab shows whole; with more, only what is newest or under way
// opens by itself.
const WS_LONG = 12;
// The tabs with no run.
const WS_TABS_CHAT = [['activity', T('Activity')], ['changes', T('Changes')], ['deliverables', T('Haskap’s notes')]];

// Whether the conversation has a proposed plan; and the tabs with one and no run.
const wsHasPlan = () => !!(((wsNow.v || {}).plan || []).length && hostPlanRows(wsNow.v).length);
const WS_TABS_PLAN = [['workflow', T('Plan')], ...WS_TABS_CHAT];

const wsBytes = n => (typeof libraryBytes === 'function' ? libraryBytes(n) : (n || 0) + ' B');
// How long ago epoch seconds s was, in words.
function wsAge(s){
  const d = Math.max(0, Date.now() / 1000 - Number(s || 0));
  if (d < 60) return T('just now');
  if (d < 3600) { const m = Math.floor(d / 60); return plural(m, T('{n} minute ago', {n: m}), T('{n} minutes ago', {n: m})); }
  if (d < 86400) { const h = Math.floor(d / 3600); return plural(h, T('{n} hour ago', {n: h}), T('{n} hours ago', {n: h})); }
  const n = Math.floor(d / 86400); return plural(n, T('{n} day ago', {n}), T('{n} days ago', {n}));
}

// One of Haskap's notes about its workspace, as a quiet line among the messages (m: the system
// message with m.workspace).
function wsNote(m){
  const p = el('p', 'ws-note', m.text || ''); p.dataset.part = 'ws-note';
  if (m.workspace && m.workspace.ok === false) p.dataset.ok = 'false';
  return p;
}

// Every step of view v's turns, oldest first.
const wsActions = v => ((v.activity || {}).turns || []).flatMap(t => t.actions || []);

const WS_ICON = '<svg class="ws-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
// The marks of a file's kind and of the small buttons of a row.
const WS_PATHS = {code: '<path d="m8.5 7.5-4.5 4.5 4.5 4.5M15.5 7.5l4.5 4.5-4.5 4.5"/>',
  document: '<path d="M7 3.5h7l4 4V20a.5.5 0 0 1-.5.5h-10.5a.5.5 0 0 1-.5-.5V4a.5.5 0 0 1 .5-.5zM13.5 3.5V8H18M9 12.5h6M9 16h6"/>',
  table: '<path d="M4 5h16v14H4zM4 10h16M10 10v9"/>', image: '<path d="M4 5h16v14H4zM4 16l4.5-4 3.5 3 3-2.5 5 4.5M15.5 9.2v.1"/>',
  media: '<path d="M5 5h14v14H5zM10.3 9l4.7 3-4.7 3z"/>', box: '<path d="m12 3.5 7.5 4.2v8.6L12 20.5l-7.5-4.2V7.7zM4.5 7.7 12 12l7.5-4.3M12 12v8.5"/>',
  save: '<path d="M12 4v11M7.5 11 12 15.5 16.5 11M5 19.5h14"/>', bin: '<path d="M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7"/>'};
// Returns: kind's mark in its square (an unknown kind is a document).
function wsIcon(kind){
  const s = el('span', 'ws-ic'); s.setAttribute('aria-hidden', 'true');
  s.innerHTML = '<svg viewBox="0 0 24 24">' + (WS_PATHS[kind] || WS_PATHS.document) + '</svg>'; return s;
}
// Makes button b a small one with a mark (save, bin), named words for a screen reader and a hint.
function wsIconButton(b, mark, words){
  b.classList.add('ws-ib'); b.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true">' + WS_PATHS[mark] + '</svg>';
  b.setAttribute('aria-label', words); if (!b.title) b.title = words; return b;
}
// A list's heading: words, then how many.
function wsHead(words, n){ const h = el('h3', 'ws-h', words); if (n) h.append(el('span', null, String(n))); return h; }

// How long the count is tinted when it goes up, in milliseconds.
const WS_TINT_MS = 1400;
// The one Workspace button, made once: {b, sep, mk (a run's mark), state (its words), of ("4 of 8"), cost,
// stop (the button beside it), live, count, n, unit, cid (whose it is now), files (shown; null while not known), tint}.
let wsButton = null;

// Makes the button.
function wsMake(){
  const b = el('button', 'ghost small ws-open'); b.type = 'button'; b.dataset.part = 'ws-open';
  b.innerHTML = WS_ICON;
  const live = el('span', 'ws-live'); live.dataset.part = 'ws-working'; live.append(uiWorkingArcs(), el('span', 'ws-live-word', T('working')));
  const sep = el('span', 'ws-sep', '·'), mk = el('span', 'ws-mk'), state = el('span', 'ws-state'), of = el('span', 'ws-of'); sep.hidden = mk.hidden = state.hidden = of.hidden = true; sep.setAttribute('aria-hidden', 'true'); of.dataset.part = 'ws-of';
  const count = el('span', 'ws-count'), n = el('span'), unit = el('span', 'ws-count-word'); count.dataset.part = 'ws-count'; count.hidden = true; count.append(n, unit);
  const cost = el('span', 'ws-cost'); cost.dataset.part = 'ws-cost'; cost.hidden = true;
  const stop = el('button', 'ghost small danger ws-stop', T('Stop')); stop.type = 'button'; stop.dataset.part = 'ws-stop'; stop.hidden = true;
  stop.title = T('Ends it now, with its whole sandbox. Its records stay.');
  stop.onclick = () => { const run = wsNow.run; if (run && run.v) crStop(run.v, stop, run.said, run.again); };
  b.append(el('span', 'ws-word', T('Workspace')), sep, mk, state, of, cost, count);
  b.onclick = () => wsPanel ? wsClose() : wsOpen();
  return {b, sep, mk, state, of, cost, stop, live, count, n, unit, cid: null, files: null, tint: 0};
}

// Puts the Workspace button in the top bar for conversation cid ('': it goes, on a page with neither a
// conversation nor a run of its own). The same element for as long as one is open, so a refresh or
// another conversation never makes it anew; another conversation starts it without a count until its
// view is read.
function wsHeader(cid){
  const bar = document.getElementById('hdrright');
  if (wsNow.cid !== cid) { wsNow.cid = cid; wsNow.run = wsNow.earlier = null; wsNow.v = (typeof agentViews !== 'undefined' && agentViews.get(cid)) || {}; }
  if ((!cid && !wsNow.run) || !bar) { if (wsButton) { wsButton.b.remove(); wsButton.stop.remove(); wsButton.cid = null; } return; }
  const w = wsButton = wsButton || wsMake();
  if (w.cid !== cid) { w.cid = cid; w.files = null; clearTimeout(w.tint); delete w.count.dataset.up; }
  wsSay();
  wsPlace();
  w.b.setAttribute('aria-pressed', String(!!wsPanel));
}

// Puts the button on the side of the top bar the person dragged it to while arranging the page (page/
// appearance_studio.js): at its end, before More, or at its start, after the agents' button. The panel opens
// on that side.
function wsPlace(){
  const w = wsButton, bar = document.getElementById('hdrright'), title = document.getElementById('title'); if (!w || w.cid === null || !bar || !title) return;
  if (document.documentElement.dataset.workspaceSide === 'left') { if (title.previousSibling !== w.stop) title.before(w.b, w.stop); }
  else if (w.b.parentNode !== bar) bar.prepend(w.b, w.stop);
}

// Changes the button's words in place to what is so now: the run's state with its own mark, or, with no
// run, the count of Haskap's files (tinted briefly when it went up while the conversation was open) and,
// while a turn runs, "working".
function wsSay(){
  const w = wsButton; if (!w) return;
  const v = wsNow.v || {}, run = wsNow.run && wsNow.run.v ? wsNow.run : null;
  const files = Number((v.workspace || {}).files || 0), working = !run && !!v.speaking;
  const face = run ? crFace(run) : {words: '', of: '', cost: '', tone: ''};
  const put = (e, text) => { if (e.textContent !== text) e.textContent = text; e.hidden = !text; };
  const was = w.mk.firstChild;
  if (run) { if (!was || was.dataset.st !== face.state) { const mk = window.HaskapStatus.icon(face.state, face.words); mk.setAttribute('aria-hidden', 'true'); mk.removeAttribute('title'); w.mk.replaceChildren(mk); } }
  else if (was) was.remove();
  w.sep.hidden = w.mk.hidden = !run; put(w.state, face.words); put(w.of, face.of); put(w.cost, face.cost && '· ' + face.cost);
  const can = !!(run && run.v.can && run.v.can.stop); if (w.stop.hidden === can) { w.stop.hidden = !can; w.stop.disabled = false; }
  if (face.tone) w.b.dataset.tone = face.tone; else delete w.b.dataset.tone;
  if (run) w.b.dataset.state = face.state; else delete w.b.dataset.state;
  if (w.files !== files) {
    const up = w.files != null && files > w.files;
    if (v.workspace || w.files == null) {
      w.n.textContent = String(files); w.unit.textContent = ' ' + plural(files, T('file'), T('files'));
      w.files = v.workspace ? files : null;
      if (up) { clearTimeout(w.tint); w.count.dataset.up = 'true'; w.tint = setTimeout(() => { delete w.count.dataset.up; }, WS_TINT_MS); }
    }
  }
  w.count.hidden = !!run || !w.files;
  if (working !== !!w.live.parentNode) { if (working) w.b.insertBefore(w.live, w.count); else w.live.remove(); }
  const name = [T('Workspace'), face.words, face.of, face.cost, working ? T('working') : '',
    !run && w.files ? plural(w.files, T('{n} file', {n: w.files}), T('{n} files', {n: w.files})) : ''].filter(Boolean).join(', ');
  if (w.b.getAttribute('aria-label') !== name) w.b.setAttribute('aria-label', name);
  const tip = run ? T('The run’s workflow, deliverables and activity') : T('Haskap’s notes for this conversation, and what it did');
  if (w.b.title !== tip) w.b.title = tip;
}

// Brings the Workspace button of conversation cid up to its view v, and the panel when it is open; a
// panel named by the page's address (#planner/<id>/<tab>) opens once.
function wsDraw(cid, v){
  wsHeader(cid); wsNow.v = v; wsSay();
  if (wsNow.fresh) {
    wsNow.fresh = false;
    if (!wsPanel && view.kind === 'planner' && view.id === cid && view.tab) { wsOpen(view.tab); return; }
  }
  wsShow();
}

// Makes run (its crRun, page/conversation_run.js; null: none) the page's: the button says how it is
// doing and the panel has its Workflow. The first time the panel opens for a run, it opens there.
function wsRun(run){
  const another = run && wsNow.run !== run;
  wsNow.run = run; if (another) { wsNow.earlier = null; wsTab = ''; }
  wsHeader(wsNow.cid); wsShow();
}
// After a read of run ctl: its words, and what the open panel shows of it.
function wsRunRead(ctl){ if (ctl === wsNow.run) wsSay(); if (wsPanel && ctl === wsRunShown()) wsShow(); }
// Shows an earlier run of the conversation in the panel (ctl: its crRun; null: the latest again).
function wsEarlier(ctl){ if (wsNow.earlier && wsNow.earlier !== ctl) wsNow.earlier.stop(); wsNow.earlier = ctl; }
// Returns: the run the panel shows, or null.
const wsRunShown = () => wsNow.earlier || wsNow.run;
// Whether the page has a run, read or not yet.
const wsHasRun = () => !!wsRunShown() || ((wsNow.v || {}).runs || []).some(r => r && r.run_id);

// Opens the panel beside the chat on tab (workflow, deliverables, activity or changes; by default the last
// one chosen; terminal, as an address kept from before may say, is Activity's Commands). o: {dv (a deliverable to show), pick (an action of the chat's whose change or
// command is shown first), commands (Activity shows only what was run), node and name (one step of the run,
// its activity shown alone)}.
function wsOpen(tab, o = {}){
  const has = wsHasRun() || wsHasPlan();
  if (tab === 'terminal') { tab = 'activity'; o = {...o, commands: true}; }
  tab = tab || wsTab || (has ? 'workflow' : 'activity');
  if (tab === 'workflow' && !has) tab = 'activity';
  wsTab = tab;
  if (!wsPanel) {
    const side = el('aside', 'cr-side'); side.dataset.part = 'ws-side'; side.setAttribute('aria-label', T('Workspace'));
    const head = el('div', 'cr-side-head'), tabs = el('div', 'er-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', T('Workspace'));
    const x = el('button', 'ghost small ws-x'); x.type = 'button'; x.dataset.part = 'ws-close'; x.setAttribute('aria-label', T('Close')); x.title = T('Close');
    x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>'; x.onclick = () => wsClose();
    const body = el('div', 'cr-side-body'), parts = {};
    for (const [k] of WS_TABS) { const p = parts[k] = el('section'); p.dataset.part = 'ws-' + k; p.setAttribute('role', 'tabpanel'); p.setAttribute('aria-labelledby', 'ws-tab-' + k); p.hidden = true; body.append(p); }
    head.append(tabs, x); side.append(wsGrip(side), head, body);
    side.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); wsClose(); } });
    const main = document.querySelector('.main'); if (main) { main.append(side); main.classList.add('cr-open'); wsSize(wsWidth); }
    wsPanel = {side, tabs, body, parts, tab: '', opened: '', sig: ''};
    if (wsButton) wsButton.b.setAttribute('aria-pressed', 'true');
  }
  const run = wsRunShown();
  if (o.dv && run) run.pick = o.dv;
  if (tab === 'activity') paAsk(o);
  if (o.pick) { wsSetOpen('a:' + o.pick, true); const pa = wsPanel.parts.activity.pa; if (pa) pa.cmds.chHit = ''; }
  if (wsPanel.tab !== tab) { for (const k of wsAuto) wsFolds.delete(k); wsAuto.clear(); }
  if (o.pick || wsPanel.tab !== tab) { wsPanel.pick = o.pick || ''; wsPanel.sought = false; }
  if (wsPanel.tab !== tab) { wsPanel.body.scrollTop = 0; wsPanel.end = !o.node && !o.pick; }
  wsPanel.tab = wsPanel.side.dataset.tab = tab;
  wsAddress(tab);
  wsShow();
  if (run && o.dv) run.drawFiles();
  const t = wsPanel.tabs.querySelector('[aria-selected=true]'); if (t && !wsPanel.side.contains(document.activeElement)) t.focus({preventScroll: true});
  if (t) t.scrollIntoView({block: 'nearest', inline: 'nearest'});
}

// The panel's width as the person left it, in pixels (0: its own), kept in this browser; the narrowest it is
// made, and what is always left for the chat beside it.
const WS_WIDTH_KEY = 'workspace-width', WS_NARROW = 360, WS_CHAT = 380;
let wsWidth = (() => { try { return Number(localStorage.getItem(WS_WIDTH_KEY)) || 0; } catch (e) { return 0; } })();
// Gives the panel width w (0: its own), within what the window has room for. Returns the width given.
function wsSize(w){
  const main = document.querySelector('.main'), root = document.documentElement; if (!main) return 0;
  if (!w) { root.style.removeProperty('--cr-w'); return 0; }
  w = Math.round(Math.max(WS_NARROW, Math.min(w, main.clientWidth - WS_CHAT))); root.style.setProperty('--cr-w', w + 'px'); return w;
}
addEventListener('resize', () => { if (wsPanel && wsWidth) wsSize(wsWidth); });
// The edge of panel side that is dragged (or moved with the arrow keys) to size it; a double press gives it
// its own width again. Returns its element.
function wsGrip(side){
  const g = el('div', 'ws-grip'); g.dataset.part = 'ws-grip'; g.tabIndex = 0; g.setAttribute('role', 'separator'); g.setAttribute('aria-orientation', 'vertical');
  g.setAttribute('aria-label', T('Panel width')); g.title = T('Drag to resize. Double-click to reset.');
  const said = () => { const r = side.getBoundingClientRect(), main = document.querySelector('.main'); g.setAttribute('aria-valuemin', String(WS_NARROW)); g.setAttribute('aria-valuemax', String(Math.max(WS_NARROW, main ? main.clientWidth - WS_CHAT : 0))); g.setAttribute('aria-valuenow', String(Math.round(r.width))); };
  const keep = () => { try { if (wsWidth) localStorage.setItem(WS_WIDTH_KEY, String(wsWidth)); else localStorage.removeItem(WS_WIDTH_KEY); } catch (e) { /* this page only */ } said(); };
  // (Whether it is dragged right to be wider: the panel is at the left, dragged there or in a language read
  // from the right.)
  const rtl = () => (getComputedStyle(side).direction === 'rtl') !== (document.documentElement.dataset.workspaceSide === 'left');
  g.onpointerdown = e => {
    if (e.button) return; e.preventDefault(); g.focus({preventScroll: true}); g.setPointerCapture(e.pointerId); g.dataset.on = ''; document.body.classList.add('ws-sizing');
    const r = side.getBoundingClientRect(), from = e.clientX, was = r.width; let moved = false;
    g.onpointermove = m => { const d = (m.clientX - from) * (rtl() ? 1 : -1); if (!moved && Math.abs(d) < 3) return; moved = true; wsWidth = wsSize(was + d); };
    g.onpointerup = g.onpointercancel = () => { g.onpointermove = g.onpointerup = g.onpointercancel = null; delete g.dataset.on; document.body.classList.remove('ws-sizing'); if (moved) keep(); };
  };
  g.ondblclick = () => { wsWidth = wsSize(0); keep(); };
  g.onkeydown = e => {
    const step = {ArrowLeft: 1, ArrowRight: -1}[e.key]; if (!step) return;
    e.preventDefault(); wsWidth = wsSize(side.getBoundingClientRect().width + step * 40 * (rtl() ? -1 : 1)); keep();
  };
  g.onfocus = said; return g;
}

// Keeps the open tab in the conversation's address (tab '': closed), so a reload opens it again.
function wsAddress(tab){
  if (typeof view === 'undefined' || view.kind !== 'planner' || !wsNow.cid || view.id !== wsNow.cid) return;
  view.tab = tab; const want = hashOf(view); if (location.hash !== want) history.replaceState(null, '', want);
}

// Closes the panel and gives focus back to its button (quiet: as when the page it was on goes).
function wsClose(quiet){
  if (!wsPanel) return;
  wsPlanFlowOff(); wsPanel.side.remove(); wsPanel = null;
  const main = document.querySelector('.main'); if (main) main.classList.remove('cr-open');
  wsEarlier(null);
  if (!quiet) wsAddress('');
  if (wsButton && wsButton.b.isConnected) { wsButton.b.setAttribute('aria-pressed', 'false'); if (!quiet) wsButton.b.focus({preventScroll: true}); }
}
// The page is left or drawn anew (index.html render): nothing of it stays.
function wsLeave(){ wsClose(true); wsNow.run = null; wsNow.fresh = true; if (wsButton) wsSay(); }

// The panel's tabs: with a run, or with none.
function wsTabs(){
  const p = wsPanel, want = wsHasRun() ? WS_TABS : wsHasPlan() ? WS_TABS_PLAN : WS_TABS_CHAT;
  if (p.want !== want) {
    p.want = want; p.tabs.textContent = '';
    for (const [k, words] of want) {
      const t = el('button', 'er-tab', words); t.type = 'button'; t.setAttribute('role', 'tab'); t.dataset.tab = k; t.dataset.part = 'ws-tab'; t.id = 'ws-tab-' + k;
      t.onclick = () => { if (p.tab === 'activity') paAsk({}); wsOpen(k); };
      p.tabs.append(t);
    }
  }
  for (const t of p.tabs.children) t.setAttribute('aria-selected', String(t.dataset.tab === p.tab));
}

// The graph the Plan tab shows: gkey (its key: page/graph.js; '' while there is none) and seq (a newer reading
// of the plan makes an earlier one's answer void).
const wsFlow = {gkey: '', seq: 0};
// Takes the Plan tab's graph off the page (the tab or the panel closes, or a run's workflow takes its place).
function wsPlanFlowOff(){
  wsFlow.seq++;
  if (wsFlow.gkey && window.HaskapGraph) window.HaskapGraph.unmount(wsFlow.gkey);
  wsFlow.gkey = '';
  const me = document.querySelector('[data-part=ws-plan-flow]'); if (me) me.remove();
}
// Draws the workflow of the newest version of conversation view v's plan that is shown (page/plan.js
// hostPlanRows) at the top of box, as its card in the chat draws it, the workflow chosen there included, as
// its graph or in words (page/workflow_view.js: nothing in them is done here, that is on the card). It is
// read again only when that version or a step of it changed, and the graph then stays as the person left it.
async function wsPlanFlow(box, v){
  const rows = hostPlanRows(v), last = rows.length && (v.plan || []).length ? rows[rows.length - 1].version : 0;
  if (!last) { wsPlanFlowOff(); return; }
  const chosen = (hostPlanChoices.get(v.id) || {}).workflow || '', key = JSON.stringify([v.id, last, v.plan, chosen, wfView()]);
  let me = box.querySelector(':scope > [data-part=ws-plan-flow]');
  if (me && me.dataset.key === key) return;
  if (!me) { me = el('section', 'ws-plan-flow'); me.dataset.part = 'ws-plan-flow'; box.prepend(me);
    const head = el('div', 'plan-wf-head'); head.append(el('h3', 'plan-wf-title', T('Workflow')), wfSwitch()); me.append(head, el('div')); me.lastChild.append(uiAreaLoader()); }
  me.dataset.key = key;
  const seq = ++wsFlow.seq;
  const f = await api('/api/agents/c/' + encodeURIComponent(v.id) + '/plan' + (last === (v.task || {}).version ? '' : '?version=' + last)).catch(() => null);
  if (seq !== wsFlow.seq || !me.isConnected) return;
  const flows = (f && f.workflows) || [], w = flows.find(x => x.id === chosen && x.current) || flows.find(x => x.current) || flows[0];
  const words = wfView() === 'text', into = me.lastChild, gkey = w && !words ? 'ws-plan-graph-' + v.id + '-v' + last + '-' + w.id : '', keep = !!gkey && gkey === wsFlow.gkey;
  if (wsFlow.gkey && !keep && window.HaskapGraph) window.HaskapGraph.unmount(wsFlow.gkey);
  wsFlow.gkey = ''; into.textContent = '';
  if (!w || !w.workflow) { into.append(el('p', 'dim', (f && f.error) || T('The plan could not be read.'))); return; }
  if (words) { into.append(hostPlanText(v, f, {read: true}).box); return; }
  wsFlow.gkey = hostWorkflowGraphInto(into, w, {key: gkey, keep, add: last === (v.task || {}).version, steps: (f.steps || []).map(s => s.entry), file: v.id});
}

// Draws the versions of conversation view v's plan in box, newest first (again only when they changed):
// each with when it was proposed, what it changed and Open in
// chat. With a run (its own versions, changed while it ran, are Workflow's), only when there are several.
function wsPlan(box, v, run){
  const now = (v.task || {}).version || 0, rows = hostPlanRows(v).reverse();
  let me = box.querySelector(':scope > [data-part=ws-plan]');
  if (!rows.length || !(v.plan || []).length || (run && rows.length < 2)) { if (me) me.remove(); return; }
  const key = JSON.stringify([v.id, run, rows]);
  if (me && me.dataset.key === key) { if (run && box.lastChild !== me) box.append(me); return; }
  const next = el('section', 'ws-plan'); next.dataset.part = 'ws-plan'; next.dataset.key = key;
  next.append(el('h3', null, rows[0].title || T('Plan')));
  const list = el('ol');
  for (const x of rows) {
    const li = el('li'), top = el('div', 'ws-plan-top'); li.dataset.version = String(x.version);
    top.append(el('b', null, T('Version {n}', {n: x.version})),
      el('span', 'dim', [typeof x.at === 'number' ? paTime(x.at) : '', plural(x.steps, T('{n} step', {n: x.steps}), T('{n} steps', {n: x.steps})),
        x.version === now && !run ? T('Not started yet') : ''].filter(Boolean).join(' · ')));
    const b = el('button', 'link small', T('Open in chat')); b.type = 'button'; b.dataset.part = 'ws-plan-open';
    b.setAttribute('aria-label', T('Version {n}', {n: x.version}) + ', ' + T('Open in chat')); b.onclick = () => wsPlanOpen(v.id, x.version);
    top.append(b); li.append(top);
    const what = el('ul', 'ws-plan-what'); what.dataset.part = 'ws-plan-changes';
    for (const words of !x.changes ? [T('As it was first proposed')] : x.changes.length ? x.changes.map(wsPlanChange) : [T('The same steps')]) what.append(el('li', null, words));
    if (rows.length > 1) li.append(what);
    if (x.version === now && !run) li.dataset.now = '';
    list.append(li);
  }
  next.append(list);
  if (me) me.replaceWith(next); else box.append(next);
}

// One thing a version of the plan changed ({kind, step}: harness.haskap_agents.plan_versions), in words.
const wsPlanChange = c => c.kind === 'add' ? T('Add “{step}”', {step: c.step}) : c.kind === 'drop' ? T('Leave out “{step}”', {step: c.step}) : T('Change “{step}”', {step: c.step});

// Opens version's card of conversation cid's plan where it stands in the chat (at phone width the panel,
// which covers the chat, closes).
function wsPlanOpen(cid, version){
  const node = (hostPlanNodes.get(cid) || new Map()).get(version); if (!node) return;
  if (innerWidth <= 860) wsClose(true);
  if (!node.plan.open) { hostPlanFold(node, true, {quiet: true}); hostPlanChose(node); }
  node.scrollIntoView({block: 'start'}); const b = node.querySelector('.plan-hd button'); if (b) b.focus({preventScroll: true});
}

// The tabs that read from the first thing to the last, as the chat does: they open at their end, and stay
// there as more comes while the person is there.
const WS_ENDS = ['activity'];

// Draws the open tab.
function wsShow(){
  const p = wsPanel; if (!p) return;
  wsTabs();
  const b = p.body, end = WS_ENDS.includes(p.tab) && (p.end || b.scrollHeight - b.scrollTop - b.clientHeight < 40);
  for (const [k, s] of Object.entries(p.parts)) s.hidden = k !== p.tab;
  const run = wsRunShown(), box = p.parts[p.tab], on = {cid: wsNow.cid, v: wsNow.v || {}, run, pick: p.pick || ''};
  if (p.tab === 'activity') paDraw(box, on);
  else if (p.tab === 'changes') chChanges(box, on);
  else {
    // (A run keeps its own elements, so its graph and what is open in them stay across tabs and runs.)
    const mine = run && {workflow: run.workflow, deliverables: run.made}[p.tab];
    for (const x of [...box.children]) if ((x.dataset.run && x !== mine) || x.dataset.part === 'ws-reading') x.remove();
    if (mine && mine.parentNode !== box) box.prepend(mine);
    if (mine && p.tab === 'workflow') run.shown();
    if (!mine && wsHasRun()) { const r = uiAreaLoader(); r.dataset.part = 'ws-reading'; box.prepend(r); }
  }
  if (p.tab === 'workflow') wsPlan(box, on.v, !!run);
  if (p.tab === 'workflow' && !wsHasRun()) wsPlanFlow(box, on.v); else wsPlanFlowOff();
  // (A change or command asked for is brought into view once.)
  const picked = p.pick && !p.sought && box.querySelector('[data-picked=true]');
  if (picked) { p.sought = true; requestAnimationFrame(() => picked.scrollIntoView({block: 'start'})); }
  else if (end) b.scrollTop = b.scrollHeight;
  if (end && box.childElementCount) p.end = false;
  if (p.tab === 'deliverables' && wsNow.cid) {
    if (!p.list) {
      const sec = p.own = el('section', 'ws-sec'); sec.dataset.part = 'ws-own';
      p.fold = el('div', 'ws-fold');
      p.facts = el('p', 'ws-facts'); p.facts.dataset.part = 'ws-facts'; p.facts.setAttribute('role', 'status');
      p.list = el('ul', 'ws-list'); p.list.dataset.part = 'ws-files-list'; p.list.setAttribute('aria-label', T('Haskap’s notes'));
      sec.append(p.fold, p.facts, p.list); box.append(sec);
    }
    wsList();
  }
}

// What is open and what is folded in the panel's tabs, by key (a file of a change, a command, a step, a
// folder), as the person left it. A long list starts folded; what a tab opened by itself (wsAuto) stays
// open while the person is there and is forgotten when the tab is opened again.
const wsFolds = new Map(), wsAuto = new Set();
// Whether key is open; by: whether it opens by itself while the person has not said.
function wsIsOpen(key, by){
  if (!wsFolds.has(key) || (wsAuto.has(key) && by)) { wsFolds.set(key, !!by); wsAuto.add(key); }
  return wsFolds.get(key);
}
// Opens or folds key, as the person asked.
function wsSetOpen(key, open){ wsFolds.set(key, open); wsAuto.delete(key); }
// The button that opens everything of keys in box, or folds it once everything is open; again() draws box
// anew. Returns it, or null when there are fewer than two.
function wsFoldAll(box, keys, again){
  if (keys.length < 2) return null;
  const all = keys.every(k => wsFolds.get(k)), b = el('button', 'link small ws-fold-all', all ? T('Collapse all') : T('Expand all')); b.type = 'button'; b.dataset.part = 'fold-all';
  b.onclick = () => { for (const k of keys) wsSetOpen(k, !all); again(); const n = box.querySelector('[data-part=fold-all]'); if (n) n.focus({preventScroll: true}); };
  return b;
}
// Makes heading h (its children) the button that opens or folds key in box; again() draws box anew.
function wsFoldHead(box, h, key, again){
  const open = !!wsFolds.get(key), b = el('button', 'ws-fold-head'); b.type = 'button'; b.dataset.part = 'fold'; b.dataset.key = key; b.setAttribute('aria-expanded', String(open));
  b.append(uiChevron(), ...h.childNodes); h.append(b);
  b.onclick = () => { wsSetOpen(key, !open); again(); wsFocusKey(box, key); };
}
// Gives the focus to what has key in box, after it was drawn anew, in view.
function wsFocusKey(box, key){
  const n = [...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === key); if (!n) return;
  n.focus({preventScroll: true}); n.scrollIntoView({block: 'nearest'});
}
// Draws (draw()) what shows more above what is in view, which stays where it is.
function wsMoreAbove(draw){
  const b = wsPanel && wsPanel.body, h = b ? b.scrollHeight : 0, at = b ? b.scrollTop : 0;
  draw(); if (b) b.scrollTop = at + b.scrollHeight - h;
}

// The address of workspace file path of conversation cid (download: to save it).
function wsSrc(cid, path, download){
  return '/api/agents/c/' + encodeURIComponent(cid) + '/workspace/file?path=' + encodeURIComponent(path) + (download ? '&download=1' : '');
}

// Each workspace path's mark from what Haskap did (New, Changed, Deleted), and what was deleted:
// {marks: Map(path -> 'new'|'changed'|'deleted'), folders: [[folder/, mark]], gone: [paths]}.
function wsMarks(v){
  const marks = new Map(), folders = [], gone = [];
  for (const a of wsActions(v)) {
    if (a.state !== 'done') continue;
    for (const f of a.files || []) {
      if (f.path.endsWith('/')) { folders.push([f.path, f.change]); if (f.change === 'deleted') gone.push(f.path); continue; }
      if (f.change === 'deleted') { marks.set(f.path, 'deleted'); gone.push(f.path); continue; }
      const was = marks.get(f.path);
      marks.set(f.path, was === 'new' || (!was && f.change === 'new') ? 'new' : f.change === 'new' && was === 'deleted' ? 'new' : 'changed');
    }
  }
  return {marks, folders, gone};
}

// Reads the workspace again and draws its files, by folder.
async function wsList(){
  const p = wsPanel, cid = wsNow.cid; if (!p || p.tab !== 'deliverables') return;
  let v;
  const got = api('/api/agents/c/' + encodeURIComponent(cid) + '/workspace'), first = !p.facts.textContent && !p.own.querySelector('.ui-logo-loader') && !wsHasRun();
  // (Read for the first time: with the loader; under a run's deliverables theirs is enough.)
  try { v = await (first ? uiWait(p.own, got) : got); }
  catch (e) { if (e.message !== 'locked') p.facts.textContent = T('Could not read the workspace: {error}', {error: e.message}); return; }
  if (p !== wsPanel || p.tab !== 'deliverables' || cid !== wsNow.cid) return;
  if (v.error) { p.facts.textContent = v.error; return; }
  const m = wsMarks(wsNow.v || {}), run = wsHasRun();
  const sig = JSON.stringify([run, v.files.map(f => [f.path, f.size, f.modified]), v.in_trash, [...m.marks], m.folders]);
  if (p.sig === sig) return;
  p.sig = sig;
  // (Under a run's deliverables they have a heading, are folded until asked for, and nothing is said of none.)
  p.fold.textContent = '';
  if (run) p.own.dataset.fold = ''; else delete p.own.dataset.fold;
  const fold = () => { p.list.hidden = run && !wsNotes; };
  if (run) p.fold.append(wsHead(T('Haskap’s notes'), v.count));
  if (run) { const b = el('button', 'link small', wsNotes ? T('Hide') : T('Show')); b.type = 'button'; b.dataset.part = 'ws-notes-show'; b.setAttribute('aria-expanded', String(wsNotes));
    b.onclick = () => { wsNotes = !wsNotes; b.textContent = wsNotes ? T('Hide') : T('Show'); b.setAttribute('aria-expanded', String(wsNotes)); fold(); const x = p.fold.querySelector('[data-part=fold-all]'); if (x) x.hidden = !wsNotes; }; p.fold.append(b); }
  fold();
  p.own.hidden = run && !v.count && !m.gone.length;
  p.facts.textContent = v.count ? T('Files Haskap keeps for itself. Not part of your project.') + (v.in_trash ? ' · ' + T('in Trash with this conversation') : '') : T('Nothing here yet. Haskap keeps its own files here: what it extracts, notes and results.');
  p.list.textContent = '';
  // Folders together, the folder with the newest file first; files newest first in each.
  const byDir = new Map();
  for (const f of v.files) { const d = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/') + 1) : ''; if (!byDir.has(d)) byDir.set(d, []); byDir.get(d).push(f); }
  const newest = fs => Math.max(...fs.map(f => Number(f.modified || 0)));
  const dirs = [...byDir.entries()].sort((a, b) => newest(b[1]) - newest(a[1])), long = v.files.length > WS_LONG, again = () => { p.sig = ''; return wsList(); }, keyOf = d => 'n:' + cid + ':' + d;
  dirs.forEach(([d, fs], i) => wsIsOpen(keyOf(d), !d || !long || !i || fs.some(f => f.path === p.opened)));
  const every = long && wsFoldAll(p.own, dirs.filter(([d]) => d).map(([d]) => keyOf(d)), again); if (every) { p.fold.append(every); if (run) every.hidden = !wsNotes; }
  for (const [d, fs] of dirs) {
    if (d) { const h = el('li', 'ws-folder', long ? '' : d); h.dataset.part = 'ws-folder'; p.list.append(h); if (long) { h.append(el('b', null, d), el('span', 'ws-fold-n', String(fs.length))); wsFoldHead(p.own, h, keyOf(d), again); } }
    if (!wsFolds.get(keyOf(d))) continue;
    for (const f of fs.sort((a, b) => Number(b.modified || 0) - Number(a.modified || 0))) {
      const folder = m.folders.filter(([x]) => f.path.startsWith(x)).pop();
      p.list.append(wsRow(p, cid, f, v.in_trash, m.marks.get(f.path) || (folder && folder[1] !== 'deleted' ? folder[1] : '')));
    }
  }
  if (v.more) p.list.append(el('li', 'ws-empty', T('{n} more not listed.', {n: v.more})));
  const shown = new Set(v.files.map(f => f.path));
  const gone = [...new Set(m.gone)].filter(x => !shown.has(x));
  if (gone.length) { const g = el('li', 'ws-gone'); g.dataset.part = 'ws-gone'; const k = el('span', 'ws-mark', T('Deleted')); k.dataset.tone = 'deleted'; g.append(k, ' ' + gone.join(', ')); p.list.append(g); }
}

// One file's row: its name with its mark, kind, size and age, with Open, Download and Delete.
function wsRow(p, cid, f, inTrash, mark){
  const li = el('li', 'ws-row'); li.dataset.part = 'ws-file'; li.dataset.path = f.path;
  const name = el('span', 'ws-name', f.path.split('/').pop());
  if (mark) { const k = el('span', 'ws-mark', {new: T('New'), changed: T('Changed'), deleted: T('Deleted')}[mark]); k.dataset.tone = mark; k.dataset.part = 'ws-mark'; name.append(k); }
  li.append(wsIcon({table: 'table', data: 'table', findings: 'table', image: 'image', audio: 'media', video: 'media', diff: 'code', model3d: 'box', web: 'box'}[f.viewer] || 'document'), name);
  const meta = el('span', 'ws-meta', [f.kind ? f.kind[0].toUpperCase() + f.kind.slice(1) : (f.type || T('File')), wsBytes(f.size), wsAge(f.modified)].join(' · ')
    + (f.about ? ' · ' + f.about : f.origin ? ' · ' + f.origin : ''));
  meta.title = new Date(Number(f.modified || 0) * 1000).toLocaleString(viewerLocale());
  const acts = el('span', 'ws-acts');
  const open = el('button', 'ghost small', T('Open')); open.type = 'button'; open.dataset.part = 'ws-file-open';
  open.setAttribute('aria-expanded', 'false');
  const dl = wsIconButton(el('button', 'ghost small'), 'save', T('Download')); dl.type = 'button'; dl.dataset.part = 'ws-file-download';
  const del = el('button', 'ghost small danger'); del.type = 'button'; del.dataset.part = 'ws-file-delete';
  del.disabled = !!inTrash; if (inTrash) del.title = T('Restore the conversation from Trash to change its workspace.');
  wsIconButton(del, 'bin', T('Delete'));
  acts.append(open, dl, del);
  li.append(acts, meta);
  const x = {name: f.path, file: f.name, viewer: f.viewer, src: wsSrc(cid, f.path), present: true, inside: true, intact: true};
  const show = () => {
    const box = el('div', 'ws-view'); box.dataset.part = 'ws-viewer';
    const body = el('div', 'res-body'); box.append(body); li.append(box); li.dataset.open = 'true'; open.textContent = T('Close');
    open.setAttribute('aria-expanded', 'true');
    resultViewer(null, x, body).catch(e => { if (e.message !== 'locked') body.append(el('p', 'res-problem', String(e.message || e))); });
  };
  open.onclick = () => {
    const was = li.querySelector('.ws-view');
    if (was) { was.remove(); li.dataset.open = 'false'; open.textContent = T('Open'); open.setAttribute('aria-expanded', 'false'); p.opened = ''; return; }
    p.opened = f.path; show();
  };
  if (p.opened === f.path) show();
  dl.onclick = async () => {
    try {
      const r = await apiRaw(wsSrc(cid, f.path, true));
      if (!r.ok) { let why = T('It could not be downloaded.'); try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ } throw new Error(why); }
      const url = URL.createObjectURL(await r.blob());
      const a = el('a'); a.href = url; a.download = f.name || 'file'; document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (e) { if (e.message !== 'locked') p.facts.textContent = e.message; }
  };
  del.onclick = async () => {
    if (!confirm(T('Delete {path} from Haskap’s notes? This cannot be undone.', {path: f.path}))) return;
    del.disabled = true;
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/workspace/delete', {path: f.path}).catch(e => reachError(e));
    if (!r || r.error) { del.disabled = false; p.facts.textContent = (r && r.error) ? T('Not deleted: {error}', {error: r.error}) : T('Not deleted: try again.'); return; }
    if (typeof announce === 'function') announce(T('Deleted {path}.', {path: f.path}));
    p.sig = ''; if (p.opened === f.path) p.opened = '';
    wsList();
    if (typeof npRefresh === 'function' && npRefresh) npRefresh();
  };
  return li;
}
