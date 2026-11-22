// harness/ui/page/voice_settings.js
// Purpose: Settings → Voice and look → Voice: every speech model Haskap pins (Whisper's sizes,
//   smallest first, then Parakeet) with its state (✓ Downloaded, Downloading · 45% with Cancel,
//   Not downloaded with Download), the one in use marked and picked only once downloaded, Delete
//   for a downloaded one not in use; whether the microphone is ready; "Clean up background noise
//   first" (a switch that says On or Off, and the noise-removal models picked the same way as the
//   speech models); the two voice filters ("Leave out sounds that aren't words", "Leave out lines
//   the model makes up in silence": a switch each, with examples of what the model writes and
//   what gets typed); Test your setup at the bottom (Record, then Stop, at most max_seconds: the
//   clip heard the way the microphone hears it, without and with the noise filter side by side
//   once one is downloaded, each saying what the model wrote when a filter changed it); and the
//   state of Haskap's own voice (Kokoro).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawLookSettings
//   (drawVoiceSettings, voiceSpeechLine).
//
// Reads GET /api/voice/status (harness.voice.route.status: the pinned models with their states,
// the one in use, whether the microphone is ready, the noise filter) and writes through POST
// /api/voice/transcribe with {op: "download" | "cancel" | "choose" | "remove", model},
// {op: "denoise", on}, {op: "denoise_download" | "denoise_cancel" | "denoise_choose" |
// "denoise_remove", model}, "try_denoise" (harness.voice.choices, harness.voice.denoise) and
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
.vs-act{display:flex;align-items:center;gap:10px;flex:none;margin-left:auto}
.vs-act button:not(.set-link){min-height:30px;padding:0 10px;font-size:13px}
.vs-prog{flex-basis:100%;height:6px;width:100%;accent-color:var(--accent)}
.vs-err{flex-basis:100%;color:var(--st-failed);font-size:12.5px;margin:0}
.vs-note{font-size:12.5px;color:var(--dim);margin:8px 0 0}
.vs-ready{display:flex;align-items:center;gap:8px;font-size:13px;margin:8px 0 0}
.vs-model-line{display:flex;align-items:center;gap:6px 10px;flex-wrap:wrap;font-size:12.5px;color:var(--dim);margin:4px 0 0}
.vs-try-out{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:10px;flex-basis:100%;margin:0}
.vs-try-out[hidden]{display:none}
.vs-heard{border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:10px 12px;background:var(--panel);min-width:0}
.vs-heard h4{margin:0 0 4px;font-size:12.5px;font-weight:600;color:var(--dim)}
.vs-heard p{margin:0;font-size:13.5px;overflow-wrap:anywhere}
.vs-heard p.vs-none{color:var(--dim);font-style:italic}
.vs-heard p.vs-wrote{margin-top:6px;font-size:12.5px;color:var(--dim)}
/* The noise-removal models under their switch: one block with the switch's row above it. */
.set-row.vs-sub{border-top:0;padding-top:0}
.vs-sub-t{font-size:13px}
/* Test your setup: its setup in chips, then one step at a time in the stage. */
.vs-test-chips{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 0}
.vs-chip{font-size:12px;padding:2px 9px;border:1px solid var(--line-soft);border-radius:min(999px,var(--r-cap));color:var(--dim)}
.vs-chip b{font-weight:500;color:var(--ink)}
.vs-test-stage{display:flex;flex-wrap:wrap;align-items:center;gap:10px 12px;margin:12px 0 0;padding:12px 14px;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));background:var(--panel)}
.vs-test-stage button{min-height:32px;padding:0 14px}
.vs-test-hint{flex-basis:100%;margin:0;font-size:12.5px;color:var(--dim)}
.vs-rec-dot{width:10px;height:10px;flex:none;border-radius:min(50%,var(--r-cap));background:var(--st-failed)}
.vs-test-label{font-weight:500}
.vs-test-time{font-variant-numeric:tabular-nums;color:var(--dim);font-size:13px}
.vs-meter{flex:1 1 120px;min-width:80px;height:6px;border-radius:min(3px,var(--r-cap));background:var(--line-soft);overflow:hidden}
.vs-meter>span{display:block;height:100%;width:0;background:var(--accent)}
.vs-try-out{margin-top:10px}
.vs-heard[data-typed=true]{border-color:var(--accent)}
/* A filter's examples: what the model writes, and what gets typed. */
.vs-examples-fold{flex-basis:100%;min-width:0;font-size:13px}
.vs-examples-fold>summary{cursor:pointer;color:var(--dim);font-size:12.5px;width:max-content;padding:2px 0}
.vs-examples-fold>summary:hover{color:var(--ink)}
.vs-examples{width:100%;table-layout:fixed;border-collapse:collapse;font-size:13px;margin:6px 0 0}
.vs-examples th{text-align:left;font-weight:600;color:var(--dim);font-size:12px;padding:6px 8px;border-bottom:1px solid var(--line-soft)}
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
  let polling = 0, trying = false, tried = null, rec = null, recSecs = 0, testNote = '';
  const tellMic = () => { if (window.HaskapVoice && HaskapVoice.status) HaskapVoice.status(true); };
  const filterRowsOf = () => (d.denoise && d.denoise.choices) || [];
  const busy = () => (d.choices || []).some(c => c.state === 'downloading')
    || filterRowsOf().some(c => c.state === 'downloading') || (d.ready && d.ready.state === 'preparing');
  const refresh = async () => {
    try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; return; }
    tellMic(); paint();
  };
  // Reads the status every second while something is under way; says what finished.
  const poll = () => {
    if (polling || !busy()) return;
    polling = setTimeout(async () => {
      polling = 0; if (!wrap.isConnected) return;
      const before = (d.choices || []).filter(c => c.state === 'downloading').map(c => c.id);
      const filtersBefore = filterRowsOf().filter(c => c.state === 'downloading').map(c => c.id);
      await refresh();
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
      poll();
    }, 1000);
  };
  const act = async (body, doing) => {
    said.textContent = doing;
    const r = await post('/api/voice/transcribe', body).catch(e => ({error: String(e)}));
    if (r.error) { said.textContent = 'Not changed: ' + sentence(r.error); paint(); return null; }
    d = r; tellMic(); paint(); poll();
    return r;
  };
  const model = (c, op) => {
    const words = {download: 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ')…', cancel: 'Cancelling the download of ' + c.name + '…',
      choose: 'Switching to ' + c.name + '…', remove: 'Deleting ' + c.name + '…'}[op];
    return act({op, model: c.id}, words).then(r => {
      if (!r) return;
      said.textContent = op === 'choose' ? 'Voice input now uses ' + c.name + '.'
        : op === 'remove' ? 'Deleted ' + c.name + '. Download it again whenever you like.'
        : op === 'download' ? 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ') in the background. You can leave this page.'
        : 'Cancelling the download of ' + c.name + '…';
      announce(said.textContent);
    });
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
    return act({op: {download: 'denoise_download', cancel: 'denoise_cancel', choose: 'denoise_choose', remove: 'denoise_remove'}[op], model: c.id}, words).then(r => {
      if (!r) return;
      said.textContent = op === 'choose' ? 'The noise filter now uses ' + c.name + '.'
        : op === 'remove' ? 'Deleted ' + c.name + '. Download it again whenever you like.'
        : op === 'download' ? 'Downloading ' + c.name + ' (' + voiceSize(c.size) + ') in the background. ' + (c.picked ? 'It is used once it is downloaded.' : 'Pick it once it is downloaded.')
        : 'Cancelling the download of ' + c.name + '…';
      announce(said.textContent);
    });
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
      const r = await act({op: 'denoise', on}, on ? 'Turning the noise filter on…' : 'Turning the noise filter off…');
      if (!r) return false;
      const now = ((r.denoise || {}).choices || []).find(c => c.picked) || {};
      said.textContent = on ? (now.state === 'downloaded' ? 'The noise filter is on: each clip is cleaned with ' + now.name + ' before it is written down.' : 'The noise filter is on and ' + (now.name || 'its model') + ' is downloading; it starts once it is downloaded.') : 'The noise filter is off.';
      announce(said.textContent); return true;
    }, 'voice-denoise');
    const row = setRow('Clean up background noise first', desc, sw); row.dataset.part = 'voice-denoise-row'; row.id = 'voice-denoise-row';
    // The noise-removal models, picked like the speech models.
    const box = el('div', 'set-row vs-block vs-sub'); box.dataset.part = 'voice-denoise-models-row'; box.id = 'voice-denoise-models-row';
    const head = el('p', 'set-t vs-sub-t', 'Noise-removal model'); head.id = 'voice-denoise-models-h';
    const list = el('ul', 'vs-models'); list.id = 'voice-denoise-models'; list.setAttribute('role', 'radiogroup'); list.setAttribute('aria-labelledby', head.id);
    const busyNow = rows.some(c => c.state === 'downloading');
    for (const c of rows) list.append(pickLine(c, {group: 'voice-denoise-model', prefix: 'vd-', part: 'voice-denoise-model', picked: !!c.picked,
      inUse: f.on ? 'in use' : 'picked', busy: busyNow, act: filterModel, deletable: true}));
    const note = el('p', 'vs-note', 'Each is pinned and checked before it’s used, like the speech models. Test your setup, at the bottom, compares what Haskap hears with and without it.');
    box.append(head, list, note);
    return [row, box];
  };

  // "Test your setup": one panel at the bottom. Its setup in chips (speech model, noise cleaning,
  // the two filters), then a stage that is one step at a time: Record; recording (time, level,
  // Stop, Discard; at most max_seconds); turning it into text; the result (without the noise
  // filter and, once one is downloaded, with it, the one that gets typed marked; each card says
  // what the model wrote when a filter changed it, and which filter) with Record again.
  const FILTER_NAMES = {sounds: 'Leave out sounds that aren’t words', made_up: 'Leave out lines the model makes up in silence'};
  const clock = s => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  const testRow = () => {
    const f = d.denoise || {}, flt = d.filters || {};
    const picked = (f.choices || []).find(c => c.picked) || {};
    const have = picked.state === 'downloaded';
    const max = Number(d.max_seconds || 120);
    const inUse = (d.choices || []).find(c => c.in_use) || {};
    const ready = (d.ready || {}).state === 'ready';
    const panel = el('div', 'set-row vs-block'); panel.id = 'voice-try-row'; panel.dataset.part = 'voice-try-row';
    const head = el('p', 'set-t', 'Test your setup');
    const desc = el('p', 'set-d', 'Record yourself and hear it the way the microphone does, on this computer, with the settings above. Nothing is kept.');
    const chips = el('div', 'vs-test-chips'); chips.id = 'voice-test-setup';
    const chip = (k, v) => { const c = el('span', 'vs-chip'); c.append(k + ': ', el('b', null, v)); return c; };
    chips.append(chip('Speech model', inUse.name || (d.ready || {}).model || 'none yet'),
      chip('Noise cleaning', f.on && have ? 'On, ' + picked.name : f.on ? 'On, waiting for ' + (picked.name || 'its model') : 'Off'),
      chip('Leave out sounds', flt.sounds ? 'On' : 'Off'), chip('Leave out made-up lines', flt.made_up ? 'On' : 'Off'));
    const stage = el('div', 'vs-test-stage'); stage.id = 'voice-try-stage';
    const status = el('p', 'vs-test-hint'); status.id = 'voice-try-status';
    const btn = el('button', 'primary'); btn.type = 'button'; btn.id = 'voice-try';
    const startRec = async () => {
      if (!window.HaskapVoice || !HaskapVoice.record) return;
      tried = null; recSecs = 0; testNote = '';
      const h = await HaskapVoice.record(max, s => {
        if (!wrap.isConnected && rec) { rec.cancel(); return; }
        recSecs = s;
        const t = document.getElementById('voice-try-time'); if (t) t.textContent = clock(s) + ' / ' + clock(max);
        const m = document.getElementById('voice-try-level'); if (m && rec && rec.level) m.style.width = Math.round(rec.level() * 100) + '%';
      });
      if (h.error) { testNote = h.error; paint(); return; }
      rec = h; announce('Recording. Press Stop when you are done.'); paint();
      const got = await h.done; rec = null;
      if (got.cancelled) { testNote = 'Recording discarded.'; paint(); return; }
      if (got.error) { testNote = got.error; paint(); return; }
      trying = true; paint();
      const r = await post('/api/voice/transcribe', {op: 'try_denoise', audio: got.audio, language: (navigator.language || '').slice(0, 2).toLowerCase()}).catch(e => ({error: String(e)}));
      trying = false;
      if (r.error) { testNote = 'Not tested: ' + sentence(r.error); paint(); return; }
      tried = r; announce(r.cleaned ? 'Here is what Haskap heard, without and with ' + (r.name || 'noise cleaning') + '.' : 'Here is what Haskap heard.');
      paint();
    };
    if (rec) {
      // Recording: time, level, Stop and Discard.
      stage.dataset.step = 'recording';
      const dot = el('span', 'vs-rec-dot'); dot.setAttribute('aria-hidden', 'true');
      const time = el('span', 'vs-test-time', clock(recSecs) + ' / ' + clock(max)); time.id = 'voice-try-time';
      const meter = el('span', 'vs-meter'); meter.setAttribute('aria-hidden', 'true');
      const lvl = el('span'); lvl.id = 'voice-try-level'; meter.append(lvl);
      btn.textContent = 'Stop'; btn.title = 'Stops recording and turns it into text.'; btn.onclick = () => { if (rec) rec.stop(); };
      const discard = setLink('Discard'); discard.id = 'voice-try-discard'; discard.title = 'Throws the recording away without hearing it.';
      discard.onclick = () => { if (rec) rec.cancel(); };
      status.textContent = 'Recording. Say a sentence or two, then press Stop.';
      stage.append(dot, el('span', 'vs-test-label', 'Recording'), time, meter, btn, discard, status);
    } else if (trying) {
      stage.dataset.step = 'working';
      btn.textContent = 'Turning it into text…'; btn.disabled = true;
      status.textContent = have ? 'Hearing it twice on this computer, without and with ' + picked.name + '.' : 'Hearing it on this computer.';
      stage.append(btn, status);
    } else {
      stage.dataset.step = tried ? 'done' : 'idle';
      btn.textContent = tried ? 'Record again' : 'Record'; btn.disabled = !ready;
      btn.title = !ready ? 'Voice is not ready yet.' : 'Records until you press Stop (at most ' + clock(max) + ').';
      if (tried) btn.className = '';
      btn.onclick = startRec;
      status.textContent = testNote || (!ready ? (d.ready || {}).detail || 'Voice is not ready yet.'
        : tried ? (tried.raw && tried.raw.audio_seconds ? tried.raw.audio_seconds + ' s recorded.' : '')
        : 'Say a sentence or two. A little background noise shows what noise cleaning does.');
      stage.append(btn, status);
    }
    if (!have && !rec && !trying) {
      const tip = el('p', 'vs-test-hint', 'Download a noise-removal model above to compare with and without cleaning.'); tip.id = 'voice-try-tip';
      stage.append(tip);
    }
    const out = el('div', 'vs-try-out'); out.id = 'voice-try-result'; out.hidden = !tried;
    const cell = (title, r, id, typed) => {
      const c = el('div', 'vs-heard'); c.id = id; if (typed) c.dataset.typed = 'true';
      const h = el('h4', null, title); if (typed) h.append(' · ', setTag('What gets typed', 'ok')); c.append(h);
      const text = r && r.text ? r.text : '';
      c.append(el('p', text ? null : 'vs-none', text || 'No words were heard.'));
      const wrote = (r && r.wrote) || '';
      const left = (r && r.left_out) || [];
      if (left.length) {
        const w = el('p', 'vs-wrote'); w.dataset.part = 'voice-try-wrote';
        w.textContent = 'The model wrote “' + wrote + '”. Changed by: ' + left.map(k => FILTER_NAMES[k] || k).join(', ') + '.';
        c.append(w);
      } else if (!text) {
        const w = el('p', 'vs-wrote', r && r.silent ? 'The recording was silent.' : 'The model wrote nothing.'); w.dataset.part = 'voice-try-wrote'; c.append(w);
      }
      return c;
    };
    if (tried) {
      if (tried.cleaned) out.append(cell('Without noise cleaning', tried.raw, 'voice-try-raw', !tried.denoise_on),
        cell('With ' + (tried.name || 'noise cleaning'), tried.cleaned, 'voice-try-cleaned', !!tried.denoise_on));
      else out.append(cell('What Haskap heard', tried.raw, 'voice-try-raw', true));
    }
    panel.append(head, desc, chips, stage, out);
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
        const r = await act({op: 'filter', filter: which, on: next}, (next ? 'Turning on: ' : 'Turning off: ') + title + '…');
        if (!r) return false;
        said.textContent = next ? on : offWords; announce(said.textContent); return true;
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
    wrap.append(box, ...denoiseRows(), ...filterRows(), ...testRow(), setRow(null, null, said));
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
