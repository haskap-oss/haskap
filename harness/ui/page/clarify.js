// harness/ui/page/clarify.js
// Purpose: The clarification conversation's page parts: what the change request is about with links
//   back to the original work, the suggested directions, "Return to the review without changes", and
//   the composer's words while the request waits or is closed.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawSession
//   (clarificationCard, clarificationActions), updateComposer (clarificationDone) and sessionItem
//   (clarificationWord).
//
// A clarification conversation is one Haskap opens when Request changes did not say what to change
// (harness.ui.server clarification_view gives s.clarification). It never runs a model turn itself: the
// person's answer goes, with their feedback, to the Task Planner of the original task. Everything here
// is read from the server; the page decides nothing.

const CLAR_CSS = `
.clar-card{display:grid;gap:6px;border-left-color:var(--line);color:var(--ink)}
.clar-card .clar-head{font-weight:600}
.clar-links{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center;font-size:13px}
.clar-links button.link{font-size:13px}
.clar-history{margin:0;padding-left:20px;font-size:13px;color:var(--dim);display:grid;gap:2px}
.clar-actions{display:grid;gap:8px;margin:8px 0 4px}
.clar-suggestions{display:flex;flex-wrap:wrap;gap:6px}
.clar-suggestions button{font-size:13px;min-height:32px;text-align:left;white-space:normal}
@media (max-width:640px){.clar-suggestions button{width:100%}}
`;
(() => { const s = document.createElement('style'); s.id = 'clarify-css'; s.textContent = CLAR_CSS; document.head.append(s); })();

// The words of a change request's phase in the revision history (harness.record.revision.requests).
const CLAR_PHASE_WORD = {clarifying: 'waiting for clarification', planning: 'planning', planned: 'planned',
  started: 'revised in its own run', not_started: 'did not start', plan_failed: 'not planned',
  withdrawn: 'closed without changes'};

// A link to address href (a run tab or a conversation) that opens it in this page; part names it.
function clarLink(text, href, part){
  const a = el('a', null, text); a.href = href; a.dataset.part = part;
  a.onclick = e => { e.preventDefault(); goHash(href); };
  return a;
}

// What clarification conversation s is about: the change request (its revision number and the
//   feedback quoted), links to the original conversation, the candidate's Review and Files tabs and
//   the revision history (the run's change requests, shown on demand), and the request's state now.
// Returns: the section (data-part clarification, data-state and data-phase as the server says).
function clarificationCard(s){
  const c = s.clarification || {}, links = c.links || {};
  const w = el('section', 'conv-note clar-card'); w.dataset.part = 'clarification';
  w.dataset.state = c.state || ''; w.dataset.phase = c.phase || '';
  w.append(el('div', 'clar-head', 'Changes requested to the reviewed candidate' + (revShown(c.revision) ? ' (Revision ' + revShown(c.revision) + ')' : '')));
  if (c.feedback) { const q = el('blockquote', 'apv-quote', c.feedback); q.dataset.part = 'clar-feedback';
    q.setAttribute('aria-label', 'Your requested changes'); w.append(q); }
  const nav = el('nav', 'clar-links'); nav.setAttribute('aria-label', 'The work this is about');
  if (links.conversation) nav.append(clarLink(c.original && c.original.title ? 'Original conversation: ' + c.original.title
    : 'Original conversation', links.conversation, 'clar-original'));
  nav.append(clarLink('Review', links.review, 'clar-review'), clarLink('Files', links.files, 'clar-files'));
  const hist = el('ol', 'clar-history'); hist.dataset.part = 'clar-history'; hist.hidden = true; hist.id = 'clar-history-' + s.session_id;
  for (const h of c.history || []) {
    const li = el('li', null, 'Revision ' + revShown(h.revision) + ', ' + (CLAR_PHASE_WORD[h.phase] || h.phase) + (h.current ? ' (this request)' : '') + ': ');
    li.append(el('span', null, '“' + h.feedback + '”'));
    if (h.run_id) li.append(' ', runLink(h.run_id));
    hist.append(li);
  }
  const more = el('button', 'link', 'Revision history'); more.type = 'button'; more.dataset.part = 'clar-history-toggle';
  more.setAttribute('aria-expanded', 'false'); more.setAttribute('aria-controls', hist.id);
  more.onclick = () => { hist.hidden = !hist.hidden; more.setAttribute('aria-expanded', String(!hist.hidden)); };
  nav.append(more);
  w.append(nav, hist);
  if (c.words) { const st = el('div', 'status-line', c.words); st.dataset.part = 'clar-state'; st.setAttribute('role', 'status'); w.append(st); }
  return w;
}

