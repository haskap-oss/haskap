// harness/ui/page/review.js
// Purpose: The Review tab's candidate adapter, agent reports and blocking-review cards, and the run header's fault account.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html headOf (faultHead) and
//   runHeader (faultDetails); page/trust.js checkItems, checklist, reviewVerdict, reviewDashboard,
//   reviewSections, reviewTab; page/changes.js earlierCandidates (reviewExec, builderReport).
//
// The Review tab's account of one candidate and the run header's account of
// a Haskap fault. Served inside the page as an inline script after
// index.html's own (harness.ui.server.page_bytes), so it uses the page's
// helpers (el, md, mdInline, fact, roleName, builderShort, modelName, candidateName,
//   whenText, stageWord, reportButton) and its CAND_STATE table.
//
// What applies to a candidate (its state, the verdicts on it, the work the
// run did not reach, where a fault stopped the run) is the shared execution
// model's (lv.execution, built by harness.ui.execution) when the server sends
// it; reviewExec() reads it and, for a record without it, falls back on the
// per-candidate records the page already has. Nothing here asks a model to
// summarise: agents' reports are their own text, rendered safely by md()
// (elements and textContent only; HTML in a report shows as text).
const REVIEW_CSS = `
.rpt{display:flex;flex-direction:column;gap:6px;font-size:14px}
.rpt .md{color:var(--ink)}
.rpt .md p{margin:0 0 6px}
.rpt .md ul,.rpt .md ol{margin:2px 0 6px;padding-left:20px}
.rpt .md li{margin:2px 0}
.rpt .md h3,.rpt .md h4,.rpt .md h5{font-size:14px;margin:10px 0 4px}
.rpt .md pre{font-size:12.5px;overflow:auto;max-height:360px}
.rpt-who{font-size:12.5px;color:var(--dim)}
.rpt-more{font-size:14px}
.rpt-more > summary{cursor:pointer;color:var(--link);width:max-content;max-width:100%}
.rpt-more[open] > summary{margin-bottom:6px}
.rpt:has(> .rpt-more[open]) > [data-part=report-lead]{display:none}
.rpt-more .rpt-sub{font-weight:600;margin:10px 0 2px}
/* A finding names files and test ids with no spaces: they wrap, never widen the page. */
.attention .attn{min-width:0;overflow-wrap:anywhere}
.rv-findings{margin:4px 0 0;padding-left:18px}
.rv-findings li{overflow-wrap:anywhere;margin:2px 0}
.witness{display:block;width:fit-content;max-width:100%;font-size:12.5px;margin-top:6px;padding:1px 8px;border:1px solid currentColor;border-radius:8px}
.witness[data-witness=reproduced]{color:var(--st-failed)}
.witness[data-witness=inconclusive],.witness[data-witness=witness_passed],.witness[data-witness=not_run]{color:var(--st-warning)}
.rv-family{font-size:12.5px;color:var(--dim);margin:2px 0 0}
.fault-why{margin:4px 0 0}
.fault-more{font-size:14px;margin-top:6px}
.fault-more > summary{cursor:pointer;color:var(--link);width:max-content;max-width:100%}
.fault-more dl{margin:8px 0}
.fault-more .pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px}
.fault-more ul{margin:2px 0;padding-left:18px} .fault-more li{overflow-wrap:anywhere}
.fault-more .review-facts dd{overflow-wrap:anywhere;min-width:0}
`;
// Adds REVIEW_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'review-css'; s.textContent = REVIEW_CSS; document.head.append(s); })();

// States the shared model may give a candidate that the page's own table
// (CAND_STATE) does not have yet.
if (typeof CAND_STATE === 'object') {
  CAND_STATE.interrupted = CAND_STATE.interrupted || ['warn', 'Interrupted'];
  CAND_STATE.not_reached = CAND_STATE.not_reached || ['', 'Not reached'];
}

