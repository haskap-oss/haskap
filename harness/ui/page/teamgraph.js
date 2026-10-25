// harness/ui/page/teamgraph.js
// Purpose: The setup page's "View graph" dialog: the planned run with its digest, problems and plan details.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html setupPanel (openReviewGraph).
//
// The setup page's "View graph": the run Start would start, drawn before it
// starts (harness.ui.review_graph, POST /api/plan/graph with review: true).
// The graph comes from the resolved definition the team on the page was drawn
// from, checked on the server as Start checks it; its digest is shown here
// and is what Start sends back as reviewed_sha256. Planned work only: the
// dialog and the graph are page/stack.js's openPlanGraph and page/graph.js.
// Opening, inspecting or exporting it sends no model request and starts
// nothing; the page asks for it again only when the team or the stack changes.
const TEAMGRAPH_CSS = `
.plan-dlg .plan-extra{display:flex;flex-direction:column;gap:6px;font-size:.84rem;min-width:0}
.plan-dlg .plan-extra:empty{display:none}
.plan-dlg .plan-digest{color:var(--dim);display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}
.plan-dlg .plan-digest code{font-size:.8rem;overflow-wrap:anywhere}
.plan-dlg .plan-problems{margin:0;padding:6px 10px 6px 26px;border:1px solid var(--st-failed);border-radius:var(--r-box);color:var(--ink)}
.plan-dlg .plan-problems li{margin:2px 0}
.plan-dlg .plan-more summary{cursor:pointer;color:var(--link);width:max-content}
.plan-dlg .plan-more dl{display:grid;grid-template-columns:max-content 1fr;gap:3px 12px;margin:6px 0 0}
.plan-dlg .plan-more dt{color:var(--dim)} .plan-dlg .plan-more dd{margin:0;overflow-wrap:anywhere}
`;
// Adds TEAMGRAPH_CSS to the page head unless it is already there (#teamgraph-style).
function teamGraphStyles(){
  if (document.getElementById('teamgraph-style')) return;
  const st = document.createElement('style'); st.id = 'teamgraph-style'; st.textContent = TEAMGRAPH_CSS;
  document.head.appendChild(st);
}

// Fills the plan dialog's header part for a reviewed setup graph: the definition digest (what Start
//   sends back), the problems that stop the whole run, and a folded "Plan details" list.
// Inputs: g is the POST /api/plan/graph answer (g.review, g.available); box is the dialog's extra part.
// Returns: nothing. Side effects: appends to box; adds the styles once.
function reviewGraphHeader(g, box){
  teamGraphStyles();
  const rv = g.review || {};
  const line = el('p', 'plan-digest'); line.dataset.part = 'plan-digest'; line.style.margin = '0';
  line.dataset.sha256 = rv.definition_sha256 || '';
  if (rv.definition_sha256) {
    const code = el('code', null, rv.definition_sha256.slice(0, 12)); code.title = rv.definition_sha256;
    line.append('Plan ', code, rv.startable ? ' · Start runs exactly this plan' : ' · cannot start as set');
  } else line.append('Not resolved: this team cannot start as set.');
  box.append(line);
  const blocked = (rv.blocked || []).length;
  const said = [...(rv.problems || []).map(p => p.message),
    ...(blocked ? [blocked + (blocked === 1 ? ' agent cannot start; it is marked in the graph.' : ' agents cannot start; they are marked in the graph.')] : [])];
  if (said.length) {
    const ul = el('ul', 'plan-problems'); ul.dataset.part = 'plan-problems';
    for (const s of said) ul.append(el('li', null, s));
    box.append(ul);
  }
  const more = el('details', 'plan-more'); more.dataset.part = 'plan-details';
  more.append(el('summary', null, 'Plan details'));
  const dl = el('dl');
  // Appends one dt/dd pair to the details list; skips a null or empty value.
  const fact = (k, v, part) => { if (v == null || v === '') return; const dd = el('dd', null, String(v)); if (part) dd.dataset.part = part; dl.append(el('dt', null, k), dd); };
  fact('Definition sha256', rv.definition_sha256 || 'none: not resolved', 'plan-sha256');
  fact('Stacked plan sha256', rv.plan_sha256 || '');
  fact('Components, in order', (rv.stack || []).join(' → '), 'plan-stack-order');
  fact('Stages, in order', (rv.order || []).join(' → '), 'plan-order');
  if (rv.max_rounds) fact('Rounds', 'up to ' + rv.max_rounds);
  const d = rv.delegation || {};
  if (d.enabled != null) fact('Delegation', d.enabled ? 'on: up to ' + d.max_depth + ' level' + (d.max_depth === 1 ? '' : 's') + ' deep, '
    + d.max_children + ' helpers in all, ' + d.concurrency + ' at a time' : 'off', 'plan-delegation');
  const unused = g.available || [];
  if (unused.length) fact('Configured, not used', unused.map(u => u.label + ': ' + u.why).join(' '), 'plan-unused');
  more.append(dl); box.append(more);
}

// Opens the "Planned run" dialog (page/stack.js openPlanGraph) for the setup page's team.
// Inputs: sid is the task session id (part of the graph's key); trigger is the control focus
//   returns to; load is the setup page's loader that answers the graph of the definition shown now.
// Returns: nothing. Side effects: opens the dialog; openPlanGraph fetches and draws the graph.
function openReviewGraph({sid, trigger, load}){
  teamGraphStyles();
  openPlanGraph({title: 'Planned run', key: 'plan:setup:' + sid, trigger, load, onGraph: reviewGraphHeader});
}