// While clarification conversation s waits for the person's answer: the suggested directions (each
//   fills the message box; a freeform answer is always possible) and "Return to the review without
//   changes", which closes the change request (POST /api/session/<id>/clarification {action:
//   "return"}) and opens the original run's Approve tab. Returns: the element, or null.
function clarificationActions(s){
  const c = s.clarification || {};
  if (!c.can_answer) return null;
  const w = el('div', 'clar-actions'); w.dataset.part = 'clar-actions';
  if ((c.suggestions || []).length) {
    const row = el('div', 'clar-suggestions'); row.setAttribute('role', 'group'); row.setAttribute('aria-label', 'Suggested answers');
    for (const x of c.suggestions) { const b = el('button', 'ghost', x); b.type = 'button'; b.dataset.part = 'clar-suggestion';
      b.onclick = () => { const inp = $('#input'); inp.value = x; inp.dispatchEvent(new Event('input', {bubbles: true})); inp.focus(); };
      row.append(b); }
    w.append(el('div', 'dim', 'Choose a suggestion to start your answer, or write your own.'), row);
  }
  const back = el('button', 'ghost', 'Return to the review without changes'); back.type = 'button'; back.id = 'clar-return';
  const out = el('div'); out.setAttribute('role', 'status');
  back.onclick = async () => {
    back.disabled = true; back.textContent = 'Sending…'; out.textContent = '';
    const r = await post('/api/session/' + s.session_id + '/clarification', {action: 'return'})
      .catch(e => ({error: 'Not sent: ' + (e.message || e), recovery: 'Press the button again.'}));
    if (r.phase !== 'withdrawn') { back.disabled = false; back.textContent = 'Return to the review without changes';
      out.append(errorBox(r)); if (r.session) sessionData.set(s.session_id, r.session); return; }
    announce('Closed without changes. The candidate is offered again.');
    if (typeof loadSidebar === 'function') loadSidebar().catch(() => {});
    goHash((c.links || {}).approve);
  };
  const row = el('div', 'row'); row.append(back);
  w.append(row, el('div', 'dim', 'Nothing is changed: the candidate you reviewed is offered again for approval.'), out);
  return w;
}

// The composer's place while clarification conversation s does not wait for an answer (the answer is
//   with the Task Planner, or the change request is closed): why, and Open the review. Returns: true
//   when it drew that (the composer's box is hidden), false when the person can answer.
function clarificationDone(s, box, done){
  const c = s.clarification;
  if (!c || c.can_answer) return false;
  box.hidden = true; done.hidden = false;
  const row = el('div', 'row');
  const g = el('button', 'primary', 'Open the review'); g.id = 'clar-open-review'; g.type = 'button';
  g.onclick = () => goHash((c.links || {}).approve);
  row.append(g, el('span', 'dim', c.state === 'answered' ? 'Your answer is with the Task Planner of the original task.'
    : 'This change request is closed. A message here would not be read.'));
  done.append(row);
  return true;
}

// The sidebar's word for a clarification conversation's row (r.clarification from /api/sessions), or ''.
function clarificationWord(r){
  const c = r && r.clarification; if (!c) return '';
  return {open: 'Waiting for your answer', answered: 'Answer sent to the Task Planner', closed: 'Closed'}[c.state] || '';
}
