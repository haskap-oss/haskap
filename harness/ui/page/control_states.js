// harness/ui/page/control_states.js
// Purpose: Keep control text paired with its actual surface across custom themes and interaction states.
// Used by: the page (harness.ui.server.page_script) after the base workspace styles.
// These rules affect the control itself: font samples, theme preview artwork,
// semantic child labels and bespoke layouts keep their own styles.
const CONTROL_STATES_CSS = `
button,a.button{color:var(--ink)}
button:hover:not(:disabled),button:active:not(:disabled),a.button:hover:not([aria-disabled=true]),a.button:active:not([aria-disabled=true]){color:var(--ink)}
/* A filled primary keeps one background/foreground pair. Feedback uses its edge and depth,
   so changing a custom accent never leaves text on a differently colored hover surface. */
button.primary,a.button.primary,
button.primary:hover:not(:disabled),a.button.primary:hover:not([aria-disabled=true]),
button.primary:active:not(:disabled),a.button.primary:active:not([aria-disabled=true]){background:var(--accent-fill);color:var(--on-accent);border-color:var(--accent-fill)}
button.primary:hover:not(:disabled),a.button.primary:hover:not([aria-disabled=true]){border-color:var(--on-accent)}
button.primary:active:not(:disabled),a.button.primary:active:not([aria-disabled=true]){box-shadow:inset 0 0 0 1px var(--on-accent)}
button.ghost:not(.primary):not(.link){color:var(--ink)}
button.ghost:not(.primary):not(.link):active:not(:disabled){background:var(--panel)}
/* Setup actions are neutral text controls, even when an existing primary class marks
   the next setup step. Never apply a filled-primary hover to their neutral foreground. */
.empty .step > button:is(.primary,.ghost){background:transparent;color:var(--ink)}
.empty .step > button:is(.primary,.ghost):hover:not(:disabled),
.empty .step > button:is(.primary,.ghost):active:not(:disabled){background:var(--panel);color:var(--ink);border-color:var(--line);box-shadow:none;text-decoration:underline;text-underline-offset:3px}
button:not(:disabled):focus-visible,a.button:not([aria-disabled=true]):focus-visible{outline:2px solid var(--ink);outline-color:var(--ink)!important;outline-offset:3px}
@media(forced-colors:active){
  button,a.button{color:ButtonText}
  button.primary,a.button.primary,button.primary:hover:not(:disabled),a.button.primary:hover:not([aria-disabled=true]),button.primary:active:not(:disabled),a.button.primary:active:not([aria-disabled=true]){background:Highlight;color:HighlightText;border-color:Highlight}
  .empty .step > button:is(.primary,.ghost),.empty .step > button:is(.primary,.ghost):hover:not(:disabled),.empty .step > button:is(.primary,.ghost):active:not(:disabled){background:Canvas;color:ButtonText;border-color:ButtonText}
  button:not(:disabled):focus-visible,a.button:not([aria-disabled=true]):focus-visible{outline-color:Highlight!important}
}
`;
(() => { const style = document.createElement('style'); style.id = 'control-states-css'; style.textContent = CONTROL_STATES_CSS; document.head.append(style); })();
