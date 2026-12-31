// harness/ui/page/voice.js
// Purpose: Voice input for any conversation box: a Talk button with a level meter that puts what was said at the cursor, beside typing, never sending.
// Used by: the page, as one of its parts (harness.ui.server.page_script); a conversation box calls
//   HaskapVoice.attach(textarea) and places the returned element beside it (Haskap's
//   chat box and the others). Talks to POST /api/voice/transcribe and reads GET
//   /api/voice/status (harness.voice.route).
//
// Type, talk, or both: talking never replaces typing. Click Talk to start and click again to
// stop (toggle), or hold it down and let go to stop (press-to-talk); Escape while recording
// discards the recording. The microphone is recorded with WebAudio and turned here into a
// 16 kHz mono 16-bit WAV, so the server needs no audio decoder; it is turned into text on this
// computer (the pinned speech model), and the text goes in at the box's cursor (or replaces its
// selection) without sending anything, so it can be corrected before Send. The microphone is
// released after every recording. Nothing is stored in the browser. Until the chosen speech model
// is downloaded and checked (the status's "ready", harness.voice.choices.readiness), Talk says
// "Getting voice ready…" and starts once it is ready; with none downloaded it points to Settings,
// Voice & look. HaskapVoice.watchReady tells other parts (the composer's mic and call buttons)
// the same; HaskapVoice.record records until Stop for Settings' Test your setup.
(function () {
  'use strict';
  const ROUTE = '/api/voice/transcribe';
  const RATE = 16000;
  const HOLD_MS = 350;           // held longer than this, Talk works as press-to-talk
  const READY_POLL_MS = 1500;    // how often the status is read while voice is getting ready
  const SETTINGS = '#settings/look/voice';   // where the speech models are downloaded
  const READYING = T('Getting voice ready…');
  const VOICE_CSS = `
.vc{display:inline-flex;align-items:center;gap:6px;vertical-align:middle;max-width:100%}
.vc-btn{display:inline-flex;align-items:center;gap:6px;min-height:32px;padding:4px 10px;border:1px solid var(--line);border-radius:var(--r-ctl);background:var(--panel);color:var(--ink);font:inherit;font-size:13.5px;cursor:pointer;touch-action:none;user-select:none}
.vc-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.vc-btn[aria-pressed="true"]{background:var(--accent);color:var(--on-accent);border-color:var(--accent);font-weight:600}
.vc-btn:disabled{opacity:.55;cursor:default}
.vc-dot{width:9px;height:9px;border-radius:min(50%,var(--r-cap));border:2px solid currentColor;box-sizing:border-box}
.vc-btn[aria-pressed="true"] .vc-dot{background:currentColor}
.vc-meter{position:relative;width:56px;height:6px;border-radius:min(3px,var(--r-cap));background:var(--line-soft);overflow:hidden}
.vc-meter[hidden]{display:none}
.vc-level{position:absolute;inset-inline-start:0;top:0;bottom:0;width:0;background:var(--accent);transition:width 60ms linear}
.vc-keep{min-height:24px;padding:0 8px;font-size:12px;flex:none}
.vc-said{font-size:12.5px;color:var(--dim);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-go{font-size:12.5px;white-space:nowrap}
.vc-go[hidden]{display:none}
@media (prefers-reduced-motion:reduce){.vc-level{transition:none}}`;
  let statusOnce = null;

  // Adds the module's styles to the page once.
  function addStyle() {
    if (document.getElementById('vc-style')) return;
    const s = document.createElement('style'); s.id = 'vc-style'; s.textContent = VOICE_CSS;
    document.head.appendChild(s);
  }

  // Posts body to the voice route with the page's session (the page's api() when present).
  // Returns: the parsed answer; a refusal object {error} when the server could not be reached.
  async function call(body) {
    const opts = {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
    try {
      if (typeof api === 'function') return await api(ROUTE, opts);
      opts.headers['X-Haskap-Session'] = (typeof SESSION === 'string') ? SESSION : '';
      return await (await fetch(ROUTE, opts)).json();
    } catch (e) {
      if (e && e.message === 'locked') throw e;
      return {error: T('Could not reach Haskap. Check it is still running, then try again.')};
    }
  }

  // Returns: whether voice input is ready here ({state, detail, fix, max_seconds}), asked once,
  // with a read (GET /api/voice/status): drawing a page sends nothing that changes anything.
  function voiceStatus(fresh) {
    if (!statusOnce || fresh) {
      statusOnce = (async () => {
        try {
          if (typeof api === 'function') return await api('/api/voice/status?brief=1');
          return await (await fetch('/api/voice/status?brief=1', {headers: {'X-Haskap-Session': (typeof SESSION === 'string') ? SESSION : ''}})).json();
        } catch (e) { if (e && e.message === 'locked') throw e; return {state: 'unknown'}; }
      })().catch(() => ({state: 'unknown'}));
      if (fresh) statusOnce.then(tellReady);
    }
    return statusOnce;
  }

  // Returns: whether the microphone can listen now, from a status (harness.voice.choices
  //   .readiness): {state: 'ready' | 'preparing' | 'none' | 'unknown', detail, settings}. A
  //   status without it (an older server) counts as ready when voice input is.
  function readiness(st) {
    st = st || {};
    if (st.ready && st.ready.state) return st.ready;
    if (st.state === 'ready') return {state: 'ready', detail: T('Voice: ready.')};
    if (st.state === 'unknown' || !st.state) return {state: 'unknown', detail: ''};
    return {state: 'none', detail: st.detail || T('Voice input is not available.'), settings: SETTINGS};
  }

  // The parts of the page that show whether the microphone is ready (the mic and call buttons):
  // each told the readiness now and whenever it changes. While it is not ready, the status is read
  // again every READY_POLL_MS while it is getting ready (a read, GET /api/voice/status: the server checks the chosen model
  // in the background and the download moves on), and only while someone is listening.
  const watchers = new Set();
  let lastReady = null, readyTimer = 0;
  // Tells every watcher the readiness of status st when it changed; polls while not ready.
  function tellReady(st) {
    const r = readiness(st), key = r.state + '|' + (r.detail || '');
    if (key !== lastReady) { lastReady = key; for (const fn of [...watchers]) { try { fn(r); } catch (e) { /* a watcher's own problem */ } } }
    clearTimeout(readyTimer); readyTimer = 0;
    if (watchers.size && r.state === 'preparing') readyTimer = setTimeout(() => { voiceStatus(true); }, READY_POLL_MS);
  }
  // Calls fn(readiness) now and on each change. Returns: a function that stops it.
  function watchReady(fn) {
    watchers.add(fn);
    voiceStatus().then(st => { if (watchers.has(fn)) { try { fn(readiness(st)); } catch (e) { /* its own */ } } tellReady(st); });
    return () => { watchers.delete(fn); if (!watchers.size) { clearTimeout(readyTimer); readyTimer = 0; } };
  }
  // Returns: a Promise of the status once the microphone is no longer getting ready (or gone).
  function untilReady(stillWanted) {
    return new Promise(resolve => {
      const step = async () => {
        if (stillWanted && !stillWanted()) { resolve(null); return; }
        const st = await voiceStatus(true);
        if (readiness(st).state !== 'preparing') { resolve(st); return; }
        setTimeout(step, READY_POLL_MS);
      };
      setTimeout(step, READY_POLL_MS);
    });
  }

  // Returns: the mono Float32 chunks joined and resampled from rate to RATE (averaging each
  //   output sample's span, which also removes what lies above 8 kHz well enough for speech).
  function resample(chunks, rate) {
    let n = 0; chunks.forEach(c => { n += c.length; });
    const all = new Float32Array(n); let o = 0;
    chunks.forEach(c => { all.set(c, o); o += c.length; });
    if (rate === RATE) return all;
    const ratio = rate / RATE, out = new Float32Array(Math.floor(n / ratio));
    for (let i = 0; i < out.length; i++) {
      const a = Math.floor(i * ratio), b = Math.max(a + 1, Math.floor((i + 1) * ratio));
      let s = 0; for (let j = a; j < b && j < n; j++) s += all[j];
      out[i] = s / (b - a);
    }
    return out;
  }

  // Returns: the samples as a 16-bit PCM mono WAV file at RATE (an ArrayBuffer).
  function wav(samples) {
    const buf = new ArrayBuffer(44 + samples.length * 2), v = new DataView(buf);
    const str = (at, s) => { for (let i = 0; i < s.length; i++) v.setUint8(at + i, s.charCodeAt(i)); };
    str(0, 'RIFF'); v.setUint32(4, 36 + samples.length * 2, true); str(8, 'WAVE'); str(12, 'fmt ');
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true);
    v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i++) {
      const x = Math.max(-1, Math.min(1, samples[i]));
      v.setInt16(44 + i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true);
    }
    return buf;
  }

  // Returns: the bytes of buf in base64 (in slices, so a long clip does not overflow the stack).
  function base64(buf) {
    const bytes = new Uint8Array(buf); let s = '';
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }

  // Puts text into box at its cursor (replacing a selection), with a space between it and a
  // word just before or after, then tells the box it changed (an input event) and leaves the
  // cursor after it. Nothing is sent.
  function insertAtCursor(box, text) {
    text = (text || '').trim(); if (!text) return;
    const start = box.selectionStart != null ? box.selectionStart : box.value.length;
    const end = box.selectionEnd != null ? box.selectionEnd : start;
    const before = box.value.slice(0, start), after = box.value.slice(end);
    const lead = before && !/\s$/.test(before) ? ' ' : '';
    const trail = after && !/^\s/.test(after) ? ' ' : '';
    box.setRangeText(lead + text + trail, start, end, 'end');
    box.dispatchEvent(new Event('input', {bubbles: true}));
  }

  // One recording from the microphone: start() asks for it, level() reads the meter,
  // stop() gives the samples at RATE and releases the microphone; cancel() releases it.
  class Recorder {
    // Asks for the microphone and starts collecting its samples.
    // Errors: the browser's (NotAllowedError when refused, NotFoundError with no microphone).
    async start() {
      this.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1,
        echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
      const Ctx = window.AudioContext || window.webkitAudioContext;
      this.ctx = new Ctx(); this.chunks = []; this.began = performance.now();
      const src = this.ctx.createMediaStreamSource(this.stream);
      this.analyser = this.ctx.createAnalyser(); this.analyser.fftSize = 1024;
      this.proc = this.ctx.createScriptProcessor(4096, 1, 1);
      this.proc.onaudioprocess = e => { this.chunks.push(new Float32Array(e.inputBuffer.getChannelData(0))); };
      const mute = this.ctx.createGain(); mute.gain.value = 0;
      src.connect(this.analyser); src.connect(this.proc); this.proc.connect(mute); mute.connect(this.ctx.destination);
      this.buf = new Float32Array(this.analyser.fftSize);
    }
    // Returns: the input level now, 0 to 1 (RMS, scaled so ordinary speech fills most of it).
    level() {
      if (!this.analyser) return 0;
      this.analyser.getFloatTimeDomainData(this.buf);
      let s = 0; for (let i = 0; i < this.buf.length; i++) s += this.buf[i] * this.buf[i];
      return Math.min(1, Math.sqrt(s / this.buf.length) * 4);
    }
    // Returns: the seconds recorded so far.
    seconds() { return (performance.now() - this.began) / 1000; }
    // Releases the microphone and the audio graph.
    cancel() {
      try { if (this.proc) this.proc.onaudioprocess = null; } catch (e) { /* already gone */ }
      if (this.stream) this.stream.getTracks().forEach(t => t.stop());
      if (this.ctx && this.ctx.state !== 'closed') this.ctx.close().catch(() => {});
      this.analyser = null;
    }
    // Returns: the recording at RATE, after releasing the microphone.
    stop() { const rate = this.ctx ? this.ctx.sampleRate : RATE; this.cancel(); return resample(this.chunks || [], rate); }
  }

  // Attaches voice input to a text box.
  // Inputs: box is a textarea or text input; opts.language a Whisper language code (else the
  //   browser's language, so a short or noisy clip is not heard as another language); opts.onText(text), when given, is called after the text went in.
  // Returns: {el, toggle, stop, cancel, destroy}: el is the control to place beside the box.
  function attach(box, opts) {
    opts = opts || {}; addStyle();
    const root = document.createElement('span'); root.className = 'vc';
    const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'vc-btn';
    btn.setAttribute('aria-pressed', 'false');
    const dot = document.createElement('span'); dot.className = 'vc-dot'; dot.setAttribute('aria-hidden', 'true');
    const word = document.createElement('span'); word.textContent = T('Talk');
    btn.append(dot, word);
    const meter = document.createElement('span'); meter.className = 'vc-meter'; meter.hidden = true;
    meter.setAttribute('aria-hidden', 'true');
    const bar = document.createElement('span'); bar.className = 'vc-level'; meter.append(bar);
    const said = document.createElement('span'); said.className = 'vc-said'; said.setAttribute('role', 'status');
    const go = document.createElement('a'); go.className = 'vc-go'; go.href = SETTINGS; go.hidden = true;
    go.textContent = T('Open Settings'); go.dataset.part = 'voice-settings-link';
    // Type it anyway: a line the filter took for one made up in silence, offered back.
    const keep = document.createElement('button'); keep.type = 'button'; keep.className = 'vc-keep'; keep.hidden = true;
    keep.textContent = T('Type it anyway'); keep.dataset.part = 'voice-keep';
    root.append(btn, meter, said, keep, go);
    let rec = null, busy = false, raf = 0, downAt = 0, maxSeconds = 120, waiting = false;
    btn.title = T('Talk: click to start and again to stop, or hold and let go. The words go in at the cursor; nothing is sent.');

    // Says t in the line beside Talk (going, or ending in "…": with the arcs, a wait).
    const say = (t, going) => { uiSay(said, t || '', going); said.title = t || ''; keep.hidden = true; keep.onclick = null; };
    // Draws the level meter and the elapsed time while recording; stops at the length limit.
    const tick = () => {
      if (!rec) return;
      bar.style.width = Math.round(rec.level() * 100) + '%';
      const s = rec.seconds(); say(T('Listening… {n} s', {n: Math.floor(s)}));
      if (s >= maxSeconds) { stop(); return; }
      raf = requestAnimationFrame(tick);
    };
    // Shows idle, waiting (voice getting ready), recording or working.
    const show = state => {
      btn.setAttribute('aria-pressed', state === 'recording' ? 'true' : 'false');
      uiSay(word, state === 'recording' ? T('Stop') : state === 'working' ? T('Writing…') : state === 'waiting' ? READYING : T('Talk'));
      btn.disabled = state === 'working'; meter.hidden = state !== 'recording';
      if (state !== 'recording') { cancelAnimationFrame(raf); bar.style.width = '0'; }
    };
    // Shows or hides the link to Settings (no speech model downloaded).
    const goSettings = show => { go.hidden = !show; };
    // Starts a recording, or says why it cannot. While voice is getting ready (the chosen model
    // downloading or being checked) it says so and starts once it is ready, unless Talk is
    // pressed again meanwhile; with no model downloaded it points to Settings.
    async function start() {
      if (rec || busy) return;
      if (waiting) { waiting = false; say(''); show('idle'); return; }
      let st = await voiceStatus(true);
      let ready = readiness(st);
      if (ready.state === 'preparing') {
        waiting = true; show('waiting'); say(ready.detail || READYING, true); goSettings(false);
        st = await untilReady(() => waiting);
        if (!waiting || !st) return;
        waiting = false; show('idle'); ready = readiness(st);
      }
      if (ready.state === 'none') { say(ready.detail || T('No speech model is downloaded yet.')); goSettings(true); return; }
      goSettings(false);
      if (st.state && st.state !== 'ready') { say(st.detail || st.error || T('Voice input is not available.')); return; }
      if (st.max_seconds) maxSeconds = st.max_seconds;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { say(T('This browser cannot record here.')); return; }
      const r = new Recorder();
      try { await r.start(); } catch (e) {
        r.cancel();
        say(e && e.name === 'NotAllowedError' ? T('The microphone was not allowed. Allow it in the browser to talk.') :
            e && e.name === 'NotFoundError' ? T('No microphone was found.') : T('The microphone could not be opened.'));
        return;
      }
      rec = r; show('recording'); tick();
    }
    // Stops the recording and puts its words in at the cursor.
    async function stop() {
      if (!rec) { if (waiting) { waiting = false; show('idle'); say(''); } return; }
      const r = rec; rec = null; const samples = r.stop(); show('working'); busy = true;
      say(T('Turning speech into text on this computer…'));
      try {
        if (samples.length < RATE * 0.25) { say(T('Too short to hear anything.')); return; }
        const res = await call({op: 'transcribe', audio: base64(wav(samples)), source: 'local', language: opts.language || ''});
        if (res.error) { say(res.error); return; }
        if (!res.text && res.unsure) {
          // Left out as a line made up in silence: said so, and offered back, never lost unseen.
          const line = res.unsure;
          say(T('Left out “{text}”: it sounded like silence.', {text: line}));
          keep.hidden = false;
          keep.onclick = () => { insertAtCursor(box, line); say(''); if (opts.onText) opts.onText(line); };
          return;
        }
        if (!res.text) { say(T('No words were heard.')); return; }
        // A chosen model that could not be used: the default heard it, and the notice says so.
        insertAtCursor(box, res.text); say(res.notice || '');
        if (opts.onText) opts.onText(res.text);
      } catch (e) { say(''); }
      finally { busy = false; show('idle'); }
    }
    // Discards a recording in progress.
    function cancel() {
      if (!rec) { if (waiting) { waiting = false; show('idle'); say(''); } return; }
      rec.cancel(); rec = null; show('idle'); say(T('Recording discarded.'));
    }
    const toggle = () => (rec ? stop() : start());

    btn.addEventListener('pointerdown', e => { if (e.button !== 0) return; downAt = performance.now(); if (!rec) start(); else downAt = 0; });
    btn.addEventListener('pointerup', () => {
      // A long hold is press-to-talk; a click while recording (downAt 0) stops it.
      if (rec && (downAt === 0 || performance.now() - downAt > HOLD_MS)) stop();
      downAt = -1;
    });
    btn.addEventListener('click', e => { if (e.detail === 0) toggle(); });   // keyboard: Enter or Space
    const onKey = e => { if (e.key === 'Escape' && rec) { e.preventDefault(); cancel(); } };
    document.addEventListener('keydown', onKey, true);
    show('idle');
    // Talk's tooltip says whether voice is ready: "Getting voice ready…", or where to download a
    // speech model.
    const talkTitle = btn.title;
    const unwatch = watchReady(r => {
      btn.dataset.ready = r.state;
      btn.title = r.state === 'ready' || r.state === 'unknown' ? talkTitle : (r.detail || READYING);
      if (r.state === 'ready') goSettings(false);
    });
    return {el: root, toggle, stop, cancel,
            destroy() { cancel(); unwatch(); document.removeEventListener('keydown', onKey, true); root.remove(); }};
  }

  // Records the microphone in this browser until stop() (Settings' Test your setup) or max
  // seconds, calling tick(seconds recorded) as it goes.
  // Returns: a Promise of {stop() (ends it; done then gives the clip), cancel() (ends it; done
  //   gives {cancelled: true}), level() (the input level now, 0 to 1), done: a Promise of {audio: a 16 kHz mono 16-bit WAV, base64},
  //   {cancelled} or {error} in words}, or of {error} when the microphone cannot be opened. The
  //   microphone is released afterwards; nothing is stored.
  async function record(max, tick) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return {error: T('This browser cannot record here.')};
    const r = new Recorder();
    try { await r.start(); } catch (e) {
      r.cancel();
      return {error: e && e.name === 'NotAllowedError' ? T('The microphone was not allowed. Allow it in the browser to try it.') :
              e && e.name === 'NotFoundError' ? T('No microphone was found.') : T('The microphone could not be opened.')};
    }
    let end = null, timer = 0;
    const done = new Promise(resolve => { end = resolve; });
    const finish = how => {
      if (!end) return; const resolve = end; end = null; clearTimeout(timer);
      if (how === 'cancel') { r.cancel(); resolve({cancelled: true}); return; }
      const samples = r.stop();
      resolve(samples.length < RATE * 0.25 ? {error: T('Too short to hear anything.')} : {audio: base64(wav(samples))});
    };
    const step = () => {
      if (!end) return;
      const s = r.seconds();
      if (tick) tick(s);
      if (s >= max) { finish('stop'); return; }
      timer = setTimeout(step, 100);
    };
    step();
    return {stop: () => finish('stop'), cancel: () => finish('cancel'), level: () => (end ? r.level() : 0), done};
  }

  // Records seconds of the microphone (record() stopped after that long), calling tick(seconds
  // left) as it goes.
  // Returns: {audio} or {error}, as record's done.
  async function recordFor(seconds, tick) {
    const h = await record(seconds, s => { if (tick) tick(Math.max(0, seconds - s)); });
    return h.error ? h : h.done;
  }

  window.HaskapVoice = {attach, insertAtCursor, status: voiceStatus, readiness, watchReady,
    record, recordFor, settingsAddress: SETTINGS, _wav: wav, _resample: resample};
})();
