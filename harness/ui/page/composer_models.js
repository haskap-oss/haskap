// harness/ui/page/composer_models.js
// Purpose: The composer's model picker pop-up, like Claude Code's "Select a model" menu: the
//   heading, one row per model the connection's own client lists (its name and the client's own
//   one-line description, the one in use ticked, the client's recommended default first), the
//   connections Haskap can run on when there is more than one, and an Effort control at the bottom
//   only when the client takes one for that model (Claude Code's effort levels, Codex's reasoning
//   effort). Choosing a model sets this conversation's model and Haskap's model for new ones; the
//   list is never Haskap's own: when the client cannot be asked it is the last list it gave, "as
//   of" when it gave it.
// Used by: page/composer_voice.js (the page's own composer: the model option's label and menu);
//   reads GET /api/composer/models and writes POST /api/composer/model (harness.ui.model_picker).
//
// API (window.HaskapModelPicker):
//   label(cid) -> string          the model in use, short ("Opus 5.5", "Opus 5.5 · high"), as the
//                                 list names it (else the name Haskap kept for it; never its id),
//                                 or '' until the last list was read (load(cid) reads it, cheaply)
//   modelId(cid) -> string        the model's id ("claude-opus-5-5"), for the chip's tooltip only
//   load(cid) -> Promise          reads the last list (no client asked) for the label
//   fill(holder, {cid, close, extra, onChange})   draws the pop-up into holder: the heading, the
//                                 tabs, the list and Effort; extra, when given, is an element
//                                 shown under them (only what the person can act on: a setup
//                                 link, Try again; never what the model is billed to)
//   effort(cid) -> string         the effort chosen for cid ('' for the client's default; on the
//                                 home, sent with the first message)

