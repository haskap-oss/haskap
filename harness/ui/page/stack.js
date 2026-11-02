// harness/ui/page/stack.js
// Purpose: The setup page's workflow stack editor, the shared plan graph dialog and the Workflows page's blueprint sections.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html setupPanel (stackEditor,
//   stackNamesOf, refreshPlanGraph), drawWorkflow and workflowCard (blueprintSections,
//   workflowGraphButton); page/teamgraph.js openReviewGraph (openPlanGraph).
//
// Composable workflows on the page: a task's workflow as an ordered stack of
// components (harness.workflow.stack), and the plan graph of what it will
// execute (harness.ui.run_graph.plan_graph), drawn by page/graph.js.
//
// Served inside the page after index.html's own script
// (harness.ui.server.page_bytes), so it uses the page's helpers (el,
// post, announce, sentence). Nothing here starts or changes a run: the editor
// asks POST /api/stack/check whether an order can run, and only an order that
// can is handed to the task's setup (which resolves and checks it again); a
// graph is POST /api/plan/graph, computed from the definition alone. Neither
// sends a model request.
const STACK_CSS = `
.stack-ed{border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:12px 14px;margin:10px 0 12px}
.stack-ed .stack-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.stack-ed h3{margin:0;font-size:1rem}
.stack-ed .stack-sub{color:var(--dim);font-size:.85rem;margin:2px 0 8px}
.stack-list{list-style:none;margin:0;padding:0;display:grid;gap:6px;counter-reset:stk}
.stack-row{display:grid;grid-template-columns:auto 1fr auto;gap:2px 10px;align-items:center;border:1px solid var(--line-soft);
  border-radius:var(--r-box);padding:6px 8px 6px 10px;background:var(--bg)}
.stack-row::before{counter-increment:stk;content:counter(stk);font-size:.8rem;color:var(--faint);font-weight:700;min-width:1.2em;text-align:right}
.stack-row[data-bad=true]{border-color:var(--st-failed);border-left-width:3px}
.stack-row .stack-nm{font-weight:600;min-width:0;overflow-wrap:anywhere}
.stack-row .stack-stage{color:var(--dim);font-weight:400;font-size:.82rem;margin-left:6px}
.stack-row .stack-acts{display:flex;gap:4px}
.stack-row .stack-acts button{min-height:30px;min-width:32px;padding:0 6px;font-size:.95rem;line-height:1}
.stack-row .stack-why{grid-column:2/-1;margin:0;color:var(--st-failed);font-size:.86rem}
.stack-row .stack-opts{grid-column:2/-1;display:flex;flex-wrap:wrap;gap:2px 14px;margin:0;font-size:.86rem;color:var(--dim)}
.stack-row .stack-opts label{display:inline-flex;align-items:center;gap:6px;min-height:30px;cursor:pointer}
.stack-add{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px}
.stack-add select{min-height:34px;max-width:100%;flex:1 1 220px}
.stack-notes{margin:8px 0 0;padding-left:18px;color:var(--dim);font-size:.85rem}
.stack-state{margin:8px 0 0;font-size:.88rem}
.stack-state.warn{color:var(--st-failed)}
.stack-state button{margin-left:6px}
/* The plan dialog: a header (title, the stack, Close), then the
   graph's own toolbar, canvas and key in the body. The box has a fixed
   height so the canvas takes the room left; only the body scrolls, and only
   when the window is too short for the canvas's minimum. */
.plan-dlg{position:fixed;inset:0;z-index:60;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.4);
  padding:clamp(12px,3vw,40px)}
.plan-dlg[hidden]{display:none}
.plan-dlg .plan-box{background:var(--bg);border:1px solid var(--line);border-radius:var(--r-card);box-shadow:var(--shadow-lg);
  width:min(1320px,100%);height:min(920px,100%);overflow:hidden;display:flex;flex-direction:column}
.plan-dlg .plan-top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:16px 20px 14px;
  border-bottom:1px solid var(--line-soft);flex:none}
.plan-dlg .plan-head{min-width:0;flex:1 1 auto;display:flex;flex-direction:column;gap:8px}
.plan-dlg .plan-acts{display:flex;gap:8px;flex:none;align-items:center}
.plan-dlg .plan-acts button{min-height:34px}
.plan-dlg h3{margin:0;font-size:1.1rem;line-height:1.3;overflow-wrap:anywhere}
.plan-dlg h3:focus{outline:none}
.plan-dlg .plan-stack{display:flex;flex-wrap:wrap;gap:6px;margin:0;padding:0;list-style:none;font-size:.82rem}
.plan-dlg .plan-stack:empty{display:none}
.plan-dlg .plan-stack li{border:1px solid var(--line);border-radius:var(--r-pill);padding:2px 10px;background:var(--raised);white-space:nowrap}
.plan-dlg .plan-stack li.on{border-color:var(--accent);background:var(--accent-soft);font-weight:650}
.plan-dlg .plan-shape{margin-top:4px;font-size:.84rem}
.plan-dlg .plan-shape summary{cursor:pointer;color:var(--dim);font-weight:600}
.plan-dlg .plan-shape p{margin:4px 0 0;font-size:.84rem;color:var(--dim);line-height:1.35}
.plan-dlg .plan-shape .plan-purpose{color:var(--ink);font-size:.88rem}
.plan-dlg .plan-shape b{color:var(--ink);font-weight:650}
.bp-def h4{margin:14px 0 4px}
.bp-def .bp-list{margin:0;padding-left:18px;font-size:.9rem;line-height:1.4}
.bp-def .bp-list b{font-weight:650}
.plan-dlg .plan-body{flex:1 1 auto;min-height:0;overflow:auto;padding:14px 20px 16px;display:flex;flex-direction:column;gap:10px}
.plan-dlg .plan-body > .warn-note{margin:0}
.plan-dlg #plan-graph-host{flex:1 1 auto;min-height:0;display:flex;flex-direction:column}
.plan-dlg #plan-graph-host .g-host{margin-top:0}
@media (max-width:640px){
  .plan-dlg{padding:0;align-items:stretch}
  .plan-dlg .plan-box{border-radius:0;border:0;width:100%;height:100%}
  .plan-dlg .plan-top{padding:12px 14px 10px;gap:8px}
  .plan-dlg .plan-body{padding:10px 12px 12px;gap:8px}
  .stack-row{padding:4px 6px 4px 8px;gap:2px 6px}
  .stack-row .stack-nm{font-size:.92rem}
  .stack-row .stack-stage{display:none}
  .stack-row .stack-acts{gap:2px}
  .stack-row .stack-acts button{min-width:30px;padding:0 4px}
}`;
// Adds STACK_CSS to the page head unless it is already there (#stack-style).
function stackStyles(){
  if (document.getElementById('stack-style')) return;
  const st = document.createElement('style'); st.id = 'stack-style'; st.textContent = STACK_CSS;
  document.head.appendChild(st);
}

