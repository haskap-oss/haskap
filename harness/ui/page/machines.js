// harness/ui/page/machines.js
// Purpose: Settings, Machines: one row per machine (this PC first, then each machine added to
//   Haskap, harness.machines) with its CPUs, memory, GPU and free disk; Details opens a pop-up with
//   its full facts (harness.machines.inventory's reading: architecture, GPU memory, disk, and
//   Haskap's share of it, the "haskap" Incus project's limits with what is free of them now) and,
//   for a machine added, Check now and Remove. Add machine opens a guide: a computer reached over
//   SSH (Haskap sets Incus up on it with Ansible) or a new VM or server (a one-time setup snippet
//   to paste into its cloud-init, then its address), what Haskap checks, and the real join flow.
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

const MACHINE_STATE = {ready: ['ok', 'Ready'], unreachable: ['bad', 'Not answering'],
  unchecked: ['', 'Not checked yet']};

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
  return m.gpu_present === false ? 'no GPU' : 'GPU not known';
}

// One line of machine m's resources: CPUs, memory, GPU and free disk.
function machineLine(m){
  const parts = [];
  if (m.cpus != null) parts.push(`${m.cpus} CPUs`);
  if (m.memory_mb != null) parts.push(`${machineGb(m.memory_mb)} memory`);
  parts.push(machineGpu(m));
  if (m.disk_free_mb != null) parts.push(`${machineGb(m.disk_free_mb)} free`);
  else if (m.disk_mb != null) parts.push(`${machineGb(m.disk_mb)} disk`);
  return parts.join(' · ');
}

// Haskap's share of machine m (its project's limits and what is free of them now), as words for
// one fact: "6 (Haskap may use 4)".
function machineShareOf(m, key, words){
  const share = (m.share || {})[key], free = (m.free || {})[key];
  if (share == null) return '';
  return ' (Haskap may use ' + words(share) + (free != null ? ', ' + words(free) + ' free now' : '') + ')';
}

