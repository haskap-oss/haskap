// harness/ui/page/websearch.js
// Purpose: Settings → Web search: who may search the web is each agent's own setting (saved as
//   it was, and applied as saved), a workflow can set it for its steps and a run can turn it off;
//   this page sets the preferred fallback connection, the search limit, strict limits and paid
//   search.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html renderSettings
//   (drawWebSearchSettings).
//
// Saving or choosing here sends nothing to a provider and starts no search. Served after
// index.html's own script (harness.ui.server.page_bytes), so it uses the page's helpers (el, api,
// post, sentence, announce, hashOf, open).
const WEBSEARCH_CSS = `
.ws-settings fieldset{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 14px 12px;margin:0 0 12px;min-width:0}
.ws-settings legend{font-weight:600;padding:0 4px}
.ws-settings .ws-line{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:4px 0}
.ws-settings select,.ws-settings input[type=number]{max-width:100%}
.ws-settings input[type=number]{width:6em}
`;
// Adds WEBSEARCH_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'websearch-css'; s.textContent = WEBSEARCH_CSS; document.head.append(s); })();

// Draws Settings → Web search: the profile/workflow/run explanation, preferred fallback
//   connection, searches per run, strict search limits and paid search.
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
  // Web search is an agent setting, with workflow and per-run overrides; there is no global switch.
  const g = el('fieldset'); g.append(el('legend', null, 'Web search'));
  const gh = el('p', 'hint', 'Each agent searches as its own settings say; a workflow can set it for its own steps; a run can turn it off for itself.');
  gh.id = 'ws-profile-policy'; g.append(gh);
  const prof = el('a', 'small', 'Agents and workflows'); prof.href = hashOf({kind: 'profiles', tab: ''}); prof.id = 'ws-profiles-link';
  prof.onclick = e => { e.preventDefault(); open('profiles'); };
  gh.append(' ', prof);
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
  l.append(nl, el('p', 'hint', 'Also the limit of each conversation with Haskap. New runs only; a run keeps the limit it started with.'));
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
