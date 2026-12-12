// harness/ui/page/run_keys.js
// Purpose: Settings, Machines and keys: the Keys for runs card. API keys a run's own code calls a service
//   with (a data-collection script's AI key, a payment or map service the project uses), one list
//   for every run, as the Library is (harness.runtime.run_keys). Each key shows its name, the
//   service's addresses, what it is for and a masked tail, with Edit and Remove; Add a key asks
//   for the name its code reads it by, its value, the service's address and, in your words, what
//   it is for (Haskap's agents are told that with its name; Edit changes it, the address too,
//   keeping the saved value when Key value is left empty). A run is given the keys ticked at its
//   Start (page/plan.js runKeysPick); a key for a model provider is marked, since what the run's
//   code spends on it is outside Haskap's spending cap.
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
.rk-form{display:grid;gap:6px;margin-top:6px;max-width:520px}
.rk-form input{width:100%;box-sizing:border-box}
.rk-form .row{display:flex;gap:8px;flex-wrap:wrap}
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
  const form = el('div', 'rk-form'); form.hidden = true;
  const body = el('div', 'rk-body'); body.append(list, notes, add, form);
  card.append(body);
  // Draws the keys out (r.keys), or why they could not be read.
  const paint = r => {
    list.textContent = '';
    if (r.error) { notes.textContent = r.error; return; }
    if (!(r.keys || []).length) list.append(el('li', 'dim', T('No keys yet.')));
    for (const k of r.keys || []) {
      const li = el('li', 'rk-row'); li.dataset.part = 'run-key'; li.dataset.key = k.name;
      const rm = el('button', 'small ghost', T('Remove')); rm.type = 'button';
      rm.setAttribute('aria-label', T('Remove key {name}', {name: k.name}));
      rm.onclick = async () => {
        rm.disabled = true;
        const out = await post('/api/run-keys/remove', {name: k.name}).catch(e => ({error: String(e)}));
        if (out.error) { rm.disabled = false; notes.textContent = out.error; return; }
        notes.textContent = ''; notifySaved(T('Removed key {name}.', {name: k.name})); paint(out);
      };
      const ed = el('button', 'small ghost', T('Edit')); ed.type = 'button'; ed.dataset.part = 'run-key-edit';
      ed.setAttribute('aria-label', T('Edit key {name}', {name: k.name}));
      ed.onclick = () => open(k);
      const acts = el('span', 'rk-acts'); acts.append(ed, rm);
      li.append(el('code', null, k.name), el('span', 'dim', runKeyWhere(k) + ' · ' + k.masked), acts);
      if (k.about) { const a = el('p', 'rk-about', k.about); a.dataset.part = 'run-key-for'; li.append(a); }
      list.append(li);
    }
  };
  // The form to add one: name, value (never shown again) and the service's addresses.
  const field = (label, type, part, hint) => {
    const i = el('input'); i.type = type; i.autocomplete = 'off'; i.spellcheck = false; i.dataset.part = part;
    i.setAttribute('aria-label', label); i.placeholder = hint; return i;
  };
  const name = field(T('Name the code reads it by'), 'text', 'run-key-name', T('Name, such as OPENAI_API_KEY'));
  const value = field(T('Key value'), 'password', 'run-key-value', T('Key value'));
  const hosts = field(T('Service address'), 'text', 'run-key-hosts', T('Service address, such as api.openai.com'));
  const about = field(T('What it’s for'), 'text', 'run-key-about', T('What it’s for, such as: deploys to Lambda, test account only'));
  about.maxLength = 300;
  const save = el('button', 'primary small', T('Save')); save.type = 'button'; save.dataset.part = 'run-key-save';
  const cancel = el('button', 'small', T('Cancel')); cancel.type = 'button';
  const buttons = el('div', 'row'); buttons.append(save, cancel);
  form.append(name, value, hosts, about, buttons);
  // Opens the form: empty to add a key, or filled with key k's name, addresses and what it is for
  // (its value is never sent back: left empty, the saved one is kept).
  const open = k => {
    name.value = k ? k.name : ''; name.readOnly = !!k; hosts.value = k ? (k.hosts || []).join(', ') : '';
    about.value = k ? k.about || '' : ''; value.value = '';
    value.placeholder = k ? T('Key value (leave empty to keep the saved one)') : T('Key value');
    form.hidden = false; add.hidden = true; (k ? about : name).focus();
  };
  add.onclick = () => open(null);
  cancel.onclick = () => { form.hidden = true; add.hidden = false; value.value = ''; notes.textContent = ''; };
  save.onclick = async () => {
    save.disabled = true; notes.textContent = '';
    const said = name.value.trim();
    const out = await post('/api/run-keys', {name: said, value: value.value, hosts: hosts.value, about: about.value}).catch(e => ({error: String(e)}));
    save.disabled = false;
    if (out.error) { notes.textContent = out.error; return; }
    notifySaved(T('Saved key {name}.', {name: said}));
    name.value = value.value = hosts.value = about.value = ''; form.hidden = true; add.hidden = false; paint(out);
  };
  paint(await api('/api/run-keys').catch(e => ({error: String(e)})));
  return card;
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
