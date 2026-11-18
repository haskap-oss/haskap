// harness/ui/page/composer_voice.js
// Purpose: Makes the page's own conversation box (#box) the shared composer (page/composer.js):
//   its one round button talks while the box is empty (voice input, page/voice.js) and sends once
//   something is typed; the @ list of the agents that join conversations; Haskap's model as a
//   small picker inside the box, whose pop-up holds what used to be written under the composer
//   (Haskap's model and billing, a Try again, a conversation's request count and spend) and
//   Change models.
// Used by: inlined into the page by harness.ui.server.page_bytes; attaches once the page's parts
//   have all run (composer.js and voice.js are parts), so window.HaskapComposer exists by then.
//
// What is said goes into the box at the cursor and is never sent by itself: Send stays the
// person's.

// Attaches the shared composer to #box once.
function composerVoiceAttach(){
  const box = document.getElementById('box');
  if (!box || !window.HaskapComposer || box.haskapComposer) return;
  const line = document.getElementById('planner-line'), opts = document.getElementById('modeopts');
  window.HaskapComposer.attach(box, {
    input: document.getElementById('input'), send: document.getElementById('send'),
    model: {
      label: () => { const pl = typeof plannerPicked === 'function' ? plannerPicked() : null; return pl ? pl.name : 'Haskap'; },
      title: () => (line && line.textContent) || 'Haskap’s model',
      // The pop-up holds the line that was under the composer while it is open (its own
      // buttons keep working), then puts it back.
      menu: (holder, close) => {
        if (line) holder.append(line);
        const chg = document.createElement('button'); chg.type = 'button'; chg.className = 'ghost small';
        chg.id = 'composer-change-models'; chg.textContent = 'Change models';
        chg.onclick = () => { close(); goHash((typeof plannerOpts !== 'undefined' && plannerOpts && plannerOpts.anchor) || '#agent-profiles/spec'); };
        holder.append(chg);
        return () => { if (line && opts) opts.prepend(line); };
      },
    },
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', composerVoiceAttach);
else setTimeout(composerVoiceAttach, 0);
