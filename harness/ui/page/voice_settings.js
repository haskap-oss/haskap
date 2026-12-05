// harness/ui/page/voice_settings.js
// Purpose: Settings → Voice and look → Voice: every speech model Haskap pins (Whisper's sizes,
//   smallest first, then Parakeet) with its state (✓ Downloaded, Downloading · 45% with Cancel,
//   Not downloaded with Download), the one in use marked and picked only once downloaded, Delete
//   for a downloaded one not in use; whether the microphone is ready; "Clean up background noise
//   first" (a switch that says On or Off, and the noise-removal models picked the same way as the
//   speech models); the two voice filters ("Leave out sounds that aren't words", "Leave out lines
//   the model makes up in silence": a switch each, with examples of what the model writes and
//   what gets typed); Test your setup at the bottom (Record, then Stop: the clip sent as the
//   microphone sends it, so what gets typed with every setting above, with what the model wrote
//   when a filter changed it); and the state of Haskap's own voice (Kokoro).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawLookSettings
//   (drawVoiceSettings, voiceSpeechLine).
//
// Reads GET /api/voice/status (harness.voice.route.status: the pinned models with their states,
// the one in use, whether the microphone is ready, the noise filter) and writes through POST
// /api/voice/transcribe with {op: "download" | "cancel" | "choose" | "remove", model},
// {op: "denoise", on}, {op: "denoise_download" | "denoise_cancel" | "denoise_choose" |
// "denoise_remove", model} (harness.voice.choices, harness.voice.denoise), {op: "transcribe"} (Test your setup) and
// {op: "filter", filter: "sounds" | "made_up", on} (harness.voice.speech_filter). While a
// download runs, or voice is getting ready, the status
// is read again every second (the page's usual polling). Everything runs on this computer:
// Test your setup's recording goes only to Haskap here and is not kept. Served after index.html's own
// script, so it uses the page's helpers (el, api, post, sentence, announce) and settings_kit.js.
const VOICE_SETTINGS_CSS = `
.vs-block{display:block}
.vs-models{list-style:none;margin:8px 0 0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.vs-model{display:flex;align-items:center;gap:8px 12px;padding:10px 12px;border-top:1px solid var(--line-soft);flex-wrap:wrap;min-width:0}
.vs-model:first-child{border-top:0}
.vs-model[data-in-use=true]{background:var(--accent-soft)}
/* The pick: drawn here so its corners follow the theme (a Sharp theme's is square). */
.vs-model input[type=radio]{-webkit-appearance:none;appearance:none;width:16px;height:16px;min-height:16px;margin:0;padding:0;flex:none;
  border:1.5px solid var(--line);border-radius:min(50%,var(--r-cap));background:var(--raised);cursor:pointer}
.vs-model input[type=radio]:checked{border-color:var(--accent);background:var(--accent);box-shadow:inset 0 0 0 3px var(--raised)}
.vs-model input[type=radio]:disabled{opacity:.4;cursor:default}
.vs-model input[type=radio]:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.vs-model label{flex:1 1 220px;min-width:0;cursor:pointer;display:grid;gap:1px}
.vs-model input:disabled+label{cursor:default}
.vs-name{font-weight:500}
.vs-meta{font-size:12.5px;color:var(--dim)}
.vs-sum{font-size:12.5px;color:var(--dim)}
.vs-act{display:flex;align-items:center;gap:10px;flex:none;margin-inline-start:auto}
.vs-act button:not(.set-link){min-height:30px;padding:0 10px;font-size:13px}
.vs-prog{flex-basis:100%;height:6px;width:100%;accent-color:var(--accent)}
.vs-err{flex-basis:100%;color:var(--st-failed);font-size:12.5px;margin:0}
.vs-note{font-size:12.5px;color:var(--dim);margin:8px 0 0}
.vs-ready{display:flex;align-items:center;gap:8px;font-size:13px;margin:8px 0 0}
.vs-model-line{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;font-size:12.5px;color:var(--dim);margin:4px 0 0}
/* The noise-removal models under their switch: one block with the switch's row above it. */
.set-row.vs-sub{border-top:0;padding-top:0}
.vs-sub-t{font-size:13px}
/* Test your setup: its setup in chips, then one step at a time in the stage. */
.vs-test-chips{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 0}
.vs-chip{font-size:12px;padding:2px 9px;border:1px solid var(--line-soft);border-radius:min(999px,var(--r-cap));color:var(--dim)}
.vs-chip b{font-weight:500;color:var(--ink)}
.vs-test-stage{display:flex;flex-wrap:wrap;align-items:center;gap:10px 12px;margin:12px 0 0;padding:14px;min-height:64px;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));background:var(--panel)}
.vs-test-stage button:not(.set-link){min-height:32px;padding:0 14px}
.vs-test-hint{flex-basis:100%;margin:0;font-size:12.5px;color:var(--dim)}
.vs-rec-dot{width:10px;height:10px;flex:none;border-radius:min(50%,var(--r-cap));background:var(--st-failed);animation:vs-blink 1.4s ease-in-out infinite}
@keyframes vs-blink{50%{opacity:.35}}
.vs-test-time{font-variant-numeric:tabular-nums;font-weight:500}
.vs-wave{display:flex;align-items:center;gap:3px;height:28px;flex:1 1 140px;min-width:90px;overflow:hidden}
.vs-wave i{display:block;flex:none;width:3px;height:12%;border-radius:2px;background:var(--ink);opacity:.75;transition:height .1s linear}
.vs-test-working{margin:0}
.vs-result{flex-basis:100%;background:var(--raised);border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:12px 14px;min-width:0}
.vs-result-head{display:flex;align-items:center;gap:8px;margin:0 0 4px;font-size:12px;font-weight:600;color:var(--dim)}
.vs-said{margin:0;font-size:15px;overflow-wrap:anywhere}
.vs-said.vs-none{color:var(--dim);font-style:italic;font-size:14px}
.vs-result .vs-wrote{margin:6px 0 0;font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
@media (prefers-reduced-motion:reduce){.vs-rec-dot{animation:none}.vs-wave i{transition:none}}
/* A filter's examples: what the model writes, and what gets typed. */
.vs-examples-fold{flex-basis:100%;min-width:0;font-size:13px}
.vs-examples-fold>summary{cursor:pointer;color:var(--dim);font-size:12.5px;width:max-content;padding:2px 0}
.vs-examples-fold>summary:hover{color:var(--ink)}
.vs-examples{width:100%;table-layout:fixed;border-collapse:collapse;font-size:13px;margin:6px 0 0}
.vs-examples th{text-align:start;font-weight:600;color:var(--dim);font-size:12px;padding:6px 8px;border-bottom:1px solid var(--line-soft)}
.vs-examples th:first-child{width:52%}
.vs-examples td{padding:7px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top;overflow-wrap:anywhere}
.vs-examples td.vs-wrote{font-family:var(--mono);font-size:12.5px;color:var(--dim)}
.vs-examples td.vs-none{color:var(--dim);font-style:italic}
`;
// Adds VOICE_SETTINGS_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'voice-settings-css'; s.textContent = VOICE_SETTINGS_CSS; document.head.append(s); })();

