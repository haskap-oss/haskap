// harness/ui/page/paid_search.js
// Purpose: Settings, Models: Paid web search, on or off (off until turned on, confirmed first:
//   it bills a key), and when on, which connected key it uses, each with its vendor's price.
//   Nothing is sent by saving it. Also how what a run's searches were billed is said.
// Used by: index.html drawModelsSettings (paidSearchRow, the card's last row), page/entry_run.js and
//   page/sources.js (paidSearchWords, searchMoney); reads and saves with GET and POST /api/paid-search
//   (harness.ui.paid_search_view). Works at 390px wide.
//
// The row is one function that returns one element, so where it stands is one line of its caller.
// What is said after a save takes the place of the line that stood there, in the room both need,
// so no control moves.

const PAID_SEARCH_CSS = `
.paid-search{border-top:1px solid var(--line-soft)}
.paid-search>.set-row{border-top:0}
.paid-search>.paid-search-with{padding-top:0}
.paid-search-with select{width:380px;max-width:100%;min-height:34px;font-size:13px}
.paid-search-say{display:grid;padding:0 20px 14px;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.paid-search-say>*{grid-area:1/1;margin:0;transition:none}
.paid-search-say>[data-off]{visibility:hidden}
.paid-search-desc{display:grid}
.paid-search-desc>*{grid-area:1/1}
.paid-search-desc>[data-off]{visibility:hidden}
.paid-search-no{padding:0 20px 14px;margin-top:-8px;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.paid-search-no[hidden],.paid-search-why[hidden]{display:none}
.paid-search-no button{font-size:inherit;margin-inline-start:5px}
.paid-search-why p{margin:6px 0 0}
@media(max-width:620px){.paid-search-say,.paid-search-no{padding-inline-start:16px;padding-inline-end:16px}.paid-search-say>*{min-height:2.9em}.paid-search-no{margin-top:-16px}.paid-search-no button{min-height:44px;min-width:44px}.paid-search-with select{width:100%}}
`;
(() => { const s = document.createElement('style'); s.id = 'paid-search-css'; s.textContent = PAID_SEARCH_CSS; document.head.append(s); })();

// Dollars, with the digits a search's price has ("$0.0112", "$0.035", "$1.20"), so amounts add up as
// they are read.
function searchMoney(usd){ const t = Number(usd || 0).toFixed(4); return '$' + t.replace(/0{1,2}$/, ''); }

// What a run's searches were billed (harness.entries.search_service.paid_total), in words: its
// total is the sum of its rows. opts.counted false: without ", counted in this run’s spending."
// (page/sources.js, where the run's spending is said beside it).
function paidSearchWords(p, opts){
  const keys = p.keys || [], and = (list, last) => T('{list} and {last}', {list, last});
  const parts = [p.searches || !p.failed ? (n => plural(n, T('{n} web search', {n}), T('{n} web searches', {n})))(p.searches) : '',
    p.failed ? (n => plural(n, T('{n} failed attempt', {n}), T('{n} failed attempts', {n})))(p.failed) : ''].filter(Boolean);
  const what = parts.length ? parts.reduce(and) : '';
  const vars = {what, names: keys.length ? keys.reduce(and) : '', cost: p.estimated ? (p.confirmed
    ? T('about {usd} ({confirmed} confirmed, the rest estimated)', {usd: searchMoney(p.usd), confirmed: searchMoney(p.confirmed)})
    : T('about {usd} (estimated)', {usd: searchMoney(p.usd)})) : searchMoney(p.usd)};
  if (opts && opts.counted === false) {
    if (keys.length > 1) return p.unknown ? T('{what} on your {names} keys: {cost}, and one whose cost is not known yet', vars)
      : T('{what} on your {names} keys: {cost}', vars);
    return p.unknown ? T('{what} on your {names} key: {cost}, and one whose cost is not known yet', vars) : T('{what} on your {names} key: {cost}', vars);
  }
  if (keys.length > 1) return p.unknown ? T('{what} on your {names} keys: {cost}, and one whose cost is not known yet, counted in this run’s spending.', vars)
    : T('{what} on your {names} keys: {cost}, counted in this run’s spending.', vars);
  return p.unknown ? T('{what} on your {names} key: {cost}, and one whose cost is not known yet, counted in this run’s spending.', vars)
    : T('{what} on your {names} key: {cost}, counted in this run’s spending.', vars);
}

