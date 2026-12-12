// harness/ui/page/experiments.js
// Purpose: Settings, System, Experiments (harness.experiments, GET/POST /api/experiments): Crews
//   and voice calls in a group chat, still being shaped, so off unless installed. Each is a row of
//   its own that opens to what it is (bullets); below them, off, what installing downloads, with Install (or Turn on, when everything is on this
//   computer already); while installing, a bar and how much has arrived; on, Turn off (what was
//   downloaded stays). A change reloads the page, which then shows them or hides them
//   (index.html experimentsOn).
// Used by: index.html drawSystemSection (experimentsCard).

const EXPERIMENTS_CSS = `.exp-points{margin:0;padding:2px 20px 14px 40px;display:grid;gap:4px;font-size:13px;color:var(--dim)}`;
(() => { const st = document.createElement('style'); st.id = 'experiments-css'; st.textContent = EXPERIMENTS_CSS; document.head.append(st); })();

// Bytes in words ("about 420 MB").
function expSize(n){ n = Number(n) || 0; return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1e6)) + ' MB'; }

// Returns: the Experiments card, drawn from the server's state and kept up to date while it installs.
async function experimentsCard(){
  const card = setCard(T('Experiments'), T('New features still being shaped. They are off unless you install them.'), 'settings-experiments');
  // Each feature on a row of its own, opening to what it is (bullets).
  const feature = (key, name, points) => {
    const f = setFold([el('p', 'set-t', name)], [], {id: 'experiment-' + key});
    f.fold.dataset.part = 'experiment-' + key;
    const ul = el('ul', 'exp-points'); for (const p of points) ul.append(el('li', null, p));
    f.body.append(ul); return f.fold;
  };
  card.append(
    feature('crews', T('Crews'), [T('One conversation with people you trust, each on their own Haskap.'),
      T('Your Haskaps reach each other end to end encrypted; you add each person with a link and six emoji you check together.'),
      T('Once installed, turn it on in Settings, Crews.'), T('Nothing to download.')]),
    feature('calls', T('Voice calls'), [T('Talk with Haskap and the agents in a group chat; your voice cuts anyone off.'),
      T('Voices made on this computer, with captions.'),
      T('A stage where Haskap draws and shows slides while you talk.'),
      T('Starts from the round button by the message box, in voice mode.')]));
  const body = el('div'); card.append(body);
  let timer = null, installing = false;
  const draw = async () => {
    clearTimeout(timer);
    if (!card.isConnected && body.childElementCount) return;
    const d = await api('/api/experiments').catch(e => ({error: String(e)}));
    body.replaceChildren();
    if (d.error) { body.append(setRow(T('Experiments'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return; }
    const job = d.job || {};
    const act = (action, words) => {
      const b = el('button', action === 'off' ? 'ghost' : 'primary', words); b.type = 'button'; b.dataset.part = 'experiments-' + action;
      b.onclick = async () => {
        b.disabled = true;
        const r = await post('/api/experiments', {action}).catch(e => ({error: String(e)}));
        if (r.error) { b.disabled = false; body.append(el('p', 'problem', r.error)); return; }
        if (action === 'install') { installing = true; draw(); return; }
        notifySaved(action === 'off' ? T('Experiments are off.') : T('Experiments are on.'));
        setTimeout(() => location.reload(), 600);
      };
      return b;
    };
    // An install that ended here with them on: the page reloads, and shows them.
    if (installing && job.state !== 'installing' && d.on) { notifySaved(T('Experiments are on.')); setTimeout(() => location.reload(), 600); }
    installing = job.state === 'installing';
    if (job.state === 'installing') {
      const bar = el('progress'); bar.max = Math.max(1, job.total || 1); bar.value = job.done || 0; bar.setAttribute('aria-label', T('Installed so far'));
      body.append(setRow(T('Installing the Experiments…'), T('{done} of {total}', {done: expSize(job.done), total: expSize(job.total)}), bar));
      timer = setTimeout(draw, 1500);
      return;
    }
    if (d.on) {
      body.append(setRow(T('On'), T('Turning them off hides them again; what was downloaded stays.'), act('off', T('Turn off'))));
      return;
    }
    if (job.state === 'failed') body.append(el('p', 'problem', T('They could not be installed: {error}', {error: job.error || ''})));
    body.append(d.download_bytes > 0
      ? setRow(T('Off'), T('Installing downloads what voice calls need: their voices and the stage’s tools (about {size}).', {size: expSize(d.download_bytes)}), act('install', T('Install')))
      : setRow(T('Off'), T('Everything they need is on this computer.'), act('on', T('Turn on'))));
  };
  await draw();
  return card;
}
