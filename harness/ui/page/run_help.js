// harness/ui/page/run_help.js
// Purpose: Two helps around a host run. Before Start: the estimate line on a plan's Start run
//   ("Usually 15–25 requests on this model…", from your past runs, else Haskap's tests). On the
//   run's page: the "needs you" card of a run that stopped and needs you (what happened, why,
//   the options; written by Haskap from the run's records), "Explain this" at a level you
//   choose, and the estimate against what the run used. And their Settings card
//   (Settings > Models & usage: "Before and after a run").
// Used by: page/plan.js (the plan's Start run form),
//   page/entry_run.js (renderEntryRun), index.html renderSettings (Approval); reads POST
//   /api/estimate, GET/POST /api/run-help and POST /api/entry-runs/<id>/explain
//   (harness.ui.run_help), and the run's view (harness.ui.host_runs).

const RUN_HELP_CSS = `
.est-line{margin:0;font-size:13px}.est-line[data-basis=none]{color:var(--dim)}
.ny-card{border:1px solid var(--link);border-radius:var(--r-card);padding:12px;display:grid;gap:6px;background:var(--raised)}
.ny-card h3{margin:0;font-size:15px;overflow-wrap:anywhere}.ny-card p{margin:0;overflow-wrap:anywhere}
.ny-card ul{margin:0;padding-left:18px;font-size:13px;overflow-wrap:anywhere}
.ny-explain{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.ny-said{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;margin:0;padding:8px 10px;background:var(--panel);border-radius:var(--r-box)}
.rh-settings fieldset{border:0;margin:0;padding:0;display:grid;gap:6px}
`;
(() => { const s = document.createElement('style'); s.id = 'run-help-css'; s.textContent = RUN_HELP_CSS; document.head.append(s); })();

// The estimate line of a start form, appended to box: what query() asks for (POST /api/estimate:
// {entry, entry_point, model, second_model} or {planner, workflow, model, second_model}), read
// again when one of controls changes. Hidden when estimates are off in Settings.
function estimateLine(box, query, controls){
  const p = el('p', 'est-line dim'); p.dataset.part = 'estimate'; p.hidden = true; box.append(p);
  let seq = 0;
  const read = async () => {
    const mine = ++seq;
    const out = await post('/api/estimate', query()).catch(() => null);
    if (mine !== seq) return;
    if (!out || out.error || !out.shown) { p.hidden = true; return; }
    p.hidden = false; p.dataset.basis = (out.steps || []).some(s => s.requests) ? 'known' : 'none';
    p.textContent = 'Estimate: ' + out.words + (out.plan_window ? ' ' + out.plan_window : '');
  };
  for (const c of controls || []) if (c) c.addEventListener('change', read);
  read();
  return p;
}

