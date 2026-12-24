// harness/ui/page/before_merge.js
// Purpose: The saved workflow a GitHub project's changes go through before they are merged
//   (harness.ui.before_merge). On the Workflows tab: a workflow's ⋯ "Run before merging…", its pop-up
//   (which project, what it asks for, whether it also runs on pull requests you push yourself, Stop
//   running it), and the line on its card that says where it runs. On Haskap's last card: a pull
//   request held until it finished (it runs, waits for you, failed or could not start, with Run it
//   again and Skip it this time), and what its own round says once it ended.
// Used by: page/myagents.js (bmDialog, bmCardLine), page/run_cards.js (bmFinishParts, bmSkip); reads
//   and POSTs /api/before-merge; the card's presses go through page/run_cards.js rcFinish.

// Returns: the line under workflow w's name on its card, "Runs before merging in acme/widgets", or
//   null when it runs before no project's merges (w.before: their names).
function bmCardLine(w){
  if (!(w.before || []).length) return null;
  const p = el('p', 'aw-model', T('Runs before merging in {projects}', {projects: rcAnd(w.before)}));
  p.dataset.part = 'workflow-before-merge'; return p;
}

// Opens the pop-up that has workflow w run before the merges of a project of the person's.
async function bmDialog(w){
  const {wrap, body, foot, close} = sheet(T('Run “{name}” before merging', {name: w.name}));
  wrap.dataset.part = 'before-merge-dialog';
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = close; foot.append(cancel);
  body.append(el('p', null, T('When a pull request is ready, I run it on what the change touches, and the merge waits for it. What it makes goes to the same pull request once you approve it.')));
  const loading = uiWorkingLine('p', T('Loading…')); body.append(loading);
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
  save.onclick = () => send({workflow: w.id, pushes: cb.checked, inputs: Object.fromEntries(boxes.map(b => [b.dataset.name, b.value]))},
    T('“{name}” runs before merging in {project}.', {name: w.name, project: pick.value}));
  stop.onclick = () => send({off: true}, T('No workflow runs before merging in {project} now.', {project: pick.value}));
  show(); pick.focus();
}

// Returns: the button Skip it this time: the merge goes ahead without it, for this change only.
function bmSkip(v, ctx, cls){
  return rcButton(T('Skip it this time'), cls || 'ghost small', b => { b.disabled = true; rcFinish(v, {action: 'before_skip'}, ctx); }, {part: 'rc-before-skip'});
}

// Returns: the finish card's parts of run v for a stage of the workflow before a merge: 'before' (the
//   pull request is green and held for it), 'outdated' (its round, whose pull request moved on) and
//   'before_passed' (its round of a pull request the person pushed, with nothing to change). f: the
//   finish; ctx as crFinishParts'.
function bmFinishParts(v, f, ctx){
  const b = f.before || {}, p = f.pr || {}, pr = '#' + p.number, name = b.name || '';
  const head = t => { const h = el('p', 'rc-head', t); h.dataset.part = 'rc-finish-head'; return h; };
  const text = t => el('p', 'rc-text', t);
  const row = (...xs) => { const r = el('div', 'rc-acts'); r.append(...xs.filter(Boolean)); return r; };
  const gh = () => { const a = rcLink(T('{pr} on GitHub', {pr}), p.url || '#', null, 'rc-pr-link'); a.classList.add('rc-right'); return a; };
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