// Component names by id, learned from every answer the page gets; short
// ones (a word or two) where a whole stack is said on one line.
const stackNames = new Map(), stackShort = new Map();
// Component ids as one line of names: "A, B", or with short "A → B" (short names where known).
// Unknown ids fall back to the id with spaces for dashes; view (a stack view) adds names first.
// Returns: the string.
function stackNamesOf(ids, view, short){
  learnNames(view);
  const m = short ? stackShort : stackNames;
  return (ids || []).map(id => m.get(id) || stackNames.get(id) || String(id).replace(/-/g, ' ')).join(short ? ' → ' : ', ');
}
// Records the component names (and short names) of a stack view's components and available ones.
function learnNames(view){
  for (const c of [...((view || {}).components || []), ...((view || {}).available || [])]) {
    if (c.id && c.name) stackNames.set(c.id, c.name);
    if (c.id && c.short) stackShort.set(c.id, c.short);
  }
}

// ------------------------------------------------------------ the editor
// One per task setup (`key`); its draft survives the page redrawing the team.
const stackState = new Map();
// ------------------------------------------------------------ the editor
// Builds the setup page's stack editor: the components in order with move up, move down and remove,
//   an Add list, the server's problems and notes, and "Not applied" with Undo while the draft cannot
//   run.
// Inputs: opts is {key (one per task setup), ids (the applied stack), view (the server's stack
//   view), recommended (the Task Planner's stack), apply(ids) (hands a checkable order to the
//   setup; returns a promise), planBody() (the POST /api/plan/graph body), parameters() (the
//   setup's parameters, whose agent steps a check compiles with), openGraph(trigger) (the
//   setup page's "View graph"; without it openPlanGraph is used)}.
// Returns: the section element. State (draft, applied, pending, view) lives in stackState under
//   opts.key, so a draft survives the page redrawing the team.
// Side effects: every edit sends POST /api/stack/check; only an order the server says can run is
//   passed to opts.apply, and only the latest edit's answer is used. Announces each edit's outcome.
function stackEditor(opts){
  stackStyles();
  let st = stackState.get(opts.key);
  const applied = (opts.ids || []).slice();
  if (!st || st.applied.join() !== applied.join()) {
    // A new stack from the server (the first answer, a proposal, an applied
    // edit): the draft is what runs. An invalid draft the person is fixing
    // stays only while the applied stack is the one it started from.
    const keepDraft = st && st.pending && st.base === applied.join();
    st = {applied, draft: keepDraft ? st.draft : applied.slice(), view: keepDraft ? st.view : opts.view || null,
      pending: keepDraft ? st.pending : false, base: applied.join(), busy: false, seq: st ? st.seq : 0};
    stackState.set(opts.key, st);
  }
  st.opts = opts;
  learnNames(st.view);
  const box = el('section', 'stack-ed'); box.id = 'stack-editor'; box.dataset.part = 'stack-editor';
  box.setAttribute('aria-label', 'Workflow: the workflows this run composes, in order');
  // Redraws the editor from st (heading, View graph, rows, Add, problems, notes, pending note).
  const draw = () => {
    box.textContent = '';
    learnNames(st.view);
    // checking: asking whether the order can run; invalid: it cannot, and is
    // not applied; applying: handed to the setup; applied: the team runs it.
    box.dataset.state = st.busy ? 'checking' : st.pending ? 'invalid' : st.requested ? 'applying' : 'applied';
    const head = el('div', 'stack-head');
    const h = el('h3', null, 'Workflow'); h.id = 'stack-heading';
    // The setup page's "View graph" (opts.openGraph): the exact run Start would start.
    const graph = el('button', 'ghost', opts.openGraph ? 'View graph' : 'View plan graph'); graph.type = 'button'; graph.id = 'view-plan-graph';
    graph.disabled = st.pending;
    graph.title = st.pending ? 'Fix the order first: the graph shows what would run.' : 'Draw what this team will execute. Sends no model request.';
    graph.onclick = () => opts.openGraph ? opts.openGraph(graph)
      : openPlanGraph({title: 'Plan for this task', body: opts.planBody(), key: 'plan:' + opts.key, trigger: graph});
    head.append(h, graph);
    const rec = opts.recommended, same = rec && rec.join() === st.draft.join();
    // How workflows stack is in Help and on the Workflows page; here only a change from the proposal.
    box.append(head);
    if (rec && !same) box.append(el('p', 'stack-sub', 'Changed from the Task Planner’s proposal: ' + stackNamesOf(rec, null, true) + '.'));
    const rows = new Map(((st.view || {}).components || []).map((c, i) => [i, c]));
    const ol = el('ol', 'stack-list'); ol.setAttribute('aria-labelledby', 'stack-heading');
    // A part of a workflow (an option's, or Haskap's own reviews) has no row: an option is a
    // check box on its workflow's row (blueprints.OPTIONS).
    const shown = st.draft.map((id, i) => i).filter(i => !(rows.get(i) && rows.get(i).id === st.draft[i] && rows.get(i).hidden));
    st.draft.forEach((id, i) => {
      const c = rows.get(i) && rows.get(i).id === id ? rows.get(i) : {id, name: stackNames.get(id) || id};
      if (!shown.includes(i)) return;
      const at = shown.indexOf(i), prev = shown[at - 1], next = shown[at + 1];
      const li = el('li', 'stack-row'); li.dataset.component = id; li.id = 'stack-' + id;
      li.dataset.bad = String(!!c.problem);
      const nm = el('div', 'stack-nm'); nm.append(c.name || id);
      if (c.stage) nm.append(el('span', 'stack-stage', c.stage));
      const acts = el('div', 'stack-acts');
      const btn = (txt, label, fn, dis, part) => { const b = el('button', 'ghost small', txt); b.type = 'button';
        b.setAttribute('aria-label', label + ': ' + (c.name || id)); b.title = label; b.disabled = !!dis || st.busy;
        b.dataset.act = part; b.onclick = fn; acts.append(b); return b; };
      btn('↑', 'Move up', () => edit(d => { [d[prev], d[i]] = [d[i], d[prev]]; }, 'Moved ' + (c.name || id) + ' up.', 'up:' + id), prev === undefined, 'up');
      btn('↓', 'Move down', () => edit(d => { [d[next], d[i]] = [d[i], d[next]]; }, 'Moved ' + (c.name || id) + ' down.', 'down:' + id), next === undefined, 'down');
      // Removing a workflow removes its options' parts with it.
      const mine = x => x === id || ((st.view || {}).components || []).some(k => k.id === x && k.workflow === c.workflow && c.workflow);
      btn('✕', 'Remove', () => edit(d => { const keep = d.filter(x => !mine(x)); d.splice(0, d.length, ...keep); }, 'Removed ' + (c.name || id) + '.', ''), shown.length <= 1, 'remove');
      li.append(nm, acts);
      if ((c.options || []).length) {
        const ops = el('div', 'stack-opts'); ops.dataset.part = 'stack-options';
        for (const o of c.options) {
          if (o.choices) {
            const lab = el('label'), sel = el('select'); sel.disabled = st.busy;
            sel.dataset.option = o.id; sel.title = o.rule; sel.setAttribute('aria-label', o.label);
            for (const choice of o.choices) sel.append(new Option(choice.label, choice.id, false, choice.id === o.value));
            sel.onchange = () => { const choice = o.choices.find(x => x.id === sel.value);
              edit(d => stackOption(d, c.workflow, o, sel.value, rankOf),
                o.label + ': ' + sel.selectedOptions[0].textContent + ' for ' + (c.name || id) + '.', '', choice.builders); };
            lab.append(o.label, sel); ops.append(lab);
            if (o.earlier) ops.append(el('span', 'stack-stage', 'Earlier version'));
            continue;
          }
          const lab = el('label'), cb = el('input'); cb.type = 'checkbox'; cb.checked = !!o.on; cb.disabled = st.busy;
          cb.dataset.option = o.id; cb.title = o.rule;
          cb.onchange = () => edit(d => stackOption(d, c.workflow, o, cb.checked, rankOf),
            o.label + (cb.checked ? ' is on for ' : ' is off for ') + (c.name || id) + '.', '');
          lab.append(cb, o.label); ops.append(lab);
        }
        li.append(ops);
      }
      if (c.problem) { const why = el('p', 'stack-why', c.problem); why.id = 'stack-why-' + id; why.dataset.part = 'stack-why';
        li.setAttribute('aria-describedby', why.id); li.append(why); }
      ol.append(li);
    });
    box.append(ol);
    // Add: each component not in the stack, placed where it runs.
    const avail = ((st.view || {}).available || []).filter(a => !st.draft.includes(a.id));
    if (avail.length) {
      const row = el('div', 'stack-add');
      const sel = el('select'); sel.id = 'stack-add-select'; sel.setAttribute('aria-label', 'Workflow to add');
      sel.append(new Option('Add a workflow…', ''));
      const categories = (typeof libData !== 'undefined' && libData && libData.categories) || [];
      for (const group of workflowCategoryOptions(avail, categories,
        a => a.name + ' (' + a.stage.toLowerCase() + ')')) sel.append(group);
      const add = el('button', 'small', 'Add'); add.type = 'button'; add.id = 'stack-add'; add.disabled = st.busy;
      add.onclick = () => {
        const a = avail.find(x => x.id === sel.value); if (!a) { sel.focus(); return; }
        edit(d => { const at = d.findIndex(x => rankOf(x) > a.rank); d.splice(at < 0 ? d.length : at, 0, a.id); },
          'Added ' + a.name + '.', 'stack-' + a.id);
      };
      row.append(sel, add); box.append(row);
    }
    for (const p of (st.view || {}).problems || []) { const x = el('p', 'stack-state warn', p); x.dataset.part = 'stack-problem'; box.append(x); }
    const notes = (st.view || {}).notes || [];
    if (notes.length) { const ul = el('ul', 'stack-notes'); ul.dataset.part = 'stack-notes'; for (const n of notes) ul.append(el('li', null, n)); box.append(ul); }
    if (st.pending) {
      const s = el('p', 'stack-state warn'); s.id = 'stack-pending'; s.setAttribute('role', 'status');
      s.append('Not applied: the team below still runs ' + stackNamesOf(st.applied, null, true) + '.');
      const undo = el('button', 'ghost small', 'Undo changes'); undo.type = 'button'; undo.id = 'stack-undo';
      undo.onclick = () => { st.draft = st.applied.slice(); st.pending = false; check(null); };
      s.append(undo); box.append(s);
    }
  };
  // The rank of component id in the stack view (where it runs), 0 when unknown.
  const rankOf = id => { const all = [...((st.view || {}).components || []), ...((st.view || {}).available || [])];
    const c = all.find(x => x.id === id); return c ? c.rank : 0; };
  // Asks POST /api/stack/check whether the draft can run. A runnable order that differs from the one
  // applied or requested is handed to the setup (opts.apply); otherwise the draft is marked pending
  // (invalid) or settled. Announces `said` with the outcome and focuses the moved row's first enabled
  // button. An answer to an older edit is dropped (st.seq).
  const check = async (said, focus, builders) => {
    const mine = ++st.seq; st.busy = true; draw();
    // With the setup's parameters: a plan's agent steps are part of what the order compiles.
    const v = await post('/api/stack/check', {stack: st.draft, ...(st.opts.parameters ? {parameters: st.opts.parameters()} : {})}).catch(e => ({error: String(e)}));
    if (mine !== st.seq) return;
    st.busy = false;
    if (v.error) { st.view = {...(st.view || {}), problems: [sentence(v.error)]}; draw(); return; }
    st.view = v;
    if (v.ok && st.draft.join() !== (st.requested || st.applied).join()) {
      // Handed to the task's setup, which resolves the team again; a later
      // edit made before it answers replaces this one (the setup keeps only
      // the answer to what was asked last).
      st.pending = false; st.requested = st.draft.slice();
      draw();
      if (said) announce(said);
      await st.opts.apply(st.draft.slice(), builders);
      return;
    }
    st.pending = !v.ok;
    draw();
    if (!v.ok) {
      const first = (v.components || []).find(c => c.problem);
      announce((said ? said + ' ' : '') + 'Not applied: ' + (first ? first.name + ': ' + first.problem : (v.problems || [])[0] || ''));
    } else if (said) announce(said);
    const f = focus && document.querySelector('#' + focus + ' button[data-act]:not([disabled])');
    if (f) f.focus();
  };
  // Applies mutate to the draft, then checks it; focus names the row whose button gets focus.
  const edit = (mutate, said, focus, builders) => { mutate(st.draft); check(said, focus && focus.split(':').length > 1 ? 'stack-' + focus.split(':')[1] : focus, builders); };
  if (!st.view) check(null); else draw();
  return box;
}

