// harness/ui/page/machines.js
// Purpose: Settings, Machines: one row per machine (this PC first, then each machine added to
//   Haskap, harness.machines) with its CPUs, memory, GPU and free disk; Details opens a pop-up with
//   its full facts (harness.machines.inventory's reading: architecture, GPU memory, disk, and
//   Haskap's share of it, the "haskap" Incus project's limits with what is free of them now) and,
//   for a machine added, Check now and Remove. Add machine opens a guide asking two things: where
//   it is (a computer reached over SSH, or a new VM or server: a one-time setup snippet to paste
//   into its cloud-init, then its address) and how steps are kept apart there (Incus, set up by
//   Haskap with Ansible and recommended, or Haskap's lighter bubblewrap sandbox without Incus;
//   container-style rentals said to be unsupported), then what Haskap checks and the join flow.
//   "Open map" shows them all and what runs where now in a pop-up (page/machine_map.js). The computers the
//   person's own SSH settings name are one folded line under them, each with an Add that opens the guide
//   filled in; the map has the same list.
//   Then the Safety checks switch and "When you approve, open a pull request" (page/run_cards.js).
// Used by: index.html renderSettings (drawMachinesSettings), page/machine_map.js (machineDetails, foundMachines,
//   foundMachineList); reads GET /api/machines and /api/machines/found (harness.machines.ssh_config) and changes
//   machines with POST /api/machines/... (harness.ui.machines_routes). Works at 390px wide.

const MACHINES_CSS = `
.mach-dialog .mach-error{color:var(--st-failed);overflow-wrap:anywhere;margin:0}
.mach-dialog .mach-error:empty{display:none}
.mach-dialog label{display:flex;flex-direction:column;gap:4px;font-size:12.5px;min-width:0}
.mach-dialog fieldset{border:0;margin:0;padding:0;min-width:0}
.mach-dialog legend{padding:0;margin-bottom:8px;font-size:13px;font-weight:600;color:var(--dim)}
.mach-where{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.mach-dialog label.mach-card{border:1px solid var(--line);border-radius:min(12px,var(--r-cap));padding:14px;gap:6px;cursor:pointer;font-size:14.5px;font-weight:600}
.mach-dialog label.mach-card:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.mach-dialog label.mach-card:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:2px}
.mach-dialog .mach-card input{position:absolute;opacity:0;width:1px;height:1px;pointer-events:none}
.mach-card span{font-size:12.5px;font-weight:400;color:var(--dim);line-height:1.4}
.mach-iso{display:grid;gap:10px}
.mach-dialog label.mach-opt{flex-direction:row;align-items:flex-start;gap:10px;font-size:13.5px;cursor:pointer}
.mach-dialog .mach-opt input{width:auto;margin:3px 0 0;flex:none}
.mach-opt small{display:block;color:var(--dim);font-size:12.5px;margin-top:2px;line-height:1.4}
.mach-opt .set-tag{margin-inline-start:6px}
.mach-dialog input{min-width:0;width:100%;box-sizing:border-box}
.mach-dialog .mach-fields{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:10px}
.mach-dialog pre.mach-snippet{max-height:40vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:11.5px;margin:0;padding:8px;border:1px solid var(--line);border-radius:min(8px,var(--r-cap))}
.mach-dialog p{margin:0}
.mach-limits input{width:64px}
.mach-found{list-style:none;margin:0;padding:0}
.mach-found li{display:flex;align-items:center;gap:12px;padding:8px 0;border-top:1px solid var(--line-soft)}
.mach-found li:first-child{border-top:0}
.mach-found span{flex:1;min-width:0;overflow-wrap:anywhere} .mach-found small{display:block;color:var(--dim);font-size:12.5px;margin-top:2px}
@media(max-width:520px){.mach-dialog .mach-fields{grid-template-columns:1fr}}
@media(max-width:420px){.mach-where{grid-template-columns:1fr}}
`;
(() => { const s = document.createElement('style'); s.id = 'machines-css'; s.textContent = MACHINES_CSS; document.head.append(s); })();

const MACHINE_STATE = {ready: ['ok', T('Ready')], unreachable: ['bad', T('Not answering')],
  unchecked: ['', T('Not checked yet')]};

