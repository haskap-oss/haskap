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
.paid-search-no button{font-size:inherit;margin-left:5px}
.paid-search-why p{margin:6px 0 0}
.paid-search-pop p{margin:0 0 10px}
@media(max-width:620px){.paid-search-say,.paid-search-no{padding-left:16px;padding-right:16px}.paid-search-say>*{min-height:2.9em}.paid-search-no{margin-top:-16px}.paid-search-no button{min-height:44px;min-width:44px}.paid-search-with select{width:100%}}
`;
(() => { const s = document.createElement('style'); s.id = 'paid-search-css'; s.textContent = PAID_SEARCH_CSS; document.head.append(s); })();

// Dollars, with the digits a search's price has ("$0.0112", "$0.035", "$1.20"), so amounts add up as
// they are read.
function searchMoney(usd){ const t = Number(usd || 0).toFixed(4); return '$' + t.replace(/0{1,2}$/, ''); }

// What a run's searches were billed (harness.entries.search_service.paid_total), in words: its
// total is the sum of its rows.
function paidSearchWords(p){
  const count = (n, one, many) => n + ' ' + (n === 1 ? one : many), keys = p.keys || [];
  const what = [p.searches || !p.failed ? count(p.searches, 'web search', 'web searches') : '', p.failed ? count(p.failed, 'failed attempt', 'failed attempts') : ''].filter(Boolean).join(' and ');
  return what + ' on your ' + keys.join(' and ') + ' key' + (keys.length > 1 ? 's' : '') + ': '
    + (p.estimated ? 'about ' + searchMoney(p.usd) + (p.confirmed ? ' (' + searchMoney(p.confirmed) + ' confirmed, the rest estimated)' : ' (estimated)') : searchMoney(p.usd))
    + (p.unknown ? ', and one whose cost is not known yet' : '') + ', counted in this run’s spending.';
}

// The words of a menu choice: a key and what its search costs.
function paidSearchChoice(k){ return k.name + ' · ' + k.words + (k.available ? '' : ' (can’t search now)'); }

// Whether a spending cap for keys is set, as key_cap.js last read or saved it (else as d says).
function paidSearchCapped(d){ return typeof keySpendCap !== 'undefined' && keySpendCap ? keySpendCap.usd_per_day != null : d.cap != null; }

// Asks before it is turned on: it bills the key. go() turns it on.
function paidSearchConfirm(d, go){
  const s = setPop('Turn on paid web search?', {part: 'paid-search-confirm', cls: 'paid-search-pop'});
  const k = d.keys.find(x => x.id === (d.chosen || d.using)) || d.keys.find(x => x.available) || d.keys[0];
  s.body.append(
    el('p', null, 'When no connected plan can search the web (none is connected, or it is at its limit), searches bill your ' + k.name + ' key: ' + k.words + ', as of ' + d.as_of + '.'),
    el('p', null, (paidSearchCapped(d) ? 'It counts toward each run’s spending limit and your spending cap, checked before each search' : 'It counts toward each run’s spending limit, checked before each search' ) + (d.estimate ? ' (each holds about ' + d.estimate + ' until its real cost is known; a search on its way can end slightly over)' : '') + '. Scheduled and Full auto runs use it within the same limits.'));
  if (!paidSearchCapped(d)) s.body.append(el('p', null, 'No spending cap is set; each run’s own spending limit still applies.'));
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.dataset.part = 'paid-search-cancel'; cancel.onclick = s.close;
  const yes = el('button', 'primary', 'Turn on'); yes.type = 'button'; yes.dataset.part = 'paid-search-yes';
  yes.onclick = () => { s.close(); go(); };
  s.foot.append(cancel, yes);
  yes.focus();
}

// The row: its switch, and when on "Search with" and one line. tab: the address's, scrolled to
// when it names this row (#settings/models/paid-search).
async function paidSearchRow(tab){
  const box = el('div', 'paid-search'); box.id = 'paid-search'; box.dataset.part = 'paid-search';
  let d = await api('/api/paid-search').catch(e => ({error: String(e.message || e)}));
  if (d.error) { box.append(setRow('Paid web search', null, el('p', 'problem', 'Could not load this setting: ' + d.error))); return box; }
  const desc = el('span', 'paid-search-desc'), capped = el('span'), uncapped = el('span'), sw = setSwitch(false, 'Paid web search', null, 'paid-search-on');
  const row = setRow('Paid web search', desc, sw);
  const sel = el('select'); sel.id = 'paid-search-key'; sel.setAttribute('aria-label', 'Search with');
  const lab = el('label', 'set-t', 'Search with'); lab.htmlFor = sel.id;
  const pick = setRow(lab, null, sel); pick.classList.add('paid-search-with');
  // The standing line and what a save said, one over the other.
  const say = el('div', 'paid-search-say'), idle = el('p'), told = el('p'); told.setAttribute('role', 'status'); told.dataset.part = 'paid-search-status';
  say.append(idle, told);
  desc.append(capped, uncapped);
  // A connected key that cannot be used, on one line, and why, opened and closed in place (the
  // card's last part, so opening it moves nothing above).
  const no = el('div', 'paid-search-no'), noLine = el('span'), why = setLink('Why?'), reasons = el('div', 'paid-search-why');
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
    const bills = 'Used only when no connected plan can search. It bills your key';
    const words = cap => d.plan ? 'Included with your ' + d.plan + '. Your keys are billed only when no connected plan can search.'
      : usable.length || d.on ? bills + (cap ? ' and counts toward your spending cap.' : '. No spending cap is set; each run’s own spending limit still applies.')
      : 'Connect a plan that can search, or ' + (/^[AEIO]/.test(d.supported[0]) ? 'an ' : 'a ') + d.supported.map(n => n.replace(/ API$/, '')).join(', ').replace(/, ([^,]*)$/, ' or $1') + ' key.';
    const cap = paidSearchCapped(d);
    capped.textContent = words(true); uncapped.textContent = words(false);
    capped.toggleAttribute('data-off', !cap); uncapped.toggleAttribute('data-off', cap);
    capped.setAttribute('aria-hidden', String(!cap)); uncapped.setAttribute('aria-hidden', String(cap));
    const names = d.unusable.map(k => k.name);
    no.hidden = !names.length || (!d.on && (!!d.plan || !!usable.length));
    noLine.textContent = names.join(', ').replace(/, ([^,]*)$/, ' and $1') + ' can’t be used for this.';
    reasons.textContent = '';
    for (const k of d.unusable) {
      const p = el('p', null, k.name + ': ' + k.why + '. '); const a = el('a', null, k.named || 'Its page'); a.href = k.source; a.target = '_blank'; a.rel = 'noopener noreferrer';
      p.append(a, ', read ' + k.read + '.'); reasons.append(p);
    }
    pick.hidden = !d.on || !d.keys.length; say.hidden = !d.on;
    sel.textContent = '';
    const auto = d.keys.find(k => k.id === d.automatic);
    const add = (v, words, can) => { const o = el('option', null, words); o.value = v; o.disabled = !can; sel.append(o); };
    if (d.keys.length > 1 || d.chosen === '') add('', d.keys.length > 1 || !auto ? 'Automatic (lowest known price first)' : paidSearchChoice(auto), true);
    if (d.keys.length > 1 || d.chosen) for (const k of d.keys) add(k.id, paidSearchChoice(k), k.available || k.id === d.chosen);
    if (d.chosen && !d.keys.some(k => k.id === d.chosen)) add(d.chosen, d.chosen + ' (not connected)', true);
    sel.value = d.chosen;
    idle.textContent = d.keys.length ? (using ? 'Now: ' + using.name + ', ' + using.words + ', as of ' + d.as_of + '.' : 'No search is sent: ' + (d.chosen ? 'that key can’t search now.' : 'no connected key can search now.'))
      : 'No key that can search is connected, so nothing is billed.';
  };
  const save = async body => {
    tell('Saving…', true); sel.disabled = true;
    const r = await post('/api/paid-search', body).catch(e => ({ok: false, error: String(e.message || e)}));
    sel.disabled = false;
    if (!r.ok) { paint(); tell('Not saved: ' + (r.error || 'try again.')); return false; }
    d = r.paid_search; paint();
    const using = d.keys.find(k => k.id === d.using);
    tell(!d.on ? '' : 'Saved: ' + (using ? 'searches bill your ' + using.name + ' key when no plan can search.' : 'on, but no connected key can search now.'));
    if (typeof announce === 'function') announce('Paid web search is ' + (d.on ? 'on' : 'off') + '.');
    dispatchEvent(new Event('haskap-search-changed'));
    return true;
  };
  sw.onclick = e => { e.stopPropagation(); if (d.on) save({on: false}); else paidSearchConfirm(d, () => save({on: true, confirm: true})); };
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
