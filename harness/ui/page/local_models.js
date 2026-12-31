// harness/ui/page/local_models.js
// Purpose: Settings → Models → Local model, in Connect's pop-up straight away (no separate
//   opt-in): which way the connection works ("Haskap runs it for you" or "Your own server", a
//   choice that says which is in force), then step 2, the runtimes
//   (llama.cpp, Ollama, vLLM), each with one line on what it is best at and whether it suits this
//   computer, Install / Installing · N% with Cancel / ✓ Installed / Remove (saying what goes with
//   it), and Use this runtime only once installed; then step 3, the runtime's pinned models, each
//   with its size, the memory it needs, whether it fits this computer, its licence and what it is
//   good at, Download / Downloading · N% with Cancel / ✓ Downloaded / Delete (not the one picked),
//   picked only once downloaded; and the model server's state in words (Not running, Starting,
//   Ready, Stopped after being idle), with one line on what local models cost. No Start button:
//   Haskap starts it when a request needs it, and nothing is installed until the person picks it.
// Used by: the page, as one of its parts (harness.ui.server.page_script); index.html localActions
//   (localModelsPanel).
//
// Reads GET /api/local-models/status and writes through POST /api/local-models with {op}
// (harness.local_llm.route). While an install runs, or the server is starting, the status is read
// again every second. One download at a time. Served after index.html's own script, so it uses
// the page's helpers (el, api, post, sentence, announce, sheet) and settings_kit.js.
const LOCAL_MODELS_CSS = `
.lm-panel{display:grid;gap:10px;margin:0 0 10px}
.lm-panel h4{margin:6px 0 0;font-size:13px;font-weight:600}
.lm-list{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.lm-item{display:flex;align-items:center;gap:8px 12px;padding:10px 12px;border-top:1px solid var(--line-soft);flex-wrap:wrap;min-width:0}
.lm-item:first-child{border-top:0}
.lm-item[data-chosen=true]{background:var(--accent-soft)}
.lm-item input[type=radio]{-webkit-appearance:none;appearance:none;width:16px;height:16px;min-height:16px;margin:0;padding:0;flex:none;
  border:1.5px solid var(--line);border-radius:min(50%,var(--r-cap));background:var(--raised);cursor:pointer}
.lm-item input[type=radio]:checked{border-color:var(--accent);background:var(--accent);box-shadow:inset 0 0 0 3px var(--raised)}
.lm-item input[type=radio]:disabled{opacity:.4;cursor:default}
.lm-item input[type=radio]:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.lm-item label{flex:1 1 240px;min-width:0;display:grid;gap:1px;cursor:pointer}
.lm-item input:disabled+label{cursor:default}
.lm-name{font-weight:500}
.lm-meta,.lm-sum{font-size:12.5px;color:var(--dim)}
.lm-fit{font-size:12.5px}
.lm-fit[data-fits=false]{color:var(--st-failed)}
.lm-act{display:flex;align-items:center;gap:10px;flex:none;margin-inline-start:auto}
.lm-act button:not(.set-link){min-height:30px;padding:0 10px;font-size:13px}
.lm-prog{flex-basis:100%;height:6px;width:100%;accent-color:var(--accent)}
.lm-err{flex-basis:100%;color:var(--st-failed);font-size:12.5px;margin:0}
.lm-server{display:flex;align-items:center;gap:8px;font-size:13px;margin:0}
.lm-note{font-size:12.5px;color:var(--dim);margin:0}
`;
// Adds LOCAL_MODELS_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'local-models-css'; s.textContent = LOCAL_MODELS_CSS; document.head.append(s); })();

// Returns: a size in bytes as a person reads it.
const lmSize = n => { n = Number(n || 0); return n >= 1e9 ? T('{n} GB', {n: (n / 1e9).toFixed(1)}) : n >= 1e6 ? T('{n} MB', {n: Math.round(n / 1e6)}) : T('{n} KB', {n: Math.max(1, Math.round(n / 1e3))}); };
// Returns: megabytes as a person reads them.
const lmMem = mb => { mb = Number(mb || 0); return mb >= 1024 ? T('{n} GB', {n: mb / 1024 >= 10 ? Math.round(mb / 1024) : Math.round(mb / 102.4) / 10}) : T('{n} MB', {n: mb}); };

// Returns: the state tag of a runtime or model ({state, percent, cancelling}).
function lmStateTag(x){
  if (x.state === 'installed') return setTag(T('✓ Installed'), 'ok');
  if (x.state === 'downloaded') return setTag(T('✓ Downloaded'), 'ok');
  if (x.state === 'installing' || x.state === 'downloading')
    return setTag(x.cancelling ? T('Cancelling…') : x.percent >= 100 ? T('Checking it works…')
      : x.state === 'installing' ? T('Installing · {n}%', {n: x.percent || 0}) : T('Downloading · {n}%', {n: x.percent || 0}), 'warn');
  return setTag(x.state === 'not_installed' ? T('Not installed') : T('Not downloaded'));
}

