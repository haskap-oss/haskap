// harness/ui/page/system_settings.js
// Purpose: Expose Library storage, offline checks and confirmed removal-helper downloads in Settings.
// Used by: renderSettings in index.html; production page assembly.
// Settings, System (after Appearance): the Library limit and summary, fixed offline checks and a confirmed removal helper.
function requestDesktopAction(address) {
  // The workspace's historical global `open(kind, id)` shadows window.open.
  // A native anchor requests a new window without calling that router function.
  const link = document.createElement('a');
  link.href = address; link.target = '_blank'; link.rel = 'noopener';
  document.body.append(link); link.click(); link.remove();
}
// Settings, System: Storage (page/storage_settings.js), then This installation: the version
// installed with Check for updates (page/updates.js), installation checks, the full test suite, opening this workspace in a browser (the desktop app) and removing
// Haskap (keeping its data, or removing it too).
async function drawSystemSettings(page) {
  await drawStorageSettings(page);
  if (typeof drawAppInstall === 'function') await drawAppInstall(page);   // the Mac app only (page/app_install.js)
  const checks = setCard(T('This installation'), null, 'system-checks');
  // Its version and Check for updates first, as rows of this card (page/updates.js).
  if (typeof drawUpdateSettings === 'function') await drawUpdateSettings(page, checks);
  const quick = el('button', null, T('Run checks')); quick.type = 'button'; quick.id = 'system-check-quick';
  const full = el('button', null, T('Run{#a button: run the checks}')); full.type = 'button'; full.id = 'system-check-full';
  full.setAttribute('aria-label', T('Run the full test suite'));
  const result = setStatus('system-check-result');
  const note = el('span'); note.id = 'system-check-note'; note.textContent = T('Up to 30 minutes, one worker. It does not call model providers.');
  const details = el('pre'); details.hidden = true; details.setAttribute('aria-label', T('Test summary'));
  checks.append(setRow(T('Installation checks'), platformText(T('Files, dependencies and the sandbox. No models are contacted.')), quick),
    setRow(T('Full test suite'), note, full), setRow(null, null, result, details));
  checks.lastChild.hidden = true;
  page.append(checks);
  let polling = false;
  const paint = data => {
    const running = data.state === 'running'; quick.disabled = running;
    full.disabled = running || !data.suite_available;
    const says = data.kind === 'full'
      ? {idle:'', running:T('Full test suite running… You can leave this page.'),
        cancelled:T('Full test suite cancelled.'), passed:T('Full test suite passed.'),
        failed:T('Full test suite failed. Check the installation and developer test logs before relying on this version.'),
        timed_out:T('Full test suite reached its time limit; no passing result is available.')}
      : {idle:'', running:T('Installation checks running… You can leave this page.'),
        cancelled:T('Installation checks cancelled.'), passed:T('Installation checks passed.'),
        failed:T('Installation checks failed. Check the installation and developer test logs before relying on this version.'),
        timed_out:T('Installation checks reached its time limit; no passing result is available.')};
    uiSay(result, data.error || (says[data.state] ?? T('No result yet.')), running && !data.error); uiInStep(result);
    // The full suite is a developer's (a source checkout with the test packages): elsewhere its row
    // is not shown at all.
    full.closest('.set-row').hidden = !data.suite_available;
    details.textContent = (data.details || []).join('\n'); details.hidden = !details.textContent;
    result.closest('.set-row').hidden = !result.textContent && details.hidden;
    if (running && !polling) { polling = true; setTimeout(async () => {polling = false; if (checks.isConnected) await read();}, 1500); }
  };
  const read = async () => {
    try { paint(await api('/api/system/checks')); }
    catch (_) { quick.disabled = false; full.disabled = true; result.textContent = T('Could not read check status. Reopen Settings, System to try again.'); result.closest('.set-row').hidden = false; }
  };
  const start = async kind => {
    quick.disabled = full.disabled = true; uiSay(result, T('Starting checks…')); result.closest('.set-row').hidden = false;
    try {const data = await post('/api/system/checks', {kind}); paint(data); if(data.error){await read();result.textContent=data.error;}}
    catch (_) { result.textContent = T('Could not start checks. Try again.'); quick.disabled = false; }
  };
  quick.onclick = () => start('quick');
  full.onclick = () => { if (confirm(T('Run the complete offline test suite with one worker? Finish agent work first. It can use significant memory and disk space for up to 30 minutes.'))) start('full'); };
  await read();
  // Which desktop host serves this page, if any ("" on a source checkout).
  let desktopHost = '';
  try { const meta = await api('/api/meta'); desktopHost = String((meta && meta.desktop_host) || ''); } catch (_) { }
  // "Open in your browser" now lives in Settings → Access & devices (it is an access method,
  // not a system check); drawAccess draws it. Removal stays here.
  const keep = el('button', null, T('Keep data')); keep.type = 'button'; keep.id = 'system-remove-app';
  const all = el('button', 'danger', T('Remove data too')); all.type = 'button'; all.id = 'system-remove-all';
  keep.setAttribute('aria-label', T('Remove Haskap, keep its data')); all.setAttribute('aria-label', T('Remove Haskap and its local data'));
  const instructions = el('div'); instructions.hidden = true; instructions.id = 'system-removal-steps';
  const removal = setRow(T('Remove Haskap'), desktopHost ? T('Asks before removing anything. Source checkouts, custom data folders and shared tools are kept.')
    : T('Downloads a removal helper that asks before removing anything. Source checkouts, custom data folders and shared tools are kept.'), keep, all);
  removal.id = 'system-removal';
  checks.append(removal, instructions);
  for (const [mode, button] of [['app', keep], ['all', all]]) {
    if (desktopHost) {
      // Direct removal, entirely inside the app: no helper to download, no terminal.
      button.onclick = () => requestDesktopAction('haskap://app/remove?mode=' + mode);
      continue;
    }
    button.onclick = async () => {
      button.disabled = true;
      try {
        const data = await post('/api/system/removal-helper', {});
        if (!data.source) throw Error(data.error || T('Could not download the removal helper.'));
        const blob = new Blob([data.source], {type:'text/x-python;charset=utf-8'});
        const url = URL.createObjectURL(blob), link = el('a'); link.href = url; link.download = 'haskap-uninstall.py';
        document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
        instructions.replaceChildren(el('p', null, T('After quitting Haskap and stopping its backend, run the downloaded helper in Terminal or PowerShell:')));
        instructions.append(el('pre', null, 'python3 ~/Downloads/haskap-uninstall.py --mode ' + mode + '\n# Windows: py "$HOME/Downloads/haskap-uninstall.py" --mode ' + mode));
        instructions.append(el('p', 'dim', T('The first command only previews the removal plan. Add --execute to proceed after reviewing it. A leftover VM from an earlier build is kept unless you separately opt into VM deletion.')));
        instructions.append(el('p', 'dim', mode === 'all' ? T('Local data removal also needs the exact confirmation requested by the helper. Back up conversations and credentials you want to keep first.') : T('Your conversations, settings and any leftover VM are preserved.')));
        instructions.hidden = false;
      } catch (error) {instructions.textContent = error.message || T('Could not download the helper. Try again.'); instructions.hidden = false;}
      finally {button.disabled = false;}
    };
  }
}
