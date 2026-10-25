// harness/ui/page/search.js
// Purpose: Shared web search display: the search connection control, agent and route card lines, and Activity search rows.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html setupPanel (searchControl,
//   searchAgentLine, searchRowOf), routeCard (searchCardLine), activityPanel (searchActivityRows).
//
// Web search, said the same way on every page that shows or chooses it:
// Model providers (each card's one line), a task's team review and Start page
// (the run's search connection, and each searching agent's route) and a run's
// Activity (each search: query, route, result count, failure). Everything
// here comes from the one search record (harness.research.routes, viewed by
// harness.ui.search_view): a team's `search`, a route
// card's `search` and a run's `search_lines`. Choosing or saving sends
// nothing to a provider and starts no search (only a route card's Check again sends one). Served inside the page as an
// inline script after index.html's own (harness.ui.server.page_bytes), so it
// uses the page's helpers (el, post, sentence, whenCell).
const SEARCH_CSS = `
fieldset.search-ctl{border:1px solid var(--line-soft);border-radius:var(--r-box);padding:8px 12px 10px;margin:10px 0}
fieldset.search-ctl legend{font-weight:600;font-size:14px;padding:0 4px}
.search-now{margin:0;font-size:14px;display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline}
.search-now .search-bill{color:var(--dim);font-size:13px}
.search-now button{margin-left:auto}
.search-paid{margin:6px 0 0}
.search-limit{margin:6px 0 0;font-size:13.5px;border-left:3px solid var(--st-warning);padding:4px 10px;background:var(--panel);border-radius:0 var(--r-ctl) var(--r-ctl) 0}
.search-limit .search-alts{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;align-items:center}
.search-agents{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:2px;font-size:13px;color:var(--dim)}
.search-agents b{color:var(--ink);font-weight:600}
.search-blocked{margin:6px 0 0}
ul.search-opts{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:4px}
.search-opt{display:grid;grid-template-columns:auto 1fr;gap:0 8px;align-items:baseline;font-size:14px}
.search-opt label{display:flex;flex-wrap:wrap;gap:0 8px}
.search-opt .search-sub{color:var(--dim);font-size:13px}
.search-opt[data-selectable=false] .search-name{color:var(--dim)}
.agent-search{margin:4px 0 0;font-size:13px;color:var(--dim)}
.agent-search.search-warn{color:var(--ink);border-left:3px solid var(--st-warning);padding-left:8px}
.pcard .psearch{font-size:13.5px}
.tl.search-row .tl-what q{font-style:normal}
`;
// Adds SEARCH_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'search-css'; s.textContent = SEARCH_CSS; document.head.append(s); })();

// Returns the route row with this id from rows, or null.
const searchRowOf = (rows, id) => (rows || []).find(r => r.id === id) || null;

