// harness/ui/page/composer_models.js
// Purpose: The composer's model picker pop-up: one searchable list of every model every
//   connection's own client lists, grouped by plan. A search field at the top (focus in it on
//   open; typing filters every model by its name, its plan or its provider), "Recent" (the last
//   three models chosen before the one in use), then one section per connected plan or key under the plan's own name ("Claude
//   Max 20x", "ChatGPT Pro", "OpenRouter"), each able to fold (the one holding the model in use
//   opens; a plan nobody has named, a small "Which ChatGPT plan?" link to its card's choice).
//   Each model once: its name, one dim line of the client's own description, a small
//   "Default" tag on the client's default, a tick on the one in use; a model Haskap cannot use is
//   dimmed with a short tag, its full reason in its title and in Help. Under the list, Effort as
//   one segmented control with the client's own levels, only for a model that takes one.
//   Arrows move, Enter picks, Escape closes (the composer's menu), typing goes into search.
//   Choosing a model sets this conversation's model and Haskap's model for new ones; a list that
//   cannot be read now is the last one the client gave, "as of" its time.
// Used by: page/composer_voice.js (the page's own composer: the model option's label and menu);
//   page/myagents.js (View agent's Change: the same pop-up for Haskap, or for an agent of the
//   person's); reads GET /api/composer/models and writes POST /api/composer/model
//   (harness.ui.model_picker).
//
// API (window.HaskapModelPicker):
//   label(cid) -> string          the model in use and its effort, never the plan ("Opus 5.5 · high";
//                                 "Opus 5.5 · default" for the client's own effort; no effort part
//                                 for a model without effort levels), as
//                                 the list names it (else the name Haskap kept; never its id), or
//                                 '' until the last lists were read (load(cid) reads them, cheaply)
//   title(cid) -> string          the chip's tooltip: the plan's full name and the model's id
//                                 ("Claude Max 20x · claude-opus-5-5")
//   modelId(cid) -> string        the model's id ("claude-opus-5-5")
//   load(cid) -> Promise          reads the last lists (no client asked) for the label
//   fill(holder, {cid, close, extra, onChange, profile, save, effort})   draws the pop-up into
//                                 holder; extra, when given, is an element shown under it (only
//                                 what the person can act on: a setup link, Try again; never what
//                                 the model is billed to). profile (an agent's id, never Haskap's)
//                                 reads the lists judged for that agent; save(row) then saves the
//                                 choice instead (a Promise of {ok, error}); effort: false leaves
//                                 Effort out (an agent that keeps none)
//   effort(cid) -> string         the effort chosen for cid ('' for the client's default; on the
//                                 home, sent with the first message)