// POSTs action for machine id ('' when adding one); returns the answer ({ok, ...}).
function machinePost(id, action, body){
  const path = id ? `/api/machines/${encodeURIComponent(id)}/${action}` : `/api/machines/${action}`;
  return post(path, body || {}).catch(e => ({ok: false, error: String(e.message || e)}));
}

// MiB in plain words: "8 GB", "7.5 GB".
function machineGb(mb){ const v = Number(mb) / 1024; return (Math.abs(v - Math.round(v)) < 0.05 ? Math.round(v) : v.toFixed(1)) + ' GB'; }

// Machine m's GPU in words ("RTX 4090 · 24 GB", "AMD Strix Halo, which steps cannot use", "no GPU", "GPU not known").
function machineGpu(m){
  if (m.gpu_present) {
    const name = m.gpu && !['available', 'unknown'].includes(m.gpu) ? m.gpu : 'GPU';
    if (m.gpu_for_steps === false) return T('{gpu}, which steps cannot use', {gpu: name});
    return name + (m.gpu_memory_mb ? ' · ' + machineGb(m.gpu_memory_mb) : '');
  }
  return m.gpu_present === false ? T('no GPU') : T('GPU not known');
}

// One line of machine m's resources: CPUs, memory, GPU and free disk.
function machineLine(m){
  const parts = [];
  if (m.cpus != null) parts.push(T('{n} CPUs', {n: m.cpus}));
  if (m.memory_mb != null) parts.push(T('{size} memory', {size: machineGb(m.memory_mb)}));
  parts.push(machineGpu(m));
  if (m.disk_free_mb != null) parts.push(T('{size} free', {size: machineGb(m.disk_free_mb)}));
  else if (m.disk_mb != null) parts.push(T('{size} disk', {size: machineGb(m.disk_mb)}));
  return parts.join(' · ');
}

// Haskap's share of machine m (its project's limits and what is free of them now), as words for
// one fact: "6 (Haskap may use 4)".
function machineShareOf(m, key, words){
  const share = (m.share || {})[key], free = (m.free || {})[key];
  if (share == null) return '';
  return ' ' + (free != null ? T('(Haskap may use {share}, {free} free now)', {share: words(share), free: words(free)})
    : T('(Haskap may use {share})', {share: words(share)}));
}

// One machine's row: its state dot, name, resources, state tag and Details.
function machineRow(m, data, redraw){
  const local = m.id === 'this-pc';
  const st = local ? ['ok', T('Ready')] : (MACHINE_STATE[m.state] || ['', T('Not checked yet')]);
  const name = el('p', 'set-t'); name.append(m.label || m.id);
  if (!local) name.append(el('span', 'set-d', ' · ' + (m.os ? T('computer over SSH') : T('machine'))));
  const facts = el('span'); facts.dataset.part = 'machine-resources'; facts.textContent = machineLine(m);
  const det = setLink(T('Details')); det.id = 'machine-details-' + m.id; det.setAttribute('aria-haspopup', 'dialog');
  det.setAttribute('aria-label', T('Details of {name}', {name: m.label || m.id}));
  det.onclick = () => machineDetails(m, redraw);
  const row = setRow(name, facts, setTag(st[1], st[0] === 'ok' ? 'ok' : st[0] === 'bad' ? 'warn' : ''), det);
  row.prepend(setDot(st[0] === 'ok' ? 'on' : st[0] === 'bad' ? 'bad' : ''));
  row.id = 'machine-' + m.id; row.dataset.part = 'machine'; row.setAttribute('aria-label', m.label || m.id);
  return row;
}

