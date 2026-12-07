// harness/ui/page/language.js
// Purpose: Settings, System, Language (harness/runtime/language.py, GET/POST /api/language): the
//   language Haskap's agents answer in and voice input listens for. Automatic follows this
//   browser's language; the line under the menu says the one in force and what it covers. The
//   menu groups the languages Haskap's page is shown in apart from those only its agents speak.
//   Choosing a language whose calls need voices Kokoro has none for (German, Korean, Arabic,
//   Indonesian: Supertonic's licence; Hebrew: the non-commercial word) offers them in a dialog;
//   then, when the page's own language changes, a dialog says Haskap restarts in it and the page
//   reloads by itself.
// Used by: index.html drawSystemSection.

// Returns: the Language card.
async function languageCard(){
  const card = setCard(T('Language'), null, 'settings-language');
  const d = await api('/api/language').catch(e => ({error: String(e)}));
  if (d.error) { card.append(setRow(T('Language'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return card; }
  const sel = el('select'); sel.id = 'language-choice'; sel.setAttribute('aria-label', T('Language'));
  const name = l => l.name === l.own ? l.name : l.own + ' (' + l.name + ')';
  const auto = el('option', null, T('Automatic')); auto.value = 'auto'; sel.append(auto);
  // (Haskap's page and its agents; then the languages only its agents speak.)
  for (const [label, page] of [[T('Haskap’s page and agents'), true], [T('Agents only (Haskap’s page stays in English)'), false]]) {
    const group = el('optgroup'); group.label = label;
    for (const l of (d.languages || []).filter(x => Boolean(x.page) === page)) { const o = el('option', null, name(l)); o.value = l.code; group.append(o); }
    if (group.children.length) sel.append(group);
  }
  sel.value = d.choice || 'auto';
  const status = setStatus('language-status');
  // (The line says the language in force, then what it covers.)
  const line = el('span'); line.dataset.part = 'language-says';
  const say = v => {
    const now = (d.languages || []).find(l => l.code === v.current) || {name: 'English', own: 'English'};
    line.textContent = (v.choice === 'auto' ? T('Automatic, from this browser: {language}.', {language: name(now)})
      : T('{language}.', {language: name(now)})) + ' '
      // (What it covers, in the page's words: harness.runtime.language COVERS / COVERS_PAGE.)
      + (v.page ? T('Haskap’s agents answer in it, voice input listens for it, and Haskap’s page and Help are shown in it. The docs are in English for now.')
        : T('Haskap’s agents answer in it, and voice input listens for it. Haskap’s own page, Help and docs are in English for now.'));
  };
  say(d);
  sel.onchange = async () => {
    status.textContent = T('Saving…');
    const r = await post('/api/language', {language: sel.value}).catch(e => ({error: String(e)}));
    if (r.error) { status.textContent = T('Not saved: {error}', {error: r.error}); sel.value = d.choice || 'auto'; return; }
    // (The page itself is shown in the new language, or in English again: drawn anew.)
    const redraw = r.current !== d.current && (r.page || d.page);
    Object.assign(d, r); say(d);
    const now = (d.languages || []).find(l => l.code === d.current) || {name: 'English', own: 'English'};
    status.textContent = d.page || d.current === 'en' ? T('Saved.')
      : T('Saved. Haskap’s page isn’t translated into {language} yet, so it stays in English; its agents answer in it.', {language: name(now)});
    await languageVoices(d.current);
    if (redraw) languageRestart(name(now));
  };
  const f = el('div', 'set-field'); f.append(sel);
  const row = setRow(T('Language'), line, f, status); row.dataset.part = 'language-row';
  card.append(row);
  return card;
}

// Returns: a modal dialog with heading, its parts and its buttons, opened (closed and removed by
//   its buttons, or Escape).
function languageDialog(heading, parts, buttons){
  const dlg = el('dialog', 'lang-dialog'); dlg.dataset.part = 'language-dialog';
  const h = el('h2', 'set-t', heading); h.id = 'language-dialog-title'; dlg.setAttribute('aria-labelledby', h.id);
  const foot = el('div', 'lang-actions'); foot.append(...buttons);
  dlg.append(h, ...parts, foot);
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg); dlg.showModal();
  return dlg;
}

// Offers, in a dialog, the call voices language ``code`` needs when they are not here yet
//   (German, Korean, Arabic, Indonesian: Supertonic, its licence to accept; Hebrew: its voice,
//   with the person's word that their use is non-commercial). Returns once it is closed (at once
//   when nothing is needed); a download goes on after it closes.
async function languageVoices(code){
  const supertonic = ['de', 'ko', 'ar', 'id'].includes(code), hebrew = code === 'he';
  if (!supertonic && !hebrew) return;
  const v = await api('/api/voice/voices').catch(() => null);
  const st = v && (hebrew ? v.hebrew : v.supertonic);
  if (!st || ['ready', 'installing', 'not_pinned'].includes(st.state)) return;
  const row = hebrew ? (typeof voiceHebrewRow === 'function' ? voiceHebrewRow({lang: 'he'}) : null)
    : (typeof voiceSupertonicRow === 'function' ? voiceSupertonicRow({lang: code}) : null);
  if (!row) return;
  await new Promise(done => {
    const next = el('button', 'primary', T('Continue')); next.type = 'button';
    const dlg = languageDialog(T('Voices for calls'), [row], [next]);
    next.onclick = () => dlg.close();
    dlg.addEventListener('close', done);
  });
}

// Says, in a dialog, that Haskap restarts to show its page in ``language``, then reloads it.
function languageRestart(language){
  const wait = el('p', 'set-d', T('Haskap restarts to show its page in {language}. Nothing you were doing is lost.', {language}));
  wait.setAttribute('role', 'status');
  languageDialog(T('Restarting Haskap in {language}…', {language}), [wait], []);
  setTimeout(() => location.reload(), 1500);
}
