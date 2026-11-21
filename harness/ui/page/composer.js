// harness/ui/page/composer.js
// Purpose: The composer, the same everywhere (the conversation, the run page, home): a box with
//   one round button (voice while the box is empty, the send arrow once something is typed),
//   voice mode ("Listening…" with a small wave above the box, and two round buttons: mute, and
//   end voice), an @ list above the box of the agents that join conversations, with their maker
//   (arrows, Enter or Tab pick one; Escape closes it), and the model as a small picker inside the
//   box, on the left after Attach, and the owner's approval mode as a chip by the round button
//   (a small icon and a short label: Ask, Checks pass, Full auto; the icon alone on a narrow
//   screen), whose pop-up opens upward from it, right-aligned to it, about 420px wide: a small
//   "Approval" heading and one row per mode (icon, name, a line under it, a tick on the current
//   one), saving a choice at once (page/approval_modes.js, the one place the mode is chosen). Nothing is drawn under the
//   composer. In the bar, left to right: Attach, the model, the Spread models pill (with more
//   than one connection), the box's note, the approval mode, the round button.
// Used by: index.html (the page's own composer: HaskapComposer.attach on #box), and any page that
//   needs a box of its own (HaskapComposer.create; the run page's steering box).
//
// API (window.HaskapComposer):
//   create(opts) -> handle         a new composer: {el, box, input, send, ...handle}
//   attach(box, opts) -> handle    the same behaviour on an existing .box (textarea + .send)
//   opts: {
//     placeholder: string,
//     onSend(text) -> void|Promise  called by the send arrow and Enter (create only; on attach
//                                   the page's own send handler keeps working),
//     model: {label() -> string, title?() -> string, menu?(holder, close) -> done?} | null
//                                   the small picker; menu fills its pop-up (choices, Change
//                                   models) and may return done(holder), called before it closes,
//     mentions() -> Promise<[{name, handle, by, does}]>   the agents that join conversations
//                                   (default: GET /api/agents/joiners),
//     voice: bool (default true)    the round button talks while the box is empty,
//     call: {available() -> bool, start()} | null   voice mode's call button (a voice call in
//                                   this conversation, or one that starts a conversation from a
//                                   fresh chat, page/voice_call.js), shown when available,
//     approval: bool (default true) the approval mode chip by the round button,
//     spread: {shown() -> bool, on() -> bool, toggle(on) -> Promise<{ok, error}>} | null
//                                   the Spread models pill right after the model (a toggle for
//                                   this conversation only, its tooltip pointing to the general
//                                   switch on Agents and workflows; shown only when more than one
//                                   connection is connected),
//   }
//   handle: {refresh(), setBusy(bool), focus(), value(), clear(), endVoice(), destroy()}
//   attachMenu(button, choices)    the attach menu above Attach: [{label, part, icon, run()}]
//                                  (the page's own: Upload files and From Library,
//                                  page/library_picker.js)
// Talking puts the words in the box at the cursor (page/voice.js, on this computer); nothing is
// ever sent by itself. Until the chosen speech model is downloaded and checked, the round button
// and the call button say "Getting voice ready…" (with none downloaded, they point to Settings).

