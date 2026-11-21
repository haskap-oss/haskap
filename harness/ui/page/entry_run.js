// harness/ui/page/entry_run.js
// Purpose: The page of a run on the LangGraph host (#entryrun/<id>), of a plan started from its
//   conversation with Haskap or of a catalog entry: its title in the page's left gutter
//   (page/title_gutter.js), for a plan the way back to its conversation, one status line (where
//   it is, what it runs, its model, how long, its requests, what it spent of its limit, Pause and
//   Stop), then its tabs: Chat (Haskap's updates as its messages; your notes to a step through
//   the shared composer; Haskap's proposals to put one of your agents in, with Approve and Not
//   now; last, where the run is with what you can do: the decision it waits for, a browser's
//   login to approve, a question its entry asks you (a question card, the run held until you
//   answer: POST .../answer), why it stopped, what it needs connected with Connect in place
//   (its entry's account or a connection in Model providers) and Run it again, Resume on a
//   new limit or another machine, Look at what it
//   made, Explain this), Workflow (its live graph), Deliverables (by entry, sets with their
//   progress, search and one Show menu, one viewer, Open in a pop-up, Download; its results in
//   their viewers, Haskap's checks of them, and publishing an approved change to GitHub: push
//   the branch, open the pull request, mark it ready and merge it, each only when you press it)
//   and Activity (every signal of the run, newest first: harness.entries.signals; its totals and
//   the estimate against what it used; what happened step by step; what it printed).
// Used by: index.html render (view kind "entryrun"), page/catalog.js (opened after Start and from
//   the entry's runs), page/plan.js (opened after a plan's Start run and from its runs); reads GET
//   /api/entry-runs/<id> and POSTs its decide, pause, resume, stop and again (harness.ui.host_runs);
//   publishing reads GET /api/entry-runs/<id>/publish and POSTs one step to it; results come from
//   /api/run/<id>/results (page/results.js resultCard).