// The Details pop-up of machine m: every fact Haskap read of it, Haskap's share, its last check;
// for a machine added, Remove and Check now.
function machineDetails(m, redraw){
  const local = m.id === 'this-pc';
  const s = setPop(m.label || m.id, {part: 'machine-details', cls: 'mach-dialog'});
  const g = v => machineGb(v), n = v => String(v);
  const used = m.used || {}, share = m.share || {};
  const instances = share.instances != null ? (used.instances != null ? T('{n} running · at most {max}', {n: used.instances, max: share.instances})
      : T('at most {max}', {max: share.instances}))
    : used.instances != null ? T('{n} running', {n: used.instances}) : '';
  s.body.append(setFacts([
    [T('Kind'), local ? T('This PC') + (m.arch ? ' · ' + m.arch : '') : (m.os ? m.os + ' · ' : '') + (m.arch || '') + (m.machine_kind === 'ssh' ? ' · ' + T('without Incus') : '')],
    [T('Address'), local ? '' : (m.address || '') + (m.port && m.port !== 22 ? ':' + m.port : '')],
    [T('CPUs'), m.cpus != null ? m.cpus + machineShareOf(m, 'cpus', n) : ''],
    [T('Memory'), m.memory_mb != null ? g(m.memory_mb) + machineShareOf(m, 'memory_mb', g) : ''],
    ['GPU', m.gpu_present === false ? T('None') : machineGpu(m)],
    [T('Free disk'), m.disk_free_mb != null ? g(m.disk_free_mb) : ''],
    [T('Disk'), m.disk_mb != null ? g(m.disk_mb) + machineShareOf(m, 'disk_mb', g) : ''],
    [T('Instances'), instances],
    ['Incus', local ? (m.incus ? T('Installed') : T('Not installed (./setup.sh installs it)')) : ''],
    [T('Checked'), m.checked ? recorded(m.checked) : local ? '' : T('Not yet')]]));
  if (m.detail) s.body.append(el('p', 'dim', m.detail));
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  if (!local) {
    const rm = el('button', 'danger', T('Remove')); rm.type = 'button'; rm.id = 'machine-remove-' + m.id;
    rm.onclick = () => { s.close(); confirmRemoveMachine(m, redraw); };
    const check = el('button', null, T('Check now')); check.type = 'button'; check.id = 'machine-check-' + m.id;
    check.onclick = async () => {
      check.disabled = true; uiSay(error, T('Checking…'));
      const r = await machinePost(m.id, 'check'); check.disabled = false;
      if (!r.ok) error.textContent = r.error; else { s.close(); redraw(); }
    };
    s.foot.append(rm, check);
  }
  const done = el('button', 'primary', T('Done')); done.type = 'button'; done.onclick = s.close; s.foot.append(done);
}

// Asks before removing machine m (a centred dialog); removes it on yes.
function confirmRemoveMachine(m, redraw){
  const s = sheet(T('Remove {name}?', {name: m.label || m.id}), 'mach-dialog');
  s.body.append(el('p', null, T('Haskap stops placing steps there and forgets its address. Nothing on the machine is deleted.')));
  const error = el('p', 'mach-error'); s.body.append(error);
  const no = el('button', 'ghost', T('Keep it')); no.type = 'button'; no.onclick = s.close;
  const yes = el('button', 'primary', T('Remove')); yes.type = 'button'; yes.id = 'machine-remove-yes';
  yes.onclick = async () => { yes.disabled = true; const r = await machinePost(m.id, 'remove');
    if (!r.ok) { yes.disabled = false; error.textContent = r.error; return; }
    s.body.replaceChildren(el('p', null, r.said || T('Removed.')));
    s.foot.replaceChildren(); const done = el('button', 'primary', T('Done')); done.type = 'button';
    done.onclick = () => { s.close(); redraw(); }; s.foot.append(done); done.focus(); };
  s.foot.append(no, yes);
}

// A labelled input in a dialog; returns [label, input].
function machineField(id, label, value, type){
  const lab = el('label', null, label); const input = el('input'); input.id = id; input.type = type || 'text';
  input.value = value ?? ''; input.autocomplete = 'off'; input.spellcheck = false; lab.append(input); return [lab, input];
}

// What every kind says of container-style rentals (harness.machines.ssh_machine.RENTALS).
function machineRentals(){
  return el('p', 'dim', T('Not supported: container-style GPU rentals (RunPod pods, Vast.ai, Modal and the like). They give a Docker container, not a machine: no systemd, and usually no user namespaces for the sandbox. Rent a VM or a bare-metal machine instead.'));
}