// Draws local models Haskap runs into box, and tells onWay(way) which way is in force (the card
// shows its own server's form for "own"). msg is the card's status line.
// Returns: a Promise that resolves once drawn (a load failure is drawn as a problem line).
async function localModelsPanel(box, msg, onWay){
  box.classList.add('lm-panel'); box.id = 'local-models'; box.dataset.part = 'local-models';
  let d; try { d = await api('/api/local-models/status'); } catch (e) { if (e && e.message === 'locked') throw e; d = {error: String(e)}; }
  if (d.error) { box.replaceChildren(el('p', 'problem', T('Could not load local models: {error}', {error: d.error}))); return; }
  let polling = 0;
  const busy = () => (d.job && d.job.state === 'installing') || (d.server && d.server.state === 'starting');
  // Takes a new status and draws it, saying an install that ended since the last one (installed,
  // failed or cancelled), whichever brought the news: a poll, or the answer to a click (a cancel
  // can end before its answer is written, and then no poll follows).
  const adopt = next => {
    const before = d.job || {};
    d = next;
    const after = d.job || {};
    if (before.state === 'installing' && after.state !== 'installing') {
      const name = before.label || T('It');
      msg.textContent = after.state === 'failed' ? T('{name} was not installed: {error}', {name, error: sentence(after.error || T('try again.'))})
        : wasDone(before) ? (before.kind === 'runtime' ? T('{name} is installed.', {name}) : T('{name} is downloaded and checked.', {name}))
        : T('{name}: cancelled. Nothing of it was kept.', {name});
      announce(msg.textContent);
    }
    paint();
  };
  // Reads the status every second while something is under way (a read that fails is tried
  // again the next second; signed out, it stops).
  const poll = () => {
    if (polling || !busy()) return;
    polling = setTimeout(async () => {
      polling = 0; if (!box.isConnected) return;
      let next;
      try { next = await api('/api/local-models/status'); } catch (e) { if (!(e && e.message === 'locked')) poll(); return; }
      adopt(next); poll();
    }, 1000);
  };
  // Whether the install before is done now (installed), not cancelled.
  const wasDone = j => j.kind === 'runtime' ? (d.runtimes || []).some(r => r.id === j.runtime && r.installed)
    : (d.models || []).some(m => m.id === j.model && m.installed);
  const act = async (body, doing) => {
    uiSay(msg, doing);
    const r = await post('/api/local-models', body).catch(e => ({error: String(e)}));
    if (r.error) { msg.textContent = T('Not changed: {error}', {error: sentence(r.error)}); paint(); return null; }
    if (r.said) { msg.textContent = r.said; announce(r.said); }
    adopt(r); poll();
    return r;
  };

  // The way the connection works, which says the one in force.
  const wayChoice = () => {
    const g = el('div', 'set-seg'); g.setAttribute('role', 'group'); g.setAttribute('aria-label', T('How the Local model connection works'));
    g.id = 'local-way'; g.dataset.part = 'local-way';
    for (const [value, words] of [['haskap', T('Haskap runs it for you')], ['own', T('Your own server')]]) {
      const b = el('button', null, words); b.type = 'button'; b.dataset.value = value;
      b.setAttribute('aria-pressed', String(d.way === value)); b.id = 'local-way-' + value;
      b.onclick = () => { if (d.way !== value) act({op: 'way', way: value}, T('Changing how the local model works…')); };
      g.append(b);
    }
    const p = el('p', 'lm-note', d.way === 'haskap'
      ? T('Haskap installs one of its pinned runtimes and the model you pick, and starts the server when a request needs it.')
      : T('Haskap uses an OpenAI-compatible server you run (llama.cpp, Ollama, vLLM), at the address you give.')); p.id = 'local-way-now';
    return [g, p];
  };

  // The model server's state, in words.
  const serverLine = () => {
    const s = d.server || {state: 'not_running', words: T('Not running')};
    const p = el('p', 'lm-server'); p.id = 'local-server'; p.dataset.state = s.state;
    p.append(setDot(s.state === 'ready' ? 'on' : s.state === 'starting' ? 'warn' : s.state === 'failed' ? 'bad' : ''),
      el('span', null, s.state === 'failed' ? T('Model server: {state}', {state: s.words}) : T('Model server: {state}.', {state: s.words})));
    return p;
  };

  // One runtime's line.
  const runtimeLine = r => {
    const li = el('li', 'lm-item'); li.dataset.runtime = r.id; li.dataset.state = r.state; li.dataset.chosen = String(!!r.chosen);
    li.dataset.part = 'local-runtime';
    const radio = el('input'); radio.type = 'radio'; radio.name = 'local-runtime'; radio.id = 'lm-use-' + r.id;
    radio.checked = !!r.chosen; radio.disabled = !r.installed;
    radio.onchange = () => { if (radio.checked && !r.chosen) act({op: 'use_runtime', runtime: r.id}, T('Switching to {name}…', {name: r.label})); };
    const label = el('label'); label.htmlFor = radio.id;
    const top = el('span'); top.append(el('span', 'lm-name', r.label),
      el('span', 'lm-meta', ' · ' + [r.chosen ? T('in use') : '', r.version, lmSize(r.size), r.licence + (r.area ? ' · ' + r.area : '')].filter(Boolean).join(' · ')));
    label.append(top, el('span', 'lm-sum', r.summary));
    if (r.area_words) label.append(el('span', 'lm-sum', T('It {what}.', {what: r.area_words})));
    const fit = el('span', 'lm-fit', r.suits_words); fit.dataset.fits = String(!!r.suits); label.append(fit);
    if (!r.installed) label.title = T('Install it first, then use it.');
    const box = el('span', 'lm-act'); box.append(lmStateTag(r));
    const jobBusy = d.job && d.job.state === 'installing';
    if (r.state === 'installing') {
      const b = el('button', null, T('Cancel')); b.type = 'button'; b.id = 'lm-cancel-' + r.id; b.disabled = !!r.cancelling;
      b.setAttribute('aria-label', T('Cancel installing {name}', {name: r.label})); b.onclick = () => act({op: 'cancel'}, T('Cancelling…')); box.append(b);
    } else if (!r.installed) {
      const b = el('button', null, T('Install')); b.type = 'button'; b.id = 'lm-install-' + r.id;
      b.setAttribute('aria-label', T('Install {name} ({size})', {name: r.label, size: lmSize(r.size)}));
      b.disabled = !!jobBusy || !r.suits;
      if (jobBusy) b.title = T('One download at a time.'); else if (!r.suits) b.title = r.suits_words;
      b.onclick = () => act({op: 'install', runtime: r.id}, T('Installing {name} ({size})…', {name: r.label, size: lmSize(r.size)})); box.append(b);
    } else {
      const b = setLink(T('Remove')); b.id = 'lm-remove-' + r.id; b.setAttribute('aria-label', T('Remove {name}', {name: r.label}));
      b.onclick = () => removeRuntime(r); box.append(b);
    }
    li.append(radio, label, box);
    if (r.state === 'installing') { const bar = el('progress', 'lm-prog'); bar.max = 100; bar.value = r.percent || 0; bar.setAttribute('aria-label', T('Installing {name}', {name: r.label})); li.append(bar); }
    if (r.state === 'failed' && r.error) li.append(el('p', 'lm-err', T('Not installed: {error}', {error: sentence(r.error)})));
    return li;
  };
  // Remove: says what goes with it, then removes it.
  const removeRuntime = r => {
    const {body, foot, close} = sheet(T('Remove {name}?', {name: r.label}));
    const gone = r.goes_with || [];
    body.append(el('p', null, gone.length ? T('Haskap deletes {name} and the models downloaded for it, which run only on it:', {name: r.label})
      : T('Haskap deletes {name}. No model is downloaded for it.', {name: r.label})));
    if (gone.length) { const ul = el('ul'); ul.id = 'lm-goes-with'; gone.forEach(m => ul.append(el('li', null, m.label + ' (' + lmSize(m.size) + ')'))); body.append(ul); }
    if (r.chosen) body.append(el('p', 'set-d', T('It is the runtime in use: the Local model connection has no model until you install a runtime and pick a model again.')));
    const yes = el('button', 'primary', T('Remove')); yes.id = 'lm-remove-yes'; const no = el('button', null, T('Keep it'));
    yes.onclick = async () => { yes.disabled = true; close(); await act({op: 'remove_runtime', runtime: r.id}, T('Removing {name}…', {name: r.label})); };
    no.onclick = close; foot.append(yes, no);
  };

  // One model's line.
  const modelLine = m => {
    const li = el('li', 'lm-item'); li.dataset.model = m.id; li.dataset.state = m.state; li.dataset.chosen = String(!!m.picked);
    li.dataset.part = 'local-model';
    const radio = el('input'); radio.type = 'radio'; radio.name = 'local-model'; radio.id = 'lm-pick-' + m.id;
    radio.checked = !!m.picked; radio.disabled = !m.installed;
    radio.onchange = () => { if (radio.checked && !m.picked) act({op: 'pick', model: m.id}, T('Switching to {name}…', {name: m.label})); };
    const label = el('label'); label.htmlFor = radio.id;
    const need = m.gpu_mb ? T('needs {memory} and {gpu} of graphics memory', {memory: lmMem(m.memory_mb), gpu: lmMem(m.gpu_mb)})
      : T('needs {memory}', {memory: lmMem(m.memory_mb)});
    const top = el('span'); top.append(el('span', 'lm-name', m.label),
      el('span', 'lm-meta', ' · ' + [m.picked ? T('in use') : '', lmSize(m.size), need, m.licence].filter(Boolean).join(' · ')));
    label.append(top, el('span', 'lm-sum', m.summary + (m.good_at ? ' ' + T('Good at: {what}.', {what: m.good_at.charAt(0).toLowerCase() + m.good_at.slice(1)}) : '')));
    const fit = el('span', 'lm-fit', m.fits_words); fit.dataset.fits = String(!!m.fits); label.append(fit);
    if (!m.installed) label.title = T('Download it first, then pick it.');
    const box = el('span', 'lm-act'); box.append(lmStateTag(m));
    const jobBusy = d.job && d.job.state === 'installing';
    if (m.state === 'downloading') {
      const b = el('button', null, T('Cancel')); b.type = 'button'; b.id = 'lm-cancel-' + m.id; b.disabled = !!m.cancelling;
      b.setAttribute('aria-label', T('Cancel the download of {name}', {name: m.label})); b.onclick = () => act({op: 'cancel'}, T('Cancelling…')); box.append(b);
    } else if (!m.installed) {
      const b = el('button', null, T('Download')); b.type = 'button'; b.id = 'lm-download-' + m.id;
      b.setAttribute('aria-label', T('Download {name} ({size})', {name: m.label, size: lmSize(m.size)}));
      b.disabled = !!jobBusy || !m.fits;
      if (jobBusy) b.title = T('One download at a time.'); else if (!m.fits) b.title = m.fits_words;
      b.onclick = () => act({op: 'download', runtime: d.runtime, model: m.id}, T('Downloading {name} ({size})…', {name: m.label, size: lmSize(m.size)})); box.append(b);
    } else if (!m.picked) {
      const b = setLink(T('Delete')); b.id = 'lm-delete-' + m.id; b.setAttribute('aria-label', T('Delete {name}', {name: m.label}));
      b.title = T('Delete its files ({size}). You can download it again.', {size: lmSize(m.size)});
      b.onclick = () => act({op: 'delete', runtime: d.runtime, model: m.id}, T('Deleting {name}…', {name: m.label})); box.append(b);
    }
    li.append(radio, label, box);
    if (m.state === 'downloading') { const bar = el('progress', 'lm-prog'); bar.max = 100; bar.value = m.percent || 0; bar.setAttribute('aria-label', T('Downloading {name}', {name: m.label})); li.append(bar); }
    if (m.state === 'failed' && m.error) li.append(el('p', 'lm-err', T('Not downloaded: {error}', {error: sentence(m.error)})));
    return li;
  };

  const paint = () => {
    const parts = [];
    if (!d.pinned) { box.replaceChildren(el('p', 'lm-note', T('This Haskap pins no local model runtime.'))); onWay('own'); return; }
    parts.push(...wayChoice());
    if (d.way === 'haskap') {
      parts.push(el('h4', null, T('2. The runtime Haskap installs')));
      const rl = el('ul', 'lm-list'); rl.id = 'local-runtimes'; (d.runtimes || []).forEach(r => rl.append(runtimeLine(r))); parts.push(rl);
      const cost = el('p', 'lm-note', d.costs + ' ' + (d.machine.nvidia
        ? T('This computer has {memory} of memory and {gpu}.', {memory: d.machine.memory, gpu: d.machine.gpu})
        : T('This computer has {memory} of memory and no NVIDIA graphics card.', {memory: d.machine.memory})));
      cost.id = 'local-models-costs'; parts.push(cost);
      const rt = (d.runtimes || []).find(r => r.chosen);
      parts.push(el('h4', null, rt ? T('3. Models for {name}', {name: rt.label}) : T('3. Models')));
      if (rt) {
        const ml = el('ul', 'lm-list'); ml.id = 'local-models-list'; (d.models || []).forEach(m => ml.append(modelLine(m))); parts.push(ml);
        parts.push(el('p', 'lm-note', d.server_words), serverLine());
      } else parts.push(el('p', 'lm-note', T('Install a runtime first; its models are listed here then.')));
    }
    // Drawn again in place: focus inside stays on the same control (or the pop-up), so the
    // keyboard keeps working (Escape still closes the pop-up).
    const had = box.contains(document.activeElement) ? (document.activeElement.id || '') : null;
    box.replaceChildren(...parts);
    if (had !== null && !box.contains(document.activeElement)) {
      const back = (had && document.getElementById(had)) || box.closest('[role=dialog]');
      if (back && back.focus) back.focus({preventScroll: true});
    }
    onWay(d.way);
  };
  paint(); poll();
}
