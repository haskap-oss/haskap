// harness/ui/page/language.js
// Purpose: Settings, System, Language (harness/runtime/language.py, GET/POST /api/language): the
//   language Haskap's agents answer in and voice input listens for. Automatic follows this
//   browser's language; the line under the menu says the one in force and what it covers. With
//   German or Korean in force, their call voices (Supertonic, a licence to accept) are offered under it.
// Used by: index.html drawSystemSection.

// Returns: the Language card.
async function languageCard(){
  const card = setCard(T('Language'), null, 'settings-language');
  const d = await api('/api/language').catch(e => ({error: String(e)}));
  if (d.error) { card.append(setRow(T('Language'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return card; }
  const sel = el('select'); sel.id = 'language-choice'; sel.setAttribute('aria-label', T('Language'));
  const name = l => l.name === l.own ? l.name : l.own + ' (' + l.name + ')';
  const auto = el('option', null, T('Automatic')); auto.value = 'auto'; sel.append(auto);
  for (const l of d.languages || []) { const o = el('option', null, name(l)); o.value = l.code; sel.append(o); }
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
    Object.assign(d, r); say(d); status.textContent = T('Saved.');
    if (redraw) location.reload();
  };
  const f = el('div', 'set-field'); f.append(sel);
  const row = setRow(T('Language'), line, f, status); row.dataset.part = 'language-row';
  card.append(row);
  // German or Korean in force: calls in it need Supertonic's voices, whose licence is accepted
  // here (page/voice_settings.js; it hides itself where none are pinned).
  if ((d.current === 'de' || d.current === 'ko') && typeof voiceSupertonicRow === 'function') card.append(voiceSupertonicRow({lang: d.current}));
  return card;
}