// Add machine: one guide asking where the machine is (a computer reached over SSH, or a new VM or
// server) and how steps are kept apart there (Incus, recommended, or the lighter sandbox without
// it); the two answers make one of four kinds (ssh, new, bare, newbare), each with its steps, what
// Haskap needs, what it checks, and its button. from: the computer of the person's SSH settings it is
// opened for ({name, user, host, port}, foundMachines), filled in where a computer they can log in to is asked for.
function addMachineDialog(redraw, from = {}){
  const s = setPop(T('Add a machine'), {part: 'machine-add', cls: 'mach-dialog'});
  const choice = (cls, legend) => { const f = el('fieldset', cls); f.append(el('legend', null, legend)); return f; };
  const radio = (name, id, on) => { const r = el('input'); r.type = 'radio'; r.name = name; r.id = id; r.checked = on;
    r.onchange = () => draw(); return r; };
  // Where it is: two cards, each a radio with its one line.
  const where = choice('mach-where-set', T('Where is it?')), cards = el('div', 'mach-where'); where.append(cards);
  const card = (id, title, line, on) => { const lab = el('label', 'mach-card'); const r = radio('machine-where', id, on);
    lab.append(r, title, el('span', null, line)); cards.append(lab); return r; };
  const there = card('machine-kind-ssh', T('A computer I can SSH into'), T('A server, desktop or VM that is already running.'), true);
  card('machine-kind-new', T('A new VM or server'), T('Haskap makes a setup snippet to paste when you create it.'), false);
  // How steps are kept apart there: Incus (recommended) or the lighter sandbox.
  const iso = choice('mach-iso', T('How steps are kept apart there'));
  const opt = (id, title, line, tag, on) => { const lab = el('label', 'mach-opt'); const r = radio('machine-iso', id, on);
    const words = el('span', null, title); if (tag) words.append(setTag(tag, 'ok')); words.append(el('small', null, line));
    lab.append(r, words); iso.append(lab); return r; };
  const incus = opt('machine-iso-incus', 'Incus', T('Each step in a container of its own. Haskap installs Incus.'), T('Recommended'), true);
  opt('machine-iso-bare', T('Lighter sandbox, without Incus'), T('For a machine where you can’t or don’t want to install Incus: each step runs in Haskap’s bubblewrap sandbox as a user of its own.'), '', false);
  const pane = el('div'); pane.style.display = 'grid'; pane.style.gap = '12px';
  s.body.append(where, iso, el('p', 'dim', T('Results come back here and are checked. Haskap reaches it through SSH with your own SSH agent; it never stores a private key or a cloud sign-in.')), pane);
  const draw = () => {
    const kind = there.checked ? (incus.checked ? 'ssh' : 'bare') : (incus.checked ? 'new' : 'newbare');
    pane.replaceChildren(); s.foot.replaceChildren();
    const error = el('p', 'mach-error'); error.setAttribute('role', 'status');
    const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
    if (kind === 'bare') {
      pane.append(setSteps([T('Log in to it with ssh once yourself, so your SSH knows its key; Haskap uses that key.'),
        T('Your user there needs sudo: Haskap installs bubblewrap with Ansible and makes the user steps run as (haskap-steps), which your SSH agent’s keys log in as.'),
        T('Give its address below. Haskap checks that a sandbox starts there before adding it.')]));
      const [a, label] = machineField('machine-bare-label', T('Name (shown here)'), from.name);
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-bare-host', T('Address (name or IP)'), from.host);
      const [c, port] = machineField('machine-bare-port', T('SSH port'), from.port || '22', 'number');
      const [d, user] = machineField('machine-bare-user', T('User name there'), from.user);
      grid.append(b, c);
      pane.append(a, grid, d, el('p', 'dim', T('Checks: it answers over SSH with the key your SSH already accepted, it runs Debian or Ubuntu with systemd, bubblewrap starts a sandbox there, and a step can be held to a memory limit.')),
        machineRentals(), error);
      const go = el('button', 'primary', T('Set it up and add it')); go.type = 'button'; go.id = 'machine-bare-go';
      go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
        uiSay(error, T('Setting it up. Installing bubblewrap can take a minute…'));
        const r = await machinePost('', 'add-ssh', {label: label.value, host: host.value.trim(), port: Number(port.value), user: user.value.trim()});
        s.wrap.classList.remove('locked'); go.disabled = false;
        if (!r.ok) { error.textContent = r.error; return; }
        s.close(); redraw(); };
      s.foot.append(cancel, go);
      return;
    }
    if (kind === 'newbare') {
      pane.append(setSteps([T('Make the setup snippet here. It holds only your public keys, so it can be used again.'),
        T('Create the machine (a VM or bare-metal machine with Debian 13 or Ubuntu 24.04 or later, booted by systemd), pasting the snippet into its user-data (cloud-init) field. On first boot it installs bubblewrap and makes the user steps run as (haskap-steps), which your SSH agent’s keys log in as.'),
        T('When it is up, log in once yourself (ssh haskap-steps@its-address) to accept its key, then give its address below.')]));
      const [a, label] = machineField('machine-newbare-label', T('Name (shown here)'), '');
      pane.append(a, machineRentals(), error);
      const snippet = el('div');
      const make = el('button', 'primary', T('Make the setup snippet')); make.type = 'button'; make.id = 'machine-newbare-make';
      make.onclick = async () => { make.disabled = true; error.textContent = '';
        const r = await machinePost('', 'new-ssh', {label: label.value});
        make.disabled = false;
        if (!r.ok) { error.textContent = r.error; return; }
        const pre = el('pre', 'mach-snippet', r['user-data']); pre.id = 'machine-snippet'; pre.tabIndex = 0;
        snippet.replaceChildren(el('p', null, T('Paste this into your cloud’s user-data (cloud-init) field.')), pre, copyBtn(r['user-data'], T('Copy the snippet'))); };
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-newbare-host', T('Its address, once it is up'), '');
      const [c, port] = machineField('machine-newbare-port', T('SSH port'), '22', 'number');
      grid.append(b, c);
      pane.append(make, snippet, grid);
      const go = el('button', 'primary', T('Add it')); go.type = 'button'; go.id = 'machine-newbare-go';
      go.onclick = async () => { go.disabled = true; uiSay(error, T('Checking the machine…'));
        const r = await machinePost('', 'add-prepared', {label: label.value, host: host.value.trim(), port: Number(port.value)});
        go.disabled = false;
        if (!r.ok) { error.textContent = r.error; return; }
        s.close(); redraw(); };
      s.foot.append(cancel, go);
      return;
    }
    if (kind === 'ssh') {
      pane.append(setSteps([T('Log in to it with ssh once yourself, so your SSH knows its key; Haskap uses that key.'),
        T('Your user there needs sudo: Haskap installs Incus with Ansible.'), T('Give its address below. Haskap reads its CPUs, memory, GPUs and free disk, and sets a share for Haskap.')]));
      const [a, label] = machineField('machine-label', T('Name (shown here)'), from.name);
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-host', T('Address (name or IP)'), from.host);
      const [c, port] = machineField('machine-port', T('SSH port'), from.port || '22', 'number');
      const [d, user] = machineField('machine-user', T('User name there'), from.user);
      grid.append(b, c); pane.append(a, grid, d, el('p', 'dim', T('Checks: it answers over SSH with the key your SSH already accepted, it runs Debian 13 or Ubuntu 24.04 or later, and Incus works there.')), machineRentals(), error);
      const go = el('button', 'primary', T('Set it up and add it')); go.type = 'button'; go.id = 'machine-existing-go';
      go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
        uiSay(error, T('Setting it up. Installing Incus can take several minutes…'));
        const r = await machinePost('', 'add-existing', {label: label.value, host: host.value.trim(), port: Number(port.value), user: user.value.trim()});
        s.wrap.classList.remove('locked'); go.disabled = false;
        if (!r.ok) { error.textContent = r.error; return; }
        s.close(); redraw(); };
      s.foot.append(cancel, go);
      return;
    }
    pane.append(setSteps([T('Make the setup snippet here (it works once, within 7 days).'), T('Create the machine with Debian 13 or Ubuntu 24.04 or later, pasting the snippet into its user-data (cloud-init) field. It installs Incus on first boot.'),
      T('When it is up, log in once (ssh haskap@its-address) to accept its key, then give its address here.')]));
    const [a, label] = machineField('machine-new-label', T('Name (shown here)'), '');
    pane.append(a, machineRentals(), error);
    const make = el('button', 'primary', T('Make the setup snippet')); make.type = 'button'; make.id = 'machine-new-make';
    make.onclick = async () => { make.disabled = true; error.textContent = '';
      const r = await machinePost('', 'new', {label: label.value});
      make.disabled = false;
      if (!r.ok) { error.textContent = r.error; return; }
      finishMachinePane(s, pane, r, label.value, redraw); };
    s.foot.append(cancel, make);
  };
  draw();
}

