// harness/ui/page/trust.js
// Purpose: Draws the run's Review tab: the final candidate's summary and five folded evidence sections, and earlier candidates folded.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html runTabs (reviewTab), openOp
//   (revealReview, reviewRefOf); page/changes.js changeTabs, approveTabCandidate, apvCriteria
//   (finalCandidate) and verdictLine, apvReviewLine, apvDecision (reviewVerdict, reviewSummary),
//   apvCandidate (testRunLine, testRunFacts), apvExceptions (criterionTests); it draws page/changes.js revisionCompare on a
//   revision run's Review tab.
//
// The Review tab: "is it correct, and what evidence supports that?", for the
// final candidate only. A summary first: the review's state, one row per result
// (tests, each review, acceptance criteria, other checks, documentation,
// integrity, scope) and what is outstanding, each said once. Then five folded
// sections (acceptance criteria, independent reviews, automated checks,
// documentation validation, integrity and scope), each with its source,
// limitations and the action needed, and one line per item with everything
// long behind its own "Details". No approval control. Earlier rounds' candidates
// are one folded section at the bottom. The honesty rules: a criterion not yet
// due is not failed; a criterion with no evidence is unverified, not failed; a
// reviewer's account is never an objective check; a set-aside (wrong-tree)
// review is not a review of this change; a reproduced witness is said apart
// from a block with no evidence re-run; only the reviews of this candidate count
// (reviewExec, page/review.js).
// Served inside the page as an inline script after index.html's own
// (harness.ui.server.page_bytes), so it uses the page's helpers and tables (el, md, sentence,
// CAND_STATE, FINAL_CHECK, finalChecks, specialistCard, standingOk, ...). Everything here only
// draws what the run's records say: approval and publishing are enforced by the server.
const TRUST_CSS = `
.rv-verdict{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;padding:10px 12px;border:1px solid var(--line);border-radius:var(--r-box,8px);margin-bottom:6px}
.rv-verdict[data-tone=ok]{border-left:4px solid var(--st-completed)}
.rv-verdict[data-tone=warn]{border-left:4px solid var(--st-warning)}
.rv-verdict[data-tone=err]{border-left:4px solid var(--st-failed)}
.rv-verdict .vword{font-weight:600;font-size:15px}
.rv-verdict .vwhy{min-width:0;overflow-wrap:anywhere}
.rv-cand{font-size:13px;color:var(--dim);overflow-wrap:anywhere;margin:2px 0 8px}
.ck-group{margin:12px 0 4px}
.ck-group > h3{font-size:14px;margin:0 0 4px;display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}
.ck-group > h3 .ck-sum{font-weight:400;color:var(--dim);font-size:13px}
.ck-list{list-style:none;margin:0;padding:0;display:grid;gap:2px}
.ck-item{padding:4px 2px;border-bottom:1px solid var(--line);min-width:0}
.ck-item:last-child{border-bottom:0}
.ck-row{display:grid;grid-template-columns:18px minmax(0,1fr) auto;gap:2px 8px;align-items:baseline}
.ck-row .st-ic{align-self:center}
.ck-text{min-width:0}
.ck-head{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rv-cand .cand-title{font-size:13.5px!important;font-weight:600;color:var(--ink)!important;display:inline}
.ck-text .ck-label{font-weight:600}
.ck-line{display:block;color:var(--dim);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ck-item[data-state=failed] .ck-word{color:var(--st-failed)}
.ck-item[data-state=passed] .ck-word{color:var(--st-completed)}
.ck-more > summary{cursor:pointer;color:var(--link);font-size:13px;white-space:nowrap}
.ck-more[open] > summary{margin-bottom:6px}
.ck-more .spec-card{margin-top:0}
.ck-body{grid-column:2/-1;min-width:0;overflow-wrap:anywhere;font-size:14px}
.ck-body:empty{display:none}
.ck-note{color:var(--dim);font-size:13px;margin:4px 0 0}
/* The decision dashboard: the summary rows, then the folded sections. */
.rv-dash{border:1px solid var(--line);border-radius:var(--r-box,8px);padding:10px 12px;display:grid;gap:4px}
.rv-dash > .rv-verdict{border:0;padding:0;margin:0;align-items:flex-start}
/* The state's mark stays beside its words on a phone. */
.rv-dash > .rv-verdict > .st-ic{flex:none;margin-top:3px}
.rv-dash > .rv-verdict > .vword{flex:1 1 12em;min-width:0}
.rv-dash > .rv-cand{margin:0}
.rv-dash > .rv-why{margin:0;font-size:13.5px;overflow-wrap:anywhere}
.rv-rows{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:1px 14px;margin:4px 0 0;font-size:14px}
.rv-row{display:contents}
.rv-row > dt{display:flex;align-items:center;gap:6px;color:var(--dim);margin:0;white-space:nowrap}
.rv-row > dd{margin:0;min-width:0;overflow-wrap:anywhere}
.rv-row .rv-go{font-size:14px;text-align:left;padding:0;color:var(--ink);text-decoration:none}
.rv-row .rv-go:hover,.rv-row .rv-go:focus-visible{text-decoration:underline}
.rv-row[data-tone=err] > dd .rv-go{color:var(--st-failed)}
.rv-row[data-tone=warn] > dd .rv-go{color:var(--st-warning)}
.rv-row.rv-out > dt{color:var(--ink);font-weight:600}
.rv-secs{display:grid;gap:4px}
.rv-sec{border:1px solid var(--line);border-radius:var(--r-box,8px);margin:0}
.rv-sec > summary{display:flex;align-items:center;gap:8px;padding:6px 10px;cursor:pointer}
.rv-sec > summary > h3{font-size:15px;margin:0}
/* In the sections nothing is cut: a criterion's text and a reason wrap; Run check and Details stay
   at the row's first line. */
.rv-sec .ck-head{font-size:14px;white-space:normal;overflow:visible;text-overflow:clip;display:block;overflow-wrap:anywhere}
.rv-sec .ck-line{font-size:13px;white-space:normal;overflow:visible;text-overflow:clip;display:block;overflow-wrap:anywhere}
.rv-sec .ck-row{align-items:start}
.rv-sec .ck-row .st-ic{align-self:start;margin-top:3px}
.rv-sec .ck-acts{align-self:start}
.rv-sec-body{padding:0 10px 8px}
.rv-facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;margin:0 0 6px;font-size:13px}
.rv-facts > dt{color:var(--dim);margin:0}
.rv-facts > dd{margin:0;min-width:0;overflow-wrap:anywhere}
.ck-acts{display:flex;align-items:baseline;gap:8px;justify-self:end}
.ck-acts > button.small{padding:1px 8px;font-size:12.5px}
.rv-scope{display:grid;gap:6px;margin-top:6px;font-size:13px}
.rv-scope-head{font-weight:600}
.rv-scope-group[data-tone=err] > .rv-scope-head{color:var(--st-failed)}
.rv-scope-group[data-tone=warn] > .rv-scope-head{color:var(--st-warning)}
.rv-files{margin:2px 0 0;padding-left:18px}
.rv-files li{overflow-wrap:anywhere}
@media (max-width:640px){.rv-rows{column-gap:10px}.rv-row > dt{white-space:normal}
  .rv-facts{grid-template-columns:minmax(0,1fr)}.rv-facts > dd{margin-bottom:4px}}
.rv-earlier > summary{cursor:pointer;font-weight:600}
.rv-earlier .rv-round > summary{cursor:pointer}
.rv-earlier .rv-round{margin:6px 0 6px 8px}
@media (max-width:640px){.ck-line,.ck-head{white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}}
`;
// Adds TRUST_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'trust-css'; s.textContent = TRUST_CSS; document.head.append(s); })();

// The candidate the run's verdict is about: the one taken forward (lv.focus), else the last one
// built; null when there is none.
function finalCandidate(lv){
  const cands = lv.candidates || [];
  return cands.find(x => x.key === lv.focus) || cands[cands.length - 1] || null;
}
// A text's first sentence when it is at least 24 characters, else the whole text; cut near n
// (default 220) characters.
const firstLine = (t, n) => { const s = String(t || '').replace(/\s+/g, ' ').trim();
  const m = /^(.+?[.!?])(\s|$)/.exec(s); const f = m && m[1].length >= 24 ? m[1] : s;
  return f.length > (n || 220) ? f.slice(0, (n || 220) - 10).replace(/\s+\S*$/, '') + '…' : f; };
// A criterion's evidence state: [checklist state, status mark, words]. A reviewer's account is never
// an objective check, and a criterion with no evidence is unverified, never failed. The keys are the
// server's (harness.ui.evidence_view); not_yet_due is a milestone loop's criterion a later
// milestone builds.
const EVIDENCE = {verified_by_check: ['passed', 'completed', 'Verified by an objective check'],
  supported_by_execution: ['passed', 'completed', 'Supported by recorded execution evidence'],
  reviewer_only: ['warning', 'warning', 'Reviewer-supported only'],
  unverified: ['warning', 'warning', 'Unverified'], failed: ['failed', 'failed', 'Failed'],
  not_applicable: ['skipped', 'skipped', 'Not applicable'], not_yet_due: ['skipped', 'planned', 'Not yet due']};
// The words for a milestone loop's tests of a later milestone: "not yet due" while the run can still
// reach it, "not reached" once it ended for good (d.reachable false: harness.ui.due_view.later_word).
function laterWord(d){ return d && d.reachable === false ? 'not reached' : 'not yet due'; }
// Why such tests are not counted, in words, as laterWord(d) names them.
function laterWhy(d){ return d && d.reachable === false ? 'the run ended before the milestone that checks them'
  : 'a later milestone or the final verification checks them'; }
// A criterion's acceptance class as the server gives it (harness.decide.completeness
//   acceptance_class: the evidence row's class, else the completeness criterion's), or not yet due:
//   the checklist state and status mark of each.
const CLASS_MARK = {verified: ['passed', 'completed'], reviewer_supported: ['warning', 'warning'],
  unverified: ['warning', 'warning'], failed: ['failed', 'failed'], not_applicable: ['skipped', 'skipped'],
  not_yet_due: ['skipped', 'planned']};
// Returns: {key (a CLASS_MARK key, '' when the server gave none), label} for criterion x with its
//   evidence row e and evidence state ev (criterionEvidence).
function criterionClass(x, e, ev){
  if (ev.state === 'not_yet_due') return {key: 'not_yet_due', label: 'Not yet due'};
  const from = e && e.class ? e : x.class ? x : null;
  return from ? {key: from.class, label: from.class_label} : {key: '', label: ''};
}
// The tests or check of evidence row e (harness.ui.evidence_view), in words: the recorded tests with
//   their results; else the tests Run verification would run (e.verification.tests), by file, "not
//   yet run on this candidate"; else its objective check; '' when none is linked.
function criterionTests(e){
  const rec = (e.tests || []).map(t => t.id + (t.result ? ' (' + String(t.result).replace(/_/g, ' ') + ')' : ''));
  if (rec.length) return rec.join('; ');
  const by = new Map();
  for (const id of (e.verification || {}).tests || []) { const f = String(id).split('::')[0]; by.set(f, (by.get(f) || 0) + 1); }
  if (by.size) return [...by].map(([f, n]) => f + ': ' + plural(n, 'test')).join('; ') + ' (not yet run on this candidate)';
  return (e.check && e.check.label) || '';
}
// The server's evidence account of the run (lv.evidence) when it is about candidate c, else null.
const evidenceFor = (lv, c) => { const e = lv.evidence;
  return e && c && (!e.candidate || !e.candidate.candidate_id || e.candidate.candidate_id === c.candidate_id
    || e.candidate.candidate_id === c.build_candidate_id) ? e : null; };
