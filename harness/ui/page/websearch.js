// harness/ui/page/websearch.js
// Purpose: Web search permission controls: each agent profile's setting (and a built-in profile's Network in commands), Settings → Web search, and a run's setup.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawProfileEditor
//   (webSearchProfileControl, networkProfileControl), profileRow (webSearchRowTag), renderSettings (drawWebSearchSettings),
//   setupPanel (runWebSearch); page/context.js contextProfileControl (wsSeg).
//
// Who may search the web (harness.research.search_policy), on the three pages
// that set it: each agent profile's Web search (Auto, On, Off) beside its
// models; Settings → Web search (the global switch, the preferred fallback
// connection, the search limit, paid search); and a run's setup, before
// Start (use the profile settings, enable or disable for this run, and an
// explicit allowance for an agent whose profile is Off). Saving or choosing
// here sends nothing to a provider and starts no search. Served after
// index.html's own script (harness.ui.server.page_bytes), so it uses the
// page's helpers (el, api, post, sentence, announce, goSection, hashOf, open).
const WEBSEARCH_CSS = `
.ws-seg{position:relative;display:inline-flex;border:1px solid var(--line);border-radius:var(--r-ctl);overflow:hidden;vertical-align:middle}
.ws-seg input{position:absolute;opacity:0;width:1px;height:1px;margin:0}
.ws-seg label{padding:3px 10px;font-size:13.5px;cursor:pointer;border-left:1px solid var(--line);min-height:28px;display:inline-flex;align-items:center}
.ws-seg label:first-of-type{border-left:0}
.ws-seg input:checked+label{background:var(--accent);color:var(--on-accent);font-weight:600}
.ws-seg input:focus-visible+label{outline:2px solid var(--accent);outline-offset:-2px}
.ws-seg input:disabled+label{opacity:.55;cursor:default}
.ws-prof{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;margin:12px 0 0;padding:8px 0 0;border-top:1px solid var(--line-soft)}
.ws-prof .ws-k{font-weight:600;font-size:14px}
.ws-prof .ws-said,.ws-run .ws-said{font-size:13px;color:var(--dim)}
.ar-ws{display:inline-flex;align-items:center;gap:4px;font-size:12px;line-height:1.4;color:var(--ink);background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:2px 7px;white-space:nowrap}
/* Mode words and edges distinguish permission states in every custom palette. */
.ar-ws.ws-on{font-weight:600;border-style:double;border-width:3px;padding:0 5px}
.ar-ws.ws-auto{border-style:dashed}
.ws-settings fieldset{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 14px 12px;margin:0 0 12px;min-width:0}
.ws-settings legend{font-weight:600;padding:0 4px}
.ws-settings .ws-line{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:4px 0}
.ws-settings select,.ws-settings input[type=number]{max-width:100%}
.ws-settings input[type=number]{width:6em}
.ws-run{margin:0 0 8px}
.ws-run .ws-line{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.ws-run ul.ws-agents{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:3px;font-size:13.5px}
.ws-run ul.ws-agents b{font-weight:600}
.ws-run .ws-no{color:var(--dim)}
.ws-run .ws-sum{margin:8px 0 0;font-size:14px}
.ws-run .ws-req{margin:8px 0 0;font-size:14px}
.ws-run details.ws-fold{margin:4px 0 0;font-size:13.5px}
.ws-run details.ws-fold>summary{cursor:pointer;color:var(--accent);width:max-content;max-width:100%}
.ws-run .ws-allow1{display:inline-flex;gap:6px;align-items:baseline;margin-left:8px;white-space:nowrap}
@media (max-width:520px){.ws-seg label{padding:3px 8px}}
`;
// Adds WEBSEARCH_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'websearch-css'; s.textContent = WEBSEARCH_CSS; document.head.append(s); })();

const WS_MODE_LABEL = {auto: 'Auto', on: 'On', off: 'Off'};
const WS_RUN_LABEL = {profile: 'Use profile settings', enable: 'Enable for this run', disable: 'Disable for this run'};