// Builds the compact web search control: what is selected now with its billing line, the paid-route
//   warning, the own adapter's limitation, the team's searching agents, and the folded radio choices.
// Inputs: cfg is {id, legend, rows (the routes), selected ('' each agent's own connection, a
//   connection id, or 'off'), own (a role view: what the agent's own connection can do, or null),
//   ownLabel, agents (a team's searching agents with the route each gets), allowOff, paidHere
//   (whether the paid route can be chosen here: only on a run's page), paidNote (why not), blocked
//   (why a plan that needs search cannot start), nowLine / nowBilling / routed (the route each agent
//   that may search gets with nothing chosen, and whether all get one:
//   harness.ui.search_view.connection), open (start with the choices shown), onSelect(value)}.
// Returns: the fieldset. Choosing calls cfg.onSelect and sends no request itself.
function searchControl(cfg){
  const box = el('fieldset', 'search-ctl'); box.id = cfg.id; box.dataset.part = 'search-control';
  box.dataset.selected = cfg.selected || '';
  box.append(el('legend', null, cfg.legend || 'Web search'));
  const rows = cfg.rows || [], sel = cfg.selected || '';
  const chosen = sel && sel !== 'off' ? searchRowOf(rows, sel) : null;
  const own = cfg.own || null;
  // What is selected now, with its one billing line.
  const now = el('p', 'search-now'); now.id = cfg.id + '-now'; now.dataset.part = 'search-now';
  if (sel === 'off') {
    now.dataset.route = 'off';
    now.append(el('b', null, 'Off for this run'), el('span', 'search-bill', 'Research reads the repository and fetches pages you name, without searching.'));
  } else if (chosen) {
    now.dataset.route = chosen.id; now.dataset.billing = chosen.billing;
    now.append(el('b', null, chosen.label), el('span', 'search-bill', chosen.selectable || chosen.billing === 'api' ? chosen.billing_line : chosen.reason_line));
  } else if (cfg.nowLine) {
    // The route each agent that may search will use (search_view.connection).
    now.dataset.route = ''; now.dataset.routed = String(!!cfg.routed);
    now.append(el('b', null, cfg.nowLine));
    if (cfg.nowBilling) now.append(el('span', 'search-bill', cfg.nowBilling));
  } else if (own && own.searches_itself) {
    now.dataset.route = own.own.id; now.dataset.billing = own.own.billing;
    now.append(el('b', null, own.own.label), el('span', 'search-bill', 'its own connection · ' + own.own.billing_line));
  } else {
    now.dataset.route = '';
    now.append(el('b', null, cfg.ownLabel || 'Each agent’s own connection'));
  }
  const change = el('button', 'ghost small', 'Change'); change.type = 'button'; change.id = cfg.id + '-change';
  change.setAttribute('aria-expanded', 'false'); change.setAttribute('aria-controls', cfg.id + '-opts');
  now.append(change);
  box.append(now);
  // Paid search selected: the one short warning.
  if (chosen && chosen.billing === 'api' && chosen.warning) {
    const w = el('p', 'warn-note search-paid', chosen.warning); w.id = cfg.id + '-paid-warning'; w.dataset.part = 'search-paid-warning';
    box.append(w);
  }
  // The agent's own adapter cannot search: that limitation, and the routes that can instead.
  // Reports a choice to cfg.onSelect.
  const pick = v => { if (cfg.onSelect) cfg.onSelect(v); };
  // Only when it gets no route: under Automatic or a fallback it searches all the same.
  if (!sel && own && !own.searches_itself && own.limitation && !cfg.routed) box.append(searchLimitation(cfg.id, own, pick, cfg.paidHere));
  // A team's searching agents, each with the route it gets now.
  if ((cfg.agents || []).length) {
    const ul = el('ul', 'search-agents'); ul.id = cfg.id + '-agents'; ul.dataset.part = 'search-agents';
    for (const a of cfg.agents) { const li = el('li'); li.dataset.agent = a.agent; li.dataset.ok = String(!!(a.resolution || {}).ok);
      li.append(el('b', null, a.name + ': '), a.line); ul.append(li); }
    box.append(ul);
  }
  if (cfg.blocked) { const b = el('p', 'problem search-blocked', cfg.blocked); b.id = cfg.id + '-blocked'; b.dataset.part = 'search-blocked'; b.setAttribute('role', 'alert'); box.append(b); }
  // The choices: every route, the ones that cannot be chosen now with their reason.
  const opts = el('ul', 'search-opts'); opts.id = cfg.id + '-opts'; opts.hidden = true; opts.setAttribute('role', 'radiogroup');
  opts.setAttribute('aria-label', 'Search connection');
  // Builds one radio choice; ok false disables it; sub is its second line (the reason when it cannot
  // be chosen). Returns the list item.
  const option = (value, name, sub, ok, state) => {
    const li = el('li', 'search-opt'); li.dataset.route = value; li.dataset.selectable = String(ok); li.dataset.state = state || '';
    li.dataset.part = 'search-option';
    const r = el('input'); r.type = 'radio'; r.name = cfg.id + '-opt'; r.value = value; r.id = cfg.id + '-opt-' + (value || 'own');
    r.checked = value === sel; r.disabled = !ok;
    const l = el('label'); l.htmlFor = r.id; l.append(el('span', 'search-name', name));
    if (sub) { const s = el('span', 'search-sub', sub); s.id = r.id + '-why'; l.append(s); r.setAttribute('aria-describedby', s.id); }
    r.onchange = () => { if (r.checked) pick(value); };
    li.append(r, l); return li;
  };
  opts.append(option('', cfg.ownLabel || 'Each agent’s own connection',
    cfg.nowLine || (own ? (own.searches_itself ? own.own.label + ' · ' + own.own.billing_line : 'Its own connection cannot search') : 'A subscription searches through its own runtime, where it can'), true, 'own'));
  for (const r of rows) {
    const paidNo = r.billing === 'api' && !cfg.paidHere;
    const ok = !!r.selectable && !paidNo;
    const sub = !r.selectable ? r.reason_line : paidNo ? (cfg.paidNote || '') : r.billing_line;
    opts.append(option(r.id, r.label, sub, ok, r.status));
  }
  if (cfg.allowOff) opts.append(option('off', 'Off for this run', 'Research reads the repository and fetches pages you name.', true, 'off'));
  // Change / Done: shows or hides the choices and focuses the checked (or first enabled) one on open.
  change.onclick = () => { const open = opts.hidden; opts.hidden = !open; change.setAttribute('aria-expanded', String(open));
    change.textContent = open ? 'Done' : 'Change';
    if (open) { const c = opts.querySelector('input:checked:not(:disabled)') || opts.querySelector('input:not(:disabled)'); if (c) c.focus(); } };
  if (cfg.open) { opts.hidden = false; change.setAttribute('aria-expanded', 'true'); change.textContent = 'Done'; }
  box.append(opts);
  return box;
}

