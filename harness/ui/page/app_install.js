// harness/ui/page/app_install.js
// Purpose: The native Mac app's in-app installs: an Install control per component and the Tools on this Mac list.
// Used by: showReady in index.html (the "Haskap is ready" dialog) and drawSystemSettings (page/system_settings.js).
// Shown only when GET /api/install carries app_install (the backend is the native Mac app,
// harness.runtime.app_install); a Linux installation's answer has none, so nothing here draws.
// The page sends a component id and nothing else; the backend runs the installer and its checks.

// The progress bar of a running install: the full width of its row, the words under it.
const APP_INSTALL_CSS = `
.app-install-progress{display:grid;gap:4px;width:100%;min-width:220px}
.app-install-progress progress{width:100%;height:6px;accent-color:var(--accent)}
#system-tools-progress{margin:8px 0}
`;
(() => { const s = document.createElement('style'); s.id = 'app-install-css'; s.textContent = APP_INSTALL_CSS; document.head.append(s); })();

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

// Megabytes, for a progress line.
function appInstallMB(bytes){ return (bytes / 1e6).toFixed(bytes < 10e6 ? 1 : 0) + ' MB'; }

// A job's progress bar and its words: the download running now (of its size when the server
// gives one; a moving bar otherwise) and all that was downloaded so far. Between downloads,
// or before the first, a moving bar with the installer's last line.
function appInstallProgress(job){
  const box = el('span', 'app-install-progress');
  const bar = el('progress'); bar.setAttribute('aria-label', T('Install progress'));
  const words = el('span', 'dim small');
  const p = job.progress, last = (job.lines || []).slice(-1)[0] || T('Installing…');
  if (p && p.total > 0 && p.done < p.total) {
    bar.max = p.total; bar.value = p.done;
    words.textContent = T('Downloading {name}: {done} of {total} ({percent}%)', {name: p.name, done: appInstallMB(p.done),
      total: appInstallMB(p.total), percent: Math.floor(100 * p.done / p.total)}) + ' · ' + T('{all} downloaded in all', {all: appInstallMB(p.all)});
  } else if (p && p.total === 0 && p.done > 0) {
    words.textContent = T('Downloading {name}: {done}', {name: p.name, done: appInstallMB(p.done)}) + ' · '
      + T('{all} downloaded in all', {all: appInstallMB(p.all)});
  } else {
    words.textContent = last + (p && p.all ? ' · ' + T('{all} downloaded in all', {all: appInstallMB(p.all)}) : '');
  }
  uiSay(words, words.textContent, true); uiInStep(words);
  box.append(bar, words);
  return box;
}

// An Install button for component c with a status line beside it. Starts POST /api/install,
// then follows the job; done(job) runs when it ends (to read the components again).
function appInstallControl(c, done){
  const box = el('span', 'app-install'); box.dataset.component = c.id;
  const go = el('button', 'ghost small', T('Install')); go.type = 'button'; go.id = 'app-install-' + c.id;
  const said = el('span', 'dim small'); said.setAttribute('role', 'status');
  const paint = job => {
    if (job.error) { said.textContent = job.error; return; }
    const mine = job.component === c.id;
    if (job.state === 'running') {
      go.disabled = true;
      if (mine) said.replaceChildren(appInstallProgress(job));
      else said.textContent = T('Another install is running.');
    } else if (mine && job.state === 'installed') { go.hidden = true; said.textContent = T('Installed.') + ' ' + (job.result || ''); }
    else if (mine) { go.disabled = false; go.textContent = T('Try again');
      const why = {cancelled: T('The install was stopped.'), timed_out: T('The install took too long and was stopped.')}[job.state];
      said.textContent = why ? why + (job.result || '') : T('Not installed: {error}', {error: job.result || ''}); }
  };
  go.onclick = async () => {
    go.disabled = true; uiSay(said, T('Starting…'));
    let r;
    try { r = await post('/api/install', {component: c.id}); } catch (e) { r = reachError(e); }
    if (r.error) { go.disabled = false; said.textContent = r.error; return; }
    paint(r);
    const job = await appInstallWait(paint);
    if (!job) { go.disabled = false; said.textContent = T('Could not read the install’s progress. Reopen this page to see whether it finished.'); }
    if (done) done(job);
  };
  box.append(go, said);
  return box;
}

// Settings > System: the components on this Mac, each with its state and, where the
// app can install it, an Install control, plus the running install's output.
async function drawAppInstall(page){
  let inst;
  try { inst = await api('/api/install'); } catch (e) { return; }
  if (!inst || !inst.app_install || !inst.app_install.available) return;
  const card = el('section', 'pcard'); card.id = 'system-tools';
  card.append(el('h3', null, T('Tools on this Mac')), el('p', 'dim',
    T('Haskap installs these into its own data folder, from the versions it pins, after checking each download’s checksum or signature. Nothing is installed outside the data folder and no administrator password is asked for. Installs wait while a run or conversation is under way.')));
  const list = el('ul', 'wz-parts'); list.id = 'system-tools-list';
  const log = el('pre'); log.id = 'system-tools-log'; log.hidden = true; log.setAttribute('aria-label', T('Install output'));
  const draw = data => {
    list.replaceChildren();
    for (const c of data.components || []) {
      if (c.required) continue;
      const ok = c.state === 'ready', li = el('li', ok ? 'ok' : 'opt');
      li.append(el('span', 'wz-mark', ok ? '✓' : '–'), el('b', null, c.name),
        el('span', 'dim', c.feature + (ok ? '' : c.detail ? '. ' + c.detail : '. ' + T('Not installed'))));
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
    // An install started before this page was drawn: its bar above the output.
    const now = el('div'); now.id = 'system-tools-progress'; card.insertBefore(now, log);
    appInstallWait(job => {
      now.replaceChildren(...(job.state === 'running' ? [appInstallProgress(job)] : []));
      log.textContent = (job.lines || []).join('\n'); log.hidden = !log.textContent;
    }).then(refresh);
  }
}