// One machine's row: its state dot, name, resources, state tag and Details.
function machineRow(m, data, redraw){
  const local = m.id === 'this-pc';
  const st = local ? ['ok', 'Ready'] : (MACHINE_STATE[m.state] || ['', 'Not checked yet']);
  const name = el('p', 'set-t'); name.append(m.label || m.id);
  if (!local) name.append(el('span', 'set-d', ' · ' + (m.os ? 'computer over SSH' : 'machine')));
  const facts = el('span'); facts.dataset.part = 'machine-resources'; facts.textContent = machineLine(m);
  const det = setLink('Details'); det.id = 'machine-details-' + m.id; det.setAttribute('aria-haspopup', 'dialog');
  det.setAttribute('aria-label', 'Details of ' + (m.label || m.id));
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
  const instances = share.instances != null ? (used.instances != null ? used.instances + ' running · ' : '') + 'at most ' + share.instances
    : used.instances != null ? used.instances + ' running' : '';
  s.body.append(setFacts([
    ['Kind', local ? 'This PC' + (m.arch ? ' · ' + m.arch : '') : (m.os ? m.os + ' · ' : '') + (m.arch || '')],
    ['Address', local ? '' : (m.address || '') + (m.port && m.port !== 22 ? ':' + m.port : '')],
    ['CPUs', m.cpus != null ? m.cpus + machineShareOf(m, 'cpus', n) : ''],
    ['Memory', m.memory_mb != null ? g(m.memory_mb) + machineShareOf(m, 'memory_mb', g) : ''],
    ['GPU', machineGpu(m) === 'no GPU' ? 'None' : machineGpu(m)],
    ['Free disk', m.disk_free_mb != null ? g(m.disk_free_mb) : ''],
    ['Disk', m.disk_mb != null ? g(m.disk_mb) + machineShareOf(m, 'disk_mb', g) : ''],
    ['Instances', instances],
    ['Incus', local ? (m.incus ? 'Installed' : 'Not installed (./setup.sh installs it)') : ''],
    ['Checked', m.checked ? recorded(m.checked) : local ? '' : 'Not yet']]));
  if (m.detail) s.body.append(el('p', 'dim', m.detail));
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  if (!local) {
    const rm = el('button', 'danger', 'Remove'); rm.type = 'button'; rm.id = 'machine-remove-' + m.id;
    rm.onclick = () => { s.close(); confirmRemoveMachine(m, redraw); };
    const check = el('button', null, 'Check now'); check.type = 'button'; check.id = 'machine-check-' + m.id;
    check.onclick = async () => {
      check.disabled = true; error.textContent = 'Checking…';
      const r = await machinePost(m.id, 'check'); check.disabled = false;
      if (!r.ok) error.textContent = r.error; else { s.close(); redraw(); }
    };
    s.foot.append(rm, check);
  }
  const done = el('button', 'primary', 'Done'); done.type = 'button'; done.onclick = s.close; s.foot.append(done);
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

// Add machine: one guide with the two kinds (a computer reached over SSH, or a new VM or server),
// each with its steps, what Haskap needs, what it checks, and its button.
function addMachineDialog(redraw){
  const s = setPop('Add a machine', {part: 'machine-add', cls: 'mach-dialog'});
  const kinds = el('fieldset', 'set-choice'); kinds.append(el('legend', null, 'What kind'));
  const pane = el('div'); pane.style.display = 'grid'; pane.style.gap = '12px';
  const pick = (value, words, on) => { const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'machine-kind'; r.value = value; r.id = 'machine-kind-' + value;
    r.checked = on; r.onchange = () => { if (r.checked) draw(value); }; lab.append(r, ' ' + words); kinds.append(lab); };
  pick('ssh', 'Computer over SSH', true);
  pick('new', 'New VM or server', false);
  s.body.append(kinds, el('p', null, 'Each step runs in an Incus instance of its own on the machine, with the same controls as here. Results come back here and are checked. Haskap reaches it through SSH with your own SSH agent; it never stores a private key or a cloud sign-in.'), pane);
  const draw = kind => {
    pane.replaceChildren(); s.foot.replaceChildren();
    const error = el('p', 'mach-error'); error.setAttribute('role', 'status');
    const cancel = el('button', 'ghost', 'Cancel'); cancel.type = 'button'; cancel.onclick = s.close;
    if (kind === 'ssh') {
      pane.append(setSteps(['Log in to it with ssh once yourself, so your SSH knows its key; Haskap uses that key.',
        'Your user there needs sudo: Haskap installs Incus with Ansible.', 'Give its address below. Haskap reads its CPUs, memory, GPUs and free disk, and sets a share for Haskap.']));
      const [a, label] = machineField('machine-label', 'Name (shown here)', '');
      const grid = el('div', 'mach-fields');
      const [b, host] = machineField('machine-host', 'Address (name or IP)', '');
      const [c, port] = machineField('machine-port', 'SSH port', '22', 'number');
      const [d, user] = machineField('machine-user', 'User name there', '');
      grid.append(b, c); pane.append(a, grid, d, el('p', 'dim', 'Checks: it answers over SSH with the key your SSH already accepted, it runs Debian 13 or Ubuntu 24.04 or later, and Incus works there.'), error);
      const go = el('button', 'primary', 'Set it up and add it'); go.type = 'button'; go.id = 'machine-existing-go';
      go.onclick = async () => { go.disabled = true; s.wrap.classList.add('locked');
        error.textContent = 'Setting it up. Installing Incus can take several minutes…';
        const r = await machinePost('', 'add-existing', {label: label.value, host: host.value.trim(), port: Number(port.value), user: user.value.trim()});
        s.wrap.classList.remove('locked'); go.disabled = false;
        if (!r.ok) { error.textContent = r.error; return; }
        s.close(); redraw(); };
      s.foot.append(cancel, go);
      return;
    }
    pane.append(setSteps(['Make the setup snippet here (it works once, within 7 days).', 'Create the machine with Debian 13 or Ubuntu 24.04 or later, pasting the snippet into its user-data (cloud-init) field. It installs Incus on first boot.',
      'When it is up, log in once (ssh haskap@its-address) to accept its key, then give its address here.']));
    const [a, label] = machineField('machine-new-label', 'Name (shown here)', '');
    pane.append(a, error);
    const make = el('button', 'primary', 'Make the setup snippet'); make.type = 'button'; make.id = 'machine-new-make';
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
  pane.append(el('p', null, 'Paste this into your cloud’s user-data (cloud-init) field. It works once, within 7 days.'));
  const pre = el('pre', 'mach-snippet', r['user-data']); pre.id = 'machine-snippet'; pre.tabIndex = 0;
  pane.append(pre, copyBtn(r['user-data'], 'Copy the snippet'));
  pane.append(el('p', null, 'When it is up, log in once yourself (ssh ' + (r.user || 'haskap') + '@its-address) to accept its key, then give its address here.'));
  const grid = el('div', 'mach-fields');
  const [b, host] = machineField('machine-finish-host', 'Its address', '');
  const [c, port] = machineField('machine-finish-port', 'SSH port', '22', 'number');
  grid.append(b, c); pane.append(grid);
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); pane.append(error);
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
function pendingRow(j, redraw){
  const error = el('p', 'problem'); error.hidden = true;
  const fin = el('button', null, 'Finish adding it'); fin.type = 'button'; fin.id = 'join-finish-' + j.id;
  fin.onclick = () => finishJoinDialog(j, redraw);
  const cancel = setLink('Cancel'); cancel.id = 'join-cancel-' + j.id;
  cancel.onclick = async () => { const r = await machinePost('', 'cancel', {join: j.id}); if (!r.ok) { error.textContent = r.error; error.hidden = false; } else redraw(); };
  const row = setRow(j.label || 'A new machine', 'Its setup snippet was made. Once the machine is up, finish adding it.', setTag('Waiting to join', 'warn'), fin, cancel, error);
  row.prepend(setDot('warn')); row.id = 'join-' + j.id;
  return row;
}

// Finishing a pending join: its address (the snippet is not shown again).
function finishJoinDialog(j, redraw){
  const s = setPop('Finish adding ' + (j.label || 'the new machine'), {cls: 'mach-dialog'});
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

// This PC's limits for one measurement: memory (GB), CPU seconds and wall seconds, one row of
// three small fields saved when one changes (POST /api/machines/this-pc/limits, in MB and s).
function measureLimitsRow(m){
  const limits = (m && m.limits) || {};
  const status = setStatus('machine-limits-status');
  const field = el('div', 'set-field mach-limits'); field.dataset.part = 'measure-limits';
  const input = (id, label, value, unit, step) => { const i = el('input'); i.type = 'number'; i.min = '1'; i.step = step; i.required = true;
    i.id = id; i.value = value; i.setAttribute('aria-label', label); field.append(i, el('span', 'set-unit', unit)); return i; };
  const gb = limits.mem_mb != null ? Math.round(Number(limits.mem_mb) / 1024 * 10) / 10 : '';
  const mem = input('machine-local-mem_gb', 'Memory per measurement in GB', gb, 'GB', '0.5');
  const cpu = input('machine-local-cpu_s', 'CPU seconds per measurement', limits.cpu_s ?? '', 's CPU', '1');
  const wall = input('machine-local-timeout_s', 'Wall seconds per measurement', limits.timeout_s ?? '', 's', '1');
  const save = async () => {
    if (![mem, cpu, wall].every(i => i.checkValidity() && Number(i.value) > 0)) { status.textContent = 'Each limit must be a positive number.'; return; }
    status.textContent = 'Saving…';
    const body = {mem_mb: Math.round(Number(mem.value) * 1024), cpu_s: Number(cpu.value), timeout_s: Number(wall.value)};
    const r = await machinePost('this-pc', 'limits', body);
    status.textContent = r.ok ? 'Limits saved.' : (r.error || 'The limits were not saved.');
  };
  for (const i of [mem, cpu, wall]) i.onchange = save;
  const row = setRow('Limits for measurements on this PC', 'Memory, CPU time and wall time per measurement', field, status);
  row.id = 'machine-limits';
  return row;
}

// Settings, Machines (GET /api/machines).
async function drawMachinesSettings(page, mine){
  const data = await api('/api/machines').catch(e => ({error: String(e)}));
  if (mine !== renderSeq) return;
  if (data.error) { page.append(el('div', 'problem', 'Could not load the machines: ' + data.error)); return; }
  const redraw = () => { if (view.kind === 'settings' && view.id === 'machines') render(); };
  const list = setCard(null, null, 'machines'); page.append(list);
  for (const m of data.machines || []) list.append(machineRow(m, data, redraw));
  for (const j of data.joins || []) list.append(pendingRow(j, redraw));
  const add = el('button', null, '＋ Add machine'); add.type = 'button'; add.id = 'machine-add';
  add.setAttribute('aria-haspopup', 'dialog');
  add.onclick = () => addMachineDialog(redraw);
  list.append(setRow(null, null, add));
  const more = setCard(null, null, 'settings-group-checker'); page.append(more);
  more.append(await riskCheckerRow());
  // When you approve, open a pull request (page/run_cards.js).
  if (typeof crOpenPrRow === 'function') more.append(await crOpenPrRow());
  const here = (data.machines || []).find(m => m.id === 'this-pc');
  more.append(measureLimitsRow(here));
}
