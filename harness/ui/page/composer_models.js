// harness/ui/page/composer_models.js
// Purpose: The composer's model picker pop-up: every model every connected connection lists, one
//   section per connection. A search field at the top (focus in it on open), then the sections in
//   a fixed order: the plans (Claude, ChatGPT, Kimi Code, GLM Coding Plan, Copilot), a "Pay per
//   use" divider and the API keys (Anthropic, OpenAI, OpenRouter, ...), then the local model
//   ("On this computer"). Each section's header: its plan's own name ("Claude Max 20x"), what
//   stops it when it can't be used now ("at its limit · resets 24 Nov 03:00", "signed out",
//   "turned off"; its rows then dimmed, from the last list read or Haskap's pinned one) and its
//   model count. Only the section holding the model in use is open at first (the model in use
//   ticked and first in it); the others are folded behind their chevrons, and the person's own
//   folds are kept in this browser. A section of more than BIG models stays small when opened:
//   its starred models, "Suggested" (about six, harness.ui.model_picker._suggested), then "By
//   maker", one folded group per maker with its count, newest first, drawn only when opened.
//   Each row: the model's name, one dim line of the client's description, a small "Default" tag
//   on the client's default, a tick on the one in use, a star on hover or focus (a starred model
//   sits at the top of its section; stars are kept by Haskap, POST /api/composer/pin); a model
//   Haskap cannot use is dimmed with a short tag, its full reason in its title and in Help.
//   Typing searches every model on every connection (OpenRouter's whole list too): one flat list,
//   each row tagged with its connection ("· OpenRouter"), best matches first, at most SEARCH_CAP
//   ("Refine your search" past that). Under the list, Effort as one segmented control with the
//   client's own levels, only for a model that takes one. Arrows move, Enter picks, Escape clears
//   the search and then closes, typing goes into search. The pop-up never leaves the window: it
//   scrolls inside (search and Effort stay put) and on a narrow screen where it does not fit
//   above the composer it becomes a sheet along the bottom. Choosing a model sets this
//   conversation's model and Haskap's model for new ones.
// Used by: page/composer_voice.js (the page's own composer: the model option's label and menu);
//   page/myagents.js (View agent's Change: the same pop-up for Haskap, or for an agent of the
//   person's); reads GET /api/composer/models and writes POST /api/composer/model and
//   /api/composer/pin (harness.ui.model_picker).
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
//                                 adding: true (with exclude: ["route|model"], label) picks a model
//                                 to add to a list (an agent's roster): none is ticked, the listed
//                                 ones are dimmed "On the list", and the choice goes to save(row)
//   effort(cid) -> string         the effort chosen for cid ('' for the client's default; on the
//                                 home, sent with the first message)
//   several(cid) -> bool          more than one connection is connected (from the last lists read)
//   spreadOn(cid) -> bool         the Spread models pill's state for cid: its conversation's own,
//                                 else the general switch (the home: as set there, else the switch)
//   spreadGeneral(cid) -> bool    the person's general Spread models switch (Agents and workflows)
//   setSpread(cid, on) -> Promise sets it for that conversation only (POST /api/composer/spread;
//                                 the home keeps it for the conversation it starts): {ok, spread} |
//                                 {ok: false, error}
//   takeHomeSpread() -> bool|null the home's choice for the conversation being started, once
//   generalChanged(on)            the general switch was changed (Agents and workflows)