// Names as a sentence lists them, from "A, B, C": "A, B and C" (and) or "A, B or C" (or), in the
// language in force.
function paidSearchList(joined, or){
  return joined.replace(/^(.*), ([^,]*)$/, (m, list, last) => (or ? T('{list} or {last}', {list, last}) : T('{list} and {last}', {list, last})));
}

// The words of a menu choice: a key and what its search costs.
function paidSearchChoice(k){ return k.name + ' · ' + k.words + (k.available ? '' : ' ' + T('(can’t search now)')); }

// Whether a spending cap for keys is set, as key_cap.js last read or saved it (else as d says).
function paidSearchCapped(d){ return typeof keySpendCap !== 'undefined' && keySpendCap ? keySpendCap.usd_per_day != null : d.cap != null; }

// The row: its switch, and when on "Search with" and one line. tab: the address's, scrolled to
// when it names this row (#settings/models/paid-search).
async function paidSearchRow(tab){
  const box = el('div', 'paid-search'); box.id = 'paid-search'; box.dataset.part = 'paid-search';
  let d = await api('/api/paid-search').catch(e => ({error: String(e.message || e)}));
  if (d.error) { box.append(setRow(T('Paid web search'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return box; }
  const desc = el('span', 'paid-search-desc'), capped = el('span'), uncapped = el('span'), sw = setSwitch(false, T('Paid web search'), null, 'paid-search-on');
  const row = setRow(T('Paid web search'), desc, sw);
  const sel = el('select'); sel.id = 'paid-search-key'; sel.setAttribute('aria-label', T('Search with'));
  const lab = el('label', 'set-t', T('Search with')); lab.htmlFor = sel.id;
  const pick = setRow(lab, null, sel); pick.classList.add('paid-search-with');
  // The standing line and what a save said, one over the other.
  const say = el('div', 'paid-search-say'), idle = el('p'), told = el('p'); told.setAttribute('role', 'status'); told.dataset.part = 'paid-search-status';
  say.append(idle, told);
  desc.append(capped, uncapped);
  // A connected key that cannot be used, on one line, and why, opened and closed in place (the
  // card's last part, so opening it moves nothing above).
  const no = el('div', 'paid-search-no'), noLine = el('span'), why = setLink(T('Why?')), reasons = el('div', 'paid-search-why');
  no.dataset.part = 'paid-search-no'; reasons.id = 'paid-search-why'; reasons.hidden = true;
  why.dataset.part = 'paid-search-why'; why.setAttribute('aria-expanded', 'false'); why.setAttribute('aria-controls', reasons.id);
  why.onclick = () => { reasons.hidden = !reasons.hidden; why.setAttribute('aria-expanded', String(!reasons.hidden)); };
  no.append(noLine, why, reasons);
  let timer = 0;
  const tell = (words, keep) => { clearTimeout(timer); told.textContent = words; idle.toggleAttribute('data-off', !!words); if (words && !keep) timer = setTimeout(() => tell(''), 6000); };
  const paint = () => {
    const usable = d.keys.filter(k => k.available), using = d.keys.find(k => k.id === d.using);
    sw.setAttribute('aria-checked', String(d.on));
    // Nothing to turn on without a key; it can always be turned off.
    sw.hidden = !d.on && !usable.length;
    const supported = () => paidSearchList(d.supported.map(n => n.replace(/ API$/, '')).join(', '), true);
    const words = cap => d.plan ? T('Included with your {plan}. Your keys are billed only when no connected plan can search.', {plan: d.plan})
      : usable.length || d.on ? (cap ? T('Used only when no connected plan can search. It bills your key and counts toward your spending cap.')
        : T('Used only when no connected plan can search. It bills your key. No spending cap is set; each run’s own spending limit still applies.'))
      : /^[AEIO]/.test(d.supported[0]) ? T('Connect a plan that can search, or an {names} key.', {names: supported()})
        : T('Connect a plan that can search, or a {names} key.', {names: supported()});
    const cap = paidSearchCapped(d);
    capped.textContent = words(true); uncapped.textContent = words(false);
    capped.toggleAttribute('data-off', !cap); uncapped.toggleAttribute('data-off', cap);
    capped.setAttribute('aria-hidden', String(!cap)); uncapped.setAttribute('aria-hidden', String(cap));
    const names = d.unusable.map(k => k.name);
    no.hidden = !names.length || (!d.on && (!!d.plan || !!usable.length));
    noLine.textContent = T('{names} can’t be used for this.', {names: paidSearchList(names.join(', '))});
    reasons.textContent = '';
    for (const k of d.unusable) {
      // (The link stands where {link} is in the sentence.)
      const [before, after] = T('{name}: {why}. {link}, read {when}.', {name: k.name, why: k.why, when: k.read}).split('{link}');
      const p = el('p', null, before); const a = el('a', null, k.named || T('Its page')); a.href = k.source; a.target = '_blank'; a.rel = 'noopener noreferrer';
      p.append(a, after || ''); reasons.append(p);
    }
    const would = d.keys.find(k => k.id === (d.chosen || d.automatic) && k.available) || usable[0];
    pick.hidden = !d.on || !d.keys.length; say.hidden = !d.on && !would;
    sel.textContent = '';
    const auto = d.keys.find(k => k.id === d.automatic);
    const add = (v, words, can) => { const o = el('option', null, words); o.value = v; o.disabled = !can; sel.append(o); };
    if (d.keys.length > 1 || d.chosen === '') add('', d.keys.length > 1 || !auto ? T('Automatic (lowest known price first)') : paidSearchChoice(auto), true);
    if (d.keys.length > 1 || d.chosen) for (const k of d.keys) add(k.id, paidSearchChoice(k), k.available || k.id === d.chosen);
    if (d.chosen && !d.keys.some(k => k.id === d.chosen)) add(d.chosen, T('{name} (not connected)', {name: d.chosen}), true);
    sel.value = d.chosen;
    idle.textContent = !d.on ? (would ? T('Would use {name}, {price}, as of {when}.', {name: would.name, price: would.words, when: d.as_of}) : '')
      : d.keys.length ? (using ? T('Now: {name}, {price}, as of {when}.', {name: using.name, price: using.words, when: d.as_of})
        : d.chosen ? T('No search is sent: that key can’t search now.') : T('No search is sent: no connected key can search now.'))
      : T('No key that can search is connected, so nothing is billed.');
  };
  const save = async body => {
    tell(T('Saving…'), true); sel.disabled = true; sw.disabled = true; sw.setAttribute('aria-disabled', 'true');
    const r = await post('/api/paid-search', body).catch(e => ({ok: false, error: String(e.message || e)}));
    sel.disabled = false; sw.disabled = false; sw.removeAttribute('aria-disabled');
    if (!r.ok) { paint(); tell(T('Not saved: {error}', {error: r.error || T('try again.')})); return false; }
    d = r.paid_search; paint();
    const using = d.keys.find(k => k.id === d.using);
    tell('');
    if (d.on) notifySaved(using ? T('Saved: searches bill your {name} key when no plan can search.', {name: using.name})
      : T('Saved: on, but no connected key can search now.'));
    if (typeof announce === 'function') announce(d.on ? T('Paid web search is on.') : T('Paid web search is off.'));
    dispatchEvent(new Event('haskap-search-changed'));
    return true;
  };
  // One click turns it on: the row already says it bills the key, so no separate warning pop-up.
  sw.onclick = e => { e.stopPropagation(); if (sw.disabled) return; save(d.on ? {on: false} : {on: true, confirm: true}); };
  sel.onchange = () => save({connection: sel.value});
  paint();
  // A cap set or taken away in its own row, above: said here once it is saved.
  const onCap = e => { if (!box.isConnected) { document.removeEventListener('change', onCap); return; } if (e.target && e.target.id === 'key-cap-usd') for (const ms of [400, 1500, 4000]) setTimeout(() => { if (box.isConnected) paint(); }, ms); };
  setTimeout(() => document.addEventListener('change', onCap), 0);
  box.append(row, pick, say, no);
  if (d.notice) box.append(setRow(null, el('span', 'problem', d.notice)));
  if (tab === 'paid-search') setTimeout(() => { if (box.isConnected) { box.scrollIntoView({block: 'center'}); (sw.hidden ? sel : sw).focus({preventScroll: true}); } }, 60);
  return box;
}
