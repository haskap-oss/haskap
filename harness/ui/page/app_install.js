// harness/ui/page/app_install.js
// Purpose: The native Mac app's in-app installs: an Install control per component and the Tools on this Mac list.
// Used by: showReady in index.html (the "Haskap is ready" dialog) and drawSystemSettings (page/system_settings.js).
// Shown only when GET /api/install carries app_install (the backend is the native Mac app,
// harness.runtime.app_install); a Linux installation's answer has none, so nothing here draws.
// The page sends a component id and nothing else; the backend runs the installer and its checks.

// Whether a component can be installed from the page: GET /api/install's app_install lists it,
// it is installable and not ready, and it is not unavailable on this Mac.
function appInstallable(inst, c){
  const a = inst && inst.app_install;
  return Boolean(a && a.available && (a.components || []).includes(c.id) && c.installable
    && c.state !== 'ready' && c.state !== 'unavailable');
}

// Polls GET /api/install/job every 1.5 s while the job runs; calls paint(job) with each answer.
// Returns: the finished job (or null when it cannot be read).
async function appInstallWait(paint){
  for (;;) {
    let job;
    try { job = await api('/api/install/job'); } catch (e) { return null; }
    paint(job);
    if (job.state !== 'running') return job;
    await new Promise(r => setTimeout(r, 1500));
  }
}

// An Install button for component c with a status line beside it. Starts POST /api/install,
// then follows the job; done(job) runs when it ends (to read the components again).
function appInstallControl(c, done){
  const box = el('span', 'app-install'); box.dataset.component = c.id;
  const go = el('button', 'ghost small', 'Install'); go.type = 'button'; go.id = 'app-install-' + c.id;
  const said = el('span', 'dim small'); said.setAttribute('role', 'status');
  const paint = job => {
    if (job.error) { said.textContent = job.error; return; }
    const mine = job.component === c.id;
    if (job.state === 'running') {
      go.disabled = true;
      said.textContent = mine ? ((job.lines || []).slice(-1)[0] || 'Installing…') : 'Another install is running.';
    } else if (mine && job.state === 'installed') { go.hidden = true; said.textContent = 'Installed. ' + (job.result || ''); }
    else if (mine) { go.disabled = false; go.textContent = 'Try again';
      said.textContent = ({cancelled: 'The install was stopped.', timed_out: 'The install took too long and was stopped.'}[job.state] || 'Not installed: ') + (job.result || ''); }
  };
  go.onclick = async () => {
    go.disabled = true; said.textContent = 'Starting…';
    let r;
    try { r = await post('/api/install', {component: c.id}); } catch (e) { r = reachError(e); }
    if (r.error) { go.disabled = false; said.textContent = r.error; return; }
    paint(r);
    const job = await appInstallWait(paint);
    if (!job) { go.disabled = false; said.textContent = 'Could not read the install’s progress. Reopen this page to see whether it finished.'; }
    if (done) done(job);
  };
  box.append(go, said);
  return box;
}

// Settings > System & storage: the components on this Mac, each with its state and, where the
// app can install it, an Install control, plus the running install's output.
async function drawAppInstall(page){
  let inst;
  try { inst = await api('/api/install'); } catch (e) { return; }
  if (!inst || !inst.app_install || !inst.app_install.available) return;
  const card = el('section', 'pcard'); card.id = 'system-tools';
  card.append(el('h3', null, 'Tools on this Mac'), el('p', 'dim',
    'Haskap installs these into its own data folder, from the versions it pins, after checking each download’s checksum or signature. Nothing is installed outside the data folder and no administrator password is asked for. Installs wait while a run or conversation is under way.'));
  const list = el('ul', 'wz-parts'); list.id = 'system-tools-list';
  const log = el('pre'); log.id = 'system-tools-log'; log.hidden = true; log.setAttribute('aria-label', 'Install output');
  const draw = data => {
    list.replaceChildren();
    for (const c of data.components || []) {
      if (c.required) continue;
      const ok = c.state === 'ready', li = el('li', ok ? 'ok' : 'opt');
      li.append(el('span', 'wz-mark', ok ? '✓' : '–'), el('b', null, c.name),
        el('span', 'dim', c.feature + (ok ? '' : c.detail ? '. ' + c.detail : '. Not installed')));
      if (appInstallable(data, c)) li.append(appInstallControl(c, refresh));
      list.append(li);
    }
    const job = data.app_install || {};
    log.textContent = (job.lines || []).concat(job.result ? [job.result] : []).join('\n');
    log.hidden = !log.textContent;
  };
  async function refresh(){ try { draw(await api('/api/install')); } catch (e) { /* kept as drawn */ } }
  draw(inst);
  card.append(list, log); page.append(card);
  if (inst.app_install.state === 'running') {
    appInstallWait(job => { log.textContent = (job.lines || []).join('\n'); log.hidden = !log.textContent; }).then(refresh);
  }
}