// The new machine's snippet (copy it into the cloud's form), then its address once it is up, to
// finish adding it; in pop-up s, in place of what pane showed.
function finishMachinePane(s, pane, r, name, redraw){
  pane.replaceChildren(); s.foot.replaceChildren();
  pane.append(el('p', null, T('Paste this into your cloud’s user-data (cloud-init) field. It works once, within 7 days.')));
  const pre = el('pre', 'mach-snippet', r['user-data']); pre.id = 'machine-snippet'; pre.tabIndex = 0;
  pane.append(pre, copyBtn(r['user-data'], T('Copy the snippet')));
  pane.append(el('p', null, T('When it is up, log in once yourself (ssh {user}@its-address) to accept its key, then give its address here.', {user: r.user || 'haskap'})));
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('machine-finish-host', T('Its address'), '');
  const [c, port] = machineField('machine-finish-port', T('SSH port'), '22', 'number');
  grid.append(b, c); pane.append(grid);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); pane.append(error);
  const later = el('button', 'ghost', T('Finish later')); later.type = 'button'; later.onclick = () => { s.close(); redraw(); };
  const go = el('button', 'primary', T('Finish adding it')); go.type = 'button'; go.id = 'machine-finish-go';
  go.onclick = async () => { go.disabled = true; uiSay(error, T('Checking the machine…'));
    const out = await machinePost('', 'finish', {join: r.join, label: name, user: r.user || 'haskap', host: host.value.trim(), port: Number(port.value)});
    go.disabled = false;
    if (!out.ok) { error.textContent = out.error; return; }
    s.close(); redraw(); };
  s.foot.append(later, go);
}

