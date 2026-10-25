// harness/ui/page/suggest.js
// Purpose: The setup page's run-only "Suggested for this task" line on an agent card.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html setupPanel agentNode
//   (suggestLine).
//
// For an agent whose work this task changes (the Task Planner said the task needs careful
// reasoning or scientific analysis, for example) and whose saved model is not among the best
// suited for that work, one line names the better suited model and why, with "Use for this run".
// Pressing it changes this run's team only (setupPanel's setChain, the same edit as choosing a
// model in the card's editor); the agent's profile is never saved. The suggestions come from
// POST /api/run-suggestions (harness.runtime.profile_defaults.suggest_for_run): never a paid API
// entry, never a connection that is turned off, and nothing at all when the task says nothing
// about its work.
const SUG_CSS = `
.sug-line{margin:6px 0 0;padding:4px 8px;border-left:3px solid var(--accent, var(--st-completed));background:var(--panel);border-radius:0 var(--r-ctl) var(--r-ctl) 0;font-size:.85rem;display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline}
.sug-line .sug-why{color:var(--dim);min-width:0;overflow-wrap:anywhere;flex:1 1 16rem}
.sug-line button{flex:none}`;
// Adds SUG_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'suggest-css'; s.textContent = SUG_CSS; document.head.append(s); })();

// The answers by request key (session and the agents' profiles and chains): a Promise while asked,
// then the suggestions object. Only the latest few are kept.
const sugCache = new Map();

// Returns the request key and body for a session and the run's agents ({id: {profile, chain}}).
function sugRequest(sid, agents){
  const rows = Object.entries(agents || {}).map(([id, a]) => ({id, profile: (a || {}).profile || '',
    chain: ((a || {}).chain || []).filter(c => c && c.model).map(c => ({route: c.route, model: c.model}))}));
  rows.sort((x, y) => (x.id < y.id ? -1 : x.id > y.id ? 1 : 0));
  const body = {session: sid, agents: rows};
  return {key: JSON.stringify(body), body};
}

// Asks POST /api/run-suggestions once per key; a failure answers {} (no line is shown).
// Returns: a Promise of {agent id: {"chain", "why", "kind"}}.
function sugFetch(key, body){
  if (sugCache.has(key)) return Promise.resolve(sugCache.get(key));
  const p = post('/api/run-suggestions', body).then(r => (r && r.ok && r.suggestions) || {}, () => ({}));
  sugCache.set(key, p);
  p.then(v => { sugCache.set(key, v); while (sugCache.size > 8) sugCache.delete(sugCache.keys().next().value); });
  return p;
}

// Fills box with agent a's suggestion s, or leaves it hidden when there is none.
function sugDraw(box, a, s, setChain){
  box.textContent = '';
  if (!s || !(s.chain || []).length) { box.hidden = true; return; }
  const first = s.chain[0];
  const name = modelName(first.model) + ' · ' + (CONN_NAME[first.route] || first.route);
  box.append(el('b', null, 'Suggested for this task:'), ' ');
  const why = el('span', 'sug-why', s.why || name); why.dataset.part = 'suggest-why'; box.append(why);
  const use = el('button', 'small', 'Use for this run'); use.type = 'button'; use.dataset.part = 'suggest-use';
  use.setAttribute('aria-label', 'Use ' + name + ' for ' + a.name + ' in this run only');
  use.onclick = () => { use.disabled = true; setChain(a.id, s.chain.map(c => ({route: c.route, model: c.model}))); };
  box.append(use);
  box.hidden = false;
}

// The line for agent a of the run on the setup page.
// Inputs: sid the conversation; a the agent as agentNode shows it (id, name); getAgents returns the
//   run's agents now ({id: {profile, chain}}); setChain(id, chain) is the run-only edit.
// Returns: a (possibly hidden) element at once, filled when the answer comes; null without a
//   conversation. One request per set of agents and chains: a redraw sends nothing new.
function suggestLine(sid, a, getAgents, setChain){
  if (!sid || !a || !a.id || typeof setChain !== 'function') return null;
  const box = el('p', 'sug-line'); box.dataset.part = 'suggest-line'; box.dataset.agent = a.id; box.hidden = true;
  const {key, body} = sugRequest(sid, getAgents());
  const got = sugCache.get(key);
  if (got && typeof got.then !== 'function') { sugDraw(box, a, got[a.id], setChain); return box; }
  sugFetch(key, body).then(all => { if (box.isConnected || !box.parentNode) sugDraw(box, a, (all || {})[a.id], setChain); });
  return box;
}
