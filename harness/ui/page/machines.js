// harness/ui/page/machines.js
// Purpose: Settings, Machines: this PC and every machine added to Haskap (harness.machines),
//   each with its state, CPUs, memory, GPU (and its memory), disk and architecture, and Haskap's
//   share of it (its Incus project's limits, and what is free of them now); Add machine (an
//   existing machine by its SSH address, set up by Haskap with Ansible; or a new one, by a
//   cloud-init snippet to paste into
//   the cloud's own form, finished once it is up); Check now and Remove; this PC's per-run limits
//   for measurements and what it has for the agents' profiles. Pop-ups are centred dialogs over a
//   dimmed page (sheet()). Works at 390px wide, nothing scrolls sideways.
// Used by: index.html renderSettings (drawMachinesSettings).

const MACHINES_CSS = `
.mach-list{display:grid;gap:12px}
.mach-card{display:grid;gap:8px;min-width:0}
.mach-card .mach-facts{display:flex;flex-wrap:wrap;gap:5px 16px;color:var(--dim);font-size:12.5px}
.mach-card .mach-detail{margin:0;color:var(--dim);font-size:13px;overflow-wrap:anywhere}
.mach-card .mach-actions{display:flex;flex-wrap:wrap;gap:8px}
.mach-card .mach-error,.mach-dialog .mach-error{color:var(--st-failed);overflow-wrap:anywhere;margin:0}
.mach-card .mach-limits{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.mach-card label,.mach-dialog label{display:flex;flex-direction:column;gap:4px;font-size:12.5px;min-width:0}
.mach-card input,.mach-dialog input{min-width:0;width:100%;box-sizing:border-box}
.mach-card ul.caps{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:4px}
.mach-card ul.caps li.lack b{color:var(--st-warning,#9a5b00)}
.mach-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px}
.mach-head h3{margin:0;font-size:16px;overflow-wrap:anywhere}
.mach-dialog .mach-choice{display:grid;gap:10px}
.mach-dialog .mach-choice button{text-align:left;display:grid;gap:2px;padding:12px;white-space:normal}
.mach-dialog .mach-choice small{color:var(--dim);font-weight:400}
.mach-dialog .mach-fields{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:10px}
.mach-dialog pre.mach-snippet{max-height:40vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:11.5px;margin:0;padding:8px;border:1px solid var(--line);border-radius:8px}
.mach-dialog p{margin:0 0 8px}
@media(max-width:520px){.mach-card .mach-limits,.mach-dialog .mach-fields{grid-template-columns:1fr}}
`;
(() => { const s = document.createElement('style'); s.id = 'machines-css'; s.textContent = MACHINES_CSS; document.head.append(s); })();

const MACHINE_STATE = {ready: ['ok', 'Ready'], unreachable: ['bad', 'Not answering'],
  unchecked: ['', 'Not checked yet']};

// POSTs action for machine id ('' when adding one); returns the answer ({ok, ...}).
function machinePost(id, action, body){
  const path = id ? `/api/machines/${encodeURIComponent(id)}/${action}` : `/api/machines/${action}`;
  return post(path, body || {}).catch(e => ({ok: false, error: String(e.message || e)}));
}

// MiB in plain words: "8 GB", "7.5 GB".
function machineGb(mb){ const v = Number(mb) / 1024; return (Math.abs(v - Math.round(v)) < 0.05 ? Math.round(v) : v.toFixed(1)) + ' GB'; }

// One line of Haskap's share of machine m (its project's limits and what is free of them now), or ''.
function machineShare(m){
  const share = m.share || {}, free = m.free || {}, parts = [];
  if (share.memory_mb != null) parts.push(`${machineGb(share.memory_mb)} memory` + (free.memory_mb != null ? ` (${machineGb(free.memory_mb)} free now)` : ''));
  if (share.cpus != null) parts.push(`${share.cpus} CPUs`);
  if (share.disk_mb != null) parts.push(`${machineGb(share.disk_mb)} disk` + (free.disk_mb != null ? ` (${machineGb(free.disk_mb)} free now)` : ''));
  if (share.instances != null) parts.push(`${share.instances} steps at once`);
  if (parts.length) return "Haskap's share of it: " + parts.join(', ') + '.';
  return Object.keys(m.share || {}).length ? "Haskap's share of it: no limits beyond the machine's own." : '';
}