(function () {
  const CSS = `
.cmp-inner{position:relative}
.box .vc[hidden]{display:none!important}
.box .send[data-mode=voice] .arrow,.box .send[data-mode=voice] .stop{display:none}
.box .send .cmp-mic{display:none;width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}
.box .send[data-mode=voice] .cmp-mic{display:block}
.box.cmp-voice .send{display:none}
.cmp-voice-ctl{display:inline-flex;gap:8px;margin-left:auto}
.cmp-voice-btn{width:40px;min-width:40px;height:40px;min-height:40px;padding:0;border-radius:min(50%,var(--r-cap));border:0;display:grid;place-items:center;transition:background .15s,transform .08s;cursor:pointer}
.cmp-voice-btn:active{transform:scale(.94)}
.cmp-voice-btn svg{width:18px;height:18px;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.cmp-voice-mute{background:color-mix(in srgb,var(--st-failed) 34%,var(--raised))} .cmp-voice-mute svg{stroke:var(--raised)}
.cmp-voice-mute:hover{background:color-mix(in srgb,var(--st-failed) 48%,var(--raised))}
.cmp-voice-mute[aria-pressed=true]{background:var(--panel)} .cmp-voice-mute[aria-pressed=true] svg{stroke:var(--st-failed)}
.cmp-voice-end{background:var(--accent-fill)} .cmp-voice-end svg{stroke:var(--on-accent)}
.cmp-voice-call{background:color-mix(in srgb,var(--st-completed) 30%,var(--raised))} .cmp-voice-call svg{stroke:var(--ink)}
.cmp-voice-call:hover{background:color-mix(in srgb,var(--st-completed) 45%,var(--raised))}
.cmp-voice-end:hover{background:var(--accent-hover)}
/* Voice getting ready (the chosen speech model downloading or being checked): the round button
   and the call button are dimmed and say so in their tooltips; a link to Settings when none. */
.box .send[data-mode=voice][data-voice-ready=preparing] .cmp-mic{opacity:.5}
.cmp-voice-call:disabled{opacity:.5;cursor:default}
.cmp-voice-go{flex-basis:100%;text-align:center;font-size:12.5px}
.cmp-wave{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:4px;min-height:26px;margin:0 0 8px}
.cmp-wave > i{width:4px;height:8px;border-radius:min(2px,var(--r-cap));background:var(--accent);animation:cmpWave 1s ease-in-out infinite}
.cmp-wave > i:nth-child(2){animation-delay:.12s} .cmp-wave > i:nth-child(3){animation-delay:.24s}
.cmp-wave > i:nth-child(4){animation-delay:.36s} .cmp-wave > i:nth-child(5){animation-delay:.48s}
.cmp-wave.cmp-paused > i{animation:none;opacity:.35}
.cmp-wave-said{flex-basis:100%;text-align:center;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.cmp-wave-said:empty{display:none}
@keyframes cmpWave{0%,100%{height:6px}50%{height:22px}}
@media (prefers-reduced-motion:reduce){.cmp-wave > i{animation:none;height:12px}}
.cmp-mention{position:absolute;left:0;right:0;bottom:calc(100% + 8px);z-index:40;display:grid;padding:4px;max-height:330px;overflow:auto;
  background:var(--raised);border:1px solid var(--line);border-radius:min(14px,var(--r-cap));box-shadow:var(--shadow-md)}
.cmp-mention-opt{display:grid;grid-template-columns:18px auto 1fr;align-items:center;gap:10px;min-height:32px;padding:0 10px;border:0;border-radius:min(6px,var(--r-cap));
  background:transparent;color:var(--ink);text-align:left;font-size:14px;font-weight:400;justify-content:stretch;cursor:pointer}
.cmp-mention-opt svg{width:16px;height:16px;fill:none;stroke:var(--accent);stroke-width:1.8;stroke-linecap:round}
.cmp-mention-opt[aria-selected=true]{background:var(--accent-soft);box-shadow:inset 2px 0 0 var(--accent)}
.cmp-mention-opt:hover{background:var(--accent-soft)}
.cmp-mention-name{color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cmp-mention-by{justify-self:end;color:var(--link);font-size:12.5px;font-weight:500;white-space:nowrap}
.cmp-mention-none{padding:8px 10px;color:var(--ink);font-size:13px}
.box-bar .cmp-model{font-weight:500;max-width:40%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* The round button (or voice mode's two) is always at the right end of the box: the approval chip,
   when it is shown, is what takes the free space before it; hidden or not there, the button does. */
.box-bar .send{margin-left:auto}
.box-bar .cmp-model[hidden],.box-bar .cmp-approval[hidden],.box-bar .cmp-spread[hidden]{display:none}
/* The Spread models pill beside the model: a toggle; on, the catalog filter's chosen segment
   (accent tint and an inset ring, page/catalog.js .cat-seg), readable in every theme. */
.box-bar .cmp-spread{display:inline-flex;align-items:center;gap:5px;font-weight:500;white-space:nowrap;flex:none;border-radius:min(999px,var(--r-cap))}
.box-bar .cmp-spread svg{width:15px;height:15px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.box-bar .cmp-spread[aria-pressed=true],.box-bar .cmp-spread[aria-pressed=true]:hover:not(:disabled){background:color-mix(in srgb,var(--accent) 18%,var(--raised));color:var(--ink);font-weight:600;
  box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--accent) 70%,transparent);border-color:transparent}
@media (max-width:520px){.box-bar .cmp-spread .cmp-spread-word{display:none}.box-bar .cmp-spread{padding-left:8px;padding-right:8px}}
.box-bar .cmp-approval{margin-left:auto;display:inline-flex;align-items:center;gap:5px;font-weight:500;white-space:nowrap;flex:none}
.box-bar .cmp-approval svg{width:15px;height:15px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.box-bar .cmp-approval:not([hidden]) ~ .send,.box-bar .cmp-approval:not([hidden]) ~ .cmp-voice-ctl{margin-left:0}
@media (max-width:420px){.box-bar .cmp-approval .cmp-approval-word{display:none}.box-bar .cmp-approval{padding-left:8px;padding-right:8px}}
.cmp-model-menu{position:absolute;left:0;bottom:calc(100% + 8px);z-index:41;min-width:min(340px,100%);max-width:100%;padding:10px 12px;display:grid;gap:8px;
  background:var(--raised);border:1px solid var(--line);border-radius:min(14px,var(--r-cap));box-shadow:var(--shadow-md);font-size:13px;color:var(--ink)}
.cmp-model-menu:empty{display:none}
.cmp-approval-menu{left:auto;right:0;width:min(420px,calc(100vw - 16px));min-width:0;max-width:none;padding:6px;gap:2px;
  max-height:min(72vh,560px);overflow:auto}
.cmp-apm-head{padding:6px 10px 4px;font-size:12px;font-weight:500;color:var(--dim)}
.cmp-apm-list{display:grid;gap:2px}
.cmp-apm-opt{display:grid;grid-template-columns:18px minmax(0,1fr) 16px;align-items:start;gap:12px;padding:9px 10px;border:0;border-radius:min(9px,var(--r-cap));
  background:transparent;color:var(--ink);text-align:left;font:inherit;font-size:13.5px;font-weight:400;justify-content:stretch;cursor:pointer;min-height:0}
.cmp-apm-opt:hover{background:color-mix(in srgb,var(--accent-soft) 55%,transparent)}
.cmp-apm-opt:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.cmp-apm-opt[aria-selected=true]{background:var(--accent-soft)}
.cmp-apm-opt svg{width:16px;height:16px;margin-top:2px;fill:none;stroke:var(--dim);stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.cmp-apm-opt[aria-selected=true] .cmp-apm-icon{stroke:var(--ink)}
.cmp-apm-opt .cmp-apm-tick{visibility:hidden;stroke:var(--accent);stroke-width:2.4}.cmp-apm-opt[aria-selected=true] .cmp-apm-tick{visibility:visible}
.cmp-apm-words{min-width:0;overflow-wrap:anywhere}.cmp-apm-words b{font-weight:600}.cmp-apm-default{color:var(--dim);font-weight:400}
.cmp-apm-words small{display:block;color:var(--dim);font-size:12.5px;line-height:1.4;margin-top:2px}
.cmp-apm-said{margin:2px 10px 4px;font-size:12px;color:var(--dim)}.cmp-apm-said:empty{display:none}
.cmp-apm-note{margin:4px 10px 6px;padding-top:8px;border-top:1px solid var(--line-soft);font-size:12px;line-height:1.45;color:var(--dim)}
.cmp-approval-menu .problem{margin:2px 10px}
/* The attach menu above Attach: Upload files, From Library. */
.cmp-attach-menu{min-width:200px;padding:4px;gap:2px}
.cmp-attach-opt{display:flex;align-items:center;gap:10px;min-height:34px;padding:0 10px;border:0;border-radius:min(8px,var(--r-cap));background:transparent;
  color:var(--ink);font:inherit;font-size:13.5px;font-weight:400;text-align:left;justify-content:flex-start;cursor:pointer}
.cmp-attach-opt:hover,.cmp-attach-opt:focus-visible{background:var(--accent-soft)}
.cmp-attach-opt svg{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
`;
  function addStyle() {
    if (document.getElementById('composer-css')) return;
    const s = document.createElement('style'); s.id = 'composer-css'; s.textContent = CSS; document.head.append(s);
  }
  const SVG = 'http://www.w3.org/2000/svg';
  function icon(paths, cls) {
    const sv = document.createElementNS(SVG, 'svg'); sv.setAttribute('viewBox', '0 0 24 24'); sv.setAttribute('aria-hidden', 'true');
    if (cls) sv.setAttribute('class', cls);
    for (const d of paths) { const p = document.createElementNS(SVG, 'path'); p.setAttribute('d', d); sv.append(p); }
    return sv;
  }
  const MIC = ['M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Z', 'M7 11a5 5 0 0 0 10 0', 'M12 16v3'];
  const MIC_OFF = ['M9 9v2a3 3 0 0 0 5.1 2.1', 'M15 9.3V5a3 3 0 0 0-5.7-1.3', 'M17 11a5 5 0 0 1-.6 2.3', 'M7 11a5 5 0 0 0 8.5 3.5', 'M12 16v3', 'M4 4l16 16'];
  // The round button's voice mark: a sound wave (the mockup's), not a microphone.
  const WAVE = ['M6 10v4', 'M10 7v10', 'M14 5v14', 'M18 9v6'];
  const PERSON = ['M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-7 8a7 7 0 0 1 14 0'];
  // Two arrows passing each other: Spread models.
  const SPREAD = ['M4 8h13l-3-3', 'M20 16H7l3 3'];
  // A telephone handset: a voice call.
  const PHONE = ['M5 4h3l2 5-2.5 1.5a11 11 0 0 0 5 5L14 13l5 2v3a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2Z'];
  const make = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  // An agent's @ handle: its name's words joined, each capitalised (Assumption auditor: @AssumptionAuditor).
  // A name's @ handle, always lowercase ("Critic" → critic, "Red Team" → red-team).
  const handleOf = name => String(name || '').trim().toLowerCase().split(/\s+/).filter(Boolean).join('-');

  let joinersCache = null;
  function defaultMentions() {
    if (!joinersCache) {
      // The page's own api() (it signs the request); a bare page falls back to fetch.
      const got = typeof api === 'function' ? api('/api/agents/joiners')
        : fetch('/api/agents/joiners', {credentials: 'same-origin'}).then(r => (r.ok ? r.json() : {agents: []}));
      joinersCache = got.then(d => (d && d.agents) || []).catch(() => []);
      setTimeout(() => { joinersCache = null; }, 60000);
    }
    return joinersCache;
  }
  // An agent deleted or restored (page/myagents.js, page/trash.js): the @ list is read again.
  addEventListener('haskap-agents-changed', () => { joinersCache = null; });

  function attach(box, opts) {
    opts = opts || {}; addStyle();
    const input = opts.input || box.querySelector('textarea');
    const send = opts.send || box.querySelector('.send');
    const bar = box.querySelector('.box-bar') || box;
    const inner = box.parentElement; inner.classList.add('cmp-inner');
    if (!send.querySelector('.cmp-mic')) send.append(icon(WAVE, 'cmp-mic'));
    let voice = null, voiceOn = false, wave = null, ctl = null, place = '', said = null, observer = null;
    let busy = false;
    const voiceWanted = opts.voice !== false;

    // The one round button: voice while the box is empty (and nothing runs), else the arrow.
    function refresh() {
      const m = send.dataset.mode || 'send';
      if (m !== 'send' && m !== 'voice') return;
      const empty = !input.value.trim() && !(box.querySelector('.files:not([hidden]) > *'));
      const talk = voiceWanted && empty && !busy && !input.readOnly && !!window.HaskapVoice;
      send.dataset.mode = talk ? 'voice' : 'send';
      send.setAttribute('aria-label', talk ? 'Voice' : 'Send');
      if (talk) { send.title = 'Voice: talk instead of typing; what you say goes into the box, nothing is sent by itself'; send.disabled = false; }
      else if (send.title.startsWith('Voice')) send.title = 'Send (Enter). Shift+Enter for a new line';
      paintReady();
    }

    // Whether the microphone can listen (page/voice.js watchReady): until the chosen speech model
    // is downloaded and checked, the round button and the call button say "Getting voice
    // ready…"; with none downloaded they point to Settings, Voice and look.
    let ready = {state: 'unknown'};
    function paintReady() {
      const st = ready.state;
      send.dataset.voiceReady = st;
      if (send.dataset.mode === 'voice')
        send.title = st === 'preparing' || st === 'none' ? 'Voice: ' + (ready.detail || 'Getting voice ready…')
          : 'Voice: talk instead of typing; what you say goes into the box, nothing is sent by itself';
      const ring = ctl && ctl.querySelector('[data-voice-btn=call]');
      if (ring) {
        ring.disabled = st === 'preparing';
        const words = st === 'preparing' ? (ready.detail || 'Getting voice ready…')
          : st === 'none' ? 'Download a speech model in Settings first' : 'Start a voice call';
        ring.setAttribute('aria-label', words); ring.title = st === 'ready' || st === 'unknown' ? 'Start a voice call with Haskap' : words;
        ring.dataset.ready = st;
      }
      if (wave) {
        let go = wave.querySelector('.cmp-voice-go');
        if (st === 'none' && !go) {
          go = make('a', 'cmp-voice-go', 'Open Settings to download a speech model');
          go.href = (window.HaskapVoice && window.HaskapVoice.settingsAddress) || '#settings/look/voice';
          go.dataset.part = 'composer-voice-settings'; go.onclick = () => endVoice(); wave.append(go);
        } else if (st !== 'none' && go) go.remove();
      }
    }
    const unwatchReady = window.HaskapVoice && window.HaskapVoice.watchReady
      ? window.HaskapVoice.watchReady(r => { ready = r || {state: 'unknown'}; paintReady(); }) : null;

    // Voice mode.
    function startVoice() {
      if (voiceOn || !window.HaskapVoice) return;
      if (!voice) {
        voice = window.HaskapVoice.attach(input, {onText: () => { input.dispatchEvent(new Event('input', {bubbles: true})); }});
        voice.el.hidden = true; voice.el.dataset.part = 'composer-voice'; box.append(voice.el);
      }
      voiceOn = true; box.classList.add('cmp-voice'); place = input.placeholder; input.placeholder = 'Listening…';
      ctl = make('span', 'cmp-voice-ctl'); ctl.dataset.part = 'composer-voice-controls';
      const mute = make('button', 'cmp-voice-btn cmp-voice-mute'); mute.type = 'button'; mute.dataset.voiceBtn = 'mute';
      mute.setAttribute('aria-pressed', 'false'); mute.setAttribute('aria-label', 'Mute the microphone'); mute.title = 'Mute the microphone';
      mute.append(icon(MIC_OFF));
      const end = make('button', 'cmp-voice-btn cmp-voice-end'); end.type = 'button'; end.dataset.voiceBtn = 'end';
      end.setAttribute('aria-label', 'End voice'); end.title = 'End voice'; end.append(icon(['M7 7l10 10', 'M17 7L7 17']));
      mute.onclick = () => toggleMute(mute); end.onclick = () => endVoice();
      ctl.append(mute);
      // A voice call with Haskap and its guests (page/voice_call.js), between Mute and End: in a
      // conversation, and on a fresh chat too (the call then starts its conversation). The words
      // said there go into the chat; dictation here ends first.
      if (opts.call && opts.call.available()) {
        const ring = make('button', 'cmp-voice-btn cmp-voice-call'); ring.type = 'button'; ring.dataset.voiceBtn = 'call';
        ring.setAttribute('aria-label', 'Start a voice call'); ring.title = 'Start a voice call with Haskap';
        ring.append(icon(PHONE));
        ring.onclick = () => {
          if (ready.state === 'preparing') return;
          if (ready.state === 'none') { endVoice(); location.hash = (window.HaskapVoice && window.HaskapVoice.settingsAddress) || '#settings/look/voice'; return; }
          endVoice(); opts.call.start();
        };
        ctl.append(ring);
      }
      ctl.append(end); send.after(ctl);
      wave = make('div', 'cmp-wave'); wave.dataset.part = 'composer-listening'; wave.setAttribute('role', 'status');
      wave.setAttribute('aria-label', 'Listening');
      for (let i = 0; i < 5; i++) wave.append(make('i'));
      said = make('span', 'cmp-wave-said'); wave.append(said);
      inner.prepend(wave);
      paintReady();
      // What voice.js says (no microphone, not installed, writing…) shows beside the wave.
      const src = voice.el.querySelector('.vc-said');
      if (src) { observer = new MutationObserver(() => { said.textContent = /^Listening/.test(src.textContent) ? '' : src.textContent; });
        observer.observe(src, {childList: true, characterData: true, subtree: true}); }
      voice.toggle();
      end.focus();
    }
    function toggleMute(b) {
      const on = b.getAttribute('aria-pressed') !== 'true'; b.setAttribute('aria-pressed', String(on));
      b.textContent = ''; b.append(icon(on ? MIC : MIC_OFF));
      b.setAttribute('aria-label', on ? 'Unmute the microphone' : 'Mute the microphone'); b.title = b.getAttribute('aria-label');
      input.placeholder = on ? 'Muted' : 'Listening…';
      if (wave) wave.classList.toggle('cmp-paused', on);
      // Muting ends this recording (its words go in); unmuting starts the next.
      if (voice) { if (on) voice.stop(); else voice.toggle(); }
    }
    function endVoice() {
      if (!voiceOn) return;
      voiceOn = false;
      if (voice) voice.stop();
      box.classList.remove('cmp-voice'); input.placeholder = place;
      if (observer) observer.disconnect();
      if (ctl) ctl.remove(); if (wave) wave.remove(); ctl = wave = null;
      refresh(); input.focus();
    }
    // The round button in voice mode starts voice; the page's own send handler never sees it.
    const onSendClick = e => {
      if (send.dataset.mode === 'voice') { e.stopImmediatePropagation(); e.preventDefault(); startVoice(); return; }
      if (opts.onSend && send.dataset.mode === 'send') { e.preventDefault(); const t = input.value; if (t.trim()) opts.onSend(t); }
    };
    send.addEventListener('click', onSendClick, true);

    // The @ list.
    let mention = null;
    function closeMention() { if (mention) { uiMenuClose(mention.bar); mention = null; } }
    async function openMention() {
      const m = /(^|\s)@([\w-]*)$/.exec(input.value.slice(0, input.selectionStart));
      if (!m) { closeMention(); return; }
      const q = m[2].toLowerCase();
      const all = await (opts.mentions || defaultMentions)();
      // Typing (or a pick) may have moved on while the list was read.
      if (!/(^|\s)@([\w-]*)$/.test(input.value.slice(0, input.selectionStart)) || document.activeElement !== input) {
        closeMention(); return;
      }
      const hits = all.filter(j => handleOf(j.name).toLowerCase().startsWith(q) || String(j.handle || '').toLowerCase().startsWith(q));
      if (!mention) {
        const lb = make('div', 'cmp-mention'); lb.setAttribute('role', 'listbox'); lb.dataset.part = 'composer-mentions';
        lb.setAttribute('aria-label', 'Agents that join conversations'); lb.id = 'cmp-mention-' + Math.random().toString(36).slice(2, 8);
        inner.prepend(lb); mention = {bar: lb, i: 0};
        input.setAttribute('aria-controls', lb.id);
        uiMenuOpen(lb, input, {from: 'bottom'});
      }
      mention.hits = hits; mention.i = Math.min(mention.i, Math.max(0, hits.length - 1));
      const lb = mention.bar; lb.textContent = '';
      if (!hits.length) { lb.append(make('div', 'cmp-mention-none', 'No agent by that name joins conversations')); return; }
      hits.forEach((h, i) => {
        const o = make('button', 'cmp-mention-opt'); o.type = 'button'; o.setAttribute('role', 'option'); o.tabIndex = -1;
        o.setAttribute('aria-selected', String(i === mention.i)); o.dataset.mention = String(i); o.title = h.does || '';
        o.append(icon(PERSON), make('span', 'cmp-mention-name', h.name), make('span', 'cmp-mention-by', h.by || ''));
        lb.append(o);
      });
      const sel = lb.querySelector('[aria-selected=true]');
      if (sel) { const top = sel.offsetTop, bot = top + sel.offsetHeight;
        if (top < lb.scrollTop) lb.scrollTop = top; else if (bot > lb.scrollTop + lb.clientHeight) lb.scrollTop = bot - lb.clientHeight; }
    }
    function pickMention(h) {
      const pos = input.selectionStart;
      const before = input.value.slice(0, pos).replace(/@[\w-]*$/, '@' + String(h.handle || handleOf(h.name)).toLowerCase() + ' ');
      input.value = before + input.value.slice(pos); input.focus(); input.selectionStart = input.selectionEnd = before.length;
      closeMention(); input.dispatchEvent(new Event('input', {bubbles: true}));
    }
    const onInput = () => { refresh(); openMention(); };
    input.addEventListener('input', onInput);
    input.addEventListener('click', openMention);
    // Before the page's own keys (capture on the box): the list's keys, Enter sending on create.
    const onKey = e => {
      if (e.target !== input) return;
      if (mention && mention.hits && mention.hits.length) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          mention.i = (mention.i + (e.key === 'ArrowDown' ? 1 : -1) + mention.hits.length) % mention.hits.length;
          openMention(); e.preventDefault(); e.stopImmediatePropagation(); return;
        }
        if (e.key === 'Enter' || e.key === 'Tab') { pickMention(mention.hits[mention.i]); e.preventDefault(); e.stopImmediatePropagation(); return; }
      }
      if (mention && e.key === 'Escape') { closeMention(); e.preventDefault(); e.stopImmediatePropagation(); return; }
      if (voiceOn && e.key === 'Escape') { endVoice(); return; }
      if (opts.onSend && e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault(); if (send.dataset.mode === 'send' && input.value.trim()) opts.onSend(input.value);
      }
    };
    box.addEventListener('keydown', onKey, true);
    const onDown = e => {
      const o = e.target.closest && e.target.closest('.cmp-mention [data-mention]');
      if (o && mention && o.closest('.cmp-mention') === mention.bar) { e.preventDefault(); pickMention(mention.hits[Number(o.dataset.mention)]); }
      else if (mention && !(e.target.closest && e.target.closest('.cmp-mention'))) closeMention();
      if (menu && !(e.target.closest && (e.target.closest('.cmp-model-menu') || e.target.closest('.cmp-model')))) closeMenu();
      if (apMenu && !(e.target.closest && (e.target.closest('.cmp-approval-menu') || e.target.closest('.cmp-approval')))) closeApproval();
    };
    document.addEventListener('mousedown', onDown, true);

    // The model, a small picker inside the box.
    let picker = null, menu = null;
    let menuDone = null;
    function closeMenu() {
      if (!menu) return;
      if (typeof menuDone === 'function') menuDone(menu);
      uiMenuClose(menu); menu = menuDone = null; if (picker) picker.setAttribute('aria-expanded', 'false');
    }
    function drawModel() {
      if (!opts.model) { if (picker) picker.remove(); picker = null; return; }
      if (!picker) {
        picker = make('button', 'ghost small cmp-model'); picker.type = 'button'; picker.dataset.part = 'composer-model';
        picker.setAttribute('aria-haspopup', 'dialog'); picker.setAttribute('aria-expanded', 'false');
        picker.onclick = e => {
          if (uiMenuRepeat(e)) return;          // a double-click keeps it open
          if (menu) { closeMenu(); return; }
          closeApproval();
          menu = make('div', 'cmp-model-menu'); menu.dataset.part = 'composer-model-menu'; menu.setAttribute('role', 'dialog');
          menu.setAttribute('aria-label', 'The model');
          if (opts.model.menu) menuDone = opts.model.menu(menu, closeMenu);
          inner.append(menu); picker.setAttribute('aria-expanded', 'true');
          uiMenuOpen(menu, picker, {from: 'bottom', side: 'left'});
          menu.addEventListener('keydown', e => { if (e.key === 'Escape') { closeMenu(); picker.focus(); } });
        };
        // On the left, right after Attach (first in the bar when there is no Attach).
        const attachBtn = bar.querySelector('#attach, .cmp-attach');
        if (attachBtn) attachBtn.after(picker); else bar.prepend(picker);
      }
      const label = opts.model.label() || '';
      picker.hidden = !label;
      picker.textContent = label;
      picker.title = (opts.model.title && opts.model.title()) || label;
    }

    // The Spread models pill, right after the model: shown only when more than one connection is
    // connected; a toggle (aria-pressed) for this conversation (on the home, for new ones).
    let pill = null, pillBusy = false;
    function drawSpread() {
      if (!opts.spread) return;
      if (!pill) {
        pill = make('button', 'ghost small cmp-spread'); pill.type = 'button'; pill.dataset.part = 'composer-spread';
        pill.append(icon(SPREAD), make('span', 'cmp-spread-word', 'Spread models'));
        pill.onclick = async () => {
          if (pillBusy) return;
          pillBusy = true; pill.disabled = true;
          const want = pill.getAttribute('aria-pressed') !== 'true';
          const r = await opts.spread.toggle(want);
          pillBusy = false; pill.disabled = false;
          if (r && r.ok === false && r.error && typeof announce === 'function') announce(r.error);
          drawSpread();
        };
      }
      if (picker && pill.previousElementSibling !== picker) picker.after(pill);
      else if (!picker && !pill.isConnected) send.before(pill);
      const on = !!opts.spread.on();
      pill.hidden = !opts.spread.shown();
      pill.setAttribute('aria-pressed', String(on));
      pill.setAttribute('aria-label', 'Spread models');
      // This conversation only: the general setting is the switch on Agents and workflows.
      pill.title = (on ? 'Spread models is on: each agent here takes a model of a different family, where one is connected. '
        : 'Spread models is off: each agent here uses the first available model on its list. ')
        + 'This conversation only. Your general setting is on Agents and workflows';
    }

    // The owner's approval mode, a chip by the round button (page/approval_modes.js).
    let chip = null, apMenu = null, unwatch = null;
    const AP = () => window.HaskapApprovalMode;
    // The pop-up opens upward from the chip, its right edge on the chip's (moved left no further
    // than keeps it 8px inside the window on a narrow screen), about 420px wide.
    function placeApproval() {
      if (!apMenu || !chip) return;
      const box = inner.getBoundingClientRect(), c = chip.getBoundingClientRect(), w = apMenu.offsetWidth;
      let right = c.right;
      if (right - w < 8) right = Math.min(innerWidth - 8, w + 8);
      apMenu.style.right = Math.round(box.right - right) + 'px';
    }
    function closeApproval(back) {
      if (!apMenu) return;
      removeEventListener('resize', placeApproval);
      uiMenuClose(apMenu); apMenu = null; if (chip) { chip.setAttribute('aria-expanded', 'false'); if (back) chip.focus(); }
    }
    async function openApproval() {
      if (apMenu) { closeApproval(); return; }
      closeMenu();
      apMenu = make('div', 'cmp-model-menu cmp-approval-menu'); apMenu.dataset.part = 'composer-approval-menu';
      apMenu.setAttribute('role', 'dialog'); apMenu.setAttribute('aria-label', 'Approval mode');
      apMenu.id = 'cmp-approval-' + Math.random().toString(36).slice(2, 8); chip.setAttribute('aria-controls', apMenu.id);
      apMenu.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeApproval(true); } });
      const mine = apMenu, before = AP().now() || {};
      AP().fill(mine, icon); inner.append(mine); chip.setAttribute('aria-expanded', 'true');
      placeApproval(); addEventListener('resize', placeApproval);
      uiMenuOpen(mine, chip, {from: 'bottom', side: 'right'});
      // Read again (another tab may have changed it); drawn again only when it differs.
      const now = await AP().read(true) || {};
      if (apMenu !== mine) return;
      if (now.mode !== before.mode || now.problem !== before.problem) { AP().fill(mine, icon); placeApproval(); }
      mine.dataset.ready = 'true';
    }
    function drawApproval(v) {
      if (opts.approval === false || !AP()) return;
      v = v || AP().now();
      if (!chip) {
        chip = make('button', 'ghost small cmp-approval'); chip.type = 'button'; chip.dataset.part = 'composer-approval';
        chip.setAttribute('aria-haspopup', 'dialog'); chip.setAttribute('aria-expanded', 'false'); chip.hidden = true;
        chip.onclick = e => { if (!uiMenuRepeat(e)) openApproval(); };   // a double-click keeps it open
        chip.addEventListener('keydown', e => {
          if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && !apMenu) { e.preventDefault(); openApproval(); }
          if (e.key === 'Escape' && apMenu) { e.preventDefault(); closeApproval(true); }
        });
        send.before(chip);
        unwatch = AP().watch(x => drawApproval(x));
      }
      if (!v) { chip.hidden = true; AP().read(); return; }
      const id = v.mode, name = AP().nameOf(v, id);
      chip.hidden = false; chip.dataset.mode = id; chip.textContent = '';
      chip.append(icon(AP().ICON[id] || AP().ICON.ask), make('span', 'cmp-approval-word', AP().SHORT[id] || name));
      chip.setAttribute('aria-label', 'Approval mode: ' + name);
      chip.title = 'Approval mode: ' + name + '. Choose what happens when a run’s checks finish';
    }

    const handle = {
      box, input, send,
      refresh() { refresh(); drawModel(); drawSpread(); drawApproval(); },
      setBusy(b) { busy = !!b; refresh(); },
      focus() { input.focus(); },
      value() { return input.value; },
      clear() { input.value = ''; input.dispatchEvent(new Event('input', {bubbles: true})); },
      endVoice, startVoice, closeMention,
      destroy() {
        endVoice(); closeMention(); closeMenu(); closeApproval(); if (unwatch) unwatch(); if (unwatchReady) unwatchReady(); if (chip) chip.remove();
        if (pill) pill.remove();
        send.removeEventListener('click', onSendClick, true); box.removeEventListener('keydown', onKey, true);
        input.removeEventListener('input', onInput); input.removeEventListener('click', openMention);
        document.removeEventListener('mousedown', onDown, true);
        if (voice) voice.destroy();
      },
    };
    box.haskapComposer = handle;
    refresh(); drawModel(); drawSpread(); drawApproval();
    return handle;
  }

  // A new composer of its own: the same markup and behaviour as the page's box.
  function create(opts) {
    opts = opts || {};
    const outer = make('div', 'composer cmp-own'); const inner = make('div', 'inner'); outer.append(inner);
    const box = make('div', 'box'); inner.append(box);
    const input = make('textarea'); input.rows = 1; input.setAttribute('aria-label', opts.label || 'Message');
    input.placeholder = opts.placeholder || '';
    const bar = make('div', 'box-bar');
    const send = make('button', 'primary icon send'); send.type = 'button'; send.dataset.mode = 'send'; send.setAttribute('aria-label', 'Send');
    send.append(icon(['M12 19V5M5 12l7-7 7 7'], 'arrow'));
    send.querySelector('.arrow').setAttribute('style', 'width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round');
    bar.append(send); box.append(input, bar);
    input.addEventListener('input', () => { input.style.height = 'auto'; input.style.height = Math.min(200, input.scrollHeight) + 'px'; });
    const h = attach(box, {...opts, input, send});
    return {...h, el: outer};
  }

  // The attach menu: a small pop-up above Attach (button) with its choices ([{label, part,
  // icon ("upload" | "library"), run()}]), opening on the left like the model's; a choice, a
  // second press, Escape or a click elsewhere closes it, and focus goes back to Attach.
  const ATTACH_ICONS = {upload: ['M12 16V4', 'M7 9l5-5 5 5', 'M5 20h14'],
    library: ['M4 5h4v14H4z', 'M10 5h4v14h-4z', 'M16 6l3.5-1 3 13.5-3.5 1z']};
  let attachOpen = null;
  function closeAttachMenu(focus) {
    if (!attachOpen) return;
    const {menu, button, off} = attachOpen; attachOpen = null;
    document.removeEventListener('mousedown', off, true);
    button.setAttribute('aria-expanded', 'false');
    if (typeof uiMenuClose === 'function') uiMenuClose(menu); else menu.remove();
    if (focus) button.focus();
  }
  function attachMenu(button, choices) {
    if (attachOpen) { closeAttachMenu(true); return; }
    addStyle();
    const holder = (button.closest('.box') || button).parentElement;
    holder.classList.add('cmp-inner');
    const menu = make('div', 'cmp-model-menu cmp-attach-menu'); menu.dataset.part = 'attach-menu';
    menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', 'Attach');
    for (const c of choices) {
      const b = make('button', 'cmp-attach-opt'); b.type = 'button'; b.setAttribute('role', 'menuitem');
      if (c.part) b.dataset.part = c.part;
      if (ATTACH_ICONS[c.icon]) b.append(icon(ATTACH_ICONS[c.icon]));
      b.append(make('span', null, c.label));
      b.onclick = () => { closeAttachMenu(false); c.run(); };
      menu.append(b);
    }
    menu.addEventListener('keydown', e => {
      const opts = [...menu.querySelectorAll('.cmp-attach-opt')], i = opts.indexOf(document.activeElement);
      if (e.key === 'Escape') { e.preventDefault(); closeAttachMenu(true); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); opts[(i + (e.key === 'ArrowDown' ? 1 : opts.length - 1)) % opts.length].focus(); }
    });
    const off = e => { if (!(e.target.closest && (e.target.closest('.cmp-attach-menu') || e.target === button || button.contains(e.target)))) closeAttachMenu(false); };
    document.addEventListener('mousedown', off, true);
    holder.append(menu); button.setAttribute('aria-expanded', 'true'); button.setAttribute('aria-haspopup', 'menu');
    attachOpen = {menu, button, off};
    if (typeof uiMenuOpen === 'function') uiMenuOpen(menu, button, {from: 'bottom', side: 'left'});
    const first = menu.querySelector('.cmp-attach-opt'); if (first) first.focus();
  }

  window.HaskapComposer = {attach, create, handleOf, attachMenu};
})();