(function () {
  const STYLE = `
.cmp-model-menu.cmp-models{width:min(460px,100%);min-width:0;max-width:none;padding:0;gap:0;display:flex;flex-direction:column;
  max-height:min(70vh,560px);overflow:hidden;box-sizing:border-box}
.cmp-model-menu.cmp-models[data-sheet=true]{position:fixed;left:0;right:0;bottom:0;top:auto;width:auto;z-index:60;
  border-radius:min(16px,var(--r-cap)) min(16px,var(--r-cap)) 0 0;border-bottom:0;padding-bottom:env(safe-area-inset-bottom,0)}
.cmp-mm-top{flex:none;padding:8px 8px 6px;border-bottom:1px solid var(--line-soft);position:relative}
.cmp-mm-top svg{position:absolute;z-index:1;left:19px;top:50%;width:15px;height:15px;margin-top:-7px;fill:none;stroke:var(--dim);stroke-width:2;stroke-linecap:round;pointer-events:none}
.cmp-models .cmp-mm-search{width:100%;box-sizing:border-box;min-height:34px;margin:0;padding:6px 10px 6px 32px;border:1px solid var(--line);border-radius:min(9px,var(--r-cap));
  background:var(--panel);color:var(--ink);font:inherit;font-size:13.5px}
.cmp-models .cmp-mm-search:focus,.cmp-models .cmp-mm-search:focus-visible{outline:none!important;border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
.cmp-mm-search::-webkit-search-cancel-button{cursor:pointer}
.cmp-mm-scroll{flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden;overscroll-behavior:contain;padding:0 6px 6px;scroll-padding:36px 0 6px}
.cmp-mm-sec{display:grid;gap:1px;min-width:0}
.cmp-mm-sec-head{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:6px;width:100%;min-width:0;min-height:32px;margin:0;padding:8px 6px 5px;border:0;border-radius:0;
  background:var(--raised);color:var(--dim);font:inherit;font-size:12.5px;font-weight:600;text-align:left;cursor:pointer;justify-content:flex-start;transition:none}
.cmp-models .cmp-mm-sec-head:hover:not(:disabled){color:var(--ink);background:var(--raised)}
.cmp-mm-sec-head:focus-visible,.cmp-mm-grp-head:focus-visible{outline:2px solid var(--link);outline-offset:-2px;border-radius:min(6px,var(--r-cap))}
.cmp-mm-chev{width:12px;height:12px;flex:none;fill:none;stroke:currentColor;stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;transition:transform .12s}
[aria-expanded=false] > .cmp-mm-chev{transform:rotate(-90deg)}
.cmp-mm-sec-name{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
.cmp-mm-state{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:500;color:var(--st-paused,var(--dim))}
.cmp-mm-state::before{content:"· ";color:var(--dim)}
.cmp-mm-count{margin-left:auto;padding-left:6px;font-weight:500;font-variant-numeric:tabular-nums;flex:none}
.cmp-mm-div{display:flex;align-items:center;gap:8px;margin:8px 6px 0;padding-top:8px;border-top:1px solid var(--line-soft);font-size:11px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--dim)}
.cmp-mm-sub{padding:6px 8px 2px 24px;font-size:11.5px;font-weight:600;color:var(--dim)}
.cmp-mm-grp{display:grid;gap:1px;min-width:0}
.cmp-mm-grp-head{display:flex;align-items:center;gap:6px;width:100%;min-width:0;min-height:30px;margin:0;padding:4px 8px 4px 24px;border:0;border-radius:min(8px,var(--r-cap));
  background:transparent;color:var(--ink);font:inherit;font-size:13px;font-weight:500;text-align:left;cursor:pointer;justify-content:flex-start;transition:none}
.cmp-models .cmp-mm-grp-head:hover:not(:disabled){background:color-mix(in srgb,var(--accent-soft) 45%,transparent);color:var(--ink)}
.cmp-mm-grp-head .cmp-mm-count{color:var(--dim)}
.cmp-mm-grp > .cmp-mm-item .cmp-mm-opt{padding-left:42px}
.cmp-mm-note{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;padding:0 8px 4px 24px;font-size:12px;color:var(--dim)}
.cmp-mm-note button{min-height:0;padding:0;border:0;background:none;color:var(--link);font:inherit;font-size:12px;cursor:pointer;text-decoration:underline}
.cmp-mm-note a{color:var(--link);font-size:12px}
.cmp-mm-item{position:relative;min-width:0}
.cmp-mm-opt{display:grid;grid-template-columns:minmax(0,1fr) 22px 16px;align-items:center;gap:6px;width:100%;margin:0;padding:6px 8px 6px 24px;border:0;border-radius:min(8px,var(--r-cap));
  background:transparent;color:var(--ink);text-align:left;font:inherit;font-size:13.5px;font-weight:400;justify-content:stretch;cursor:pointer;min-height:0;transition:none}
.cmp-models .cmp-mm-opt:hover:not(:disabled){background:transparent}
.cmp-models .cmp-mm-opt[data-active=true]:not(:disabled){background:color-mix(in srgb,var(--accent-soft) 70%,transparent)}
.cmp-mm-opt:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.cmp-models .cmp-mm-opt[aria-disabled=true]:not(:disabled){cursor:default;background:transparent}
.cmp-mm-opt[aria-disabled=true] .cmp-mm-name{color:var(--dim)}.cmp-mm-opt[aria-disabled=true] .cmp-mm-desc{opacity:.75}
.cmp-mm-words{min-width:0;display:grid;gap:1px}
.cmp-mm-l1{display:flex;align-items:center;gap:6px;min-width:0}
.cmp-mm-name{font-weight:500;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cmp-mm-conn{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--dim);font-size:12px}
.cmp-mm-desc{display:block;color:var(--dim);font-size:12px;line-height:1.35;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cmp-mm-tag{flex:none;padding:1px 6px;border-radius:min(999px,var(--r-cap));font-size:10.5px;font-weight:600;line-height:1.5;white-space:nowrap;
  background:var(--accent-soft);color:var(--ink)}
.cmp-mm-tag[data-off=true]{background:transparent;color:var(--dim);box-shadow:inset 0 0 0 1px var(--line)}
.cmp-mm-tick{grid-column:3;width:16px;height:16px;fill:none;stroke:var(--accent);stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round;visibility:hidden}
.cmp-mm-opt[aria-selected=true] .cmp-mm-tick{visibility:visible}
.cmp-models .cmp-mm-star{position:absolute;top:50%;right:28px;width:24px;height:24px;min-height:0;margin:-12px 0 0;padding:0;border:0;border-radius:min(6px,var(--r-cap));
  display:grid;place-items:center;background:transparent;color:var(--dim);cursor:pointer;opacity:0;transition:none}
.cmp-mm-star svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linejoin:round}
.cmp-models .cmp-mm-star:hover:not(:disabled){color:var(--ink);background:color-mix(in srgb,var(--accent-soft) 60%,transparent)}
.cmp-mm-item:hover .cmp-mm-star,.cmp-mm-item:focus-within .cmp-mm-star,.cmp-mm-opt[data-active=true] + .cmp-mm-star,.cmp-models .cmp-mm-star:focus-visible{opacity:1}
.cmp-models .cmp-mm-star[aria-pressed=true]{opacity:1;color:var(--accent)}
.cmp-mm-star[aria-pressed=true] svg{fill:currentColor}
.cmp-mm-star:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
@media (pointer:coarse){.cmp-models .cmp-mm-star{opacity:.55}}
.cmp-mm-none{padding:10px 10px;font-size:13px;color:var(--dim)}
.cmp-mm-more{padding:8px 10px 4px;font-size:12px;color:var(--dim)}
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
  const star = () => icon('', 'M12 3.6l2.6 5.3 5.8.8-4.2 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z');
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

  // What was read last, by conversation ('' is the home): {current, plans, pins, several}.
  const seen = new Map();
  // The effort chosen on the home before a conversation exists (sent with its first message).
  let homeEffort = '';
  // A key of seen for an agent's own lists (fill's profile): never a conversation's.
  const AGENT = 'agent:';
  const q = (cid, extra) => '/api/composer/models?' + new URLSearchParams(Object.assign(
    cid.startsWith(AGENT) ? {profile: cid.slice(AGENT.length)} : cid ? {conversation: cid} : {}, extra || {}));
  // The sections and maker groups the person folded or opened ({route or route|maker: true when
  // folded}), kept in this browser.
  const FOLD_KEY = 'haskap.modelPicker.folded';
  const folds = (() => { try { return JSON.parse(localStorage.getItem(FOLD_KEY) || '{}') || {}; } catch (e) { return {}; } })();
  const keepFolds = () => { try { localStorage.setItem(FOLD_KEY, JSON.stringify(folds)); } catch (e) { /* kept for this page only */ } };

  // The row in use and its section: the conversation's model on its connection.
  function rowOfView(v) {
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
    const at = rowOfView(v), e = effortOf(cid), cur = v.current || {};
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
    const v = seen.get(cid || ''), at = v ? rowOfView(v) : null;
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
  // A reset time as the header says it: "24 Nov 03:00", in this browser's own time.
  const resetWords = at => { try { const d = new Date(at * 1000), p = x => String(x).padStart(2, '0');
    return d.getDate() + ' ' + d.toLocaleString('en-GB', {month: 'short'}) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes()); } catch (e) { return ''; } };
  // A section with more models than this is drawn small (model_picker.BIG).
  const BIG = 15;
  // At most this many search results are drawn.
  const SEARCH_CAP = 50;
  // The makers whose groups come first in a big section, in this order; the others follow by size.
  const MAJOR = ['Anthropic', 'OpenAI', 'Google', 'Qwen', 'Meta', 'Mistral', 'DeepSeek', 'xAI', 'Moonshot AI', 'Z.ai'];
  // More maker groups than this: makers with fewer than three models share "Other makers".
  const MAKER_GROUPS = 14;
  const OTHERS = 'Other makers';
  // Newest first: the release day (models.dev), then the model's version in its id ("5.5" before
  // "5"; a size such as "120b" or a date such as "2512" is not a version), then its name.
  const nums = r => { const id = String(r.id || '').split('/').pop().split(':')[0];
    for (const m of id.matchAll(/(\d+(?:\.\d+)*)([a-z]?)/gi)) {
      if (!/[bkm]/i.test(m[2]) && parseFloat(m[1]) < 100) return m[1].split('.').map(Number); }
    return []; };
  function newer(a, b) {
    const ra = String(a.released || ''), rb = String(b.released || '');
    if (ra !== rb) return ra < rb ? 1 : -1;
    const na = nums(a), nb = nums(b);
    for (let i = 0; i < Math.max(na.length, nb.length); i++) { const x = na[i] ?? -1, y = nb[i] ?? -1; if (x !== y) return y - x; }
    return String(a.name || '').localeCompare(String(b.name || ''));
  }
  // How well a row matches every word of the search (0: not every word is found). Its name first
  // (starting with the word, then a word of it starting so), then its id, maker, connection, line.
  function score(r, sec, want, whole) {
    const name = String(r.name || '').toLowerCase(), id = (String(r.id || '') + ' ' + String(r.client_name || '')).toLowerCase();
    const mk = String(r.maker || '').toLowerCase();
    const conn = [sec.name, sec.short, sec.provider, sec.route, (sec.listing || {}).client].join(' ').toLowerCase();
    const desc = String(r.description || '').toLowerCase();
    let s = 0;
    for (const w of want) {
      const esc = w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      if (name.startsWith(w)) s += 10;
      else if (new RegExp('(^|[^a-z0-9])' + esc).test(name)) s += 6;
      else if (name.includes(w)) s += 4;
      else if (id.includes(w)) s += 3;
      else if (mk.startsWith(w)) s += 3;
      else if (mk.includes(w) || conn.includes(w)) s += 2;
      else if (desc.includes(w)) s += 1;
      else return 0;
    }
    if (name === whole) s += 20;
    return s;
  }

  function fill(holder, o) {
    addStyle(); o = o || {};
    const cid = o.profile ? AGENT + o.profile : o.cid || '';
    // Adding to a list (o.adding, an agent's roster): nothing is "in use" and every row can be
    // chosen, but the ones already listed (o.exclude, "route|model").
    const adding = !!o.adding, listed = new Set(o.exclude || []);
    const rowOf = v => (adding ? null : rowOfView(v));
    holder.classList.add('cmp-models'); holder.setAttribute('aria-label', o.label || 'Select a model');
    let busy = false, failedRead = false, live = false, view = null, query = '', active = null, placed = false;
    // The sections and groups folded (true) or opened (false) while this pop-up is open.
    const here = {};
    const said = make('p', 'cmp-mm-said'); said.setAttribute('role', 'status');
    // The parts that stay while the list is drawn again: the search field and the scrolling list.
    const top = make('div', 'cmp-mm-top');
    const search = make('input', 'cmp-mm-search'); search.type = 'search'; search.placeholder = 'Search every model';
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

    // The pop-up's height: never past the window. Over the composer it takes the room above it;
    // on a narrow screen where what it holds does not fit there, it becomes a sheet along the
    // bottom (decided when it opens and when the window changes size, not while it is used).
    function place(decide) {
      if (o.place === false || !holder.isConnected || holder.classList.contains('aw-model-menu')) return;
      // (Its parent, not its offsetParent: a sheet is fixed and has none.)
      const box = holder.parentElement;
      if (!box) return;
      const need = top.offsetHeight + scroll.scrollHeight + foot.offsetHeight + 2;
      const above = box.getBoundingClientRect().top - 16;
      if (decide) holder.dataset.sheet = String(innerWidth <= 620 && above < Math.min(need, 0.7 * innerHeight, 560));
      const room = holder.dataset.sheet === 'true' ? Math.min(0.85 * innerHeight, 640) : Math.max(160, Math.min(560, 0.7 * innerHeight, above));
      holder.style.maxHeight = Math.floor(room) + 'px';
    }
    const onResize = () => { if (!holder.isConnected) { removeEventListener('resize', onResize); return; } place(true); };
    addEventListener('resize', onResize);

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
      if (adding) {
        // Added to a list: nothing the composer shows changed.
        listed.add(row.route + '|' + row.model);
        if (typeof o.onChange === 'function') o.onChange(r.current);
        draw(v);
        if (typeof then === 'function') then();
        return;
      }
      if (!cid) homeEffort = effort || '';
      const sec = (v.plans || []).find(p => p.route === row.route) || {};
      v.current = Object.assign({}, r.current, {plan: sec.name || '', plan_short: sec.short || ''}, cid ? {} : {effort: effort || ''});
      seen.set(cid, v);
      if (typeof o.onChange === 'function') o.onChange(v.current);
      const b = document.getElementById('box'); if (b && b.haskapComposer) b.haskapComposer.refresh();
      draw(v);
      if (typeof then === 'function') then();
    }

    // Stars: kept by Haskap (POST /api/composer/pin); shown at once, put back when not kept.
    const pinKey = (route, model) => route + '|' + model;
    const pinned = (route, model) => ((view && view.pins) || []).some(p => p.route === route && p.model === model);
    async function togglePin(route, model) {
      const v = view; if (!v) return;
      const on = !pinned(route, model), before = (v.pins || []).slice();
      v.pins = on ? [{route, model}].concat(before) : before.filter(p => pinKey(p.route, p.model) !== pinKey(route, model));
      drawList(true);
      // (The star clicked was drawn again: the focus goes back to the search, so the keys still work.)
      search.focus({preventScroll: true});
      const r = await send('/api/composer/pin', {route, model, pinned: on}).catch(() => null);
      if (!holder.isConnected) return;
      if (r && r.ok && Array.isArray(r.pins)) { v.pins = r.pins; }
      else { v.pins = before; said.textContent = 'Couldn’t keep that star right now. Try again.'; drawList(true); }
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

    // One model's row: its name (and, in search results, its connection), the Default or blocked
    // tag, its one line, its star and the tick.
    let n = 0;
    function rowEl(r, sec, cur, conn) {
      const item = make('div', 'cmp-mm-item');
      const b = make('button', 'cmp-mm-opt'); b.type = 'button'; b.tabIndex = -1; b.setAttribute('role', 'option');
      b.id = listId + '-' + (n++);
      b.dataset.part = 'composer-model-row'; b.dataset.model = r.model; b.dataset.id = r.id; b.dataset.route = sec.route;
      b.setAttribute('aria-selected', String(!!cur && cur === r));
      const w = make('span', 'cmp-mm-words'), l1 = make('span', 'cmp-mm-l1');
      l1.append(make('span', 'cmp-mm-name', r.name));
      if (conn) { const c = make('span', 'cmp-mm-conn', '· ' + sec.name); c.dataset.part = 'composer-model-conn'; l1.append(c); }
      if (r.default && !conn) { const t = make('span', 'cmp-mm-tag', 'Default'); t.dataset.part = 'composer-model-default'; l1.append(t); }
      if (!r.available) {
        b.setAttribute('aria-disabled', 'true'); b.dataset.unavailable = 'true';
        const t = make('span', 'cmp-mm-tag', r.tag || 'Unavailable'); t.dataset.off = 'true'; t.dataset.part = 'composer-model-tag'; l1.append(t);
        if (r.reason) b.title = r.reason;
      } else if (adding && listed.has(sec.route + '|' + r.model)) {
        // Already on the list being added to.
        b.setAttribute('aria-disabled', 'true'); b.dataset.listed = 'true';
        const t = make('span', 'cmp-mm-tag', 'On the list'); t.dataset.off = 'true'; t.dataset.part = 'composer-model-tag'; l1.append(t);
        b.title = 'Already on this list';
      }
      w.append(l1);
      if (r.description) w.append(make('span', 'cmp-mm-desc', r.description));
      // Its details: the window and output limit Haskap uses, and where each came from (its title,
      // unless that holds why it cannot be chosen).
      const lim = limitsOf(r);
      if (lim) { b.dataset.limits = lim; if (!b.title) b.title = lim; }
      b.append(w, tick());
      b.onclick = () => pick(b);
      b.onmousemove = () => { if (b.getAttribute('aria-disabled') !== 'true' && active !== b) setActive(b, false); };
      const on = pinned(sec.route, r.model);
      const s = make('button', 'cmp-mm-star'); s.type = 'button'; s.tabIndex = -1; s.dataset.part = 'composer-model-star';
      s.setAttribute('aria-pressed', String(on)); s.setAttribute('aria-label', (on ? 'Unstar ' : 'Star ') + r.name);
      s.title = on ? 'Starred: at the top of ' + sec.name + '. Click to unstar.' : 'Star it: keep it at the top of ' + sec.name;
      s.append(star());
      s.onclick = e => { e.stopPropagation(); togglePin(sec.route, r.model); };
      item.append(b, s);
      return {item, b};
    }

    // A folded part's state: as folded or opened here, else as the person left it, else `dflt`.
    const isFolded = (key, dflt) => key in here ? here[key] : key in folds ? !!folds[key] : dflt;
    function toggle(key, h) {
      here[key] = folds[key] = h.getAttribute('aria-expanded') === 'true';
      keepFolds(); drawList(true);
      const again = scroll.querySelector('[data-fold="' + CSS.escape(key) + '"]'); if (!again) return;
      again.focus({preventScroll: true});
      // Opened: its header moves to the top of the list (a maker's, under its section's), so
      // what it opened is in view.
      if (!here[key]) {
        const sec = again.closest('.cmp-mm-sec'), head = sec && sec.querySelector('.cmp-mm-sec-head');
        const under = again === head ? 0 : (head ? head.offsetHeight : 0);
        scroll.scrollTop += again.getBoundingClientRect().top - scroll.getBoundingClientRect().top - under;
      }
    }

    // A connection's section: its header, then (opened) its notes and its models.
    function sectionEl(sec, at, cur, openFirst, out) {
      const L = sec.listing || {}, all = L.models || [], st = sec.status || {usable: true};
      const s = make('div', 'cmp-mm-sec'); s.dataset.part = 'composer-model-section'; s.dataset.route = sec.route; s.setAttribute('role', 'group');
      if (!st.usable) s.dataset.unusable = st.kind || 'true';
      const h = make('button', 'cmp-mm-sec-head'); h.type = 'button'; h.dataset.part = 'composer-model-section-head'; h.id = listId + '-h-' + sec.route;
      h.dataset.fold = sec.route;
      s.setAttribute('aria-labelledby', h.id);
      const holdsCur = !!at && at.sec === sec;
      // Folded unless it holds the model in use (or, with none in use, it is the first), or the
      // person opened it before.
      const folded = sec.route in here ? here[sec.route] : holdsCur && cur ? false : isFolded(sec.route, !openFirst);
      h.setAttribute('aria-expanded', String(!folded));
      const nm = make('span', 'cmp-mm-sec-name', sec.name); nm.dataset.part = 'composer-model-plan';
      h.append(chev(), nm);
      if (!st.usable) {
        const words = [st.words || 'can’t be used now'].concat(st.reset_at ? ['resets ' + resetWords(st.reset_at)] : []).join(' · ');
        const sw = make('span', 'cmp-mm-state', words); sw.dataset.part = 'composer-model-state'; h.append(sw);
      }
      h.append(make('span', 'cmp-mm-count', String(all.length)));
      h.title = [sec.name, st.reason].filter(Boolean).join(': ');
      h.onclick = () => toggle(sec.route, h);
      s.append(h);
      // A plan nobody has named (ChatGPT's sign-in names none): a small link to the card's plan
      // choice, folded or not.
      if (sec.plan_choice) {
        const pc = make('div', 'cmp-mm-note'); pc.dataset.part = 'composer-model-plan-choice';
        const a = make('a', null, sec.plan_choice.label); a.href = sec.plan_choice.href;
        a.onclick = () => { if (typeof o.close === 'function') o.close(); };
        pc.append(a); s.append(pc);
      }
      if (folded) return s;
      // Where the list came from, when it is not the client's answer now.
      const note = make('div', 'cmp-mm-note'); note.dataset.part = 'composer-model-source';
      const stale = (failedRead || (live && !L.fresh)) && !L.pinned_list;
      if (L.pinned_list) note.append('Haskap’s pinned list (' + (L.client || sec.name) + '’s own list couldn’t be read)');
      else if (L.catalogue) note.append('Haskap’s own list (' + (L.client || sec.name) + ' lists none)');
      if (stale && L.at) { note.dataset.stale = 'true'; note.append('Last known list, as of ' + asOf(L.at)); if (L.error) note.title = L.error; }
      else if (live && !all.length) note.append((L.client || sec.name) + ' hasn’t listed its models yet.');
      if (st.usable && (stale || (live && !all.length))) {
        const t = make('button', null, 'Try again'); t.type = 'button'; t.dataset.part = 'composer-model-retry';
        t.onclick = () => { live = false; failedRead = false; read(true, sec.route); }; note.append(t);
      }
      if (note.childNodes.length) s.append(note);
      const add = (r, parent) => { const x = rowEl(r, sec, cur); if (holdsCur && r === cur) out.curEl = x.b; (parent || s).append(x.item); };
      const stars = ((view && view.pins) || []).map(p => p.route === sec.route && all.find(r => r.model === p.model)).filter(r => r && r !== cur);
      const first = (holdsCur && cur ? [cur] : []).concat(stars);
      if (!sec.big && all.length <= BIG) {
        // Small: the model in use, the starred ones, then the client's own order.
        for (const r of first.concat(all.filter(r => !first.includes(r)))) add(r);
        return s;
      }
      // Big: the model in use and the starred ones, Suggested, then a folded group per maker.
      for (const r of first) add(r);
      const sug = (sec.suggested || []).map(m => all.find(r => r.model === m)).filter(r => r && !first.includes(r));
      if (sug.length) {
        const sub = make('div', 'cmp-mm-sub', 'Suggested'); sub.dataset.part = 'composer-model-suggested'; s.append(sub);
        for (const r of sug) add(r);
      }
      const by = new Map();
      for (const r of all) { const k = r.maker || OTHERS; if (!by.has(k)) by.set(k, []); by.get(k).push(r); }
      if (by.size > MAKER_GROUPS) {
        for (const [k, rs] of [...by]) if (k !== OTHERS && rs.length < 3 && !MAJOR.includes(k)) {
          by.delete(k); if (!by.has(OTHERS)) by.set(OTHERS, []); by.get(OTHERS).push(...rs); }
      }
      const order = [...by.keys()].sort((a, b) => (a === OTHERS) - (b === OTHERS)
        || ((MAJOR.indexOf(a) + 1 || 99) - (MAJOR.indexOf(b) + 1 || 99)) || by.get(b).length - by.get(a).length || a.localeCompare(b));
      const sub = make('div', 'cmp-mm-sub', 'By maker'); sub.dataset.part = 'composer-model-by-maker'; s.append(sub);
      for (const k of order) {
        const g = make('div', 'cmp-mm-grp'); g.dataset.part = 'composer-model-maker'; g.dataset.maker = k; g.setAttribute('role', 'group');
        const key = sec.route + '|' + k, gf = isFolded(key, true);
        const gh = make('button', 'cmp-mm-grp-head'); gh.type = 'button'; gh.dataset.part = 'composer-model-maker-head'; gh.dataset.fold = key;
        gh.id = listId + '-g-' + (n++); g.setAttribute('aria-labelledby', gh.id);
        gh.setAttribute('aria-expanded', String(!gf));
        gh.append(chev(), make('span', 'cmp-mm-sec-name', k), make('span', 'cmp-mm-count', String(by.get(k).length)));
        gh.onclick = () => toggle(key, gh);
        g.append(gh);
        // Its models only when opened, newest first.
        if (!gf) for (const r of by.get(k).slice().sort(newer)) add(r, g);
        s.append(g);
      }
      return s;
    }

    // Search: one flat list of every model on every connection, best matches first.
    function drawSearch(v, want, cur) {
      const whole = want.join(' '), hits = [];
      for (const sec of v.plans || []) for (const r of (sec.listing || {}).models || []) {
        const sc = score(r, sec, want, whole); if (sc) hits.push({r, sec, sc});
      }
      hits.sort((a, b) => b.sc - a.sc || (b.r.available - a.r.available) || newer(a.r, b.r));
      const box = make('div', 'cmp-mm-sec'); box.dataset.part = 'composer-model-results'; box.setAttribute('role', 'group'); box.setAttribute('aria-label', 'Results');
      for (const {r, sec} of hits.slice(0, SEARCH_CAP)) box.append(rowEl(r, sec, cur, true).item);
      if (hits.length > SEARCH_CAP) {
        const m = make('div', 'cmp-mm-more', 'Showing the best ' + SEARCH_CAP + ' of ' + hits.length + '. Refine your search to see the others.');
        m.dataset.part = 'composer-model-more'; box.append(m);
      }
      if (hits.length) scroll.append(box);
      return hits.length;
    }

    function drawList(keep) {
      const v = view, y = scroll.scrollTop;
      scroll.textContent = ''; n = 0; active = null; search.removeAttribute('aria-activedescendant');
      if (!v) return;
      const at = rowOf(v), cur = at && at.row, plans = v.plans || [];
      const want = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const out = {curEl: null};
      let shown = 0;
      if (want.length) shown = drawSearch(v, want, cur);
      else {
        let prev = '';
        plans.forEach((sec, i) => {
          if (prev && sec.kind !== prev && (sec.kind === 'api' || sec.kind === 'local')) {
            const d = make('div', 'cmp-mm-div', sec.kind === 'api' ? 'Pay per use' : 'On this computer');
            d.dataset.part = 'composer-model-divider'; d.setAttribute('role', 'presentation'); scroll.append(d);
          }
          prev = sec.kind;
          scroll.append(sectionEl(sec, at, cur, !cur && i === 0, out));
          shown += ((sec.listing || {}).models || []).length || 1;
        });
      }
      if (!shown) {
        const e = make('div', 'cmp-mm-none', want.length ? 'No models match “' + query.trim() + '”.' : 'No connected models to show.');
        e.dataset.part = 'composer-model-empty'; scroll.append(e);
      }
      // The arrows start on the model in use (first in its section), else the first one that can be chosen.
      const first = want.length ? choosable()[0] : (out.curEl || choosable()[0]);
      if (keep) { scroll.scrollTop = y; setActive(first || null, false); }
      else setActive(first || null, true);
    }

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
      // Help: why each model that cannot be chosen cannot be, in full; not the models of a
      // connection that can't be used now (its header says why), and at most 12.
      const off = [];
      for (const sec of (v && v.plans) || []) {
        if (sec.status && !sec.status.usable) continue;
        for (const r of (sec.listing || {}).models || []) if (!r.available && r.reason) off.push({r, sec});
      }
      if (off.length) {
        const d = make('details', 'cmp-mm-help'); d.dataset.part = 'composer-model-help';
        d.append(make('summary', null, off.length === 1 ? 'Why one model can’t be chosen' : 'Why ' + off.length + ' models can’t be chosen'));
        const ul = make('ul');
        for (const {r, sec} of off.slice(0, 12)) { const li = make('li'); li.append(make('b', null, r.name), ' (' + sec.name + '): ' + r.reason); ul.append(li); }
        if (off.length > 12) ul.append(make('li', null, 'And ' + (off.length - 12) + ' more: each one’s reason is in its row’s tooltip.'));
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
      if (v && Array.isArray(v.plans)) {
        place(!placed); placed = true;
        holder.dataset.ready = 'true';
        // (Placed again: the sheet's height can move the list.)
        if (active) active.scrollIntoView({block: 'nearest'});
      } else place(false);
    }

    // Keys: arrows move, Enter picks, typing goes into the search, Escape clears the search (the
    // menu's own Escape closes it when the search is empty).
    holder.addEventListener('keydown', e => {
      if (e.key === 'Escape' && search.value) {
        e.preventDefault(); e.stopImmediatePropagation();
        search.value = ''; search.oninput(); search.focus({preventScroll: true}); return;
      }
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

  // Whether more than one connection is connected (the Spread models pill shows only then), from
  // the last lists read for cid ('' the home); false until read.
  const several = cid => !!((seen.get(cid || '') || {}).several);
  // The home's Spread models pill when the person set it there: for the conversation it starts
  // only (sent with its first message, POST /api/agents/planner's "spread"); null until set.
  let homeSpread = null;
  // Whether the Spread models pill is on for cid (its conversation's own choice, else the
  // person's general switch; on the home, what it was set to there, else the general switch), as
  // last read.
  const spreadOn = cid => (!cid && homeSpread !== null) ? homeSpread : !!((seen.get(cid || '') || {}).spread);
  // The person's general Spread models switch (Agents and workflows), as last read.
  const spreadGeneral = cid => !!((seen.get(cid || '') || seen.get('') || {}).spread_general);
  // Sets the pill for cid: a conversation's own (POST /api/composer/spread; the general switch is
  // not changed); on the home ('') kept here for the conversation it starts.
  // Returns {ok, spread} or {ok: false, error}.
  async function setSpread(cid, on) {
    cid = cid || '';
    if (!cid) { homeSpread = !!on; return {ok: true, spread: homeSpread}; }
    const r = await send('/api/composer/spread', {conversation: cid, on: !!on})
      .catch(e => ({ok: false, error: String((e && e.message) || 'Could not reach Haskap.')}));
    if (r && r.ok) { const v = seen.get(cid); if (v) v.spread = !!r.spread; }
    return r || {ok: false, error: ''};
  }
  // The home pill's choice for the conversation being started (null: it follows the general
  // switch), taken once: the next fresh chat starts from the general switch again.
  const takeHomeSpread = () => { const x = homeSpread; homeSpread = null; return x; };
  // The general switch changed on Agents and workflows: the home follows it at once, and each
  // conversation read so far is read again (cheaply) for whether it has a pill of its own.
  function generalChanged(on) {
    for (const [cid, v] of seen) {
      if (!v) continue;
      v.spread_general = !!on;
      if (!cid) v.spread = !!on; else load(cid);
    }
  }

  window.HaskapModelPicker = {label, title, modelId, load, fill, effort: cid => effortOf(cid || ''),
    several, spreadOn, spreadGeneral, setSpread, takeHomeSpread, generalChanged};
})();
