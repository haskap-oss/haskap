// harness/ui/page/before_merge.js
// Purpose: The saved workflow a GitHub project's changes go through before they are merged
//   (harness.ui.before_merge). On the Workflows tab: a workflow's ⋯ "Run before merging…", its pop-up
//   (which project, what it asks for, whether it also runs on pull requests you push yourself, Stop
//   running it), the line on its card that says where it runs, and under it the pull requests the
//   person pushed that it runs on, waits for them on, failed on or could not start on, with their
//   presses. On Haskap's last card: a pull
//   request held until it finished (it runs, waits for you, failed or could not start, with Run it
//   again and Skip it this time), and what its own round says once it ended.
// Used by: page/myagents.js (bmDialog, bmCardLine, bmPushedInto), page/run_cards.js (bmFinishParts, bmSkip); reads
//   and POSTs /api/before-merge; the card's presses go through page/run_cards.js rcFinish.

// Returns: the line under workflow w's name on its card, "Runs before merging in acme/widgets", or
//   null when it runs before no project's merges (w.before: their names).
function bmCardLine(w){
  if (!(w.before || []).length) return null;
  const p = el('p', 'aw-model', T('Runs before merging in {projects}', {projects: rcAnd(w.before)}));
  p.dataset.part = 'workflow-before-merge'; return p;
}

// What it says of the person's own pull request while it needs a look, by its state.
const BM_SHOWN = ['running', 'failed', 'blocked'];

// Fills in, under each card's "Runs before merging in …" (panel: the Workflows tab; workflows: its
// cards'), the pull requests the person pushed that the workflow is at work on or could not finish on.
// Nothing is asked of the server while no workflow runs before a merge.
async function bmPushedInto(panel, workflows){
  if (!workflows.some(w => (w.before || []).length)) return;
  const d = await api('/api/before-merge').catch(() => null);
  if (!d || !panel.isConnected) return;
  for (const old of panel.querySelectorAll('[data-part=before-merge-pushed]')) old.remove();
  for (const p of (d.pushed || []).filter(x => BM_SHOWN.includes(x.state))) {
    const line = panel.querySelector('#workflow-card-' + CSS.escape(p.workflow) + ' [data-part=workflow-before-merge]');
    if (!line) continue;
    let after = line; while ((after.nextElementSibling || {dataset: {}}).dataset.part === 'before-merge-pushed') after = after.nextElementSibling;
    after.after(bmPushedRow(p, () => bmPushedInto(panel, workflows)));
  }
}

// Returns: what the card says of the person's own pull request p (GET /api/before-merge "pushed"),
//   with its presses; again() reads them all anew after one.
function bmPushedRow(p, again){
  const box = el('div'); box.dataset.part = 'before-merge-pushed'; box.dataset.state = p.state;
  const pr = p.repo + '#' + p.number, said = {name: p.name, pr}, acts = el('div', 'rc-acts');
  const why = el('p', 'problem'); why.setAttribute('role', 'alert');
  const press = (what, confirmed) => async () => {
    for (const b of acts.querySelectorAll('button')) b.disabled = true;
    const r = await post('/api/before-merge', {repo: p.repo, number: p.number, press: what, confirmed: confirmed || []}).catch(e => reachError(e));
    if (r && r.ok) { again(); return; }
    for (const b of acts.querySelectorAll('button')) b.disabled = false;
    why.textContent = sentence((r && r.error) || T('Not saved: try again.'));
  };
  const button = (words, cls, go, part) => acts.append(rcButton(words, cls, go, {part}));
  const text = (t, going) => { const q = el('p', 'aw-model'); uiSay(q, t, going); box.append(q); };
  const ask = p.state === 'blocked' && p.confirm.length;
  if (p.state === 'running') text(p.waiting ? T('“{name}” is done on {pr} and waits for your decision.', said) : T('“{name}” runs on {pr} before it is merged…', said));
  else text(ask ? T('“{name}” needs your confirmation before it runs on {pr}.', said) : p.state === 'failed' ? T('“{name}” did not finish on {pr}.', said) : T('“{name}” could not start on {pr}.', said));
  for (const c of p.confirm) { const q = el('p', 'aw-model'); q.append(el('b', null, c.name + ': '), c.text); box.append(q); }
  if (p.why) text(sentence(p.why));
  if (p.state !== 'running') button(ask ? T('Confirm and run it') : p.state === 'failed' ? T('Run it again') : T('Try again'), 'primary small', press('run', p.confirm.map(c => c.entry)), 'before-merge-run');
  if (p.run_id) button(T('Open the round'), 'ghost small', () => open('entryrun', p.run_id), 'before-merge-round');
  button(T('Skip it this time'), 'ghost small', press('skip'), 'before-merge-skip');
  acts.append(rcLink(T('{pr} on GitHub', {pr: '#' + p.number}), p.url || '#', null, 'before-merge-link'));
  box.append(acts, why); return box;
}

