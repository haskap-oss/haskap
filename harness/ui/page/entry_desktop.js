// harness/ui/page/entry_desktop.js
// Purpose: What an entry offers on the person's own desktop (a key that works in every window, an icon, a meter for a
//   status bar), in its Setup: a row each, off until Turn on. A row that is on shows its choices, how it stands
//   (with the wait's arcs while it waits for something, read again until it came) and what the person
//   adds to a file themselves, with a copy button. What the rows are and say is the entry's own
//   (harness/entries/desktop_helpers.py).
// Used by: page/entry_setup.js (drawEntrySetup, Optional features); tests/ui/test_entry_desktop_ui.py.

const ENTRY_DESKTOP_CSS = `
.ed-more{display:grid;gap:10px;min-width:0;padding:2px 0 6px}
.ed-more label.ed-pick{display:grid;gap:4px;font-size:13px;max-width:420px}
.ed-more select{width:100%}
.ed-keys{display:grid;gap:2px;border:0;margin:0;padding:0;min-width:0;font-size:13px}
.ed-keys legend{padding:0;margin-bottom:2px}
.ed-keys label{display:grid;grid-template-columns:auto 1fr;gap:8px;align-items:center;min-height:32px;overflow-wrap:anywhere}
.ed-code{display:grid;gap:4px;min-width:0}
.ed-code>div{display:flex;gap:8px;align-items:center;justify-content:space-between;font-size:13px}
.ed-code pre{max-height:220px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:12px;margin:0;padding:10px;
  border:1px solid var(--line-soft);border-radius:min(8px,var(--r-cap));direction:ltr;text-align:start}
`;
(() => { const st = document.createElement('style'); st.textContent = ENTRY_DESKTOP_CSS; document.head.append(st); })();

// Returns: the block of entry e's rows (its Setup's "desktop"), which reads itself again while a row waits, or for a
// while after a change, for as long as it is on the page.
function entryDesktopGroup(e, rows){
  const url = '/api/entries/' + encodeURIComponent(e.id) + '/desktop';
  const g = el('div', 'es-group'); g.dataset.part = 'entry-desktop';
  const list = el('div'); list.style.minWidth = '0';
  g.append(el('h6', null, T('On your desktop')), list);
  let shown = '', asks = 0, until = 0, held = '';
  const draw = now => {
    const text = JSON.stringify(now); if (text === shown) return;
    shown = text;
    // (The control that had the focus keeps it: the row is drawn anew. One that is off while it is sent has lost it.)
    const at = document.activeElement, mark = list.contains(at) ? at.dataset.ed : at === document.body ? held : '';
    held = '';
    list.replaceChildren(...now.map(r => entryDesktopRow(r, send)));
    if (mark) { const b = [...list.querySelectorAll('[data-ed]')].find(x => x.dataset.ed === mark); if (b) b.focus({preventScroll: true}); }
  };
  const again = (now, mine) => {
    if (mine !== asks || !(now.some(r => r.busy) || Date.now() < until)) return;
    setTimeout(async () => {
      // (The Setup takes its groups apart, so the list is asked whether it is still shown.)
      if (mine !== asks || !list.isConnected) return;
      let d; try { d = await api(url); } catch (_) { return; }
      if (mine === asks && d.desktop) { draw(d.desktop); again(d.desktop, mine); }
    }, 1000);
  };
  // Sends a change; it is drawn from the answer. Returns whether it was kept.
  const send = async (body, said) => {
    const mine = ++asks, at = document.activeElement; held = list.contains(at) ? at.dataset.ed : '';
    const d = await post(url, body).catch(x => ({error: String(x)}));
    if (!d || d.error) { said.textContent = (d && d.error) || T('Not saved: try again.'); shown = ''; return false; }
    // (A keyboard read or a screen found a moment later says so too.)
    until = Date.now() + 8000;
    draw(d.desktop || []); again(d.desktop || [], mine);
    return true;
  };
  draw(rows); setTimeout(() => again(rows, asks), 0);
  return g;
}

