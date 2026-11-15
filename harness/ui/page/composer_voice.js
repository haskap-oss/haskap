// harness/ui/page/composer_voice.js
// Purpose: Puts the Talk button (voice input, page/voice.js) beside Attach in the conversation
//   box, the one box the Task Planner's chat and its guests' @mentions are typed in.
// Used by: inlined into the page by harness.ui.server.page_bytes; attaches once the page's parts
//   have all run (voice.js is a later part), so window.HaskapVoice exists by then.
//
// What is said goes into the box at the cursor and is never sent by itself: Send stays the
// person's. When voice is not installed, Talk says how to install it.

// Attaches voice input to #input once, beside #attach. Nothing when voice.js is missing.
function composerVoiceAttach(){
  const input = document.getElementById('input'), attach = document.getElementById('attach');
  if (!input || !attach || !window.HaskapVoice || input.dataset.voice) return;
  const v = window.HaskapVoice.attach(input);
  v.el.dataset.part = 'composer-voice';
  input.dataset.voice = '1';
  attach.after(v.el);
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', composerVoiceAttach);
else setTimeout(composerVoiceAttach, 0);