// Criterion x's evidence state and its reason: the server's (row e's state and reason, else x's
//   evidence_state and evidence_reason; unverified when neither is one). A not_yet_due criterion
//   stays that unless the server found it failed or verified. With a server row, its reason is the
//   only one said (the page adds a failing test's cause it leaves out, nothing else).
// Returns: {state (an EVIDENCE key), reason}.
function criterionEvidence(x, e){
  const fail = (x.failures || [])[0], first = (x.evidence || []).find(t => typeof t === 'string') || '';
  const said = e && EVIDENCE[e.state] ? e.state : EVIDENCE[x.evidence_state] ? x.evidence_state : '';
  const why = e && EVIDENCE[e.state] ? e.reason || '' : x.evidence_reason;
  const state = x.status === 'not_yet_due' && !['failed', 'verified_by_check'].includes(said) ? 'not_yet_due' : said || 'unverified';
  // The server's reason, with a failing test's recorded cause when it leaves that out.
  const cause = state === 'failed' && fail && fail.cause && !String(why || '').includes(fail.cause) ? ' Its recorded cause: ' + fail.cause : '';
  // Ended with a stop, never capitalised: a reason can start with a path.
  const stop = t => /[.!?]$/.test(t) ? t : t + '.';
  const reason = (why || (e && EVIDENCE[e.state])) && state === said ? (why ? stop(String(why)) : '') + (cause ? stop(cause) : '')
    : state === 'failed' ? (fail ? 'Failing test ' + fail.test + ': ' + (fail.cause || 'no cause recorded') : first || 'A check that names it failed.')
    : state === 'reviewer_only' ? 'Only a reviewer’s account supports it; no test or check names it.'
    : state === 'unverified' ? (x.status === 'unverified' ? 'Its acceptance test has no result on this change.' : 'No test, check or execution record names it.')
    : state === 'not_yet_due' ? (x.notes || [])[0] || 'A later milestone or the final verification checks it.'
    : first || (x.notes || [])[0] || '';
  return {state, reason};
}
// A documentation result: [checklist state, status mark, words]. The keys are the server's
// (evidence.documentation.results), and links_not_applicable, not_applicable and failed for what
// docStates reads from a timeline entry's counts (an earlier candidate's update).
const DOC_STATE = {updated: ['passed', 'completed', 'Updated'], links_verified: ['passed', 'completed', 'Links verified'],
  links_broken: ['failed', 'failed', 'Links broken'], links_not_applicable: ['skipped', 'skipped', 'No links to check'],
  examples_executed: ['passed', 'completed', 'Examples executed'], examples_failed: ['failed', 'failed', 'Examples failed'],
  examples_parsed_not_executed: ['skipped', 'skipped', 'Examples parsed, not executed'],
  examples_not_checked: ['warning', 'warning', 'Examples not checked'], examples_not_applicable: ['skipped', 'skipped', 'No examples'],
  examples_need_authorization: ['warning', 'warning', 'Examples need external authorization'],
  not_applicable: ['skipped', 'skipped', 'Not applicable'], failed: ['failed', 'failed', 'Failed']};
// The result of Documentation's update o as explicit states: the server's (ev.documentation.results)
//   when it sends them, else read from the counts the timeline entry records (o.doc: files, links and
//   file references checked, examples found, run, parsed). Nothing to count is "not applicable",
//   never "0 of 0 checked".
// Returns: [{state (a DOC_STATE key), words}], or null when neither is recorded.
function docStates(o, ev){
  const given = ev && ev.documentation && ev.documentation.ran !== false ? ev.documentation.results || [] : [];
  if (given.length) return given.filter(x => DOC_STATE[x.state]).map(x => ({state: x.state,
    words: (x.count != null && /^examples_/.test(x.state) ? plural(x.count, 'example') + ': ' : '')
      + sentence(x.detail || (x.state === 'updated' && (ev.documentation.files || []).length ? ev.documentation.files.join(', ') : DOC_STATE[x.state][2]))}));
  const d = o.doc; if (!d) return null;
  if (d.outcome === 'refused') return [{state: 'failed', words: 'It changed files that are not Markdown (' + (d.refused_files || []).join(', ') + '), so nothing was taken.'}];
  if (d.outcome === 'failed') return [{state: 'failed', words: 'The Documentation role gave no answer.'}];
  const files = d.files || [];
  if (!files.length) return [{state: 'not_applicable', words: 'No documentation file was changed, so there was nothing to check.'}];
  const out = [{state: 'updated', words: files.join(', ') + (d.outcome === 'taken_up' ? ' (taken up from the run it resumed)' : '') + '.'}];
  const n = d.links_checked + d.refs_checked, bad = d.links_broken + d.refs_missing;
  out.push(bad ? {state: 'links_broken', words: plural(bad, 'link or file reference', 'links or file references') + ' still broken'
      + (d.corrected ? ' after one correction turn' : '') + '.'}
    : n ? {state: 'links_verified', words: 'Haskap checked ' + plural(d.links_checked, 'relative link') + ' and ' + plural(d.refs_checked, 'file reference') + '; none is broken.'}
    : {state: 'links_not_applicable', words: 'The changed files have no relative links or file references.'});
  const ex = d.examples || {}, by = ex.not_executed_by_class || {};
  if (ex.executed) out.push({state: ex.failed ? 'examples_failed' : 'examples_executed', words: 'Haskap ran ' + plural(ex.executed, 'command')
    + ' from the changed files, confined and without network: ' + [ex.passed ? ex.passed + ' passed' : '', ex.failed ? ex.failed + ' failed' : '',
      ex.unavailable ? ex.unavailable + ' not installed' : ''].filter(Boolean).join(', ') + '.'});
  const parsed = (ex.code_blocks_parsed || 0) + (ex.reference_checked || 0) + (ex.syntax_checked || 0);
  if (parsed) out.push({state: 'examples_parsed_not_executed', words: plural(parsed, 'example') + ' checked by syntax or reference, not run'
    + (ex.checks_failed || ex.code_blocks_unparsed ? '; ' + ((ex.checks_failed || 0) + (ex.code_blocks_unparsed || 0)) + ' found wrong' : '') + '.'});
  const auth = (by.requires_credentials || 0) + (by.external_access || 0) + (by.consequential || 0);
  if (auth) out.push({state: 'examples_need_authorization', words: plural(auth, 'example') + ' not run: '
    + (auth === 1 ? 'it needs' : 'they need') + ' credentials, external access, or would change something outside the copy.'});
  if (!ex.executed && !parsed && !auth) out.push({state: 'examples_not_applicable', words: ex.found || ex.code_blocks
    ? 'The examples found are not commands Haskap runs or checks (mentioned in text, or fragments).' : 'The changed files have no commands or examples.'});
  return out;
}
const WITNESS_SHORT = {reproduced: 'witness reproduced in a clean copy',
  witness_passed: 'witness not reproduced (it passed when re-run); the block stands as the reviewer’s judgement',
  inconclusive: 'witness inconclusive; the block stands as the reviewer’s judgement',
  not_run: 'witness not re-run; the block stands as the reviewer’s judgement'};
// Final checks that index.html's FINAL_CHECK table does not name, in words
// (an entry the table already has is kept).
if (typeof FINAL_CHECK === 'object') {
  FINAL_CHECK['required_check:browser_acceptance'] = FINAL_CHECK['required_check:browser_acceptance'] || ['Browser acceptance: passed', 'Browser acceptance: failed'];
  FINAL_CHECK['required_check:acceptance_criteria'] = FINAL_CHECK['required_check:acceptance_criteria'] || ['Acceptance criteria: passed', 'Acceptance criteria: not all shown met'];
  FINAL_CHECK['required_check:app_launch'] = FINAL_CHECK['required_check:app_launch'] || ['The app started', 'The app did not start'];
}
const EV_ST = {passed: 'completed', failed: 'failed', skipped: 'skipped', running: 'running', waiting: 'waiting', warning: 'warning'};

// ------------------------------------------------------------ the suite run's record
// The suite run of candidate c as its provenance record says it (harness/record/check_provenance.py,
//   c.tests.provenance): {p, command, counts ("10 passed, 0 failed": passed and failed always, the
//   others when not zero; '' when the runner reported none), recorded}. Nothing is inferred: an
//   older run without the record has command ''.
function testRunOf(c){
  const p = (c.tests || {}).provenance || {}, n = p.counts || {};
  const counts = ['passed', 'failed', 'skipped', 'errors'].filter(k => typeof n[k] === 'number' && (n[k] || k === 'passed' || k === 'failed'))
    .map(k => n[k] + ' ' + (k === 'errors' && n[k] === 1 ? 'error' : k)).join(', ');
  return {p, command: p.command || '', counts, recorded: !!p.state};
}
// One line under the tests' row (Review and Approve): the command and the counts, or
//   "Test command not recorded.". Returns the element (data-part test-command).
function testRunLine(c){
  const r = testRunOf(c), l = el('span', 'ck-line'); l.dataset.part = 'test-command';
  if (!r.command) { l.append('Test command not recorded.'); return l; }
  l.append(el('code', null, r.command), r.counts ? ' · ' + r.counts + '.' : '');
  l.title = r.command + (r.counts ? ' · ' + r.counts : '');
  return l;
}
const TEST_STATE = {passed: 'Passed', failed: 'Failed', skipped: 'No tests ran', interrupted: 'Interrupted before it finished'};
// The record behind that line, for its Details: the command, exit status, result, the candidate it
//   ran on, who ran it and where its log is; then the output's last lines (secrets removed by the
//   server). Returns the element (data-part test-provenance).
function testRunFacts(c){
  const r = testRunOf(c), p = r.p, w = el('div'); w.dataset.part = 'test-provenance';
  if (!r.recorded) w.append(el('div', 'dim', 'Test command not recorded.'));
  else {
    const dl = el('dl', 'rv-facts'), cand = p.candidate || {}, from = p.reused_from || {};
    const no = 'Not recorded';
    rvFact(dl, 'Command', r.command ? el('code', null, r.command) : no);
    rvFact(dl, 'Exit status', typeof p.exit_code === 'number' ? String(p.exit_code) : no);
    rvFact(dl, 'Result', (TEST_STATE[p.state] || p.state) + (r.counts ? ': ' + r.counts : '')
      + (p.attempts > 1 ? ' (run ' + p.attempts + ' times)' : ''));
    rvFact(dl, 'Candidate', [cand.id, cand.commit ? 'commit ' + cand.commit.slice(0, 12) : '',
      cand.tree ? 'tree ' + cand.tree.slice(0, 12) : ''].filter(Boolean).join(' · ') || no);
    rvFact(dl, 'Ran by', p.source === 'earlier_candidate' ? 'Haskap, in run ' + (from.run_id || '?') + ' on the same tree; kept, not run again' : 'Haskap, in its sandbox');
    rvFact(dl, 'Evidence', p.evidence_path ? el('code', null, p.evidence_path) : no);
    w.append(dl);
  }
  if ((c.tests || {}).output) w.append(el('div', 'dim', 'Output, last lines:'), el('div', 'pre', c.tests.output));
  return w;
}