// Builds a compact choice of one value: radio buttons drawn as segments (also used by page/context.js).
// Inputs: id names the group and its inputs; label is its accessible name; values are the choices in
//   order; labels maps each value
//   to its text; value is checked first; onPick(v) is called when another value is chosen;
//   disabled disables every segment.
// Returns: the span (role radiogroup).
function wsSeg(id, label, values, labels, value, onPick, disabled){
  const g = el('span', 'ws-seg'); g.id = id; g.setAttribute('role', 'radiogroup'); g.setAttribute('aria-label', label);
  for (const v of values) {
    const r = el('input'); r.type = 'radio'; r.name = id; r.value = v; r.id = id + '-' + v; r.checked = v === value; r.disabled = !!disabled;
    r.setAttribute('aria-label', labels[v]);
    const l = el('label', null, labels[v]); l.htmlFor = r.id;
    r.onchange = () => { if (r.checked) onPick(v); };
    g.append(r, l);
  }
  return g;
}

// Profile Web search choices not saved yet, by profile id: kept while the page is redrawn.
const wsProfileDrafts = new Map();
// Builds an agent profile's Web search control (Auto, On, Off) beside its models: part of the
//   profile's draft, saved with the card's Save and undone by its Cancel, like the models (choosing
//   another model never changes it). An agent that works before a run has no web tools: it gets a
//   line and no control.
// Inputs: p is the agent profile (id, name, web_search); onChange is called when the choice changes.
// Returns: the element, extended with mode() (chosen now), dirty() (differs from the saved one),
//   reset() (back to the saved one) and save() (POST /api/web-search/profile when changed, else no
//   request; resolves to the server's answer or {ok: false, error}).
function webSearchProfileControl(p, onChange){
  const w = p.web_search || {mode: 'auto', capable: true, global: true};
  const box = el('div', 'ws-prof'); box.id = 'aprof-ws-' + p.id; box.dataset.part = 'profile-web-search';
  const k = el('span', 'ws-k', 'Web search'); k.id = 'aprof-ws-k-' + p.id;
  box.mode = () => box.dataset.mode; box.dirty = () => false; box.reset = () => {};
  box.save = async () => ({ok: true});
  box.dataset.mode = w.mode;
  // An agent that works before a run has no web tools: no setting to offer.
  if (!w.capable) { box.append(k, el('span', 'ws-said', 'None: it works before the run starts, without web tools.')); return box; }
  const what = {auto: 'Searches when the task needs current or outside information.',
    on: 'May search whenever it is relevant.', off: 'Never searches, nor reads web pages.'};
  const hint = el('span', 'ws-said'); hint.id = 'aprof-ws-said-' + p.id;
  const sayHint = () => { hint.textContent = !w.global ? 'Web search is off in Settings for every agent.'
    : what[box.dataset.mode] || ''; };
  // Selects mode v: sets the radios, the draft entry and the hint.
  const pick = v => { box.dataset.mode = v;
    for (const r of box.querySelectorAll('input[type=radio]')) r.checked = r.value === v;
    if (v === w.mode) wsProfileDrafts.delete(p.id); else wsProfileDrafts.set(p.id, v);
    sayHint(); };
  const seg = wsSeg('aprof-ws-mode-' + p.id, 'Web search for ' + p.name, ['auto', 'on', 'off'], WS_MODE_LABEL, w.mode,
    v => { pick(v); if (onChange) onChange(); });
  seg.setAttribute('aria-describedby', hint.id);
  box.dirty = () => box.dataset.mode !== w.mode;
  box.reset = () => pick(w.mode);
  box.save = async () => {
    const v = box.dataset.mode; if (v === w.mode) return {ok: true};
    const r = await post('/api/web-search/profile', {profile: p.id, mode: v}).catch(e => ({ok: false, error: String(e)}));
    if (r.ok) { w.mode = v; w.saved = true; wsProfileDrafts.delete(p.id); }
    return r;
  };
  box.append(k, seg, hint);
  // A choice not yet saved, kept while the page is redrawn, like the models' draft.
  if (wsProfileDrafts.has(p.id)) pick(wsProfileDrafts.get(p.id)); else sayHint();
  return box;
}