// Opens the pop-up that has workflow w run before the merges of a project of the person's.
async function bmDialog(w){
  const {wrap, body, foot, close} = sheet(T('Run “{name}” before merging', {name: w.name}));
  wrap.dataset.part = 'before-merge-dialog';
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = close; foot.append(cancel);
  body.append(el('p', null, T('When a pull request is ready, I run it on what the change touches, and the merge waits for it. What it makes goes to the same pull request once you approve it.')));
  const loading = uiAreaLoader(); body.append(loading);
  const d = await api('/api/before-merge').catch(e => reachError(e));
  loading.remove();
  if (!wrap.isConnected) return;
  if (d.error || !(d.repos || []).length) {
    const p = el('p', d.error ? 'problem' : 'dim', d.error ? sentence(d.error) : T('None of your projects is on GitHub yet. Choose one with the project picker, then come back.'));
    p.dataset.part = 'before-merge-none'; body.append(p); cancel.focus(); return;
  }
  const chosen = repo => (d.chosen || []).find(c => c.repo.toLowerCase() === repo.toLowerCase());
  const mine = d.repos.find(r => (chosen(r.repo) || {}).workflow === w.id);
  // (A control with its name above it, and a hint below it.)
  const field = (label, control, hint) => { const l = el('label', 'field-label', label); l.htmlFor = control.id; body.append(l, control);
    if (hint) { const h = el('p', 'dim', hint); h.id = control.id + '-hint'; control.setAttribute('aria-describedby', h.id); body.append(h); } };
  const pick = el('select'); pick.id = 'before-merge-repo';
  for (const r of d.repos) { const o = el('option', null, r.repo); o.value = r.repo; pick.append(o); }
  pick.value = (mine || d.repos[0]).repo;
  field(T('Project'), pick);
  const other = el('p', 'dim'); other.dataset.part = 'before-merge-other'; body.append(other);
  const boxes = (w.inputs || []).map((i, k) => { const b = el('input'); b.type = 'text'; b.id = 'before-merge-input-' + k; b.maxLength = 500; b.dataset.name = i.name;
    field(i.name, b, i.hint); return b; });
  const kept = protectedPick([], 'before-merge', entries => post('/api/before-merge', {repo: pick.value, press: 'look', protected: entries}), {});
  const too = el('p', 'dim', T('What the run that made the pull request may not change, this workflow may not change either.')); too.dataset.part = 'before-merge-protected-too';
  kept.node.append(too); body.append(kept.node);
  const lab = el('label', 'check'); const cb = el('input'); cb.type = 'checkbox'; cb.id = 'before-merge-pushes';
  lab.append(cb, ' ' + T('Also on pull requests I push myself')); body.append(lab);
  body.append(el('p', 'dim', T('Haskap’s own Merge waits. The merge button on GitHub does not.')));
  const why = el('p', 'problem'); why.id = 'before-merge-why'; why.setAttribute('role', 'alert'); body.append(why);
  const stop = el('button', 'ghost', T('Stop running it')); stop.type = 'button'; stop.id = 'before-merge-stop';
  const save = el('button', 'primary', T('Save')); save.type = 'button'; save.id = 'before-merge-save';
  foot.append(stop, save);
  // Shows what is chosen for the project picked now.
  const show = () => {
    const c = chosen(pick.value), own = !!c && c.workflow === w.id;
    other.textContent = c && !own ? T('It takes the place of “{name}”.', {name: c.name}) : ''; other.hidden = !other.textContent;
    boxes.forEach((b, k) => { b.value = (own && (c.inputs || {})[b.dataset.name]) || w.inputs[k].default || ''; });
    cb.checked = own ? !!c.pushes : true; stop.hidden = !own;
    kept.begin((own && c.protected) || (d.repos.find(r => r.repo === pick.value) || {}).protected || []);
  };
  // Sends body; the server's refusal stays in the pop-up.
  const send = async (what, said) => {
    save.disabled = stop.disabled = true;
    const r = await post('/api/before-merge', {repo: pick.value, ...what}).catch(e => reachError(e));
    save.disabled = stop.disabled = false;
    if (!r || !r.ok) { why.textContent = sentence((r && r.error) || T('Not saved: try again.')); return; }
    close(); notifySaved(said, {part: 'before-merge-toast'});
    if (view.kind === 'profiles') render();
  };
  pick.onchange = show;
  save.onclick = () => send({workflow: w.id, pushes: cb.checked, protected: kept.chosen(), inputs: Object.fromEntries(boxes.map(b => [b.dataset.name, b.value]))},
    T('“{name}” runs before merging in {project}.', {name: w.name, project: pick.value}));
  stop.onclick = () => send({off: true}, T('No workflow runs before merging in {project} now.', {project: pick.value}));
  show(); pick.focus();
}

