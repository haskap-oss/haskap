// harness/ui/page/search.js
// Purpose: Shared web search display: a route card's line on web search, and Settings, Models, Web
//   search: the plan searches go through.
// Used by: the page, as one of its parts (harness.ui.server.page_script); index.html routeCard
//   (searchCardLine) and drawModelsSettings (searchPlanRow; GET and POST /api/web-search,
//   harness.ui.search_settings_view).
//
// Web search on Model providers (each card's one line). It comes from the one search
// record (harness.providers.search.routes, viewed by harness.ui.search_view): a route
// card's `search`. Nothing here sends anything to a provider or starts a search (only a
// route card's Check again sends one). Served inside the page as an
// script after index.html's own (harness.ui.server.page_script), so it
// uses the page's helpers (el, post, sentence, whenCell).
const SEARCH_CSS = `
fieldset.search-ctl{border:1px solid var(--line-soft);border-radius:var(--r-box);padding:8px 12px 10px;margin:10px 0}
fieldset.search-ctl legend{font-weight:600;font-size:14px;padding:0 4px}
.search-now{margin:0;font-size:14px;display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline}
.search-now .search-bill{color:var(--dim);font-size:13px}
.search-now button{margin-inline-start:auto}
.search-paid{margin:6px 0 0}
.search-limit{margin:6px 0 0;font-size:13.5px;border-inline-start:3px solid var(--st-warning);padding:4px 10px;background:var(--panel);border-start-start-radius:0;border-start-end-radius:var(--r-ctl);border-end-end-radius:var(--r-ctl);border-end-start-radius:0}
.search-limit .search-alts{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;align-items:center}
.search-agents{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:2px;font-size:13px;color:var(--dim)}
.search-agents b{color:var(--ink);font-weight:600}
.search-blocked{margin:6px 0 0}
ul.search-opts{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:4px}
.search-opt{display:grid;grid-template-columns:auto 1fr;gap:0 8px;align-items:baseline;font-size:14px}
.search-opt label{display:flex;flex-wrap:wrap;gap:0 8px}
.search-opt .search-sub{color:var(--dim);font-size:13px}
.search-opt[data-selectable=false] .search-name{color:var(--dim)}
.pcard .psearch{font-size:13.5px}
.search-plan{border-top:1px solid var(--line-soft)}
.search-plan>.set-row{border-top:0}
.search-plan select{width:380px;max-width:100%;min-height:34px;font-size:13px}
.search-plan>.psearch{margin:-4px 0 0;padding:0 20px 14px;font-size:12.5px;overflow-wrap:anywhere}
@media(max-width:620px){.search-plan select{width:100%;min-height:44px}.search-plan>.psearch{padding-inline:16px}}
.tl.search-row .tl-what q{font-style:normal}
`;
// Adds SEARCH_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'search-css'; s.textContent = SEARCH_CSS; document.head.append(s); })();

// Builds a route card's one line on web search (Model providers), with Check again when the record
//   offers it. row: a prefix for its ids where the card's own line is on the page too (Settings' Web
//   search row, whose line names the plan and stays).
// Returns: the paragraph, or null when the route has no search line.
// Side effects (Check again only): POST /api/search/check {connection}, which sends one search;
//   then rewrites the line and says the outcome; the button is removed once a search goes through.
function searchCardLine(r, row){
  const s = r.search; if (!s || !s.line) return null;
  const p = el('p', 'pline dim psearch', s.line); p.id = 'search-' + (row || '') + r.id; p.dataset.part = 'route-search';
  p.dataset.status = s.status || ''; p.dataset.billing = s.billing || '';
  // A route the provider refused search on: Check again sends one search,
  // only when chosen here.
  if (s.check_again) {
    const b = el('button', 'ghost small', T('Check again')); b.type = 'button'; b.id = 'search-check-' + (row || '') + r.id; b.dataset.part = 'search-check';
    const said = el('span', 'search-check-said'); said.setAttribute('role', 'status');
    b.onclick = async () => {
      b.disabled = true; uiSay(said, T('Checking with one search…'));
      const out = await post('/api/search/check', {connection: r.id}).catch(e => ({ok: false, error: String(e)}));
      if (out.search && out.search.line && !row) p.firstChild.textContent = out.search.line;
      // Refused again: the card line already gives the reason; say only when
      // it was checked. Anything else (a limit, a timeout) is new: say it.
      const at = whenText(new Date().toISOString()).split(' ').pop();
      said.textContent = out.ok ? ' ' + T('The search went through: search is available again.')
        : out.outcome === 'refused' ? ' ' + T('Checked at {when}: still refused.', {when: at})
        : ' ' + sentence(out.reason || out.error || T('The search did not go through.'));
      b.disabled = !!out.ok;
      if (out.ok) { b.remove(); dispatchEvent(new Event('haskap-search-changed')); }
    };
    p.append(' ', b, said);
  }
  return p;
}