// A machine still waiting to join (its snippet was made): finish adding it, or cancel.
function pendingRow(j, redraw){
  const error = el('p', 'problem'); error.hidden = true;
  const fin = el('button', null, T('Finish adding it')); fin.type = 'button'; fin.id = 'join-finish-' + j.id;
  fin.onclick = () => finishJoinDialog(j, redraw);
  const cancel = setLink(T('Cancel')); cancel.id = 'join-cancel-' + j.id;
  cancel.onclick = async () => { const r = await machinePost('', 'cancel', {join: j.id}); if (!r.ok) { error.textContent = r.error; error.hidden = false; } else redraw(); };
  const row = setRow(j.label || T('A new machine'), T('Its setup snippet was made. Once the machine is up, finish adding it.'), setTag(T('Waiting to join'), 'warn'), fin, cancel, error);
  row.prepend(setDot('warn')); row.id = 'join-' + j.id;
  return row;
}

// Finishing a pending join: its address (the snippet is not shown again).
function finishJoinDialog(j, redraw){
  const s = setPop(j.label ? T('Finish adding {name}', {name: j.label}) : T('Finish adding the new machine'), {cls: 'mach-dialog'});
  s.body.append(el('p', null, T('Log in to it once yourself (ssh haskap@its-address) to accept its key, then give its address.')));
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('join-host', T('Its address'), '');
  const [c, port] = machineField('join-port', T('SSH port'), '22', 'number');
  grid.append(b, c); s.body.append(grid);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
  const go = el('button', 'primary', T('Finish adding it')); go.type = 'button'; go.id = 'join-go';
  go.onclick = async () => { go.disabled = true; uiSay(error, T('Checking the machine…'));
    const out = await machinePost('', 'finish', {join: j.id, label: j.label, user: 'haskap', host: host.value.trim(), port: Number(port.value)});
    go.disabled = false;
    if (!out.ok) { error.textContent = out.error; return; }
    s.close(); redraw(); };
  s.foot.append(cancel, go);
}