// Profile Network in commands choices not saved yet, by profile id: kept while the page is redrawn.
const netProfileDrafts = new Map();
const NET_LABEL = {off: 'Off', on: 'On'};
// Builds a built-in agent profile's Network in commands control (Off, On) under its Web search:
//   part of the profile's draft, saved with the card's Save and undone by its Cancel. Only for a
//   built-in agent that runs commands (p.network.capable); Documentation gets a line and no
//   control; any other profile (a custom agent: it is one of its tools) gets nothing.
// Inputs: p is the agent profile (id, name, network {on, capable, why}); onChange is called when
//   the choice changes.
// Returns: the element or null, extended with dirty(), reset() and save() (POST
//   /api/web-search/network when changed; resolves to the server's answer or {ok: false, error}).
function networkProfileControl(p, onChange){
  const n = p.network; if (!n) return null;
  const box = el('div', 'ws-prof'); box.id = 'aprof-net-' + p.id; box.dataset.part = 'profile-network';
  const k = el('span', 'ws-k', 'Network in commands');
  box.dirty = () => false; box.reset = () => {}; box.save = async () => ({ok: true});
  if (!n.capable) {
    if (p.id !== 'documentation') return null;
    box.append(k, el('span', 'ws-said', 'None: ' + n.why)); return box;
  }
  const saved = n.on ? 'on' : 'off';
  const what = {off: 'Its commands reach the package registries only.',
    on: 'Its commands may reach the network beyond the package registries. Haskap’s own services and cloud metadata addresses stay closed.'};
  const hint = el('span', 'ws-said'); hint.id = 'aprof-net-said-' + p.id;
  const pick = v => { box.dataset.mode = v;
    for (const r of box.querySelectorAll('input[type=radio]')) r.checked = r.value === v;
    if (v === saved) netProfileDrafts.delete(p.id); else netProfileDrafts.set(p.id, v);
    hint.textContent = what[v]; };
  const seg = wsSeg('aprof-net-mode-' + p.id, 'Network in commands for ' + p.name, ['off', 'on'], NET_LABEL, saved,
    v => { pick(v); if (onChange) onChange(); });
  seg.setAttribute('aria-describedby', hint.id);
  box.dataset.mode = saved;
  box.dirty = () => box.dataset.mode !== (n.on ? 'on' : 'off');
  box.reset = () => pick(n.on ? 'on' : 'off');
  box.save = async () => {
    const on = box.dataset.mode === 'on'; if (on === n.on) return {ok: true};
    const r = await post('/api/web-search/network', {profile: p.id, on}).catch(e => ({ok: false, error: String(e)}));
    if (r.ok) { n.on = on; netProfileDrafts.delete(p.id); }
    return r;
  };
  box.append(k, seg, hint);
  pick(netProfileDrafts.has(p.id) ? netProfileDrafts.get(p.id) : saved);
  return box;
}

// The tag on an agent's row on Agent profiles: its Web search mode, for every agent that can search
// (On, Auto and Off have explicit labels and distinct edges). Returns the span, or null.
function webSearchRowTag(p){
  const w = p.web_search; if (!w || !w.capable) return null;
  const tone = w.mode === 'on' ? ' ws-on' : w.mode === 'auto' ? ' ws-auto' : '';
  const t = el('span', 'ar-ws' + tone, 'Web search ' + WS_MODE_LABEL[w.mode]); t.dataset.part = 'profile-web-search-tag';
  return t;
}

