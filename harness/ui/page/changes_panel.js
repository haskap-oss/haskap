// harness/ui/page/changes_panel.js
// Purpose: Two views of the Workspace panel (page/workspace_panel.js). The Changes tab: what changed in the code, the run's
//   change so far file by file (harness.host.deliverables.change_of), each file with who changed it and its first
//   lines, the rest a press away; then what Haskap wrote, changed and deleted in its own workspace, newest
//   first (harness.haskap_agents.activity). Activity's Commands: what was run, oldest first as a terminal reads: each
//   step of the run's commands, the ones Haskap's safety check refused with why, and the chat's commands
//   with what they printed; last, what an interrupted run printed. A run's commands are recorded without
//   their output, and it says so. Neither floods the panel: a change of more than a few files is the list
//   of its files, with a search, and of many commands only the latest are open; each opens by a press and
//   everything by Expand all (page/workspace_panel.js wsFolds).
// Used by: page/workspace_panel.js (chChanges), page/activity_panel.js (chCommands, chCount). A file's lines are drawn by page/entry_run.js
//   (erDiffFile, erTouched), the chat's commands and diffs by page/new_planner.js (npTerm, npTlDiff), the
//   run's steps come from page/activity_panel.js (paLines).

const CH_CSS = `
.ch-sum .add{color:var(--st-completed)}.ch-sum .del{color:var(--st-failed)}
.ws-change{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;min-width:0}.ws-change-when{font-size:12px;color:var(--dim)}
.ws-change[data-picked=true] .er-diff-file,.ch-cmd[data-picked=true] .np-term{border-color:var(--accent-ring);box-shadow:0 0 0 3px var(--accent-soft)}
[data-part=run-changes],[data-part=own-changes],.ch-group{grid-template-columns:minmax(0,1fr)}.ch-group{display:grid;gap:8px;min-width:0}.ch-group .np-term{margin:0}.ch-group [data-part=np-term-open]{display:none}
.ws-h.ch-head{align-items:center}.ch-head .st-ic{width:16px;height:16px;flex:none}.ch-head .np-here-mark{width:18px;height:18px;color:var(--agent-color,var(--st-warning));font-weight:700}.ch-head b{font-weight:600;overflow-wrap:anywhere}.ch-head time{margin-inline-start:auto;color:var(--dim);font-weight:400;font-size:12.5px}
.ch-head .ws-fold-n + time{margin-inline-start:0}
.ch-why{margin:0;padding:8px 12px;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
`;
(() => { const s = document.createElement('style'); s.id = 'changes-panel-css'; s.textContent = CH_CSS; document.head.append(s); })();

// How many files of a change show before "N more files", how many lines of each before "Show more", and how many
// commands of one step or turn before "N earlier".
const CH_FILES = 20, CH_LINES = 30, CH_CMDS = 30;
// How many files of a change before they can be searched, and how many of a turn's commands show what they printed
// at once (with more, only the last, and those that did not end well).
const CH_FIND = 8, CH_OUTPUTS = 3;
// Each list that was asked for whole, by key (a run's id, or a step's or turn's group).
const chAll = new Set();