// One machine's card: its name and state, CPUs, memory, GPU, its address and last check, and Check
// now and Remove (This PC: its per-run limits and what it has for the agents' profiles).
function machineCard(m, data, redraw){
  const local = m.id === 'this-pc';
  const card = el('section', 'pcard mach-card'); card.id = 'machine-' + m.id; card.setAttribute('aria-label', m.label || m.id);
  const head = el('div', 'mach-head'); head.append(el('h3', null, m.label || m.id));
  const st = local ? ['ok', 'Ready'] : (MACHINE_STATE[m.state] || ['', 'Not checked yet']);
  head.append(el('span', 'chip ' + st[0], st[1])); card.append(head);
  const facts = el('div', 'mach-facts'); facts.dataset.part = 'machine-resources';
  if (m.cpus != null) facts.append(el('span', null, `${m.cpus} CPUs`));
  if (m.memory_mb != null) facts.append(el('span', null, `${machineGb(m.memory_mb)} memory`));
  facts.append(el('span', null, m.gpu_present ? `GPU: ${m.gpu}` + (m.gpu_memory_mb ? ` (${machineGb(m.gpu_memory_mb)})` : '') : m.gpu_present === false ? 'No GPU' : 'GPU not known'));
  if (m.disk_free_mb != null) facts.append(el('span', null, `${machineGb(m.disk_free_mb)} disk free`));
  else if (m.disk_mb != null) facts.append(el('span', null, `${machineGb(m.disk_mb)} disk`));
  if (m.arch) facts.append(el('span', null, m.arch));
  if (m.address) facts.append(el('span', null, m.address + (m.port && m.port !== 22 ? ':' + m.port : '')));
  if (m.os) facts.append(el('span', null, m.os));
  card.append(facts);
  // Haskap's share of it: what the machine's "haskap" project allows, and what is free of it now.
  const shareText = machineShare(m);
  if (shareText) { const p = el('p', 'mach-detail', shareText); p.dataset.part = 'machine-share'; card.append(p); }
  if (m.detail) card.append(el('p', 'mach-detail', m.detail));
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status');
  const actions = el('div', 'mach-actions');
  const button = (id, label, cls, run) => { const b = el('button', cls, label); b.type = 'button'; b.id = id; b.onclick = run; actions.append(b); return b; };
  if (local) {
    const limits = m.limits || {}; const form = el('div', 'mach-limits');
    for (const [key, label] of [['mem_mb', 'Memory MB'], ['cpu_s', 'CPU seconds'], ['timeout_s', 'Wall seconds']]) {
      const lab = el('label', null, label); const input = el('input'); input.type = 'number'; input.min = '1'; input.required = true;
      input.id = `machine-local-${key}`; input.value = limits[key] ?? ''; lab.append(input); form.append(lab);
    }
    card.append(el('p', 'mach-detail', 'Per-run limits for measurements on this PC.'), form);
    const save = button('machine-save-limits', 'Save limits', 'primary', async () => {
      save.disabled = true; error.textContent = '';
      const body = Object.fromEntries(['mem_mb', 'cpu_s', 'timeout_s'].map(k => [k, Number(document.getElementById(`machine-local-${k}`).value)]));
      const r = await machinePost('this-pc', 'limits', body); save.disabled = false;
      if (!r.ok) error.textContent = r.error || 'The limits were not saved.'; else redraw();
    });
    const uses = Object.entries(data.uses || {});
    if (uses.length) {
      const ul = el('ul', 'caps');
      for (const [cap, who] of uses) {
        const have = (m.capabilities || []).includes(cap);
        const li = el('li', have ? 'have' : 'lack'); li.id = 'cap-' + cap;
        li.append(el('b', null, cap + (have ? ': here' : ': missing')), el('span', 'dim', ' used by ' + who.join(', ')));
        if (!have && (m.setup || {})[cap]) li.append(el('div', 'dim', m.setup[cap]));
        ul.append(li);
      }
      card.append(ul);
    }
  } else {
    const check = button('machine-check-' + m.id, 'Check now', 'ghost', async () => {
      check.disabled = true; error.textContent = 'Checking…';
      const r = await machinePost(m.id, 'check'); check.disabled = false;
      if (!r.ok) error.textContent = r.error; else redraw();
    });
    button('machine-remove-' + m.id, 'Remove', 'ghost', () => confirmRemoveMachine(m, redraw));
  }
  card.append(actions, error);
  return card;
}

