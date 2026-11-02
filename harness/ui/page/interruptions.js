// harness/ui/page/interruptions.js
// Purpose: Agent notices, durable questions and typed approval requests on the run page.
// Used by: index.html activityPanel and noticeCompletions.

const INTERRUPTION_CSS = `
.interruptions{display:flex;flex-direction:column;gap:10px;margin:0 0 14px;min-width:0}.interruption-card{border:1px solid var(--line);border-radius:var(--r-box);background:var(--raised);padding:12px;display:flex;flex-direction:column;gap:9px;min-width:0}.interruption-card .meta{color:var(--dim);font-size:12px}.interruption-card pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto}.interruption-card label{display:flex;flex-direction:column;gap:5px}.interruption-card .actions{display:flex;gap:8px;flex-wrap:wrap}.interruption-error{color:var(--st-failed);overflow-wrap:anywhere}
`;
(() => { const style = document.createElement('style'); style.id = 'interruption-css'; style.textContent = INTERRUPTION_CSS; document.head.append(style); })();

function interruptionDecision(lv, body, card){
  for (const b of card.querySelectorAll('button')) b.disabled = true;
  const error = card.querySelector('.interruption-error');
  if (error) error.textContent = '';
  return post(`/api/run/${lv.run_id}/interruptions`, body).then(async out => {
    if (!out.ok) throw new Error(out.error || 'The decision was not recorded.');
    await interruptionRefresh(lv, card.parentElement);
    if (out.resume && out.resume.started === false) throw new Error(out.resume.error || 'The run could not resume.');
  }).catch(e => {
    if (!document.body.contains(card)) return;
    if (error) error.textContent = String(e.message || e);
    for (const b of card.querySelectorAll('button')) b.disabled = false;
  });
}

function interruptionComputeActions(lv, req, card){
  const actions = el('div', 'actions');
  for (const option of req.compute_options || []) {
    const resource = option.resource || {};
    const labels = {'saved-machine': `Run on ${resource.name || 'saved machine'}`,
      'raise-local-limits': 'Raise this PC’s limits', decline: 'Decline'};
    const label = option.label || labels[option.action] || option.action;
    const b = el('button', option.action === 'decline' ? 'ghost' : 'primary', label); b.type = 'button';
    const fit = option.fits ? 'fits' : option.slower ? 'slower' : option.not_set_up ? 'not set up' : '';
    if (fit) b.dataset.fit = fit;
    b.onclick = () => interruptionDecision(lv, {action: option.action, request_id: req.request_id,
      resource: option.resource, limits: option.limits, key: `decision-${req.request_id}`}, card);
    actions.append(b);
    if (option.reason) actions.append(el('span', 'meta', option.reason));
  }
  return actions;
}

function storageRequestCard(lv, req){
  const card = el('article', 'interruption-card'); card.dataset.request = req.request_id;
  card.append(el('div', 'meta', `${req.agent} · Storage limit reached`));
  card.append(el('div', null, 'Raise the limit or free space in Library, then retry.'));
  const details = req.details || {}, biggest = details.biggest_items || [];
  if (biggest.length) card.append(el('pre', null, JSON.stringify(biggest, null, 2)));
  const actions = el('div', 'actions'), link = el('a', 'button ghost', 'Open Library'); link.href = '#library';
  const retry = el('button', 'primary', 'Retry after freeing space'); retry.type = 'button';
  retry.onclick = () => post(`/api/library/retry/${lv.run_id}`, {request_id: req.request_id,
    key: `storage-${req.request_id}`}).then(async out => {
      if (!out.ok) throw new Error(out.error || 'Retry failed.');
      await interruptionRefresh(lv, card.parentElement);
      if (out.resume && out.resume.started === false) throw new Error(out.resume.error || 'The run could not resume.');
    }).catch(e => { const error = card.querySelector('.interruption-error'); if (error) error.textContent = String(e.message || e); });
  actions.append(retry, link); card.append(actions, el('div', 'interruption-error')); return card;
}