// ------------------------------------------------------------ the adapter
// Answers questions about run view lv's candidates and fault from the shared execution model
//   (lv.execution) when the record has it, else from what the page already has. The fallback
//   decides nothing new: a candidate the records left "being checked" or "being reviewed" in a run
//   that has ended was interrupted there.
// Returns: {state(c), notReached(c), reviews(c), faultWhere()}; it sends no request.
function reviewExec(lv){
  const x = lv.execution || null;
  const ended = !lv.running;
  // The execution model's entry for candidate c (by key, else by round and candidate id), or null.
  const ofCand = c => {
    const m = x && x.candidates;
    if (!m) return null;
    if (Array.isArray(m)) return m.find(y => y.key === c.key || (y.round === c.round && y.candidate_id === c.candidate_id)) || null;
    return m[c.key] || null;
  };
  return {
    // Candidate c's state: the model's, else c.state, read as 'interrupted' when the run has ended
    // while c was being checked or reviewed.
    state(c){
      const own = ofCand(c);
      if (own && own.state) return own.state;
      return ended && ['checking', 'in_review'].includes(c.state) ? 'interrupted' : c.state;
    },
    // The steps this candidate did not get, each {label, state, reason}:
    // interrupted (the run stopped in it), not_reached (it stopped before it)
    // or skipped (a recorded condition). The model's list, else the
    // candidate's own (lv.candidates[].missing), else what the page can tell.
    notReached(c){
      const own = ofCand(c);
      const norm = xs => xs.map(w => typeof w === 'string' ? {label: w, state: 'not_reached', reason: ''}
        : {label: w.label || w.step || '', state: w.state || 'not_reached', reason: w.reason || ''});
      if (own && Array.isArray(own.not_reached)) return norm(own.not_reached);
      if (Array.isArray(c.missing)) return norm(c.missing);
      if (this.state(c) !== 'interrupted') return [];
      const out = [];
      const want = c.expected_reviews || 2, got = (c.reviews || []).length;
      if (got < want) out.push({label: (want - got) + ' review' + (want - got === 1 ? '' : 's'), state: 'not_reached', reason: ''});
      return out;
    },
    // The reviews that apply to this candidate (never another round's).
    reviews(c){
      const own = ofCand(c);
      const mine = (c.reviews || []).filter(r => r.round == null || r.round === c.round);
      // The model lists the verdicts that apply to this candidate; a review it does not list is not shown as this one's.
      return own && Array.isArray(own.verdicts) ? mine.filter(r => own.verdicts.some(v => v.role === r.role && (v.round == null || v.round === c.round))) : mine;
    },
    // Where the fault stopped the run, in words ("while running the
    // acceptance tests on round 2's candidate"), and whether the records
    // establish it.
    faultWhere(){
      const f = x && (x.fault || x.stopped);
      if (f && (f.where_plain || f.where)) return {text: f.where_plain || f.where, established: f.established !== false, basis: f.basis || ''};
      return null;
    },
  };
}

// ------------------------------------------------------------ reports
// Builds an agent's report: its first paragraph in place, the whole of it (and any further
//   sections) behind one expansion; a short single-paragraph report is shown whole. Rendered by
//   md() (elements and text only).
// Inputs: text is the report; opts is {who (labels it as the agent's own account), key (the
//   details' remembered state), more (the expansion's label), sections ([title, body] pairs; an
//   array body becomes a list)}.
// Returns: the element.
function reportBlock(text, opts){
  const o = opts || {}, t = String(text || '').replace(/\r\n?/g, '\n').trim();
  const w = el('div', 'rpt'); w.dataset.part = 'agent-report';
  if (o.who) { const h = el('div', 'rpt-who', o.who); w.append(h); }
  const blocks = t.split(/\n\s*\n/).filter(b => b.trim());
  const extra = (o.sections || []).filter(s => s && s[1] && String(s[1]).trim());
  const long = t.length > 500 || blocks.length > 1 || extra.length;
  if (!long) { w.append(md(t)); return w; }
  let lead = blocks[0] || '';
  // A first block that is a list or a heading is shown as it is, shortened.
  if (lead.length > 420) lead = lead.slice(0, 400).replace(/\s+\S*$/, '') + '…';
  const l = md(lead); l.dataset.part = 'report-lead'; w.append(l);
  const d = el('details', 'rpt-more'); d.dataset.part = 'report-more'; if (o.key) d.dataset.key = o.key;
  const lines = t.split('\n').length;
  d.append(el('summary', null, (o.more || 'Full report') + ' (' + lines + ' line' + (lines === 1 ? '' : 's') + ')'));
  d.append(md(t));
  for (const [title, body] of extra) { d.append(el('div', 'rpt-sub', title)); d.append(md(Array.isArray(body) ? body.map(b => '- ' + b).join('\n') : body)); }
  w.append(d);
  return w;
}
// Builds the builder's own account of what changed in candidate c, with its tests and notes folded.
// Returns: the section, or null when the builder said nothing about what changed.
function builderReport(c){
  const s = c.builder_said || {};
  if (!s.what_changed) return null;
  const sec = el('div', 'said3'); sec.dataset.part = 'what-changed';
  const files = (c.files || []).length;
  const who = builderShort(c.builder_id) + '’s own account' + (files ? ' · ' + files + ' file' + (files === 1 ? '' : 's')
    + (c.lines_changed ? ', ' + Number(c.lines_changed).toLocaleString() + (Number(c.lines_changed) === 1 ? ' line' : ' lines') + ' changed' : '') : '');
  sec.append(reportBlock(s.what_changed, {who, key: 'built-' + c.key, more: 'Full report',
    sections: [['Tests it added', s.test_added], ['Its notes', (s.observations || c.observations || []).length ? (s.observations || c.observations) : '']]}));
  if (s.cut) { const n = el('div', 'dim', 'The report is longer than the page shows; the whole answer is kept in the run’s records (the builder’s step in Activity, Raw records).');
    n.dataset.part = 'report-cut'; (sec.querySelector('.rpt-more') || sec).append(n); }
  return sec;
}

