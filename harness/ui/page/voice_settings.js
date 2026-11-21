// harness/ui/page/voice_settings.js
// Purpose: Settings → Voice and look → Voice: every speech model Haskap pins (Whisper's sizes,
//   smallest first, then Parakeet) with its state (✓ Downloaded, Downloading · 45% with Cancel,
//   Not downloaded with Download), the one in use marked and picked only once downloaded, Delete
//   for a downloaded one not in use; whether the microphone is ready; "Clean up background noise
//   first" (a switch, its model's state, and Try it: 5 seconds recorded here, heard with and
//   without the filter, side by side); and the state of Haskap's own voice (Kokoro).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawLookSettings
//   (drawVoiceSettings, voiceSpeechLine).
//
// Reads GET /api/voice/status (harness.voice.route.status: the pinned models with their states,
// the one in use, whether the microphone is ready, the noise filter) and writes through POST
// /api/voice/transcribe with {op: "download" | "cancel" | "choose" | "remove", model} and
// {op: "denoise", on} / "denoise_download" / "denoise_cancel" / "try_denoise" (harness.voice
// .choices, harness.voice.denoise). While a download runs, or voice is getting ready, the status
// is read again every second (the page's usual polling). Everything runs on this computer:
// Try it's recording goes only to Haskap here and is not kept. Served after index.html's own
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
// Side effects: Download, Cancel, picking, Delete, the switch and Try it post to the voice route;
//   the status is read every second while a download runs or voice is getting ready; the
//   microphone buttons are told (HaskapVoice.status(true)).
async function drawVoiceSettings(card){
  const priv = el('p', 'set-sub', VOICE_PRIVACY); priv.id = 'voice-privacy'; card.append(priv);
  const wrap = el('div', 'vs-settings'); wrap.id = 'voice-settings'; wrap.dataset.part = 'voice-settings';
  card.append(wrap);
  let d; try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; d = {error: String(e)}; }
  if (d.error) { wrap.append(setRow(null, null, el('p', 'problem', 'Could not load the voice settings: ' + d.error))); return; }
  const said = setStatus('voice-settings-said');
  let polling = 0, trying = false, tried = null;
  const tellMic = () => { if (window.HaskapVoice && HaskapVoice.status) HaskapVoice.status(true); };
  const busy = () => (d.choices || []).some(c => c.state === 'downloading')
    || (d.denoise && d.denoise.state === 'downloading') || (d.ready && d.ready.state === 'preparing');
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
      const filterBefore = d.denoise && d.denoise.state;
      await refresh();
      for (const id of before) {
        const now = (d.choices || []).find(c => c.id === id);
        if (now && now.state === 'downloaded') { said.textContent = now.name + ' is downloaded. Pick it to use it.'; announce(said.textContent); }
        else if (now && now.state === 'failed') said.textContent = now.name + ' was not downloaded: ' + sentence(now.error || 'try again.');
        else if (now && now.state === 'not_downloaded') said.textContent = now.name + ': download cancelled. Nothing of it was kept.';
      }
      if (filterBefore === 'downloading' && d.denoise && d.denoise.state !== 'downloading')
        said.textContent = d.denoise.state === 'downloaded' ? 'The noise filter is downloaded.' : d.denoise.state === 'failed' ? 'The noise filter was not downloaded: ' + sentence(d.denoise.error || 'try again.') : 'Noise filter download cancelled.';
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

  // One model's line: its radio (only once downloaded), name, size, words, state and action.
  const modelLine = c => {
    const li = el('li', 'vs-model'); li.dataset.model = c.id; li.dataset.state = c.state; li.dataset.inUse = String(!!c.in_use);
    li.dataset.part = 'voice-model';
    const radio = el('input'); radio.type = 'radio'; radio.name = 'voice-model'; radio.id = 'vs-pick-' + c.id; radio.value = c.id;
    radio.checked = !!c.in_use; radio.disabled = c.state !== 'downloaded';
    radio.onchange = () => { if (radio.checked && !c.in_use) model(c, 'choose'); };
    const label = el('label'); label.htmlFor = radio.id;
    const meta = [c.in_use ? 'in use' : '', voiceSize(c.size)].filter(Boolean).join(' · ');
    const top = el('span'); top.append(el('span', 'vs-name', c.name), el('span', 'vs-meta', ' · ' + meta));
    label.append(top);
    if (c.summary) label.append(el('span', 'vs-sum', c.summary));
    if (c.state !== 'downloaded') label.title = 'Download it first, then pick it.';
    const actBox = el('span', 'vs-act'); actBox.append(voiceStateTag(c));
    if (c.state === 'downloading') {
      const b = el('button', null, 'Cancel'); b.type = 'button'; b.id = 'vs-cancel-' + c.id; b.disabled = !!c.cancelling;
      b.setAttribute('aria-label', 'Cancel the download of ' + c.name); b.onclick = () => model(c, 'cancel'); actBox.append(b);
    } else if (c.state !== 'downloaded') {
      const b = el('button', null, 'Download'); b.type = 'button'; b.id = 'vs-download-' + c.id;
      b.setAttribute('aria-label', 'Download ' + c.name + ' (' + voiceSize(c.size) + ')');
      b.disabled = (d.choices || []).some(x => x.state === 'downloading');
      if (b.disabled) b.title = 'One download at a time.';
      b.onclick = () => model(c, 'download'); actBox.append(b);
    } else if (!c.in_use && !c.default) {
      const b = setLink('Delete'); b.id = 'vs-delete-' + c.id; b.setAttribute('aria-label', 'Delete ' + c.name);
      b.title = 'Delete its files (' + voiceSize(c.size) + '). You can download it again.';
      b.onclick = () => model(c, 'remove'); actBox.append(b);
    }
    li.append(radio, label, actBox);
    if (c.state === 'downloading') {
      const bar = el('progress', 'vs-prog'); bar.max = 100; bar.value = c.percent || 0;
      bar.setAttribute('aria-label', 'Downloading ' + c.name); li.append(bar);
    }
    if (c.state === 'failed' && c.error) li.append(el('p', 'vs-err', 'Not downloaded: ' + sentence(c.error)));
    return li;
  };

  // The microphone's state, as its buttons say it.
  const readyLine = () => {
    const r = d.ready || {state: 'unknown'};
    const p = el('p', 'vs-ready'); p.id = 'voice-ready'; p.dataset.state = r.state;
    p.append(setDot(r.state === 'ready' ? 'on' : r.state === 'preparing' ? 'warn' : ''));
    p.append(el('span', null, r.state === 'ready' ? 'The microphone is ready' + (r.model ? ' (' + r.model + ').' : '.')
      : r.state === 'preparing' ? (r.detail || 'Getting voice ready…') : (r.detail || 'No speech model is downloaded yet.')));
    return p;
  };

  // "Clean up background noise first": the switch, its model's state, and Try it.
  const denoiseRows = () => {
    const f = d.denoise || {};
    if (!f.pinned) return [];
    const desc = el('span');
    desc.append('A small noise-removal model cleans each clip before Whisper writes it down, and adds a moment per clip. It can help with steady background noise; use Try it to see whether it helps where you are. It only cleans what you say, never Haskap’s own voice.');
    const line = el('span', 'vs-model-line'); line.id = 'voice-denoise-model';
    line.append(el('span', null, 'Model: ' + (f.name || 'speech enhancement') + ', run by the speech engine Haskap already uses · ' + voiceSize(f.size)), voiceStateTag(f));
    if (f.state === 'downloading') {
      const b = setLink('Cancel'); b.id = 'voice-denoise-cancel'; b.disabled = !!f.cancelling;
      b.onclick = () => act({op: 'denoise_cancel'}, 'Cancelling the noise filter’s download…'); line.append(b);
    } else if (f.state !== 'downloaded') {
      const b = setLink('Download'); b.id = 'voice-denoise-download';
      b.onclick = () => act({op: 'denoise_download'}, 'Downloading the noise filter (' + voiceSize(f.size) + ')…'); line.append(b);
    }
    if (f.state === 'failed' && f.error) line.append(el('span', 'vs-err', 'Not downloaded: ' + sentence(f.error)));
    if (f.on && f.state !== 'downloaded') line.append(el('span', null, 'It starts cleaning once it is downloaded.'));
    desc.append(line);
    const sw = setSwitch(!!f.on, 'Clean up background noise first', async on => {
      const r = await act({op: 'denoise', on}, on ? 'Turning the noise filter on…' : 'Turning the noise filter off…');
      if (!r) return false;
      said.textContent = on ? (r.denoise && r.denoise.state === 'downloaded' ? 'The noise filter is on: each clip is cleaned before it is written down.' : 'The noise filter is on and downloading; it starts once it is downloaded.') : 'The noise filter is off.';
      announce(said.textContent); return true;
    }, 'voice-denoise');
    const row = setRow('Clean up background noise first', desc, sw); row.dataset.part = 'voice-denoise-row';
    // Try it: 5 seconds from this browser's microphone, heard without and with the filter.
    const tryBtn = el('button', null, trying ? 'Recording…' : 'Try it: record 5 seconds'); tryBtn.type = 'button'; tryBtn.id = 'voice-try';
    const ready = (d.ready || {}).state === 'ready';
    tryBtn.disabled = trying || f.state !== 'downloaded' || !ready;
    tryBtn.title = f.state !== 'downloaded' ? 'Download the noise filter first.' : !ready ? 'Voice is not ready yet.' : 'Records 5 seconds here; nothing is kept.';
    const out = el('div', 'vs-try-out'); out.id = 'voice-try-result'; out.hidden = !tried;
    const cell = (title, r, id) => {
      const c = el('div', 'vs-heard'); c.id = id; c.append(el('h4', null, title));
      const text = r && r.text ? r.text : '';
      c.append(el('p', text ? null : 'vs-none', text || 'No words were heard.')); return c;
    };
    if (tried) out.append(cell('Without the filter', tried.raw, 'voice-try-raw'), cell('With the filter', tried.cleaned, 'voice-try-cleaned'));
    tryBtn.onclick = async () => {
      if (!window.HaskapVoice || !HaskapVoice.recordFor) return;
      trying = true; tried = null; paint();
      const rec = await HaskapVoice.recordFor(5, left => { said.textContent = 'Recording… ' + Math.ceil(left) + ' s left. Say something with some noise around you.'; });
      if (rec.error) { trying = false; said.textContent = rec.error; paint(); return; }
      said.textContent = 'Turning it into text twice on this computer, without and with the filter…';
      const r = await post('/api/voice/transcribe', {op: 'try_denoise', audio: rec.audio, language: (navigator.language || '').slice(0, 2).toLowerCase()}).catch(e => ({error: String(e)}));
      trying = false;
      if (r.error) { said.textContent = 'Not tried: ' + sentence(r.error); paint(); return; }
      tried = r; said.textContent = 'Here is what Haskap heard, without and with the filter.'; announce(said.textContent); paint();
    };
    const tryRow = setRow(null, 'You’ll see what Haskap heard with and without the filter.', tryBtn, out);
    tryRow.dataset.part = 'voice-try-row'; tryRow.id = 'voice-try-row';
    return [row, tryRow];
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
    wrap.append(box, ...denoiseRows(), setRow(null, null, said));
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
