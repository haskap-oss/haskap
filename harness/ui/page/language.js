// harness/ui/page/language.js
// Purpose: Settings, System, Language (harness/runtime/language.py, GET/POST /api/language): the
//   language Haskap's agents answer in and voice input listens for. Automatic follows this
//   browser's language; the line under the menu says the one in force and what it covers.
// Used by: index.html drawSystemSection.

// Returns: the Language card.
async function languageCard(){
  const card = setCard('Language', null, 'settings-language');
  const d = await api('/api/language').catch(e => ({error: String(e)}));
  if (d.error) { card.append(setRow('Language', null, el('p', 'problem', 'Could not load this setting: ' + d.error))); return card; }
  const sel = el('select'); sel.id = 'language-choice'; sel.setAttribute('aria-label', 'Language');
  const name = l => l.name === l.own ? l.name : l.own + ' (' + l.name + ')';
  const auto = el('option', null, 'Automatic'); auto.value = 'auto'; sel.append(auto);
  for (const l of d.languages || []) { const o = el('option', null, name(l)); o.value = l.code; sel.append(o); }
  sel.value = d.choice || 'auto';
  const status = setStatus('language-status');
  // (The line says the language in force, then what it covers.)
  const line = el('span'); line.dataset.part = 'language-says';
  const say = v => {
    const now = (d.languages || []).find(l => l.code === v.current) || {name: 'English', own: 'English'};
    line.textContent = (v.choice === 'auto' ? 'Automatic, from this browser: ' : '') + name(now) + '. ' + (v.covers || '');
  };
  say(d);
  sel.onchange = async () => {
    status.textContent = 'Saving…';
    const r = await post('/api/language', {language: sel.value}).catch(e => ({error: String(e)}));
    if (r.error) { status.textContent = 'Not saved: ' + r.error; sel.value = d.choice || 'auto'; return; }
    Object.assign(d, r); say(d); status.textContent = 'Saved.';
  };
  const f = el('div', 'set-field'); f.append(sel);
  const row = setRow('Language', line, f, status); row.dataset.part = 'language-row';
  card.append(row);
  return card;
}
