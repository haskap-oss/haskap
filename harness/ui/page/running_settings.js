// harness/ui/page/running_settings.js
// Purpose: Settings, Machines: the Safety checks switch (risky downloads and commands are checked
//   before they run; GET/POST /api/risk-checker).
// Used by: page/machines.js drawMachinesSettings.

// Returns: the Safety checks row (its switch saves at once; a refusal puts it back and says why).
async function riskCheckerRow(){
  const data = await api('/api/risk-checker').catch(e => ({error: String(e)}));
  const status = setStatus('risk-checker-status');
  if (data.error) {
    const row = setRow('Safety checks on risky downloads and commands', null, el('p', 'problem', 'Could not load the checker setting: ' + data.error));
    row.id = 'risk-checker-settings'; return row;
  }
  const sw = setSwitch(data.enabled !== false, 'Safety checks', async on => {
    status.textContent = 'Saving…';
    const out = await post('/api/risk-checker', {enabled: on}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) { status.textContent = on ? 'Safety checks are on.' : 'Safety checks are off.'; return true; }
    status.textContent = 'Not saved: ' + (out.error || 'try again.'); return false;
  }, 'risk-checker-enabled');
  const row = setRow('Safety checks on risky downloads and commands',
    'Only risky actions are checked, and the checker never sees fetched pages or tool output. With no checker model, Haskap refuses the action.', sw, status);
  row.id = 'risk-checker-settings'; row.dataset.part = 'risk-checker';
  return row;
}
