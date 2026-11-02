// harness/ui/page/running_settings.js
// Purpose: Draw merged Settings groups and the risky-action checker switch on Models & usage.
// Used by: index.html drawModelsSettings.

const RUNNING_SETTINGS_CSS = `
.settings-body details.settings-fold{padding:0;gap:0;overflow:hidden}.settings-fold>summary{cursor:pointer;padding:14px 16px;font-weight:650;font-size:15px}.settings-fold[open]>summary{border-bottom:1px solid var(--line-soft)}.settings-fold-body{display:grid;gap:12px;padding:14px}.settings-fold:not([open])>.settings-fold-body{display:none}.settings-fold-body>.pnote{margin:0}.settings-fold-body>.pcards{margin:0}.risk-check-settings{display:grid;gap:8px}.risk-check-settings .aprof-status{min-height:1.2em}
`;
(() => { const s = document.createElement('style'); s.id = 'running-settings-css'; s.textContent = RUNNING_SETTINGS_CSS; document.head.append(s); })();

async function drawRiskCheckerSettings(page){
  const data = await api('/api/risk-checker').catch(e => ({error: String(e)}));
  const card = el('section', 'pcard risk-check-settings'); card.id = 'risk-checker-settings';
  card.append(el('h3', null, 'Safety checks'));
  if (data.error) { card.append(el('p', 'problem', 'Could not load the checker setting: ' + data.error)); page.append(card); return; }
  const label = el('label', 'check'), box = el('input'); box.type = 'checkbox'; box.id = 'risk-checker-enabled';
  box.checked = data.enabled !== false; label.append(box, ' Run Safety checks on risky downloads and commands'); card.append(label);
  card.append(el('p', 'hint', 'On by default. Only risky actions are checked. The Safety checker never sees fetched pages or tool output; if no checker model is available, Haskap fails safe.'));
  const status = el('p', 'aprof-status'); status.id = 'risk-checker-status'; status.setAttribute('role', 'status'); card.append(status);
  box.onchange = async () => {
    box.disabled = true; status.textContent = 'Saving…';
    const out = await post('/api/risk-checker', {enabled: box.checked}).catch(e => ({ok: false, error: String(e)}));
    if (out.ok) status.textContent = box.checked ? 'Safety checks are on.' : 'Safety checks are off.';
    else { box.checked = !box.checked; status.textContent = 'Not saved: ' + (out.error || 'try again.'); }
    box.disabled = false;
  };
  page.append(card);
}
