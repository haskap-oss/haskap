// harness/ui/page/storage_settings.js
// Purpose: Settings, System, Storage: the Library's use (with Haskap's workspaces and its other
//   data) and its optional limit in GB, saved when the field changes; and "Ask when a file with
//   the same name is uploaded" (harness.ui.uploads), on by default.
// Used by: page/system_settings.js drawSystemSettings.

async function drawStorageSettings(page){
  const data = await api('/api/library/storage?counted=0').catch(e => ({error: String(e)}));
  const card = setCard(T('Storage'), null, 'storage-settings');
  page.append(card);
  if (data.error) { card.append(setRow(null, null, el('p', 'problem', T('Could not load storage use: {error}', {error: data.error})))); return; }
  const summary = el('span'); summary.id = 'storage-summary';
  const spaces = el('span'); spaces.id = 'storage-workspaces';
  const other = el('span'); other.id = 'storage-other';
  const open = el('a', null, T('Open Library')); open.href = '#library';
  const desc = el('span'); desc.append(summary, ' · ', spaces, ' · ', other, ' · ', open);
  const paint = () => {
    const limit = Number(data.limit_gb || 0);
    summary.textContent = limit ? T('{used} used of {limit}', {used: libraryBytes(data.used), limit: libraryBytes(limit * 1024 ** 3)})
      : T('{used} used · no limit', {used: libraryBytes(data.used)});
  };
  paint();
  spaces.title = T('The files Haskap keeps for its own work, one folder per conversation. They count toward the limit when Haskap writes there.');
  // (These take long to count: the page is there meanwhile, page/library.js libraryRest.)
  const sizes = (a, b, going) => { uiSay(spaces, T('Haskap’s workspaces {size}', {size: a}), going); uiSay(other, T('Haskap’s other data {size}', {size: b}), going); };
  libraryRest(d => sizes(libraryBytes(d.haskap_workspaces || 0), libraryBytes(d.other_haskap_data), false), () => sizes('…', '…', true),
    e => { spaces.textContent = ''; other.textContent = T('Could not load storage use: {error}', {error: e}); });
  const input = el('input'); input.type = 'number'; input.id = 'storage-limit-gb'; input.min = '0'; input.step = 'any';
  input.placeholder = T('none'); input.value = data.limit_gb ? String(data.limit_gb) : ''; input.className = 'set-num';
  input.setAttribute('aria-label', T('Library storage limit in GB'));
  const field = el('label', 'set-field'); field.htmlFor = input.id;
  field.append(el('span', 'set-unit', T('Limit')), input, el('span', 'set-unit', T('GB')));
  const status = setStatus('storage-status');
  input.onchange = async () => {
    if (!input.checkValidity()) { status.textContent = T('Enter a positive number of GB, or leave it empty for no limit.'); return; }
    input.disabled = true; uiSay(status, T('Saving…'));
    const out = await post('/api/library/storage', {limit_gb: Number(input.value || 0)}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) { data.limit_gb = Number(input.value || 0); paint(); setSaved(status, T('Storage limit saved.')); }
    else status.textContent = out.error ? T('Not saved: {error}', {error: out.error}) : T('Not saved: try again.');
    input.disabled = false;
  };
  const row = setRow(T('Library'), desc, field, status);
  row.dataset.part = 'storage-row';
  row.title = T('Haskap checks at write and hand-off boundaries; one large command write can briefly overshoot.');
  card.append(row);
  // Uploads whose name is already in the Library (harness.ui.uploads): asked about, or kept under
  // the next free number and said in the corner notification.
  const up = await api('/api/uploads/settings').catch(() => ({ask_same_name: true}));
  const said = setStatus('same-name-status');
  const sameSays = setSays({true: T('When an upload’s name is already in your Library, Haskap asks whether to keep both or replace.'),
    false: T('When an upload’s name is already in your Library, Haskap keeps both as “name (1)” and tells you in the corner.')}, up.ask_same_name !== false);
  const sw = setSwitch(up.ask_same_name !== false, T('Ask when a file with the same name is uploaded'), async on => {
    uiSay(said, T('Saving…'));
    const out = await post('/api/uploads/settings', {ask_same_name: on}).catch(e => ({error: String(e)}));
    if (out.error) { said.textContent = T('Not saved: {error}', {error: out.error}); return false; }
    setSaved(said, T('Saved: {name}.', {name: T('Files with the same name')})); sameSays.say(on);
    return true;
  }, 'same-name-switch');
  const upRow = setRow(T('Files with the same name'), sameSays, sw, said);
  upRow.dataset.part = 'same-name-row';
  card.append(upRow);
}
