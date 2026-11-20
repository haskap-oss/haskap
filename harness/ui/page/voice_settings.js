// harness/ui/page/voice_settings.js
// Purpose: Settings → Voice and look → Voice: the speech model voice input uses, as one select
//   (each pinned in config/toolchains.yaml); one not installed yet installs when chosen, with its
//   progress, and one installed and not in use can be removed.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html drawLookSettings
//   (drawVoiceSettings).
//
// Reads GET /api/voice/status (harness.voice.route.status: the pinned models, which is installed
// and which is in use) and writes through POST /api/voice/transcribe with {op: "choose"} or
// {op: "remove"} (harness.voice.choices). Nothing here records or sends speech. Served after
// index.html's own script, so it uses the page's helpers (el, api, post, sentence, announce).
const VOICE_SETTINGS_CSS = `
.vs-prog{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--dim);flex:1 1 100%;min-width:0}
.vs-prog progress{flex:1;min-width:0;max-width:280px;height:8px;accent-color:var(--accent)}
.vs-err{color:var(--st-failed);font-size:13px;margin:0}
#voice-model{max-width:100%}
`;
// Adds VOICE_SETTINGS_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'voice-settings-css'; s.textContent = VOICE_SETTINGS_CSS; document.head.append(s); })();

// Returns: a size in bytes as a person reads it (MB under 1 GB, else GB with one decimal).
const voiceSize = n => { n = Number(n || 0); return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1e6)) + ' MB'; };

// Draws Settings → Voice and look → Voice into card: the speech model as one select (each pinned
// model with its size and what it is good at); a model not installed yet installs when chosen,
// its progress shown under the select until it is in use; a model installed and not in use can be
// removed.
// Returns: a Promise that resolves when drawn (a load failure is drawn as a problem line).
// Side effects: choosing posts {op: "choose"}; a model not installed yet then installs (its
//   progress is read every second until it is in use or failed); Remove posts {op: "remove"}.
async function drawVoiceSettings(card){
  const wrap = el('div', 'vs-settings'); wrap.id = 'voice-settings'; wrap.dataset.part = 'voice-settings';
  card.append(wrap);
  let d; try { d = await api('/api/voice/status'); } catch (e) { if (e && e.message === 'locked') throw e; d = {error: String(e)}; }
  if (d.error) { wrap.append(setRow(null, null, el('p', 'problem', 'Could not load the voice input settings: ' + d.error))); return; }
  const said = setStatus('voice-settings-said');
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
    const busy = (d.choices || []).some(c => c.install && c.install.state === 'installing');
    const sel = el('select'); sel.id = 'voice-model'; sel.setAttribute('aria-label', 'Speech model for voice input');
    sel.disabled = d.state !== 'ready' || busy; sel.dataset.part = 'voice-models';
    for (const c of d.choices || []) {
      const state = c.in_use ? '' : (c.install && c.install.state === 'installing') ? ' · installing' : c.installed ? ' · installed' : '';
      const o = el('option', null, c.name + ' · ' + voiceSize(c.size) + state);
      o.value = c.id; o.selected = !!c.in_use; o.dataset.model = c.id; sel.append(o);
    }
    sel.onchange = () => { const c = (d.choices || []).find(x => x.id === sel.value); if (c && !c.in_use) act('choose', c); };
    const inUse = (d.choices || []).find(c => c.in_use);
    const desc = el('span'); desc.append('Turns your speech into text on this computer. Nothing you say leaves it.');
    if (inUse) { const how = [inUse.summary, [inUse.good_at, inUse.languages].filter(Boolean).join(' · ')].filter(Boolean).join(' ');
      if (how) { const h = el('span', null, how); h.id = 'voice-model-about'; desc.append(el('br'), h); } }
    const row = setRow('Speech model', desc, sel); row.dataset.part = 'voice-model-row';
    wrap.append(row);
    if (d.state !== 'ready') wrap.append(setRow(null, null, el('p', 'notice', d.detail || 'Voice input is not installed.')));
    if (d.notice) { const n = el('p', 'notice', d.notice); n.id = 'voice-settings-notice'; wrap.append(setRow(null, null, n)); }
    // An install under way: its progress; a failed one: why.
    for (const c of d.choices || []) {
      const st = c.install && c.install.state;
      if (st === 'installing') {
        const p = el('div', 'vs-prog'), bar = el('progress'); bar.max = c.install.total || c.size; bar.value = c.install.done || 0;
        bar.setAttribute('aria-label', 'Downloading ' + c.name);
        const done = c.install.done || 0, total = c.install.total || c.size;
        p.append(el('span', null, c.name), bar, el('span', null, done >= total ? 'Checking it works…' : voiceSize(done) + ' of ' + voiceSize(total)));
        const r = setRow(null, null, p); r.id = 'voice-install-' + c.id; r.dataset.part = 'voice-install'; wrap.append(r);
      } else if (st === 'failed') {
        wrap.append(setRow(null, null, el('p', 'vs-err', c.name + ' not installed: ' + sentence(c.install.error || 'try again.'))));
      }
    }
    // Models installed but not in use: they can be removed.
    const spare = (d.choices || []).filter(c => c.installed && !c.default && !c.in_use && !(c.install && c.install.state === 'installing'));
    if (spare.length) {
      const line = el('span', 'set-links'); line.append(el('span', null, 'Also installed:'));
      for (const c of spare) {
        const rm = setLink('Remove ' + c.name); rm.id = 'voice-remove-' + c.id;
        rm.title = 'Delete this model’s files (' + voiceSize(c.size) + ').';
        rm.onclick = () => act('remove', c);
        line.append(rm);
      }
      wrap.append(setRow(null, line));
    }
    wrap.append(setRow(null, null, said));
  };
  paint();
  if ((d.choices || []).some(c => c.install && c.install.state === 'installing')) poll();
}