// This Mac's Linux VM (the Mac app; harness.machines.local_vm), or on a Linux PC with KVM this
// PC's (harness.machines.kvm_vm, its own id and words from the server): one card with its state,
// Set up (after a confirmation that says what is downloaded), Stop and Remove, and its memory
// and CPU cores: two fields that show this computer's default and range, saved when one changes
// (POST /api/machines/<its id>/settings) and applied the next time the VM starts.
function linuxVmBytes(n){ const mb = Number(n) / 1048576; return mb >= 1024 ? (mb / 1024).toFixed(1) + ' GB' : Math.round(mb) + ' MB'; }
function linuxVmCard(vm, redraw){
  const id = vm.id || 'mac-linux-vm', where = vm.where || T('this Mac');
  const card = setCard(vm.label || T("This Mac's Linux VM"), vm.about || T('Entries that need Linux run in a small Linux VM on this Mac. It starts when a step needs it and stops on its own.'), 'linux-vm');
  const tones = {running: ['on', T('Running'), 'ok'], stopped: ['on', T('Ready'), 'ok'], 'setting-up': ['', T('Setting up'), ''], failed: ['bad', T('Stopped'), 'warn'], absent: ['', T('Not set up'), ''], unavailable: ['', T('Not available'), '']};
  const tone = tones[vm.state] || ['', vm.state, ''];
  const status = setStatus('linux-vm-status');
  const act = async (action, body) => { uiSay(status, T('Working…')); const r = await machinePost(id, action, body);
    if (!r.ok) { status.textContent = r.error || T('That did not work.'); return; } redraw(); };
  const buttons = [];
  if (vm.state === 'absent' || vm.state === 'failed') {
    const b = el('button', null, vm.state === 'failed' ? T('Continue the setup…') : T('Set up the Linux VM…')); b.type = 'button'; b.id = 'linux-vm-setup'; b.setAttribute('aria-haspopup', 'dialog');
    b.onclick = () => { const s = setPop(T('Set up the Linux VM'), {part: 'linux-vm-setup', cls: 'mach-dialog'});
      s.body.append(el('p', null, vm.setup_about || T('Haskap downloads Debian 13 and the program that runs it (about {size}, each checked against its pinned fingerprint), then installs its Linux tools inside the VM. This takes several minutes and a few GB of disk. Nothing is installed on the Mac itself, and it does not ask for your password.', {size: linuxVmBytes(vm.download_bytes)})));
      const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
      const go = el('button', 'primary', T('Download and set up')); go.type = 'button'; go.id = 'linux-vm-setup-go';
      go.onclick = () => { s.close(); act('set-up', {confirm: true}); };
      s.foot.append(cancel, go); };
    buttons.push(b);
  }
  if (vm.state === 'running') { const b = setLink(T('Stop now')); b.id = 'linux-vm-stop'; b.onclick = () => act('stop'); buttons.push(b); }
  if (vm.state === 'running' || vm.state === 'stopped' || vm.state === 'failed') { const b = setLink(T('Remove')); b.id = 'linux-vm-remove';
    b.onclick = () => { if (confirm(T('Remove the Linux VM and everything installed in it? Your runs and their results on {where} are kept.', {where}))) act('remove'); }; buttons.push(b); }
  const detail = vm.detail + (vm.disk_bytes ? ' ' + T('It takes {size} of disk.', {size: linuxVmBytes(vm.disk_bytes)}) : '');
  const row = setRow(T('Linux VM'), detail, setTag(tone[1], tone[2]), ...buttons); row.prepend(setDot(tone[0])); row.id = 'linux-vm-row';
  card.append(row);
  if (vm.state !== 'unavailable') {
    const lim = vm.limits || {}, cur = vm.settings || {}, mem = lim.memory_mb || {}, cpu = lim.cpus || {};
    const field = el('div', 'set-field mach-limits'); field.dataset.part = 'linux-vm-settings';
    const input = (id, label, value, unit, min, max, step) => { const i = el('input'); i.type = 'number'; i.id = id; i.min = String(min); i.max = String(max); i.step = String(step); i.required = true;
      i.value = value; i.setAttribute('aria-label', label); field.append(i, el('span', 'set-unit', unit)); return i; };
    const gb = v => Math.round(Number(v) / 1024 * 10) / 10;
    const m = input('linux-vm-memory', T('Memory for the Linux VM in GB'), gb(cur.memory_mb), T('GB'), gb(mem.min), gb(mem.max), 0.5);
    const c = input('linux-vm-cpus', T('CPU cores for the Linux VM'), cur.cpus, T('cores'), cpu.min, cpu.max, 1);
    const said = setStatus('linux-vm-settings-status');
    const save = async () => {
      if (!m.checkValidity() || !c.checkValidity()) { said.textContent = T('Memory is from {min} to {max} GB and cores from {cmin} to {cmax} on {where}.', {min: gb(mem.min), max: gb(mem.max), cmin: cpu.min, cmax: cpu.max, where}); return; }
      uiSay(said, T('Saving…'));
      const r = await machinePost(id, 'settings', {memory_mb: Math.round(Number(m.value) * 1024), cpus: Number(c.value)});
      if (r.ok) setSaved(said, vm.running ? T('Saved. The VM is running: this applies the next time it starts.') : T('Saved. It applies the next time the VM starts.'));
      else said.textContent = r.error || T('Not saved.'); };
    m.onchange = save; c.onchange = save;
    const reset = setLink(T('Use the defaults')); reset.id = 'linux-vm-defaults';
    reset.onclick = async () => { const r = await machinePost(id, 'settings', {memory_mb: null, cpus: null}); if (r.ok) redraw(); else said.textContent = r.error || T('Not saved.'); };
    // (The default and the most it may have; the least is the inputs' own.)
    const desc = T('Default {gb} GB and {cores}, up to {max} GB and {cmax} cores.',
      {gb: gb(mem.default), cores: plural(cpu.default, T('{n} core', {n: cpu.default}), T('{n} cores', {n: cpu.default})), max: gb(mem.max), cmax: cpu.max})
      + ' ' + T('Changes apply the next time it starts.');
    const set = setRow(T('Memory and CPU cores'), desc, field, reset, said); set.id = 'linux-vm-limits';
    card.append(set);
  }
  card.append(status);
  // While it is being set up the card follows its progress.
  if (vm.state === 'setting-up') setTimeout(redraw, 4000);
  return card;
}