// Asks before removing machine m (a centred dialog); removes it on yes.
function confirmRemoveMachine(m, redraw){
  const s = sheet('Remove ' + (m.label || m.id) + '?', 'mach-dialog');
  s.body.append(el('p', null, 'Haskap stops placing steps there and forgets its address. Nothing on the machine is deleted.'));
  const error = el('p', 'mach-error'); s.body.append(error);
  const no = el('button', 'ghost', 'Keep it'); no.type = 'button'; no.onclick = s.close;
  const yes = el('button', 'primary', 'Remove'); yes.type = 'button'; yes.id = 'machine-remove-yes';
  yes.onclick = async () => { yes.disabled = true; const r = await machinePost(m.id, 'remove');
    if (!r.ok) { yes.disabled = false; error.textContent = r.error; return; }
    s.body.replaceChildren(el('p', null, r.said || 'Removed.'));
    s.foot.replaceChildren(); const done = el('button', 'primary', 'Done'); done.type = 'button';
    done.onclick = () => { s.close(); redraw(); }; s.foot.append(done); done.focus(); };
  s.foot.append(no, yes);
}

// A labelled input in a dialog; returns [label, input].
function machineField(id, label, value, type){
  const lab = el('label', null, label); const input = el('input'); input.id = id; input.type = type || 'text';
  input.value = value ?? ''; input.autocomplete = 'off'; input.spellcheck = false; lab.append(input); return [lab, input];
}

// Add machine: a centred dialog with the two ways in.
function addMachineDialog(redraw){
  const s = sheet('Add a machine', 'mach-dialog');
  s.body.append(el('p', null, 'Haskap runs steps on another computer in Incus instances there, with the same controls as on this PC. It reaches the machine through SSH with your own SSH agent; it never stores a private key or any cloud sign-in.'));
  const choice = el('div', 'mach-choice');
  const pick = (id, title, words, go) => { const b = el('button', 'ghost'); b.type = 'button'; b.id = id;
    b.append(el('b', null, title), el('small', null, words)); b.onclick = go; choice.append(b); };
  pick('machine-add-existing', 'A machine I can already log in to', 'Give its SSH address. Haskap sets Incus up on it with Ansible and adds it.', () => { s.close(); existingMachineDialog(redraw); });
  pick('machine-add-new', 'A new machine I am about to create', 'Haskap gives you a setup snippet to paste into your cloud’s user-data field. You create the machine yourself.', () => { s.close(); newMachineDialog(redraw); });
  s.body.append(choice);
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close; s.foot.append(cancel);
}

// An existing machine: its name, SSH user, address and port; Haskap pins the key the person's SSH
// already accepted, sets it up and adds it.
function existingMachineDialog(redraw){
  const s = sheet('Add a machine you can log in to', 'mach-dialog');
  s.body.append(el('p', null, 'Log in to it with ssh once yourself first, so your SSH knows its key; Haskap uses that key. Your user there needs sudo to install Incus.'));
  const [a, label] = machineField('machine-label', 'Name (shown here)', '');
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('machine-host', 'Address (name or IP)', '');
  const [c, port] = machineField('machine-port', 'SSH port', '22', 'number');
  const [d, user] = machineField('machine-user', 'User name there', '');
  grid.append(b, c); s.body.append(a, grid, d);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
  const go = el('button', 'primary', 'Set it up and add it'); go.type = 'button'; go.id = 'machine-existing-go';
  go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
    error.textContent = 'Setting it up. Installing Incus can take several minutes…';
    const r = await machinePost('', 'add-existing', {label: label.value, host: host.value.trim(), port: Number(port.value), user: user.value.trim()});
    s.wrap.classList.remove('locked'); go.disabled = false;
    if (!r.ok) { error.textContent = r.error; return; }
    s.close(); redraw(); };
  s.foot.append(cancel, go);
}

// A new machine: the cloud-init snippet (copy it into the cloud's form), then its address once it
// is up, to finish adding it.
async function newMachineDialog(redraw){
  const s = sheet('Add a new machine', 'mach-dialog');
  const [a, label] = machineField('machine-new-label', 'Name (shown here)', '');
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status');
  const make = el('button', 'primary', 'Make the setup snippet'); make.type = 'button'; make.id = 'machine-new-make';
  s.body.append(el('p', null, 'Choose Debian 13 or Ubuntu 24.04 or later when you create it. The snippet installs Incus on its first boot and lets the SSH keys in your agent log in as “haskap”.'), a, error);
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
  s.foot.append(cancel, make);
  make.onclick = async () => { make.disabled = true; error.textContent = '';
    const r = await machinePost('', 'new', {label: label.value});
    make.disabled = false;
    if (!r.ok) { error.textContent = r.error; return; }
    s.close(); finishMachineDialog(r, label.value, redraw); };
}

