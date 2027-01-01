// harness/ui/page/composer_voice.js
// Purpose: Makes the page's own conversation box (#box) the shared composer (page/composer.js):
//   its one round button talks while the box is empty (voice input, page/voice.js) and sends once
//   something is typed; the @ list of the agents that join conversations; the model as a small
//   picker inside the box (page/composer_models.js: "Select a model", the models the
//   connection's own client lists): its heading, tabs, list and Effort. Of the line that used to
//   be written under the composer, only what the person can act on is shown under the list (the
//   link to choose Haskap's model when it has none, a Try again at a limit, the backup note);
//   never what the model is billed to or the catalog sentence.
// Used by: the page, as one of its parts (harness.ui.server.page_script); attaches once the page's parts
//   have all run (composer.js and voice.js are parts), so window.HaskapComposer exists by then.
//
// What is said goes into the box at the cursor and is never sent by itself: Send stays the
// person's. Voice mode's call button starts a voice call in the conversation shown, or, on a
// fresh chat, makes a conversation for it (POST /api/agents/planner/call), opens it and calls.

// The conversation with Haskap shown now ('' on the home).
const convId = () => (typeof plannerHere === 'function' && plannerHere() ? view.id : '');

// A fresh chat (the start page, no conversation yet): a call there starts its conversation.
const callFresh = () => typeof view !== 'undefined' && view.kind === 'none';
// The connection a first message would be sent on (GET /api/planner's "catalog"), or ''.
const callConnection = () => (((typeof plannerOpts !== 'undefined' && plannerOpts) || {}).catalog || {}).connection || '';
// Why the last call from a fresh chat could not start ('' when none): said under the box, where a
// first message's refusal is (updateComposer draws it while the start page is shown).
let callRefused = '';
let callStarting = false;
// Starts a voice call from a fresh chat: makes its conversation (POST /api/agents/planner/call,
// on the connection, effort and project a first message would use), opens it, then starts the
// call in it. Refused: the reason is said under the box.
async function callFromFresh(){
  if (callStarting) return;
  callStarting = true; callRefused = '';
  const from = JSON.stringify(view);
  const r = await post('/api/agents/planner/call', {connection: callConnection(), request_id: requestId(),
    effort: window.HaskapModelPicker ? window.HaskapModelPicker.effort('') : ''})
    .catch(e => reachError(e));
  callStarting = false;
  if (!r || !r.id) {
    callRefused = T('The call could not start: {error}', {error: sentence((r && r.error) || T('something went wrong'))});
    if (typeof announce === 'function') announce(callRefused);
    updateComposer(); return;
  }
  if (JSON.stringify(view) === from) open('planner', r.id);
  else loadSidebar().catch(() => {});
  window.HaskapCall.start(r.id);
}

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
    // (page/voice_call.js), or, on a fresh chat whose first message could be sent (Haskap has a
    // connection), one that starts its conversation; plain dictation stays the round button's.
    // (A voice call is one of the Experiments: index.html experimentsOn.)
    call: {available: () => !!window.HaskapCall && (typeof experimentsOn !== 'function' || experimentsOn())
      && (!!convId() || (callFresh() && !!callConnection())),
      start: () => (convId() ? window.HaskapCall.start(convId()) : callFromFresh())},
    // @all is in the @ list once another agent is in the chat. (Not on a member's copy of a crew's
    // chat: a teammate's message is for Haskap, and brings in no agent there.)
    everyone: () => { const v = (typeof agentViews !== 'undefined' && convId() && agentViews.get(convId())) || {};
      return ((v.here || {}).agents || []).length > 0 && (v.crew_info || {}).role !== 'member'; },
    // The model picker (page/composer_models.js): the models the connection's own client lists;
    // choosing one sets this conversation's model and Haskap's for new ones.
    model: {
      // The client's name for the model ("Opus 5.5"), never its id: 'Model' until it is read.
      label: () => (window.HaskapModelPicker ? window.HaskapModelPicker.label(convId()) : '') || T('Model'),
      // The plan's full name and the model's id, only here, in the chip's tooltip.
      title: () => (window.HaskapModelPicker ? window.HaskapModelPicker.title(convId()) : '') || T('Select a model'),
      menu: (holder, close) => {
        if (!window.HaskapModelPicker) return null;
        const [x, undo] = extra();
        // (In a new chat: what the first message goes to is read again, before anything is sent.)
        const onChange = () => { if (!convId()) { plannerOpts = null; loadPlanner(); } };
        window.HaskapModelPicker.fill(holder, {cid: convId(), close, extra: x, onChange});
        // Put back under the composer (hidden there), whole.
        return () => { if (x) { undo(); x.classList.remove('cmp-mm-extra'); if (opts) opts.prepend(x); } };
      },
    },
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', composerVoiceAttach);
else setTimeout(composerVoiceAttach, 0);
