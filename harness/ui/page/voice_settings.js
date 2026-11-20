// harness/ui/page/voice_settings.js
// Purpose: Settings → Models & usage → Voice input: choose the speech model voice input uses (each pinned in config/toolchains.yaml), install one when chosen with its progress, and remove one.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawModelsSettings
//   (drawVoiceSettings).
//
// Reads GET /api/voice/status (harness.voice.route.status: the pinned models, which is installed
// and which is in use) and writes through POST /api/voice/transcribe with {op: "choose"} or
// {op: "remove"} (harness.voice.choices). Nothing here records or sends speech. Served after
// index.html's own script, so it uses the page's helpers (el, api, post, sentence, announce).
const VOICE_SETTINGS_CSS = `
.vs-settings>.hint{margin:0 0 12px}
.vs-list{display:grid;gap:8px;border:0;padding:0;margin:0;min-width:0}
.vs-opt{display:grid;grid-template-columns:auto minmax(0,1fr);gap:2px 10px;align-items:start;border:1px solid var(--line);border-radius:var(--r-box);padding:10px 12px;cursor:pointer;background:var(--panel)}
.vs-opt:has(input:checked){border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset}
.vs-opt:has(input:disabled){cursor:default}
.vs-opt input[type=radio]{margin:3px 0 0;accent-color:var(--accent)}
.vs-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;min-width:0}
.vs-name{font-weight:600}
.vs-size{color:var(--dim);font-size:13px}
.vs-state{font-size:13px;margin-left:auto}
.vs-body{grid-column:2;display:grid;gap:2px;min-width:0}
.vs-sum{margin:0}
.vs-good{margin:0;color:var(--dim);font-size:13px}
.vs-prog{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--dim);margin-top:4px}
.vs-prog progress{flex:1;min-width:0;max-width:280px;height:8px;accent-color:var(--accent)}
.vs-actions{grid-column:2;margin-top:4px}
.vs-err{color:var(--st-failed);font-size:13px;margin:4px 0 0}
@media (max-width:520px){.vs-state{margin-left:0;flex-basis:100%}}
`;
// Adds VOICE_SETTINGS_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'voice-settings-css'; s.textContent = VOICE_SETTINGS_CSS; document.head.append(s); })();

// Returns: a size in bytes as a person reads it (MB under 1 GB, else GB with one decimal).
const voiceSize = n => { n = Number(n || 0); return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1e6)) + ' MB'; };

