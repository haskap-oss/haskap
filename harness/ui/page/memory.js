// harness/ui/page/memory.js
// Purpose: Settings > Memory: project memory on or off (for this project and for new ones), what
//   guests in a planning chat are given, which kinds of fact are kept, and the project's memory:
//   every fact with where it came from, the code version it was true for and whether it is out
//   of date, each one editable and deletable, with Add a note. Also the switch on a Task Planner
//   conversation ("Use project memory here") and the start forms' "Don't use memory for this
//   run" box (memoryRunBox).
// Used by: index.html renderSettings (drawMemorySettings), page/catalog.js and page/plan.js
//   (memoryRunBox), page/new_planner.js (memoryConversationSwitch); reads GET /api/memory and
//   saves with POST /api/memory/... (harness.ui.memory_routes, harness.memory).

const MEMORY_CSS = `
.mem-facts{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.mem-fact{border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;background:var(--raised)}
.mem-fact[data-stale="1"]{border-style:dashed}
.mem-fact p{margin:0 0 4px}
.mem-fact small{display:block;color:var(--dim);font-size:12.5px}
.mem-fact .mem-tag{display:inline-block;font-size:12px;border:1px solid var(--line);border-radius:999px;padding:0 8px;margin-right:6px;color:var(--dim)}
.mem-fact .mem-tag.stale{color:var(--warn, #a15c00);border-color:currentColor}
.mem-fact .mem-actions{display:flex;gap:8px;margin-top:6px;flex-wrap:wrap}
.mem-fact textarea,.mem-add textarea{width:100%;min-height:3.2em;box-sizing:border-box}
.mem-kinds{display:grid;gap:4px;border:0;margin:0;padding:0}
.mem-run{display:flex;gap:8px;align-items:flex-start;margin:6px 0}
.mem-run small{display:block;color:var(--dim)}
`;
(() => { const s = document.createElement('style'); s.id = 'memory-css'; s.textContent = MEMORY_CSS; document.head.append(s); })();

