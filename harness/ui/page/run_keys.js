// harness/ui/page/run_keys.js
// Purpose: Settings, Machines & keys: the Keys for runs card. API keys a run's own code calls a service
//   with (a data-collection script's AI key, a payment or map service the project uses), one list
//   for every run, as the Library is (harness.runtime.run_keys). Each key shows its name, the
//   service's addresses, what it is for and a masked tail, with Edit and Remove; Add a key opens a
//   pop-up (runKeyPop) asking for the name its code reads it by, its value, the service's address
//   and, in your words, what it is for (Haskap's agents are told that with its name; Edit opens
//   it filled in, keeping the saved value when Key value is left empty). A run is given the keys ticked at its
//   Start (page/plan.js runKeysPick); a key for a model provider is marked, since what the run's
//   code spends on it is outside Haskap's spending cap. One whose value is short, ordinary words or a mail address says that Haskap
//   hides that word everywhere.
// Used by: page/machines.js drawMachinesSettings (runKeysCard), page/plan.js (runKeysPick); reads GET
//   /api/run-keys, saves with POST /api/run-keys and removes with POST /api/run-keys/remove
//   (harness.ui.run_keys_routes).

const RUN_KEYS_CSS = `
.rk-body{padding:0 20px 16px;min-width:0}
@media (max-width:620px){.rk-body{padding-inline:16px}}
.rk-list{list-style:none;margin:4px 0 8px;padding:0;display:grid;gap:6px}
.rk-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;min-width:0}
.rk-row code{font-size:13px;overflow-wrap:anywhere}
.rk-row .dim{font-size:12.5px;overflow-wrap:anywhere;min-width:0}
.rk-row .rk-acts{margin-inline-start:auto;display:flex;gap:6px}
.rk-row .rk-about{flex-basis:100%;margin:0;font-size:13px;overflow-wrap:anywhere}
.rk-pop .problem{margin:0}
.rk-pick{display:grid;gap:4px;margin:8px 0 4px;padding:0;border:0;min-width:0}
.rk-pick legend{padding:0;margin-bottom:2px;font-size:13px;font-weight:600}
.rk-pick > p{margin:0 0 4px;font-size:13px}
.rk-pick label{display:flex;gap:8px;align-items:flex-start;overflow-wrap:anywhere;font-size:14px}
.rk-pick label input{margin-top:3px}
.rk-pick label .dim{display:block;font-size:13px}
.rk-pick .warn-note{margin:4px 0 0;font-size:13px}
`;
(() => { const s = document.createElement('style'); s.id = 'run-keys-css'; s.textContent = RUN_KEYS_CSS; document.head.append(s); })();

// Returns: a key's addresses in words, with the AI mark ("api.openai.com · AI provider").
const runKeyWhere = k => (k.hosts || []).join(', ') + (k.ai ? ' · ' + T('AI provider') : '');

// Returns: the Keys for runs card, drawn once the keys are read.
async function runKeysCard(){
  const card = setCard(T('Keys for runs'), T('API keys a run’s own code calls a service with, such as an AI key for collecting data or a payment service’s test key. A run gets only the ones you tick at its Start, in a .env file in its working folder while it runs, and may reach the service’s address. Its steps’ agents can read them, so use test or limited keys. A change that holds a key’s value is never published.'), 'run-keys');
  const list = el('ul', 'rk-list'); list.dataset.part = 'run-keys-list';
  const notes = setStatus('run-keys-status');
  const add = el('button', 'small', T('Add a key')); add.type = 'button'; add.dataset.part = 'run-keys-add';
  add.setAttribute('aria-haspopup', 'dialog');
  const body = el('div', 'rk-body'); body.append(list, notes, add);
  card.append(body);
  // Draws the keys out (r.keys), or why they could not be read.
  const paint = r => {
    list.textContent = '';
    if (r.error) { notes.textContent = r.error; return; }
    notes.textContent = '';
    if (!(r.keys || []).length) list.append(el('li', 'dim', T('No keys yet.')));
    for (const k of r.keys || []) {
      const li = el('li', 'rk-row'); li.dataset.part = 'run-key'; li.dataset.key = k.name;
      const rm = el('button', 'small ghost', T('Remove')); rm.type = 'button';
      rm.setAttribute('aria-label', T('Remove key {name}', {name: k.name}));
      rm.onclick = async () => {
        rm.disabled = true;
        const out = await post('/api/run-keys/remove', {name: k.name}).catch(e => ({error: String(e)}));
        if (out.error) { rm.disabled = false; notes.textContent = out.error; return; }
        notifySaved(T('Removed key {name}.', {name: k.name})); paint(out);
      };
      const ed = el('button', 'small ghost', T('Edit')); ed.type = 'button'; ed.dataset.part = 'run-key-edit';
      ed.setAttribute('aria-label', T('Edit key {name}', {name: k.name})); ed.setAttribute('aria-haspopup', 'dialog');
      ed.onclick = () => runKeyPop(k, paint);
      const acts = el('span', 'rk-acts'); acts.append(ed, rm);
      li.append(el('code', null, k.name), el('span', 'dim', runKeyWhere(k) + ' · ' + k.masked), acts);
      if (k.about) { const a = el('p', 'rk-about', k.about); a.dataset.part = 'run-key-for'; li.append(a); }
      if (k.common) { const w = el('p', 'rk-about warn-note', T('This value is short, or made of ordinary words, or a mail address. Haskap blanks out a key’s value in everything it gives agents and reviewers, so the same text in your code and results is blanked out for them too. A longer, random value avoids that.')); w.dataset.part = 'run-key-common'; li.append(w); }
      list.append(li);
    }
  };
  add.onclick = () => runKeyPop(null, paint);
  paint(await api('/api/run-keys').catch(e => ({error: String(e)})));
  return card;
}

