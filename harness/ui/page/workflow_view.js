// harness/ui/page/workflow_view.js
// Purpose: How a workflow is looked at, one choice of the person's for every place that shows one: its Graph (as
//   it starts) or its Text. The same switch is on the Proposed plan card's Workflow, on the Workspace panel's
//   Plan and on a run's Workflow; pressed in one it changes them all, and the browser remembers it
//   (localStorage "workflow-view"). And the text itself: the steps one under another, those that run at the
//   same time indented under "At the same time", an agent's team under "Led by Claude Code", as deep as they go.
// Used by: page/plan.js (hostPlanDraw, hostPlanText), page/workspace_panel.js (wsPlanFlow, wsShow),
//   page/conversation_run.js (crRun, crSteps). The graph is page/graph.js's.

const WF_CSS = `
.wf-view{display:inline-flex;align-items:center;gap:2px;padding:2px;border:1px solid var(--line);border-radius:min(10px,var(--r-cap));background:var(--panel);flex:none}
.wf-view button[data-view]{min-height:26px;padding:0 11px;border:0;border-radius:min(8px,var(--r-cap));background:transparent;box-shadow:none;color:var(--dim);font:inherit;font-size:13px;cursor:pointer}
.wf-view button[data-view]:hover{color:var(--ink);background:transparent}
.wf-view button[data-view][aria-pressed=true]{color:var(--ink);font-weight:600;background:var(--raised);box-shadow:0 0 0 1px var(--line)}
/* Steps that run beside each other, or that an agent leads: under a short heading, each route with a line of its own down its side. */
li.wf-group{list-style:none;margin:0;padding:0;min-width:0}
.wf-group-h{font-size:12.5px;font-weight:600;color:var(--dim)}
.wf-routes{display:grid;grid-template-columns:minmax(0,1fr);gap:10px;margin-top:5px;margin-inline-start:4px;min-width:0}
.wf-route{min-width:0;padding-inline-start:14px;border-inline-start:2px solid var(--line)}.wf-route-h{font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
@media (max-width:640px){.wf-view button[data-view]{min-height:38px;padding:0 14px}.wf-route{padding-inline-start:10px}}
`;
(() => { const s = document.createElement('style'); s.id = 'workflow-view-css'; s.textContent = WF_CSS; document.head.append(s); })();

// Where the choice is kept in this browser, and the one of this page ('' until one is made here).
const WF_VIEW_KEY = 'workflow-view';
let wfChosen = '';
// Returns: 'graph' or 'text', what the person looks at.
const wfView = () => (wfChosen || store.get(WF_VIEW_KEY, 'graph')) === 'text' ? 'text' : 'graph';

// Returns: the switch, Graph and Text, of one place that shows a workflow.
function wfSwitch(){
  const box = el('div', 'wf-view'); box.setAttribute('role', 'group'); box.setAttribute('aria-label', T('Workflow')); box.dataset.part = 'workflow-view';
  for (const [k, words] of [['graph', T('Graph')], ['text', T('Text')]]) {
    const b = el('button', null, words); b.type = 'button'; b.dataset.view = k; b.setAttribute('aria-pressed', String(wfView() === k));
    b.onclick = () => wfChoose(k); box.append(b);
  }
  return box;
}

// Every place that shows a workflow shows k ('graph' or 'text') from now on, and the browser keeps it.
function wfChoose(k){ wfChosen = k; store.set(WF_VIEW_KEY, k); wfShow(); }
// Draws the choice in every place on the page: its switches, the plan's cards (page/plan.js) and the panel.
function wfShow(){
  for (const b of document.querySelectorAll('[data-part=workflow-view] [data-view]')) b.setAttribute('aria-pressed', String(b.dataset.view === wfView()));
  for (const n of document.querySelectorAll('.plan-card')) if (n.plan && n.plan.look) n.plan.look();
  if (wsPanel) wsShow();
}
// (Chosen in another window of this browser.)
addEventListener('storage', e => { if (e.key === WF_VIEW_KEY) { wfChosen = ''; wfShow(); } });

// Puts steps into list in the order they run, each as item(step) gives it. path(step): the parts of the
// workflow it is in, outermost first: [{node (what opens it), label (the route's name), lead (the agent whose
// team it is, or '')}], [] for a step in none. A route says its name above its steps, unless its one step has
// that name itself (named(step)).
function wfOutline(list, steps, path, item, named){
  const key = p => JSON.stringify(p.map(x => [x.node, x.label])), has = new Map(), open = [];
  for (const s of steps) { const p = path(s); p.forEach((_, i) => { const k = key(p.slice(0, i + 1)); has.set(k, [...(has.get(k) || []), named(s)]); }); }
  for (const s of steps) {
    const p = path(s); let k = 0;
    while (k < open.length && k < p.length && open[k].node === p[k].node && open[k].label === p[k].label) k++;
    // (Another route of the group that is open.)
    let box = k < open.length && k < p.length && open[k].node === p[k].node ? open[k].box : null;
    open.length = k;
    for (; k < p.length; k++) {
      const x = p[k];
      if (!box) {
        const li = el('li', 'wf-group'); li.dataset.group = x.lead ? 'led' : 'together'; box = el('div', 'wf-routes');
        li.append(el('div', 'wf-group-h', x.lead ? T('Led by {agent}', {agent: x.lead}) : T('At the same time')), box); (k ? open[k - 1].ol : list).append(li);
      }
      const r = el('div', 'wf-route'), ol = el('ol', list.className); r.dataset.route = x.label;
      const names = has.get(key(p.slice(0, k + 1))); if (names.length > 1 || names[0] !== x.label) r.append(el('div', 'wf-route-h', x.label));
      r.append(ol); box.append(r); open.push({node: x.node, label: x.label, box, ol}); box = null;
    }
    (open.length ? open[open.length - 1].ol : list).append(item(s));
  }
}