// Builds the note for an adapter that cannot search by itself: its limitation as the record words it,
//   and a "Use <route>" button for each selectable alternative (the paid one only when paidHere).
// Inputs: pick(routeId) is called by those buttons; with no pick the buttons are left out.
// Returns: the element.
function searchLimitation(id, own, pick, paidHere){
  const d = el('div', 'search-limit'); d.id = id + '-limitation'; d.dataset.part = 'search-limitation';
  d.append(own.limitation);
  const alts = (own.alternatives || []).filter(r => r.selectable && (paidHere || r.billing !== 'api'));
  if (alts.length && pick) {
    const row = el('div', 'search-alts'); row.append(el('span', null, 'Eligible instead:'));
    for (const r of alts) { const b = el('button', 'ghost small', 'Use ' + r.label); b.type = 'button'; b.dataset.route = r.id;
      b.dataset.part = 'search-alternative'; b.title = r.billing_line; b.onclick = () => pick(r.id); row.append(b); }
    d.append(row);
  } else if (!alts.length) d.append(' No other search connection can be chosen now; connect one in Model providers.');
  return d;
}

// Builds an agent's line on its team card: whether it may search in this run and why (the run's kept
//   permissions, harness.ui.search_permission, the same words as the run's Web search section), and
//   the route it gets only when it may.
// Inputs: search is the team's search view (agents, policy, selected); agentId the agent.
// Returns: the paragraph, or null when the search policy (or, with no policy, the agent list)
//   does not name this agent.
function searchAgentLine(search, agentId){
  const a = ((search || {}).agents || []).find(x => x.agent === agentId);
  const pol = (search || {}).policy, w = pol && (pol.agents || []).find(x => x.agent === agentId);
  if (pol && !w) return null;
  if (!a && !w) return null;
  const perm = w && w.permission, allowed = !perm || perm.state === 'allowed';
  const ok = !allowed || !a || !!(a.resolution || {}).ok;
  const p = el('p', 'agent-search' + (ok ? '' : ' search-warn')); p.id = 'agent-search-' + agentId; p.dataset.part = 'agent-search';
  p.dataset.ok = String(ok); p.dataset.permission = perm ? perm.state : '';
  p.append(el('b', null, 'Web search: '));
  if (perm) p.append(perm.line);
  if (allowed && a) {
    if (perm) p.append(' ');
    p.append(a.line);
    if (!ok && !search.selected && a.role && a.role.limitation && !a.role.searches_itself) p.append(' ', a.role.limitation);
  }
  return p;
}

