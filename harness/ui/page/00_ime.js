// harness/ui/page/00_ime.js
// Purpose: Whether a key press belongs to an input method still composing (Chinese, Japanese,
//   Korean and others: Enter there picks the candidate, it doesn't send). Every Enter handler on
//   a text field asks it first, as the message box does.
// Used by: the page's Enter handlers (composer.js, crews.js, projects.js, myagents.js, ...).

// Returns: true while an input method composes (the press is the input method's, not the page's).
function imeBusy(e){ return !!(e && (e.isComposing || e.keyCode === 229)); }
