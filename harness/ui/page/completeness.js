// harness/ui/page/completeness.js
// Purpose: Draws a failing criterion's recorded test failures and styles them.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/trust.js checkItems (cmpFailures).
//
// The criteria are drawn by the Review tab (page/trust.js) from harness.ui.completeness_view;
// this file draws, for a failing criterion, the recorded failures with their excerpts, and holds
// their styles. Accepting criteria as incomplete is the Approve tab's (page/changes.js). Served
// inside the page as an inline script after index.html's own (harness.ui.server.page_bytes),
// so it uses the page's helper el().
const CMP_CSS = `
.cmp-fail{margin:4px 0 2px 12px;display:grid;gap:4px;font-size:.92rem}
.cmp-fail code{overflow-wrap:anywhere;white-space:pre-wrap}
.cmp-fail .pre{max-height:16em;overflow:auto;font-size:.82rem}
`;
// Adds CMP_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'completeness-css'; s.textContent = CMP_CSS; document.head.append(s); })();

// A failing criterion's recorded test failures (acceptance_tests_run.failures):
// the cause and the excerpt, so a reader can judge whether the test or the
// change is at fault. Haskap does not judge it, and says so.
const CMP_KIND = {assertion: 'an assertion in the test did not hold', exception: 'an exception was raised',
  environment: 'the test environment failed', setup_error: 'its setup failed',
  collection_error: 'it could not be collected', unknown: 'cause not classified'};
// Builds criterion x's recorded test failures: per failing test its id, failure kind and cause,
//   with the recorded excerpt folded in a <details>.
// Inputs: x is a completeness criterion (id, failures); notJudged is optional text appended as a note.
// Returns: the block element, or null when x has no recorded failures.
function cmpFailures(x, notJudged){
  const fs = x.failures || [];
  if (!fs.length) return null;
  const w = el('div', 'cmp-fail'); w.dataset.part = 'completeness-failures'; w.dataset.criterion = x.id;
  for (const f of fs) {
    const one = el('div'); one.dataset.test = f.test; one.dataset.kind = f.kind || '';
    one.append(el('span', null, 'Failing test ' + f.test + (f.kind ? ' (' + (CMP_KIND[f.kind] || f.kind) + ')' : '') + ': '),
      el('code', null, f.cause || 'no cause recorded'));
    if (f.excerpt) { const d = el('details'); d.dataset.key = 'cmp-fail-' + f.test;
      d.append(el('summary', null, 'The recorded failure'), el('div', 'pre', f.excerpt)); one.append(d); }
    w.append(one);
  }
  if (notJudged) { const n = el('p', 'dim', notJudged); n.dataset.part = 'completeness-not-judged'; w.append(n); }
  return w;
}