// Shows join r's snippet and asks for the new machine's address to finish adding it.
function finishMachineDialog(r, name, redraw){
  const s = sheet('Paste this when you create the machine', 'mach-dialog');
  s.body.append(el('p', null, 'Paste it into your cloud’s user-data (cloud-init) field. It works once, within 7 days.'));
  const pre = el('pre', 'mach-snippet', r['user-data']); pre.id = 'machine-snippet'; pre.tabIndex = 0;
  s.body.append(pre);
  const row = el('div', 'mach-actions'); row.append(copyBtn(r['user-data'], 'Copy the snippet')); s.body.append(row);
  s.body.append(el('p', null, 'When it is up, log in once yourself (ssh ' + (r.user || 'haskap') + '@its-address) to accept its key, then give its address here.'));
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('machine-finish-host', 'Its address', '');
  const [c, port] = machineField('machine-finish-port', 'SSH port', '22', 'number');
  grid.append(b, c); s.body.append(grid);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  const later = el('button', 'ghost', 'Finish later'); later.type = 'button'; later.onclick = () => { s.close(); redraw(); };
  const go = el('button', 'primary', 'Finish adding it'); go.type = 'button'; go.id = 'machine-finish-go';
  go.onclick = async () => { go.disabled = true; error.textContent = 'Checking the machine…';
    const out = await machinePost('', 'finish', {join: r.join, label: name, user: r.user || 'haskap', host: host.value.trim(), port: Number(port.value)});
    go.disabled = false;
    if (!out.ok) { error.textContent = out.error; return; }
    s.close(); redraw(); };
  s.foot.append(later, go);
}

// A machine still waiting to join (its snippet was made): finish adding it, or cancel.
function pendingCard(j, redraw){
  const card = el('section', 'pcard mach-card'); card.id = 'join-' + j.id;
  const head = el('div', 'mach-head'); head.append(el('h3', null, j.label || 'A new machine'), el('span', 'chip warn', 'Waiting to join'));
  card.append(head, el('p', 'mach-detail', 'Its setup snippet was made. Once the machine is up, finish adding it.'));
  const actions = el('div', 'mach-actions'); const error = el('p', 'mach-error');
  const fin = el('button', 'primary', 'Finish adding it'); fin.type = 'button'; fin.id = 'join-finish-' + j.id;
  fin.onclick = () => finishJoinDialog(j, redraw);
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.id = 'join-cancel-' + j.id;
  cancel.onclick = async () => { const r = await machinePost('', 'cancel', {join: j.id}); if (!r.ok) error.textContent = r.error; else redraw(); };
  actions.append(fin, cancel); card.append(actions, error);
  return card;
}

// Finishing a pending join: its address (the snippet is not shown again).
function finishJoinDialog(j, redraw){
  const s = sheet('Finish adding ' + (j.label || 'the new machine'), 'mach-dialog');
  s.body.append(el('p', null, 'Log in to it once yourself (ssh haskap@its-address) to accept its key, then give its address.'));
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('join-host', 'Its address', '');
  const [c, port] = machineField('join-port', 'SSH port', '22', 'number');
  grid.append(b, c); s.body.append(grid);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
  const go = el('button', 'primary', 'Finish adding it'); go.type = 'button'; go.id = 'join-go';
  go.onclick = async () => { go.disabled = true; error.textContent = 'Checking the machine…';
    const out = await machinePost('', 'finish', {join: j.id, label: j.label, user: 'haskap', host: host.value.trim(), port: Number(port.value)});
    go.disabled = false;
    if (!out.ok) { error.textContent = out.error; return; }
    s.close(); redraw(); };
  s.foot.append(cancel, go);
}

// Settings, Machines (GET /api/machines).
async function drawMachinesSettings(page, mine){
  const data = await api('/api/machines').catch(e => ({error: String(e)}));
  if (mine !== renderSeq) return;
  if (data.error) { page.append(el('div', 'problem', 'Could not load the machines: ' + data.error)); return; }
  const redraw = () => { if (view.kind === 'settings' && view.id === 'running') render(); };
  page.append(el('p', 'pnote', 'Steps run on this PC unless you place them on a machine. On a machine, each step runs in an Incus instance of its own with the same controls, and its results come back here, checked.'));
  const list = el('div', 'mach-list'); list.id = 'machines'; page.append(list);
  for (const m of data.machines || []) list.append(machineCard(m, data, redraw));
  for (const j of data.joins || []) list.append(pendingCard(j, redraw));
  const add = el('button', 'primary', 'Add machine'); add.type = 'button'; add.id = 'machine-add';
  add.onclick = () => addMachineDialog(redraw);
  const row = el('div', 'mach-actions'); row.append(add); page.append(row);
}
