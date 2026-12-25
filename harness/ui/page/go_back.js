// harness/ui/page/go_back.js
// Purpose: "Go back to here" on a finished step of a run that is not working now (harness.ui.go_back): a
//   dialog that says what is kept and what is done again, what to know before it starts (its spending
//   limit, its pull request, its plan), and takes what to do differently and another model for that step;
//   Start makes a new attempt from there, the conversation's next run, and the run it went back in stays
//   as it is. And the lines above a run's steps that say which run it went back in, and which went back in
//   it, each opened from there.
// Used by: page/conversation_run.js (a step in the Steps list, the lines, the graph's button through
//   erGraph's hooks); page/graph.js calls the hook goBack. Reads GET /api/entry-runs/<id>/back and POSTs
//   to it.

const GO_BACK_CSS = `
.gb-dialog{width:min(560px,calc(100vw - 24px));max-height:min(88vh,760px);padding:0;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);color:var(--ink);box-shadow:var(--shadow-md);overflow:hidden}
.gb-dialog::backdrop{background:color-mix(in srgb,#000 40%,transparent)}
.gb-dialog[open]{display:flex;flex-direction:column}
.gb-head{padding:16px 18px 0}.gb-head h2{margin:0;font-size:17px;line-height:1.35;overflow-wrap:anywhere}
.gb-body{display:grid;gap:14px;padding:10px 18px 16px;overflow:auto;min-width:0;font-size:14px}
.gb-body p{margin:0;overflow-wrap:anywhere}
.gb-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.gb-list{border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:10px 12px;min-width:0}
.gb-list h3{margin:0 0 6px;font-size:13px;font-weight:600;display:flex;align-items:center;gap:6px}
.gb-list h3::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--st-completed);flex:none}
.gb-list[data-part=go-back-again] h3::before{background:var(--accent)}
.gb-list ul{margin:0;padding-inline-start:16px;display:grid;gap:3px;overflow-wrap:anywhere}
.gb-list .dim,.gb-none{color:var(--dim)}
.gb-field{display:grid;gap:5px;min-width:0}.gb-field > span{font-weight:600;font-size:13px}
.gb-field textarea,.gb-field select{width:100%;min-width:0;box-sizing:border-box;margin:0}
.gb-field textarea{resize:vertical;min-height:62px}
.gb-good{margin:0;padding-inline-start:18px;display:grid;gap:6px;color:var(--dim);font-size:13px;overflow-wrap:anywhere}
.gb-wider{display:grid;gap:4px;justify-items:start}
.gb-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:8px;padding:12px 18px;border-top:1px solid var(--line-soft)}
.gb-foot [role=status]{flex:1 1 200px;min-width:0;font-size:13px;color:var(--st-failed);overflow-wrap:anywhere}.gb-foot [role=status]:empty{flex:0 0 0}
.gb-foot button{min-height:36px}
.gb-lines{display:grid;gap:4px;font-size:13px;color:var(--dim)}.gb-lines[hidden]{display:none}.gb-lines p{margin:0;overflow-wrap:anywhere}
.cr-step-back{margin:-6px 2px 10px 32px}[dir=rtl] .cr-step-back{margin:-6px 32px 10px 2px}
`;
(() => { const s = document.createElement('style'); s.id = 'go-back-css'; s.textContent = GO_BACK_CSS; document.head.append(s); })();

// Returns: whether step node of run view v can be gone back to.
const gbCan = (v, node) => !!((((v || {}).back || {}).steps || {})[node] || []).length;

// Opens run rid, beside the chat of the conversation it is in, or on its own page.
function gbShow(rid){
  if (typeof view !== 'undefined' && view.kind === 'planner' && crConvs.has(view.id)) crOpenPanel(view.id, 'workflow', rid);
  else open('entryrun', rid);
}

