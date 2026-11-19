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
async function drawSystemSettings(page) {
  await drawStorageSettings(page);
  if (typeof drawAppInstall === 'function') await drawAppInstall(page);   // the Mac app only (page/app_install.js)
  const checks = el('section', 'pcard'); checks.id = 'system-checks';
  checks.append(el('h3', null, 'Check your installation'),
    el('p', 'dim', platformText('Installation checks verify the files, dependencies and sandbox on the execution computer. They do not contact models or test your accounts.')));
  const controls = el('div', 'row');
  const quick = el('button', null, 'Run installation checks'); quick.type = 'button'; quick.id = 'system-check-quick';
  const full = el('button', 'ghost', 'Run full test suite'); full.type = 'button'; full.id = 'system-check-full';
  const result = el('p', 'dim'); result.id = 'system-check-result'; result.setAttribute('role', 'status');
  const note = el('p', 'dim small', 'The full suite uses one worker, requires the optional developer package and may take up to 30 minutes. It does not call live model providers.');
  const details = el('pre'); details.hidden = true; details.setAttribute('aria-label', 'Test summary');
  controls.append(quick, full); checks.append(controls, result, note, details); page.append(checks);
  let polling = false;
  const paint = data => {
    const running = data.state === 'running'; quick.disabled = running;
    full.disabled = running || !data.suite_available;
    const label = data.kind === 'full' ? 'Full test suite' : 'Installation checks';
    result.textContent = data.error || ({idle:'Ready to check.', running:label + ' running… You can leave this page.',
      cancelled:label + ' cancelled.', passed:label + ' passed.', failed:label + ' failed. Check the installation and developer test logs before relying on this version.',
      timed_out:label + ' reached its time limit; no passing result is available.'}[data.state] || 'No result yet.');
    if (!data.suite_available) note.textContent = 'The complete suite is available from a source installation with the optional developer package and test dependencies. Keep signed app bundles intact. Installation checks remain available here.';
    details.textContent = (data.details || []).join('\n'); details.hidden = !details.textContent;
    if (running && !polling) { polling = true; setTimeout(async () => {polling = false; if (checks.isConnected) await read();}, 1500); }
  };
  const read = async () => {
    try { paint(await api('/api/system/checks')); }
    catch (_) { quick.disabled = false; full.disabled = true; result.textContent = 'Could not read check status. Reopen Settings, System to try again.'; }
  };
  const start = async kind => {
    quick.disabled = full.disabled = true; result.textContent = 'Starting checks…';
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
    const open = el('section', 'pcard'); open.id = 'system-open-browser';
    open.append(el('h3', null, 'Open in your browser'),
      el('p', 'dim', 'Open this same workspace at its local address in your default browser. The browser keeps its own sign-in: use your owner email address there.'));
    const button = el('button', null, 'Open workspace in browser'); button.type = 'button'; button.id = 'system-open-browser-button';
    button.onclick = () => requestDesktopAction('haskap://app/open-browser');
    open.append(button); page.append(open);
  }
  const removal = el('section', 'pcard'); removal.id = 'system-removal';
  const actions = el('div', 'row'), instructions = el('div'); instructions.hidden = true;
  if (desktopHost) {
    // Direct removal, entirely inside the app: no helper to download, no terminal.
    // macOS/Linux remove the app themselves; Windows drives its registered
    // uninstaller through the same confirmation and receipt.
    removal.append(el('h3', null, 'Remove Haskap'),
      el('p', 'dim', 'Removal runs directly from this app: confirm on the screen that opens, and Haskap stops its backend, quits and removes itself. A receipt is written to your home folder. Source repositories, custom data locations and shared tools are kept.'));
    for (const [mode, label] of [['app','Remove app · keep data'], ['all','Remove app and local data']]) {
      const button = el('button', 'ghost', label); button.type = 'button'; button.id = 'system-remove-' + mode;
      button.onclick = () => requestDesktopAction('haskap://app/remove?mode=' + mode);
      actions.append(button);
    }
    removal.append(actions);
  } else {
    removal.append(el('h3', null, 'Remove Haskap'), el('p', 'dim', 'Download the removal helper, quit Haskap and stop its backend, then run it on your computer. It asks for confirmation before removing anything. Source checkouts, custom data folders and shared tools are kept.'));
    for (const [mode, label] of [['app','Remove app · keep data'], ['all','Remove app and local data']]) {
      const button = el('button', 'ghost', label); button.type = 'button'; button.id = 'system-remove-' + mode;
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
      actions.append(button);
    }
    removal.append(actions, instructions);
  }
  page.append(removal);
}