// Builds a route card's one line on web search (Model providers), with Check again when the record
//   offers it.
// Returns: the paragraph, or null when the route has no search line.
// Side effects (Check again only): POST /api/search/check {connection}, which sends one search;
//   then rewrites the line and says the outcome; the button is removed once a search goes through.
function searchCardLine(r){
  const s = r.search; if (!s || !s.line) return null;
  const p = el('p', 'pline dim psearch', s.line); p.id = 'search-' + r.id; p.dataset.part = 'route-search';
  p.dataset.status = s.status || ''; p.dataset.billing = s.billing || '';
  // A route the provider refused search on: Check again sends one search,
  // only when chosen here.
  if (s.check_again) {
    const b = el('button', 'ghost small', 'Check again'); b.type = 'button'; b.id = 'search-check-' + r.id; b.dataset.part = 'search-check';
    const said = el('span', 'search-check-said'); said.setAttribute('role', 'status');
    b.onclick = async () => {
      b.disabled = true; said.textContent = ' Checking with one search…';
      const out = await post('/api/search/check', {connection: r.id}).catch(e => ({ok: false, error: String(e)}));
      if (out.search && out.search.line) p.firstChild.textContent = out.search.line;
      // Refused again: the card line already gives the reason; say only when
      // it was checked. Anything else (a limit, a timeout) is new: say it.
      const at = whenText(new Date().toISOString()).split(' ').pop();
      said.textContent = out.ok ? ' The search went through: search is available again.'
        : out.outcome === 'refused' ? ' Checked at ' + at + ': still refused.'
        : ' ' + sentence(out.reason || out.error || 'The search did not go through.');
      b.disabled = !!out.ok;
      if (out.ok) b.remove();
    };
    p.append(' ', b, said);
  }
  return p;
}

// Adds a run's searches to its Activity list, each placed by its timestamp among the entries already
//   there, then one summary line (harness.ui.search_activity.summary): Haskap's count, and what a
//   provider reported running for them.
// Inputs: list is the Activity <ul>; lines are the run's search_lines; summary the summary text.
// Returns: nothing. Side effects: inserts list items into list.
function searchActivityRows(list, lines, summary){
  for (const x of lines || []) {
    const li = el('li', 'tl search-row ' + (x.failed ? 'tl-failed' : 'tl-done')); li.dataset.part = 'search-line';
    li.dataset.ts = x.ts || ''; li.dataset.failed = String(!!x.failed); li.dataset.route = x.route || '';
    const row = el('div', 'tl-btn'); const what = el('span', 'tl-what');
    if (x.failed) { const tag = el('span', 'tl-tag warn', x.refused ? 'Refused' : 'Failed'); tag.dataset.state = 'warn'; what.append(tag); }
    what.append(x.text || '');
    if (window.HaskapStatus) what.prepend(HaskapStatus.icon(x.failed ? 'warning' : 'completed', x.failed ? 'Failed' : 'Done'));
    row.append(whenCell({start: x.ts, kind: 'event'}), what, el('span', 'tl-meta', x.via === 'helper' ? 'separate search connection' : ''));
    li.append(row);
    const after = x.ts ? [...list.children].find(c => c.dataset.ts && c.dataset.ts > x.ts) : null;
    if (after) list.insertBefore(li, after); else list.append(li);
  }
  if (summary && (lines || []).length) {
    const li = el('li', 'tl dim search-summary'); li.dataset.part = 'search-summary';
    li.append(el('span', 'tl-what', 'Web search: ' + summary)); list.append(li);
  }
}