// Draws Settings → Web search into page from GET /api/web-search: the global switch, the preferred
//   fallback connection, searches per run, strict search limits and paid search.
// Returns: a Promise that resolves when drawn (a load failure is drawn as a problem line).
// Side effects: each control saves itself at once (POST /api/web-search with that one change) and
//   is put back when the save is refused; the outcome is said in a status line and announced.
async function drawWebSearchSettings(page){
  let d; try { d = await api('/api/web-search'); } catch (e) { d = {error: String(e)}; }
  if (d.error) { page.append(el('div', 'problem', 'Could not load the web search settings: ' + d.error)); return; }
  const wrap = el('div', 'ws-settings'); wrap.id = 'web-search-settings'; wrap.dataset.part = 'web-search-settings';
  const said = el('div', 'aprof-status'); said.id = 'ws-settings-said'; said.setAttribute('role', 'status');
  // A saved value that could not be used (read as its restricted value), or an environment override.
  if (d.notice) { const w = el('p', 'notice', d.notice); w.dataset.part = 'web-search-notice'; wrap.append(w); }
  // Saves one change; returns true when the server accepted it (and keeps its new settings in d).
  const saveOne = async (change, what) => {
    said.textContent = 'Saving…';
    const r = await post('/api/web-search', change).catch(e => ({ok: false, error: String(e)}));
    if (!r.ok) { said.textContent = 'Not saved: ' + sentence(r.error || 'try again'); return false; }
    d = r.web_search; said.textContent = 'Saved: ' + what + '.'; announce('Saved: ' + what + '.'); return true;
  };
  // A checkbox that saves change(checked) at once and is put back when the save is refused.
  const check = (id, text, value, change, what) => {
    const lab = el('label', 'check'); const cb = el('input'); cb.type = 'checkbox'; cb.id = id; cb.checked = !!value;
    cb.onchange = async () => { if (!await saveOne(change(cb.checked), what(cb.checked))) cb.checked = !cb.checked; };
    lab.append(cb, ' ' + text); return lab;
  };
  // The global switch.
  const g = el('fieldset'); g.append(el('legend', null, 'Web search'));
  g.append(check('ws-enabled', 'Allow agents to search the web', d.enabled, v => ({enabled: v}),
    v => v ? 'web search allowed' : 'web search off for every agent and run'));
  const gh = el('p', 'hint', 'Off until you turn it on. Off stops every agent and run from searching, runs under way included. Each agent’s own setting is on its Agent profile.');
  gh.id = 'ws-enabled-hint'; g.append(gh); g.querySelector('#ws-enabled').setAttribute('aria-describedby', gh.id);
  const prof = el('a', 'small', 'Agent profiles'); prof.href = hashOf({kind: 'profiles', tab: ''}); prof.id = 'ws-profiles-link';
  prof.onclick = e => { e.preventDefault(); open('profiles'); };
  g.lastChild.append(' ', prof);
  // The preferred fallback connection.
  const f = el('fieldset'); f.append(el('legend', null, 'Fallback search connection'));
  const sel = el('select'); sel.id = 'ws-fallback';
  for (const o of d.fallbacks || []) { const op = el('option', null, o.label); op.value = o.id; op.disabled = !o.selectable; op.selected = o.id === (d.fallback || ''); sel.append(op); }
  const fl = el('div', 'ws-line'); const fll = el('label', null, 'Preferred connection'); fll.htmlFor = sel.id; fl.append(fll, sel);
  const why = el('p', 'hint'); why.id = 'ws-fallback-line';
  // Says what the chosen fallback connection is and that it is used only when an agent's own
  // subscription cannot search.
  const sayWhy = () => { const o = (d.fallbacks || []).find(x => x.id === sel.value);
    why.textContent = !o ? '' : o.id ? sentence(o.line) + ' Used only when an agent’s own subscription cannot search.' : o.line; };
  sel.setAttribute('aria-describedby', why.id); sayWhy();
  sel.onchange = async () => { const was = d.fallback || ''; if (!await saveOne({fallback: sel.value}, 'fallback search connection')) sel.value = was; sayWhy(); };
  f.append(fl, why);
  // The limit.
  const l = el('fieldset'); l.append(el('legend', null, 'Usage limit'));
  const n = el('input'); n.type = 'number'; n.id = 'ws-limit'; n.min = String((d.limits || {}).min || 1); n.max = String((d.limits || {}).max || 100); n.step = '1'; n.value = String(d.limit_per_run);
  const nl = el('div', 'ws-line'); const nll = el('label', null, 'Searches per run'); nll.htmlFor = n.id; nl.append(nll, n);
  // Saves searches per run when it is a whole number within the server's limits; else says why and
  // puts the saved value back.
  n.onchange = async () => { const v = Number(n.value); if (!Number.isInteger(v) || v < +n.min || v > +n.max) { said.textContent = 'Not saved: searches per run must be a whole number from ' + n.min + ' to ' + n.max + '.'; n.value = String(d.limit_per_run); return; }
    if (!await saveOne({limit_per_run: v}, 'searches per run')) n.value = String(d.limit_per_run); };
  l.append(nl, el('p', 'hint', 'Also the limit of each Task Planner conversation. New runs only; a run keeps the limit it started with.'));
  // Strict search limits (harness.research.routes.strict_of): no best-effort search.
  l.append(check('ws-strict', 'Strict search limits', d.strict !== false, v => ({strict: v}),
    v => v ? 'strict search limits on' : 'strict search limits off: best-effort search allowed'));
  const sl = el('p', 'hint', d.strict_line || ''); sl.id = 'ws-strict-line'; l.append(sl);
  l.querySelector('#ws-strict').setAttribute('aria-describedby', sl.id);
  // Paid search.
  const p = el('fieldset'); p.append(el('legend', null, 'Paid search'));
  p.append(check('ws-paid', 'Allow paid search to be chosen for a run', d.paid_enabled, v => ({paid_enabled: v}),
    v => v ? 'paid search can be chosen for a run' : 'paid search off'));
  p.append(el('p', 'hint', d.paid_line || ''));
  wrap.append(g, f, l, p, said);
  page.append(wrap);
}

