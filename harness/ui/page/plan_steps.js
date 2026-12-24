// harness/ui/page/plan_steps.js
// Purpose: Settings, Models: how many steps may work on one subscription plan at the same time
//   (harness.subscription.account_slots), saved when it changes. Steps past it wait for their
//   turn; a conversation never does.
// Used by: index.html drawModelsSettings; reads GET /api/plan-steps and saves with
//   POST /api/plan-steps.

// Returns: the row (its field saves at once; a refusal puts the saved value back and says why).
async function planStepsRow(){
  const title = T('Steps at once on each plan');
  const got = await api('/api/plan-steps').catch(e => ({error: String(e)}));
  if (got.error) return setRow(title, null, el('p', 'problem', T('Could not load this setting: {error}', {error: got.error})));
  let s = got.settings;
  const status = setStatus('plan-steps-status');
  const input = el('input', 'set-num'); input.type = 'number'; input.id = 'plan-steps-number'; input.inputMode = 'numeric';
  input.min = String(s.min); input.max = String(s.max); input.step = '1'; input.value = String(s.value);
  input.setAttribute('aria-label', title); input.disabled = !!s.fixed;
  input.onchange = async () => {
    const n = Number(input.value);
    if (!input.value || !Number.isInteger(n) || n < s.min || n > s.max) { status.textContent = T('{min} to {max}.', {min: s.min, max: s.max}); return; }
    input.disabled = true; status.textContent = T('Saving…');
    const out = await post('/api/plan-steps', {value: n}).catch(e => ({ok: false, error: String(e)}));
    input.disabled = false;
    if (out.ok) { s = out.settings; setSaved(status, T('Saved: {name}.', {name: title})); return; }
    input.value = String(s.value);
    status.textContent = out.error ? T('Not saved: {error}', {error: out.error}) : T('Not saved: try again.');
  };
  const field = el('label', 'set-field'); field.htmlFor = input.id; field.append(input, el('span', 'set-unit', T('steps')));
  const row = setRow(title, T('When routes run side by side, this many steps may use the same plan (Claude, ChatGPT and so on) at the same time, and the others wait for their turn. More is faster, but reaches the plan’s own usage limit sooner. Your conversations never wait.'), field, status);
  if (s.fixed) row.append(el('p', 'set-d', T('Set for this computer with HASKAP_PLAN_MAX_CONCURRENT, so it can’t be changed here.')));
  row.id = 'plan-steps'; row.dataset.part = 'plan-steps';
  return row;
}
