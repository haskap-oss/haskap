// harness/ui/page/protected_files.js
// Purpose: The files a run may not change, on its plan's card above Start run, as the keys for runs are
//   (page/run_keys.js), and where a schedule and the workflow before a merge are set: one box, a file, folder or
//   pattern (tests/**, *.lock) on each line. It begins with what was set there, else with what the person gave last
//   time for the project; the run is given what stands in it as `harness host run --protected`, so Haskap's checks
//   refuse a change to one. One that matches no file the run would begin with is named under the box: a note,
//   which stops nothing. And the line on a run's page that says which files those are, and who set them.
// Used by: page/plan.js hostPlanDraw (reads POST /api/agents/c/<id>/protected, harness.ui.plan_runs),
//   page/workflow_schedules.js wfsForm, page/before_merge.js bmDialog (each with its own route's "look"),
//   page/conversation_run.js crStatus (protectedFacts).

const PROTECTED_CSS = `
.cr-status .cr-protected{flex-basis:100%;margin:0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.cr-status .cr-protected code{font-size:12.5px}
.rk-pick .dim code{font-size:12px}
.rk-pick textarea{min-height:0;padding:8px 12px;font-size:15px;overflow-x:auto;field-sizing:content;max-height:240px}
`;
(() => { const s = document.createElement('style'); s.id = 'protected-css'; s.textContent = PROTECTED_CSS; document.head.append(s); })();

// Returns: The entries written in text: one on each line, each once.
const protectedIn = text => [...new Set(String(text || '').split('\n').map(x => x.trim()).filter(Boolean))];

// The box for the files a run may not change. entries: what it begins with. cid: what names it on the page. ask(entries):
// asks the server which of them match no file of the project; it is asked when a line is finished or the box is
// left, never at each key. ch: an object that keeps what is written while a card is drawn again, and what was
// said of it. Returns: {node, chosen() (the entries), begin(entries) (begins with others, unless the person wrote)}.
function protectedPick(entries, cid, ask, ch){
  let was = entries.join('\n'); const node = el('fieldset', 'rk-pick plan-protected'); node.dataset.part = 'plan-protected';
  const p = el('p', 'dim', T('Files, folders or patterns this run has to leave as they are, one on each line. If it changes one of them, Haskap’s checks refuse its work and name the file.'));
  const box = el('textarea'), said = el('p', 'warn-note'), id = 'plan-protected-' + cid;
  // (Each sign and name reads from left to right, as the entries do.)
  const sign = x => '\u2066' + x + '\u2069';
  const signs = el('p', 'dim');
  T('{top} is the one in the project’s own folder, {every} the one in every folder. The signs that count are {name} for any name, {folders} for any folders, {one} for one character and {some} for one of these. Every other sign stands for itself, and {all} alone is the whole project.',
    {top: sign('package-lock.json'), every: sign('**/package-lock.json'), name: sign('*'), folders: sign('**'), one: sign('?'), some: sign('[ab]'), all: sign('.')}).split(/[\u2066\u2069]/)
    .forEach((x, i) => { const c = i % 2 ? el('code', null, x) : x; if (i % 2) c.dir = 'ltr'; signs.append(c); });
  signs.dataset.part = 'plan-protected-signs'; signs.id = id + '-signs'; p.id = id + '-about';
  said.id = id + '-said'; said.dataset.part = 'plan-protected-said'; said.setAttribute('role', 'status');
  box.dataset.part = 'plan-protected-box'; box.rows = 2; box.spellcheck = false; box.placeholder = 'tests/**\n*.lock';
  box.autocapitalize = 'off'; box.autocomplete = 'off'; box.wrap = 'off'; box.dir = 'ltr';
  box.setAttribute('aria-label', T('Files it may not change')); box.setAttribute('aria-describedby', p.id + ' ' + signs.id + ' ' + said.id);
  if (ch.protected === undefined) ch.protected = was;
  box.value = ch.protected;
  // (Each entry reads from left to right, also in a page that reads the other way.)
  const paint = () => {
    const now = ch.protectedSaid, mine = now && now.of === protectedIn(box.value).join('\n') ? now : null;
    said.classList.toggle('dim', !!(mine && mine.looking)); said.classList.toggle('warn-note', !(mine && mine.looking));
    if (mine && mine.looking) { uiSay(said, T('Looking for them in the project'), true); return; }
    said.textContent = !mine ? '' : mine.error ? mine.error : !mine.unmatched ? T('Haskap could not look through the project’s files, so it cannot say whether each of these matches one.')
      : mine.unmatched.length ? T('Matches no file in the project now: {entries}. The run can start all the same, and a file that comes later is protected.', {entries: mine.unmatched.map(x => '\u2066' + x + '\u2069').join(', ')}) : '';
  };
  const look = async () => {
    const entries = protectedIn(box.value), of = entries.join('\n'), now = ch.protectedSaid;
    if (now && now.of === of && now.looking) return;
    if (!entries.length) { ch.protectedSaid = null; paint(); return; }
    const mine = ch.protectedSaid = {of, looking: true}; paint();
    const r = await ask(entries).catch(e => reachError(e));
    mine.looking = false; mine.error = (r && r.error) || ''; mine.unmatched = r && !r.error && Array.isArray(r.unmatched) ? r.unmatched : null;
    // (Written on, or the card drawn again, meanwhile: the box there is now says it.)
    const at = box.isConnected ? box : document.querySelector('#' + CSS.escape(said.id)); if (!at) return;
    if (at === box) paint(); else if (at.protectedPaint) at.protectedPaint();
  };
  said.protectedPaint = paint;
  box.oninput = e => { ch.protected = box.value; paint(); if (/^insert(LineBreak|FromPaste|FromDrop)$/.test(e.inputType || '')) look(); };
  box.onchange = look;
  node.append(el('legend', null, T('Files it may not change')), p, signs, box, said);
  if (ch.protectedSaid && ch.protectedSaid.of === protectedIn(box.value).join('\n')) paint(); else if (box.value) look();
  const begin = xs => { const now = xs.join('\n'); if (box.value === was) { was = box.value = ch.protected = now; } ch.protectedSaid = null; paint(); if (box.value) look(); };
  return {node, chosen: () => protectedIn(box.value), begin};
}

// Returns: the line of a run's page that says which files it may not change (v.protected: [{from, entries, number}]) and
// where that list is from, or null when there are none.
function protectedFacts(v){
  const rows = v.protected || []; if (!rows.length) return null;
  const from = {plan: () => T('set when it was started'), schedule: () => T('set for its schedule'), workflow: () => T('set for this workflow'), start: () => T('set when it was started'),
    run: () => T('from the run it goes on from'), pull_request: r => T('from the run that made pull request {pr}', {pr: '#' + r.number}), project: () => T('your last list for this project')};
  const p = el('p', 'cr-protected'); p.dataset.part = 'run-protected'; p.append(T('Files it may not change') + ': ');
  rows.forEach((r, i) => { if (i) p.append(' · ');
    r.entries.forEach((x, k) => { if (k) p.append(', '); const c = el('code', null, x); c.dir = 'ltr'; p.append(c); });
    p.append(' (' + (from[r.from] || from.plan)(r) + ')'); });
  return p;
}
