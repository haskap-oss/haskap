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
// Settings, System: Storage (page/storage_settings.js), then This installation: installation
// checks, the full test suite, opening this workspace in a browser (the desktop app) and removing
// Haskap (keeping its data, or removing it too).
async function drawSystemSettings(page) {
  await drawStorageSettings(page);
  if (typeof drawAppInstall === 'function') await drawAppInstall(page);   // the Mac app only (page/app_install.js)
  const checks = setCard('This installation', null, 'system-checks');
  const quick = el('button', null, 'Run checks'); quick.type = 'button'; quick.id = 'system-check-quick';
  const full = el('button', null, 'Run'); full.type = 'button'; full.id = 'system-check-full';
  full.setAttribute('aria-label', 'Run the full test suite');
  const result = setStatus('system-check-result');
  const note = el('span'); note.id = 'system-check-note'; note.textContent = 'Up to 30 minutes, one worker. It does not call model providers.';
  const details = el('pre'); details.hidden = true; details.setAttribute('aria-label', 'Test summary');
  checks.append(setRow('Installation checks', platformText('Files, dependencies and the sandbox. No models are contacted.'), quick),
    setRow('Full test suite', note, full), setRow(null, null, result, details));
  checks.lastChild.hidden = true;
  page.append(checks);
  let polling = false;
  const paint = data => {
    const running = data.state === 'running'; quick.disabled = running;
    full.disabled = running || !data.suite_available;
    const label = data.kind === 'full' ? 'Full test suite' : 'Installation checks';
    result.textContent = data.error || ({idle:'', running:label + ' running… You can leave this page.',
      cancelled:label + ' cancelled.', passed:label + ' passed.', failed:label + ' failed. Check the installation and developer test logs before relying on this version.',
      timed_out:label + ' reached its time limit; no passing result is available.'}[data.state] ?? 'No result yet.');
    // The full suite is a developer's (a source checkout with the test packages): elsewhere its row
    // is not shown at all.
    full.closest('.set-row').hidden = !data.suite_available;
    details.textContent = (data.details || []).join('\n'); details.hidden = !details.textContent;
    result.closest('.set-row').hidden = !result.textContent && details.hidden;
    if (running && !polling) { polling = true; setTimeout(async () => {polling = false; if (checks.isConnected) await read();}, 1500); }
  };
  const read = async () => {
    try { paint(await api('/api/system/checks')); }
    catch (_) { quick.disabled = false; full.disabled = true; result.textContent = 'Could not read check status. Reopen Settings, System to try again.'; result.closest('.set-row').hidden = false; }
  };
  const start = async kind => {
    quick.disabled = full.disabled = true; result.textContent = 'Starting checks…'; result.closest('.set-row').hidden = false;
    try {const data = await post('/api/system/checks', {kind}); paint(data); if(data.error){await read();result.textContent=data.error;}}
    catch (_) { result.textContent = 'Could not start checks. Try again.'; quick.disabled = false; }
  };
  quick.onclick = () => start('quick');
  full.onclick = () => { if (confirm('Run the complete offline test suite with one worker? Finish agent work first. It can use significant memory and disk space for up to 30 minutes.')) start('full'); };
  await read();
  // Which desktop host serves this page, if any ("" on a source checkout).
  let desktopHost = '';
  try { const meta = await api('/api/meta'); desktopHost = String((meta && meta.desktop_host) || ''); } catch (_) { }
  // The desktop app's own "open as a link": the same workspace at its local address
  // in the default browser (Backend > Open workspace in browser does the same).
  if (desktopHost) {
    const button = el('button', null, 'Open in browser'); button.type = 'button'; button.id = 'system-open-browser-button';
    button.onclick = () => requestDesktopAction('haskap://app/open-browser');
    const row = setRow('Open in your browser', 'The same workspace at its local address. The browser signs in on its own.', button);
    row.id = 'system-open-browser'; checks.append(row);
  }
  const keep = el('button', null, 'Keep data'); keep.type = 'button'; keep.id = 'system-remove-app';
  const all = el('button', 'danger', 'Remove data too'); all.type = 'button'; all.id = 'system-remove-all';
  keep.setAttribute('aria-label', 'Remove Haskap, keep its data'); all.setAttribute('aria-label', 'Remove Haskap and its local data');
  const instructions = el('div'); instructions.hidden = true; instructions.id = 'system-removal-steps';
  const removal = setRow('Remove Haskap', desktopHost ? 'Asks before removing anything. Source checkouts, custom data folders and shared tools are kept.'
    : 'Downloads a removal helper that asks before removing anything. Source checkouts, custom data folders and shared tools are kept.', keep, all);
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
        if (!data.source) throw Error(data.error || 'Could not download the removal helper.');
        const blob = new Blob([data.source], {type:'text/x-python;charset=utf-8'});
        const url = URL.createObjectURL(blob), link = el('a'); link.href = url; link.download = 'haskap-uninstall.py';
        document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
        instructions.replaceChildren(el('p', null, 'After quitting Haskap and stopping its backend, run the downloaded helper in Terminal or PowerShell:'));
        instructions.append(el('pre', null, 'python3 ~/Downloads/haskap-uninstall.py --mode ' + mode + '\n# Windows: py "$HOME/Downloads/haskap-uninstall.py" --mode ' + mode));
        instructions.append(el('p', 'dim', 'The first command only previews the removal plan. Add --execute to proceed after reviewing it. A leftover VM from an earlier build is kept unless you separately opt into VM deletion.'));
        instructions.append(el('p', 'dim', mode === 'all' ? 'Local data removal also needs the exact confirmation requested by the helper. Back up conversations and credentials you want to keep first.' : 'Your conversations, settings and any leftover VM are preserved.'));
        instructions.hidden = false;
      } catch (error) {instructions.textContent = error.message || 'Could not download the helper. Try again.'; instructions.hidden = false;}
      finally {button.disabled = false;}
    };
  }
}