// Turns option o of workflow wf on or off, or selects one of its choices, in stack ids d (in place).
// A lead or choice swaps the workflow's representative; another option adds or removes its part
// (harness.workflow.blueprints.with_option).
function stackOption(d, wf, o, on, rankOf){
  if (o.choices) {
    const choice = o.choices.find(c => c.id === on); if (!choice) return;
    const family = [wf, ...o.choices.flatMap(c => [c.part, ...(c.legacy || [])])];
    d.forEach((x, k) => { if (family.includes(x)) d[k] = choice.part; }); return;
  }
  if (o.lead) { const frm = on ? wf : o.part, to = on ? o.part : wf; d.forEach((x, k) => { if (x === frm) d[k] = to; }); return; }
  const keep = d.filter(x => x !== o.part);
  if (on) { const at = keep.findIndex(x => rankOf(x) > o.rank); keep.splice(at < 0 ? keep.length : at, 0, o.part); }
  d.splice(0, d.length, ...keep);
}

// ------------------------------------------------------------ the plan graph
// One dialog for every plan preview: a component's (Workflows page) or a
// task's stacked plan (setup page). Planned states only; nothing has run.
// `load` (instead of `body`) fetches the graph itself; `onGraph(g, box)`
// fills the header's extra part from each answer (the setup page's plan
// details). refreshPlanGraph(key) draws a new answer in place, the view kept.
let planDlg = null;
// Opens the shared plan dialog (created once, modal, focus kept inside, Escape and a click outside
//   close it) and draws the plan with page/graph.js.
// Inputs: title; body (the POST /api/plan/graph body) or load() (fetches the graph itself); key
//   names the graph for page/graph.js; trigger gets focus back on close; onGraph(g, box) fills the
//   header's extra part from each answer.
// Returns: nothing. A failure is shown in the dialog, not thrown.
// Side effects: POST /api/plan/graph (or load()); sets planDlg._reload for refreshPlanGraph; only
//   the latest answer is drawn.
function openPlanGraph({title, body, key, trigger, load, onGraph}){
  stackStyles();
  body = body || {};
  if (!planDlg) {
    planDlg = el('div', 'plan-dlg'); planDlg.id = 'plan-graph-dialog'; planDlg.hidden = true;
    planDlg.setAttribute('role', 'dialog'); planDlg.setAttribute('aria-modal', 'true'); planDlg.setAttribute('aria-labelledby', 'plan-graph-title');
    const boxEl = el('div', 'plan-box');
    const top = el('div', 'plan-top'); const left = el('div', 'plan-head');
    const h = el('h3'); h.id = 'plan-graph-title'; h.tabIndex = -1;
    left.append(h);
    // Which components the plan runs, in order (the one previewed marked).
    const stackList = el('ul', 'plan-stack'); stackList.id = 'plan-graph-stack'; stackList.setAttribute('aria-label', 'Workflows, in order');
    left.append(stackList);
    const extra = el('div', 'plan-extra'); extra.id = 'plan-graph-extra'; left.append(extra);
    const acts = el('div', 'plan-acts');
    const close = el('button', 'ghost plan-close', 'Close'); close.type = 'button'; close.id = 'plan-graph-close';
    close.setAttribute('aria-keyshortcuts', 'Escape');
    close.onclick = closePlanGraph;
    acts.append(close);
    top.append(left, acts);
    const bodyEl = el('div', 'plan-body'); bodyEl.dataset.part = 'plan-body';
    const host = el('div'); host.id = 'plan-graph-host'; host.dataset.part = 'plan-graph';
    const msg = el('p', 'warn-note'); msg.id = 'plan-graph-error'; msg.hidden = true;
    bodyEl.append(msg, host);
    boxEl.append(top, bodyEl); planDlg.append(boxEl);
    planDlg.addEventListener('click', e => { if (e.target === planDlg) closePlanGraph(); });
    planDlg.addEventListener('keydown', e => {
      if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); closePlanGraph(); return; }
      // Focus stays in the dialog: Tab from the last control goes to the first.
      if (e.key !== 'Tab') return;
      const all = [...planDlg.querySelectorAll('button, [href], select, input, textarea, summary, [tabindex]:not([tabindex="-1"])')]
        .filter(x => !x.disabled && !x.hidden && x.getClientRects().length && getComputedStyle(x).visibility !== 'hidden');
      if (!all.length) return;
      const first = all[0], last = all[all.length - 1], at = document.activeElement;
      if (e.shiftKey && (at === first || !planDlg.contains(at) || at === planDlg.querySelector('#plan-graph-title'))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (at === last || !planDlg.contains(at))) { e.preventDefault(); first.focus(); }
    });
    // Focus that leaves the open dialog (a click on the page behind) comes back.
    document.addEventListener('focusin', e => {
      if (planDlg && !planDlg.hidden && !planDlg.contains(e.target)) planDlg.querySelector('#plan-graph-close').focus();
    });
    document.body.append(planDlg);
  }
  planDlg._trigger = trigger || null; planDlg._key = key;
  planDlg.querySelector('#plan-graph-title').textContent = title || 'Plan';
  const host = planDlg.querySelector('#plan-graph-host'), msg = planDlg.querySelector('#plan-graph-error');
  const list = planDlg.querySelector('#plan-graph-stack'), extra = planDlg.querySelector('#plan-graph-extra');
  host.textContent = ''; msg.hidden = true; list.textContent = ''; extra.textContent = '';
  planDlg.hidden = false;
  planDlg.querySelector('#plan-graph-title').focus();
  const G = window.HaskapGraph;
  // Fetches the graph; throws Error with the server's message when the answer has no nodes.
  const fetchPlan = async () => {
    const g = load ? await load() : await post('/api/plan/graph', body);
    if (!g || !Array.isArray(g.nodes)) throw new Error((g && g.error) || 'The plan could not be drawn.');
    return g;
  };
  // Draws one answer: the stack in order, the header's extra part, the graph.
  const show = g => {
    list.textContent = '';
    for (const c of (g.stack || {}).components || []) { stackNames.set(c.id, c.name);
      if (c.part) continue;   // an option's part or Haskap's reviews: not a workflow of the list
      // The component this preview is about, among the ones it runs with.
      const li = el('li', body.component === c.id ? 'on' : null, c.short || c.name); li.title = c.name; list.append(li); }
    extra.textContent = '';
    if (onGraph) onGraph(g, extra);
    planShape(g, extra);
    msg.hidden = true;
    // Only what this plan or workflow runs is drawn: nothing faded around it.
    G.mountGraph(host, g, {key, preview: true, poll: false, remember: false, label: 'Preview', fill: true});
  };
  if (!G || typeof G.mountGraph !== 'function') {
    msg.textContent = 'The graph could not be drawn here.'; msg.hidden = false; return;
  }
  if (G.unmount) G.unmount(key);
  // A plan is fetched once (no polling) and kept under its own key; asked
  // again only by refreshPlanGraph, and only the latest answer is drawn.
  const seq = planDlg._seq = (planDlg._seq || 0) + 1;
  planDlg._reload = async () => {
    const mine = planDlg._seq = (planDlg._seq || 0) + 1;
    try { const g = await fetchPlan(); if (mine === planDlg._seq && !planDlg.hidden && planDlg._key === key) show(g); }
    catch (e) { if (mine === planDlg._seq && !planDlg.hidden && planDlg._key === key) { msg.textContent = sentence(String(e.message || e)); msg.hidden = false; } }
  };
  fetchPlan().then(g => { if (seq === planDlg._seq) show(g); })
    .catch(e => { if (seq === planDlg._seq) { msg.textContent = sentence(String(e.message || e)); msg.hidden = false; } });
}
// What a preview says above its graph: for one workflow blueprint, its purpose and the Haskap gates
// around it (named, not drawn as its stages); for a stacked plan, which outputs feed which later
// workflows. Appends a folded section to extra only when it has something to say.
function planShape(g, extra){
  const st = g.stack || {};
  // Closed by default: the graph keeps the room; the summary says what is inside.
  const box = el('details', 'plan-shape'); box.dataset.part = 'plan-shape';
  const sum = el('summary', null, g.blueprint
    ? 'What it does · Haskap around it' + (g.blueprint.delegation && g.blueprint.delegation.required ? ' · Delegation required' : '')
    : 'Hand-offs between workflows · Haskap gates');
  box.append(sum);
  if (g.blueprint) {
    const b = g.blueprint;
    box.append(el('p', 'plan-purpose', b.purpose));
    const gs = st.gates || [], all = gs.filter(x => !x.where).map(x => x.label);
    const change = gs.filter(x => x.where === 'change').map(x => x.label), report = gs.filter(x => x.where === 'report').map(x => x.label);
    if (gs.length) {
      const p = el('p', 'plan-gates'); p.dataset.part = 'plan-gates';
      const words = change.length || report.length
        ? all.join(' · ') + '; in a change ' + change.join(' · ') + '; in a report ' + report.join(' · ')
        : all.join(' · ');
      p.append(el('b', null, 'Haskap around it: '), document.createTextNode(words
        + '. These shared gates are part of every run, not this workflow.'));
      box.append(p);
    }
    if (b.delegation && b.delegation.required) {
      const p = el('p', 'plan-gates'); p.dataset.part = 'plan-delegation';
      p.append(el('b', null, 'Delegation required: '), document.createTextNode(
        'its helpers\u2019 contributions are checked by Haskap from the delegation records.'));
      box.append(p);
    }
  } else if ((st.wiring || []).length) {
    const flows = st.wiring.filter(w => w.from && (w.to || []).length).map(w =>
      (stackNames.get(w.from) || w.from) + ' \u2192 ' + w.name + ' \u2192 ' + w.to.map(x => stackNames.get(x) || x).join(', '));
    if (flows.length) {
      const p = el('p', 'plan-gates'); p.dataset.part = 'plan-wiring';
      p.append(el('b', null, 'Hand-offs: '), document.createTextNode(flows.join('; ') + '.'));
      box.append(p);
    }
    const gates = (st.gates || []).map(x => x.label);
    if (gates.length) {
      const p = el('p', 'plan-gates'); p.dataset.part = 'plan-gates';
      p.append(el('b', null, 'Haskap gates: '), document.createTextNode(gates.join(' · ') + '.'));
      box.append(p);
    }
  }
  if (box.childNodes.length > 1) extra.append(box);
}
// Asks again for the plan under key and draws it in place (the view, the details and the helper
// groups as they were) when its dialog is open.
// Returns: true when a reload was started, else false.
function refreshPlanGraph(key){
  if (!planDlg || planDlg.hidden || planDlg._key !== key || !planDlg._reload) return false;
  planDlg._reload();
  return true;
}
// Hides the dialog, unmounts its graph and returns focus to the trigger.
function closePlanGraph(){
  if (!planDlg || planDlg.hidden) return;
  planDlg.hidden = true;
  // The graph goes with the dialog (a full-screen view of it included).
  const G = window.HaskapGraph;
  if (G && G.unmount && planDlg._key) G.unmount(planDlg._key);
  const t = planDlg._trigger; planDlg._trigger = null;
  if (t && t.isConnected) t.focus();
}

