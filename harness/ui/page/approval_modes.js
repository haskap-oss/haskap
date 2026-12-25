// harness/ui/page/approval_modes.js
// Purpose: The owner's approval mode, one setting for every run, as the composer's approval chip
//   shows it (page/composer.js draws the chip by the send button): reads and saves the mode, tells
//   every chip on the page when it changes, and fills the chip's pop-up (a small "Approval"
//   heading, then one row per mode: its icon, its name, one line for runs and one for the agents in
//   chats, the default noted, a tick on the current one; under them, that it is one setting for all
//   chats and runs). When a change applies and the rules no mode changes (R3 always
//   asks; a GitHub project is always yours to approve) are in Help (#help/approval-mode) and
//   docs/guides/entries.md, not in the pop-up. This is the one place the mode is chosen.
// Used by: page/composer.js (window.HaskapApprovalMode); reads GET /api/approval-mode and saves
//   with POST /api/approval-mode {mode} (harness.ui.entries_routes,
//   harness.runtime.approval_settings). The mode is applied by the server when a run's person
//   step is reached, after the checks it follows have finished (harness.host.apply
//   mode_decision: the mode in force then, once per visit), and when something happens in a chat
//   (harness.haskap_agents.acting), never by this page.

window.HaskapApprovalMode = (() => {
  // Each mode's short label on the chip, and its icon (24-unit paths, drawn as strokes).
  const SHORT = {ask: T('Ask'), auto_checks: T('Checks pass'), full_auto: T('Full auto')};
  const ICON = {
    // A speech bubble with a question: Haskap asks you.
    ask: ['M5 4h14a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-8l-5 4v-4H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Z',
      'M10 8.3a2 2 0 1 1 2.9 1.8c-.6.3-.9.7-.9 1.3', 'M12 13.6v.1'],
    // A shield with a tick: approved when the checks pass.
    auto_checks: ['M12 3l7 3v5c0 4.4-2.9 8.1-7 10-4.1-1.9-7-5.6-7-10V6l7-3Z', 'M9 12l2 2 4-4'],
    // A lightning bolt: approved for you.
    full_auto: ['M13 3L5 13.5h6L10 21l8-10.5h-6L13 3Z'],
  };
  let view = null, reading = null;
  const watchers = new Set();
  const tell = () => { for (const f of watchers) { try { f(view); } catch (e) { console.error(e); } } };
  const get = p => (typeof api === 'function' ? api(p)
    : fetch(p, {credentials: 'same-origin'}).then(r => (r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status)))));
  const put = (p, b) => (typeof post === 'function' ? post(p, b)
    : fetch(p, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)})
      .then(r => r.json()));

  // Reads the mode (once, unless force), and tells the watchers. Returns the view or null.
  // A read that failed is not tried again for a while, unless forced.
  let failedAt = 0;
  function read(force) {
    if (view && !force) return Promise.resolve(view);
    if (!force && Date.now() - failedAt < 15000) return Promise.resolve(view);
    if (!reading) {
      reading = get('/api/approval-mode').then(v => { if (v && v.mode) { view = v; tell(); } else failedAt = Date.now(); return view; })
        .catch(() => { failedAt = Date.now(); return view; }).finally(() => { reading = null; });
    }
    return reading;
  }
  // Saves mode. Returns the server's answer ({ok, settings} or {error}).
  async function save(mode) {
    const out = await put('/api/approval-mode', {mode}).catch(e => ({error: typeof reachError === 'function' ? reachError(e).error : T('Not saved.')}));
    if (out && out.ok && out.settings) { view = out.settings; tell(); }
    return out || {error: T('Not saved.')};
  }
  // The mode's name, from the view.
  const nameOf = (v, id) => ((v && v.modes || []).find(m => m.id === id) || {}).name || SHORT[id] || id;

  // Fills holder (the chip's pop-up): the heading, then one row per mode; choosing one saves it at
  // once. icon(paths) draws an icon; focus is put on the current mode. Returns nothing.
  function fill(holder, icon) {
    const make = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
    const v = view || {modes: []};
    holder.textContent = '';
    const head = make('div', 'cmp-apm-head', T('Approval')); head.dataset.part = 'composer-approval-head';
    holder.append(head);
    if (v.problem) holder.append(make('p', 'problem', v.problem));
    const list = make('div', 'cmp-apm-list'); list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', T('Approval mode'));
    list.dataset.part = 'composer-approval-modes';
    const said = make('p', 'cmp-apm-said'); said.setAttribute('role', 'status'); said.dataset.part = 'composer-approval-said';
    const opts = [];
    const mark = id => { for (const o of opts) { const on = o.dataset.mode === id; o.setAttribute('aria-selected', String(on)); } };
    for (const m of v.modes || []) {
      const o = make('button', 'cmp-apm-opt'); o.type = 'button'; o.setAttribute('role', 'option'); o.dataset.mode = m.id;
      o.tabIndex = m.id === v.mode ? 0 : -1;
      const words = make('span', 'cmp-apm-words');
      const name = make('b', null, m.name); words.append(name);
      if (m.id === v.default) words.append(make('span', 'cmp-apm-default', ' ' + T('(default)')));
      words.append(make('small', null, m.text));
      // What it does to the agents in chats (approval_settings.CHATS).
      if (m.chats) { const c = make('small', 'cmp-apm-chats', m.chats); c.dataset.part = 'composer-approval-chats'; words.append(c); }
      const tick = icon(['M5 12.5l4.5 4.5L19 7.5'], 'cmp-apm-tick');
      o.append(icon(ICON[m.id] || ICON.ask, 'cmp-apm-icon'), words, tick);
      o.onclick = async () => {
        if (o.getAttribute('aria-selected') === 'true') { said.textContent = T('Already chosen: {name}.', {name: m.name}); return; }
        for (const x of opts) x.disabled = true;
        said.textContent = T('Saving…');
        const out = await save(m.id);
        for (const x of opts) x.disabled = false;
        if (out.ok) { mark(m.id); said.textContent = T('Saved: {name}.', {name: m.name}); }
        else said.textContent = out.error || T('Not saved.');
        o.focus();
      };
      opts.push(o); list.append(o);
    }
    mark(v.mode);
    // Arrows, Home and End move between the modes; Enter or Space chooses (the button's own);
    // Escape closes (page/composer.js).
    list.addEventListener('keydown', e => {
      const i = opts.indexOf(document.activeElement); if (i < 0) return;
      const to = e.key === 'ArrowDown' ? (i + 1) % opts.length : e.key === 'ArrowUp' ? (i - 1 + opts.length) % opts.length
        : e.key === 'Home' ? 0 : e.key === 'End' ? opts.length - 1 : -1;
      if (to < 0) return;
      e.preventDefault(); for (const o of opts) o.tabIndex = -1; opts[to].tabIndex = 0; opts[to].focus();
    });
    holder.append(list, said);
    // It is one setting, for every chat and run (approval_settings.SCOPE).
    if (v.scope) { const note = make('p', 'cmp-apm-note', v.scope); note.dataset.part = 'composer-approval-scope'; holder.append(note); }
    // What asks whatever the mode (approval_settings.ALWAYS_ASKS), said where the mode is chosen.
    if (v.always_asks) { const note = make('p', 'cmp-apm-note', v.always_asks); note.dataset.part = 'composer-approval-always'; holder.append(note); }
    const first = opts.find(o => o.tabIndex === 0) || opts[0];
    if (first) setTimeout(() => first.focus(), 0);
  }

  return {SHORT, ICON, read, save, fill, nameOf, now: () => view,
    watch(f) { watchers.add(f); return () => watchers.delete(f); }};
})();