// Returns: a size in bytes as a person reads it (KB under 1 MB, MB under 1 GB, else GB).
const voiceSize = n => { n = Number(n || 0); return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? Math.round(n / 1e6) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB'; };
// The words Settings says about where speech goes (the server's own, when it says them).
const VOICE_PRIVACY = 'Everything runs on this computer. Nothing you say is sent anywhere to be written down.';

// Returns: the state tag of a model or the noise filter ({state, percent, cancelling}).
function voiceStateTag(x){
  if (x.state === 'downloaded') return setTag('✓ Downloaded', 'ok');
  if (x.state === 'downloading') return setTag(x.cancelling ? 'Cancelling…' : (x.percent >= 100 ? 'Checking it works…' : 'Downloading · ' + (x.percent || 0) + '%'), 'warn');
  return setTag('Not downloaded');
}

// Draws Settings → Voice and look → Voice into card (see the file's header).
// Returns: a Promise that resolves when drawn (a load failure is drawn as a problem line).
// Side effects: Download, Cancel, picking, Delete, the switches and Test your setup post to the voice route;
//   the status is read every second while a download runs or voice is getting ready; the
//   microphone buttons are told (HaskapVoice.status(true)).
async function drawVoiceSettings(card){
  const priv = el('p', 'set-sub', VOICE_PRIVACY); priv.id = 'voice-privacy'; card.append(priv);
  const wrap = el('div', 'vs-settings'); wrap.id = 'voice-settings'; wrap.dataset.part = 'voice-settings';
  card.append(wrap);
  let d; try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; d = {error: String(e)}; }
  if (d.error) { wrap.append(setRow(null, null, el('p', 'problem', 'Could not load the voice settings: ' + d.error))); return; }
  const said = setStatus('voice-settings-said');
  let polling = 0, trying = false, tried = null, rec = null, recSecs = 0, recLevels = [], testNote = '';
  const tellMic = () => { if (window.HaskapVoice && HaskapVoice.status) HaskapVoice.status(true); };
  const filterRowsOf = () => (d.denoise && d.denoise.choices) || [];
  const busy = () => (d.choices || []).some(c => c.state === 'downloading')
    || filterRowsOf().some(c => c.state === 'downloading') || (d.ready && d.ready.state === 'preparing');
  // Takes a new status and draws it, then says each download that ended since the last one
  // (downloaded, failed or cancelled), whichever brought the news: a poll, or the answer to a
  // click (a cancel can end before its answer is written, and then no poll follows).
  const adopt = next => {
    const before = (d.choices || []).filter(c => c.state === 'downloading').map(c => c.id);
    const filtersBefore = filterRowsOf().filter(c => c.state === 'downloading').map(c => c.id);
    d = next; tellMic(); paint();
    const tell = (now, pickWords) => {
      if (now && now.state === 'downloaded') { said.textContent = now.name + ' is downloaded. ' + pickWords; announce(said.textContent); }
      else if (now && now.state === 'failed') said.textContent = now.name + ' was not downloaded: ' + sentence(now.error || 'try again.');
      else if (now && now.state === 'not_downloaded') said.textContent = now.name + ': download cancelled. Nothing of it was kept.';
    };
    for (const id of before) tell((d.choices || []).find(c => c.id === id), 'Pick it to use it.');
    for (const id of filtersBefore) {
      const now = filterRowsOf().find(c => c.id === id);
      tell(now, now && now.picked ? (d.denoise.on ? 'It cleans each clip now.' : 'Turn the noise filter on to use it.') : 'Pick it to clean with it.');
    }
  };
  const refresh = async () => {
    let next;
    try { next = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; return; }
    adopt(next);
  };
  // Reads the status every second while something is under way.
  const poll = () => {
    if (polling || !busy()) return;
    polling = setTimeout(async () => {
      polling = 0; if (!wrap.isConnected) return;
      await refresh();
      poll();
    }, 1000);
  };
  // Sends one op: says `doing` meanwhile, then what `done(answer)` gives (and announces it),
  // then any download that ended meanwhile over it.
  // Returns: the answer, or null when the op was refused (said in words).
  const act = async (body, doing, done) => {
    said.textContent = doing;
    const r = await post('/api/voice/transcribe', body).catch(e => ({error: String(e)}));
    if (r.error) { said.textContent = 'Not changed: ' + sentence(r.error); paint(); return null; }
    const words = done ? done(r) : '';
    if (words) { said.textContent = words; announce(words); }
    adopt(r); poll();
    return r;
  };
  const model = (c, op) => {
    const words = {download: 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ')…', cancel: 'Cancelling the download of ' + c.name + '…',
      choose: 'Switching to ' + c.name + '…', remove: 'Deleting ' + c.name + '…'}[op];
    return act({op, model: c.id}, words, () => op === 'choose' ? 'Voice input now uses ' + c.name + '.'
      : op === 'remove' ? 'Deleted ' + c.name + '. Download it again whenever you like.'
      : op === 'download' ? 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ') in the background. You can leave this page.'
      : 'Cancelling the download of ' + c.name + '…');
  };

  // One model's line in a list (the speech models, or the noise-removal models): its radio (only
  // once downloaded), name, size, words, state and action. o: {group (the radios' name), prefix
  // (of the ids), part, picked (whether it is the one picked), inUse (the words after its name),
  // busy (a download of the list is under way), act(c, op), deletable}.
  const pickLine = (c, o) => {
    const li = el('li', 'vs-model'); li.dataset.model = c.id; li.dataset.state = c.state; li.dataset.inUse = String(!!o.picked);
    li.dataset.part = o.part;
    const radio = el('input'); radio.type = 'radio'; radio.name = o.group; radio.id = o.prefix + 'pick-' + c.id; radio.value = c.id;
    radio.checked = !!o.picked; radio.disabled = c.state !== 'downloaded';
    radio.onchange = () => { if (radio.checked && !o.picked) o.act(c, 'choose'); };
    const label = el('label'); label.htmlFor = radio.id;
    const meta = [o.picked ? o.inUse : '', voiceSize(c.size)].filter(Boolean).join(' · ');
    const top = el('span'); top.append(el('span', 'vs-name', c.name), el('span', 'vs-meta', ' · ' + meta));
    label.append(top);
    if (c.summary) label.append(el('span', 'vs-sum', c.summary));
    if (c.state !== 'downloaded') label.title = 'Download it first, then pick it.';
    const actBox = el('span', 'vs-act'); actBox.append(voiceStateTag(c));
    if (c.state === 'downloading') {
      const b = el('button', null, 'Cancel'); b.type = 'button'; b.id = o.prefix + 'cancel-' + c.id; b.disabled = !!c.cancelling;
      b.setAttribute('aria-label', 'Cancel the download of ' + c.name); b.onclick = () => o.act(c, 'cancel'); actBox.append(b);
    } else if (c.state !== 'downloaded') {
      const b = el('button', null, 'Download'); b.type = 'button'; b.id = o.prefix + 'download-' + c.id;
      b.setAttribute('aria-label', 'Download ' + c.name + ' (' + voiceSize(c.size) + ')');
      b.disabled = !!o.busy;
      if (b.disabled) b.title = 'One download at a time.';
      b.onclick = () => o.act(c, 'download'); actBox.append(b);
    } else if (!o.picked && o.deletable) {
      const b = setLink('Delete'); b.id = o.prefix + 'delete-' + c.id; b.setAttribute('aria-label', 'Delete ' + c.name);
      b.title = 'Delete its file' + (o.prefix === 'vs-' ? 's' : '') + ' (' + voiceSize(c.size) + '). You can download it again.';
      b.onclick = () => o.act(c, 'remove'); actBox.append(b);
    }
    li.append(radio, label, actBox);
    if (c.state === 'downloading') {
      const bar = el('progress', 'vs-prog'); bar.max = 100; bar.value = c.percent || 0;
      bar.setAttribute('aria-label', 'Downloading ' + c.name); li.append(bar);
    }
    if (c.state === 'failed' && c.error) li.append(el('p', 'vs-err', 'Not downloaded: ' + sentence(c.error)));
    return li;
  };
  const modelLine = c => pickLine(c, {group: 'voice-model', prefix: 'vs-', part: 'voice-model', picked: !!c.in_use, inUse: 'in use',
    busy: (d.choices || []).some(x => x.state === 'downloading'), act: model, deletable: !c.default});

  // The microphone's state, as its buttons say it.
  const readyLine = () => {
    const r = d.ready || {state: 'unknown'};
    const p = el('p', 'vs-ready'); p.id = 'voice-ready'; p.dataset.state = r.state;
    p.append(setDot(r.state === 'ready' ? 'on' : r.state === 'preparing' ? 'warn' : ''));
    p.append(el('span', null, r.state === 'ready' ? 'The microphone is ready' + (r.model ? ' (' + r.model + ').' : '.')
      : r.state === 'preparing' ? (r.detail || 'Getting voice ready…') : (r.detail || 'No speech model is downloaded yet.')));
    return p;
  };

  // A noise-removal model's op: download, cancel, choose (pick) or remove (Delete).
  const filterModel = (c, op) => {
    const words = {download: 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ')…', cancel: 'Cancelling the download of ' + c.name + '…',
      choose: 'Switching the noise filter to ' + c.name + '…', remove: 'Deleting ' + c.name + '…'}[op];
    return act({op: {download: 'denoise_download', cancel: 'denoise_cancel', choose: 'denoise_choose', remove: 'denoise_remove'}[op], model: c.id}, words,
      () => op === 'choose' ? 'The noise filter now uses ' + c.name + '.'
        : op === 'remove' ? 'Deleted ' + c.name + '. Download it again whenever you like.'
        : op === 'download' ? 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ') in the background. ' + (c.picked ? 'It is used once it is downloaded.' : 'Pick it once it is downloaded.')
        : 'Cancelling the download of ' + c.name + '…');
  };

  // "Clean up background noise first": the switch (On or Off in words) and the list of
  // noise-removal models to pick from.
  const denoiseRows = () => {
    const f = d.denoise || {};
    if (!f.pinned) return [];
    const rows = f.choices || [];
    const picked = rows.find(c => c.picked) || {};
    const desc = el('span');
    desc.append('A noise-removal model cleans each clip before the speech model writes it down. Bigger ones are more thorough and take a little longer. It only cleans what you say, never Haskap’s own voice.');
    if (f.on && picked.state !== 'downloaded') {
      const w = el('span', 'vs-model-line', 'It starts cleaning once ' + (picked.name || 'the model picked') + ' is downloaded.'); w.id = 'voice-denoise-waiting'; desc.append(w);
    }
    const sw = setSwitch(!!f.on, 'Clean up background noise first', async on => {
      const r = await act({op: 'denoise', on}, on ? 'Turning the noise filter on…' : 'Turning the noise filter off…', r => {
        const now = ((r.denoise || {}).choices || []).find(c => c.picked) || {};
        return on ? (now.state === 'downloaded' ? 'The noise filter is on: each clip is cleaned with ' + now.name + ' before it is written down.' : 'The noise filter is on and ' + (now.name || 'its model') + ' is downloading; it starts once it is downloaded.') : 'The noise filter is off.';
      });
      return !!r;
    }, 'voice-denoise');
    const row = setRow('Clean up background noise first', desc, sw); row.dataset.part = 'voice-denoise-row'; row.id = 'voice-denoise-row';
    // The noise-removal models, picked like the speech models.
    const box = el('div', 'set-row vs-block vs-sub'); box.dataset.part = 'voice-denoise-models-row'; box.id = 'voice-denoise-models-row';
    const head = el('p', 'set-t vs-sub-t', 'Noise-removal model'); head.id = 'voice-denoise-models-h';
    const list = el('ul', 'vs-models'); list.id = 'voice-denoise-models'; list.setAttribute('role', 'radiogroup'); list.setAttribute('aria-labelledby', head.id);
    const busyNow = rows.some(c => c.state === 'downloading');
    for (const c of rows) list.append(pickLine(c, {group: 'voice-denoise-model', prefix: 'vd-', part: 'voice-denoise-model', picked: !!c.picked,
      inUse: f.on ? 'in use' : 'picked', busy: busyNow, act: filterModel, deletable: true}));
    const note = el('p', 'vs-note', 'Each is pinned and checked before it’s used, like the speech models. Test your setup, at the bottom, shows what gets typed with it.');
    box.append(head, list, note);
    return [row, box];
  };

  // "Test your setup": one panel at the bottom. Its setup in chips (speech model, noise cleaning,
  // the two filters), then a stage that is one step at a time: Record; recording (the time so far,
  // a live waveform of the input level, Stop, Discard); converting (Haskap's working arcs); the
  // result, what gets typed, sent as the microphone sends a clip (POST /api/voice/transcribe), so
  // through every setting above; a line says what the model wrote when a filter changed it.
  // A recording stops by itself at max_seconds, the longest any clip may be, and says so.
  const FILTER_NAMES = {sounds: 'Leave out sounds that aren’t words', made_up: 'Leave out lines the model makes up in silence'};
  const clock = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  const BARS = 28;
  const testRow = () => {
    const f = d.denoise || {}, flt = d.filters || {};
    const picked = (f.choices || []).find(c => c.picked) || {};
    const have = picked.state === 'downloaded';
    const max = Number(d.max_seconds || 120);
    const inUse = (d.choices || []).find(c => c.in_use) || {};
    const ready = (d.ready || {}).state === 'ready';
    const panel = el('div', 'set-row vs-block'); panel.id = 'voice-try-row'; panel.dataset.part = 'voice-try-row';
    const head = el('p', 'set-t', 'Test your setup');
    const desc = el('p', 'set-d', 'Record yourself and see exactly what would be typed, with the settings above. Nothing is kept.');
    const chips = el('div', 'vs-test-chips'); chips.id = 'voice-test-setup';
    const chip = (k, v) => { const c = el('span', 'vs-chip'); c.append(k + ': ', el('b', null, v)); return c; };
    chips.append(chip('Speech model', inUse.name || (d.ready || {}).model || 'none yet'),
      chip('Noise cleaning', f.on && have ? 'On, ' + picked.name : f.on ? 'On, waiting for ' + (picked.name || 'its model') : 'Off'),
      chip('Leave out sounds', flt.sounds ? 'On' : 'Off'), chip('Made-up lines', flt.made_up ? 'Left out' : 'Kept'));
    const stage = el('div', 'vs-test-stage'); stage.id = 'voice-try-stage';
    const status = el('p', 'vs-test-hint'); status.id = 'voice-try-status';
    const btn = el('button', 'primary'); btn.type = 'button'; btn.id = 'voice-try';
    // The waveform: the input level of the last BARS readings, newest on the right.
    const drawWave = () => {
      const w = document.getElementById('voice-try-wave'); if (!w) return;
      [...w.children].forEach((b, i) => { b.style.height = Math.max(12, Math.round((recLevels[i] || 0) * 100)) + '%'; });
    };
    const startRec = async () => {
      if (!window.HaskapVoice || !HaskapVoice.record) return;
      tried = null; recSecs = 0; testNote = ''; recLevels = new Array(BARS).fill(0);
      const h = await HaskapVoice.record(max, s => {
        if (!wrap.isConnected && rec) { rec.cancel(); return; }
        recSecs = s;
        const t = document.getElementById('voice-try-time'); if (t) t.textContent = clock(s);
        if (rec && rec.level) { recLevels.push(rec.level()); recLevels = recLevels.slice(-BARS); drawWave(); }
      });
      if (h.error) { testNote = h.error; paint(); return; }
      rec = h; announce('Recording. Press Stop when you are done.'); paint();
      const got = await h.done; const atLimit = recSecs >= max; rec = null;
      if (got.cancelled) { testNote = 'Recording discarded.'; paint(); return; }
      if (got.error) { testNote = got.error; paint(); return; }
      trying = true; paint();
      const r = await post('/api/voice/transcribe', {op: 'transcribe', source: 'local', audio: got.audio, language: ''}).catch(e => ({error: String(e)}));
      trying = false;
      if (r.error) { testNote = 'Not tested: ' + sentence(r.error); paint(); return; }
      tried = r; testNote = atLimit ? 'It stopped by itself at ' + clock(max) + ', the longest a recording can be.' : '';
      announce(r.text ? 'What gets typed: ' + r.text : 'No words were heard.'); paint();
    };
    if (rec) {
      // Recording: the time so far, the live waveform, Stop and Discard.
      stage.dataset.step = 'recording';
      const dot = el('span', 'vs-rec-dot'); dot.setAttribute('aria-hidden', 'true');
      const time = el('span', 'vs-test-time', clock(recSecs)); time.id = 'voice-try-time';
      const wave = el('span', 'vs-wave'); wave.id = 'voice-try-wave'; wave.setAttribute('aria-hidden', 'true');
      for (let i = 0; i < BARS; i++) wave.append(el('i'));
      btn.textContent = 'Stop'; btn.title = 'Stops recording and turns it into text.'; btn.onclick = () => { if (rec) rec.stop(); };
      const discard = setLink('Discard'); discard.id = 'voice-try-discard'; discard.title = 'Throws the recording away without turning it into text.';
      discard.onclick = () => { if (rec) rec.cancel(); };
      stage.append(dot, time, wave, btn, discard);
      requestAnimationFrame(drawWave);
    } else if (trying) {
      // Converting: Haskap's working arcs, "Converting to text" stepping its dots.
      stage.dataset.step = 'working';
      const line = uiWorkingLine('p', 'Converting to text…', 'vs-test-working'); line.id = 'voice-try-working';
      line.setAttribute('role', 'status');
      stage.append(line);
    } else {
      stage.dataset.step = tried ? 'done' : 'idle';
      if (tried) {
        const res = el('div', 'vs-result'); res.id = 'voice-try-result';
        const h = el('p', 'vs-result-head', 'What gets typed');
        const secs = [tried.audio_seconds ? Math.round(tried.audio_seconds) + ' s' : '', tried.seconds ? 'heard in ' + Number(tried.seconds).toFixed(1) + ' s' : ''].filter(Boolean).join(' · ');
        if (secs) h.append(' ', setTag(secs, 'ok'));
        res.append(h);
        const text = tried.text || '';
        const said = el('p', text ? 'vs-said' : 'vs-said vs-none', text || 'No words were heard.'); said.id = 'voice-try-text'; res.append(said);
        const left = tried.left_out || [];
        if (left.length) {
          const w = el('p', 'vs-wrote'); w.dataset.part = 'voice-try-wrote';
          w.textContent = 'The model wrote “' + (tried.wrote || '') + '”. Changed by: ' + left.map(k => FILTER_NAMES[k] || k).join(', ') + '.';
          res.append(w);
        } else if (!text) {
          const w = el('p', 'vs-wrote', tried.silent ? 'The recording was silent.' : 'The model wrote nothing.'); w.dataset.part = 'voice-try-wrote'; res.append(w);
        }
        if (tried.notice) res.append(el('p', 'vs-wrote', tried.notice));
        stage.append(res);
      }
      btn.textContent = tried ? 'Record again' : 'Record'; btn.disabled = !ready;
      if (tried) btn.className = '';
      btn.title = !ready ? 'Voice is not ready yet.' : 'Records until you press Stop.';
      btn.onclick = startRec;
      status.textContent = testNote || (!ready ? (d.ready || {}).detail || 'Voice is not ready yet.'
        : tried ? '' : 'Say a sentence or two, then press Stop.');
      stage.append(btn);
      if (status.textContent) stage.append(status);
    }
    panel.append(head, desc, chips, stage);
    return [panel];
  };

  // A table of what the model writes and what gets typed (examples the server put through the
  // real filter, so it always says what it does), folded under "Examples" (closed at first).
  const examples = (rows, writes, id) => {
    const fold = el('details', 'vs-examples-fold'); fold.id = id + '-fold'; fold.dataset.part = 'voice-filter-examples';
    fold.append(el('summary', null, 'Examples'));
    const t = el('table', 'vs-examples'); t.id = id; fold.append(t);
    const hd = el('tr'); hd.append(el('th', null, writes), el('th', null, 'What gets typed'));
    const thead = el('thead'); thead.append(hd);
    const tb = el('tbody');
    for (const x of rows || []) {
      const tr = el('tr'); tr.append(el('td', 'vs-wrote', x.raw), el('td', x.typed ? null : 'vs-none', x.typed || 'nothing')); tb.append(tr);
    }
    t.append(thead, tb); return fold;
  };

  // The two voice filters' rows: each a switch (On or Off in words), a line and its examples.
  const filterRows = () => {
    const f = d.filters || {};
    const one = (which, title, line, writes, on, offWords) => {
      const sw = setSwitch(!!f[which], title, async next => {
        const r = await act({op: 'filter', filter: which, on: next}, (next ? 'Turning on: ' : 'Turning off: ') + title + '…', () => next ? on : offWords);
        return !!r;
      }, 'voice-filter-' + which);
      const row = setRow(title, line, sw); row.id = 'voice-filter-' + which + '-row'; row.dataset.part = 'voice-filter-row';
      row.append(examples(((f.examples || {})[which]), writes, 'voice-filter-' + which + '-examples'));
      return row;
    };
    return [
      one('sounds', 'Leave out sounds that aren’t words',
        'When Whisper hears noise, music or silence it writes a tag instead of words. With this on, those tags never reach your message. Turn it off to see exactly what the model wrote.',
        'What the model writes', 'Tags such as [Music] are left out of what you say.', 'What the model writes is typed exactly as it wrote it.'),
      one('made_up', 'Leave out lines the model makes up in silence',
        'On a near-silent clip, Whisper sometimes invents a stock line it learned from subtitles. A line is left out only when it is the whole clip and the clip was quiet, so if you really say “Thank you” it’s still typed. When a line is left out, the microphone says so and offers Type it anyway.',
        'What the model writes on a quiet clip', 'Lines the model makes up in silence are left out.', 'Lines the model makes up in silence are typed too.'),
    ];
  };

  const paint = () => {
    wrap.replaceChildren();
    const box = el('div', 'set-row vs-block'); box.dataset.part = 'voice-model-row'; box.id = 'voice-models-row';
    const head = el('p', 'set-t', 'Speech recognition model (Whisper)'); head.id = 'voice-models-h';
    const list = el('ul', 'vs-models'); list.id = 'voice-models'; list.setAttribute('role', 'radiogroup'); list.setAttribute('aria-labelledby', head.id);
    for (const c of d.choices || []) list.append(modelLine(c));
    const note = el('p', 'vs-note', 'A model must be downloaded before you can pick it. Each is pinned and checked before it’s used. The microphone button says “Getting voice ready…” until the chosen one is ready.');
    box.append(head, list, note, readyLine());
    if (d.notice) { const n = el('p', 'notice', d.notice); n.id = 'voice-settings-notice'; box.append(n); }
    wrap.append(box, ...turnRows(), ...denoiseRows(), ...filterRows(), ...testRow(), setRow(null, null, said));
  };
  // Returns: the row saying how a call tells you've finished (Smart Turn) and the languages it
  //   knows, with whether yours (Settings, System, Language) is one of them.
  const turnRows = () => {
    const t = d.turn; if (!t || !(t.languages || []).length) return [];
    const box = el('div', 'set-row vs-block'); box.dataset.part = 'voice-turn-row'; box.id = 'voice-turn-row';
    const head = el('p', 'set-t', 'Knowing when you’ve finished (Smart Turn)');
    const how = el('p', 'set-d', 'On a call, Smart Turn listens to how you said your last words to tell a pause from the end of what you’re saying, so Haskap doesn’t cut in mid-thought. A pause of '
      + t.max_wait + ' seconds always ends your turn.');
    const langs = el('p', 'vs-note', 'It was trained on ' + t.languages.length + ' languages: ' + t.languages.join(', ') + '. ');
    langs.dataset.part = 'voice-turn-languages';
    langs.append(t.covered ? 'Your language, ' + t.yours + ', is one of them.'
      : 'Your language, ' + t.yours + ', isn’t one of them: it still listens, but may take a pause for the end sooner or later than it should.');
    box.append(head, how, langs);
    return [box];
  };
  paint();
  poll();
}

// Returns: a line saying the state of Haskap's own voice on calls (Kokoro, on this computer:
//   downloaded, downloading or not yet), filled once /api/voice/voices answers. Used under the
//   voice select of index.html's "Haskap's voice" row, which is page/voice_call.js's own.
function voiceSpeechLine(){
  const p = el('p', 'set-d'); p.id = 'haskap-voice-state'; p.dataset.part = 'haskap-voice-state';
  p.append('Kokoro, on this computer');
  api('/api/voice/voices').then(v => {
    const s = (v && v.speech) || {};
    const pct = s.total ? Math.min(100, Math.round(100 * (s.done || 0) / s.total)) : 0;
    p.replaceChildren('Kokoro, on this computer · ', s.state === 'ready' ? setTag('✓ Downloaded', 'ok')
      : s.state === 'installing' ? setTag('Downloading · ' + pct + '%', 'warn')
      : setTag('Not downloaded'));
    if (s.state !== 'ready' && s.state !== 'installing') p.append(' · ' + (s.detail || 'It downloads the first time you start a call or press Listen.'));
  }).catch(e => { if (e && e.message === 'locked') throw e; });
  return p;
}