// Draws Settings → Models & usage → Voice input into page.
// Returns: a Promise that resolves when drawn (a load failure is drawn as a problem line).
// Side effects: choosing an option posts {op: "choose"}; a model not installed yet then installs
//   (its progress is read every second until it is in use or failed); Remove posts {op: "remove"}.
async function drawVoiceSettings(page){
  const wrap = el('div', 'vs-settings'); wrap.id = 'voice-settings'; wrap.dataset.part = 'voice-settings';
  page.append(wrap);
  let d; try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; d = {error: String(e)}; }
  if (d.error) { wrap.append(el('p', 'problem', 'Could not load the voice input settings: ' + d.error)); return; }
  const said = el('p', 'aprof-status'); said.id = 'voice-settings-said'; said.setAttribute('role', 'status');
  let polling = 0;
  const refresh = async () => {
    try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; return; }
    if (window.HaskapVoice && HaskapVoice.status) HaskapVoice.status(true);
    paint();
  };
  // Reads the install's progress every second while a model is being installed.
  const poll = () => {
    if (polling) return;
    polling = setTimeout(async () => {
      polling = 0; if (!wrap.isConnected) return;
      const was = (d.choices || []).find(c => c.install && c.install.state === 'installing');
      await refresh();
      const now = was && (d.choices || []).find(c => c.id === was.id);
      if (now && now.in_use) { said.textContent = now.name + ' is installed and in use.'; announce(said.textContent); }
      else if (now && now.install && now.install.state === 'failed') said.textContent = now.name + ' was not installed.';
      if ((d.choices || []).some(c => c.install && c.install.state === 'installing')) poll();
    }, 1000);
  };
  const act = async (op, c) => {
    said.textContent = op === 'remove' ? 'Removing ' + c.name + '…' : c.installed ? 'Switching to ' + c.name + '…' : 'Installing ' + c.name + '…';
    const r = await post('/api/voice/transcribe', {op, model: c.id}).catch(e => ({error: String(e)}));
    if (r.error) { said.textContent = 'Not changed: ' + sentence(r.error); paint(); return; }
    d = r; if (window.HaskapVoice && HaskapVoice.status) HaskapVoice.status(true);
    const state = (r.result || {}).state;
    said.textContent = state === 'removed' ? 'Removed ' + c.name + '. Choose it again to download it.'
      : state === 'chosen' ? 'Voice input now uses ' + c.name + '.'
      : 'Installing ' + c.name + ' (' + voiceSize(c.size) + '). You can leave this page; it switches when it is ready.';
    announce(said.textContent); paint();
    if (state === 'installing') poll();
  };
  const paint = () => {
    wrap.replaceChildren();
    wrap.append(el('p', 'hint', 'Voice input turns your speech into text on this computer; nothing you say leaves it. Choose the speech model it uses. A model you have not used yet downloads once, then works offline.'));
    if (d.state !== 'ready') {
      wrap.append(el('p', 'notice', (d.detail || 'Voice input is not installed.')));
    }
    if (d.notice) { const n = el('p', 'notice', d.notice); n.id = 'voice-settings-notice'; wrap.append(n); }
    const list = el('fieldset', 'vs-list'); list.id = 'voice-models';
    const legend = el('legend', 'sr-only', 'Speech model for voice input'); list.append(legend);
    const busy = (d.choices || []).some(c => c.install && c.install.state === 'installing');
    for (const c of d.choices || []) {
      const lab = el('label', 'vs-opt'); lab.dataset.model = c.id; lab.id = 'voice-model-' + c.id;
      const radio = el('input'); radio.type = 'radio'; radio.name = 'voice-model'; radio.value = c.id;
      radio.checked = !!c.in_use; radio.disabled = d.state !== 'ready' || busy;
      const installing = c.install && c.install.state === 'installing';
      const head = el('span', 'vs-head');
      const state = c.in_use ? el('span', 'badge ok', 'In use')
        : installing ? el('span', 'badge run', 'Installing')
        : c.installed ? el('span', 'badge ok', 'Installed') : el('span', 'badge', 'Not installed');
      state.classList.add('vs-state'); state.dataset.part = 'voice-model-state';
      head.append(el('span', 'vs-name', c.name), el('span', 'vs-size', voiceSize(c.size) + (c.default ? ' · default' : '')), state);
      const body = el('span', 'vs-body');
      if (c.summary) body.append(el('span', 'vs-sum', c.summary));
      const good = [c.good_at, c.languages].filter(Boolean).join(' · ');
      if (good) body.append(el('span', 'vs-good', good));
      if (installing) {
        const p = el('span', 'vs-prog'), bar = el('progress'); bar.max = c.install.total || c.size; bar.value = c.install.done || 0;
        bar.setAttribute('aria-label', 'Downloading ' + c.name);
        const done = c.install.done || 0, total = c.install.total || c.size;
        p.append(bar, el('span', null, done >= total ? 'Checking it works…' : voiceSize(done) + ' of ' + voiceSize(total)));
        body.append(p);
      }
      if (c.install && c.install.state === 'failed') body.append(el('span', 'vs-err', 'Not installed: ' + sentence(c.install.error || 'try again.')));
      lab.append(radio, head, body);
      if (c.installed && !c.default && !installing) {
        const rm = el('button', 'ghost small', 'Remove'); rm.type = 'button'; rm.id = 'voice-remove-' + c.id;
        rm.title = 'Delete this model’s files (' + voiceSize(c.size) + '). Haskap uses ' + ((d.choices || []).find(x => x.default) || {name: 'the default'}).name + ' instead if it was in use.';
        rm.onclick = e => { e.preventDefault(); e.stopPropagation(); act('remove', c); };
        const a = el('span', 'vs-actions'); a.append(rm); lab.append(a);
      }
      radio.onchange = () => { if (radio.checked) act('choose', c); };
      list.append(lab);
    }
    wrap.append(list, said);
  };
  paint();
  if ((d.choices || []).some(c => c.install && c.install.state === 'installing')) poll();
}