// ------------------------------------------------------------ reviews
const FAMILY_WORD = {anthropic: 'Anthropic', 'claude-code': 'Anthropic', openai: 'OpenAI', chatgpt: 'OpenAI',
  glm: 'Z.ai GLM', 'glm-coding': 'Z.ai GLM', zai: 'Z.ai GLM', kimi: 'Kimi', 'kimi-code': 'Kimi', moonshot: 'Kimi', google: 'Google'};
// A provider or route id as its model family's name (FAMILY_WORD), else the id itself.
const familyWord = f => FAMILY_WORD[String(f || '').toLowerCase()] || String(f || '');
// The model family of a "provider/model" id.
const familyOfModel = m => familyWord(String(m || '').split('/')[0]);
// Builds the line said once per candidate: what a review is, and which model families wrote and
// reviewed the change (c.lineage, the reviews' models). Returns the paragraph.
function familyNote(c, reviews){
  const wrote = [...new Set((c.lineage || []).map(familyWord).filter(Boolean))];
  const by = [...new Set((reviews || []).map(r => familyOfModel(r.model)).filter(Boolean))];
  let t = 'Reviews are a model’s judgement. Reviewers are not told who built the change';
  if (wrote.length) t += '; this code was written by ' + wrote.join(' and ') + ' models';
  if (by.length) t += ' and reviewed by ' + by.join(' and ') + ' models';
  const n = el('p', 'rv-family', t + '.'); n.dataset.part = 'model-family'; return n;
}
const WITNESS = {
  reproduced: 'Witness reproduced: re-run in a clean copy, it failed as the reviewer claimed',
  witness_passed: 'Witness not reproduced: re-run in a clean copy, it passed; the block stands as the reviewer’s judgement',
  inconclusive: 'Witness inconclusive: the re-run did not settle it; the block stands as the reviewer’s judgement',
  not_run: 'Witness not re-run; the block stands as the reviewer’s judgement'};
// Builds a blocking review's card: its findings shown in place (else the first paragraph of its
//   reasoning), whether the review is invalid, the witness re-run outcome, and the full reasoning
//   and evidence folded.
// Inputs: r is the review; key is the details element's remembered-state key.
// Returns: the element.
function blockCard(r, key){
  const item = el('div', 'attn'); item.dataset.part = 'finding'; item.dataset.role = r.role || '';
  item.append(el('b', null, roleName(r.role) + ' blocked'));
  // Of another tree than the candidate's commit (harness.review.tree_binding): not the work's.
  if (r.invalid) { const x = el('div', 'warn', 'Invalid: this review ' + r.invalid + '. Its block is not the change’s.');
    x.dataset.part = 'review-invalid'; item.append(x); }
  const fs = r.findings || [];
  if (fs.length) { const ul = el('ul', 'rv-findings'); ul.dataset.part = 'blocking-findings';
    for (const f of fs) { const li = el('li'); mdInline(li, String(f)); ul.append(li); } item.append(ul); }
  else if (r.reasoning) item.append(md(String(r.reasoning).split(/\n\s*\n/)[0]));
  const wo = r.evidence_outcome && WITNESS[r.evidence_outcome] ? r.evidence_outcome : 'not_run';
  const w = el('span', 'witness', WITNESS[wo]); w.dataset.witness = wo; w.dataset.part = 'witness'; item.append(w);
  const d = el('details', 'rv-more'); d.dataset.key = key;
  d.append(el('summary', null, 'Full reasoning and evidence'));
  if (r.reasoning) d.append(md(r.reasoning));
  if (r.evidence_claim) { const c = el('div'); c.append(el('b', null, 'Its witness claims: ')); mdInline(c, r.evidence_claim); d.append(c); }
  if (r.evidence_detail) d.append(el('div', 'dim', 'The re-run: ' + r.evidence_detail));
  if (r.model) d.append(el('div', 'dim', 'Reviewed by ' + modelName(r.model) + '.'));
  item.append(d);
  return item;
}