// Whether "Each agent" on a run's setup was left open: kept across the checks that redraw it.
let wsEachOpen = false;
// Builds a run's Web search on its setup page, before Start: the run level (use the profile
//   settings, enable or disable for this run), whether the task requires search, a summary line,
//   each agent folded (whether it may search and why, its route, and an explicit allowance for an
//   agent whose profile is Off), and Auto's reason for this task.
// Inputs: s is the team's search view (tv.search); params the run's parameters
//   (search_overrides); set(change, said) changes this run's parameters (search_mode,
//   search_overrides) and checks the team again.
// Returns: the box, or null when the view has no policy. Sends no request itself.
function runWebSearch(s, params, set){
  const pol = (s || {}).policy; if (!pol) return null;
  const box = el('div', 'ws-run'); box.id = 'run-ws'; box.dataset.part = 'run-web-search'; box.dataset.mode = pol.mode;
  const line = el('div', 'ws-line');
  const seg = wsSeg('run-ws-mode', 'Web search for this run', ['profile', 'enable', 'disable'], WS_RUN_LABEL, pol.mode,
    v => set({search_mode: v}, v === 'profile' ? 'Web search follows the profile settings.' : v === 'enable' ? 'Web search enabled for this run.' : 'Web search disabled for this run.'), !pol.global);
  line.append(seg); box.append(line);
  if (!pol.global) {
    const off = el('p', 'warn-note'); off.id = 'run-ws-global-off';
    off.append('Web search is turned off in Settings. ');
    const a = el('a', null, 'Settings → Web search'); a.href = '#settings/search'; a.onclick = e => { e.preventDefault(); goSection('search'); };
    off.append(a, '.'); box.append(off);
  }
  // A task the Task Planner marked as needing current web evidence: said
  // once, with its reason (then not again in the Auto hint below).
  const t = pol.task || {}, req = !!(pol.required || s.required);
  if (req) { const r = el('p', 'ws-req'); r.id = 'run-ws-required'; r.dataset.part = 'run-web-search-required';
    r.append(el('b', null, 'This task requires web search:'), ' ' + (t.search && t.why ? sentence(t.why) : 'the Task Planner found it needs current information from the web.'));
    box.append(r); }
  // One line for the whole team, then each agent folded: whether it may
  // search and why (harness.ui.search_permission, the agent cards' words),
  // its route only when it may, and for an agent whose profile is Off the
  // allowance for this run. An Off profile is never allowed silently: the
  // person allows it for this run by name, or it stays off.
  const aff = pol.affected || [];
  const ask = pol.global && pol.mode !== 'disable' && aff.length && (pol.mode === 'enable' || pol.required || aff.some(a => a.allowed));
  const allowOf = new Map(aff.map(a => [a.agent, a]));
  const shown = (pol.agents || []).filter(a => a.search || !a.helper || allowOf.has(a.agent));
  const sum = el('p', 'ws-sum'); sum.id = 'run-ws-summary'; sum.dataset.part = 'run-web-search-summary';
  sum.textContent = pol.summary || '';
  if (sum.textContent) box.append(sum);
  const fold = el('details', 'ws-fold'); fold.id = 'run-ws-each';
  const offs = shown.filter(a => allowOf.has(a.agent)).length;
  fold.append(el('summary', null, 'Each agent (' + shown.length + ')' + (ask && offs ? ' · allow an Off profile for this run' : '')));
  // Kept open across the checks that redraw it; and a search this task needs
  // that only an allowance can give puts the boxes in view.
  fold.open = wsEachOpen || !!(ask && pol.required && aff.some(a => !a.allowed));
  fold.ontoggle = () => { wsEachOpen = fold.open; };
  const ul = el('ul', 'ws-agents'); ul.id = 'run-ws-agents';
  // The route each searching agent gets: said once when they all share it.
  // The route line the search view gives agent a, or ''.
  const routeOf = a => ((s.agents || []).find(x => x.agent === a.agent) || {}).line || '';
  const routes = [...new Set(shown.filter(a => a.search).map(routeOf))];
  const one = routes.length === 1 && shown.filter(a => a.search).length > 1 ? routes[0] : '';
  for (const a of shown) {
    const li = el('li'); li.dataset.agent = a.agent; li.dataset.search = String(a.search); li.dataset.reason = a.reason || '';
    const perm = a.permission || {line: a.line || ''};
    li.append(el('b', null, a.name + ': '), el('span', a.search ? null : 'ws-no', perm.line));
    if (a.search && routeOf(a) && !one) li.append(' ', el('span', 'ws-said', routeOf(a)));
    const off = allowOf.get(a.agent);
    if (ask && off) {
      const lab = el('label', 'ws-allow1'); const cb = el('input'); cb.type = 'checkbox'; cb.id = 'run-ws-allow-' + a.agent; cb.checked = !!off.allowed; cb.dataset.agent = a.agent;
      cb.onchange = () => { const now = new Set(params.search_overrides || []); cb.checked ? now.add(a.agent) : now.delete(a.agent);
        set({search_overrides: [...now].sort()}, cb.checked ? 'Web search allowed for ' + a.name + ' in this run.' : 'Web search stays off for ' + a.name + '.'); };
      lab.append(cb, el('span', null, 'Allow for this run'));
      li.append(lab);
    }
    ul.append(li);
  }
  if (one) { const r = el('p', 'ws-said'); r.id = 'run-ws-route'; r.textContent = 'Each one that may search: ' + one; fold.append(ul, r); }
  else fold.append(ul);
  if (shown.length) box.append(fold);
  if (t.why && !req && pol.mode === 'profile' && (pol.agents || []).some(a => a.setting === 'auto')) {
    // Name who Auto lets search, so the hint never reads against the summary
    // above (Auto may want search while every agent it chose is off).
    const chose = (pol.agents || []).filter(a => a.setting === 'auto' && a.search).map(a => a.name);
    const who = !t.search ? '' : chose.length ? ' Searching: ' + chose.join(', ') + '.'
      : ' No agent set to Auto can search here; see each agent above.';
    const p = el('p', 'hint'); p.id = 'run-ws-task';
    p.textContent = 'Auto, for this task: ' + sentence(t.why) + (t.by === 'planner' ? ' (Task Planner)' : '') + who; box.append(p); }
  return box;
}
