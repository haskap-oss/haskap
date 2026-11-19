// harness/ui/page/composer_voice.js
// Purpose: Makes the page's own conversation box (#box) the shared composer (page/composer.js):
//   its one round button talks while the box is empty (voice input, page/voice.js) and sends once
//   something is typed; the @ list of the agents that join conversations; the model as a small
//   picker inside the box (page/composer_models.js: "Select a model", the models the
//   connection's own client lists), whose pop-up also holds what the model is billed to (the
//   line that used to be written under the composer: billing, a Try again, a conversation's
//   request count and spend).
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
  window.HaskapComposer.attach(box, {
    input: document.getElementById('input'), send: document.getElementById('send'),
    // The model picker (page/composer_models.js): the models the connection's own client lists;
    // choosing one sets this conversation's model and Haskap's for new ones. Under the list, what
    // the model is billed to (the line that was under the composer, without the model's name).
    model: {
      label: () => {
        const got = window.HaskapModelPicker ? window.HaskapModelPicker.label(convId()) : '';
        if (got) return got;
        const pl = typeof plannerPicked === 'function' ? plannerPicked() : null; return pl ? pl.name : 'Model';
      },
      title: () => 'Select a model',
      menu: (holder, close) => {
        if (!window.HaskapModelPicker) return null;
        window.HaskapModelPicker.fill(holder, {cid: convId(), close, billing: line && line.textContent.trim() ? line : null});
        return () => { if (line && opts) opts.prepend(line); };
      },
    },
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', composerVoiceAttach);
else setTimeout(composerVoiceAttach, 0);
