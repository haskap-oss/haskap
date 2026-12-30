// harness/ui/page/experiments.js
// Purpose: Settings, System, Experiments (harness.experiments, GET/POST /api/experiments): Crews,
//   voice calls in a group chat and custom entries, still being shaped, so off until turned on.
//   Each is a row of its own that opens to what it is (bullets; voice calls' says what the first
//   call downloads, while it still would); below them, Turn on or Turn off, both at once: nothing
//   is downloaded by either. A change reloads the page, which then shows them or hides them
//   (index.html experimentsOn). Off, the card is dashed and its features greyed.
// Used by: index.html drawSystemSection (experimentsCard).

const EXPERIMENTS_CSS = `.exp-points{margin:0;padding:2px 20px 14px 40px;display:grid;gap:4px;font-size:13px;color:var(--dim)}
/* Off: the card dashed and its features greyed, its one action (Turn on) as it is. */
.set-card.exp-off{border-style:dashed;border-color:var(--line);background:transparent}
.set-card.exp-off [data-part^=experiment-],.set-card.exp-off .set-hd,.set-card.exp-off .set-sub,.set-card.exp-off .set-row .set-t,.set-card.exp-off .set-row .set-d{opacity:.62}`;
(() => { const st = document.createElement('style'); st.id = 'experiments-css'; st.textContent = EXPERIMENTS_CSS; document.head.append(st); })();

// Bytes in words ("about 420 MB").
function expSize(n){ n = Number(n) || 0; return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1e6)) + ' MB'; }

// Returns: the Experiments card, drawn from the server's state.
async function experimentsCard(){
  const card = setCard(T('Experiments'), T('New features still being shaped. They are off until you turn them on.'), 'settings-experiments');
  // Each feature on a row of its own, opening to what it is (bullets).
  const feature = (key, name, points) => {
    const f = setFold([el('p', 'set-t', name)], [], {id: 'experiment-' + key});
    f.fold.dataset.part = 'experiment-' + key;
    const ul = el('ul', 'exp-points'); for (const p of points) ul.append(el('li', null, p));
    f.body.append(ul); return f.fold;
  };
  const d = await api('/api/experiments').catch(e => ({error: String(e)}));
  card.append(
    feature('crews', T('Crews'), [T('One conversation with people you trust, each on their own Haskap.'),
      T('Your Haskaps reach each other end to end encrypted; you add each person with a link and six emoji you check together.'),
      T('Once the Experiments are on, turn it on in Settings, Crews.')]),
    feature('calls', T('Voice calls'), [T('Talk with Haskap and the agents in a group chat; your voice cuts anyone off.'),
      T('Voices made on this computer, with captions.'),
      T('A stage where Haskap draws and shows slides while you talk.'),
      T('Starts from the round button by the message box, in voice mode.'),
      ...(d.call_bytes > 0 ? [T('Your first call asks before it downloads the voices (about {size}), once.', {size: expSize(d.call_bytes)})] : [])]),
    feature('custom-entries', T('Custom entries'), [T('Programs of your own in the Catalog, for jobs you repeat: made once, then any agent or plan can use them.'),
      T('Start from an idea, a folder or a GitHub link; an agent makes it, and Haskap tests it.'),
      T('You see what it can access before anything uses it.'),
      T('Once the Experiments are on, find it in the Catalog, under Custom.')]));
  const body = el('div'); card.append(body);
  card.classList.toggle('exp-off', !d.error && !d.on);
  if (d.error) { body.append(setRow(T('Experiments'), null, el('p', 'problem', T('Could not load this setting: {error}', {error: d.error})))); return card; }
  const act = (action, words) => {
    const b = el('button', action === 'off' ? 'ghost' : 'primary', words); b.type = 'button'; b.dataset.part = 'experiments-' + action;
    b.onclick = async () => {
      b.disabled = true;
      const r = await post('/api/experiments', {action}).catch(e => ({error: String(e)}));
      if (r.error) { b.disabled = false; body.append(el('p', 'problem', r.error)); return; }
      notifySaved(action === 'off' ? T('Experiments are off.') : T('Experiments are on.'));
      setTimeout(() => location.reload(), 600);
    };
    return b;
  };
  body.append(d.on
    ? setRow(T('On'), T('Turning them off hides them again; what is yours stays.'), act('off', T('Turn off')))
    : setRow(T('Off'), T('Turning them on is at once and downloads nothing.'), act('on', T('Turn on'))));
  return card;
}
