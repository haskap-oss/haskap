// harness/ui/page/request_limit.js
// Purpose: How many model requests one run of an entry may make: Recommended, a number, or No
//   limit (harness.runtime.request_limit). One row for every entry in Settings, Models, and one
//   for a single entry in its Setup's Usage and billing (which may also follow the one for every entry). No
//   limit is confirmed first, saying what still stops a run and that scheduled and Full auto runs
//   have nobody watching.
// Used by: index.html drawModelsSettings, page/entry_setup.js (drawEntrySetup); reads and
//   saves with GET and POST /api/request-limit. Works at 390px wide.

const REQUEST_LIMIT_CSS = `
.req-limit{flex-wrap:nowrap;min-width:0}
.req-limit select{width:auto;max-width:100%;min-height:34px;font-size:13px}
.req-limit input[type=number]{width:84px}
.req-limit [hidden]{display:none}
.req-limit-note{margin:4px 0 0;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
/* Why a value was not saved (and Saving…) is said beside the control: in the room its row already
   leaves, so nothing moves, and nothing is kept for it while it says nothing. That it was saved is
   said in the Saved line (setSaved). */
.req-limit-ctl{display:flex;align-items:center;gap:8px;min-width:0;max-width:100%}
.req-limit-ctl .set-status{flex:0 1 auto;min-width:0}
#request-limit{align-items:center}
@media(min-width:621px){#request-limit .set-grow{flex:0 1 250px}
  #request-limit .req-limit-ctl{flex:1 1 0;flex-direction:row-reverse}
  #request-limit .req-limit-ctl .set-status{max-width:72px;text-align:end}}
@media(max-width:620px){#request-limit .set-unit{display:none}
  .req-limit-ctl{flex-wrap:wrap}
  .cat-facts dd[data-part=catalog-request-limit]{grid-column:1/-1}}
.req-limit-pop p{margin:0 0 10px}
`;
(() => { const s = document.createElement('style'); s.id = 'request-limit-css'; s.textContent = REQUEST_LIMIT_CSS; document.head.append(s); })();

// A choice in words: "Recommended", "No limit", "120 requests".
function requestLimitWords(v){ return v === 'none' ? T('No limit') : v === 'recommended' ? T('Recommended') : T('{n} requests', {n: Number(v).toLocaleString(viewerLocale())}); }

// Asks before No limit is saved (for `name`, or every entry when it is ''); go() saves it, no()
// puts the choice back.
function requestLimitConfirm(name, go, no){
  const s = setPop(T('Run with no request limit?'), {part: 'request-limit-confirm', cls: 'req-limit-pop'});
  let done = false;
  const close = s.wrap.querySelector('[data-part=pop-close]');
  const cancelled = () => { if (!done) { done = true; no(); } };
  s.body.append(
    el('p', null, name ? T('A run of {name} may then ask its model as often as it likes. Its time limit still applies, and so does your spending limit on keys, but a plan has no price: a run that loops can use up your plan for the day or the week.', {name})
      : T('Any run may then ask its model as often as it likes. Its time limit still applies, and so does your spending limit on keys, but a plan has no price: a run that loops can use up your plan for the day or the week.')),
    el('p', null, T('Scheduled runs and Full auto runs go on with nobody watching, so they are the ones a limit protects most.')));
  const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.dataset.part = 'request-limit-cancel';
  cancel.onclick = () => { cancelled(); s.close(); };
  const yes = el('button', 'primary', T('Use no limit')); yes.type = 'button'; yes.dataset.part = 'request-limit-yes';
  yes.onclick = () => { done = true; s.close(); go(); };
  if (close) { const was = close.onclick; close.onclick = e => { cancelled(); if (was) was(e); }; }
  // Closed any other way (Escape, the backdrop): the choice goes back too.
  const gone = new MutationObserver(() => { if (!s.wrap.isConnected) { gone.disconnect(); cancelled(); } });
  gone.observe(document.body, {childList: true, subtree: true});
  s.foot.append(cancel, yes);
  cancel.focus();
}

