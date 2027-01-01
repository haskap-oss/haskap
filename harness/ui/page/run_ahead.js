// harness/ui/page/run_ahead.js
// Purpose: Tells Haskap that a run may be started soon, so that what a run needs is loaded while the person
//   still types, or reads the plan or the question, and not once they press the button (harness.host.forker:
//   a second or more on a slow computer).
// Used by: index.html (its #input), page/plan.js (a plan's card that can be started), page/run_cards.js
//   (a card that asks for a decision).

// How often typing says so at most. (What is loaded is let go after five minutes without a run.)
const RUN_AHEAD_MS = 240000;
const runAheadSaid = new Map();
// Says so once for what: a plan's card or a run's question; again: typing, which says so again after RUN_AHEAD_MS.
// A hidden window says nothing. (Nothing waits for the answer, and nothing is shown of it.)
function runAhead(what, again = false){
  const at = runAheadSaid.get(what);
  if (document.hidden || (at !== undefined && !(again && Date.now() - at > RUN_AHEAD_MS))) return;
  runAheadSaid.set(what, Date.now());
  // (Not post: that shows the wait in the button pressed last.)
  api('/api/entry-runs/ahead', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}).catch(() => null);
}
