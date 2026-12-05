// harness/ui/page/key_cap.js
// Purpose: Settings, Models: the spending cap for pay-per-use keys, a number of US dollars a day
//   (empty for no cap), saved when it changes; with what keys spent today. Haskap refuses a
//   request on a key that could pass it (harness.runtime.key_spend_cap); plans are never capped.
// Used by: index.html drawModelsSettings (keySpendCapRow) and openConnect (keySpendCapWords);
//   reads GET /api/key-spend-cap and saves with POST /api/key-spend-cap.

// The cap as last read: {usd_per_day, spent_today, problem}, or null before it is read.
let keySpendCap = null;

// Returns: the cap in words for a key's Connect pop-up ("$20 a day (change it in Models)").
function keySpendCapWords(){
  const c = keySpendCap; if (!c) return '';
  return c.usd_per_day == null ? T('None set (set one in Models)') : T('{amount} a day (change it in Models)', {amount: money(c.usd_per_day)});
}

// Returns: the row (its field saves at once; a refusal puts the saved value back and says why).
async function keySpendCapRow(){
  const c = await api('/api/key-spend-cap').catch(e => ({error: String(e)}));
  if (c.error) return setRow(T('Spending cap for pay-per-use keys'), null, el('p', 'problem', T('Could not load the spending cap: {error}', {error: c.error})));
  keySpendCap = c;
  const status = setStatus('key-cap-status');
  const input = el('input'); input.type = 'number'; input.min = '0'; input.step = '0.01'; input.id = 'key-cap-usd';
  input.className = 'set-num'; input.placeholder = T('none'); input.setAttribute('aria-label', T('Spending cap for pay-per-use keys, US dollars a day'));
  input.value = c.usd_per_day == null ? '' : String(c.usd_per_day);
  const field = el('label', 'set-field'); field.htmlFor = input.id;
  field.append(el('span', 'set-unit', '$'), input, el('span', 'set-unit', T('a day')));
  const spent = el('span'); spent.id = 'key-cap-spent';
  const paint = () => { spent.textContent = keySpendCap.spent_today == null ? '' : ' ' + T('{amount} spent on keys today.', {amount: money(keySpendCap.spent_today)}); };
  paint();
  input.onchange = async () => {
    if (!input.checkValidity()) { status.textContent = T('Give a number of US dollars, or leave it empty for no cap.'); return; }
    input.disabled = true; status.textContent = T('Saving…');
    const out = await post('/api/key-spend-cap', {usd_per_day: input.value === '' ? null : Number(input.value)}).catch(e => ({ok: false, error: String(e)}));
    input.disabled = false;
    if (out.ok) { keySpendCap = out.cap; paint();
      status.textContent = out.cap.usd_per_day == null ? T('No cap: keys spend within each run’s own spending limit.') : T('Saved: keys stop before they spend more than {amount} a day.', {amount: money(out.cap.usd_per_day)}); return; }
    input.value = keySpendCap.usd_per_day == null ? '' : String(keySpendCap.usd_per_day);
    status.textContent = out.error ? T('Not saved: {error}', {error: out.error}) : T('Not saved: try again.');
  };
  const desc = el('span'); desc.append(T('Runs and conversations stop before keys spend more in a day. Plans are never capped by Haskap.'), spent);
  if (c.problem) { const p = el('span', 'problem'); p.textContent = ' ' + c.problem; desc.append(p); }
  const row = setRow(T('Spending cap for pay-per-use keys'), desc, field, status);
  row.id = 'key-cap'; row.dataset.part = 'key-spend-cap';
  return row;
}
