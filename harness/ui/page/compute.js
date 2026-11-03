// harness/ui/page/compute.js
// Purpose: Compute resources: This PC limits, saved execution machines and reachability.
// Used by: index.html renderSettings (drawComputeSettings).

const COMPUTE_CSS = `
.compute-list{display:grid;gap:12px}.compute-card{display:grid;gap:8px}.compute-card .compute-facts{display:flex;flex-wrap:wrap;gap:5px 16px;color:var(--dim);font-size:12.5px}.compute-card .compute-limits{display:grid;grid-template-columns:repeat(3,minmax(110px,180px));gap:10px}.compute-card label{display:flex;flex-direction:column;gap:4px;font-size:12.5px}.compute-card .compute-actions{display:flex;flex-wrap:wrap;gap:8px}.compute-card .compute-error{color:var(--st-failed);overflow-wrap:anywhere}@media(max-width:520px){.compute-card .compute-limits{grid-template-columns:1fr}}
`;
(() => { const s = document.createElement('style'); s.id = 'compute-css'; s.textContent = COMPUTE_CSS; document.head.append(s); })();

function computeAction(resource, action, card, body, refresh){
  for (const b of card.querySelectorAll('button')) b.disabled = true;
  const error = card.querySelector('.compute-error');
  if (error) error.textContent = '';
  return post(`/api/compute/${encodeURIComponent(resource.id)}/${action}`, body || {}).then(async out => {
    if (!out.ok) throw new Error(out.error || 'The compute change was not recorded.');
    await refresh();
  }).catch(e => {
    if (error) error.textContent = String(e.message || e);
    for (const b of card.querySelectorAll('button')) b.disabled = false;
  });
}

function computeResourceCard(resource, refresh){
  const card = el('section', 'pcard compute-card'); card.id = 'compute-' + resource.id;
  const head = el('div', 'phead'); head.append(el('h3', null, resource.label || resource.name || resource.id));
  head.append(el('span', 'chip ' + (resource.state === 'ready' ? 'ok' : resource.state === 'busy' ? 'warn' : 'bad'), resource.state || 'not set up'));
  card.append(head);
  const facts = el('div', 'compute-facts');
  const caps = resource.capabilities || {};
  const cpus = caps.cpus ?? resource.cpus;
  const memory = caps.memory_mb ?? resource.memory_mb;
  const gpu = caps.gpu ?? resource.gpu;
  if (cpus != null) facts.append(el('span', null, `${cpus} CPUs`));
  if (memory != null) facts.append(el('span', null, `${memory} MB memory`));
  if (resource.gpu_present != null) facts.append(el('span', null, resource.gpu_present ? `${gpu} GPU` : 'No GPU'));
  if (resource.detail) facts.append(el('span', null, resource.detail));
  card.append(facts);
  if (resource.id === 'local') {
    const limits = resource.limits || {};
    const form = el('div', 'compute-limits');
    for (const [key, label] of [['mem_mb', 'Memory MB'], ['cpu_s', 'CPU seconds'], ['timeout_s', 'Wall seconds']]) {
      const field = el('label', null, label); const input = el('input'); input.type = 'number'; input.min = '1'; input.required = true;
      input.id = `compute-local-${key}`; input.value = limits[key];
      field.append(input); form.append(field);
    }
    card.append(form);
  }
  const actions = el('div', 'compute-actions');
  const add = (action, label, body, primary = false) => {
    const b = el('button', primary ? 'primary' : 'ghost', label); b.type = 'button'; b.id = `compute-${action}-${resource.id}`;
    b.onclick = () => computeAction(resource, action, card, typeof body === 'function' ? body() : body, refresh); actions.append(b);
  };
  if (resource.id === 'local') {
    add('save', 'Save per-run limits', () => Object.fromEntries(['mem_mb', 'cpu_s', 'timeout_s'].map(key => [key, Number(document.getElementById(`compute-local-${key}`).value)])), true);
  } else {
    add('check', 'Check now');
    add('remove', 'Remove');
  }
  card.append(actions, el('div', 'compute-error'));
  return card;
}

async function drawComputeSettings(page, mine){
  const data = await api('/api/compute').catch(e => ({error: String(e)}));
  if (mine !== renderSeq) return;
  if (data.error) { page.append(el('div', 'problem', 'Could not load compute resources: ' + data.error)); return; }
  page.append(el('p', 'pnote', platformText('This PC is the default. Limits apply to each measurement run. Saved machines execute in an isolated environment; agents see names and capabilities, never credentials.')));
  const list = el('div', 'compute-list'); list.id = 'compute-resources'; page.append(list);
  const redraw = () => { if (view.kind === 'settings' && view.id === 'running') render(); };
  for (const resource of data.resources || []) list.append(computeResourceCard(resource, redraw));
  if (!(data.resources || []).length) list.append(el('p', 'dim', 'No compute resources are registered.'));
}