// Settings > Memory.
async function drawMemorySettings(page, mine, _tab, project){
  const v = await api('/api/memory' + (project ? '?project=' + encodeURIComponent(project) : ''));
  if (mine !== renderSeq) return;
  const st = v.settings || {}, p = v.project || {};
  const status = el('p', 'dim'); status.setAttribute('role', 'status'); status.dataset.part = 'memory-status';
  const save = async (body, words) => {
    status.textContent = 'Saving…';
    const out = await post('/api/memory/settings', body).catch(e => reachError(e));
    status.textContent = out && out.ok ? words : ((out && out.error) || 'Not saved.');
    return out && out.ok;
  };
  const redraw = () => { page.textContent = ''; return drawMemorySettings(page, renderSeq, _tab, p.project); };

  // What it keeps, and who reads it.
  const about = el('section', 'pcard'); about.dataset.part = 'memory-about';
  about.append(el('h3', null, 'What Haskap remembers'),
    el('p', 'pnote', 'Only what Haskap checked itself in your runs (the test command that passed, how the project builds, protected paths, which checks passed or failed), your decisions on runs, and what you ask it to remember. Never what an agent says about itself.'),
    el('p', 'pnote', 'Only the Task Planner reads it, and it adds the facts each step needs to that step. Memory stays on this computer.'));
  page.append(about);

  // This project.
  const card = el('section', 'pcard'); card.dataset.part = 'memory-project';
  if (!p.project) {
    card.append(el('h3', null, 'This project'), el('p', 'dim', 'Choose a project first (the project picker at the top).'));
  } else {
    card.append(el('h3', null, 'Memory for ' + (p.name || p.project)));
    const lab = el('label', 'check'); const on = el('input'); on.type = 'checkbox'; on.checked = !!p.on;
    on.dataset.part = 'memory-project-on';
    lab.append(on, ' Use memory for this project');
    on.onchange = async () => { if (await save({project: p.project, on: on.checked}, on.checked ? 'Memory is on for this project.' : 'Memory is off for this project. Nothing is kept or given.')) redraw(); };
    card.append(lab);
    const facts = p.facts || [];
    const stale = facts.filter(f => f.stale).length;
    card.append(el('p', 'dim', facts.length ? facts.length + (facts.length === 1 ? ' fact' : ' facts') + (stale ? ', ' + stale + ' out of date (not given to anyone)' : '') + '.' : 'Nothing remembered yet. Finished runs on this project are read when you open this page.'));
    const list = el('ul', 'mem-facts'); list.dataset.part = 'memory-facts';
    for (const f of facts) list.append(memoryFactRow(f, redraw, status));
    card.append(list, memoryAddNote(p.project, redraw, status));
  }
  card.append(status);
  page.append(card);

  // For every project.
  const all = el('section', 'pcard'); all.dataset.part = 'memory-settings';
  all.append(el('h3', null, 'For every project'));
  const dl = el('label', 'check'); const dflt = el('input'); dflt.type = 'checkbox'; dflt.checked = !!st.default_on;
  dflt.dataset.part = 'memory-default-on';
  dl.append(dflt, ' Turn memory on for projects you have not chosen yet');
  dflt.onchange = () => save({default_on: dflt.checked}, 'Saved.');
  all.append(dl);
  const gf = el('fieldset', 'mem-kinds'); gf.append(el('legend', null, 'Guests in a planning chat (the Critic, the Reviewer) get'));
  for (const o of st.guest_options || []) {
    const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'memory-guests'; r.value = o.id;
    r.checked = o.id === st.guests; r.dataset.part = 'memory-guests-' + o.id;
    r.onchange = () => { if (r.checked) save({guests: o.id}, 'Saved.'); };
    lab.append(r, ' ' + o.name + (o.id === 'facts' ? ' (they start fresh on purpose)' : '')); gf.append(lab);
  }
  all.append(gf);
  const kf = el('fieldset', 'mem-kinds'); kf.append(el('legend', null, 'What is kept'));
  for (const k of st.kinds || []) {
    const lab = el('label', 'check'); const c = el('input'); c.type = 'checkbox'; c.checked = !!k.on; c.dataset.part = 'memory-kind-' + k.id;
    c.onchange = () => save({kinds: {[k.id]: c.checked}}, c.checked ? 'Kept from now on: ' + k.name.toLowerCase() + '.' : 'Not kept or given from now on: ' + k.name.toLowerCase() + '. What is already kept stays below until you delete it.');
    lab.append(c, ' ' + k.name); kf.append(lab);
  }
  all.append(kf);
  if (st.problem) all.append(el('div', 'problem', st.problem));
  const others = (v.projects || []).filter(x => x.project !== p.project);
  if (others.length) {
    all.append(el('p', 'pnote', 'Other projects with memory:'));
    const ul = el('ul');
    for (const x of others) {
      const b = el('button', 'link', x.name + ' (' + x.count + (x.on ? '' : ', off') + ')'); b.type = 'button';
      b.onclick = () => { page.textContent = ''; drawMemorySettings(page, renderSeq, _tab, x.project); };
      const li = el('li'); li.append(b); ul.append(li);
    }
    all.append(ul);
  }
  page.append(all);
}