// The control: a menu (Recommended, A number, No limit, and for an entry Default, the one in Settings), its
// number, and a status line. o: {id, label, entry, name, value (null follows), all, recommended,
// min, max, saved(answer), line (a setSays line told the choice shown: follow, recommended,
// number or none)}.
function requestLimitField(o){
  const box = el('div', 'set-field req-limit'); box.dataset.part = 'request-limit'; if (o.entry) box.dataset.entry = o.entry;
  const sel = el('select'); sel.id = o.id; sel.setAttribute('aria-label', o.label);
  const add = (v, words) => { const x = el('option', null, words); x.value = v; sel.append(x); };
  if (o.entry) add('follow', T('Default ({value})', {value: typeof o.all === 'number' ? o.all.toLocaleString(viewerLocale()) : requestLimitWords(o.all)}));
  add('recommended', o.recommended ? T('Recommended ({n})', {n: o.recommended}) : T('Recommended'));
  add('number', T('A number'));
  add('none', T('No limit'));
  const num = el('input'); num.type = 'number'; num.min = String(o.min); num.max = String(o.max); num.step = '1'; num.inputMode = 'numeric';
  num.id = o.id + '-number'; num.setAttribute('aria-label', T('{label}: the number', {label: o.label}));
  const unit = el('span', 'set-unit', T('requests'));
  const status = setStatus(o.id + '-status');
  let now = o.value;
  const kind = v => v == null ? 'follow' : typeof v === 'number' ? 'number' : v;
  const show = () => { sel.value = kind(now); num.value = typeof now === 'number' ? now : ''; num.hidden = unit.hidden = sel.value !== 'number'; if (o.line) o.line.say(sel.value); };
  const save = async (value, confirm) => {
    uiSay(status, T('Saving…'));
    const r = await post('/api/request-limit', {entry: o.entry || '', value, confirm: !!confirm}).catch(e => ({ok: false, error: String(e.message || e)}));
    if (!r.ok) { status.textContent = r.error ? T('Not saved: {error}', {error: r.error}) : T('Not saved: try again.'); show(); return; }
    now = value; show();
    setSaved(status, T('Saved: {name}.', {name: o.label}));
    if (o.saved) o.saved(value);
  };
  sel.onchange = () => {
    status.textContent = '';
    if (sel.value === 'number') { num.hidden = unit.hidden = false; if (o.line) o.line.say('number'); num.focus(); return; }
    if (sel.value === 'none') { requestLimitConfirm(o.name || '', () => save('none', true), show); return; }
    save(sel.value === 'follow' ? null : sel.value);
  };
  num.onchange = () => {
    const n = Number(num.value);
    if (!num.value || !Number.isInteger(n) || n < o.min || n > o.max) { status.textContent = T('{min} to {max}.', {min: o.min, max: Number(o.max).toLocaleString(viewerLocale())}); return; }
    save(n);
  };
  show();
  const out = el('div', 'req-limit-ctl'); box.append(sel, num, ...(o.entry ? [] : [unit])); out.append(box, status);
  return out;
}

// Settings, Models (Usage and spending): the row for every entry.
async function requestLimitRow(){
  const data = await api('/api/request-limit').catch(e => ({error: String(e)}));
  const title = T('Model requests per run');
  if (data.error) { const row = setRow(title, null, el('p', 'problem', T('Could not load this setting: {error}', {error: data.error}))); row.id = 'request-limit'; return row; }
  const s = data.settings;
  // (A project's own choice in the Catalog wins over this one; a run's time and spending limits
  // hold whatever is chosen: harness/runtime/request_limit.py.)
  const line = setSays({recommended: T('Runs stop at each project’s own recommended number of model requests; a project that recommends none has no limit.'),
    number: T('Runs stop after this many model requests, unless a project has its own limit set in the Catalog.'),
    none: T('Runs may ask their model as often as they need. Time and spending limits still apply.')}, '');
  const row = setRow(title, line, requestLimitField({id: 'request-limit-all', label: title, value: s.all, min: s.min, max: s.max, line}));
  if (s.notice) row.append(el('p', 'problem', s.notice));
  row.id = 'request-limit';
  return row;
}

// Returns: entry e's "Requests per run" as one row of its Setup's Usage and billing
// (page/entry_setup.js): its name, what it limits, and its field.
function requestLimitSetupRow(e){
  const r = el('div', 'es-acc'); const top = el('div', 'es-row'), g = el('div', 'es-grow');
  const line = requestLimitSays(e);
  const says = el('div', 'dim'); says.append(line);
  g.append(el('b', null, T('Requests per run')), says);
  const dd = el('div', 'es-grow'); requestLimitInto(dd, e, line);
  top.append(g); r.append(top, dd); return r;
}
// Returns: the line that says what entry e's chosen request limit does (requestLimitField says
//   it again when another is chosen).
function requestLimitSays(e){
  const r = e.request_limit, n = e.name;
  const all = typeof r.all === 'number' ? r.all.toLocaleString(viewerLocale()) : requestLimitWords(r.all);
  return setSays({follow: T('A run of {name} follows Model requests per run in Settings, Models (now {value}).', {name: n, value: all}),
    recommended: /^\d+$/.test(r.recommended) ? T('A run of {name} stops after {n} model requests, its recommended number.', {name: n, n: r.recommended})
      : T('A run of {name} follows its recommended limit.', {name: n}),
    number: T('A run of {name} stops after this many model requests.', {name: n}),
    none: T('A run of {name} may ask its model as often as it needs. Time and spending limits still apply.', {name: n})}, '');
}
// Puts entry e's request limit field (and what Recommended is, when more than a number) in dd;
// ``line`` (requestLimitSays) is told the choice shown.
function requestLimitInto(dd, e, line){
  const r = e.request_limit;
  dd.dataset.part = 'catalog-request-limit';
  const short = /^\d+$/.test(r.recommended);
  dd.append(requestLimitField({id: 'request-limit-' + e.id, label: T('Model requests per run of {name}', {name: e.name}), entry: e.id, name: e.name,
    value: r.own, all: r.all, recommended: short ? r.recommended : '', min: r.min, max: r.max, saved: v => { r.own = v; }, line}));
  // (What Recommended is, when it is more than a number: a pack's host's, each agent's turn.)
  if (!short) dd.append(el('p', 'req-limit-note', T('Recommended: {value}.', {value: r.recommended})));
}