// ------------------------------------------------------------ the items
// Lists the checklist of candidate c as items {group (criteria, reviews, checks), state (passed,
//   failed, skipped, running, waiting, warning), st (the shared status), label, word, line, part,
//   key, ref, sub: () => an element under the line, more: () => the Details' content}. Nothing is drawn here, so the verdict line (here
//   and on the Approve tab) reads the same items the checklist shows.
// Inputs: lv is the run view; st the tab state (pub, publishable, integrity); final adds what
//   applies to the run's final candidate only (acceptance criteria with the server's evidence, the
//   integrity validation) and files acceptance and scope problems under their own sections.
// Returns: the item array. Sends no request.
function checkItems(lv, st, c, final){
  const pub = st.pub || {}, items = [], ops = lv.timeline || [];
  // Appends an item and returns it.
  const add = o => { items.push(o); return o; };
  const ex = typeof reviewExec === 'function' ? reviewExec(lv) : null;
  const revs = ex ? ex.reviews(c) : c.reviews || [];
  const valid = revs.filter(r => !r.invalid), setAside = revs.filter(r => r.invalid);
  const unreached = ex ? ex.notReached(c) : [];
  const stopped = unreached.filter(w => w.state === 'interrupted' || w.state === 'not_reached');
  const repro = !!c.reproduction;
  // Whether a record's candidate id is this candidate's (or its build candidate's).
  const mine = (id) => id === c.candidate_id || (!!c.build_candidate_id && id === c.build_candidate_id);

  // 1. The acceptance criteria: the run's final verdict, so the final candidate's only.
  const cm = final ? lv.completeness : null, evd = final ? evidenceFor(lv, c) : null;
  const rowOf = id => ((evd || {}).criteria || []).find(e => e.id === id) || null;
  if (cm && cm.total) for (const x of cm.criteria || []) {
    // Its evidence state (criterionEvidence): the word, its mark and one reason; the server's
    // evidence row, when there is one, also says where each piece came from and offers a check.
    // Its word and mark are its acceptance class, the server's (acceptance_class), as the
    // Approve tab counts it; the kind of evidence is said in its line and Details.
    const er = rowOf(x.id), ev = criterionEvidence(x, er), cls = criterionClass(x, er, ev);
    const [s, sx] = CLASS_MARK[cls.key] || EVIDENCE[ev.state], word = cls.label || EVIDENCE[ev.state][2];
    // A criterion shown met says what showed it (its first evidence line), the state's general
    // reason then in its Details; any other says why it is not shown met.
    const shown = ['verified_by_check', 'supported_by_execution'].includes(ev.state) && x.status === 'covered'
      && (x.evidence || []).find(t => typeof t === 'string');
    add({group: 'criteria', sec: 'criteria', state: s, st: sx, label: x.id, word: word.toLowerCase(), text: x.text, line: shown || ev.reason,
      part: 'criterion', key: x.id, status: x.status, evidence: ev.state, ref: 'criterion:' + x.id,
      notRun: ((er || {}).targeted || {}).could_not_run || '',
      check: (er ? er.check_available : x.check_available) ? {...((er || {}).check || x.check || {}), run: lv.run_id, criterion: x.id} : null, more: () => {
        const w = el('div'); w.append(el('p', null, x.id + ': ' + x.text));
        if (shown && ev.reason) w.append(el('p', 'dim', EVIDENCE[ev.state][2] + ': ' + ev.reason));
        // The record's evidence lines, then each piece of the server's account with its source and result.
        const src = ((er || {}).evidence || []).map(e => 'From ' + (e.source || e.kind) + ': ' + (e.detail || e.kind) + (e.result ? ' (' + e.result.replace(/_/g, ' ') + ')' : ''));
        const lines = [...(x.evidence || []), ...src, ...(x.notes || [])];
        if (er && er.targeted) lines.push('Targeted check ' + whenText(er.targeted.ts) + ': ' + er.targeted.result + (er.targeted.detail ? ', ' + er.targeted.detail : '') + '.');
        if (!lines.length && x.status !== 'covered') lines.push('No test, check, record or review names this criterion.');
        if (lines.length) { const ul = el('ul', 'evidence'); for (const t of lines) ul.append(el('li', null, t)); w.append(ul); }
        // The linked tests Run verification would run, when nothing recorded names them yet.
        const lt = er && !(er.tests || []).length && ((er.verification || {}).tests || []).length ? criterionTests(er) : '';
        if (lt) { const d = el('div', 'dim', 'Linked tests: ' + lt + '.'); d.dataset.part = 'linked-tests'; w.append(d); }
        if (er && er.check && (er.check.label || (er.check.checks || []).length)) w.append(el('div', 'dim', 'Its objective check: '
          + [er.check.label, ...(er.check.checks || [])].filter(Boolean).join('; ') + '.'));
        const fl = typeof cmpFailures === 'function' && cmpFailures(x, cm.not_judged); if (fl) w.append(fl);
        return w; }});
  }

  // 2. Each reviewer: passed or blocked, with its main finding; a block says whether its witness was reproduced.
  valid.forEach((r, i) => {
    const blocked = r.verdict === 'block', main = (r.findings || [])[0] || firstLine(r.reasoning);
    const wo = r.evidence_outcome && WITNESS_SHORT[r.evidence_outcome] ? r.evidence_outcome : 'not_run';
    add({group: 'reviews', state: blocked ? 'failed' : 'passed', st: blocked ? 'blocked' : 'completed', label: roleName(r.role),
      word: blocked ? 'blocked' : 'passed', line: blocked ? firstLine(main, 160) + ' · ' + WITNESS_SHORT[wo] : firstLine(main),
      part: 'review-check', key: r.role, witness: blocked ? wo : '', ref: 'review:' + c.round + ':' + r.role,
      more: () => blocked && typeof blockCard === 'function' ? blockCard(r, 'rv-' + c.key + '-' + i) : passDetail(r)});
  });
  // Set aside (it examined another tree than this candidate's commit): one line, never counted as a review of it.
  if (setAside.length) add({group: 'reviews', state: 'skipped', st: 'skipped', label: 'Set aside',
    word: plural(setAside.length, 'review'),
    line: setAside.map(r => roleName(r.role) + ': ' + r.invalid).join('; ') + '. Not counted as reviews of this change.',
    part: 'review-set-aside', key: 'set-aside', more: () => { const ul = el('ul', 'evidence');
      for (const r of setAside) { const li = el('li', null, roleName(r.role) + ': ' + r.invalid + '.'); if (r.reasoning) li.append(md(r.reasoning)); ul.append(li); }
      return ul; }});
  const got = valid.length, want = c.expected_reviews || 2;
  if (repro) add({group: 'reviews', state: 'skipped', st: 'skipped', label: 'Reviews', word: 'not run on a reproduction',
    line: 'A reproduction is never offered; the repair built on it is reviewed.', part: 'reproduction-reviews'});
  else if (c.reviews_skipped) add({group: 'reviews', state: 'skipped', st: 'paused', label: 'Reviews not run: ' + c.reviews_skipped,
    word: '', line: '', part: 'finding', key: 'reviews-skipped'});
  // Work the run stopped before reaching is said as that, not as missing.
  else if (stopped.length) add({group: 'reviews', state: 'skipped', st: 'not_reached', label: 'Not finished, because the run stopped',
    word: '', line: stopped.map(w => w.label + ' (' + (w.state === 'interrupted' ? 'interrupted' : 'not reached') + ')').join(', ')
      + '. Nothing has judged this candidate yet beyond the checks below.', part: 'finding', key: 'not-reached'});
  // A milestone loop reviews at its final verification, not at each milestone: not missing here.
  else if (c.reviews_at && !got) add({group: 'reviews', state: 'skipped', st: 'skipped', label: 'Reviews', word: 'not at this step',
    line: sentence(c.reviews_at), part: 'reviews-at'});
  else if (got < want && lv.running) add({group: 'reviews', state: 'running', st: 'running', label: 'Reviews',
    word: (want - got) + ' still working', line: '', part: 'review-running'});
  // Reviews made and set aside (wrong tree) are said on their own line above, not as missing.
  else if (got < want && !setAside.length) add({group: 'reviews', state: 'failed', st: 'failed', label: 'Reviews',
    word: (want - got) + ' of ' + want + ' missing', line: 'Fewer reviews than the workflow requires were recorded.', part: 'finding', key: 'reviews-missing'});
  for (const w of unreached) add({group: 'reviews', state: 'skipped', st: w.state === 'interrupted' ? 'interrupted' : w.state === 'skipped' ? 'skipped' : 'not_reached',
    label: w.label, word: ({interrupted: 'interrupted', not_reached: 'not reached', skipped: 'skipped'}[w.state] || w.state),
    line: w.reason || '', part: 'not-reached', key: w.state});

  // 3. The checks: tests, the regression check, acceptance tests, specialists, dependencies, documentation, the final checks.
  const t = c.tests || {}, nyd = t.not_yet_due || [];
  if (repro) {
    const said = c.reproduction_said || {tests: {state: 'skipped', label: 'The reproduction: Haskap’s run on the original version is not recorded yet', detail: ''},
      regression: {state: 'skipped', label: 'Regression check: not run on a reproduction build', detail: ''}};
    add({group: 'checks', state: said.tests.state, st: EV_ST[said.tests.state] || 'skipped', label: said.tests.label, word: '',
      line: said.tests.detail || '', part: 'reproduction-tests', more: t.output ? () => el('div', 'pre', t.output) : null});
    add({group: 'checks', state: said.regression.state, st: EV_ST[said.regression.state] || 'skipped', label: said.regression.label, word: '',
      line: said.regression.detail || '', part: 'reproduction-regression'});
  } else {
    // Not applicable by the final checks (c.tests.not_applicable, their reason): said as they say it.
    const s = t.passed === true || t.passed_where_due ? 'passed' : t.not_required || t.not_applicable ? 'skipped' : t.passed === false ? 'failed' : lv.running ? 'running' : 'skipped';
    const failing = (t.due_failed || []).length ? t.due_failed : t.failing || [];
    add({group: 'checks', state: s, st: EV_ST[s], word: '', sub: () => testRunLine(c),
      label: t.passed === true ? 'Tests passed' : t.passed_where_due ? 'Tests pass where due' : t.not_required ? 'No tests to run (none were required)'
        : t.not_applicable ? 'Tests not applicable: ' + t.not_applicable : t.found_none ? 'No tests found to run' : t.passed === false ? 'Tests fail' : lv.running ? 'Tests not run yet' : 'Tests not run',
      // A milestone's tests a later milestone builds are not yet due: never said as failing.
      line: [failing.length && t.passed === false && !t.passed_where_due ? 'Failing: ' + failing.join(', ') : '',
        nyd.length ? nyd.length + ' ' + laterWord(t) + (nyd.length <= 3 ? ': ' + nyd.join(', ') : '') : '',
        t.flaky ? 'suspected flaky' : ''].filter(Boolean).join(' · '),
      part: 'tests-check', more: () => { const w = el('div');
        if (nyd.length) w.append(el('div', 'dim', sentence(laterWord(t)).replace(/\.$/, '') + ' (' + laterWhy(t) + '): ' + nyd.join(', ')));
        w.append(testRunFacts(c)); return w; }});
    const exempt = (c.regression || {}).exempted;
    const reg = exempt ? ['skipped', 'Regression test ' + exempt.head, sentence(exempt.why)] : REGRESSION[(c.regression || {}).outcome];
    if (reg) add({group: 'checks', state: reg[0], st: EV_ST[reg[0]], label: reg[1], word: '',
      line: reg[0] === 'failed' ? (c.regression.detail || reg[2]) : reg[2], part: 'regression-check',
      // Verified: the check's own reason in its Details, which names what failed without the change.
      more: reg[0] === 'passed' && !exempt && c.regression.detail ? () => el('div', null, sentence(c.regression.detail)) : null});
  }
  // Acceptance tests written before building (a required check at the final checks: harness/decide/acceptance_gate.py),
  // one account per verification (harness.ui.due_view).
  const at = lv.acceptance_tests, run = at ? (at.runs || []).find(r => r.round === c.round && mine(r.candidate_id)) : null;
  if (run) {
    const due = run.due || {}, later = due.not_yet_due || {};
    // Whether acceptance test k (or its unparametrised name) is not yet due.
    const notDue = k => k in later || k.replace(/\[[^\]]*\]$/, '') in later;
    const results = Object.fromEntries(Object.entries(run.results).map(([k, v]) => [k, v !== 'passed' && notDue(k) ? AT_NOT_DUE : v]));
    for (const k of Object.keys(later)) if (!(k in results)) results[k] = AT_NOT_DUE;
    const sus = run.suspected || {}, counted = Object.entries(results).filter(([k, v]) => !(k in sus) && v !== AT_NOT_DUE);
    const ok = counted.filter(([, v]) => v === 'passed').length, n = counted.length, nLater = Object.keys(later).length;
    add({group: 'checks', state: ok === n ? 'passed' : 'warning', st: ok === n ? 'completed' : 'warning', label: 'Acceptance tests',
      word: ok + ' of ' + n + (nLater ? ' due' : '') + ' pass',
      line: [nLater ? nLater + ' ' + laterWord(due) + (due.milestone ? ' at ' + due.milestone : '') : '',
        Object.keys(sus).length ? Object.keys(sus).length + ' suspected test defect' + (Object.keys(sus).length === 1 ? '' : 's') + ', not counted' : '',
        'required check'].filter(Boolean).join(' · '),
      part: 'acceptance-check', ref: 'acceptance:' + c.round, more: () => {
        const card = el('section', 'spec-card');
        card.append(el('div', null, 'Acceptance tests written before building: ' + ok + ' of ' + n + (nLater ? ' due' : '') + ' pass on this change'
          + (nLater ? '; ' + nLater + ' ' + laterWord(due) + (due.milestone ? ' at ' + due.milestone : '') : '') + '.'));
        if (Object.keys(sus).length) { const s2 = el('div', 'warn'); s2.dataset.part = 'acceptance-suspected';
          s2.append(el('b', null, 'Suspected test defects, not counted against this change: '),
            document.createTextNode(Object.entries(sus).map(([k, v]) => k + ' (' + (v.cause || 'an exception') + ', raised in ' + (v.where || 'the test') + ')').join('; ')
              + '. They failed the same way on the base and on every candidate; the test engineer is asked to correct them.'));
          card.append(s2); }
        acceptanceResults(card, results, 'acceptance-all-' + c.candidate_id + '-' + c.round, run, lv.run_id);
        return card; }});
  }
  // The specialists' own checks on this revision (browser acceptance, inspection, simulation, ...).
  for (const x of (lv.specialists || []).filter(x => x.round === c.round && mine(x.candidate_id))) {
    const as = x.assertions || [], held = as.filter(a => a.passed).length, corr = (x.corrections || []).length;
    const word = (x.word || (SPEC_OUTCOME[x.outcome] || ['', x.outcome])[1] || '').toLowerCase();
    const failedNow = x.blocking || x.outcome === 'failed';
    add({group: 'checks', state: x.outcome === 'passed' ? 'passed' : failedNow ? 'failed' : x.outcome === 'reported' ? 'passed' : 'warning',
      st: x.state || (x.outcome === 'passed' ? 'completed' : failedNow ? 'failed' : 'warning'), label: x.label,
      // Its count from the record (harness/ui/check_words.py): withdrawn assertions are not
      // counted and are said as withdrawn, never as corrected; never "passed" beside a failure.
      word: x.count ? x.count.head : (as.length && as.length > held ? (x.outcome === 'failed' ? '' : word + ', ') + (as.length - held) + ' of ' + as.length + ' failed (' + held + ' held)'
        : word + (as.length ? ', ' + held + ' of ' + as.length + ' held' : '')) + (corr ? ' (' + plural(corr, 'selector') + ' corrected by the checker)' : ''),
      line: [x.reassessed ? 'Re-assessed under current rules (recorded at the time as ' + (x.reassessed.recorded || {}).outcome + ')' : '',
        ...(x.count ? x.count.notes || [] : []).map(n => n[0].toUpperCase() + n.slice(1)),
        x.blocking ? 'blocks this change' : x.authority === 'advisory' ? 'advisory' : '',
        (x.findings || []).length ? plural(x.findings.length, 'finding') : '',
        !as.length || x.outcome !== 'passed' ? firstLine(x.summary, 200) : ''].filter(Boolean).join(' · '),
      part: 'specialist-check', key: x.stage, ref: 'spec:' + c.round + ':' + (x.role || x.stage),
      more: () => specialistCard(lv, x)});
  }
  // The dependency check, from the final checks' record (or why it was not needed).
  const findings = (c.gate || {}).findings || [];
  const dep = findings.find(f => f.check === 'required_check:dependency_scan');
  const skippedDeps = ops.some(o => o.event === 'skipped' && (!o.stage || o.stage === 'dependency_check') && (!o.round || o.round === c.round));
  // The check that applies to this candidate (harness/ui/dependency_view.py): on its revision,
  // on an earlier revision with the same dependency manifests, or why none applies.
  const dv = c.dependency;
  if (dv) add({group: 'checks', state: {completed: 'passed', failed: 'failed', warning: 'warning'}[dv.state] || 'skipped', st: dv.state,
    label: 'Dependency check', word: dv.word, line: dv.line, part: 'dependency-check',
    more: (dv.reasons || []).length ? () => { const ul = el('ul', 'evidence'); for (const x of dv.reasons) ul.append(el('li', null, x)); return ul; } : null});
  else if (dep) add({group: 'checks', state: dep.passed ? (skippedDeps ? 'skipped' : 'passed') : 'failed', st: dep.passed ? (skippedDeps ? 'skipped' : 'completed') : 'failed',
    label: 'Dependency check', word: dep.passed ? (skippedDeps ? 'not needed' : 'passed') : 'failed',
    line: skippedDeps && dep.passed ? 'No dependency manifest changed.' : String(dep.detail || '').replace(/^dependency_scan: /, ''), part: 'dependency-check'});
  // Documentation's update of this build, or why it did not run.
  const doc = ops.find(o => o.event === 'documentation' && o.round === c.round && (!o.candidate_id || mine(o.candidate_id)) && o.what);
  const docSkip = !doc && ops.find(o => o.event === 'skipped' && o.role === 'documentation' && o.round === c.round);
  // One row per documentation state (docStates), each its own result; never "0 of 0 checked".
  const ds = doc ? docStates(doc, final ? evidenceFor(lv, c) : null) : null;
  if (ds) ds.forEach((x, k) => add({group: 'checks', sec: 'docs', state: DOC_STATE[x.state][0], st: DOC_STATE[x.state][1],
    label: DOC_STATE[x.state][2], word: '', line: x.words, part: 'documentation-check', key: x.state + '-' + k, doc: x.state,
    ref: k ? '' : 'documentation:' + c.round}));
  else if (doc) add({group: 'checks', sec: 'docs', state: 'passed', st: 'completed', label: 'Documentation', word: 'done',
    line: sentence(doc.what.replace(/^Documentation /, '')), part: 'documentation-check', ref: 'documentation:' + c.round});
  else if (docSkip) add({group: 'checks', sec: 'docs', state: 'skipped', st: 'skipped', label: 'Documentation', word: 'not run',
    line: sentence(docSkip.condition || docSkip.detail || ''), part: 'documentation-check', doc: 'not_applicable'});
  // A builder that stopped before finishing (a saved checkpoint says so on the Files tab).
  if (!(c.snapshot === 'checkpoint' || c.reviews_skipped))
    for (const r of c.reasons || []) if (r.startsWith('incomplete:')) add({group: 'checks', state: 'failed', st: 'warning', label: 'Incomplete',
      word: '', line: r.replace(/^incomplete: /, ''), part: 'finding', key: 'incomplete'});
  // The final checks: problems one line each, the passed ones as one count, the not-needed ones neutral.
  const fc = finalChecks(c, lv, pub);
  // Leaves out the final checks' dependency check, which has its own row above.
  const notDep = ([label]) => !/^Dependency check/.test(label);
  fc.passed = fc.passed.filter(notDep); fc.problems = fc.problems.filter(notDep); fc.neutral = fc.neutral.filter(notDep);
  // A protected path or input changed is a scope violation: Integrity and scope, where it blocks.
  // The required acceptance check is the criteria's account: under Acceptance criteria.
  const scopeLabel = l => l === FINAL_CHECK.denylist_paths[1] || l === FINAL_CHECK.protected_files[1];
  const critLabel = l => l === FINAL_CHECK['required_check:acceptance_criteria'][1];
  for (const [label, detail] of fc.problems) add({group: 'checks', sec: scopeLabel(label) ? 'integrity' : critLabel(label) && final ? 'criteria' : 'checks',
    state: 'failed', st: 'failed', label, word: '',
    line: firstLine(detail, 200), part: 'final-check-problem', ref: 'gate:' + c.round, more: detail && String(detail).length > 120 ? () => md(String(detail)) : null});
  if (!c.gate && stopped.length) add({group: 'checks', state: 'skipped', st: 'not_reached', label: 'Final checks', word: 'not reached',
    line: 'The run stopped before them.', part: 'final-checks', reached: 'false'});
  else if (c.gate) {
    // The dependency check has its own row above, but the final checks' count keeps it: what it
    // came to by the gate's record (harness/ui/check_words.py gate_kinds), never a green "9 passed".
    const kinds = c.gate.kinds || {}, depGate = findings.find(f => f.check === 'required_check:dependency_scan');
    const depFailed = (kinds.failed || []).includes('dependency check') || (!c.gate.kinds && depGate && !depGate.passed) ? 1 : 0;
    const depIncomplete = (kinds.incomplete || []).includes('dependency check') ? 1 : 0;
    const nFailed = fc.problems.length + depFailed, re = fc.reassessed || [];
    // On the final candidate a failed acceptance or scope check has its row in its own section
    // (Acceptance criteria, Integrity and scope): counted here as that, so this section's mark is
    // its own checks'.
    const here = final ? fc.problems.filter(([l]) => !critLabel(l) && !scopeLabel(l)).length + depFailed : nFailed;
    if (fc.passed.length) add({group: 'checks', state: here ? 'failed' : depIncomplete || re.length ? 'warning' : 'passed',
      st: here ? 'failed' : depIncomplete || re.length ? 'warning' : 'completed',
      label: 'Final checks', word: fc.passed.length + ' passed' + (here ? ', ' + here + ' failed' : '')
        + (nFailed > here ? ', ' + (nFailed - here) + ' failed under ' + [...new Set(fc.problems.filter(([l]) => critLabel(l) || scopeLabel(l))
          .map(([l]) => critLabel(l) ? 'Acceptance criteria' : 'Integrity and scope'))].join(' and ') : '')
        + (depIncomplete ? ', 1 could not complete (dependency check)' : '')
        + (re.length ? ', ' + re.length + ' re-assessed as not passed (' + re.map(x => x[0]).join(', ') + ')' : ''),
      line: fc.passed.map(x => x[0]).join(' · '), part: 'final-checks', ref: 'gate:' + c.round, more: () => {
        const ul = el('ul', 'evidence'); for (const [label, detail] of fc.passed) ul.append(evidenceRow('passed', label, detail));
        for (const [, detail] of re) ul.append(el('li', null, detail)); return ul; }});
    // On the final candidate, files outside the task are the scope block's (scopeOf), not a row.
    for (const [label, detail] of fc.neutral) if (!(final && label === 'Changed files the task does not list')) add({group: 'checks', state: 'skipped', st: 'skipped', label, word: '',
      line: firstLine(detail, 200), part: 'final-check-neutral', more: detail && String(detail).length > 120 ? () => md(String(detail)) : null});
  } else add({group: 'checks', state: 'skipped', st: 'skipped', label: 'Final checks', word: 'not run on this candidate',
    line: 'They run only on the selected candidate.', part: 'final-checks'});
  // The run's post-run integrity validation, of the change approval would publish.
  if (final && c.gate && st.publishable && pub.state !== 'published') {
    const it = st.integrity || {}, s = it.state || 'pending';
    add({group: 'checks', sec: 'integrity', state: s === 'passed' ? 'passed' : s === 'pending' ? 'waiting' : 'failed', st: s === 'passed' ? 'completed' : s === 'pending' ? 'waiting' : 'failed',
      label: 'Integrity validation', word: (INTEGRITY_LABEL[s] || s).toLowerCase(), line: (it.reasons || [])[0] || '',
      part: 'integrity-check', more: (it.reasons || []).length > 1 || (it.warnings || []).length ? () => { const ul = el('ul', 'evidence');
        for (const x of it.reasons || []) ul.append(el('li', null, x)); for (const x of it.warnings || []) ul.append(el('li', 'dim', 'Informational: ' + x)); return ul; } : null});
  }
  return items;
}
// Builds a passing review's whole account: its reasoning, findings and model. Returns the element.
function passDetail(r){
  const w = el('div', 'rv-pass');
  if (r.reasoning) w.append(md(r.reasoning));
  if ((r.findings || []).length) { const ul = el('ul', 'rv-findings'); for (const f of r.findings) { const li = el('li'); mdInline(li, String(f)); ul.append(li); } w.append(ul); }
  if (r.model) w.append(el('div', 'dim', 'Reviewed by ' + modelName(r.model) + '.'));
  return w;
}

