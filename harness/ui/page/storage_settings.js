// harness/ui/page/storage_settings.js
// Purpose: Settings, System, Storage: the Library's use (with Haskap's workspaces and its other
//   data) and its optional limit in GB, saved when the field changes; and "Ask when a file with
//   the same name is uploaded" (harness.ui.uploads), on by default.
// Used by: page/system_settings.js drawSystemSettings.

async function drawStorageSettings(page){
  const data = await api('/api/library/storage').catch(e => ({error: String(e)}));
  const card = setCard('Storage', null, 'storage-settings');
  page.append(card);
  if (data.error) { card.append(setRow(null, null, el('p', 'problem', 'Could not load storage use: ' + data.error))); return; }
  const summary = el('span'); summary.id = 'storage-summary';
  const spaces = el('span'); spaces.id = 'storage-workspaces';
  const other = el('span'); other.id = 'storage-other';
  const open = el('a', null, 'Open Library'); open.href = '#library';
  const desc = el('span'); desc.append(summary, ' · ', spaces, ' · ', other, ' · ', open);
  const paint = () => {
    const limit = Number(data.limit_gb || 0);
    summary.textContent = limit ? `${libraryBytes(data.used)} used of ${libraryBytes(limit * 1024 ** 3)}`
      : `${libraryBytes(data.used)} used · no limit`;
    spaces.textContent = `Haskap’s workspaces ${libraryBytes(data.haskap_workspaces || 0)}`;
    spaces.title = 'The files Haskap keeps for its own work, one folder per conversation. They count toward the limit when Haskap writes there.';
    other.textContent = `Haskap’s other data ${libraryBytes(data.other_haskap_data)}`;
  };
  paint();
  const input = el('input'); input.type = 'number'; input.id = 'storage-limit-gb'; input.min = '0'; input.step = 'any';
  input.placeholder = 'none'; input.value = data.limit_gb ? String(data.limit_gb) : ''; input.className = 'set-num';
  input.setAttribute('aria-label', 'Library storage limit in GB');
  const field = el('label', 'set-field'); field.htmlFor = input.id;
  field.append(el('span', 'set-unit', 'Limit'), input, el('span', 'set-unit', 'GB'));
  const status = setStatus('storage-status');
  input.onchange = async () => {
    if (!input.checkValidity()) { status.textContent = 'Enter a positive number of GB, or leave it empty for no limit.'; return; }
    input.disabled = true; status.textContent = 'Saving…';
    const out = await post('/api/library/storage', {limit_gb: Number(input.value || 0)}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) { data.limit_gb = Number(input.value || 0); paint(); status.textContent = 'Storage limit saved.'; }
    else status.textContent = 'Not saved: ' + (out.error || 'try again.');
    input.disabled = false;
  };
  const row = setRow('Library', desc, field, status);
  row.dataset.part = 'storage-row';
  row.title = data.note || 'Haskap checks at write and hand-off boundaries; one large command write can briefly overshoot.';
  card.append(row);
  // Uploads whose name is already in the Library (harness.ui.uploads): asked about, or kept under
  // the next free number and said in the corner notification.
  const up = await api('/api/uploads/settings').catch(() => ({ask_same_name: true}));
  const said = setStatus('same-name-status');
  const sameSays = setSays({true: 'When an upload’s name is already in your Library, Haskap asks whether to keep both or replace.',
    false: 'When an upload’s name is already in your Library, Haskap keeps both as “name (1)” and tells you in the corner.'}, up.ask_same_name !== false);
  const sw = setSwitch(up.ask_same_name !== false, 'Ask when a file with the same name is uploaded', async on => {
    said.textContent = 'Saving…';
    const out = await post('/api/uploads/settings', {ask_same_name: on}).catch(e => ({error: String(e)}));
    if (out.error) { said.textContent = 'Not saved: ' + out.error; return false; }
    said.textContent = 'Saved.'; sameSays.say(on);
    return true;
  }, 'same-name-switch');
  const upRow = setRow('Files with the same name', sameSays, sw, said);
  upRow.dataset.part = 'same-name-row';
  card.append(upRow);
}