// Builds a workflow blueprint's definition for its Workflows page entry: what it uses and produces
//   (and from or for which workflows and gates), delegation, loop and bounds, its checks, what
//   completes it, outcomes, sources, revision behaviour, role permissions and the Haskap gates
//   around it. Sections with no items are left out.
// Returns: the element.
function blueprintSections(t){
  const box = el('div', 'bp-def'); box.dataset.part = 'blueprint-definition';
  // Appends a titled list; an item is text or a [bold lead, rest] pair. Skips an empty list.
  const list = (title, part, items) => {
    if (!items.length) return;
    box.append(el('h4', null, title));
    const ul = el('ul', 'bp-list'); ul.dataset.part = part;
    for (const x of items) { const li = el('li'); if (Array.isArray(x)) { li.append(el('b', null, x[0]), document.createTextNode(' ' + x[1])); } else li.textContent = x; ul.append(li); }
    box.append(ul);
  };
  list('Uses', 'blueprint-inputs', (t.inputs || []).map(p => [p.name + (p.optional ? ' (if any)' : '') + ':',
    (p.from ? 'from ' + p.from + '. ' : '') + p.what]));
  list('Produces', 'blueprint-outputs', (t.outputs || []).map(p => [p.name + (p.conditional ? ' (when needed)' : '') + ':',
    p.what + ((p.to || []).length ? ' Used by ' + p.to.join(', ') + '.' : '')]));
  if (t.delegation && t.delegation.required)
    list('Delegation', 'blueprint-delegation', ['Required: at least ' + t.delegation.min_contributions + ' helper contribution'
      + (t.delegation.min_contributions === 1 ? '' : 's') + (t.delegation.integrated ? ' integrated into the candidate' : ' returned to the lead')
      + (t.delegation.rounds === 'first' ? ' (first round)' : '') + ', checked by Haskap from the delegation records.']);
  if (t.loop) {
    // A loop workflow: its machine in words, its bounds and its outcomes.
    list('Loop', 'blueprint-loop', t.loop.states.map(x => [x.words.replace(/\.$/, '') + (x.iteration ? ' (each time: one iteration)' : '') + '.',
      x.when ? x.when[0].toUpperCase() + x.when.slice(1) + '.' : '']));
    list('Bounds', 'blueprint-bounds', ['Up to ' + t.loop.bounds.join(', ') + '. Haskap stops it at the first bound reached; the best verified result is kept.']);
  }
  list('Checks', 'blueprint-checks', t.checks || []);
  list('Complete when', 'blueprint-completion', t.completion || []);
  if (t.loop) list('Outcomes', 'blueprint-outcomes', (t.outcomes || []).map(o => [o.kind.replace(/_/g, ' ') + ':', o.words]));
  if ((t.informed_by || []).length) list('Informed by', 'blueprint-sources', t.informed_by);
  if (t.revision) list('Revision', 'blueprint-revision', [t.revision]);
  list('Permissions', 'blueprint-permissions', (t.roles || []).map(r => [r.name + ':', r.changes || '']));
  list('Haskap around it (shared gates, not part of this workflow)', 'blueprint-gates', (t.gates || []).map(g => [g.label + ':', g.does]));
  return box;
}

// Builds the Workflows page's "View graph" button for workflow t: opens the plan dialog with that
// workflow's own part only (POST /api/plan/graph {component}); one of Haskap's workflows made
// agent by agent is drawn from its record, as a saved workflow is ({custom_workflow}). Returns the
// button.
function workflowGraphButton(t){
  const b = el('button', 'ghost', 'View graph'); b.type = 'button'; b.id = 'graph-' + t.id;
  b.setAttribute('aria-label', 'View graph: ' + t.name);
  const body = t.steps_workflow ? {custom_workflow: t.record} : {component: t.id};
  b.onclick = () => openPlanGraph({title: t.name, body, key: 'plan:workflow:' + t.id, trigger: b});
  return b;
}