// ------------------------------------------------------------ the verdict
// Works out the verdict line from the run's state and the same items the checklist shows.
// Inputs: lv is the run view; st the tab state (pub, ph, d, integrity, publishable, elig); c the
//   candidate (null for none).
// Returns: {v (ready, blocked, failed, running, published, record or not_ready), tone, st, word,
//   why, note?, standing?}. "Ready" is said only for a selected, publishable candidate whose
//   integrity validation is neither pending, failed nor indeterminate and that the standing model
//   does not block; with a failed acceptance criterion it is "Not approvable", with criteria
//   otherwise not all met "Ready only as incomplete". This is display
//   only: the server decides whether an approval is accepted.
function reviewVerdict(lv, st, c){
  const pub = st.pub || {}, ph = st.ph || lv.phase || {}, d = st.d || lv.outcome || {}, cm = lv.completeness;
  if (!c) return lv.running ? {v: 'running', tone: 'run', st: 'running', word: 'Not finished', why: 'No candidate yet.'}
    : {v: 'failed', tone: 'err', st: 'failed', word: 'No change', why: 'This run produced no candidate.'};
  if (pub.state === 'published') return {v: 'published', tone: 'ok', st: 'completed', word: 'Approved and published',
    why: 'Draft pull request #' + (pub.pr_number || '') + ' opened' + (pub.approved_by ? '; approved by @' + pub.approved_by : '') + '. Not merged.'};
  const items = checkItems(lv, st, c, true);
  const bad = items.filter(i => i.state === 'failed');
  // The first three items as "label word" joined by "; ", with "and N more" past three.
  const named = xs => xs.slice(0, 3).map(i => i.label + (i.word ? ' ' + i.word : '')).join('; ') + (xs.length > 3 ? '; and ' + (xs.length - 3) + ' more' : '');
  if (lv.running) return {v: 'running', tone: 'run', st: 'running', word: 'Not finished', why: 'The run is still working; the checks below fill in as they finish.'};
  const ex = typeof reviewExec === 'function' ? reviewExec(lv) : null, cs = ex ? ex.state(c) : c.state;
  // Haskap's own defect or fault: not the change's failure, and said as Haskap's.
  if (lv.fault) return {v: 'failed', tone: 'err', st: 'interrupted', word: 'Interrupted by a Haskap fault',
    why: firstLine(typeof faultHead === 'function' ? (faultHead(lv) || {}).why : '', 240) || 'No verdict was reached.'};
  const it = (st.integrity || {}).state;
  // A required check the gate passed that is no pass under the current rules (harness/record/reassess.py).
  const ra = (lv.reassessed || {}).outcome;
  // Where the candidate stands (harness/ui/standing.py): a historical record is drawn
  // neutral, its current assessment a badge beside it, never a pass mark.
  const sd = lv.standing;
  if (ph.phase === 'record') return {v: 'record', tone: '', st: sd ? sd.icon : 'record', word: 'Historical record',
    why: 'Shown for reading; it cannot be approved, published or resumed.', standing: sd};
  if (ra) return {v: 'blocked', tone: sd ? sd.tone : 'warn', st: sd ? sd.icon : 'warning', word: 'Not approvable under current rules',
    why: sentence(String(ra.short || ra.words).replace(/^Re-assessed under current rules:\s*/, '')) + ' Approval is not offered.', standing: sd};
  // The integrity validation decides eligibility only for a change that could be approved; a run
  // that stopped before that says why it stopped.
  if ((cs === 'selected' || cs === 'loop_verified') && st.publishable && (it === 'failed' || it === 'indeterminate'))
    return {v: 'blocked', tone: 'err', st: 'blocked', word: 'Not eligible',
      why: 'The run’s integrity validation ' + (it === 'failed' ? 'failed' : 'is incomplete') + (((st.integrity || {}).reasons || [])[0] ? ': ' + st.integrity.reasons[0] : '') + '.'};
  if (cs === 'selected' && st.publishable) {
    if (it === 'pending' || !it) return {v: 'running', tone: 'run', st: 'waiting', word: 'Waiting for the integrity validation',
      why: 'Approval is offered once the run’s post-run integrity validation has passed.'};
    // A failed criterion is a failure, never missing evidence: approval refuses it (apvStop).
    const failedCrit = items.filter(i => i.part === 'criterion' && i.evidence === 'failed').map(i => i.label);
    if (failedCrit.length) return {v: 'blocked', tone: 'err', st: 'failed', word: 'Not approvable',
      why: failedCrit.join(', ') + (failedCrit.length === 1 ? ' failed its check.' : ' failed their checks.')};
    if (cm && cm.total && !cm.complete) return {v: 'ready', tone: 'warn', st: 'warning', word: 'Ready only as incomplete',
      why: cm.summary + '. Approving asks you to acknowledge what is not independently verified.'};
    const where = st.elig && st.elig.state === 'no_destination' ? 'There is no publishing destination: approving records your approval and publishes nothing.' : '';
    // Never "Ready" over a candidate the standing model blocks.
    if (typeof standingOk === 'function' && !standingOk(sd)) return {v: 'blocked', tone: sd.tone, st: sd.icon, word: sd.approval.label,
      why: sentence(sd.assessment.state !== 'passed' ? sd.assessment.detail : sd.approval.reason), standing: sd};
    return {v: 'ready', tone: 'ok', st: 'completed', word: 'Ready', why: sentence(d.detail || 'Every check passed; the remaining step is your approval.'), note: where};
  }
  // Taken forward, but not offered for approval: said in the candidate's own words, with what the run says next.
  // A run paused before sending: its Review names what the pause needs, never your approval
  // of this candidate (harness/ui/pause_words.py SCOPE_REVIEW).
  if (cs === 'selected' || cs === 'loop_verified') return {v: 'not_ready', tone: 'warn', st: 'warning',
    word: (CAND_STATE[cs] || ['', 'Selected'])[1], why: sentence(ph.review || ph.next || d.meaning || '')};
  // A report loop's research code, measured by Haskap: the report is the result, nothing to approve.
  if (cs === 'loop_measured') return {v: 'not_ready', tone: '', st: 'completed', word: CAND_STATE[cs][1],
    why: sentence(ph.review || ph.next || d.meaning || '')};
  if (bad.length) return {v: 'blocked', tone: 'err', st: 'blocked', word: 'Blocked', why: named(bad) + '.'};
  if (['run_failed', 'agent_failed', 'interrupted'].includes(d.status) || lv.state === 'interrupted')
    return {v: 'failed', tone: 'err', st: 'failed', word: 'Failed', why: sentence(d.reason || d.meaning || ph.next || '')};
  const [, w] = CAND_STATE[cs] || ['', cs];
  return {v: 'blocked', tone: 'warn', st: 'warning', word: w || 'Not ready', why: sentence(ph.review || ph.next || d.meaning || '')};
}