const ENTRY_RUN_CSS = `
.er-page{display:grid;gap:16px;width:100%}.er-page h2{margin:0}
.er-state{display:grid;gap:8px}.er-state p{margin:0}.er-why{margin:0;padding-left:18px;font-size:13.5px}
.er-explained{font-size:13.5px;border-left:2px solid var(--accent);padding-left:8px}
.er-crumbs{display:flex;align-items:center;gap:8px;font-size:13.5px;color:var(--dim);margin:0 0 -8px}
.er-crumbs a{color:var(--dim);text-decoration:none}.er-crumbs a:hover{color:var(--ink);text-decoration:underline}
.er-crumbs [aria-current]{color:var(--ink);font-weight:500}
/* The run's title under the breadcrumb, the status card close under it (the mockup's run page). */
.er-page .er-title{margin:12px 0 -12px;font-size:22px;line-height:1.4;font-weight:650;overflow-wrap:anywhere}
.er-page .er-title:empty{display:none}
.er-said{margin:0;font-size:13px}.er-said:empty{display:none}
.er-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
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
.er-status{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;font-size:14px}.er-status-facts{color:var(--dim);overflow-wrap:anywhere;min-width:0}
.er-status-acts{display:inline-flex;gap:6px;margin-left:auto}
.er-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));flex:none;background:var(--pend)}
.er-dot[data-state=working]{background:var(--link);animation:erPulse 1.6s ease-in-out infinite}.er-dot[data-state=waiting]{background:var(--st-warning)}
.er-dot[data-state=completed]{background:var(--st-completed)}.er-dot[data-state=failed]{background:var(--st-failed)}
@keyframes erPulse{50%{opacity:.35}}@media (prefers-reduced-motion:reduce){.er-dot{animation:none!important}}
/* The status line in a card of its own, and the tabs as the Catalog's (the mockup's run page). */
.er-status{padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised)}
.er-tabs{display:flex;flex-wrap:wrap;gap:4px;padding:5px;border:1px solid var(--line);border-radius:min(14px,var(--r-cap));background:var(--panel);max-width:100%;box-sizing:border-box}
.er-tab{border:0;border-radius:min(10px,var(--r-cap));background:transparent;padding:0 15px;min-height:36px;color:var(--dim);font:inherit;font-size:13px;cursor:pointer;white-space:nowrap}
.er-tab[aria-selected=true]{background:var(--raised);color:var(--ink);box-shadow:var(--shadow-sm);font-weight:600}
.er-tab:hover{color:var(--ink)}
/* A deliverable opened: the Catalog's pop-up, the name with Close beside it, the thing itself with
   no box round it. */
.modal.er-pop .sheet{border-radius:min(18px,var(--r-cap))}
.er-pop-head{display:flex;align-items:center;gap:12px;padding:18px 20px 0}
.modal.er-pop .er-pop-head h3{flex:1;min-width:0;padding:0;border:0;font-size:20px;overflow-wrap:anywhere}
.er-pop-by{margin:0;padding:6px 20px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.er-pop-by:empty{display:none}
.modal.er-pop .sheet>.body{padding:12px 20px 18px}
.modal.er-pop .foot2:empty{display:none}
.er-pop .res-card{border:0;padding:0;background:none}
.er-pop .res-card > .res-head{display:none}
.er-pop-meta{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline;padding:6px 20px 0;font-size:13px;color:var(--dim)}
/* A code change opened: as wide as its lines need (up to the window, less its margin), as tall as
   its files (scrolling inside); one section per file, its lines numbered, added and removed lines
   in the theme's own colours. Lines are text nodes; nothing here is markup. */
.modal.er-pop.er-diff-pop .sheet{width:auto;min-width:min(560px,100%);max-width:min(1180px,100%);max-height:min(86vh,100%)}
.er-diff-sum .add,.er-diff-file .add{color:var(--st-completed)}.er-diff-sum .del,.er-diff-file .del{color:var(--st-failed)}
.er-diff-file{border:1px solid var(--line);border-radius:var(--r-box);min-width:0;background:var(--raised);overflow:hidden}
.er-diff-file + .er-diff-file{margin-top:4px}
.er-diff-fhead{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;padding:8px 12px;border-bottom:1px solid var(--line-soft);background:var(--panel);border-radius:var(--r-box) var(--r-box) 0 0;font-size:13px}
.er-diff-path{font-family:var(--mono);font-size:12.5px;color:var(--ink);font-weight:600;overflow-wrap:anywhere;min-width:0}
.er-diff-state{color:var(--dim)}
.er-diff-lines{overflow-x:auto;font-family:var(--mono);font-size:12.5px;line-height:1.5;color:var(--code-ink);background:var(--code)}
.er-diff-lines > div{display:grid;grid-template-columns:4.5ch 4.5ch 2ch max-content;min-width:100%;width:max-content}
.er-diff-lines .n{color:var(--faint);text-align:right;padding-right:8px;user-select:none;font-variant-numeric:tabular-nums}
.er-diff-lines .s{user-select:none;text-align:center}
.er-diff-lines .t{white-space:pre;padding-right:14px}
.er-diff-lines .dl-add{background:color-mix(in srgb,var(--st-completed) 15%,transparent)}.er-diff-lines .dl-add .s{color:var(--st-completed)}
.er-diff-lines .dl-del{background:color-mix(in srgb,var(--st-failed) 15%,transparent)}.er-diff-lines .dl-del .s{color:var(--st-failed)}
.er-diff-lines .dl-hunk{color:var(--dim);background:var(--panel)}.er-diff-lines .dl-hunk .t{padding:2px 14px 2px 0}
.er-diff-lines .dl-note .t{color:var(--dim);font-style:italic}
.er-diff-file > .er-diff-more,.er-diff-file > .er-diff-said{margin:0;padding:8px 12px;font-size:13px}
.er-diff-file > .er-diff-more{display:flex;gap:8px;align-items:center;border-top:1px solid var(--line-soft)}
.er-panel{display:grid;gap:10px;min-width:0}
.er-chat{display:grid;gap:12px;padding:4px 2px}.er-msg{display:grid;gap:6px}
.er-row{display:flex;gap:10px;align-items:flex-start}.er-row > .er-msg{flex:0 1 auto;max-width:min(680px,88%);min-width:0;overflow-wrap:anywhere}
.er-row[data-kind=person]{justify-content:flex-end}
.er-row[data-kind=person] > .er-msg{background:var(--bubble-me);border-color:transparent;border-radius:min(16px,var(--r-cap)) min(16px,var(--r-cap)) min(4px,var(--r-cap)) min(16px,var(--r-cap))}
.er-row[data-kind=haskap] > .er-msg{background:var(--raised);border:1px solid var(--line);border-style:solid;color:var(--ink);font-size:inherit;border-radius:min(4px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap))}
.er-av{flex:none;width:30px;height:30px;border-radius:min(50%,var(--r-cap));display:grid;place-items:center;font-size:11.5px;font-weight:700;margin-top:2px;background:var(--accent-fill);color:var(--on-accent)}
.er-decide{display:grid;gap:8px}.er-decide textarea{min-height:0;width:100%;box-sizing:border-box;font:inherit;font-size:13.5px}
/* A question its entry asked you: the planner's question card (page/new_planner.js npQuestion). */
.er-q{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px;background:var(--raised)}
.er-q h3{margin:0;font-size:15px;overflow-wrap:anywhere}.er-q p{margin:0}
.er-opt{display:grid;text-align:left;gap:2px;padding:8px 10px}.er-opt small{color:var(--dim)}
.er-q textarea{min-height:0;width:100%;box-sizing:border-box;font:inherit;font-size:13.5px}
.er-note{display:grid;gap:2px;margin-top:8px;padding:8px 10px;border-left:2px solid var(--accent);background:var(--accent-soft);border-radius:0 min(8px,var(--r-cap)) min(8px,var(--r-cap)) 0;font-size:13px;overflow-wrap:anywhere}
.er-note b{font-size:13.5px}.er-note > span{color:var(--dim)}.er-note .er-actions{margin-top:6px;gap:6px}
.er-panel > .composer.cmp-own{position:sticky;bottom:0}
.er-graph{height:min(640px,72vh);min-height:360px;display:flex;flex-direction:column;min-width:0}
.er-only{margin:0;font-size:13px}
.er-dv-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.er-dv-bar input[type=search]{flex:1 1 220px;min-width:0}
.er-dd{position:relative}.er-dd > summary{list-style:none;cursor:pointer;border:1px solid var(--line);border-radius:var(--r-ctl);padding:5px 10px;white-space:nowrap}
.er-dd > summary::-webkit-details-marker{display:none}
.er-dd-menu{position:absolute;right:0;top:calc(100% + 4px);z-index:30;display:grid;min-width:220px;padding:4px;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));box-shadow:var(--shadow-md)}
.er-dd-opt{display:block;text-align:left;border:0;background:transparent;padding:6px 10px;border-radius:min(6px,var(--r-cap));font:inherit;color:inherit;cursor:pointer}
.er-dd-opt[aria-checked=true]{background:var(--accent-soft)}.er-dd-opt[role=menuitemcheckbox]::before{content:'☐ '}.er-dd-opt[role=menuitemcheckbox][aria-checked=true]::before{content:'☑ '}
.er-totals{margin:0;font-size:13px}
.er-dv{display:grid;grid-template-columns:minmax(220px,1fr) 2fr;gap:12px;min-width:0}
.er-dv-list{display:grid;gap:4px;align-content:start;min-width:0;max-height:min(64dvh,640px);overflow:auto;border-right:1px solid var(--line-soft);padding-right:10px}
.er-dv-grp > summary{cursor:pointer;padding:6px 2px;font-size:13.5px}
.er-dv-row{display:grid;gap:1px;width:100%;justify-content:stretch;justify-items:start;text-align:left;border:0;border-radius:min(8px,var(--r-cap));padding:7px 10px;min-height:0;background:transparent;color:inherit;font:inherit;cursor:pointer;min-width:0}
.er-dv-row:hover{background:var(--panel)}.er-dv-row[aria-selected=true]{background:var(--accent-soft);box-shadow:inset 2px 0 0 var(--accent)}
.er-dv-name{font-size:14px;color:var(--ink);font-weight:500}.er-dv-row .er-dv-prog{justify-self:stretch}
.er-dv-row[data-pending] .er-dv-name{color:var(--dim)}.er-dv-meta{color:var(--dim);font-size:12.5px;overflow-wrap:anywhere}
.er-dv-prog{display:block;height:4px;background:var(--line-soft);border-radius:min(2px,var(--r-cap));overflow:hidden}.er-dv-prog > span{display:block;height:100%;background:var(--accent)}
.er-dv-view{border:1px solid var(--line);border-radius:var(--r-card);padding:10px 12px;display:grid;gap:8px;align-content:start;min-width:0}
.er-dv-vhead{display:grid;gap:2px}.er-dv-vhead h3{margin:0;font-size:15px}.er-dv-items{margin:0;padding-left:18px;font-size:13px;max-height:240px;overflow:auto}
.er-feed{list-style:none;margin:0;padding:0;max-height:min(62dvh,640px);overflow:auto;border-top:1px solid var(--line-soft);font-size:13px}
.er-feed li{display:grid;grid-template-columns:70px 120px 130px minmax(0,1fr);gap:10px;padding:6px 4px;border-bottom:1px solid var(--line-soft);align-items:baseline}
.er-feed time{font-family:var(--mono);color:var(--faint);font-size:12px}
.er-feed-kind{color:var(--link);font-weight:600;font-size:12.5px}.er-feed-who{color:var(--ink);font-weight:500;overflow-wrap:anywhere}
.er-feed-text{color:var(--dim);font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere;min-width:0}.er-feed li[data-refused] .er-feed-text{color:var(--st-failed)}
@media (max-width:700px){.er-feed li{grid-template-columns:62px minmax(0,1fr)}.er-feed-who,.er-feed-kind{grid-column:2}}
@media (max-width:640px){.er-dv{grid-template-columns:1fr}.er-dv-list{border-right:0;padding-right:0;max-height:none}}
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
  // A run of a plan: the way back to its conversation, as a breadcrumb.
  const crumbs = el('nav', 'er-crumbs'); crumbs.setAttribute('aria-label', 'Breadcrumb'); crumbs.dataset.part = 'entry-run-crumbs'; crumbs.hidden = true;
  // Its title: the plan's task title, else the entry's name (as the page's title in the gutter).
  const head = el('h2', 'er-title'); head.dataset.part = 'entry-run-title';
  const results = el('section'), happened = el('section'), output = el('section');
  const status = el('div', 'er-status'); status.dataset.part = 'entry-run-status';
  // What the last choice said: the chat's buttons' under them (kept across redraws), Pause's and
  // Stop's at the end of the status line.
  const say = el('p', 'dim er-said'); say.dataset.part = 'entry-run-said'; say.setAttribute('role', 'status');
  const statusSay = el('span', 'dim er-said'); statusSay.dataset.part = 'entry-run-status-said'; statusSay.setAttribute('role', 'status');
  const checksBox = el('section', 'er-checks'); checksBox.dataset.part = 'entry-run-checks'; checksBox.hidden = true;
  const publishBox = el('section', 'er-publish'); publishBox.dataset.part = 'entry-run-publish'; publishBox.hidden = true;
  const estimate = el('p', 'dim er-totals'); estimate.dataset.part = 'estimate-actual'; estimate.hidden = true;
  results.dataset.part = 'entry-run-results'; happened.dataset.part = 'entry-run-events';
  output.dataset.part = 'entry-run-output';
  // The tabs and their panels; the one chosen is kept for this run while the page is open.
  const tabs = el('div', 'er-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', 'Run'); tabs.dataset.part = 'entry-run-tabs';
  const panels = {};
  let chosen = 'chat';
  try { chosen = sessionStorage.getItem('er-tab:' + id) || 'chat'; } catch (e) { /* private window */ }
  const select = t => {
    chosen = t;
    try { sessionStorage.setItem('er-tab:' + id, t); } catch (e) { /* private window */ }
    for (const b of tabs.children) b.setAttribute('aria-selected', String(b.dataset.tab === t));
    for (const [k, p] of Object.entries(panels)) p.hidden = k !== t;
    if (t === 'workflow') erGraph(panels.workflow, id, graphHooks);
  };
  // The Workflow graph's step buttons: Watch its output opens Activity showing that step only; Ask
  // Haskap about it puts the question in the Chat's composer, not sent.
  const graphHooks = {
    watchStep: s => { select('activity'); activity.only(s.node, s.name); },
    askAbout: s => { select('chat'); chat.ask(s.text); }};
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
  let note = '';
  const again = () => { lastKey = ''; setTimeout(tick, 300); };
  const chat = erChat(panels.chat, id, v => entryRunStateMsg(v, () => note, n => { note = n; }, say, again, select));
  const delivered = el('div'); delivered.dataset.part = 'entry-run-deliverable-list';
  panels.deliverables.append(delivered, publishBox, checksBox, results);
  const activity = erActivity(panels.activity, id);
  panels.activity.querySelector('[data-part=entry-run-activity-totals]').after(estimate);
  panels.activity.append(happened, output);
  page.append(crumbs, head, status, tabs, ...Object.values(panels));
  select(ER_TABS.some(([t]) => t === chosen) ? chosen : 'chat');
  let lastKey = '', resultsKey = null, liveKey = '', dvKey = '';
  // Reads the run and redraws the parts whose content changed; schedules the next read while it
  // is under way (running, starting, or a process of this window still at work).
  const tick = async () => {
    if (mine !== renderSeq) return;
    let v;
    try { v = await api('/api/entry-runs/' + encodeURIComponent(id)); }
    catch (err) { if (err.message !== 'locked' && mine === renderSeq) { statusSay.textContent = 'Could not read this run: ' + err.message; if (!status.contains(statusSay)) status.append(statusSay); setTimeout(tick, ENTRY_RUN_POLL * 3); } return; }
    if (mine !== renderSeq) return;
    if (v.error) { statusSay.textContent = v.error; if (!status.contains(statusSay)) status.append(statusSay); return; }
    // Its live signals (GET .../live), for the chat's updates, the Activity feed and the status line.
    const live = await activity.read().catch(() => null);
    if (mine !== renderSeq) return;
    const key = JSON.stringify([v.state, v.busy, v.can, v.question, v.detail, v.events.length, v.output, v.pause_asked, v.applied, v.refused, v.publish, (v.searches || []).length, (v.browser || []).length, v.browser_approval, (v.asking || []).map(q => q.id).join(','), (v.checks || []).map(c => c.check + c.status), v.needs_you, (v.explanations || []).length, (v.estimate || {}).actual, (v.connect || []).map(n => n.id || n.account.id), v.can_again]);
    const lk = JSON.stringify([v.state, v.spent_usd, live && live.count, live && live.notes.length, v.previews, v.images]);
    if (key !== lastKey) {
      lastKey = key;
      $('#title').textContent = head.textContent = (v.plan && v.plan.title) || (v.entry || {}).name || 'Run';
      crumbs.textContent = ''; crumbs.hidden = !(v.plan && v.plan.conversation);
      if (!crumbs.hidden) {
        const a = el('a', null, 'Conversation'); a.href = '#planner/' + encodeURIComponent(v.plan.conversation);
        a.onclick = e => { e.preventDefault(); open('planner', v.plan.conversation); };
        crumbs.append(a, el('span', null, '/'), el('span', null, 'Run'));
        crumbs.lastChild.setAttribute('aria-current', 'page'); crumbs.children[1].setAttribute('aria-hidden', 'true');
      }
      entryRunEvents(happened, v);
      entryRunChecks(checksBox, v);
      entryRunEstimate(estimate, v);
      entryRunPublish(publishBox, v, again);
      output.textContent = '';
      if (v.output) output.append(el('h3', null, 'What it printed'), el('pre', 'er-output', v.output));
    }
    if (lk !== liveKey || key !== chat.key) { liveKey = lk; chat.key = key; erStatus(status, v, activity, statusSay, again); chat.draw(v, activity); }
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
    // (Also while it waits for something to be connected: its Connect is done in a pop-up.)
    if (['running', 'starting', 'waiting', 'paused'].includes(v.state) || v.busy || (v.connect || []).length) setTimeout(tick, ENTRY_RUN_POLL);
  };
  await tick();
}

// The estimate against what the run used (GET /api/entry-runs/<id>'s "estimate"), under the
// Activity totals when estimates are shown.
function entryRunEstimate(p, v){
  const est = v.estimate || {};
  p.hidden = !(est.shown && est.before && est.before.total && est.before.total.requests);
  if (p.hidden) return;
  const r = est.before.total.requests, a = est.actual || {};
  const range = r.low === r.high ? String(r.median) : r.low + '–' + r.high;
  p.textContent = 'Estimated ' + range + ' request' + (r.high === 1 ? '' : 's') + '; '
    + (v.state === 'ended' ? 'it used ' : 'used so far ') + (a.requests || 0)
    + (a.haskap ? ' (Haskap’s own: ' + a.haskap + ')' : '') + (a.usd != null ? ', ' + money(a.usd) : '') + '.';
}

// The status line, the one line above the tabs: a dot and where the run is in words, then what it
// runs, its model, how many steps work now, how long it has run, its model requests and what it
// spent of its limit (from its live signals); Pause and Stop while it can be.
function erStatus(box, v, activity, say, again){
  box.textContent = '';
  const steps = Object.values(activity.steps || {}), working = steps.filter(s => s.state === 'working').length;
  const evs = activity.all || [];
  const requests = evs.filter(e => e.kind === 'model' && !e.safety).length;
  const first = (evs[0] || {}).at || v.started, last = v.state === 'running' ? new Date().toISOString() : ((evs[evs.length - 1] || {}).at || first);
  const mins = first ? Math.max(0, Math.round((new Date(last) - new Date(first)) / 60000)) : null;
  const names = (v.steps || []).length > 1 ? v.steps.map(x => x.name) : [(v.entry || {}).name].filter(Boolean);
  const runs = names.length > 3 ? names.slice(0, 3).join(', ') + ' and ' + (names.length - 3) + ' more' : names.join(', ');
  const model = v.calls_model === false ? 'no model' : (v.model || '').split('/').pop();
  const parts = [runs, model, working ? working + (working === 1 ? ' step working' : ' steps working') : '',
    mins != null ? mins + ' min' : '', requests ? requests + (requests === 1 ? ' request' : ' requests') : '',
    v.spent_usd != null ? money(v.spent_usd) + (v.max_usd != null ? ' of ' + money(v.max_usd) : '')
      : v.max_usd != null ? 'up to ' + money(v.max_usd) : '',
    // Its images: how many, what they cost and which connection paid (within the run's limit).
    v.images ? v.images.count + (v.images.count === 1 ? ' image ' : ' images ') + money(v.images.usd) + ', ' + v.images.paid_by : ''].filter(Boolean);
  const dot = el('span', 'er-dot'); dot.setAttribute('aria-hidden', 'true');
  dot.dataset.state = v.state === 'running' || v.state === 'starting' ? 'working' : v.state === 'waiting' || v.state === 'paused' ? 'waiting'
    : v.state === 'ended' && v.outcome === 'completed' ? 'completed' : v.state === 'ended' ? 'failed' : 'planned';
  const words = el('b', null, entryRunStateWords(v.state, v.outcome)); words.dataset.part = 'entry-run-state-words';
  box.append(dot, words);
  if (parts.length) box.append(el('span', 'er-status-facts', parts.join(' · ')));
  const acts = el('span', 'er-status-acts'); acts.dataset.part = 'entry-run-controls';
  if (v.can && v.can.pause) { const b = el('button', 'ghost small', 'Pause'); b.type = 'button'; b.dataset.control = 'pause';
    b.title = v.pause_asked ? 'It pauses when the step running now ends.' : 'Pauses it when the step running now ends.';
    b.disabled = !!v.pause_asked; b.onclick = () => { b.disabled = true; entryRunAct(v, 'pause', {}, say, again); }; acts.append(b); }
  if (v.can && v.can.stop) { const b = el('button', 'ghost small danger', 'Stop'); b.type = 'button'; b.dataset.control = 'stop';
    b.title = 'Ends it now, with its whole sandbox. Its records stay.';
    b.onclick = () => { if (!confirm('Stop this run now? Its sandbox is ended; what it recorded stays, and you can resume it later.')) return;
      b.disabled = true; entryRunAct(v, 'stop', {}, say, again); }; acts.append(b); }
  // Its live previews (harness.ui.previews): each server listening in its jail now, opened on
  // the same port of this computer for this browser in a new tab.
  for (const pv of v.previews || []) {
    const b = el('button', 'ghost small', 'Open live preview (port ' + pv.port + ')'); b.type = 'button';
    b.dataset.control = 'preview'; b.dataset.port = String(pv.port);
    b.title = 'Opens what it serves on port ' + pv.port + ' in its sandbox, in a new tab, while it runs.';
    b.onclick = async () => {
      const tab = window.open('', '_blank');
      const out = await post('/api/run/' + encodeURIComponent(v.run_id) + '/preview', {step: pv.step, port: pv.port}).catch(err => reachError(err));
      if (out.url && tab) tab.location = out.url; else { if (tab) tab.close(); say.textContent = out.error || ''; }
    };
    acts.append(b);
  }
  if (acts.childElementCount) box.append(acts);
  box.append(say);
}

// The Chat tab: Haskap's updates on the run as its messages (each step starting and ending,
// Haskap's checks, a step held; updates that follow one another are one message), your notes to a
// step (each a card that says it goes into the step's next model request, and then which request
// carried it), Haskap's proposals to put one of your agents in after a step (Approve, Not now),
// last where the run is now with what you can do (stateOf(v): the decision it waits for, why it
// stopped, Resume), and the composer (page/composer.js: voice, @ for an agent, the model). A
// message goes to the step working now as a note (POST .../steer); one that @mentions an agent
// asks Haskap to put it in (POST .../propose). Returns {draw(v, activity), key}.
function erChat(panel, id, stateOf){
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
  // One message: Haskap's (its mark, its name and time) or yours (on the right).
  const msg = (who, at, body) => {
    const row = el('div', 'er-row'); row.dataset.kind = who;
    const d = el('div', 'np-msg er-msg'); d.dataset.who = who;
    if (who === 'haskap') { const av = el('span', 'er-av', 'H'); av.setAttribute('aria-hidden', 'true'); row.append(av);
      d.append(el('div', 'np-who', 'Haskap' + (at ? ' · ' + whenText(at).split(' ').pop() : ''))); }
    d.append(...body); row.append(d); return row;
  };
  const draw = async (view, activity) => {
    v = view || v; act = activity || act;
    try { proposals = (await api('/api/entry-runs/' + encodeURIComponent(id) + '/proposal')).proposals || []; } catch (e) { proposals = []; }
    // rows: [time, who, kind (text: an update that may join the one before; card), element]
    const rows = [];
    const steps = new Map((v.steps || []).map(s => [s.id || s.node, s]));
    // (Haskap's own check steps, such as check-security-review, by what they are.)
    const own = node => /^check-/.test(node || '');
    const name = node => ((steps.get(node) || {}).name)
      || (own(node) ? 'Haskap’s ' + node.slice(6).replace(/-\d+$/, '').replace(/-/g, ' ') : node);
    for (const e of act.all || []) {
      if (e.kind === 'step') rows.push([e.at, 'haskap', 'text', e.state === 'working' ? (own(e.node) ? name(e.node) + ' started.' : name(e.node) + ' started in its sandbox.')
        : name(e.node) + (e.state === 'completed' ? ' finished.' : ' ended ' + e.state + '.')]);
      else if (e.kind === 'check' && e.check === 'checks') rows.push([e.at, 'haskap', 'text', e.text + '.']);
      else if (e.kind === 'control' && ['step_boundary', 'spending_cap', 'stop'].includes(e.control)) rows.push([e.at, 'haskap', 'text', sentence(e.text)]);
      // A step its model declined (its safety rules), moved to another family's provider or stopped: its own message.
      else if (e.kind === 'control' && e.control === 'model_moved') rows.push([e.at, 'haskap', 'card', el('div', null, e.text)]);
      // A question its entry asked you (its card is in the last message while it waits), your
      // answer in your own words, or that none came.
      else if (e.kind === 'control' && e.control === 'question') {
        if (e.status === 'asked') rows.push([e.at, 'haskap', 'card', el('div', null, name(e.node) + ' asked you: “' + e.question + '”' + ((e.choices || []).length ? ' (' + e.choices.join(' · ') + ')' : ''))]);
        else if (e.status === 'answered') rows.push([e.at, 'person', 'card', el('div', null, e.answer || '')]);
        else rows.push([e.at, 'haskap', 'text', sentence(e.text)]);
      }
      else if (e.kind === 'note') {
        // (The person's own words first, when the note was theirs and is no longer waiting.)
        if (e.by === 'person' && !(act.notes || []).some(n => n.id === e.note_id)) rows.push([e.posted || e.at, 'person', 'card', el('div', null, e.note || '')]);
        rows.push([e.at, 'haskap', 'card', erNoteCard(name(e.node), e.note || '', (e.via === 'proxy' ? 'added to its model request ' + e.request_id
          : e.via === 'session' ? 'given as a message in its own session' : 'given before its next command') + ' · recorded')]);
      }
    }
    for (const n of act.notes || []) {
      rows.push([n.posted, 'person', 'card', el('div', null, n.text)]);
      const d = el('div'); d.append(el('div', null, n.step ? 'Done. Haskap will add your note to ' + name(n.step) + '’s next model request:'
        : 'Done. Haskap will give your note to the step that runs next, with its next model request:'),
        erNoteCard(n.step ? name(n.step) : 'the next step', n.text, 'goes into its next request · recorded'));
      rows.push([n.posted, 'haskap', 'card', d]);
    }
    for (const p of proposals) {
      const at = new Date((p.at || 0) * 1000).toISOString();
      rows.push([at, 'person', 'card', el('div', null, p.text || '@' + p.handle)]);
      const d = el('div'); d.append(el('div', null, 'I can put ' + p.name + ' after ' + p.after_name + '. It looks at what that step made and passes it on, or sends it back with what to change, at most twice.'),
        erProposal(id, p, () => draw(v, act)));
      rows.push([at, 'haskap', 'card', d]);
    }
    rows.sort((a, b) => String(a[0]).localeCompare(String(b[0])));
    list.textContent = '';
    // Updates that follow one another, within a few minutes, are one message.
    let last = null;
    for (const [at, who, kind, body] of rows) {
      if (kind === 'text' && last && last.kind === 'text' && Math.abs(new Date(at) - new Date(last.at)) < 5 * 60000) {
        last.p.textContent += ' ' + body; continue;
      }
      const b = kind === 'text' ? el('div', null, body) : body;
      list.append(msg(who, at, [b]));
      last = kind === 'text' ? {kind, at, p: b} : null;
    }
    // Where the run is now, and what you can do.
    const now = stateOf(v);
    if (now) list.append(msg('haskap', '', [now]));
    if (!list.childElementCount) list.append(el('p', 'dim', 'Nothing yet.'));
    if (cmp) cmp.refresh();
  };
  // Puts text in the composer, ready to send or change, without sending it (the Workflow graph's
  // "Ask Haskap about it").
  const ask = text => {
    if (!cmp) return;
    cmp.input.value = text; cmp.input.dispatchEvent(new Event('input', {bubbles: true}));
    cmp.focus(); cmp.input.selectionStart = cmp.input.selectionEnd = text.length;
  };
  return {draw, ask, key: ''};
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
// while it runs); a step clicked shows in the graph's details panel what it is doing now, with
// Watch its output and Ask Haskap about it (hooks.watchStep, hooks.askAbout: the page's).
function erGraph(panel, id, hooks){
  if (panel.dataset.mounted === '1' || !window.HaskapGraph) return;
  panel.dataset.mounted = '1';
  panel.append(el('p', 'dim', 'Click a step for its details and what it is making right now.'));
  const box = el('div', 'er-graph'); box.dataset.part = 'entry-run-graph'; panel.append(box);
  const g = window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(id) + '/graph',
    {key: 'entry-run-graph-' + id, preview: false, remember: false, poll: true, fill: true,
     watchStep: hooks && hooks.watchStep, askAbout: hooks && hooks.askAbout,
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
    b.onclick = () => { value = k; lab.textContent = 'Show: ' + t; for (const x of menu.querySelectorAll('[role=menuitemradio]')) x.setAttribute('aria-checked', String(x === b)); shut(); onChange(value, sw); };
    menu.append(b);
  }
  for (const [k, t] of switches) {
    const b = el('button', 'er-dd-opt', t); b.type = 'button'; b.setAttribute('role', 'menuitemcheckbox'); b.setAttribute('aria-checked', String(sw[k])); b.dataset.value = k;
    b.onclick = () => { sw[k] = !sw[k]; b.setAttribute('aria-checked', String(sw[k])); onChange(value, sw); };
    menu.append(b);
  }
  d.append(menu);
  // It opens and closes with the menus' motion (page/00_menu_motion.js): closing fades it, then
  // folds the <details>; a press on the button while it fades opens it again; the second click of
  // a double-click keeps it open.
  function shut() { if (d.open) uiMenuClose(menu, {done: () => { d.open = false; }}); }
  sm.addEventListener('click', e => {
    e.preventDefault();
    if (uiMenuRepeat(e)) return;
    if (!d.open) { d.open = true; uiMenuOpen(menu, sm); }
    else if (menu.dataset.uiMenu === 'closing') uiMenuOpen(menu, sm); else shut();
  });
  d.addEventListener('toggle', () => { if (d.open && !menu.dataset.uiMenu) uiMenuOpen(menu, sm); });
  return d;
}

// The Deliverables tab (GET .../deliverables): grouped by the entry that made them in the
// workflow's order; a set is one row with its progress; search and one "Show: … ▾" menu (kinds,
// and whether what is still to come is shown); one viewer beside the list. Open (only what Haskap
// can show; a code change as its diff) opens it in a centred pop-up; Download is always there.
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
    if (d.view === 'code-diff' && d.items.length) {
      // A code change is shown as its diff, from what the run recorded.
      const o = el('button', 'ghost small', 'Open'); o.type = 'button'; o.dataset.part = 'entry-run-deliverable-open';
      o.onclick = () => erOpenDiff(id, d, g); acts.append(o);
    } else if (d.renderable && item.n != null) {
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
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'er-pop-head'); h.replaceWith(head);
  const close = el('button', 'ghost small', 'Close'); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close);
  const by = el('p', 'er-pop-by'); by.dataset.part = 'pop-by'; head.after(by);
  try {
    const out = await api('/api/run/' + encodeURIComponent(id) + '/results');
    const x = (out.results || []).find(r => r.n === n);
    if (x) { const card = resultCard(id, x); const meta = card.querySelector('.res-head .dim'); if (meta) by.textContent = meta.textContent; s.body.append(card); }
    else s.body.append(el('p', 'dim', 'It cannot be shown here: download it.'));
  } catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); }
}

// How many lines of one file a code change's pop-up shows before "Show more", and how many more
// each press shows.
const ER_DIFF_FOLD = 300;
// What each kind of file change is called.
const ER_DIFF_STATE = {added: 'New file', removed: 'Deleted', changed: 'Changed'};

// One file of a code change (GET .../change: {path, old_path, status, binary, added, removed,
// hunks: [{header, lines: [[kind, old, new, text]]}], cut}) as a section: its path, what happened
// to it and how many lines, then its lines numbered (the first ER_DIFF_FOLD; "Show more" shows the
// rest a fold at a time). Returns the element.
function erDiffFile(f){
  const sec = el('section', 'er-diff-file'); sec.dataset.part = 'entry-run-diff-file'; sec.dataset.path = f.path;
  const head = el('div', 'er-diff-fhead');
  const name = f.status === 'removed' ? f.old_path || f.path : f.path;
  head.append(el('span', 'er-diff-path', name), el('span', 'er-diff-state', ER_DIFF_STATE[f.status] || 'Changed'));
  if (!f.binary) head.append(el('span', 'add', '+' + f.added), el('span', 'del', '−' + f.removed));
  sec.append(head);
  if (f.binary) { sec.append(el('p', 'dim er-diff-said', 'A binary file: it cannot be shown as lines.')); return sec; }
  const rows = [];
  for (const h of f.hunks || []) {
    rows.push(['hunk', null, null, h.header]);
    for (const ln of h.lines || []) rows.push(ln);
  }
  if (!rows.length) { sec.append(el('p', 'dim er-diff-said', 'No lines changed (its mode or name only).')); return sec; }
  const box = el('div', 'er-diff-lines'); box.dataset.part = 'entry-run-diff-lines';
  const sign = {add: '+', del: '−', ctx: '', hunk: '', note: ''};
  let shown = 0;
  const more = el('p', 'er-diff-more');
  const draw = upto => {
    for (; shown < Math.min(upto, rows.length); shown++) {
      const [kind, a, b, text] = rows[shown];
      const r = el('div', 'dl-' + kind); r.dataset.kind = kind;
      r.append(el('span', 'n', a == null ? '' : String(a)), el('span', 'n', b == null ? '' : String(b)), el('span', 's', sign[kind] || ''), el('span', 't', text));
      box.append(r);
    }
    more.textContent = '';
    const left = rows.length - shown;
    if (left > 0) {
      const b = el('button', 'ghost small', 'Show more'); b.type = 'button'; b.dataset.part = 'entry-run-diff-more';
      b.onclick = () => draw(shown + ER_DIFF_FOLD);
      more.append(b, el('span', 'dim', left + ' more line' + (left === 1 ? '' : 's') + ' of this file'));
    }
    more.hidden = left <= 0;
  };
  draw(ER_DIFF_FOLD);
  sec.append(box, more);
  if (f.cut) sec.append(el('p', 'dim er-diff-said', f.cut + ' more line' + (f.cut === 1 ? '' : 's') + ' of this file are too many to show here.'));
  return sec;
}

// Opens code change d of run id (made by group g's entry) in a centred pop-up: its diff from what
// the run recorded (GET .../change), one section per file; Escape or a click outside closes it.
async function erOpenDiff(id, d, g){
  const s = sheet(d.name, 'er-pop er-diff-pop');
  s.wrap.dataset.part = 'entry-run-deliverable-popup';
  const h = s.wrap.querySelector('.sheet > h3'), head = el('div', 'er-pop-head'); h.replaceWith(head);
  const close = el('button', 'ghost small', 'Close'); close.type = 'button'; close.dataset.part = 'pop-close'; close.onclick = s.close;
  head.append(h, close);
  const meta = el('p', 'er-pop-meta er-diff-sum'); meta.dataset.part = 'entry-run-diff-summary'; head.after(meta);
  meta.append(el('span', null, g.entry_name + (d.version ? ' · Version ' + d.version : '')));
  let out;
  try { out = await api('/api/entry-runs/' + encodeURIComponent(id) + '/change'); }
  catch (e) { s.body.append(el('p', 'problem', String(e.message || e))); return; }
  const files = out.files || [];
  if (files.length) meta.append(el('span', null, files.length + (files.length === 1 ? ' file' : ' files')), el('span', 'add', '+' + out.added), el('span', 'del', '−' + out.removed));
  if (out.source_words) meta.append(el('span', null, out.source_words));
  if (!files.length) { s.body.append(el('p', 'dim', out.why || 'It changed no file.')); return; }
  for (const f of files) s.body.append(erDiffFile(f));
  if (out.truncated) s.body.append(el('p', 'dim', 'The change is longer than Haskap shows here; the rest is in the run’s patch.'));
}

// The kinds the Activity menu shows.
const ER_ACT_KINDS = [['all', 'All'], ['model', 'Model requests'], ['tool', 'Tool calls'], ['command', 'Commands'], ['file', 'Files'], ['check', 'Haskap checks'], ['note', 'Steering']];

// The Activity tab: every model request, tool call, command check, file, Haskap check and note of
// the run (its live signals, GET .../live, read with its cursor so only what is new is fetched),
// newest first; search and one "Show: … ▾" menu; a totals line. Returns {read() (reads what is new;
// resolves to {count, files, notes}), only(node, name) (one step's activity only; '' for all),
// all, steps, notes}.
function erActivity(panel, id){
  const st = {q: '', kind: 'all'};
  const bar = el('div', 'er-dv-bar');
  const q = el('input'); q.type = 'search'; q.placeholder = 'Search activity'; q.setAttribute('aria-label', 'Search activity'); q.dataset.part = 'entry-run-activity-search';
  const menu = erShowMenu(ER_ACT_KINDS, [], k => { st.kind = k; filter(); }, 'entry-run-activity-show');
  bar.append(q, menu);
  const totals = el('p', 'dim er-totals'); totals.dataset.part = 'entry-run-activity-totals';
  const feed = el('ul', 'er-feed'); feed.dataset.part = 'entry-run-activity-feed';
  // One step's activity only (the Workflow graph's Watch its output), said, with Show everything.
  const onlyBar = el('p', 'er-only'); onlyBar.dataset.part = 'entry-run-activity-only'; onlyBar.hidden = true;
  panel.append(bar, onlyBar, totals, feed);
  const words = {model: 'Model request', tool: 'Tool call', command: 'Command', file: 'File', check: 'Haskap check', note: 'Steering', step: 'Step', control: 'Control'};
  const me = {all: [], steps: {}, notes: [], cursor: ''};
  const filter = () => {
    const text = q.value.trim().toLowerCase();
    for (const li of feed.children) li.hidden = (st.kind !== 'all' && li.dataset.kind !== st.kind) || (text && !li.textContent.toLowerCase().includes(text))
      || (!!st.node && li.dataset.node !== st.node);
  };
  // Shows only step node's activity (name: what the step is called), or everything again (node '').
  me.only = (node, name) => {
    st.node = node || '';
    onlyBar.textContent = ''; onlyBar.hidden = !st.node;
    if (st.node) {
      const all = el('button', 'link small', 'Show everything'); all.type = 'button'; all.dataset.part = 'entry-run-activity-all';
      all.onclick = () => { me.only(''); q.focus(); };
      onlyBar.append(el('span', null, 'Showing ' + (name || 'one step') + ' only. '), all);
      all.focus();
    }
    filter();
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
        // (A step moved to another model is Activity too: a control the person should see.)
        if (e.kind === 'step' || (e.kind === 'control' && e.control !== 'model_moved')) continue;
        const li = el('li'); li.dataset.kind = e.kind; li.dataset.id = e.id; li.dataset.node = e.node || '';
        const t = el('time', null, whenText(e.at).split(' ').pop()); t.dateTime = e.at;
        // (Haskap's own check steps by what they are; the others by their entry.)
        const who = /^check-/.test(e.node || '') ? 'Haskap’s ' + e.node.slice(6).replace(/-\d+$/, '').replace(/-/g, ' ')
          : e.kind === 'check' && !e.entry ? 'Haskap' : e.entry || e.node || '';
        if (/^Refused/.test(e.text || '')) li.dataset.refused = '1';
        li.append(t, el('span', 'er-feed-kind', words[e.kind] || e.kind), el('span', 'er-feed-who', who), el('span', 'er-feed-text', e.text));
        feed.prepend(li);
      }
    } while (got.more);
    sumUp(); filter();
    return {count: me.all.length, files: me.all.filter(e => e.kind === 'file').length, notes: me.notes};
  };
  return me;
}

// POSTs action of run v (decide, pause, resume, stop) with body; says the answer in say and calls
// again() to read the run anew.
async function entryRunAct(v, action, body, say, again){
  say.textContent = '…';
  const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/' + action, body || {}).catch(err => reachError(err));
  say.textContent = out.error || out.words || '';
  again();
}

// Haskap's last message in the Chat: where the run is now and what you can do, as its words and
// plain buttons. While it waits for you: the question, why (your approval mode), what to change
// and Approve, Ask for changes, Reject; a browser stopped before a login: Approve or Decline;
// paused or stopped: why, a new spending limit when it ran out, where the rest runs, Resume; ended:
// how, with Look at what it made and, for a plan, Start it again with changes. Haskap's "needs you"
// reasons (harness.host.needs_you) and Explain this (its level chosen on the card) go with it.
// Returns: the message's body (data-part entry-run-state), or null while nothing is to be said.
function entryRunStateMsg(v, getNote, setNote, say, again, select){
  const box = el('div', 'er-state'); box.dataset.part = 'entry-run-state'; box.dataset.state = v.state;
  const c = v.needs_you;
  const lead = el('div', 'er-state-lead');
  if (c) { lead.append(el('b', null, sentence(c.title))); if (c.what && !c.title.includes(c.what)) lead.append(' ' + sentence(c.what)); }
  else if (v.state === 'ended') lead.textContent = sentence(v.detail || entryRunStateWords(v.state, v.outcome));
  else if (v.state === 'paused') lead.textContent = v.reason === 'budget' ? 'It reached its spending limit: ' + sentence(v.detail) + ' Raise the limit to go on.'
    : 'Paused before its next step. Resume it when you are ready.';
  else if (v.state === 'interrupted') lead.textContent = 'It stopped without reaching a safe point. Resuming runs the step it was on again.';
  else if (v.state === 'stopped') lead.textContent = 'You stopped it, with its whole sandbox. Resuming runs the step it was on again.';
  else if (v.state === 'not_started') { lead.className = 'problem'; lead.textContent = 'It did not start. What it printed is in Activity.'; }
  else if (v.state === 'running' && (v.asking || []).length) lead.textContent = (v.asking.length === 1 ? 'It asks you a question.' : 'It asks you ' + v.asking.length + ' questions.') + ' The run is held until you answer' + (v.pause_asked ? ', and stays paused after that until you resume it.' : '.');
  else if (v.state === 'running' && v.pause_asked) lead.textContent = 'It pauses when the step running now ends.';
  else if (v.state === 'starting') lead.append(uiWorkingLine('span', 'Starting…'));
  else if (v.state === 'waiting' && v.can.decide) lead.textContent = sentence(v.question || 'Approve this work?');
  if (lead.childNodes.length) box.append(lead);
  if (c) {
    const why = (c.why || []).filter(w => !c.title.includes(w));
    if (why.length) { const ul = el('ul', 'er-why'); ul.dataset.part = 'needs-you'; for (const w of why) ul.append(el('li', null, sentence(w))); box.append(ul); }
  }
  if (v.state === 'ended' && v.applied) box.append(el('p', null, 'The change is on branch ' + v.applied.branch + ' of ' + v.applied.repo + '. Your working tree was not touched.'));
  if (v.busy && v.state !== 'running' && v.state !== 'starting') box.append(uiWorkingLine('p', 'Haskap is acting on your last choice…'));
  if (v.refused) { const p = el('p', 'problem', 'Your last choice was refused: ' + sentence(v.refused)); p.dataset.part = 'entry-run-refused'; box.append(p); }
  const ba = v.browser_approval;
  if (ba) {
    // Its browser was stopped before a login, a payment or a purchase: only your answer lets it
    // go on (no approval mode answers it).
    const d = el('div', 'er-decide'); d.dataset.part = 'entry-run-browser-approval';
    d.append(el('p', null, sentence(ba.question)));
    d.append(el('p', 'dim', 'The run is held until you answer. Declining sends nothing; the entry is told it was not done.'));
    const row = el('div', 'er-actions');
    for (const [dec, words, cls] of [['approve', 'Approve', 'primary small'], ['decline', 'Decline', 'ghost small danger']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = () => { for (const x of row.querySelectorAll('button')) x.disabled = true;
        entryRunAct(v, 'approve-action', {id: ba.id, decision: dec}, say, again); };
      row.append(b);
    }
    d.append(row); box.append(d);
  }
  // Each question its entry asked you (harness.entries.ask_person), as a question card.
  for (const q of v.asking || []) box.append(erQuestion(v, q, say, again));
  if (v.can.decide) {
    const d = el('div', 'er-decide'); d.dataset.part = 'entry-run-decide';
    const am = v.approval_mode || {};
    if (am.why) d.append(el('p', 'dim', 'Your approval mode' + (am.mode_name ? ' (' + am.mode_name + ')' : '') + ': ' + sentence(am.why) + ' Its deliverables are in Deliverables: read them first.'));
    if (v.not_reviewed) { const nr = el('p', 'problem', 'Not reviewed: ' + sentence(v.not_reviewed)); nr.dataset.part = 'entry-run-not-reviewed'; d.append(nr); }
    const ta = el('textarea'); ta.value = getNote(); ta.oninput = () => setNote(ta.value); ta.dataset.part = 'entry-run-note'; ta.maxLength = 4000; ta.rows = 2;
    ta.placeholder = 'What to change, if you ask for changes'; ta.setAttribute('aria-label', 'What to change, if you ask for changes');
    d.append(ta);
    const row = el('div', 'er-actions');
    for (const [dec, words, cls] of [['approve', 'Approve', 'primary small'], ['revise', 'Ask for changes', 'ghost small'], ['reject', 'Reject', 'ghost small danger']]) {
      const b = el('button', cls, words); b.type = 'button'; b.dataset.decision = dec;
      b.onclick = () => {
        if (dec === 'revise' && !ta.value.trim()) { say.textContent = 'Say what to change in the box above Ask for changes.'; ta.focus(); return; }
        for (const x of row.querySelectorAll('button')) x.disabled = true;
        entryRunAct(v, 'decide', {decision: dec, note: ta.value}, say, () => { setNote(''); again(); });
      };
      row.append(b);
    }
    d.append(row); box.append(d);
  }
  // What it needs connected that is not, with Connect in place: its entry's own account (its
  // Connect pop-up) or a connection in Model providers (its Connect pop-up); once connected,
  // Resume or Run it again below goes on.
  const needs = entryRunConnect(v, again);
  if (needs) box.append(needs);
  const row = el('div', 'er-actions');
  if (v.can_again && !(v.connect || []).length) {
    const b = el('button', 'primary small', 'Run it again'); b.type = 'button'; b.dataset.part = 'entry-run-again';
    b.onclick = async () => { b.disabled = true; say.textContent = 'Starting it again…';
      const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/again', {}).catch(e => reachError(e));
      if (out && out.run_id) { open('entryrun', out.run_id); return; }
      say.textContent = (out && out.error) || 'It could not be started again.'; b.disabled = false; };
    row.append(b);
  }
  if (v.can.resume) {
    let usd = null;
    if (v.reason === 'budget') { usd = el('input'); usd.type = 'number'; usd.min = '0.01'; usd.step = '0.5'; usd.value = String((Number(v.max_usd) || 5) * 2);
      usd.setAttribute('aria-label', 'New spending limit (US dollars)'); usd.dataset.part = 'entry-run-usd'; row.append(usd); }
    // Where the steps still to run go: this computer, or a machine every one can run on
    // (the others say why); offered only when there is a choice.
    let where = null;
    const places = v.compute || [];
    if (places.length > 1) {
      where = el('select'); where.dataset.part = 'entry-run-compute'; where.setAttribute('aria-label', 'Where the rest runs');
      for (const p of places) { const o = el('option', null, p.name + (p.startable ? '' : ' (' + sentence(p.why).replace(/\.$/, '') + ')'));
        o.value = p.id; o.disabled = !p.startable; where.append(o); }
      const now = v.where ? v.where.id : 'local';
      where.value = places.some(p => p.id === now && p.startable) ? now : ((places.find(p => p.startable) || {}).id || '');
      row.append(where);
    }
    const b = el('button', 'primary small', usd ? 'Raise the limit and resume' : 'Resume'); b.type = 'button'; b.dataset.control = 'resume';
    b.onclick = () => { b.disabled = true;
      entryRunAct(v, 'resume', {...(usd ? {max_usd: usd.value} : {}), ...(where && where.value ? {compute: where.value} : {})}, say, again); };
    row.append(b);
  }
  if (v.state === 'ended' && v.outcome !== 'completed' && v.plan && v.plan.conversation) {
    const b = el('button', 'ghost small', 'Start it again with changes'); b.type = 'button'; b.dataset.part = 'entry-run-restart';
    b.onclick = () => open('planner', v.plan.conversation); row.append(b);
  }
  if (v.state === 'ended' || (c && (c.options || []).some(o => o.id === 'results'))) {
    const b = el('button', 'ghost small', 'Look at what it made'); b.type = 'button'; b.dataset.part = 'entry-run-look';
    b.onclick = () => { select('deliverables'); document.getElementById('er-tab-deliverables').focus(); }; row.append(b);
  }
  const ex = v.explain || {};
  if (c && ex.enabled) {
    const b = el('button', 'link small', 'Explain this'); b.type = 'button'; b.dataset.part = 'needs-you-ask';
    b.title = 'Explains it with the Explain Simply skill, on a small model of this run’s connection, on its spending limit (choose how much it says beside it)';
    b.disabled = !!v.busy;
    // How much it says, chosen here (the choice is kept as the next card's default).
    const lvl = el('select', 'small'); lvl.setAttribute('aria-label', 'How to explain it'); lvl.dataset.part = 'needs-you-level';
    for (const l of ex.levels || []) { const o = el('option', null, l.name); o.value = l.id; lvl.append(o); }
    lvl.value = ex.level || 'short';
    lvl.onchange = () => { ex.level = lvl.value; post('/api/run-help', {explain: {level: lvl.value}}).catch(() => null); };
    b.onclick = async () => { b.disabled = true; say.textContent = 'Asking…';
      const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/explain', {level: lvl.value || 'short'}).catch(e => reachError(e));
      say.textContent = (out && (out.error || out.words)) || ''; setTimeout(again, 1500); };
    if ((ex.levels || []).length) row.append(lvl);
    row.append(b);
  }
  if (row.childElementCount) box.append(row);
  for (const x of (v.explanations || []).slice(-2)) {
    // An explanation is the explain-simply skill's Markdown (its headings and bold labels).
    const p = x.status === 'explained' ? md(x.text) : el('p', 'problem', 'It could not be explained: ' + sentence(x.why || 'no answer'));
    if (x.status === 'explained') p.classList.add('er-explained');
    p.dataset.part = 'needs-you-said';
    box.append(p);
  }
  if (!box.childElementCount && !say.textContent) return null;
  box.append(say);
  return box;
}

// Returns: run v's Connect in place (data-part entry-run-connect): one line per account or
// connection it needs that is not connected, each with Connect; null when it needs none.
// again() redraws the page after a change.
function entryRunConnect(v, again){
  const list = v.connect || [];
  if (!list.length) return null;
  const box = el('div'); box.dataset.part = 'entry-run-connect';
  const who = (v.entry && v.entry.name) || 'This run';
  for (const n of list) {
    const r = el('div', 'es-inline'); r.dataset.part = 'entry-run-connect-row'; r.dataset.kind = n.kind;
    const b = el('button', 'small primary', 'Connect'); b.type = 'button'; b.dataset.part = 'entry-run-connect-button';
    if (n.kind === 'account') {
      r.dataset.account = n.account.id;
      r.append(el('span', null, who + ' needs your ' + n.account.name + ', which isn’t connected.'));
      b.onclick = () => entryAccountPop(n.account, acc => { if (acc && acc.connected) again(); });
    } else {
      r.dataset.route = n.id;
      r.append(el('span', null, who + ' needs ' + n.name + ', which isn’t connected.'));
      b.onclick = async () => { await openConnect(n.id); };
    }
    r.append(b); box.append(r);
  }
  box.append(el('p', 'dim', v.can.resume ? 'Connect it, then Resume.' : v.can_again ? 'Connect it, then run it again.' : 'Connect it, then start it again.'));
  return box;
}

// A question the run's entry asked you while it runs (v.asking, harness.entries.ask_person), in
// the planner's question-card style (page/new_planner.js npQuestion): the question, each
// choice as a button, and a box for your own answer (or, with choices only, a note sent with
// the choice). Sending posts .../answer {id, choice, answer}; the run is held until then.
// Returns: the card (data-part entry-run-question).
const ER_ANSWER_DRAFTS = new Map();
function erQuestion(v, q, say, again){
  const sec = el('section', 'er-q'); sec.dataset.part = 'entry-run-question'; sec.dataset.question = q.id;
  sec.append(el('h3', null, 'Question: ' + q.question));
  const choices = q.choices || [];
  const box = el('textarea'); box.rows = 2; box.maxLength = 4000; box.dataset.part = 'entry-run-answer';
  // What you have typed is kept while the page redraws.
  box.value = ER_ANSWER_DRAFTS.get(q.id) || ''; box.oninput = () => ER_ANSWER_DRAFTS.set(q.id, box.value);
  const words = choices.length ? (q.other ? 'Or write your own answer (with a choice, it goes with it as a note)' : 'Add a note (optional)') : 'Your answer';
  box.placeholder = words; box.setAttribute('aria-label', words);
  const lock = () => { for (const x of sec.querySelectorAll('button, textarea')) x.disabled = true; };
  choices.forEach((o, i) => {
    const b = el('button', 'ghost er-opt'); b.type = 'button'; b.dataset.choice = String(i);
    b.append(el('b', null, o.label));
    if (o.detail) b.append(el('small', null, o.detail));
    b.onclick = () => { lock(); entryRunAct(v, 'answer', {id: q.id, choice: i, answer: box.value}, say, again); };
    sec.append(b);
  });
  sec.append(box);
  if (q.other || !choices.length) {
    const row = el('div', 'er-actions');
    const send = el('button', choices.length ? 'ghost small' : 'primary small', 'Send answer'); send.type = 'button'; send.dataset.part = 'entry-run-answer-send';
    send.onclick = () => {
      if (!box.value.trim()) { say.textContent = choices.length ? 'Choose an answer above, or write your own first.' : 'Write your answer first.'; box.focus(); return; }
      lock(); entryRunAct(v, 'answer', {id: q.id, choice: null, answer: box.value}, say, again);
    };
    row.append(send); sec.append(row);
  }
  sec.append(el('p', 'dim', 'From ' + (q.entry_id || 'the entry') + '. The run is held until you answer'
    + (q.max_s ? '; with no answer in ' + Math.round(q.max_s / 60) + ' minutes it is told none came.' : '.')));
  return sec;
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
  // (Open or closed as the person left it, across redraws.)
  const was = box.querySelector(':scope > details.er-more');
  box.textContent = '';
  if (!v.events.length) return;
  const more = el('details', 'er-more'); more.open = !!(was && was.open);
  more.append(el('summary', null, 'What happened, step by step'));
  const ul = el('ul', 'er-events');
  for (const x of v.events) { const li = el('li'); li.dataset.event = x.event; const t = el('time', null, whenText(x.at).split(' ').pop()); t.dateTime = x.at; t.title = whenText(x.at);
    li.append(t, el('span', null, x.text)); ul.append(li); }
  more.append(ul); box.append(more);
  const found = v.searches || [];
  if (found.length) {
    // Each web search its entries made, with the results it returned (untrusted links).
    const sec = el('div'); sec.dataset.part = 'entry-run-searches';
    const n = found.reduce((a, s) => a + (s.searches || 0), 0);
    const opened = found.filter(s => s.kind === 'fetch' && s.status === 'fetched').length;
    sec.append(el('h4', null, 'Web searches (' + n + ')' + (opened ? ' and pages opened (' + opened + ')' : '')));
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
