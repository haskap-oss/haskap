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