// Fills box with where run view v went back from and which attempts went back in it (v.back), hidden when neither.
function gbLines(box, v){
  const b = v.back || {}, rows = [];
  const line = (words, rid, part, act) => { const p = el('p', null, words), x = el('button', 'link small', act); x.type = 'button'; x.dataset.part = part; x.dataset.run = rid;
    x.onclick = () => gbShow(rid); p.append(' ', x); rows.push(p); };
  if (b.from && b.from.take) line(T('“{step}” goes on with {name}’s work, instead of what an earlier attempt took.', {step: b.from.name, name: b.from.take}), b.from.run_id, 'go-back-from', T('Open that attempt'));
  else if (b.from) {
    line(T('Goes on from “{step}” of an earlier attempt.', {step: b.from.name}) + (b.from.note ? ' ' + T('You said: “{note}”.', {note: b.from.note}) : ''), b.from.run_id, 'go-back-from', T('Open that attempt'));
    if ((b.from.left_out || []).length) rows.push(el('p', null, T('These folders started empty: {folders}.', {folders: b.from.left_out.join(', ')})));
  }
  for (const a of b.attempts || []) line(a.take ? T('You took {name}’s work for “{step}” instead.', {step: a.name, name: a.take}) : T('You tried another way from “{step}”.', {step: a.name}) + (a.note ? ' ' + T('You said: “{note}”.', {note: a.note}) : ''), a.run_id, 'go-back-attempt', T('Open the new attempt'));
  const key = JSON.stringify([b.from, b.attempts]); if (box.dataset.key === key) return;
  box.dataset.key = key; box.hidden = !rows.length; box.textContent = ''; box.append(...rows);
}

// Returns: the button "Go back to here" for step node of run rid; started(out) as gbOpen.
function gbButton(rid, node, cls, started){
  const b = el('button', cls || 'link small', T('Go back to here')); b.type = 'button'; b.dataset.part = 'go-back'; b.dataset.node = node; b.dataset.key = 'back:' + node;
  b.title = T('Try another way from this step, and keep the work before it');
  b.onclick = () => gbOpen(rid, node, 0, started); return b;
}

