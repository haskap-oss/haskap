// harness/ui/page/storage_settings.js
// Purpose: Show Library storage use and edit its optional limit in Settings, System.
// Used by: page/system_settings.js drawSystemSettings.

const STORAGE_SETTINGS_CSS = `
#storage-settings{min-height:0;gap:8px}#storage-settings .storage-summary-line{display:flex;align-items:center;gap:12px;flex-wrap:wrap}#storage-summary{margin:0;white-space:nowrap}#storage-settings .storage-bar{height:3px;flex:1 1 100px;max-width:240px;border-radius:2px;background:var(--panel);overflow:hidden}#storage-settings .storage-bar span{display:block;height:100%;background:var(--accent)}#storage-other,#storage-note{margin:0}#storage-settings .storage-limit-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}#storage-settings .storage-input{display:flex;align-items:center;gap:6px}#storage-limit-gb{width:110px;min-width:0}#storage-settings .storage-input span{color:var(--dim)}#storage-status{margin:0}
`;
(() => { const s = document.createElement('style'); s.id = 'storage-settings-css'; s.textContent = STORAGE_SETTINGS_CSS; document.head.append(s); })();

async function drawStorageSettings(page){
  const data = await api('/api/library/storage').catch(e => ({error: String(e)}));
  const card = el('section', 'pcard'); card.id = 'storage-settings';
  card.append(el('h3', null, 'Library storage'));
  if (data.error) { card.append(el('p', 'problem', 'Could not load storage use: ' + data.error)); page.append(card); return; }
  const line = el('div', 'storage-summary-line'), summary = el('p', null); summary.id = 'storage-summary';
  const bar = el('div', 'storage-bar'), fill = el('span'); bar.setAttribute('role', 'meter'); bar.setAttribute('aria-label', 'Library storage used'); bar.append(fill);
  const other = el('p', 'hint'); other.id = 'storage-other';
  const paint = () => {
    const limit = Number(data.limit_gb || 0);
    summary.textContent = limit ? `${libraryBytes(data.used)} used of ${libraryBytes(limit * 1024 ** 3)}`
      : `${libraryBytes(data.used)} used · no limit`;
    fill.style.width = limit ? Math.min(100, data.used / (limit * 1024 ** 3) * 100) + '%' : '0%';
    other.textContent = `Other Haskap data ${libraryBytes(data.other_haskap_data)} · counts Library items only`;
  };
  paint(); line.append(summary, bar); card.append(line, other);
  const open = el('a', 'small', 'Open Library'); open.href = '#library'; card.append(open);
  const row = el('div', 'storage-limit-row'), inputWrap = el('label', 'storage-input');
  inputWrap.htmlFor = 'storage-limit-gb'; inputWrap.append(el('span', 'sr-only', 'Storage limit in GB'));
  const input = el('input'); input.type = 'number'; input.id = 'storage-limit-gb'; input.min = '0'; input.step = 'any';
  input.placeholder = 'No limit'; input.value = data.limit_gb ? String(data.limit_gb) : '';
  const save = el('button', null, 'Save'); save.type = 'button'; save.id = 'storage-save';
  inputWrap.append(input, el('span', null, 'GB')); row.append(inputWrap, save);
  const status = el('p', 'aprof-status'); status.id = 'storage-status'; status.setAttribute('role', 'status'); row.append(status);
  save.onclick = async () => {
    if (!input.checkValidity()) { status.textContent = 'Enter a positive number of GB, or leave it empty for no limit.'; return; }
    save.disabled = true; status.textContent = 'Saving…';
    const out = await post('/api/library/storage', {limit_gb: Number(input.value || 0)}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) { data.limit_gb = Number(input.value || 0); paint(); status.textContent = 'Storage limit saved.'; }
    else status.textContent = 'Not saved: ' + (out.error || 'try again.');
    save.disabled = false;
  };
  const note = el('p', 'hint'); note.id = 'storage-note'; note.textContent = data.note || '';
  card.append(row, note); page.append(card);
}