// Returns: one row r; send(body, said) changes it (said: where what went wrong is written).
function entryDesktopRow(r, send){
  const said = el('p', 'problem'); said.setAttribute('role', 'alert'); said.dataset.part = 'entry-desktop-said';
  const turn = esButton(r.on ? T('Turn off') : T('Turn on'), 'small', 'entry-desktop-turn');
  turn.setAttribute('aria-label', (r.on ? T('Turn off: {name}', {name: r.name}) : T('Turn on: {name}', {name: r.name}))); turn.dataset.ed = r.id + '|turn';
  turn.onclick = async () => { turn.disabled = true; await send({row: r.id, on: !r.on}, said); turn.disabled = false; };
  const box = esItem('entry-desktop-row', r.name, r.about, '', turn);
  box.dataset.row = r.id; box.dataset.on = r.on ? '1' : '0';
  const more = el('div', 'ed-more');
  if (r.busy || r.state || r.problem) {
    const p = el('p', r.problem ? 'problem' : 'es-sub'); p.setAttribute('role', 'status'); p.dataset.part = 'entry-desktop-state'; p.style.margin = '0';
    uiSay(p, r.problem || r.busy || r.state, !r.problem && !!r.busy); if (!r.problem && r.busy) uiInStep(p);
    more.append(p);
  }
  if ((r.choices || []).length) {
    const lab = el('label', 'ed-pick'), sel = el('select'); sel.dataset.part = 'entry-desktop-choice'; sel.dataset.ed = r.id + '|choice';
    for (const c of r.choices) { const o = el('option', null, c.name); o.value = c.id; o.selected = c.id === r.choice; sel.append(o); }
    sel.onchange = async () => { sel.disabled = true; if (!await send({row: r.id, choice: sel.value}, said)) sel.value = r.choice; sel.disabled = false; };
    lab.append(el('span', null, T('Which key')), sel); more.append(lab);
    const about = (r.choices.find(c => c.id === r.choice) || {}).about;
    if (about) { const p = el('p', 'es-sub', about); p.dataset.part = 'entry-desktop-choice-about'; more.append(p); }
  }
  if ((r.many || []).length) {
    const f = el('fieldset', 'ed-keys'); f.dataset.part = 'entry-desktop-many'; f.append(el('legend', null, r.many_name));
    for (const k of r.many) {
      const lab = el('label'), b = el('input'); b.type = 'checkbox'; b.checked = !!k.on; b.value = k.id; b.dataset.ed = r.id + '|' + k.id;
      b.onchange = () => send({row: r.id, many: [...f.querySelectorAll('input:checked')].map(x => x.value)}, said).then(ok => { if (!ok) b.checked = !b.checked; });
      lab.append(b, el('span', null, k.name)); f.append(lab);
    }
    more.append(f);
  }
  if ((r.buttons || []).length) {
    const acts = el('div', 'es-acts');
    for (const x of r.buttons) { const b = esButton(x.name, 'small', 'entry-desktop-button'); b.dataset.ed = r.id + '|b|' + x.id;
      b.onclick = async () => { b.disabled = true; await send({row: r.id, button: x.id}, said); b.disabled = false; }; acts.append(b); }
    more.append(acts);
  }
  if (r.notes) more.append(el('p', 'es-sub', r.notes));
  for (const c of r.code || []) {
    const d = el('div', 'ed-code'), top = el('div'), pre = el('pre', null, c.text);
    d.dataset.part = 'entry-desktop-code'; pre.tabIndex = 0; pre.setAttribute('aria-label', c.name); pre.dir = 'ltr';
    top.append(el('span', null, c.name), copyIcon(c.text)); d.append(top, pre); more.append(d);
  }
  more.append(said); box.append(more);
  return box;
}