// Draws Changes in box for on ({cid, v, run, pick}: page/workspace_panel.js), again only when what it shows
// changed; a file whose lines are the same keeps its element, and what is open in it. A change of a few files
// shows their lines; a longer one is the list of its files, each opened by a press, with a search.
function chChanges(box, on){
  const run = on.run, rv = run && run.v, dv = run && run.dv, change = dv && dv.change, files = (change && change.files) || [];
  const mine = wsActions(on.v).filter(a => a.diff && a.state === 'done').reverse();
  const touched = rv && dv ? erTouched(run) : new Map();
  const who = f => [...new Set([...(touched.get(f.path) || []), ...(touched.get(f.old_path) || [])])].map(n => chStep(rv, n));
  if (run && box.chRun !== run.rid) { box.chRun = run.rid; box.chQ = ''; }
  const q = (box.chQ || '').trim().toLowerCase(), found = files.filter(f => !q || [f.path, f.old_path || '', ...who(f)].join(' ').toLowerCase().includes(q));
  // (One step's work alone says so once, above the files.)
  const bys = [...new Set(files.map(f => who(f).join(', ')))], one = bys.length === 1 ? bys[0] : '';
  const all = run && chAll.has(run.rid), list = all || q ? found : found.slice(0, CH_FILES), fkey = f => 'f:' + run.rid + ':' + f.path;
  const own = chAll.has('own:' + on.cid) ? mine : mine.slice(0, Math.max(CH_FILES, mine.findIndex(a => a.id === on.pick) + 1)), folds = a => a.diff.status !== 'removed';
  for (const f of list) wsIsOpen(fkey(f), files.length <= ER_DIFF_OPEN);
  for (const a of own) if (folds(a)) wsIsOpen('a:' + a.id, mine.length <= ER_DIFF_OPEN);
  const sig = JSON.stringify([run && run.rid, !!dv, rv && rv.state, files.map(f => [f.path, f.added, f.removed, who(f)]), change && [change.why, change.source, change.left_out, change.copied_base], mine.map(a => a.id), on.pick, all, own.length, q,
    list.map(f => wsFolds.get(fkey(f))), own.map(a => wsFolds.get('a:' + a.id))]);
  // (The lines can change while their number stays: the change is another object once it is read again.)
  if (box.chSig === sig && box.chOf === change) return;
  box.chSig = sig; box.chOf = change;
  const kept = box.chKept || new Map(), keep = box.chKept = new Map(), again = () => { box.chSig = ''; chChanges(box, on); };
  const had = document.activeElement, focus = had && box.contains(had) ? had.dataset.key || '' : '';
  const turn = key => () => { wsSetOpen(key, !wsFolds.get(key)); again(); wsFocusKey(box, key); };
  const more = (n, part, key) => { const b = el('button', 'link small', plural(n, T('{n} more file', {n}), T('{n} more files', {n}))); b.type = 'button'; b.style.justifySelf = 'start'; b.dataset.part = part; b.onclick = () => { chAll.add(key); again(); }; return b; };
  box.textContent = '';
  if (run) {
    const sec = el('section', 'ws-sec'); sec.dataset.part = 'run-changes';
    if (files.length) { const bar = el('div', 'ws-bar'), h = wsHead(T('Code change')), s = el('span', 'ch-sum'); s.append(plural(files.length, T('{n} file', {n: files.length}), T('{n} files', {n: files.length})) + ' ', ...erLines(change)); h.append(s); bar.append(h);
      const x = wsFoldAll(sec, list.map(fkey), () => { again(); const n = box.querySelector('[data-part=run-changes] [data-part=fold-all]'); if (n) n.focus({preventScroll: true}); }); if (x) bar.append(x); sec.append(bar); }
    if (one) { const p = el('p', 'ws-facts', one); p.dataset.part = 'diff-by'; sec.append(p); }
    // (Beside what is named as left out, "no code changed" would not be true.)
    const left = erLeftOut(change);
    if (!dv) sec.append(uiAreaLoader());
    else if (files.length || !left.length) sec.append(el('p', 'ws-facts', files.length ? T('In the run’s own copy. Your repository changes only after you approve.')
      : ['running', 'starting', 'waiting', 'paused'].includes(rv.state) ? T('No code changed yet.') : T('The run changed no code.')));
    for (const p of left) sec.append(el('p', 'ws-facts', p));
    if (files.length > CH_FIND) { const i = el('input'); i.type = 'search'; i.placeholder = T('Search {n} files', {n: files.length}); i.setAttribute('aria-label', i.placeholder); i.dataset.part = 'changes-search'; i.dataset.key = 'find'; i.value = box.chQ || '';
      i.oninput = () => { box.chQ = i.value; const at = i.selectionStart; again(); const n = box.querySelector('[data-part=changes-search]'); n.focus({preventScroll: true}); n.setSelectionRange(at, at); }; sec.append(i); }
    const ul = el('div', 'er-diff-list'); sec.append(ul);
    for (const f of list) {
      const key = fkey(f), open = wsFolds.get(key), by = one ? '' : who(f).join(', '), same = JSON.stringify([f, by, open]), old = kept.get(key);
      const e = old && old.same === same ? old.e : erDiffFile(f, {fold: CH_LINES, by, open, key, toggle: turn(key)});
      keep.set(key, {same, e}); ul.append(e);
    }
    if (q && !found.length) sec.append(el('p', 'ws-facts', T('Nothing here matches.')));
    if (list.length < found.length) sec.append(more(found.length - list.length, 'changes-more', run.rid));
    if (change && change.truncated) sec.append(el('p', 'ws-facts', T('The change is longer than Haskap shows here; the rest is in the run’s patch.')));
    box.append(sec);
  }
  if (on.cid && (mine.length || !run)) {
    const sec = el('section', 'ws-sec'); sec.dataset.part = 'own-changes';
    const x = wsFoldAll(sec, own.filter(folds).map(a => 'a:' + a.id), () => { again(); const n = box.querySelector('[data-part=own-changes] [data-part=fold-all]'); if (n) n.focus({preventScroll: true}); });
    if (run || x) { const bar = el('div', 'ws-fold'); bar.append(wsHead(run ? T('Haskap’s notes') : T('Changes'), mine.length)); if (x) bar.append(x); sec.append(bar); }
    sec.append(el('p', 'ws-facts', mine.length ? T('What Haskap wrote, changed and deleted in its workspace, newest first. Your own files and repository are changed only by a run, after you approve.') : T('Nothing changed yet.')));
    for (const a of own) sec.append(chChange(on.cid, a, on.pick, {open: !!wsFolds.get('a:' + a.id), key: 'a:' + a.id, toggle: turn('a:' + a.id)}));
    if (own.length < mine.length) sec.append(more(mine.length - own.length, 'own-more', 'own:' + on.cid));
    box.append(sec);
  }
  if (focus) { const n = [...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (n) n.focus({preventScroll: true}); }
}

// Returns: step node of run view rv as it is named beside what it did ("Home page · Claude Code").
function chStep(rv, node){
  const s = (rv.stages || []).find(x => x.id === node); if (!s) return crStepName(rv, node);
  return crStageHead(rv, s).filter(Boolean).join(' · ');
}

// A change of Haskap's in its workspace (action a of conversation cid; pick: the one asked for): what it did and
// when, and its diff, open or folded (fold: page/new_planner.js npTlDiff).
function chChange(cid, a, pick, fold){
  const box = el('div', 'ws-change'); box.dataset.part = 'ws-change'; box.dataset.action = a.id;
  if (pick === a.id) box.dataset.picked = 'true';
  // (Its kind's words once done, with no target: page/new_planner.js NP_TL_WORDS.)
  const w = (NP_TL_WORDS[a.kind] || [])[4] || T('Changed');
  const at = new Date(Number(a.t1 || a.t0 || 0) * 1000).toLocaleTimeString(viewerLocale(), {hour: 'numeric', minute: '2-digit'});
  box.append(el('span', 'ws-change-when', T('{action} by {name} at {time}', {action: w, name: a.name || 'Haskap', time: at})));
  const d = npTlDiff(cid, a, fold); if (d) box.append(d);
  return box;
}

// Returns: the turns and steps of Activity's lines (page/activity_panel.js paLines) that ran a command, each
// with only those, in the order they came. A step whose commands Haskap checked lists those; any other the
// programs it started.
function chRan(lines){
  return lines.map(g => {
    if (g.turn) return {...g, rows: (g.turn.actions || []).filter(a => a.kind === 'run')};
    const checked = g.node ? g.rows.filter(r => r.kind === 'command') : [];
    return {...g, rows: checked.length || !g.node ? checked : g.rows.filter(r => r.kind === 'tool' && r.command)};
  }).filter(g => g.rows.length);
}
// How many commands on's lines hold, what an interrupted run printed counting as one.
const chCount = (on, lines) => chRan(lines).reduce((n, g) => n + g.rows.length, 0) + (((on.run && on.run.v) || {}).output ? 1 : 0);

// Draws Activity's Commands in box for on ({cid, v, run, pick}) from its lines, again only when what it shows
// changed. o: {text (only what has it in it), node (one step of the run alone), bar (where Expand all goes)}.
function chCommands(box, on, lines, o){
  const rv = on.run && on.run.v, text = (o && o.text) || '', node = (o && o.node) || '', bar = o && o.bar;
  const has = (g, r) => !text || [g.turn ? g.turn.name || 'Haskap' : g.name, g.label, r.target, r.command, r.text, r.why, r.reason, ((r.out || {}).tail || '')].join(' ').toLowerCase().includes(text);
  const groups = chRan(lines).filter(g => !node || g.node === node || !!rv && raceStepOf(rv, g.node) === node).map(g => text ? {...g, rows: g.rows.filter(r => has(g, r))} : g).filter(g => g.rows.length);
  // (With many commands, what runs now and the latest are open; the others say how many they hold.)
  const gkey = g => 't:' + (g.node ? on.run.rid : on.cid) + ':' + g.key, long = groups.reduce((n, g) => n + g.rows.length, 0) > WS_LONG, keys = [];
  groups.forEach((g, i) => { const hit = !!on.pick && g.rows.some(r => r.id === on.pick); if (hit && !box.chHit) wsSetOpen(gkey(g), true); if (hit) box.chHit = on.pick; keys.push(gkey(g)); wsIsOpen(gkey(g), !long || i === groups.length - 1 || g.state === 'running'); });
  if (box.chHit && box.chHit !== on.pick) box.chHit = '';
  for (const g of groups) if (g.turn) g.rows.forEach((a, i) => { if (a.state !== 'refused') { const o = a.out || {}; keys.push('a:' + a.id); wsIsOpen('a:' + a.id, g.rows.length <= CH_OUTPUTS || i === g.rows.length - 1 || a.state !== 'done' || !!o.timed_out || (o.code != null && o.code !== 0)); } });
  const loading = !!on.run && on.run.act.loading, said = (rv && !node && rv.output) || '', out = !text || said.toLowerCase().includes(text) ? said : '', sig = JSON.stringify([text, node, loading, on.run && on.run.rid, groups.map(g => [g.key, g.state, g.turn ? g.rows : g.rows.length]), out, on.pick, [...chAll], keys.map(k => wsFolds.get(k))]);
  if (box.chSig === sig) return;
  box.chSig = sig;
  const top = bar || box, had = document.activeElement, focus = had && (box.contains(had) || top.contains(had)) ? had.dataset.key || '' : '', again = () => { box.chSig = ''; chCommands(box, on, lines, o); };
  box.textContent = ''; const was = top.querySelector('.ws-fold-all'); if (was) was.remove();
  const every = wsFoldAll(top, keys, again); if (every) { every.dataset.key = 'fold-all'; top.append(every); }
  // (What it ran before that is on its way.)
  if (loading) { const w = uiWorkingLine('p', T('Loading…')); w.dataset.part = 'activity-loading'; box.append(w); }
  if (groups.length || out || !loading) box.append(el('p', 'ws-facts', !groups.length && !out ? text || node ? T('Nothing here matches.') : T('No command yet.') : groups.some(g => g.node) ? T('Every command runs in a sandbox, after Haskap’s safety check. A run’s commands are listed without what they printed.')
    : groups.length ? T('Every command Haskap ran here: confined, no network, writing only the workspace, after the safety check.') : T('What the run printed before it ended.')));
  for (const g of groups) {
    const sec = el('section', 'ch-group'), h = el('h3', 'ws-h ch-head'), t = el('time', null, paTime(g.at)); sec.dataset.part = 'command-group'; sec.dataset.group = g.key;
    const name = g.turn ? g.turn.name || 'Haskap' : g.name;
    h.append(g.turn ? npHereMark({id: g.turn.who || 'haskap', name}, on.v) : window.HaskapStatus.icon(g.state), el('b', null, name)); if (g.label) h.append(el('span', null, g.label));
    const refused = g.rows.filter(r => g.turn ? r.state === 'refused' : r.allowed === false).length;
    if (long) { const n = el('span', 'ws-fold-n', plural(g.rows.length, T('{n} command', {n: g.rows.length}), T('{n} commands', {n: g.rows.length}))); if (refused) n.append(' · ', el('span', 'del', T('{n} refused', {n: refused}))); h.append(n); }
    h.append(t); sec.append(h); wsFoldHead(box, h, gkey(g), again);
    if (!wsFolds.get(gkey(g))) { box.append(sec); continue; }
    const left = chAll.has(g.key) ? 0 : Math.max(0, g.rows.length - CH_CMDS);
    if (left) { const b = el('button', 'link small', T('{n} earlier', {n: left})); b.type = 'button'; b.style.justifySelf = 'start'; b.dataset.part = 'commands-more'; b.onclick = () => wsMoreAbove(() => { chAll.add(g.key); chCommands(box, on, lines, o); }); sec.append(b); }
    for (const r of g.rows.slice(left)) sec.append(g.turn ? chTurnCommand(on, r, () => { wsSetOpen('a:' + r.id, !wsFolds.get('a:' + r.id)); again(); wsFocusKey(box, 'a:' + r.id); }) : chRunCommand(r));
    box.append(sec);
  }
  if (out) { const sec = el('section', 'ch-group'); sec.dataset.part = 'entry-run-output'; sec.append(wsHead(T('What it printed')), el('pre', 'er-output', out)); box.append(sec); }
  if (focus) { const n = [...top.querySelectorAll('[data-key]'), ...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === focus); if (n) n.focus({preventScroll: true}); }
}

// A command of the chat's (action a of on's conversation) with its output, which toggle() opens and folds, or that
// it was refused and why.
function chTurnCommand(on, a, toggle){
  const box = el('div', 'ch-cmd'); box.dataset.action = a.id; if (on.pick === a.id) box.dataset.picked = 'true';
  if (a.state === 'refused') { box.dataset.part = 'ws-refused'; box.append(chCommand(a.target, a.why)); } else box.append(npTerm(on.cid, a, {open: !!wsFolds.get('a:' + a.id), key: 'a:' + a.id, toggle}));
  return box;
}
// A command of a run's step (signal r): that it ran, or that it was refused and why.
function chRunCommand(r){
  const box = el('div', 'ch-cmd'); box.dataset.part = 'run-command'; if (r.allowed === false) box.dataset.refused = '1';
  box.append(chCommand(r.command, r.allowed === false ? r.reason || T('Haskap’s controls said no.') : '')); return box;
}
// A command's box (command: its line; why: why it was refused, '' when it ran), drawn as page/new_planner.js npTerm.
function chCommand(command, why){
  const t = el('div', 'np-term'), head = el('div', 'np-term-head'); head.append(el('span', 'np-term-cmd', '$ ' + (command || '')));
  if (why) { const x = el('span', 'np-exit', T('Refused')); x.dataset.ok = 'false'; head.append(x); }
  t.append(head); if (why) t.append(el('p', 'ch-why', sentence(why))); return t;
}
