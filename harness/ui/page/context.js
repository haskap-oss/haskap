// harness/ui/page/context.js
// Purpose: The Context management control on each agent profile card and its tag on the profile row.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawProfileEditor
//   (contextProfileControl) and profileRow (contextRowTag).
//
// Each agent profile's Context management (harness.runtime.context_strategy):
// Auto, Favor quality or Conserve usage, beside its Web search, saved with
// the card's Save and undone by its Cancel, like the models. What it means is
// worked out for each model of the profile's chain, whatever its length, and
// worked out again when a model changes (update()). Saving or choosing here
// sends nothing to a provider. Served after index.html's own script
// (harness.ui.server.page_bytes): it uses the page's helpers (el, post,
// sentence) and wsSeg (page/websearch.js) for the same compact choice.
const CTX_CSS = `
.cm-prof{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;margin:8px 0 0;padding:8px 0 0;border-top:1px solid var(--line-soft)}
.cm-prof .cm-k{font-weight:600;font-size:14px}
.cm-prof .cm-said{font-size:13px;color:var(--dim)}
.cm-prof details.cm-each{flex-basis:100%;font-size:13px;margin:0}
.cm-prof details.cm-each>summary{cursor:pointer;color:var(--accent);width:max-content;max-width:100%}
.cm-prof ul.cm-list{list-style:none;margin:4px 0 0;padding:0;display:grid;gap:2px}
.cm-prof ul.cm-list b{font-weight:600}
.ar-cm{font-size:12px;color:var(--dim);white-space:nowrap}
`;
// Adds CTX_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'context-css'; s.textContent = CTX_CSS; document.head.append(s); })();

const CM_LABEL = {auto: 'Auto', quality: 'Favor quality', conserve: 'Conserve usage'};
const CM_SAID = {quality: 'Uses each model’s whole window; compacts only near it.',
  conserve: 'Compacts earlier and sends less; the task, its rules and the evidence are kept.'};
// Picks not saved yet, by profile id: restored when the card is drawn again.
const cmDrafts = new Map();

// Builds profile p's Context management control (Auto, Favor quality, Conserve usage) with the
//   folded per-model account ("How each model is handled").
// Inputs: p is an agent profile (id, name, context_management); onChange is called when the person
//   picks a mode.
// Returns: the element, extended with mode(), dirty(), reset(), update(chain) (asks for the per-model
//   account again only when the chain differs) and save() (POST /api/context-management/profile when
//   the mode changed, else no request; resolves to the server's answer or {ok: false, error}).
// Side effects: a pick not saved stays in cmDrafts until saved or reset. Previews use
//   POST /api/context-management/preview. None of these requests reaches a provider.
function contextProfileControl(p, onChange){
  const c = p.context_management || {mode: 'auto', positions: []};
  const box = el('div', 'cm-prof'); box.id = 'aprof-cm-' + p.id; box.dataset.part = 'profile-context';
  const k = el('span', 'cm-k', 'Context management'); k.id = 'aprof-cm-k-' + p.id;
  box.dataset.mode = c.mode;
  const hint = el('span', 'cm-said'); hint.id = 'aprof-cm-said-' + p.id;
  const each = el('details', 'cm-each'); each.id = 'aprof-cm-each-' + p.id;
  const sum = el('summary', null, 'How each model is handled'); const list = el('ul', 'cm-list');
  list.dataset.part = 'profile-context-models'; each.append(sum, list);
  let chain = null, positions = c.positions || [], asked = 0;
  // What the mode means for this role (Auto: the role's own words; a
  // reviewer's Conserve usage keeps the candidate whole).
  const sayHint = () => { const m = box.dataset.mode;
    const keeps = ((c.behaviours || {})[m] || {}).standard === 'standard' && m === 'conserve';
    hint.textContent = m === 'auto' ? sentence(c.role || 'Chosen for the role and the task.')
      : keeps ? 'Sends less; keeps the candidate under review whole.' : CM_SAID[m]; };
  // The per-model list ("How each model is handled"), hidden when empty.
  const drawEach = () => { list.textContent = '';
    const rows = positions.filter(Boolean);
    each.hidden = !rows.length;
    for (const x of rows) { const li = el('li'); li.dataset.part = 'profile-context-model';
      li.append(el('b', null, (x.slot === 'primary' ? 'Primary' : 'Backup ' + x.slot.split(' ')[1]) + ' · ' + (typeof modelName === 'function' ? modelName(x.model) : x.model)), ': ' + x.words);
      list.append(li); } };
  // The chain's strategies for the mode chosen now: asked again whenever the mode or a model changes
  // (the server works them out from the registry). Only the latest answer is drawn; a failed request
  // is ignored.
  const recompute = async () => { const n = ++asked;
    const r = await post('/api/context-management/preview', {profile: p.id, mode: box.dataset.mode,
      chain: (chain || []).map(s => s ? {route: s.route, model: s.model} : null)}).catch(() => null);
    if (n !== asked || !r || !r.ok) return; positions = r.positions || []; drawEach(); };
  // Selects mode v: sets the radios, the draft entry and the hint; recomputes when a chain is known.
  const pick = v => { box.dataset.mode = v;
    for (const r of box.querySelectorAll('input[type=radio]')) r.checked = r.value === v;
    if (v === c.mode) cmDrafts.delete(p.id); else cmDrafts.set(p.id, v);
    sayHint(); if (chain) recompute(); };
  const seg = wsSeg('aprof-cm-mode-' + p.id, 'Context management for ' + p.name, ['auto', 'quality', 'conserve'], CM_LABEL, c.mode,
    v => { pick(v); if (onChange) onChange(); });
  seg.setAttribute('aria-describedby', hint.id);
  box.mode = () => box.dataset.mode;
  box.dirty = () => box.dataset.mode !== c.mode;
  box.reset = () => pick(c.mode);
  box.update = draft => { const key = JSON.stringify(draft || []);
    if (key === JSON.stringify(chain || null)) return; chain = draft || []; recompute(); };
  box.save = async () => {
    const v = box.dataset.mode; if (v === c.mode) return {ok: true};
    const r = await post('/api/context-management/profile', {profile: p.id, mode: v}).catch(e => ({ok: false, error: String(e)}));
    if (r.ok) { c.mode = v; c.saved = true; cmDrafts.delete(p.id); }
    return r;
  };
  box.append(k, seg, hint, each);
  drawEach();
  if (cmDrafts.has(p.id)) pick(cmDrafts.get(p.id)); else sayHint();
  return box;
}

// The tag on an agent's row on Agent profiles: its Context management mode when it is not Auto.
// Returns: the span, or null for Auto or no setting.
function contextRowTag(p){
  const c = p.context_management; if (!c || c.mode === 'auto') return null;
  const t = el('span', 'ar-cm', 'Context: ' + CM_LABEL[c.mode]); t.dataset.part = 'profile-context-tag';
  return t;
}
