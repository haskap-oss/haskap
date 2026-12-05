// harness/ui/page/machines.js
// Purpose: Settings, Machines: one row per machine (this PC first, then each machine added to
//   Haskap, harness.machines) with its CPUs, memory, GPU and free disk; Details opens a pop-up with
//   its full facts (harness.machines.inventory's reading: architecture, GPU memory, disk, and
//   Haskap's share of it, the "haskap" Incus project's limits with what is free of them now) and,
//   for a machine added, Check now and Remove. Add machine opens a guide: a computer reached over
//   SSH (Haskap sets Incus up on it with Ansible), a new VM or server (a one-time setup snippet
//   to paste into its cloud-init, then its address), or a computer over SSH without Incus (its
//   steps in Haskap's bubblewrap sandbox there; container-style rentals said to be unsupported),
//   what Haskap checks, and the real join flow.
//   Then the Safety checks switch, "When you approve, open a pull request" (page/run_cards.js) and
//   this PC's limits for measurements, one row of three fields.
// Used by: index.html renderSettings (drawMachinesSettings); reads GET /api/machines and changes
//   machines with POST /api/machines/... (harness.ui.machines_routes). Works at 390px wide.

const MACHINES_CSS = `
.mach-dialog .mach-error{color:var(--st-failed);overflow-wrap:anywhere;margin:0}
.mach-dialog .mach-error:empty{display:none}
.mach-dialog label{display:flex;flex-direction:column;gap:4px;font-size:12.5px;min-width:0}
.mach-dialog input{min-width:0;width:100%;box-sizing:border-box}
.mach-dialog .mach-fields{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:10px}
.mach-dialog pre.mach-snippet{max-height:40vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:11.5px;margin:0;padding:8px;border:1px solid var(--line);border-radius:min(8px,var(--r-cap))}
.mach-dialog p{margin:0}
.mach-limits input{width:64px}
@media(max-width:520px){.mach-dialog .mach-fields{grid-template-columns:1fr}}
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

// Machine m's GPU in words ("RTX 4090 · 24 GB", "no GPU", "GPU not known").
function machineGpu(m){
  if (m.gpu_present) return (m.gpu && m.gpu !== 'available' ? m.gpu : 'GPU') + (m.gpu_memory_mb ? ' · ' + machineGb(m.gpu_memory_mb) : '');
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
      check.disabled = true; error.textContent = T('Checking…');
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

// Add machine: one guide with the three kinds (a computer reached over SSH, a new VM or server,
// or a computer over SSH without Incus),
// each with its steps, what Haskap needs, what it checks, and its button.
function addMachineDialog(redraw){
  const s = setPop(T('Add a machine'), {part: 'machine-add', cls: 'mach-dialog'});
  const kinds = el('fieldset', 'set-choice'); kinds.append(el('legend', null, T('What kind')));
  const pane = el('div'); pane.style.display = 'grid'; pane.style.gap = '12px';
  const pick = (value, words, on) => { const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'machine-kind'; r.value = value; r.id = 'machine-kind-' + value;
    r.checked = on; r.onchange = () => { if (r.checked) draw(value); }; lab.append(r, ' ' + words); kinds.append(lab); };
  pick('ssh', T('Computer over SSH'), true);
  pick('new', T('New VM or server'), false);
  pick('bare', T('Computer over SSH, without Incus'), false);
  pick('newbare', T('New VM or server, without Incus'), false);
  const intro = el('p');
  s.body.append(kinds, intro, pane);
  const draw = kind => {
    pane.replaceChildren(); s.foot.replaceChildren();
    intro.textContent = (kind === 'bare'
      ? T('Each step runs in Haskap’s bubblewrap sandbox on the machine, as a user of its own, with the same controls as here.')
      : kind === 'newbare'
      ? T('A new machine set up on its first boot for Haskap’s bubblewrap sandbox, without Incus: each step runs there as a user of its own, with the same controls as here.')
      : T('Each step runs in an Incus instance of its own on the machine, with the same controls as here.'))
      + ' ' + T('Results come back here and are checked. Haskap reaches it through SSH with your own SSH agent; it never stores a private key or a cloud sign-in.');
    const error = el('p', 'mach-error'); error.setAttribute('role', 'status');
    const cancel = el('button', 'ghost', T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
    if (kind === 'bare') {
      pane.append(setSteps([T('Log in to it with ssh once yourself, so your SSH knows its key; Haskap uses that key.'),
        T('Your user there needs sudo: Haskap installs bubblewrap with Ansible and makes the user steps run as (haskap-steps), which your SSH agent’s keys log in as.'),
        T('Give its address below. Haskap checks that a sandbox starts there before adding it.')]));
      const [a, label] = machineField('machine-bare-label', T('Name (shown here)'), '');
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-bare-host', T('Address (name or IP)'), '');
      const [c, port] = machineField('machine-bare-port', T('SSH port'), '22', 'number');
      const [d, user] = machineField('machine-bare-user', T('User name there'), '');
      grid.append(b, c);
      pane.append(a, grid, d, el('p', 'dim', T('Checks: it answers over SSH with the key your SSH already accepted, it runs Debian or Ubuntu with systemd, bubblewrap starts a sandbox there, and a step can be held to a memory limit.')),
        machineRentals(), error);
      const go = el('button', 'primary', T('Set it up and add it')); go.type = 'button'; go.id = 'machine-bare-go';
      go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
        error.textContent = T('Setting it up. Installing bubblewrap can take a minute…');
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
      go.onclick = async () => { go.disabled = true; error.textContent = T('Checking the machine…');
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
      const [a, label] = machineField('machine-label', T('Name (shown here)'), '');
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-host', T('Address (name or IP)'), '');
      const [c, port] = machineField('machine-port', T('SSH port'), '22', 'number');
      const [d, user] = machineField('machine-user', T('User name there'), '');
      grid.append(b, c); pane.append(a, grid, d, el('p', 'dim', T('Checks: it answers over SSH with the key your SSH already accepted, it runs Debian 13 or Ubuntu 24.04 or later, and Incus works there.')), machineRentals(), error);
      const go = el('button', 'primary', T('Set it up and add it')); go.type = 'button'; go.id = 'machine-existing-go';
      go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
        error.textContent = T('Setting it up. Installing Incus can take several minutes…');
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
  draw('ssh');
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
  go.onclick = async () => { go.disabled = true; error.textContent = T('Checking the machine…');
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
  go.onclick = async () => { go.disabled = true; error.textContent = T('Checking the machine…');
    const out = await machinePost('', 'finish', {join: j.id, label: j.label, user: 'haskap', host: host.value.trim(), port: Number(port.value)});
    go.disabled = false;
    if (!out.ok) { error.textContent = out.error; return; }
    s.close(); redraw(); };
  s.foot.append(cancel, go);
}

// This PC's limits for one measurement: memory (GB), CPU seconds and wall seconds, one row of
// three small fields saved when one changes (POST /api/machines/this-pc/limits, in MB and s).
function measureLimitsRow(m){
  const limits = (m && m.limits) || {};
  const status = setStatus('machine-limits-status');
  const field = el('div', 'set-field mach-limits'); field.dataset.part = 'measure-limits';
  const input = (id, label, value, unit, step) => { const i = el('input'); i.type = 'number'; i.min = '1'; i.step = step; i.required = true;
    i.id = id; i.value = value; i.setAttribute('aria-label', label); field.append(i, el('span', 'set-unit', unit)); return i; };
  const gb = limits.mem_mb != null ? Math.round(Number(limits.mem_mb) / 1024 * 10) / 10 : '';
  const mem = input('machine-local-mem_gb', T('Memory per measurement in GB'), gb, T('GB'), '0.5');
  const cpu = input('machine-local-cpu_s', T('CPU seconds per measurement'), limits.cpu_s ?? '', T('s CPU'), '1');
  const wall = input('machine-local-timeout_s', T('Wall seconds per measurement'), limits.timeout_s ?? '', T('s'), '1');
  const save = async () => {
    if (![mem, cpu, wall].every(i => i.checkValidity() && Number(i.value) > 0)) { status.textContent = T('Each limit must be a positive number.'); return; }
    status.textContent = T('Saving…');
    const body = {mem_mb: Math.round(Number(mem.value) * 1024), cpu_s: Number(cpu.value), timeout_s: Number(wall.value)};
    const r = await machinePost('this-pc', 'limits', body);
    status.textContent = r.ok ? T('Limits saved.') : (r.error || T('The limits were not saved.'));
  };
  for (const i of [mem, cpu, wall]) i.onchange = save;
  const row = setRow(T('Limits for measurements on this computer'), T('Memory, CPU time and wall time per measurement'), field, status);
  row.id = 'machine-limits';
  return row;
}

// This Mac's Linux VM (the Mac app; harness.machines.local_vm), or on a Linux PC with KVM this
// PC's (harness.machines.kvm_vm, its own id and words from the server): one card with its state,
// Set up (after a confirmation that says what is downloaded), Stop and Remove, and its memory
// and CPU cores: two fields that show this computer's default and range, saved when one changes
// (POST /api/machines/<its id>/settings) and applied the next time the VM starts.
function linuxVmBytes(n){ const mb = Number(n) / 1048576; return mb >= 1024 ? (mb / 1024).toFixed(1) + ' GB' : Math.round(mb) + ' MB'; }
function linuxVmCard(vm, redraw){
  const id = vm.id || 'mac-linux-vm', where = vm.where || T('this Mac');
  const card = setCard(vm.label || T("This Mac's Linux VM"), vm.about || T('Entries that need Linux (a virtual display, containers, commands checked one by one, the public web) run in a small Linux VM on this Mac. It starts only when such a step runs, stops by itself a few minutes later and when you quit Haskap, and never asks for your password.'), 'linux-vm');
  const tones = {running: ['on', T('Running'), 'ok'], stopped: ['on', T('Ready'), 'ok'], 'setting-up': ['', T('Setting up'), ''], failed: ['bad', T('Stopped'), 'warn'], absent: ['', T('Not set up'), ''], unavailable: ['', T('Not available'), '']};
  const tone = tones[vm.state] || ['', vm.state, ''];
  const status = setStatus('linux-vm-status');
  const act = async (action, body) => { status.textContent = T('Working…'); const r = await machinePost(id, action, body);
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
      said.textContent = T('Saving…');
      const r = await machinePost(id, 'settings', {memory_mb: Math.round(Number(m.value) * 1024), cpus: Number(c.value)});
      said.textContent = r.ok ? (vm.running ? T('Saved. The VM is running: this applies the next time it starts.') : T('Saved. It applies the next time the VM starts.')) : (r.error || T('Not saved.')); };
    m.onchange = save; c.onchange = save;
    const reset = setLink(T('Use the defaults')); reset.id = 'linux-vm-defaults';
    reset.onclick = async () => { const r = await machinePost(id, 'settings', {memory_mb: null, cpus: null}); if (r.ok) redraw(); else said.textContent = r.error || T('Not saved.'); };
    const desc = T("For {where} the default is {gb} GB and {cores}; you can give it {min} to {max} GB (at most half of {where}'s memory) and {cmin} to {cmax} cores ({perf}).",
      {where, gb: gb(mem.default), cores: plural(cpu.default, T('{n} core', {n: cpu.default}), T('{n} cores', {n: cpu.default})), min: gb(mem.min), max: gb(mem.max),
        cmin: cpu.min, cmax: cpu.max, perf: vm.cores_word || T('its performance cores')})
      + ' ' + (vm.running ? T('The VM is running: a change applies the next time it starts.') : T('A change applies the next time the VM starts.'));
    const set = setRow(T('Memory and CPU cores'), desc, field, reset, said); set.id = 'linux-vm-limits';
    card.append(set);
  }
  card.append(status);
  // While it is being set up the card follows its progress.
  if (vm.state === 'setting-up') setTimeout(redraw, 4000);
  return card;
}

// Settings, Machines (GET /api/machines).
async function drawMachinesSettings(page, mine){
  const data = await api('/api/machines').catch(e => ({error: String(e)}));
  if (mine !== renderSeq) return;
  if (data.error) { page.append(el('div', 'problem', T('Could not load the machines: {error}', {error: data.error}))); return; }
  const redraw = () => { if (view.kind === 'settings' && view.id === 'machines') render(); };
  const list = setCard(null, null, 'machines'); page.append(list);
  for (const m of data.machines || []) list.append(machineRow(m, data, redraw));
  for (const j of data.joins || []) list.append(pendingRow(j, redraw));
  const add = el('button', null, T('＋ Add machine')); add.type = 'button'; add.id = 'machine-add';
  add.setAttribute('aria-haspopup', 'dialog');
  add.onclick = () => addMachineDialog(redraw);
  list.append(setRow(null, null, add));
  if (data.linux_vm) page.append(linuxVmCard(data.linux_vm, redraw));
  const more = setCard(null, null, 'settings-group-checker'); page.append(more);
  more.append(await riskCheckerRow());
  // When you approve, open a pull request (page/run_cards.js).
  if (typeof crOpenPrRow === 'function') more.append(await crOpenPrRow());
  const here = (data.machines || []).find(m => m.id === 'this-pc');
  more.append(measureLimitsRow(here));
}
