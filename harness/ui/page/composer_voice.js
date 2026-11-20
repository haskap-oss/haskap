// harness/ui/page/composer_voice.js
// Purpose: Makes the page's own conversation box (#box) the shared composer (page/composer.js):
//   its one round button talks while the box is empty (voice input, page/voice.js) and sends once
//   something is typed; the @ list of the agents that join conversations; the model as a small
//   picker inside the box (page/composer_models.js: "Select a model", the models the
//   connection's own client lists): its heading, tabs, list and Effort. Of the line that used to
//   be written under the composer, only what the person can act on is shown under the list (the
//   link to choose Haskap's model when it has none, a Try again at a limit, the backup note);
//   never what the model is billed to or the catalog sentence.
// Used by: inlined into the page by harness.ui.server.page_bytes; attaches once the page's parts
//   have all run (composer.js and voice.js are parts), so window.HaskapComposer exists by then.
//
// What is said goes into the box at the cursor and is never sent by itself: Send stays the
// person's.

// The conversation with Haskap shown now ('' on the home).
const convId = () => (typeof plannerHere === 'function' && plannerHere() ? view.id : '');

// Attaches the shared composer to #box once.
function composerVoiceAttach(){
  const box = document.getElementById('box');
  if (!box || !window.HaskapComposer || box.haskapComposer) return;
  const line = document.getElementById('planner-line'), opts = document.getElementById('modeopts');
  // The line's parts never shown in the picker: the billing sentence (plannerBilling's, on the
  // home) and the catalog sentence.
  const quiet = () => {
    if (!line) return [];
    const pl = typeof plannerPicked === 'function' ? plannerPicked() : null;
    const po = (typeof plannerOpts !== 'undefined' && plannerOpts) || {};
    const bill = pl && typeof plannerBilling === 'function' ? plannerBilling(pl, po.allowance_usd, po.paid_backups) : '';
    return [...line.children].filter(n => n.id === 'planner-catalog' || (bill && n.textContent === bill));
  };
  // Whether the line holds anything but its quiet parts.
  const acts = q => [...line.childNodes].some(n => !q.includes(n) && n.textContent.trim());
  // Hides the line's quiet parts (and the line, when nothing else is left in it).
  const hush = () => { const q = quiet(); for (const n of q) n.hidden = true; line.hidden = !acts(q); };
  // The line for the picker, its quiet parts hidden while it is open (also when the page redraws
  // it meanwhile), or null when nothing else is in it. Returns: [line, undo] or [null, null].
  const extra = () => {
    if (!line || !acts(quiet())) return [null, null];
    hush();
    const watch = new MutationObserver(hush); watch.observe(line, {childList: true});
    return [line, () => { watch.disconnect(); line.hidden = false; for (const n of line.children) n.hidden = false; }];
  };
  window.HaskapComposer.attach(box, {
    input: document.getElementById('input'), send: document.getElementById('send'),
    // Voice mode's call button: a voice call in the conversation with Haskap shown now
    // (page/voice_call.js); plain dictation stays the round button's.
    call: {available: () => !!convId() && !!window.HaskapCall, start: () => window.HaskapCall.start(convId())},
    // The model picker (page/composer_models.js): the models the connection's own client lists;
    // choosing one sets this conversation's model and Haskap's for new ones.
    model: {
      // The client's name for the model ("Opus 5.5"), never its id: 'Model' until it is read.
      label: () => (window.HaskapModelPicker ? window.HaskapModelPicker.label(convId()) : '') || 'Model',
      // The plan's full name and the model's id, only here, in the chip's tooltip.
      title: () => (window.HaskapModelPicker ? window.HaskapModelPicker.title(convId()) : '') || 'Select a model',
      menu: (holder, close) => {
        if (!window.HaskapModelPicker) return null;
        const [x, undo] = extra();
        window.HaskapModelPicker.fill(holder, {cid: convId(), close, extra: x});
        // Put back under the composer (hidden there), whole.
        return () => { if (x) { undo(); x.classList.remove('cmp-mm-extra'); if (opts) opts.prepend(x); } };
      },
    },
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', composerVoiceAttach);
else setTimeout(composerVoiceAttach, 0);