(function () {
  const STYLE = `
.cmp-model-menu.cmp-models{width:min(460px,100%);min-width:0;max-width:none;padding:0;gap:0;display:flex;flex-direction:column;
  max-height:min(70vh,560px);overflow:hidden}
.cmp-mm-top{flex:none;padding:8px 8px 6px;border-bottom:1px solid var(--line-soft);position:relative}
.cmp-mm-top svg{position:absolute;z-index:1;left:19px;top:50%;width:15px;height:15px;margin-top:-7px;fill:none;stroke:var(--dim);stroke-width:2;stroke-linecap:round;pointer-events:none}
.cmp-models .cmp-mm-search{width:100%;box-sizing:border-box;min-height:34px;margin:0;padding:6px 10px 6px 32px;border:1px solid var(--line);border-radius:min(9px,var(--r-cap));
  background:var(--panel);color:var(--ink);font:inherit;font-size:13.5px}
.cmp-models .cmp-mm-search:focus,.cmp-models .cmp-mm-search:focus-visible{outline:none!important;border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
.cmp-mm-search::-webkit-search-cancel-button{cursor:pointer}
.cmp-mm-scroll{flex:1 1 auto;min-height:0;overflow:auto;overscroll-behavior:contain;padding:0 6px 6px;scroll-padding:34px 0 6px}
.cmp-mm-sec{display:grid;gap:1px}
.cmp-mm-sec-head{position:sticky;top:0;z-index:1;display:flex;align-items:center;gap:6px;width:100%;min-height:30px;margin:0;padding:8px 6px 4px;border:0;border-radius:0;
  background:var(--raised);color:var(--dim);font:inherit;font-size:12px;font-weight:600;text-align:left;cursor:pointer;justify-content:flex-start;transition:none}
.cmp-models .cmp-mm-sec-head:hover:not(:disabled){color:var(--ink);background:var(--raised)}
.cmp-mm-sec-head:focus-visible{outline:2px solid var(--link);outline-offset:-2px;border-radius:min(6px,var(--r-cap))}
.cmp-mm-sec-head[data-static=true]{cursor:default;padding-left:24px}
.cmp-mm-chev{width:12px;height:12px;flex:none;fill:none;stroke:currentColor;stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;transition:transform .12s}
.cmp-mm-sec-head[aria-expanded=false] .cmp-mm-chev{transform:rotate(-90deg)}
.cmp-mm-sec-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
.cmp-mm-count{margin-left:auto;font-weight:500;font-variant-numeric:tabular-nums;flex:none}
.cmp-mm-note{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;padding:0 8px 4px 24px;font-size:12px;color:var(--dim)}
.cmp-mm-note button{min-height:0;padding:0;border:0;background:none;color:var(--link);font:inherit;font-size:12px;cursor:pointer;text-decoration:underline}
.cmp-mm-note a{color:var(--link);font-size:12px}
.cmp-mm-opt{display:grid;grid-template-columns:minmax(0,1fr) 16px;align-items:center;gap:8px;width:100%;margin:0;padding:6px 8px 6px 24px;border:0;border-radius:min(8px,var(--r-cap));
  background:transparent;color:var(--ink);text-align:left;font:inherit;font-size:13.5px;font-weight:400;justify-content:stretch;cursor:pointer;min-height:0;transition:none}
.cmp-models .cmp-mm-opt:hover:not(:disabled){background:transparent}
.cmp-models .cmp-mm-opt[data-active=true]:not(:disabled){background:color-mix(in srgb,var(--accent-soft) 70%,transparent)}
.cmp-mm-opt:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.cmp-models .cmp-mm-opt[aria-disabled=true]:not(:disabled){cursor:default;background:transparent}
.cmp-mm-opt[aria-disabled=true] .cmp-mm-name{color:var(--dim)}.cmp-mm-opt[aria-disabled=true] .cmp-mm-desc{opacity:.75}
.cmp-mm-words{min-width:0;display:grid;gap:1px}
.cmp-mm-l1{display:flex;align-items:center;gap:6px;min-width:0}
.cmp-mm-name{font-weight:500;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cmp-mm-desc{display:block;color:var(--dim);font-size:12px;line-height:1.35;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cmp-mm-tag{flex:none;padding:1px 6px;border-radius:min(999px,var(--r-cap));font-size:10.5px;font-weight:600;line-height:1.5;white-space:nowrap;
  background:var(--accent-soft);color:var(--ink)}
.cmp-mm-tag[data-off=true]{background:transparent;color:var(--dim);box-shadow:inset 0 0 0 1px var(--line)}
.cmp-mm-tick{width:16px;height:16px;fill:none;stroke:var(--accent);stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;visibility:hidden}
.cmp-mm-opt[aria-selected=true] .cmp-mm-tick{visibility:visible}
.cmp-mm-none{padding:10px 10px;font-size:13px;color:var(--dim)}
.cmp-models [data-part=composer-model-retry]{justify-self:start;margin:0 10px 8px}
.cmp-mm-foot{flex:none;display:grid;gap:6px;padding:8px 10px;border-top:1px solid var(--line-soft)}
.cmp-mm-foot:empty{display:none}
.cmp-mm-effort{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 10px}
.cmp-mm-effort-head{font-size:12px;color:var(--dim);font-weight:600}
.cmp-mm-seg{display:inline-flex;max-width:100%;overflow-x:auto;padding:2px;border-radius:min(9px,var(--r-cap));background:var(--panel);box-shadow:inset 0 0 0 1px var(--line-soft)}
.cmp-mm-seg button{flex:none;min-height:26px;margin:0;padding:0 9px;border:0;border-radius:min(7px,var(--r-cap));background:transparent;color:var(--dim);
  font:inherit;font-size:12px;font-weight:500;cursor:pointer;white-space:nowrap;transition:none}
.cmp-models .cmp-mm-seg button:not([aria-pressed=true]):hover:not(:disabled){color:var(--ink);background:transparent}
.cmp-models .cmp-mm-seg button[aria-pressed=true]:not(:disabled),.cmp-models .cmp-mm-seg button[aria-pressed=true]:hover:not(:disabled){background:color-mix(in srgb,var(--accent) 18%,var(--raised));color:var(--ink);font-weight:600;box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--accent) 70%,transparent)}
.cmp-mm-seg button:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.cmp-mm-help{font-size:12px;color:var(--dim)}
.cmp-mm-help summary{cursor:pointer;width:max-content;max-width:100%}
.cmp-mm-help ul{margin:6px 0 0;padding-left:16px;display:grid;gap:4px;max-height:120px;overflow:auto;overflow-wrap:anywhere}
.cmp-mm-help b{color:var(--ink);font-weight:600}
.cmp-mm-extra{font-size:12px;color:var(--dim);overflow-wrap:anywhere}.cmp-mm-extra:empty{display:none}
.cmp-mm-extra a{display:inline-block}
.cmp-mm-said{margin:0;font-size:12px;color:var(--st-failed)}.cmp-mm-said:empty{display:none}
@media (max-width:620px){.cmp-models .cmp-mm-search{font-size:16px}}
@media (max-width:420px){.cmp-mm-seg button{padding:0 7px}.cmp-mm-effort-head{width:100%}}
`;
  const SVG = 'http://www.w3.org/2000/svg';
  const make = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const icon = (cls, d) => { const s = document.createElementNS(SVG, 'svg'); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('class', cls);
    s.setAttribute('aria-hidden', 'true'); for (const x of [].concat(d)) { const p = document.createElementNS(SVG, 'path'); p.setAttribute('d', x); s.append(p); } return s; };
  const tick = () => icon('cmp-mm-tick', 'M5 12.5l4.5 4.5L19 7');
  const chev = () => icon('cmp-mm-chev', 'M6 9l6 6 6-6');
  // A token count as the picker says it: 262144 is 256K, 128000 is 128K, 1048576 and 1000000 are 1M.
  const toks = x => x % 1048576 === 0 ? (x / 1048576) + 'M' : x >= 1e6 ? (+(x / 1e6).toFixed(1)) + 'M'
    : x % 1000 === 0 ? (x / 1000) + 'K' : x % 1024 === 0 ? (x / 1024) + 'K' : Math.round(x / 1000) + 'K';
  // A model's window and output limit with where each came from (the listing's context_words,
  // output_words: "as Kimi reported", "Haskap’s notes, until Kimi reports it", "models.dev").
  const limitsOf = r => [[r.context, 'context', r.context_words], [r.max_output, 'output', r.output_words]]
    .filter(x => x[0]).map(([x, what, from]) => toks(x) + ' ' + what + (from ? ' (' + from.replace("'", '’') + ')' : '')).join(' · ');
  const glass = () => icon('', ['M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14z', 'M20 20l-4-4']);
  const call = (p, o) => (typeof api === 'function' ? api(p, o)
    : fetch(p, Object.assign({credentials: 'same-origin'}, o || {})).then(r => r.json()));
  const send = (p, b) => call(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});
  function addStyle() {
    if (document.getElementById('composer-models-css')) return;
    const s = document.createElement('style'); s.id = 'composer-models-css'; s.textContent = STYLE; document.head.append(s);
  }

  // What was read last, by conversation ('' is the home): {current, plans, recent, several}.
  const seen = new Map();
  // The effort chosen on the home before a conversation exists (sent with its first message).
  let homeEffort = '';
  // A key of seen for an agent's own lists (fill's profile): never a conversation's.
  const AGENT = 'agent:';
  const q = (cid, extra) => '/api/composer/models?' + new URLSearchParams(Object.assign(
    cid.startsWith(AGENT) ? {profile: cid.slice(AGENT.length)} : cid ? {conversation: cid} : {}, extra || {}));
  // The sections the person folded or opened ({route: true when folded}), kept in this browser.
  const FOLD_KEY = 'haskap.modelPicker.folded';
  const folds = (() => { try { return JSON.parse(localStorage.getItem(FOLD_KEY) || '{}') || {}; } catch (e) { return {}; } })();
  const keepFolds = () => { try { localStorage.setItem(FOLD_KEY, JSON.stringify(folds)); } catch (e) { /* kept for this page only */ } };

  // The row in use and its section: the conversation's model on its connection.
  function rowOf(v) {
    const cur = (v && v.current) || {};
    const sec = ((v && v.plans) || []).find(p => p.route === cur.route);
    const row = sec ? ((sec.listing || {}).models || []).find(r => r.model === cur.model) : null;
    return row ? {row, sec} : (sec ? {row: null, sec} : null);
  }
  const effortOf = cid => (cid ? (((seen.get(cid) || {}).current) || {}).effort || '' : homeEffort);

  function label(cid) {
    const v = seen.get(cid || '');
    // Not read yet: read once (a read that failed is not asked again from here, so a label
    // drawn again after it never starts another read; opening the picker reads anew).
    if (!v) { if (!failed.has(cid || '')) load(cid); return ''; }
    const at = rowOf(v), e = effortOf(cid), cur = v.current || {};
    // Its row's name in the client's list ("Opus 5.5"); not in the list, the name the server
    // kept for it (harness.ui.model_picker._name); never its id, which is only in the tooltip.
    const base = (at && at.row && at.row.name) || String(cur.name || '');
    if (!base) return '';
    // The model and its effort only ("Opus 5.5 · high"; "· default" when the client's own
    // effort is used); never the plan, which the picker and the tooltip name.
    const levels = (at && at.row && at.row.efforts) || [];
    return [base, e || (levels.length ? 'default' : '')].filter(Boolean).join(' · ');
  }
  // The model's own id ("claude-opus-5-5"); '' until read.
  function modelId(cid) {
    const v = seen.get(cid || '');
    return v && v.current && v.current.model ? String(v.current.model).split('/').pop() : '';
  }
  // The chip's tooltip: the plan's full name and the model's id.
  function title(cid) {
    const v = seen.get(cid || ''), at = v ? rowOf(v) : null;
    const plan = (at && at.sec && at.sec.name) || ((v && v.current) || {}).plan || '';
    return [plan, modelId(cid)].filter(Boolean).join(' · ');
  }
  const loading = new Map();
  // Conversations whose last read failed ('' is the home).
  const failed = new Set();
  function load(cid) {
    cid = cid || '';
    if (!loading.has(cid)) {
      loading.set(cid, call(q(cid, {cached: '1'})).then(v => { if (v && !v.error && v.plans) { seen.set(cid, v); failed.delete(cid); } else failed.add(cid); })
        .catch(() => { failed.add(cid); }).finally(() => {
          loading.delete(cid);
          // Drawn again only with what was read (a failed read leaves the label as it was).
          const b = document.getElementById('box');
          if (seen.has(cid) && b && b.haskapComposer) b.haskapComposer.refresh(); }));
    }
    return loading.get(cid);
  }

  // "as of" a time, in this browser's own time.
  const asOf = at => { try { return new Date(at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}); } catch (e) { return ''; } };
  // Whether every word of the search is in a row's words (its names, its line, its plan and provider).
  const words = (r, sec) => [r.name, r.client_name, r.id, r.model, r.description, sec.name, sec.short, sec.provider, sec.route,
    (sec.listing || {}).client].join(' ').toLowerCase();
  const matches = (r, sec, want) => want.every(w => words(r, sec).includes(w));
  // Sections longer than this start folded, unless they hold the model in use.
  const LONG = 12;
  // At most this many rows are drawn in one section (the search finds the rest).
  const MAX_ROWS = 300;

  function fill(holder, o) {
    addStyle(); o = o || {};
    const cid = o.profile ? AGENT + o.profile : o.cid || '';
    holder.classList.add('cmp-models'); holder.setAttribute('aria-label', 'Select a model');
    let busy = false, failedRead = false, live = false, view = null, query = '', active = null;
    // The sections folded (true) or opened (false) while this pop-up is open.
    const here = {};
    const said = make('p', 'cmp-mm-said'); said.setAttribute('role', 'status');
    // The parts that stay while the list is drawn again: the search field and the scrolling list.
    const top = make('div', 'cmp-mm-top');
    const search = make('input', 'cmp-mm-search'); search.type = 'search'; search.placeholder = 'Search models';
    search.dataset.part = 'composer-model-search'; search.setAttribute('aria-label', 'Search models');
    search.setAttribute('role', 'combobox'); search.setAttribute('aria-expanded', 'true'); search.setAttribute('aria-autocomplete', 'list');
    search.autocomplete = 'off'; search.spellcheck = false;
    const listId = 'cmp-mm-list-' + Math.random().toString(36).slice(2, 8);
    search.setAttribute('aria-controls', listId);
    top.append(glass(), search);
    const scroll = make('div', 'cmp-mm-scroll'); scroll.id = listId; scroll.setAttribute('role', 'listbox'); scroll.setAttribute('aria-label', 'Models');
    const foot = make('div', 'cmp-mm-foot');
    // While searching, the pop-up keeps the height it had (it opens upward: a shorter list would
    // move the search field under the typing).
    let tall = 0;
    search.oninput = () => {
      if (search.value.trim() && !tall) tall = holder.offsetHeight;
      query = search.value; drawList();
      if (query.trim() && tall) holder.style.height = tall + 'px'; else { holder.style.height = ''; tall = 0; }
    };

    async function read(refresh, route) {
      const v = await call(q(cid, Object.assign(refresh ? {refresh: '1'} : {}, route ? {route} : {}))).catch(() => null);
      if (!holder.isConnected) return;
      // The lists could not be read (the server unreachable or not answering this request): the
      // last ones read here, "as of" their time, or a plain line with Try again; never the raw error.
      if (!v || v.error || !Array.isArray(v.plans)) { failedRead = true; draw(seen.get(cid) || null); return; }
      failedRead = false; live = true;
      seen.set(cid, Object.assign({}, v));
      draw(v);
      const bx = document.getElementById('box'); if (bx && bx.haskapComposer) bx.haskapComposer.refresh();
    }
    async function choose(v, row, effort, then) {
      if (busy) return; busy = true; said.textContent = '';
      const r = await (o.save ? Promise.resolve().then(() => o.save(row, effort || ''))
        .then(x => x && x.ok ? {ok: true, current: {route: row.route, model: row.model, effort: '', name: row.name}}
          : {error: (x && x.error) || '', kind: 'picker'})
        : send('/api/composer/model', {route: row.route, model: row.model, effort: effort || '', conversation: cid}))
        .catch(() => ({error: 'Could not reach Haskap.'}));
      busy = false;
      if (!holder.isConnected) return;
      // Only the picker's own reasons (plain words) are shown; anything else is said plainly.
      if (!r || !r.ok) { said.textContent = r && r.error && (r.kind === 'picker' || r.kind === 'busy') ? r.error
        : 'Couldn’t change the model right now. Try again.'; draw(v); return; }
      if (!cid) homeEffort = effort || '';
      const sec = (v.plans || []).find(p => p.route === row.route) || {};
      v.current = Object.assign({}, r.current, {plan: sec.name || '', plan_short: sec.short || ''}, cid ? {} : {effort: effort || ''});
      // The model chosen is the newest of Recent (shown there once another one is in use).
      v.recent = [{route: row.route, model: row.model}].concat((v.recent || []).filter(x => !(x.route === row.route && x.model === row.model))).slice(0, 4);
      seen.set(cid, v);
      if (typeof o.onChange === 'function') o.onChange(v.current);
      const b = document.getElementById('box'); if (b && b.haskapComposer) b.haskapComposer.refresh();
      draw(v);
      if (typeof then === 'function') then();
    }

    // The row the arrows are on (the search keeps the focus; aria-activedescendant names it).
    function setActive(b, scrollTo) {
      if (active && active !== b) active.removeAttribute('data-active');
      active = b || null;
      if (!active) { search.removeAttribute('aria-activedescendant'); return; }
      active.dataset.active = 'true'; search.setAttribute('aria-activedescendant', active.id);
      if (scrollTo) active.scrollIntoView({block: 'nearest'});
    }
    const choosable = () => [...scroll.querySelectorAll('.cmp-mm-opt:not([aria-disabled=true])')];
    function pick(b) {
      const v = view; if (!b || !v || b.getAttribute('aria-disabled') === 'true') return;
      const sec = (v.plans || []).find(p => p.route === b.dataset.route);
      const r = sec && ((sec.listing || {}).models || []).find(x => x.model === b.dataset.model);
      if (!r) return;
      const at = rowOf(v);
      if (at && at.row === r) { if (typeof o.close === 'function') o.close(); return; }
      const e = effortOf(cid);
      choose(v, r, (r.efforts || []).includes(e) ? e : '', () => { if (typeof o.close === 'function' && !said.textContent) o.close(); });
    }

    // One model's row: its name, the Default or blocked tag, its one line, the tick.
    let n = 0;
    function rowEl(r, sec, line, cur, recent) {
      const b = make('button', 'cmp-mm-opt'); b.type = 'button'; b.tabIndex = -1; b.setAttribute('role', 'option');
      b.id = listId + '-' + (n++);
      b.dataset.part = 'composer-model-row'; b.dataset.model = r.model; b.dataset.id = r.id; b.dataset.route = sec.route;
      b.setAttribute('aria-selected', String(!!cur && cur === r));
      const w = make('span', 'cmp-mm-words'), l1 = make('span', 'cmp-mm-l1');
      l1.append(make('span', 'cmp-mm-name', r.name));
      if (r.default && !recent) { const t = make('span', 'cmp-mm-tag', 'Default'); t.dataset.part = 'composer-model-default'; l1.append(t); }
      if (!r.available) {
        b.setAttribute('aria-disabled', 'true'); b.dataset.unavailable = 'true';
        const t = make('span', 'cmp-mm-tag', r.tag || 'Unavailable'); t.dataset.off = 'true'; t.dataset.part = 'composer-model-tag'; l1.append(t);
        if (r.reason) b.title = r.reason;
      }
      w.append(l1);
      if (line) w.append(make('span', 'cmp-mm-desc', line));
      // Its details: the window and output limit Haskap uses, and where each came from (its title,
      // unless that holds why it cannot be chosen).
      const lim = limitsOf(r);
      if (lim) { b.dataset.limits = lim; if (!b.title) b.title = lim; }
      b.append(w, tick());
      b.onclick = () => pick(b);
      b.onmousemove = () => { if (b.getAttribute('aria-disabled') !== 'true' && active !== b) setActive(b, false); };
      return b;
    }

    function drawList() {
      const v = view; scroll.textContent = ''; n = 0; active = null; search.removeAttribute('aria-activedescendant');
      if (!v) return;
      const at = rowOf(v), cur = at && at.row, plans = v.plans || [];
      const want = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let shown = 0, curEl = null;
      // Recent: the last models chosen, each with its plan's name (not while searching).
      const recent = want.length ? [] : (v.recent || []).map(x => {
        const sec = plans.find(p => p.route === x.route);
        const r = sec && ((sec.listing || {}).models || []).find(m => m.model === x.model);
        return r && r !== cur ? {r, sec} : null; }).filter(Boolean).slice(0, 3);
      if (recent.length) {
        const s = make('div', 'cmp-mm-sec'); s.dataset.part = 'composer-model-recent'; s.setAttribute('role', 'group');
        const h = make('div', 'cmp-mm-sec-head'); h.dataset.static = 'true'; h.id = listId + '-recent';
        h.append(make('span', 'cmp-mm-sec-name', 'Recent')); s.setAttribute('aria-labelledby', h.id);
        s.append(h);
        for (const {r, sec} of recent) s.append(rowEl(r, sec, v.several ? sec.name : r.description, cur, true));
        scroll.append(s); shown += recent.length;
      }
      for (const sec of plans) {
        const L = sec.listing || {}, rows = (L.models || []).filter(r => !want.length || matches(r, sec, want));
        if (want.length && !rows.length) continue;
        // A key whose provider has listed nothing yet is left out (its card's Refresh model list
        // reads it); a plan's client can be asked again from here.
        if (!(L.models || []).length && sec.kind !== 'plan' && !(at && at.sec === sec)) continue;
        const s = make('div', 'cmp-mm-sec'); s.dataset.part = 'composer-model-section'; s.dataset.route = sec.route; s.setAttribute('role', 'group');
        const h = make('button', 'cmp-mm-sec-head'); h.type = 'button'; h.dataset.part = 'composer-model-section-head'; h.id = listId + '-h-' + sec.route;
        s.setAttribute('aria-labelledby', h.id);
        const holdsCur = !!cur && at.sec === sec;
        // Folded: as folded or opened here; else the section holding the model in use opens;
        // else as the person left it last time, else when long. A search opens every match.
        const folded = want.length ? false : sec.route in here ? here[sec.route] : holdsCur ? false
          : (sec.route in folds ? !!folds[sec.route] : (L.models || []).length > LONG);
        h.setAttribute('aria-expanded', String(!folded));
        const nm = make('span', 'cmp-mm-sec-name', sec.name); nm.dataset.part = 'composer-model-plan';
        h.append(chev(), nm, make('span', 'cmp-mm-count', want.length ? rows.length + ' of ' + (L.models || []).length : String((L.models || []).length)));
        h.title = sec.name;
        h.onclick = () => { if (want.length) return; here[sec.route] = folds[sec.route] = h.getAttribute('aria-expanded') === 'true';
          keepFolds(); drawList(); focusHead(sec.route); };
        s.append(h);
        // A plan nobody has named (ChatGPT's sign-in names none): a small link to the card's plan
        // choice, folded or not (not while searching).
        if (sec.plan_choice && !want.length) {
          const pc = make('div', 'cmp-mm-note'); pc.dataset.part = 'composer-model-plan-choice';
          const a = make('a', null, sec.plan_choice.label); a.href = sec.plan_choice.href;
          a.onclick = () => { if (typeof o.close === 'function') o.close(); };
          pc.append(a); s.append(pc);
        }
        // Where the list came from, when it is not the client's answer now.
        const note = make('div', 'cmp-mm-note'); note.dataset.part = 'composer-model-source';
        const stale = (failedRead || (live && !L.fresh));
        if (L.catalogue) note.append('Haskap’s own list (' + (L.client || sec.name) + ' lists none)');
        if (stale && L.at) { note.dataset.stale = 'true'; note.append('As of ' + asOf(L.at) + ', couldn’t read it now'); if (L.error) note.title = L.error; }
        else if (live && !(L.models || []).length) note.append((L.client || sec.name) + ' hasn’t listed its models yet.');
        if (stale || (live && !(L.models || []).length)) {
          const t = make('button', null, 'Try again'); t.type = 'button'; t.dataset.part = 'composer-model-retry';
          t.onclick = () => { live = false; failedRead = false; read(true, sec.route); }; note.append(t);
        }
        if (note.childNodes.length && !folded) s.append(note);
        if (!folded) {
          for (const r of rows.slice(0, MAX_ROWS)) { const b = rowEl(r, sec, r.description, cur); if (holdsCur && r === cur) curEl = b; s.append(b); }
          if (rows.length > MAX_ROWS) s.append(make('div', 'cmp-mm-none', 'Search to see the other ' + (rows.length - MAX_ROWS) + '.'));
        }
        scroll.append(s); shown += rows.length;
      }
      if (!shown) {
        const e = make('div', 'cmp-mm-none', want.length ? 'No models match “' + query.trim() + '”.' : 'No models to show.');
        e.dataset.part = 'composer-model-empty'; scroll.append(e);
      }
      // The arrows start on the model in use (in its section), else the first one that can be chosen.
      const first = want.length ? choosable()[0] : (curEl || choosable()[0]);
      setActive(first || null, true);
    }
    function focusHead(route) { const h = document.getElementById(listId + '-h-' + route); if (h) h.focus(); }

    // Effort: one segmented control, only when the client takes one for the model in use.
    function drawFoot(v) {
      foot.textContent = '';
      const at = v ? rowOf(v) : null, cur = at && at.row;
      if (cur && cur.available && (cur.efforts || []).length && o.effort !== false) {
        const box = make('div', 'cmp-mm-effort'); box.dataset.part = 'composer-effort';
        const e = effortOf(cid), client = ((at.sec.listing || {}).client) || 'the client';
        box.append(make('span', 'cmp-mm-effort-head', 'Effort'));
        const seg = make('div', 'cmp-mm-seg'); seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'Effort');
        const opt = (x, text, tip) => {
          const b = make('button', null, text); b.type = 'button'; b.dataset.effort = x; b.setAttribute('aria-pressed', String(e === x));
          if (tip) b.title = tip;
          b.onclick = () => { if (e !== x) choose(v, cur, x); };
          seg.append(b);
        };
        opt('', 'Default', 'As ' + client + ' sets it' + (cur.default_effort ? ' (' + cur.default_effort + ')' : ''));
        for (const x of cur.efforts) opt(x, x, '');
        box.append(seg); foot.append(box);
      }
      // Help: why each model that cannot be chosen cannot be, in full.
      const off = [];
      for (const sec of (v && v.plans) || []) for (const r of (sec.listing || {}).models || []) if (!r.available && r.reason) off.push({r, sec});
      if (off.length) {
        const d = make('details', 'cmp-mm-help'); d.dataset.part = 'composer-model-help';
        d.append(make('summary', null, off.length === 1 ? 'Why one model can’t be chosen' : 'Why ' + off.length + ' models can’t be chosen'));
        const ul = make('ul');
        for (const {r, sec} of off) { const li = make('li'); li.append(make('b', null, r.name), ' (' + sec.name + '): ' + r.reason); ul.append(li); }
        d.append(ul); foot.append(d);
      }
      if (o.extra) { o.extra.classList.add('cmp-mm-extra'); foot.append(o.extra); }
      foot.append(said);
    }

    function draw(v) {
      view = v;
      const had = holder.contains(document.activeElement) ? document.activeElement : null;
      holder.textContent = '';
      const again = () => { const b = make('button', 'ghost small', 'Try again'); b.type = 'button'; b.dataset.part = 'composer-model-retry';
        b.onclick = () => { failedRead = false; draw(seen.get(cid) || null); read(true); }; return b; };
      // (Nothing read at all, and the read failed: no list to show "as of" its time.)
      if (!v || !Array.isArray(v.plans) || (failedRead && !v.plans.some(p => (p.listing || {}).at))) {
        holder.append(top);
        if (!failedRead) holder.append(make('div', 'cmp-mm-none', 'Reading the models…'), said);
        else { const m = make('div', 'cmp-mm-none', 'Couldn’t read the models right now.'); m.dataset.part = 'composer-model-failed'; holder.append(m, again(), said); }
      } else {
        holder.append(top, scroll, foot);
        drawList(); drawFoot(v);
      }
      // Focus in the search on open, and kept there (or where it was) when drawn again.
      if (o.focus !== false && (!had || had === search || !holder.contains(had))) search.focus({preventScroll: true});
      if (v && Array.isArray(v.plans)) holder.dataset.ready = 'true';
    }

    // Keys: arrows move, Enter picks, typing goes into the search (Escape is the menu's: it closes).
    holder.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        const all = choosable(); if (!all.length) return;
        e.preventDefault();
        const k = all.indexOf(active);
        setActive(all[k < 0 ? 0 : (k + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length], true);
        if (document.activeElement !== search) search.focus({preventScroll: true});
        return;
      }
      if (e.key === 'Enter' && (e.target === search || (e.target.classList && e.target.classList.contains('cmp-mm-opt')))) {
        e.preventDefault(); pick(e.target === search ? active : e.target); return;
      }
      if (e.target !== search && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey
          && !(e.key === ' ' && e.target.closest && e.target.closest('button, summary'))) {
        // The key lands in the search (focus moves before the key is typed).
        search.focus({preventScroll: true});
      }
    });

    draw(seen.get(cid) || null);
    read(false);
  }

  window.HaskapModelPicker = {label, title, modelId, load, fill, effort: cid => effortOf(cid || '')};
})();