// Returns: the button Skip it this time: the merge goes ahead without it, for this change only.
function bmSkip(v, ctx, cls){
  return rcButton(T('Skip it this time'), cls || 'ghost small', b => { b.disabled = true; rcFinish(v, {action: 'before_skip'}, ctx); }, {part: 'rc-before-skip'});
}

// Returns: the finish card's parts of run v for a stage of the workflow before a merge: 'before' (the
//   pull request is green and held for it), 'outdated' (its round, whose pull request moved on, or with f.over no longer needs it) and
//   'before_passed' (its round of a pull request the person pushed, with nothing to change). f: the
//   finish; ctx as crFinishParts'.
function bmFinishParts(v, f, ctx){
  const b = f.before || {}, p = f.pr || {}, pr = '#' + p.number, name = b.name || '';
  const head = t => { const h = el('p', 'rc-head', t); h.dataset.part = 'rc-finish-head'; return h; };
  const text = t => el('p', 'rc-text', t);
  const row = (...xs) => { const r = el('div', 'rc-acts'); r.append(...xs.filter(Boolean)); return r; };
  const gh = () => { const a = rcLink(T('{pr} on GitHub', {pr}), p.url || '#', null, 'rc-pr-link'); a.classList.add('rc-right'); return a; };
  if (f.stage === 'outdated' && f.over) return [text(T('“{name}” was ended: {pr} no longer needs it.', {name, pr})), row(gh())];
  if (f.stage === 'outdated') return [text(T('“{name}” was ended: {pr} changed after it began. It runs again once {pr} is ready.', {name, pr})), row(gh())];
  if (f.stage === 'before_passed') return [head(T('“{name}” found nothing to change in {pr}.', {name, pr})), text(T('You can merge it on GitHub.')), row(gh())];
  const look = b.run_id && !(typeof view !== 'undefined' && view.kind === 'entryrun' && view.id === b.run_id)
    ? rcButton(T('Open the round'), 'ghost small', () => open('entryrun', b.run_id), {part: 'rc-open-round'}) : null;
  const again = (words, confirmed) => rcButton(words, 'primary small', x => { x.disabled = true;
    rcFinish(v, {action: 'before_run', confirmed: confirmed || []}, ctx).then(rcFollow); }, {part: 'rc-before-run'});
  if ((b.confirm || []).length) {
    // (A dual-use entry: the person confirms it for this run, in the words it asks with.)
    return [head(T('“{name}” needs your confirmation before it runs on {pr}.', {name, pr})),
      ...b.confirm.map(c => { const q = el('p', 'rc-text'); q.append(el('b', null, c.name + ': '), c.text); return q; }),
      row(again(T('Confirm and run it'), b.confirm.map(c => c.entry)), bmSkip(v, ctx), gh())];
  }
  if (b.state === 'failed') return [head(T('“{name}” did not finish on {pr}, so it is not merged.', {name, pr})), text(sentence(b.why)),
    row(again(T('Run it again')), look, bmSkip(v, ctx), gh())];
  if (b.state === 'blocked') return [head(T('“{name}” could not start on {pr}, so it is not merged.', {name, pr})), text(sentence(b.why)),
    row(again(T('Try again')), bmSkip(v, ctx), gh())];
  if (b.waiting) return [head(T('“{name}” is done on {pr} and waits for your decision.', {name, pr})), row(look, bmSkip(v, ctx), gh())];
  return [uiWorkingLine('p', T('“{name}” runs on {pr} before it is merged…', {name, pr})),
    text(T('GitHub’s checks passed. The merge waits until it finishes.')), row(look, bmSkip(v, ctx), gh())];
}