// Returns: the computers the person's own SSH settings name that are not added yet ([] when there are none).
async function foundMachines(){ const d = await api('/api/machines/found').catch(() => null); return (d && d.found) || []; }

// Returns: the nodes that offer the computers ``found``: where they come from, and each with an Add that calls
// add(computer); nothing is added by it.
function foundMachineList(found, add){
  const ul = el('ul', 'mach-found'); ul.dataset.part = 'machine-found';
  for (const m of found) {
    const li = el('li'), words = el('span', null, m.name), b = el('button', null, T('Add')); b.type = 'button';
    words.append(el('small', null, (m.user ? m.user + '@' : '') + m.host + (m.port === 22 ? '' : ':' + m.port)));
    b.setAttribute('aria-label', T('Add {name}', {name: m.name})); b.setAttribute('aria-haspopup', 'dialog'); b.onclick = () => add(m);
    li.append(words, b); ul.append(li);
  }
  return [el('p', 'dim', T('Computers named in your own SSH settings. Haskap contacts one only once you add it.')), ul];
}

// Settings, Machines (GET /api/machines and /api/machines/found).
async function drawMachinesSettings(page, mine){
  const [data, found] = await Promise.all([api('/api/machines').catch(e => ({error: String(e)})), foundMachines()]);
  if (mine !== renderSeq) return;
  if (data.error) { page.append(el('div', 'problem', T('Could not load the machines: {error}', {error: data.error}))); return; }
  const redraw = () => { if (view.kind === 'settings' && view.id === 'machines') render(); };
  const list = setCard(null, null, 'machines'); page.append(list);
  for (const m of data.machines || []) list.append(machineRow(m, data, redraw));
  for (const j of data.joins || []) list.append(pendingRow(j, redraw));
  const add = el('button', null, T('＋ Add machine')); add.type = 'button'; add.id = 'machine-add';
  add.setAttribute('aria-haspopup', 'dialog');
  add.onclick = () => addMachineDialog(redraw);
  const map = el('button', null, T('Open map')); map.type = 'button'; map.id = 'machine-map-open';
  map.setAttribute('aria-haspopup', 'dialog'); map.onclick = () => openMachineMap();
  list.append(setRow(null, null, add, map));
  if (found.length) {
    const more = setFold([el('span', 'set-t', T('From your SSH settings ({n})', {n: found.length}))], [], {id: 'machines-found'});
    more.body.append(...foundMachineList(found, m => addMachineDialog(redraw, m))); list.append(more.fold);
  }
  if (data.linux_vm) page.append(linuxVmCard(data.linux_vm, redraw));
  // The keys a run's own code may be given at its Start (page/run_keys.js).
  if (typeof runKeysCard === 'function') {
    const keys = await runKeysCard();
    if (mine !== renderSeq) return;
    page.append(keys);
  }
  const more = setCard(null, null, 'settings-group-checker'); page.append(more);
  more.append(await riskCheckerRow());
  // When you approve, open a pull request (page/run_cards.js).
  if (typeof crOpenPrRow === 'function') more.append(await crOpenPrRow());
}