// One fact: its text, its kind, where it came from, the code version, whether it is out of date
// (and which files changed), with Edit, Delete and, when out of date, Still true.
function memoryFactRow(f, redraw, status){
  const li = el('li', 'mem-fact'); li.dataset.part = 'memory-fact'; li.dataset.fact = f.ref; li.dataset.stale = f.stale ? '1' : '0';
  const tags = el('p');
  tags.append(el('span', 'mem-tag', f.kind_name));
  if (f.stale) tags.append(el('span', 'mem-tag stale', 'Out of date'));
  if (f.edited) tags.append(el('span', 'mem-tag', 'Edited by you'));
  if (!f.kept_now) tags.append(el('span', 'mem-tag', 'Not given now'));
  const text = el('p', null, f.text); text.dataset.part = 'memory-fact-text';
  const where = [f.source_words];
  if (f.code_version_short) where.push('code version ' + f.code_version_short);
  else where.push('no Git version');
  if ((f.files || []).length) where.push('files: ' + f.files.map(x => x.path).join(', '));
  const src = el('small', null, sentence(where.join('; ')));
  li.append(tags, text, src);
  if (f.stale) li.append(el('small', null, 'Changed since: ' + (f.stale.files || []).join(', ') + '.'));
  const acts = el('div', 'mem-actions');
  const edit = el('button', 'ghost small', 'Edit'); edit.type = 'button'; edit.dataset.part = 'memory-edit';
  const del = el('button', 'ghost small', 'Delete'); del.type = 'button'; del.dataset.part = 'memory-delete';
  acts.append(edit, del);
  if (f.stale) {
    const ok = el('button', 'ghost small', 'Still true'); ok.type = 'button'; ok.dataset.part = 'memory-confirm';
    ok.onclick = async () => { const out = await post('/api/memory/facts/' + f.id + '/confirm', {}).catch(e => reachError(e));
      if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not saved.'; };
    acts.append(ok);
  }
  edit.onclick = () => {
    const box = el('textarea'); box.value = f.text; box.dataset.part = 'memory-edit-text'; box.maxLength = 2000;
    const keep = el('button', 'primary small', 'Save'); keep.type = 'button'; keep.dataset.part = 'memory-edit-save';
    const cancel = el('button', 'ghost small', 'Cancel'); cancel.type = 'button';
    text.replaceWith(box); acts.replaceChildren(keep, cancel); box.focus();
    cancel.onclick = () => redraw();
    keep.onclick = async () => { const out = await post('/api/memory/facts/' + f.id, {text: box.value}).catch(e => reachError(e));
      if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not saved.'; };
  };
  del.onclick = async () => {
    if (!confirm('Delete this fact? Haskap will not give it to anyone again.')) return;
    const out = await post('/api/memory/facts/' + f.id + '/delete', {}).catch(e => reachError(e));
    if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not deleted.';
  };
  li.append(acts);
  return li;
}

// Add a note: something for Haskap to remember about the project, in your words.
function memoryAddNote(project, redraw, status){
  const box = el('div', 'mem-add'); box.dataset.part = 'memory-add';
  const lab = el('label'); lab.append(el('span', null, 'Add something to remember'));
  const t = el('textarea'); t.maxLength = 1000; t.dataset.part = 'memory-add-text'; t.placeholder = 'For example: we deploy with make ship.';
  lab.append(t);
  const go = el('button', 'ghost small', 'Remember this'); go.type = 'button'; go.dataset.part = 'memory-add-go';
  go.onclick = async () => {
    const out = await post('/api/memory/facts', {project, text: t.value}).catch(e => reachError(e));
    if (out && out.ok) redraw(); else status.textContent = (out && out.error) || 'Not saved.';
  };
  box.append(lab, go);
  return box;
}

// A start form's box: "Don't use memory for this run". info is the form's "memory" ({available,
// facts}); returns {box, off()} or null when memory has nothing to give here.
function memoryRunBox(info, part){
  if (!info || !info.available || !info.facts) return null;
  const lab = el('label', 'mem-run'); lab.dataset.part = part || 'memory-run';
  const c = el('input'); c.type = 'checkbox'; c.dataset.part = (part || 'memory-run') + '-off';
  const w = el('span');
  w.append(el('b', null, 'Don’t use memory for this run'),
    el('small', null, 'Haskap remembers ' + info.facts + (info.facts === 1 ? ' fact' : ' facts') + ' it can give this run. Tick this to give none, and keep nothing from it.'));
  lab.append(c, w);
  return {box: lab, off: () => c.checked};
}

// A Task Planner conversation's switch: use project memory here (on by default when the project
// has memory on). state is the view's memory_state.
function memoryConversationSwitch(cid, state){
  if (!state || !state.available) return null;
  const lab = el('label', 'mem-run'); lab.dataset.part = 'planner-memory';
  const c = el('input'); c.type = 'checkbox'; c.checked = !!state.on; c.dataset.part = 'planner-memory-on';
  const w = el('span');
  const words = () => state.on ? (state.given ? 'The Task Planner was given ' + state.given + (state.given === 1 ? ' fact' : ' facts') + ' from memory.' : 'Nothing remembered fits yet.') : 'Off here: nothing is given or kept.';
  const note = el('small', null, words());
  w.append(el('b', null, 'Use project memory here' + (state.project ? ' (' + state.project + ')' : '')), note);
  c.onchange = async () => {
    c.disabled = true;
    const out = await post('/api/agents/c/' + encodeURIComponent(cid) + '/memory', {use: c.checked}).catch(e => reachError(e));
    c.disabled = false;
    if (out && out.ok) { state.on = out.memory; note.textContent = words() + ' From the next message.'; }
    else { c.checked = !c.checked; note.textContent = (out && out.error) || 'Not saved.'; }
  };
  lab.append(c, w);
  return lab;
}
