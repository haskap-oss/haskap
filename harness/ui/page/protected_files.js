// harness/ui/page/protected_files.js
// Purpose: The files a run may not change, on its plan's card above Start run, as the keys for runs are
//   (page/run_keys.js): one box, a file, folder or pattern (tests/**, *.lock) on each line. It begins with
//   what the person gave last time for the project; Start sends what stands in it, and the run is given it
//   as `harness host run --protected`, so Haskap's checks refuse a change to one. One that matches no file
//   the run would begin with is named under the box: a note, which stops nothing.
// Used by: page/plan.js hostPlanDraw; reads POST /api/agents/c/<id>/protected (harness.ui.plan_runs).

const PROTECTED_CSS = `
.rk-pick textarea{min-height:0;padding:8px 12px;font-size:15px;overflow-x:auto;field-sizing:content;max-height:240px}
`;
(() => { const s = document.createElement('style'); s.id = 'protected-css'; s.textContent = PROTECTED_CSS; document.head.append(s); })();

// Returns: The entries written in text: one on each line, each once.
const protectedIn = text => [...new Set(String(text || '').split('\n').map(x => x.trim()).filter(Boolean))];

// The box for the files the run of plan form f of conversation cid may not change (f.protected: {entries}, null
// when the run changes none). ch: the card's choices (hostChoices), which keep what is written while the card is
// drawn again, and what was said of it. The project's files are looked at when a line is finished or the box
// is left, never at each key. Returns: {node, chosen()} (the entries), or null.
function protectedPick(f, cid, ch){
  if (!f.protected) return null;
  const was = f.protected.entries.join('\n'), node = el('fieldset', 'rk-pick plan-protected'); node.dataset.part = 'plan-protected';
  const p = el('p', 'dim', T('Files, folders or patterns this run has to leave as they are, one on each line. If it changes one of them, Haskap’s checks refuse its work and name the file.'));
  const box = el('textarea'), said = el('p', 'warn-note'), id = 'plan-protected-' + cid;
  p.id = id + '-about'; said.id = id + '-said'; said.dataset.part = 'plan-protected-said'; said.setAttribute('role', 'status');
  box.dataset.part = 'plan-protected-box'; box.rows = 2; box.spellcheck = false; box.placeholder = 'tests/**\n*.lock';
  box.autocapitalize = 'off'; box.autocomplete = 'off'; box.wrap = 'off'; box.dir = 'ltr';
  box.setAttribute('aria-label', T('Files it may not change')); box.setAttribute('aria-describedby', p.id + ' ' + said.id);
  if (ch.protected === undefined) ch.protected = was;
  box.value = ch.protected;
  // (Each entry reads from left to right, also in a page that reads the other way.)
  const paint = () => {
    const now = ch.protectedSaid, mine = now && now.of === protectedIn(box.value).join('\n') ? now : null;
    said.classList.toggle('dim', !!(mine && mine.looking)); said.classList.toggle('warn-note', !(mine && mine.looking));
    if (mine && mine.looking) { uiSay(said, T('Looking for them in the project'), true); return; }
    said.textContent = !mine ? '' : !mine.unmatched ? T('Haskap could not look through the project’s files, so it cannot say whether each of these matches one.')
      : mine.unmatched.length ? T('Matches no file in the project now: {entries}. The run can start all the same, and a file that comes later is protected.', {entries: mine.unmatched.map(x => '\u2066' + x + '\u2069').join(', ')}) : '';
  };
  const look = async () => {
    const entries = protectedIn(box.value), of = entries.join('\n'), now = ch.protectedSaid;
    if (now && now.of === of && now.looking) return;
    if (!entries.length) { ch.protectedSaid = null; paint(); return; }
    const mine = ch.protectedSaid = {of, looking: true}; paint();
    const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/protected', {entries}).catch(e => reachError(e));
    mine.looking = false; mine.unmatched = r && !r.error && Array.isArray(r.unmatched) ? r.unmatched : null;
    // (Written on, or the card drawn again, meanwhile: the box there is now says it.)
    const at = box.isConnected ? box : document.querySelector('#' + CSS.escape(said.id)); if (!at) return;
    if (at === box) paint(); else if (at.protectedPaint) at.protectedPaint();
  };
  said.protectedPaint = paint;
  box.oninput = e => { ch.protected = box.value; paint(); if (/^insert(LineBreak|FromPaste|FromDrop)$/.test(e.inputType || '')) look(); };
  box.onchange = look;
  node.append(el('legend', null, T('Files it may not change')), p, box, said);
  if (ch.protectedSaid && ch.protectedSaid.of === protectedIn(box.value).join('\n')) paint(); else if (box.value) look();
  return {node, chosen: () => protectedIn(box.value)};
}