// Opens the dialog for step node of run rid, the visit-th time it ran (0: the last). started({run_id, words}) is
// called once the new attempt has begun. take: the attempt at a step two agents tried whose work goes on
// instead (page/race.js), which nobody tries again.
async function gbOpen(rid, node, visit, started, take = ''){
  const old = document.getElementById('go-back'); if (old) { old.close(); old.remove(); }
  const dlg = el('dialog', 'gb-dialog'); dlg.id = 'go-back'; dlg.dataset.part = 'go-back-dialog'; dlg.setAttribute('aria-labelledby', 'go-back-title');
  const head = el('div', 'gb-head'), h = el('h2', null, T('Go back to a step')), body = el('div', 'gb-body'), foot = el('div', 'gb-foot');
  h.id = 'go-back-title'; head.append(h); dlg.append(head, body, foot);
  const said = el('span'); said.setAttribute('role', 'status'); said.dataset.part = 'go-back-said';
  const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.dataset.part = 'go-back-cancel'; cancel.onclick = () => dlg.close();
  const go = el('button', 'primary', T('Start from here')); go.type = 'button'; go.dataset.part = 'go-back-start'; go.disabled = true;
  foot.append(said, cancel, go);
  dlg.addEventListener('close', () => dlg.remove());
  dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg); dlg.showModal();
  // One press starts one attempt, also when its answer is lost and it is pressed again.
  let at = {node, visit}, note = '', model = '', ask = 0, press = crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random();
  const list = (title, part, names, none) => { const d = el('div', 'gb-list'); d.dataset.part = part; d.append(el('h3', null, title));
    if (names.length) { const ul = el('ul'); for (const n of names) ul.append(el('li', null, n)); d.append(ul); } else d.append(el('p', 'dim', none)); return d; };
  const field = (label, x) => { const l = el('label', 'gb-field'); l.append(el('span', null, label), x); return l; };
  const draw = async () => {
    const mine = ++ask; go.disabled = true; said.textContent = ''; body.textContent = ''; body.append(uiWorkingLine('p', T('Reading what was kept of that step…')));
    const out = await api('/api/entry-runs/' + encodeURIComponent(rid) + '/back?step=' + encodeURIComponent(at.node) + '&visit=' + (at.visit || 0) + (take ? '&take=' + take : '')).catch(e => reachError(e));
    if (mine !== ask || !dlg.isConnected) return;
    body.textContent = '';
    if (!out || out.error) { const p = el('p', null, sentence((out && out.error) || T('It cannot be read now.'))); p.dataset.part = 'go-back-why'; body.append(p); go.hidden = true; cancel.textContent = T('Close'); return; }
    go.hidden = false; cancel.textContent = T('Cancel'); at.visit = out.visit;
    h.textContent = out.take ? T('Take {name}’s work instead', {name: out.take.name}) : T('Go back to “{step}”', {step: out.step.name});
    body.append(el('p', null, out.take ? T('In a new attempt, “{step}” goes on with {name}’s work instead of {other}’s. Neither tries it again; what follows the step is done again. This run and what it made stay as they are.', {step: out.step.name, name: out.take.name, other: out.take.other})
      : T('A new attempt starts with everything as it was when this step began. This run and what it made stay as they are.')));
    if (out.visits.length > 1 && !take) {
      const s = el('select'); s.dataset.part = 'go-back-visit';
      for (const x of out.visits) { const o = el('option', null, x.at ? T('Time {n}, done at {time}', {n: x.n, time: paTime(crSecs(x.at))}) : T('Time {n}', {n: x.n})); o.value = String(x.n); s.append(o); }
      s.value = String(out.visit); s.onchange = () => { at.visit = Number(s.value); draw(); };
      body.append(field(T('It ran more than once. Go back to'), s));
    }
    const two = el('div', 'gb-two');
    two.append(list(T('Kept as it is'), 'go-back-kept', out.kept, T('Nothing: no step was done before it.')), list(T('Done again'), 'go-back-again', out.again, T('Nothing: no step follows it.')));
    body.append(two);
    if (out.note) { const t = el('textarea'); t.rows = 2; t.maxLength = 2000; t.value = note; t.dataset.part = 'go-back-note'; t.placeholder = T('For example: use SQLite instead');
      t.oninput = () => { note = t.value; }; body.append(field(T('What to do differently (optional)'), t)); }
    if (out.model && out.models.length) {
      const s = el('select'); s.dataset.part = 'go-back-model';
      const same = el('option', null, out.model_now ? T('The same: {model}', {model: out.model_now}) : T('The same as before')); same.value = ''; s.append(same);
      const groups = new Map(); for (const m of out.models) { if (!groups.has(m.on)) { const g = el('optgroup'); g.label = m.on; groups.set(m.on, g); s.append(g); } const o = el('option', null, m.name); o.value = m.ref; groups.get(m.on).append(o); }
      s.value = out.models.some(m => m.ref === model) ? model : ''; s.onchange = () => { model = s.value; }; body.append(field(T('Model for this step'), s));
    }
    if (out.good.length) { const ul = el('ul', 'gb-good'); ul.dataset.part = 'go-back-good'; for (const x of out.good) ul.append(el('li', null, x)); body.append(ul); }
    if (out.wider.length && !take) { const w = el('div', 'gb-wider'); for (const x of out.wider) { const b = el('button', 'link small', x.words); b.type = 'button'; b.dataset.part = 'go-back-wider'; b.dataset.node = x.step;
      b.onclick = () => { at = {node: x.step, visit: x.visit}; draw(); }; w.append(b); } body.append(w); }
    go.disabled = false;
    const first = body.querySelector('textarea,select') || go; first.focus({preventScroll: true});
  };
  go.onclick = async () => {
    go.disabled = true; said.textContent = '';
    const out = await post('/api/entry-runs/' + encodeURIComponent(rid) + '/back', {step: at.node, visit: at.visit, note: note.trim(), model, ...(take ? {take} : {}), request_id: press}).catch(e => reachError(e));
    if (!out || out.error) { said.textContent = sentence((out && out.error) || T('Not sent.')); go.disabled = false; return; }
    dlg.close();
    // In a conversation it is the next run there; a run with no conversation has a page of its own.
    if (typeof wsEarlier === 'function') wsEarlier(null);
    rcFollow(out); if (started) started(out);
  };
  draw();
}