// The pop-up that adds a key (k null) or changes key k: the name its code reads it by (fixed once
// saved), its value (a password field; left empty when changing, the saved one is kept: a value is
// never sent back), the service's addresses and what it is for. Save sends it and, once saved,
// closes and repaints the card's list (paint); what went wrong is said in the pop-up.
function runKeyPop(k, paint){
  const s = setPop(k ? T('Edit key {name}', {name: k.name}) : T('Add a key'), {part: 'run-key-pop', cls: 'rk-pop'});
  const input = (id, type, hint) => {
    const i = el('input'); i.type = type; i.autocomplete = type === 'password' ? 'new-password' : 'off'; i.spellcheck = false;
    i.dataset.part = id; if (hint) i.placeholder = hint; return i;
  };
  const name = input('run-key-name', 'text', 'OPENAI_API_KEY');
  const value = input('run-key-value', 'password', k ? T('Key value (leave empty to keep the saved one)') : '');
  const hosts = input('run-key-hosts', 'text', 'api.openai.com');
  const about = input('run-key-about', 'text', T('What it’s for, such as: deploys to Lambda, test account only'));
  about.maxLength = 300;
  if (k) { name.value = k.name; name.readOnly = true; hosts.value = (k.hosts || []).join(', '); about.value = k.about || ''; }
  const note = setStatus('run-key-pop-status'); note.classList.add('problem'); note.hidden = true;
  s.body.append(field('run-key-name-in', T('Name the code reads it by'), name), field('run-key-value-in', T('Key value'), value),
    field('run-key-hosts-in', T('Service address'), hosts), field('run-key-about-in', T('What it’s for'), about), note);
  const no = el('button', 'ghost', T('Cancel')); no.type = 'button'; no.onclick = s.close;
  const go = el('button', 'primary', T('Save')); go.type = 'button'; go.dataset.part = 'run-key-save';
  s.foot.replaceChildren(no, go);
  const save = async () => {
    go.disabled = true; note.hidden = true;
    const said = name.value.trim();
    const out = await post('/api/run-keys', {name: said, value: value.value, hosts: hosts.value, about: about.value}).catch(e => ({error: String(e)}));
    go.disabled = false;
    if (out.error) { note.textContent = out.error; note.hidden = false; return; }
    value.value = ''; s.close();
    notifySaved(T('Saved key {name}.', {name: said})); paint(out);
  };
  go.onclick = save;
  for (const i of [name, value, hosts, about]) i.onkeydown = e => { if (e.key === 'Enter' && !imeBusy(e)) { e.preventDefault(); save(); } };
  setTimeout(() => (k ? about : name).focus(), 0);
}

// The keys for runs on a plan's Start (page/plan.js): each one to tick for this run, none ticked
// at first; a key for an AI provider says, once ticked, that what the run's code spends on it is
// outside Haskap's spending cap. f: the start form (its run_keys and run_keys_why).
// Returns: {node, chosen()} (the names ticked), or null when no key is saved.
function runKeysPick(f){
  const keys = f.run_keys || [];
  if (!keys.length) return null;
  const node = el('fieldset', 'rk-pick plan-run-keys'); node.dataset.part = 'plan-run-keys';
  node.append(el('legend', null, T('Keys for this run')));
  const p = el('p', 'dim', f.run_keys_why || T('Tick the keys this run’s code may use. They are in its .env file while it runs, and its steps may reach their services.'));
  node.append(p);
  const boxes = [];
  const ai = el('p', 'warn-note'); ai.hidden = true; ai.dataset.part = 'plan-run-keys-ai';
  ai.textContent = T('An AI provider’s key: what the run’s code spends on it is billed to that key, outside Haskap’s spending cap and records. Haskap’s own agents still use your connected models.');
  const paint = () => { ai.hidden = !boxes.some(b => b.box.checked && b.key.ai); };
  for (const k of keys) {
    const lab = el('label'); lab.dataset.part = 'plan-run-key'; lab.dataset.key = k.name;
    const box = el('input'); box.type = 'checkbox'; box.disabled = !!f.run_keys_why; box.onchange = paint;
    const words = el('span', null, k.name + ' · ' + runKeyWhere(k));
    if (k.about) words.append(el('span', 'dim', k.about));
    lab.append(box, words);
    boxes.push({key: k, box}); node.append(lab);
  }
  node.append(ai);
  return {node, chosen: () => boxes.filter(b => b.box.checked).map(b => b.key.name)};
}