// ------------------------------------------------------------ drawing
const CK_GROUPS = [['criteria', 'Acceptance criteria'], ['reviews', 'Reviewers'], ['checks', 'Checks']];
// ------------------------------------------------------------ drawing
// Builds one checklist row for item i (see checkItems): its status mark, label, word and line, its
// Run check button (i.check), why its last targeted check could not run (i.notRun: checkNotRun), and
// a "Details" whose content i.more() builds at once and shows under the row while open.
// Inputs: keyBase makes the Details' key (its open state survives a redraw).
// Returns: the list item.
function ckItem(i, keyBase){
  const li = el('li', 'ck-item'); li.dataset.part = i.part || 'check-item'; li.dataset.state = i.state; li.dataset.st = i.st || '';
  if (i.key) li.dataset.key = i.key; if (i.ref) li.dataset.ref = i.ref; if (i.status) { li.dataset.status = i.status; li.dataset.criterion = i.key; }
  if (i.witness) li.dataset.witness = i.witness; if (i.reached) li.dataset.reached = i.reached;
  if (i.part === 'specialist-check' && i.key) li.dataset.stage = i.key;
  if (i.evidence) li.dataset.evidence = i.evidence; if (i.doc) li.dataset.doc = i.doc;
  const row = el('div', 'ck-row');
  const ic = window.HaskapStatus ? HaskapStatus.icon(i.st || 'planned', i.word || i.label) : el('span');
  const tx = el('div', 'ck-text'), hd = el('span', 'ck-head');
  hd.append(el('span', 'ck-label', i.label), i.word ? ': ' : '', i.word ? el('span', 'ck-word', i.word) : '');
  if (i.text) { hd.append(' · ', el('span', 'ck-crit', i.text)); hd.title = i.label + ': ' + i.text; }
  tx.append(hd);
  if (i.line) { const l = el('span', 'ck-line', i.line); l.title = i.line; tx.append(l); }
  if (i.sub) tx.append(i.sub());
  row.append(ic, tx);
  const acts = el('div', 'ck-acts');
  if (i.check && i.check.run) acts.append(runCheckButton(i, li));
  let body = null;
  if (i.more) {
    const d = el('details', 'ck-more'); d.dataset.key = keyBase + '-' + (i.part || '') + '-' + (i.key || i.label);
    d.dataset.part = 'check-details';
    d.append(el('summary', null, 'Details'));
    body = el('div', 'ck-body'); const n = i.more(); if (n) body.append(n);
    acts.append(d);
    // The Details' content sits under the row, across it; shown while open.
    body.hidden = true; d.addEventListener('toggle', () => { body.hidden = !d.open; });
  }
  if (acts.childNodes.length) row.append(acts);
  li.append(row); if (i.notRun) li.append(checkNotRun(i.notRun)); if (body) li.append(body);
  return li;
}
// Why a criterion's last targeted check could not run its tests (the evidence API's
// targeted.could_not_run, from the record): "The check could not run: <reason>." under its row;
// Run check stays offered. Used by ckItem and page/changes.js's approval list.
// Returns: the paragraph.
function checkNotRun(why){
  const n = el('p', 'ck-note warn-note', 'The check could not run: ' + String(why).replace(/[.\s]+$/, '') + '.');
  n.dataset.part = 'check-not-run'; return n;
}
// The "Run check" action of criterion item i (its check is i.check: {run, criterion, label,
//   command}): runs that one objective check of the candidate as it is, without restarting the
//   workflow, adding tests or changing the candidate, then draws the page again with the
//   criterion's new state. A refusal or error is said beside the button.
// Returns: the button.
// Side effects: POST /api/run/<id>/criterion-check {criterion} on click.
function runCheckButton(i, li){
  const b = el('button', 'small', 'Run check'); b.type = 'button'; b.dataset.part = 'run-check';
  b.title = i.check.command ? 'Runs: ' + i.check.command : 'Runs the objective check for ' + i.label + ' on this candidate';
  b.setAttribute('aria-label', 'Run the objective check for ' + i.label);
  b.onclick = async () => {
    b.disabled = true; b.textContent = 'Running…';
    const old = li.querySelector('[data-part=run-check-note]'); if (old) old.remove();
    const r = await post('/api/run/' + i.check.run + '/criterion-check', {criterion: i.check.criterion})
      .catch(() => ({error: 'Haskap could not be reached.', recovery: 'Reload the page and try again.'}));
    if (r.error) {
      b.disabled = false; b.textContent = 'Run check';
      const n = el('p', 'ck-note warn-note', sentence(r.error) + (r.recovery ? ' ' + sentence(r.recovery) : '')); n.dataset.part = 'run-check-note';
      li.append(n); announce(n.textContent); return;
    }
    const x = r.criterion || {}, ev = criterionEvidence(x, x);
    announce('The check for ' + i.label + ' finished: ' + EVIDENCE[ev.state][2].toLowerCase() + '.');
    // Drawn again keeping open sections and the scroll (renderRun keeps them unless the key is empty).
    lastLiveKey = 'criterion-check'; renderRun(i.check.run);
  };
  return b;
}
// Builds the grouped checklist of candidate c (acceptance criteria, reviewers, checks). reviewTab
//   uses it for the earlier candidates; the final candidate's completeness account is drawn by
//   reviewSections, not here.
// Returns: the element.
function checklist(lv, st, c){
  const items = checkItems(lv, st, c, false), w = el('div', 'ck'); w.dataset.part = 'review-checklist'; w.dataset.candidate = c.key;
  const keyBase = 'ck-' + c.key;
  for (const [g, title] of CK_GROUPS) {
    const mine = items.filter(i => i.group === g);
    if (!mine.length) continue;
    const sec = el('section', 'ck-group'); sec.dataset.group = g;
    const h = el('h3', null, title);
    if (g === 'reviews') h.append(el('span', 'ck-sum', mine.filter(i => i.part === 'review-check' && i.state === 'passed').length + ' passed'
      + (mine.some(i => i.part === 'review-check' && i.state === 'failed') ? ', ' + mine.filter(i => i.part === 'review-check' && i.state === 'failed').length + ' blocked' : '')));
    sec.append(h);
    const ul = el('ul', 'ck-list'); for (const i of mine) ul.append(ckItem(i, keyBase)); sec.append(ul);
    if (g === 'reviews') {
      const revs = (typeof reviewExec === 'function' ? reviewExec(lv).reviews(c) : c.reviews || []).filter(r => !r.invalid);
      if (revs.length && typeof familyNote === 'function') sec.append(familyNote(c, revs));
    }
    w.append(sec);
  }
  return w;
}
// A composed plan's candidate: the loop that built it, the one it was handed to, what it descends
// from. Returns the line, or null when the candidate has no workflow record.
function workflowLine(c){
  const wfc = c.workflow; if (!wfc) return null;
  const w = el('div', 'rv-cand', 'Built by ' + wfc.built_by + (wfc.handed_to ? '; handed on to ' + wfc.handed_to + ' as its first version (the same build, not rebuilt)' : '')
    + (wfc.descends_from ? '; ' + wfc.descends_from : '') + '.');
  w.dataset.part = 'cand-workflow'; return w;
}
// ------------------------------------------------------------ the decision dashboard
// The final candidate's review as a summary and five sections. The summary says each result once
// in a status word (Tests, each review, acceptance criteria, other checks, documentation,
// integrity, scope) and what is outstanding; the sections below hold the evidence, where it came
// from, its limitations and the action needed. Approval is not offered here (the Approve tab).
const RV_SECTIONS = [['criteria', 'Acceptance criteria'], ['reviews', 'Independent reviews'], ['checks', 'Automated checks'],
  ['docs', 'Documentation validation'], ['integrity', 'Integrity and scope']];
