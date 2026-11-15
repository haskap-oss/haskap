// harness/ui/page/approval_modes.js
// Purpose: Settings > Approval (the three approval modes, saved for the owner) and the run page's
//   line saying which mode applied to the run and what it decided.
// Used by: index.html renderSettings (drawApprovalSettings) and runTabs (approvalModeNote); reads
//   GET /api/approval-mode and saves with POST /api/approval-mode {mode}
//   (harness.ui.entries_routes, harness.runtime.approval_settings). The mode is enforced by the
//   server when a run's checks finish (harness.ui.approval_mode), never by this page.

const APPROVAL_CSS = `
.apm-modes{display:grid;gap:8px;border:0;margin:0;padding:0}
.apm-modes label{display:flex;gap:10px;align-items:flex-start;border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;background:var(--raised)}
.apm-modes label:has(input:checked){border-color:var(--link)}
.apm-modes small{display:block;color:var(--dim);font-size:12.5px;margin-top:2px}
.apm-note{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline;font-size:12.5px;color:var(--dim);margin:6px 0 0}
.apm-note b{color:var(--ink)}
`;
(() => { const s = document.createElement('style'); s.id = 'approval-css'; s.textContent = APPROVAL_CSS; document.head.append(s); })();

// Settings > Approval: the three modes as one choice, the rule that real-world actions always
// ask, and a status line; a choice is saved at once and said.
async function drawApprovalSettings(page, mine){
  const v = await api('/api/approval-mode');
  if (mine !== renderSeq) return;
  const card = el('section', 'pcard'); card.id = 'approval-modes'; card.dataset.part = 'approval-modes';
  card.append(el('h3', null, 'When a run finishes'),
    el('p', 'pnote', 'Haskap checks what every run made. Choose what happens when those checks finish.'));
  const fs = el('fieldset', 'apm-modes'); fs.append(el('legend', 'sr-only', 'Approval mode'));
  const status = el('p', 'dim'); status.dataset.part = 'approval-status'; status.setAttribute('role', 'status');
  for (const m of v.modes || []) {
    const lab = el('label'); lab.dataset.mode = m.id;
    const r = el('input'); r.type = 'radio'; r.name = 'approval-mode'; r.value = m.id; r.id = 'approval-mode-' + m.id;
    r.checked = m.id === v.mode;
    const words = el('span'); words.append(el('b', null, m.name + (m.id === v.default ? ' (default)' : '')), el('small', null, m.text));
    lab.append(r, words); fs.append(lab);
    r.onchange = async () => {
      if (!r.checked) return;
      for (const x of fs.querySelectorAll('input')) x.disabled = true;
      status.textContent = 'Saving…';
      const out = await post('/api/approval-mode', {mode: m.id}).catch(e => reachError(e));
      for (const x of fs.querySelectorAll('input')) x.disabled = false;
      if (out && out.ok) status.textContent = 'Saved: ' + m.name + '. It applies to runs whose checks finish from now on.';
      else { status.textContent = (out && out.error) || 'Not saved.';
        const was = fs.querySelector('input[value="' + v.mode + '"]'); if (was) was.checked = true; }
      if (out && out.ok) v.mode = m.id;
    };
  }
  card.append(fs, el('p', 'pnote', v.always_ask || ''), status);
  if (v.problem) card.append(el('div', 'problem', v.problem));
  card.append(el('p', 'dim', 'Haskap never publishes to GitHub for you: a project with a GitHub origin is always yours to approve.'));
  page.append(card);
}

// The run page's line about the approval mode: which mode applied and what it decided, or nothing
// when no mode applies to this run (lv.approval_mode.state "none").
function approvalModeNote(lv){
  const a = lv && lv.approval_mode;
  if (!a || a.state === 'none') return null;
  const p = el('p', 'apm-note'); p.dataset.part = 'approval-mode-note'; p.dataset.state = a.state;
  p.append(el('b', null, 'Approval mode: ' + a.mode_name + '.'), el('span', null, sentence(a.why)));
  if (a.risk_tier && a.risk_tier !== 'R0') p.append(el('span', null, 'Risk tier ' + a.risk_tier + '.'));
  const link = el('a', null, 'Change'); link.href = '#settings/approval';
  link.onclick = ev => { ev.preventDefault(); open('settings', 'approval'); };
  p.append(link);
  return p;
}