function interruptionRequestCard(lv, req){
  if (req.approval_kind === 'storage') return storageRequestCard(lv, req);
  const card = el('article', 'interruption-card'); card.dataset.request = req.request_id;
  const title = req.kind === 'approval' ? `${req.agent} requests approval` : `${req.agent} asks`;
  card.append(el('div', 'meta', title));
  card.append(el('div', null, req.question));
  if (req.kind === 'approval') {
    if (req.approval_kind) card.append(el('div', 'meta', `Kind: ${req.approval_kind}`));
    if (req.details && Object.keys(req.details).length) card.append(el('pre', null, JSON.stringify(req.details, null, 2)));
    const actions = req.approval_kind === 'compute' && (req.compute_options || []).length
      ? interruptionComputeActions(lv, req, card) : el('div', 'actions');
    if (!(req.compute_options || []).length) {
      const approvalActions = ['download', 'install', 'host', 'handoff'].includes(req.approval_kind)
        ? [['approve_once', 'Approve once', 'primary'], ['approve_run', 'Approve this kind for the rest of the run', 'ghost'], ['decline', 'Decline', 'ghost']]
        : [['approve', 'Approve', 'primary'], ['decline', 'Decline', 'ghost']];
      for (const [action, label, cls] of approvalActions) {
        const b = el('button', cls, label); b.type = 'button';
        b.onclick = () => interruptionDecision(lv, {action, request_id: req.request_id,
          key: `decision-${req.request_id}`}, card);
        actions.append(b);
      }
    }
    card.append(actions, el('div', 'interruption-error')); return card;
  }
  const label = el('label', null, 'Your answer');
  const answer = el('textarea'); answer.required = true; answer.maxLength = 2000;
  answer.setAttribute('aria-label', `Answer to ${req.agent}`); label.append(answer);
  const options = el('div', 'actions');
  for (const option of req.options || []) {
    const b = el('button', 'ghost small', option); b.type = 'button'; b.onclick = () => { answer.value = option; answer.focus(); };
    options.append(b);
  }
  const send = el('button', 'primary', 'Answer and continue'); send.type = 'button';
  send.onclick = () => {
    if (!answer.value.trim()) { answer.setCustomValidity('Write an answer first.'); answer.reportValidity(); return; }
    answer.setCustomValidity('');
    interruptionDecision(lv, {action: 'answer', request_id: req.request_id,
      answer: answer.value, key: `decision-${req.request_id}`}, card);
  };
  card.append(label, options, send, el('div', 'interruption-error')); return card;
}

function riskCheckCard(lv, req){
  const card = el('article', 'interruption-card'); card.dataset.riskCheck = 'blocked';
  card.append(el('div', 'meta', `${req.agent || 'Haskap'} · Safety check`));
  card.append(el('div', null, req.reason || 'Blocked by the Safety checker.'));
  if (req.action) card.append(el('pre', null, JSON.stringify(req.action, null, 2)));
  const actions = el('div', 'actions'), allow = el('button', 'primary', 'Allow this action');
  allow.type = 'button';
  allow.onclick = () => interruptionDecision(lv, {action: 'override_risk', risk_action: req.action,
    agent: req.agent, reason: req.reason, key: `risk-${req.request_number || 0}`}, card);
  actions.append(allow); card.append(actions, el('div', 'interruption-error'));
  return card;
}

async function interruptionRefresh(lv, root){
  const data = await api(`/api/run/${lv.run_id}/interruptions`);
  root.textContent = '';
  for (const req of data.requests || []) root.append(interruptionRequestCard(lv, req));
  for (const req of data.risk_checks || []) root.append(riskCheckCard(lv, req));
  for (const notice of data.notices || []) {
    const card = el('article', 'interruption-card'); card.dataset.notice = notice.id;
    card.append(el('div', 'meta', `${notice.agent} · ${notice.level}`), el('div', null, notice.text));
    if (notice.level === 'important' && notice.state !== 'acknowledged') {
      const ack = el('button', 'ghost small', 'Acknowledge'); ack.type = 'button';
      ack.onclick = () => interruptionDecision(lv, {action: 'ack', request_id: notice.id,
        key: `ack-${notice.id}`}, card); card.append(ack, el('div', 'interruption-error'));
    }
    root.append(card);
  }
}
function interruptionPanel(lv, root){
  const section = el('section', 'interruptions'); section.setAttribute('aria-label', 'Agent notices and requests');
  root.append(section); interruptionRefresh(lv, section).catch(() => {});
}

function toastInterruption(run, notice){
  const t = el('div', 'toast'); t.setAttribute('role', notice.level === 'important' ? 'alert' : 'status');
  const body = el('div', 'tb'); body.append(el('div', 'tt', `${notice.agent} · Agent notice`),
    el('div', 'ts2', notice.text));
  const x = el('button', 'icon ghost x', '×'); x.setAttribute('aria-label', 'Dismiss');
  x.onclick = e => { e.stopPropagation(); t.remove(); };
  t.append(el('span', `dot ${notice.level === 'important' ? 'warn' : 'run'}`), body, x);
  t.onclick = () => { t.remove(); open('run', run.id); };
  document.getElementById('toasts').append(toastLife(t, 20000));
}