// Settings, Models, Web search: the plan every web search goes through, Automatic or one of the
// connected plans; what that means now, under its name; and each plan its provider refused search
// on, why, with Check again. tab: the address's, scrolled to when it names this row
// (#settings/models/web-search). Returns: the row, or null with no connected plan to choose.
async function searchPlanRow(tab){
  const box = el('div', 'search-plan'); box.id = 'web-search'; box.dataset.part = 'web-search';
  let d = await api('/api/web-search').catch(e => ({error: String(e.message || e)}));
  if (d.error) { box.append(setRow(T('Web search'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return box; }
  if (!d.plans.length) return null;
  const sel = el('select'); sel.id = 'web-search-plan';
  const lab = el('label', 'set-t', T('Web search')); lab.htmlFor = sel.id;
  const says = el('span'); says.dataset.part = 'web-search-says';
  box.append(setRow(lab, says, sel));
  const paint = () => {
    const mine = d.plans.find(p => p.id === d.chosen);
    says.textContent = mine && mine.available ? T('Every web search goes through your {name} plan.', {name: mine.name})
      : mine ? T('Your {name} plan can’t search now, so Automatic is used until it can.', {name: mine.name})
      : T('Automatic uses the plan a run is on when it can search, else another of your plans.');
    sel.textContent = '';
    const add = (v, words, can) => { const o = el('option', null, words); o.value = v; o.disabled = !can; sel.append(o); };
    add('', T('Automatic'), true);
    for (const p of d.plans) add(p.id, T('{name} plan', {name: p.name}) + (p.available ? '' : ' ' + T('(can’t search now)')), p.available || p.id === d.chosen);
    sel.value = d.chosen;
    for (const old of box.querySelectorAll(':scope > .psearch, :scope > [data-part=web-search-notice]')) old.remove();
    for (const p of d.plans) if (p.search) box.append(searchCardLine({id: p.id, search: p.search}, 'plan-'));
    if (d.notice) { const n = setRow(null, el('span', 'problem', d.notice)); n.dataset.part = 'web-search-notice'; box.append(n); }
  };
  sel.onchange = async () => {
    sel.disabled = true;
    const r = await post('/api/web-search', {plan: sel.value}).catch(e => ({ok: false, error: String(e.message || e)}));
    sel.disabled = false;
    if (r.ok) { d = r.web_search; paint(); notifySaved(says.textContent); }
    else { paint(); says.textContent = T('Not saved: {error}', {error: r.error || T('try again.')}); }
    sel.focus({preventScroll: true});
  };
  // A plan's Check again went through, here or on its card: it can be chosen now.
  const again = async () => {
    if (!box.isConnected) { removeEventListener('haskap-search-changed', again); return; }
    const now = await api('/api/web-search').catch(() => null); if (now && now.plans) { d = now; paint(); }
  };
  addEventListener('haskap-search-changed', again);
  paint();
  if (tab === 'web-search') setGoTo(box, () => sel);
  return box;
}