(function () {
  const CSS = `
.cmp-model-menu.cmp-models{width:min(440px,100%);min-width:0;max-width:none;padding:6px;gap:2px;max-height:min(74vh,600px);overflow:auto}
.cmp-mm-head{padding:6px 10px 2px;font-size:13.5px;font-weight:600;color:var(--ink)}
.cmp-mm-sub{padding:0 10px 6px;font-size:12px;color:var(--dim);overflow-wrap:anywhere}
.cmp-mm-routes{display:flex;flex-wrap:wrap;gap:4px;padding:0 8px 6px}
.cmp-mm-route{min-height:28px;padding:0 10px;border-radius:999px;font-size:12.5px;font-weight:500}
.cmp-mm-route[aria-pressed=true]{background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent-ring)}
.cmp-mm-filter{margin:0 8px 6px;width:calc(100% - 16px)}
.cmp-mm-list{display:grid;gap:2px}
.cmp-mm-opt{display:grid;grid-template-columns:22px minmax(0,1fr) 16px;align-items:start;gap:8px;padding:8px 10px;border:0;border-radius:9px;
  background:transparent;color:var(--ink);text-align:left;font:inherit;font-size:13.5px;font-weight:400;justify-content:stretch;cursor:pointer;min-height:0}
.cmp-mm-opt:hover:not([aria-disabled=true]){background:color-mix(in srgb,var(--accent-soft) 55%,transparent)}
.cmp-mm-opt:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.cmp-mm-opt[aria-selected=true]{background:var(--accent-soft)}
.cmp-mm-opt[aria-disabled=true]{cursor:default}.cmp-mm-opt[aria-disabled=true] .cmp-mm-name{color:var(--dim)}
.cmp-mm-n{color:var(--dim);font-variant-numeric:tabular-nums;padding-top:1px}
.cmp-mm-words{min-width:0;overflow-wrap:anywhere}.cmp-mm-name{font-weight:600}
.cmp-mm-words small{display:block;color:var(--dim);font-size:12.5px;line-height:1.4;margin-top:2px}
.cmp-mm-tick{width:16px;height:16px;margin-top:2px;fill:none;stroke:var(--accent);stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;visibility:hidden}
.cmp-mm-opt[aria-selected=true] .cmp-mm-tick{visibility:visible}
.cmp-mm-none{padding:8px 10px;font-size:13px;color:var(--dim)}
.cmp-models [data-part=composer-model-retry]{justify-self:start;margin:0 10px 6px}
.cmp-mm-effort{display:grid;gap:6px;margin:4px 4px 2px;padding:8px 6px 4px;border-top:1px solid var(--line-soft)}
.cmp-mm-effort-head{display:flex;justify-content:space-between;gap:8px;padding:0 4px;font-size:12px;color:var(--dim)}
.cmp-mm-effort-head b{color:var(--ink);font-weight:600}
.cmp-mm-levels{display:flex;flex-wrap:wrap;gap:4px}
.cmp-mm-level{min-height:28px;padding:0 10px;border-radius:999px;font-size:12.5px;font-weight:500}
.cmp-mm-level[aria-pressed=true]{background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent-ring)}
.cmp-mm-extra{margin:4px 10px 4px;font-size:12px;color:var(--dim);overflow-wrap:anywhere}.cmp-mm-extra:empty{display:none}
.cmp-mm-extra a{display:inline-block}
.cmp-mm-said{margin:2px 10px 4px;font-size:12px;color:var(--st-failed)}.cmp-mm-said:empty{display:none}
`;
  const SVG = 'http://www.w3.org/2000/svg';
  const make = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const tick = () => { const s = document.createElementNS(SVG, 'svg'); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('class', 'cmp-mm-tick');
    s.setAttribute('aria-hidden', 'true'); const p = document.createElementNS(SVG, 'path'); p.setAttribute('d', 'M5 12.5l4.5 4.5L19 7'); s.append(p); return s; };
  const call = (p, o) => (typeof api === 'function' ? api(p, o)
    : fetch(p, Object.assign({credentials: 'same-origin'}, o || {})).then(r => r.json()));
  const send = (p, b) => call(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b || {})});
  function addStyle() {
    if (document.getElementById('composer-models-css')) return;
    const s = document.createElement('style'); s.id = 'composer-models-css'; s.textContent = CSS; document.head.append(s);
  }

  // What was read last, by conversation ('' is the home): {current, routes, listing}.
  const seen = new Map();
  // The effort chosen on the home before a conversation exists (sent with its first message).
  let homeEffort = '';
  const q = (cid, extra) => '/api/composer/models?' + new URLSearchParams(Object.assign(cid ? {conversation: cid} : {}, extra || {}));

  // A row's short name: the model it stands for ("Opus 5.5" from "Opus 5.5 · Best for…"), else its name.
  function shortName(row) {
    const d = String(row.description || ''), k = d.indexOf(' · ');
    return row.default && k > 0 ? d.slice(0, k) : (k > 0 && k < 24 ? d.slice(0, k) : row.name);
  }
  // The row in use: the conversation's model on its connection (the default row first, as the list is ordered).
  function rowOf(v) {
    const cur = (v && v.current) || {}, rows = ((v && v.listing) || {}).models || [];
    if (((v && v.listing) || {}).route !== cur.route) return null;
    return rows.find(r => r.model === cur.model) || null;
  }
  const effortOf = cid => (cid ? (((seen.get(cid) || {}).current) || {}).effort || '' : homeEffort);

  function label(cid) {
    const v = seen.get(cid || '');
    // Not read yet: read once (a read that failed is not asked again from here, so a label
    // drawn again after it never starts another read; opening the picker reads anew).
    if (!v) { if (!failed.has(cid || '')) load(cid); return ''; }
    const r = rowOf(v), e = effortOf(cid);
    // Its row's name in the client's list ("Opus 5.5"); not in the list, the name the server
    // kept for it (harness.ui.model_picker._name); never its id, which is only in modelId.
    const base = r ? shortName(r) : String(((v.current || {}).name) || '');
    return base && e ? base + ' · ' + e : base;
  }
  // The model's own id ("claude-opus-5-5"), for the chip's tooltip only; '' until read.
  function modelId(cid) {
    const v = seen.get(cid || '');
    return v && v.current && v.current.model ? String(v.current.model).split('/').pop() : '';
  }
  const loading = new Map();
  // Conversations whose last read failed ('' is the home).
  const failed = new Set();
  function load(cid) {
    cid = cid || '';
    if (!loading.has(cid)) {
      loading.set(cid, call(q(cid, {cached: '1'})).then(v => { if (v && !v.error) { seen.set(cid, v); failed.delete(cid); } else failed.add(cid); })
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

  function fill(holder, o) {
    addStyle(); o = o || {};
    const cid = o.cid || '';
    holder.classList.add('cmp-models'); holder.setAttribute('aria-label', 'Select a model');
    let route = '', filter = '', busy = false, failed = false;
    const said = make('p', 'cmp-mm-said'); said.setAttribute('role', 'status');
    async function read(refresh) {
      const v = await call(q(cid, Object.assign(route ? {route} : {}, refresh ? {refresh: '1'} : {}))).catch(() => null);
      if (!holder.isConnected) return;
      // The list could not be read (the server unreachable or not answering this request): the
      // last list read here, "as of" its time, or a plain line with Try again; never the raw error.
      if (!v || v.error || !('listing' in v)) { failed = true; draw(seen.get(cid) || null); return; }
      failed = false;
      // Kept for the label only while it is the list of the connection in use.
      if (!seen.get(cid) || (v.listing || {}).route === (v.current || {}).route) seen.set(cid, Object.assign({}, v));
      draw(v);
      const bx = document.getElementById('box'); if (bx && bx.haskapComposer) bx.haskapComposer.refresh();
    }
    async function choose(v, row, effort) {
      if (busy) return; busy = true; said.textContent = '';
      for (const b of holder.querySelectorAll('button')) b.disabled = true;
      const r = await send('/api/composer/model', {route: row.route, model: row.model, effort: effort || '', conversation: cid})
        .catch(() => ({error: 'Could not reach Haskap.'}));
      busy = false;
      if (!holder.isConnected) return;
      // Only the picker's own reasons (plain words) are shown; anything else is said plainly.
      if (!r || !r.ok) { said.textContent = r && r.error && (r.kind === 'picker' || r.kind === 'busy') ? r.error
        : 'Couldn’t change the model right now. Try again.'; draw(v); return; }
      if (!cid) homeEffort = effort || '';
      v.current = Object.assign({}, r.current, cid ? {} : {effort: effort || ''});
      seen.set(cid, v);
      if (typeof o.onChange === 'function') o.onChange(v.current);
      const b = document.getElementById('box'); if (b && b.haskapComposer) b.haskapComposer.refresh();
      draw(v);
    }
    function draw(v) {
      holder.textContent = '';
      holder.append(make('div', 'cmp-mm-head', 'Select a model'));
      const again = () => { const b = make('button', 'ghost small', 'Try again'); b.type = 'button'; b.dataset.part = 'composer-model-retry';
        b.onclick = () => { failed = false; draw(seen.get(cid) || null); read(true); }; return b; };
      if (!v || !v.listing || (failed && !v.listing.at)) {
        if (!failed) { holder.append(make('div', 'cmp-mm-none', 'Reading the models…'), said); return; }
        const n = make('div', 'cmp-mm-none', 'Couldn’t read the models right now.'); n.dataset.part = 'composer-model-failed';
        holder.append(n, again(), said); return;
      }
      const L = v.listing || null, routes = v.routes || [];
      if (L) route = L.route;
      const sub = make('div', 'cmp-mm-sub'); sub.dataset.part = 'composer-model-source';
      if (L) {
        const from = L.catalogue ? 'From Haskap’s own list (' + (L.client || L.route_name) + ' lists none)' : 'From ' + (L.client || L.route_name);
        // When it could not be read now: the last list, "as of" its time, in plain words (the
        // client's own error is kept in the title, never shown as text).
        const stale = failed || !L.fresh;
        const plan = L.plan ? ' · ' + L.plan : '';
        sub.textContent = !stale ? from + plan + '.' : (L.at ? from + ', as of ' + asOf(L.at) + '. Couldn’t read the models right now.'
          : (L.client || L.route_name) + ' hasn’t listed its models yet.');
        if (stale) { sub.dataset.stale = 'true'; if (L.error) sub.title = L.error; }
      }
      holder.append(sub);
      if (failed || (L && !L.fresh)) holder.append(again());
      if (routes.length > 1) {
        const bar = make('div', 'cmp-mm-routes'); bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', 'Connection');
        for (const r of routes) {
          const b = make('button', 'ghost small cmp-mm-route', r.route_name); b.type = 'button'; b.dataset.route = r.route;
          b.setAttribute('aria-pressed', String(r.route === route));
          b.onclick = () => { if (r.route === route) return; route = r.route; filter = ''; holder.querySelector('.cmp-mm-list') && (holder.querySelector('.cmp-mm-list').textContent = '');
            read(false); };
          bar.append(b);
        }
        holder.append(bar);
      }
      const rows = (L && L.models) || [];
      const cur = rowOf(v);
      if (rows.length > 12) {
        const f = make('input', 'cmp-mm-filter'); f.type = 'search'; f.placeholder = 'Find a model'; f.value = filter;
        f.setAttribute('aria-label', 'Find a model');
        f.oninput = () => { filter = f.value; drawRows(); };
        holder.append(f);
      }
      const list = make('div', 'cmp-mm-list'); list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', 'Models');
      holder.append(list);
      function drawRows() {
        list.textContent = '';
        const want = filter.trim().toLowerCase();
        const shown = rows.filter(r => !want || (r.name + ' ' + r.model + ' ' + (r.description || '')).toLowerCase().includes(want));
        if (!rows.length) list.append(make('div', 'cmp-mm-none', 'No models to show.'));
        shown.slice(0, 200).forEach((r, i) => {
          const b = make('button', 'cmp-mm-opt'); b.type = 'button'; b.setAttribute('role', 'option'); b.dataset.model = r.model; b.dataset.id = r.id;
          b.dataset.part = 'composer-model-row';
          const on = !!cur && r === cur;
          b.setAttribute('aria-selected', String(on));
          if (!r.available) { b.setAttribute('aria-disabled', 'true'); b.dataset.unavailable = 'true'; }
          const words = make('span', 'cmp-mm-words'); words.append(make('span', 'cmp-mm-name', r.name));
          const line = r.description || '';
          if (line) words.append(make('small', null, line));
          if (!r.available && r.reason) { const w = make('small', null, r.reason); w.dataset.part = 'composer-model-why'; words.append(w); }
          b.append(make('span', 'cmp-mm-n', String(i + 1) + '.'), words, tick());
          b.onclick = () => {
            if (!r.available || on) { if (on && typeof o.close === 'function') o.close(); return; }
            const e = effortOf(cid);
            choose(v, r, (r.efforts || []).includes(e) ? e : '').then(() => { if (typeof o.close === 'function' && !said.textContent) o.close(); });
          };
          b.onkeydown = e => {
            if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
            e.preventDefault(); const all = [...list.querySelectorAll('.cmp-mm-opt')], k = all.indexOf(b);
            const n = all[(k + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length]; if (n) n.focus();
          };
          list.append(b);
        });
      }
      drawRows();
      // Effort: only when the client takes one for the model in use (else left out).
      if (cur && (cur.efforts || []).length) {
        const box = make('div', 'cmp-mm-effort'); box.dataset.part = 'composer-effort';
        const e = effortOf(cid), def = cur.default_effort || '';
        const head = make('div', 'cmp-mm-effort-head'); const h = make('span'); h.append('Effort ', make('b', null, e || (def ? def + ' (default)' : 'Default')));
        head.append(h, make('span', null, 'Set by ' + ((L && L.client) || 'the client')));
        const lv = make('div', 'cmp-mm-levels'); lv.setAttribute('role', 'group'); lv.setAttribute('aria-label', 'Effort');
        const pick = make('button', 'ghost small cmp-mm-level', 'Default'); pick.type = 'button'; pick.dataset.effort = '';
        pick.setAttribute('aria-pressed', String(!e)); pick.onclick = () => { if (e) choose(v, cur, ''); };
        lv.append(pick);
        for (const x of cur.efforts) {
          const b = make('button', 'ghost small cmp-mm-level', x); b.type = 'button'; b.dataset.effort = x;
          b.setAttribute('aria-pressed', String(e === x)); b.onclick = () => { if (e !== x) choose(v, cur, x); };
          lv.append(b);
        }
        box.append(head, lv); holder.append(box);
      }
      if (o.extra) { o.extra.classList.add('cmp-mm-extra'); holder.append(o.extra); }
      holder.append(said);
      const first = holder.querySelector('.cmp-mm-opt[aria-selected=true]') || holder.querySelector('.cmp-mm-opt');
      if (first && holder.contains(document.activeElement) === false && o.focus !== false) first.focus({preventScroll: true});
      holder.dataset.ready = 'true';
    }
    draw(seen.get(cid) || null);
    read(false);
  }

  window.HaskapModelPicker = {label, modelId, load, fill, effort: cid => effortOf(cid || '')};
})();