// ------------------------------------------------------------ the fault
// The header's short account of a run Haskap itself stopped (lv.fault, harness.ui.fault_view): what
// stopped, where when the records establish it, what is saved and whether it can be resumed. The
// error itself is in the technical details below it and in the troubleshooting report.
//
// Words for round `round`'s candidate, plural when that round has more than one.
function roundsCands(lv, round){
  const n = (lv.candidates || []).filter(c => c.round === round).length;
  return 'round ' + round + '’s candidate' + (n > 1 ? 's' : '');
}
// The header's {tone, head, why} for a run stopped by a Haskap fault (lv.fault), or null when there
// is none. The where is said as established or as inferred, as the execution model marks it.
function faultHead(lv){
  const f = lv.fault; if (!f) return null;
  const ex = reviewExec(lv), where = ex.faultWhere();
  const last = Math.max(0, ...(lv.candidates || []).map(c => c.round));
  let why = 'Haskap stopped with an internal fault';
  if (where && where.established) why += ' while running ' + where.text.replace(/\.$/, '') + '.';
  else if (where) why += ', most likely while running ' + where.text.replace(/\.$/, '') + ' (inferred; the records do not show it exactly).';
  else why += (last ? ' after ' + roundsCands(lv, last) + ' was built' + ((lv.candidates || []).some(c => c.round === last && c.tests && c.tests.passed != null) ? ' and tested' : '') : '')
    + '. The records do not say which step was running.';
  const saved = (f.saved || []).filter(s => s.round === last);
  const keep = saved.length ? roundsCands(lv, last).replace(/^r/, 'R') + ' and all of the run’s records are saved.' : 'All of the run’s records are saved.';
  return {tone: 'err', head: 'Stopped by a Haskap fault', why: why + ' ' + keep
    + (f.resumable ? ' It can be resumed.' : ' It cannot be resumed; start the task again.')};
}
// Builds the fault's "Technical details" block (error, when, stage, where, paths, records, saved
//   candidates, the resume command when resumable, the troubleshooting report download).
// Returns: the details element, or null when lv has no fault.
function faultDetails(lv){
  const f = lv.fault; if (!f) return null;
  const d = el('details', 'fault-more'); d.dataset.part = 'fault-details'; d.dataset.key = 'fault-' + lv.run_id;
  d.append(el('summary', null, 'Technical details'));
  const dl = el('dl', 'review-facts');
  const err = el('div', 'pre', f.error || '(no message was recorded)'); err.dataset.part = 'fault-error';
  fact(dl, 'Error', err);
  fact(dl, 'When', f.at ? whenText(f.at) : 'not recorded');
  fact(dl, 'Stage recorded', f.stage ? stageWord(f.stage) : 'none: the record does not name one');
  const where = reviewExec(lv).faultWhere();
  if (where) fact(dl, 'Where', where.text + (where.basis ? '. ' + where.basis : where.established ? '' : ' (inferred)'));
  if ((f.paths || []).length) { const ul = el('ul'); for (const p of f.paths) ul.append(el('li', 'mono', p)); fact(dl, 'Paths it names', ul); }
  fact(dl, 'Run records', f.run_dir + ' · ' + f.records + ' record' + (f.records === 1 ? '' : 's'));
  if ((f.saved || []).length) { const ul = el('ul');
    for (const s of f.saved) ul.append(el('li', null, 'Round ' + s.round + ': ' + candidateName(s.candidate_id) + ' · commit ' + String(s.commit).slice(0, 12)));
    fact(dl, 'Saved candidates', ul); }
  if (f.resumable) { const r = el('div', 'pre', '.venv/bin/harness resume ' + lv.run_id); r.dataset.part = 'fault-resume'; fact(dl, 'To resume', r); }
  d.append(dl);
  const rb = reportButton('run', lv.run_id); const b = rb.querySelector('button'); if (b) b.id = 'download-report-fault';
  d.append(el('div', 'dim', 'The troubleshooting report keeps the error and every record of the run, secrets removed.'), rb);
  return d;
}