// A review role's name in the summary.
const REVIEW_ROW = {security_reviewer: 'Security review', architecture_reviewer: 'Design review'};
// A checklist state's tone, and a tone's status mark.
const TONE_OF = {passed: 'ok', failed: 'err', warning: 'warn', running: 'run', waiting: 'run', skipped: ''};
const TONE_ST = {ok: 'completed', err: 'failed', warn: 'warning', run: 'running', '': 'skipped'};
// The worst of tones xs (err, warn, run, ok, then none).
const worstTone = xs => ['err', 'warn', 'run', 'ok'].find(t => xs.includes(t)) || '';
// A criterion evidence state as the summary's Outstanding line says it.
const OUTSTANDING = {reviewer_only: 'needs verification (reviewer-supported only)', unverified: 'needs verification (unverified)', failed: 'failed'};

// Sorts candidate c's changed files by scope: in the task (its Creates and Modifies lists), supporting
//   documentation the Documentation role changed (it may change Markdown only, by its delegated
//   permission), outside the task, and protected paths or inputs changed (which block approval). The
//   server's account (lv.evidence.scope) when it sends one, else read from the task, the files,
//   Documentation's update and the final checks' findings.
// Returns: {listed (the task lists files), in_task, supporting_docs [{path, why}], out_of_scope,
//   protected_violations [{path, rule}]}.
function scopeOf(lv, c){
  const docOp = (lv.timeline || []).find(o => o.event === 'documentation' && o.round === c.round
    && (!o.candidate_id || o.candidate_id === c.candidate_id || o.candidate_id === c.build_candidate_id) && o.doc);
  const docFiles = new Set(((docOp || {}).doc || {}).files || []);
  const findings = (c.gate || {}).findings || [];
  // The paths a failed denylist or protected-input finding names ("f matches 'p'" / "f is protected by the task (p)").
  const parse = f => String(f.detail || '').split('; ').map(s => { const m = /^(.+?) (matches .+|is protected by the task .+)$/.exec(s);
    return m ? {path: m[1], rule: m[2].replace(/^matches /, 'matches the protected pattern ').replace(/^is protected by the task/, 'protected by the task')} : {path: s, rule: ''}; });
  const violations = findings.filter(f => ['denylist_paths', 'protected_files'].includes(f.check) && !f.passed).flatMap(parse);
  const ev = (evidenceFor(lv, c) || {}).scope;
  if (ev) { const why = p => ((ev.files || []).find(f => f.path === p) || {}).reason || '';
    const blocking = (ev.blocking || []).map(b => ({path: b.path, rule: b.reason || ''}));
    const bad = new Set(blocking.map(b => b.path));
    return {listed: true, in_task: (ev.in_task_scope || []).filter(p => !bad.has(p)),
      supporting_docs: (ev.supporting_docs_authorized || []).filter(p => !bad.has(p)).map(p => ({path: p, why: why(p)})),
      out_of_scope: (ev.out_of_scope_unsanctioned || []).filter(p => !bad.has(p)), protected_violations: blocking.length ? blocking : violations}; }
  const tk = lv.ticket || {}, norm = p => String(p || '').replace(/^\.\//, '').replace(/\/+$/, '');
  const declared = [...(tk.expected_files || []), ...(tk.new_files || [])].map(norm).filter(Boolean);
  const inTask = p => declared.some(e => p === e || p.startsWith(e + '/'));
  const files = [...new Set([...(c.files || []), ...docFiles])].map(norm).filter(Boolean);
  const bad = new Set(violations.map(v => v.path));
  const rest = files.filter(p => !bad.has(p));
  return {listed: declared.length > 0, in_task: declared.length ? rest.filter(inTask) : rest.filter(p => !docFiles.has(p)),
    supporting_docs: rest.filter(p => docFiles.has(p) && !(declared.length && inTask(p)))
      .map(p => ({path: p, why: 'changed by the Documentation role, which may change Markdown files only'})),
    out_of_scope: declared.length ? rest.filter(p => !inTask(p) && !docFiles.has(p)) : [], protected_violations: violations};
}

// Works out the summary of candidate c's review from the same items its sections show.
// Inputs: lv is the run view; st the tab state; c the final candidate.
// Returns: {word, tone, st, rows: [{key, label, value, tone, sec}], outstanding: [{text, tone, sec}],
//   items, scope, done (the review reached its end)}. Sends no request.
function reviewSummary(lv, st, c){
  const items = checkItems(lv, st, c, true), rows = [], outstanding = [];
  const row = (key, label, value, tone, sec) => rows.push({key, label, value, tone, sec});
  const t = c.tests || {}, ti = items.find(i => i.part === 'tests-check');
  if (ti) row('tests', 'Tests', t.passed === true ? 'Passed' : t.passed_where_due ? 'Passed where due' : t.not_required ? 'Not required'
    : t.not_applicable ? 'Not applicable' : t.found_none ? 'No tests found to run' : t.passed === false ? 'Failed' + ((t.due_failed || t.failing || []).length ? ' (' + plural((t.due_failed || []).length ? t.due_failed.length : t.failing.length, 'test') + ')' : '')
    : lv.running ? 'Running' : 'Not run', t.found_none && !t.not_required && !t.not_applicable ? 'warn' : TONE_OF[ti.state], 'checks');
  const repro = items.find(i => i.part === 'reproduction-tests');
  if (repro) row('tests', 'Tests', repro.label.replace(/^The reproduction: /, ''), TONE_OF[repro.state], 'checks');
  for (const i of items.filter(i => i.part === 'review-check'))
    row('review-' + i.key, REVIEW_ROW[i.key] || roleName(i.key), i.state === 'failed' ? 'Blocked' : 'Passed', TONE_OF[i.state], 'reviews');
  // Work the run stopped before, beside reviews that all came in, is outstanding, not a review result.
  const passedAll = items.some(i => i.part === 'review-check') && !items.some(i => ['reviews-missing'].includes(i.key) || i.part === 'review-running');
  const stoppedAt = items.find(i => i.key === 'not-reached');
  const rv = items.find(i => ['review-running', 'reproduction-reviews', 'reviews-at'].includes(i.part) || ['reviews-missing', 'reviews-skipped'].includes(i.key)
    || (i.key === 'not-reached' && !passedAll));
  if (rv) row('reviews', 'Reviews', rv.part === 'review-running' ? rv.word.replace(/^./, s => s.toUpperCase())
    : rv.key === 'reviews-missing' ? 'Missing: ' + rv.word : rv.key === 'not-reached' ? 'Not run: the run stopped'
    : rv.key === 'reviews-skipped' ? 'Not run' : 'Not at this step', rv.key === 'reviews-missing' ? 'err' : rv.part === 'review-running' ? 'run' : rv.key === 'not-reached' ? 'warn' : '', 'reviews');
  const cm = lv.completeness, crit = items.filter(i => i.part === 'criterion');
  if (cm && cm.total && crit.length) {
    // The server's line (harness.ui.evidence_view acceptance.summary, the Approve tab's words):
    // never counted again here.
    const acc = (evidenceFor(lv, c) || {}).acceptance;
    row('criteria', 'Acceptance criteria', acc && acc.summary ? acc.summary : 'Evidence could not be read.',
      !acc ? 'warn' : acc.failed ? 'err' : (acc.needs || []).length ? 'warn' : 'ok', 'criteria');
    for (const i of crit) if (OUTSTANDING[i.evidence]) outstanding.push({text: i.label + ' ' + OUTSTANDING[i.evidence], tone: i.evidence === 'failed' ? 'err' : 'warn', sec: 'criteria', ref: i.ref});
  }
  const other = items.filter(i => i.group === 'checks' && (!i.sec || i.sec === 'checks') && !['tests-check', 'reproduction-tests'].includes(i.part) && i.part !== 'finding');
  if (other.length) {
    const bad = other.filter(i => i.state === 'failed'), warn = other.filter(i => i.state === 'warning'), going = other.filter(i => ['running', 'waiting'].includes(i.state));
    const names = xs => xs.map(i => i.label.replace(/: failed$/, '')).join(', ');
    row('checks', 'Other checks', bad.length ? 'Failed: ' + names(bad) : warn.length ? 'Not all passed: ' + names(warn)
      : going.length ? 'Running' : other.some(i => i.state === 'passed') ? 'Passed' : 'Not run', worstTone(other.map(i => TONE_OF[i.state])), 'checks');
  }
  const docs = items.filter(i => i.sec === 'docs');
  // "Not applicable" results say nothing in the summary unless they are all there is.
  const na = i => /(^|_)not_applicable$/.test(i.doc || '') || !i.doc && i.state === 'skipped';
  if (docs.length) row('docs', 'Documentation', docs.every(na) ? 'Not applicable'
    : [...new Set(docs.filter(i => !na(i)).map(i => (i.doc ? DOC_STATE[i.doc][2] : i.label)))].join(' · '),
    worstTone(docs.map(i => TONE_OF[i.state])), 'docs');
  const ig = items.find(i => i.part === 'integrity-check');
  if (ig) row('integrity', 'Integrity', ig.word.replace(/^./, s => s.toUpperCase()), TONE_OF[ig.state], 'integrity');
  const sc = scopeOf(lv, c);
  if (sc.protected_violations.length) row('scope', 'Scope', 'Protected path changed: blocks approval', 'err', 'integrity');
  else if (sc.out_of_scope.length) row('scope', 'Scope', plural(sc.out_of_scope.length, 'file') + ' outside the task', 'warn', 'integrity');
  else if (sc.listed) row('scope', 'Scope', 'Within the task' + (sc.supporting_docs.length ? ', with ' + plural(sc.supporting_docs.length, 'supporting documentation file') : ''), 'ok', 'integrity');
  // What the rows do not already say: work not reached, set-aside reviews, a stopped builder.
  if (stoppedAt && passedAll) outstanding.push({text: 'Not reached: ' + items.filter(i => i.part === 'not-reached' && i.key !== 'skipped').map(i => i.label.replace(/: .*$/, '')).join(', '),
    tone: 'warn', sec: 'reviews', ref: ''});
  for (const i of items) if (i.part === 'review-set-aside' || i.key === 'incomplete')
    outstanding.push({text: i.label + (i.word ? ': ' + i.word : '') + (i.line ? ' (' + firstLine(i.line, 90).replace(/\.$/, '') + ')' : ''), tone: TONE_OF[i.state] || 'warn', sec: i.sec || i.group, ref: i.ref});
  const notDone = lv.running || items.some(i => (i.key === 'not-reached' && !passedAll) || i.reached === 'false' || i.part === 'review-running' || i.state === 'waiting');
  const tone = worstTone([...rows.map(r => r.tone), ...outstanding.map(o => o.tone)]);
  // Each issue counted once, by what the summary marks: a failure or a blocking item is a problem,
  // a warning is one to check. The criteria's row is counted by its Outstanding entries.
  const marks = [...rows.filter(r => r.key !== 'criteria').map(r => r.tone), ...outstanding.map(o => o.tone)];
  const problems = marks.filter(t => t === 'err').length, toCheck = marks.filter(t => t === 'warn').length;
  const word = lv.running ? 'Review in progress' : notDone ? 'Review not finished'
    : problems || toCheck ? 'Review complete: ' + [problems ? plural(problems, 'problem') + ' found' : '', toCheck ? toCheck + ' to check' : '']
      .filter(Boolean).join(', ') : 'Review complete';
  return {word, tone: lv.running ? 'run' : notDone && tone !== 'err' ? 'warn' : tone, rows, outstanding, items, scope: sc, done: !notDone};
}

// Builds the summary of candidate c's review (reviewSummary): the review's state, the final
//   candidate's line, one row per result, then Outstanding. A row's value opens its section.
// Inputs: v is reviewVerdict's answer, for the records it states apart (a historical record, a
//   Haskap fault, a re-assessment, the candidate's standing; each said once, in the run header).
// Returns: {node, summary}.
function reviewDashboard(lv, st, c, v, p){
  const s = reviewSummary(lv, st, c);
  const sec = el('section', 'rv-dash'); sec.dataset.part = 'review-summary'; sec.setAttribute('aria-label', 'Review summary');
  // A record, a fault, a re-assessment or a standing that blocks: its own word; the why is the header's.
  const own = ['record'].includes(v.v) || lv.fault || (lv.reassessed || {}).outcome || (v.standing && typeof standingOk === 'function' && !standingOk(v.standing));
  const word = v.v === 'record' ? 'Historical record' : lv.fault ? 'Review not finished: Haskap stopped the run'
    : own ? v.word : s.word, tone = own ? v.tone || '' : s.tone;
  const vl = el('div', 'rv-verdict'); vl.dataset.part = 'review-verdict'; vl.dataset.verdict = v.v; vl.dataset.tone = tone; vl.dataset.review = s.done ? 'complete' : 'not_finished';
  vl.setAttribute('role', 'status');
  if (window.HaskapStatus) vl.append(HaskapStatus.icon(own && v.st ? v.st : TONE_ST[tone] || 'planned'));
  vl.append(el('span', 'vword', word));
  if (v.standing && typeof standingLine === 'function' && own) vl.append(standingLine(v.standing));
  sec.append(vl);
  // Why a candidate is not offered, and what to do next, when the run header does not say it.
  const hw = st.headWhy || '';
  // A required acceptance check that did not pass is the criteria's to say (Outstanding, its section).
  const cmBlock = lv.completeness && ((lv.completeness.blocking || []).length || (lv.completeness.unnamed_failures || []).length);
  if (!own && !cmBlock && ['not_ready', 'blocked', 'failed'].includes(v.v) && v.why && !hw.includes(v.why.replace(/\.$/, ''))) {
    const w = el('p', 'rv-why', v.why); w.dataset.part = 'review-why'; sec.append(w); }
  const ex = typeof reviewExec === 'function' ? reviewExec(lv) : null, cs = ex ? ex.state(c) : c.state;
  const [ctone, cword] = CAND_STATE[cs] || ['', cs];
  const cl = el('div', 'rv-cand'); cl.dataset.part = 'review-candidate';
  const h = el('span', 'cand-title'); h.dataset.state = cs;
  h.append('Final candidate: ' + candidateName(c.candidate_id), ' · Round ' + c.round + ' · ', el('span', 'status ' + ctone + candSt(cs), cword));
  cl.append(h);
  if (c.built_in && c.built_in !== lv.run_id) cl.append(' · built in ' + c.built_in + ', verified in this run');
  sec.append(cl);
  const dl = el('dl', 'rv-rows');
  // One summary row: its mark, label and value; the value opens section k.
  const line = (key, label, value, tone, k, ref) => {
    const r = el('div', 'rv-row'); r.dataset.row = key; r.dataset.tone = tone || '';
    const dt = el('dt'); if (window.HaskapStatus) dt.append(HaskapStatus.icon(TONE_ST[tone] || 'skipped', value));
    dt.append(label); const dd = el('dd');
    const go = el('button', 'link rv-go', value); go.type = 'button'; go.dataset.sec = k;
    go.setAttribute('aria-label', label + ': ' + value + '. Show the evidence');
    go.onclick = () => openSection(p, k, ref);
    dd.append(go); r.append(dt, dd); dl.append(r); return r; };
  for (const r of s.rows) line(r.key, r.label, r.value, r.tone, r.sec);
  // Outstanding once the review reached its end (or when something is): "None" is never said of a
  // review that did not finish.
  if (!lv.running && (s.done || s.outstanding.length)) {
    const o = el('div', 'rv-row rv-out'); o.dataset.row = 'outstanding'; o.dataset.tone = worstTone(s.outstanding.map(x => x.tone));
    const dt = el('dt'); if (window.HaskapStatus) dt.append(HaskapStatus.icon(s.outstanding.length ? TONE_ST[o.dataset.tone] : 'completed'));
    dt.append('Outstanding'); const dd = el('dd');
    if (!s.outstanding.length) dd.append(el('span', null, 'None'));
    s.outstanding.forEach((x, n) => { if (n) dd.append('; ');
      const b = el('button', 'link rv-go', x.text); b.type = 'button'; b.dataset.sec = x.sec; b.dataset.part = 'outstanding'; b.dataset.tone = x.tone;
      b.onclick = () => openSection(p, x.sec, x.ref); dd.append(b); });
    o.append(dt, dd); dl.append(o);
  }
  sec.append(dl);
  return {node: sec, summary: s};
}
// Opens section k of the Review tab in p and scrolls to it (or to the item ref in it), focusing its
// summary. Returns nothing.
function openSection(p, k, ref){
  const d = p.querySelector('[data-part=review-checklist] > details[data-sec="' + k + '"]'); if (!d) return;
  d.open = true;
  const t = (ref && d.querySelector('[data-ref="' + CSS.escape(ref) + '"]')) || d;
  t.scrollIntoView({block: t === d ? 'start' : 'center'});
  if (t !== d) { t.classList.add('g-flash'); setTimeout(() => t.classList.remove('g-flash'), 2400); }
  d.querySelector('summary').focus({preventScroll: true});
}
// Builds one fact line of a section: its name and text (or element). Returns the pair appended to dl.
function rvFact(dl, name, value){
  const dt = el('dt', null, name), dd = el('dd'); dd.append(value); dl.append(dt, dd); return dd;
}
// Builds the five folded sections of the final candidate's review from summary s (reviewSummary):
//   each a <details> holding its items (ckItem) and the facts Source, Limitations and Action needed.
//   The completeness account (counts, how a criterion is linked, collisions) stays on the
//   acceptance criteria's section, the reviewers' family note on the reviews'; the scope's file
//   lists are in Integrity and scope.
// Returns: the element (data-part review-checklist).
function reviewSections(lv, st, c, s){
  const w = el('div', 'ck rv-secs'); w.dataset.part = 'review-checklist'; w.dataset.candidate = c.key;
  const keyBase = 'ck-' + c.key, cm = lv.completeness, items = s.items, sc = s.scope;
  for (const [k, title] of RV_SECTIONS) {
    const mine = items.filter(i => (i.sec || i.group) === k);
    const scoped = k === 'integrity' && (sc.listed || sc.supporting_docs.length || sc.protected_violations.length);
    if (!mine.length && !scoped) continue;
    // The automated checks keep the id the specialists' checks had (#specialists).
    const d = el('details', 'rv-sec ck-group'); d.dataset.sec = k; d.dataset.group = k; d.dataset.key = 'rv-sec-' + k;
    d.id = k === 'checks' ? 'specialists' : 'rv-sec-' + k;
    const tone = worstTone([...mine.map(i => TONE_OF[i.state]), ...(k === 'integrity' ? s.rows.filter(r => r.key === 'scope').map(r => r.tone) : [])]);
    d.dataset.tone = tone;
    const sm = el('summary'); if (window.HaskapStatus) sm.append(HaskapStatus.icon(TONE_ST[tone] || 'skipped'));
    sm.append(el('h3', null, title)); d.append(sm);
    const body = el('div', 'rv-sec-body'), facts = el('dl', 'rv-facts'); facts.dataset.part = 'section-facts';
    let src = '', lim = [], act = '';
    if (k === 'criteria' && cm) {
      d.dataset.part = 'completeness'; d.dataset.complete = String(!!cm.complete);
      d.dataset.covered = String(cm.covered); d.dataset.total = String(cm.total); d.setAttribute('aria-label', 'Completeness');
      src = 'Haskap’s completeness record: each criterion is linked to a passing test, a check, the run’s execution records, or a reviewer’s account.';
      if (mine.some(i => i.evidence === 'reviewer_only')) lim.push('A reviewer’s account is a model’s judgement, not an objective check.');
      if (cm.from_definition) lim.push('This task lists no separate acceptance criteria, so its definition of done was split into criteria.');
      if (!cm.tests_ran && cm.note) lim.push('No test results were read: ' + cm.note + '.');
      const open = mine.filter(i => OUTSTANDING[i.evidence]);
      act = !open.length ? 'None' : open.some(i => i.evidence === 'failed') ? 'Correct the change or the task and run it again.'
        : (open.some(i => i.check) ? 'Run the objective check where one is offered, or change' : 'Change') + ' the task and run it again. Approve asks you to acknowledge the rest as not independently verified.';
    } else if (k === 'reviews') {
      src = 'Independent reviewer models, each given this candidate’s diff; a block is re-run as a witness test where it names one.';
      lim.push('A review is a model’s judgement of the diff, not a test.');
      act = mine.some(i => i.state === 'failed') ? 'Resolve the blocking finding: correct the change or the task and run it again.' : mine.some(i => i.state === 'running') ? 'None yet: the reviews are still working.' : 'None';
    } else if (k === 'checks') {
      src = 'Haskap ran these on the candidate’s commit in its sandbox' + (testRunOf(c).command ? ' (' + testRunOf(c).command + ')' : '') + '; each Details has its output or record.';
      if (((c.tests || {}).not_yet_due || []).length) lim.push((c.tests || {}).reachable === false
        ? 'Tests of a milestone the run did not reach are not counted.' : 'Tests a later milestone builds are not yet due and not counted.');
      if ((c.tests || {}).flaky) lim.push('A test is suspected flaky.');
      act = mine.some(i => i.state === 'failed') ? 'Correct the change and run it again.' : 'None';
    } else if (k === 'docs') {
      src = 'Haskap’s own check of the Markdown the Documentation role changed: relative links, file references, and the examples it can run confined and without network.';
      if (mine.some(i => i.doc === 'examples_parsed_not_executed')) lim.push('Examples checked by syntax or reference were not run.');
      if (mine.some(i => i.doc === 'examples_need_authorization')) lim.push('Examples that need credentials or external access are never run by Haskap.');
      act = mine.some(i => i.state === 'failed') ? 'Correct the documentation and run it again.' : mine.some(i => i.doc === 'examples_need_authorization') ? 'Run those examples yourself if they matter to this change.' : 'None';
    } else if (k === 'integrity') {
      src = 'Haskap’s post-run integrity validation, the task’s file lists (Creates, Modifies and protected inputs) and the protected paths of its settings.';
      if (!sc.listed) lim.push('The task lists no files, so no file is out of scope by the task’s lists.');
      act = sc.protected_violations.length || mine.some(i => i.state === 'failed') ? 'Blocks approval: correct the change and run it again.'
        : sc.out_of_scope.length ? 'Check on Files that the files outside the task belong in this change.' : 'None';
    }
    if (src) rvFact(facts, 'Source', src);
    if (lim.length) rvFact(facts, 'Limitations', lim.join(' '));
    if (act) { const a = rvFact(facts, 'Action needed', act); a.dataset.part = 'section-action'; }
    if (k === 'criteria' && cm && !cm.complete && lv.session_id && act !== 'None') {
      const b = el('button', 'small', 'Change the task and run it again'); b.dataset.part = 'completeness-revise';
      b.onclick = () => open('session', lv.session_id); act && facts.lastChild.append(' ', b);
    }
    body.append(facts);
    if (mine.length) { const ul = el('ul', 'ck-list'); for (const i of mine) ul.append(ckItem(i, keyBase)); body.append(ul); }
    if (k === 'criteria' && cm) {
      if (cm.rule) { const how = el('details', 'ck-note'); how.dataset.key = 'completeness-rule'; how.dataset.part = 'completeness-rule';
        how.append(el('summary', null, 'How a criterion is linked to evidence'), el('p', 'dim', cm.rule)); body.append(how); }
      for (const x of cm.collisions || []) { const n = el('p', 'ck-note', 'The change has its own ' + x.path
        + ', the path of an acceptance test file: both ran, the change’s tests as ' + x.own_as + '.'); n.dataset.part = 'completeness-collision'; body.append(n); }
    }
    if (k === 'reviews') {
      const revs = (typeof reviewExec === 'function' ? reviewExec(lv).reviews(c) : c.reviews || []).filter(r => !r.invalid);
      if (revs.length && typeof familyNote === 'function') body.append(familyNote(c, revs));
    }
    if (k === 'integrity') body.append(scopeBlock(sc));
    d.append(body); w.append(d);
  }
  return w;
}
// Builds the scope's file lists (scopeOf): protected paths changed (blocking), files outside the
// task, supporting documentation and the task's own files, each list apart. Returns the element.
function scopeBlock(sc){
  const w = el('div', 'rv-scope'); w.dataset.part = 'scope';
  // One list: its heading, count and paths (a path with its reason when it has one).
  const list = (key, head, xs, tone) => { if (!xs.length) return;
    const g = el('div', 'rv-scope-group'); g.dataset.scope = key; if (tone) g.dataset.tone = tone;
    g.append(el('div', 'rv-scope-head', head + ' (' + xs.length + ')'));
    const ul = el('ul', 'rv-files');
    for (const x of xs) { const p = typeof x === 'string' ? {path: x} : x; const li = el('li'); li.append(el('code', null, p.path));
      if (p.why || p.rule) li.append(el('span', 'dim', ' · ' + (p.why || p.rule))); ul.append(li); }
    g.append(ul); w.append(g); };
  list('protected', 'Protected paths changed: blocks approval', sc.protected_violations, 'err');
  list('out_of_scope', 'Outside the task: shown, not blocking', sc.out_of_scope.map(p => ({path: p, why: 'not in the task’s Creates or Modifies lists'})), 'warn');
  list('supporting_docs', 'Supporting documentation, authorized', sc.supporting_docs, '');
  list('in_task', sc.listed ? 'In the task' : 'Changed files', sc.in_task, '');
  return w;
}
// Draws the Review tab into p: the final candidate's summary (reviewDashboard) and its five folded
//   sections (reviewSections), then the other candidates folded (each checklist built when first
//   opened). No approval control. A run with no candidate shows its report (reportPanel), else a
//   short note; a loop run with candidates shows the loop's report under the summary.
// Returns: nothing. Sends no request.
function reviewTab(lv, st, p){
  const cands = lv.candidates || [];
  if (!cands.length) {
    if (reportPanel(lv, p)) return;
    p.append(el('p', 'dim', lv.running ? 'Nothing to review yet. The checks appear here as candidates are built.' : 'This run produced no candidate to review.'));
    return;
  }
  const c = finalCandidate(lv);
  const v = reviewVerdict(lv, st, c);
  const ex = typeof reviewExec === 'function' ? reviewExec(lv) : null;
  const dash = reviewDashboard(lv, st, c, v, p);
  p.append(dash.node);
  if (c.loop_verdict) { const lvd = el('div', 'rv-cand', sentence(c.loop_verdict)); lvd.dataset.part = 'loop-verdict'; dash.node.append(lvd); }
  const wl = workflowLine(c); if (wl) dash.node.append(wl);
  // A revision run: what changed since the candidate it revises (page/changes.js).
  const rc = typeof revisionCompare === 'function' ? revisionCompare(lv) : null; if (rc) p.append(rc);
  // A loop's report (every workflow's, in order) is the run's result: under the summary.
  if ((lv.report || {}).source === 'loop') reportPanel(lv, p);
  p.append(reviewSections(lv, st, c, dash.summary));
  // Earlier rounds' candidates: folded, each drawn when opened.
  const others = cands.filter(x => x.key !== c.key).sort((a, b) => b.round - a.round);
  if (others.length) {
    const d = el('details', 'rv-earlier'); d.dataset.part = 'earlier-rounds'; d.dataset.key = 'earlier-rounds';
    d.append(el('summary', null, (others.every(x => x.round < c.round) ? 'Earlier rounds' : 'Other candidates') + ' (' + plural(others.length, 'candidate') + ')'));
    for (const x of others) {
      const xs = ex ? ex.state(x) : x.state, [t2, w2] = CAND_STATE[xs] || ['', xs];
      const r = el('details', 'rv-round'); r.dataset.part = 'earlier-round'; r.dataset.key = 'rv-round-' + x.key; r.dataset.state = xs;
      r.id = 'cand-' + x.key.replace(':', '-');
      const s = el('summary'); s.append('Round ' + x.round + ' · ' + candidateName(x.candidate_id) + ' · ', el('span', 'status ' + t2 + candSt(xs), w2));
      r.append(s);
      let built = false;
      r._fill = () => { if (built) return; built = true;
        if (x.loop_verdict) r.append(el('div', 'rv-cand', sentence(x.loop_verdict)));
        const wl = workflowLine(x); if (wl) r.append(wl);
        r.append(checklist(lv, st, x)); };
      r.addEventListener('toggle', () => { if (r.open) r._fill(); });
      d.append(r);
    }
    p.append(d);
  }
  shortDigests(p);
}
// A link from elsewhere (Activity) to one checklist item: selects the Review tab, builds and opens
//   the earlier round holding it, opens its Details, scrolls to it, flashes it and focuses its
//   summary.
// Returns: true when the item was found, else false (and announces that it has none).
function revealReview(ref){
  selectTab('review');
  const find = () => document.querySelector('#panel-review [data-ref="' + CSS.escape(ref) + '"]');
  let t = find();
  if (!t) { for (const r of document.querySelectorAll('#panel-review [data-part=earlier-round]')) if (r._fill) r._fill(); t = find(); }
  if (!t) { announce('That entry has no item in Review.'); return false; }
  for (let d = t.parentElement; d; d = d.parentElement) if (d.tagName === 'DETAILS') { if (d._fill) d._fill(); d.open = true; }
  const more = t.querySelector(':scope > .ck-row > .ck-acts > details.ck-more'); if (more) more.open = true;
  t.scrollIntoView({block: 'center'});
  t.classList.add('g-flash'); setTimeout(() => t.classList.remove('g-flash'), 2400);
  const f = more ? more.querySelector('summary') : null; if (f) f.focus({preventScroll: true});
  return true;
}
// The checklist item ref an Activity entry is about ('spec:', 'review:', 'gate:' or
// 'documentation:' with its round), or '' when there is none.
function reviewRefOf(o){
  if (!o || !o.round) return '';
  const spr = (o.result || {}).specialist;
  if (spr) return 'spec:' + o.round + ':' + (o.role || o.stage || '');
  if (o.kind === 'agent' && /_reviewer$/.test(o.role || '')) return 'review:' + o.round + ':' + o.role;
  if (o.event === 'gate') return 'gate:' + o.round;
  if (o.event === 'documentation') return 'documentation:' + o.round;
  return '';
}
