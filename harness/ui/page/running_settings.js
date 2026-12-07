// harness/ui/page/running_settings.js
// Purpose: Settings, Machines: the Safety checks switch for the commands Haskap runs in its own
//   workspace (risky ones are checked before they run; GET/POST /api/risk-checker). A run's steps
//   are checked whatever it says (harness/entries/risk_service.py).
// Used by: page/machines.js drawMachinesSettings.

// Returns: the Safety checks row (its switch saves at once; a refusal puts it back and says why).
async function riskCheckerRow(){
  const data = await api('/api/risk-checker').catch(e => ({error: String(e)}));
  const status = setStatus('risk-checker-status');
  if (data.error) {
    const row = setRow(T('Safety checks on commands in Haskap’s workspace'), null, el('p', 'problem', T('Could not load the checker setting: {error}', {error: data.error})));
    row.id = 'risk-checker-settings'; return row;
  }
  // (harness/runtime/download_scope.py: Off runs the workspace's commands without asking any model.)
  const line = setSays({true: T('A checker model looks at risky commands in Haskap’s workspace first; it never sees fetched pages or tool output. With no checker model, they are refused. A run checks its steps’ commands either way.'),
    false: T('Risky commands in Haskap’s workspace run without being checked. A run still checks its steps’ commands.')}, data.enabled !== false);
  const sw = setSwitch(data.enabled !== false, T('Safety checks'), async on => {
    status.textContent = T('Saving…');
    const out = await post('/api/risk-checker', {enabled: on}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) { status.textContent = on ? T('Safety checks are on.') : T('Safety checks are off.'); line.say(on); return true; }
    status.textContent = out.error ? T('Not saved: {error}', {error: out.error}) : T('Not saved: try again.'); return false;
  }, 'risk-checker-enabled');
  const row = setRow(T('Safety checks on commands in Haskap’s workspace'), line, sw, status);
  row.id = 'risk-checker-settings'; row.dataset.part = 'risk-checker';
  return row;
}