// The run page's help, drawn into box from the run's view v: the "needs you" card (with Explain
// this and its answers) and the estimate against what it used. again() reads the run anew.
function entryRunHelp(box, v, again){
  box.textContent = '';
  const c = v.needs_you;
  if (c) {
    const card = el('div', 'ny-card'); card.dataset.part = 'needs-you'; card.dataset.kind = c.kind;
    card.append(el('h3', null, c.title));
    if (c.what) card.append(el('p', null, sentence(c.what)));
    const why = (c.why || []).filter(w => !c.title.includes(w));
    if (why.length) { const ul = el('ul'); for (const w of why) ul.append(el('li', null, sentence(w))); card.append(ul); }
    if ((c.options || []).length) card.append(el('p', 'dim', 'Options: ' + c.options.map(o => o.words.toLowerCase()).join(', ') + '.'));
    const ex = v.explain || {};
    if (ex.enabled) {
      const row = el('div', 'ny-explain'); row.dataset.part = 'needs-you-explain';
      const lvl = el('select'); lvl.setAttribute('aria-label', 'How to explain it'); lvl.dataset.part = 'needs-you-level';
      for (const l of ex.levels || []) { const o = el('option', null, l.name); o.value = l.id; lvl.append(o); }
      lvl.value = ex.level || 'short';
      const b = el('button', 'ghost', 'Explain this'); b.type = 'button'; b.dataset.part = 'needs-you-ask';
      b.title = 'Explains it with the Explain Simply skill, on a small model of this run’s connection, on its spending limit';
      const say = el('span', 'dim'); say.setAttribute('role', 'status');
      b.disabled = !!v.busy;
      b.onclick = async () => { b.disabled = true; say.textContent = 'Asking…';
        const out = await post('/api/entry-runs/' + encodeURIComponent(v.run_id) + '/explain', {level: lvl.value}).catch(e => reachError(e));
        say.textContent = (out && (out.error || out.words)) || ''; setTimeout(again, 1500); };
      row.append(lvl, b, say); card.append(row);
    }
    for (const x of (v.explanations || []).slice(-2)) {
      // An explanation is the explain-simply skill's Markdown (its headings and bold labels).
      const p = x.status === 'explained' ? md(x.text) : el('p', 'problem', 'It could not be explained: ' + sentence(x.why || 'no answer'));
      if (x.status === 'explained') p.classList.add('ny-said');
      p.dataset.part = 'needs-you-said';
      card.append(p);
    }
    box.append(card);
  }
  const est = v.estimate || {};
  if (est.shown && est.before && est.before.total && est.before.total.requests) {
    const r = est.before.total.requests, a = est.actual || {};
    const range = r.low === r.high ? String(r.median) : r.low + '–' + r.high;
    const p = el('p', 'dim'); p.dataset.part = 'estimate-actual';
    p.textContent = 'Estimated ' + range + ' request' + (r.high === 1 ? '' : 's') + '; '
      + (v.state === 'ended' ? 'it used ' : 'used so far ') + (a.requests || 0)
      + (a.haskap ? ' (Haskap’s own: ' + a.haskap + ')' : '') + (a.usd != null ? ', ' + money(a.usd) : '') + '.';
    box.append(p);
  }
  box.hidden = !box.childElementCount;
}

// Settings > Models & usage, "Before and after a run": estimates shown or not and their basis; the
// card is always shown; Explain this on or off and its default level. Each choice is saved at once.
async function drawRunHelpSettings(page, mine){
  const v = await api('/api/run-help');
  if (mine !== renderSeq) return;
  const card = el('section', 'pcard rh-settings'); card.id = 'run-help'; card.dataset.part = 'run-help-settings';
  card.append(el('h3', null, 'Before and after a run'));
  const status = el('p', 'dim'); status.setAttribute('role', 'status'); status.dataset.part = 'run-help-status';
  const save = async (changes) => { status.textContent = 'Saving…';
    const out = await post('/api/run-help', changes).catch(e => reachError(e));
    status.textContent = out && out.ok ? 'Saved.' : (out && out.error) || 'Not saved.'; };
  const check = (label, on, part, changes) => { const lab = el('label'); const c = el('input'); c.type = 'checkbox'; c.checked = on; c.dataset.part = part;
    c.onchange = () => save(changes(c.checked)); lab.append(c, ' ' + label); return lab; };
  const choose = (label, items, value, part, changes) => { const lab = el('label', 'cat-field'); lab.append(el('span', null, label));
    const s = el('select'); s.dataset.part = part; for (const x of items) { const o = el('option', null, x.name); o.value = x.id; s.append(o); }
    s.value = value; s.onchange = () => save(changes(s.value)); lab.append(s); return lab; };
  const est = el('fieldset'); est.append(el('legend', null, 'Cost estimates before Start'),
    check('Show an estimate of requests and cost before a run starts', v.estimates.show, 'run-help-estimates', on => ({estimates: {show: on}})),
    choose('Based on', v.bases || [], v.estimates.basis, 'run-help-basis', b => ({estimates: {basis: b}})));
  const ny = el('fieldset'); ny.append(el('legend', null, 'When a run needs you'), el('p', 'pnote', v.card_always),
    check('Offer “Explain this” (a small model on the run’s connection, on its spending limit)', v.explain.enabled, 'run-help-explain', on => ({explain: {enabled: on}})),
    choose('Explain at this level by default', v.levels || [], v.explain.level, 'run-help-level', l => ({explain: {level: l}})));
  card.append(est, ny, status);
  for (const p of v.problems || []) card.append(el('p', 'problem', sentence(p)));
  page.append(card);
}
