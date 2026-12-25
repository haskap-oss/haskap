// harness/ui/page/updates.js
// Purpose: In-app updates: the accent "Update to <version>" button above the sidebar's foot, its
//   progress and failure wording, the "Update ready" dialog (the command to run, with Copy), and
//   Settings > System's "Software update" row (the installed version and Check for updates).
// Used by: the desktop app's host (window.HaskapUpdates.set, desktop/electron), startApp in
//   index.html (updatesStart), drawSystemSettings (page/system_settings.js).
//
// Two sources of one state: the desktop app (GET /api/meta carries desktop_host) pushes it
// through window.HaskapUpdates.set({state, version, current, notes, progress, message,
// command}); a source installation (./setup.sh) asks the backend once, GET /api/update
// (harness.update_check), and shows an available release as state "manual". Every field is
// untrusted text: it is drawn with textContent only, the release link is kept only as
// https://github.com/haskap-oss/haskap/releases/tag/<tag> (Haskap is the same page) and the progress is clamped to 0..1. The page
// never runs a command: the button asks the desktop host (haskap://app/update) or shows the
// command to copy.

const UPDATES_CSS = `
.upd-box{margin:0 10px 6px;display:grid;gap:2px}
.upd-box[hidden]{display:none}
.upd-btn{width:100%;min-height:34px;font-weight:600;overflow-wrap:anywhere;background:var(--accent-fill);color:var(--on-accent);border:1px solid var(--accent-fill);
  border-radius:min(999px,var(--r-cap));cursor:pointer;font:inherit;font-weight:600;padding:4px 12px}
.upd-btn:hover:not(:disabled){background:var(--accent-hover);border-color:var(--accent-hover)}
.upd-btn:disabled{opacity:.7;cursor:default}
.upd-btn.bad{background:var(--st-failed);border-color:var(--st-failed);color:var(--st-on,#fff)}
.upd-new{font-size:12px;text-align:center;color:var(--dim);background:none;border:0;cursor:pointer;text-decoration:underline;padding:2px;font-family:inherit}
.upd-sum{margin:0;font-size:12px;line-height:1.4;text-align:center;color:var(--dim);overflow-wrap:anywhere}
.set-card>.upd-note{margin:0;padding:0 20px 14px}
.set-card>.upd-note[hidden]{display:none}
.set-card>.upd-note p{margin:0 0 4px;font-size:12.5px;line-height:1.4;color:var(--dim);overflow-wrap:anywhere}
.set-card>.upd-note p:last-child{margin-bottom:0}
@media(max-width:620px){.set-card>.upd-note{padding-inline:16px}}
.upd-cmd{display:flex;gap:8px;align-items:center}
.upd-cmd code{flex:1;min-width:0;padding:8px 10px;background:var(--panel);border:1px solid var(--line);border-radius:6px;overflow-wrap:anywhere;user-select:all}
`;
(() => { const s = document.createElement('style'); s.id = 'updates-css'; s.textContent = UPDATES_CSS; document.head.append(s); })();

const UPDATE_STATES = ['none', 'available', 'downloading', 'verifying', 'installing', 'manual', 'failed'];
const UPDATE_NOTES = /^https:\/\/github\.com\/haskap-oss\/[Hh]askap\/releases\/tag\/(?!\.+$)[A-Za-z0-9._+-]+$/;
// The state in force (cleaned), and what repaints when it changes (the sidebar button, the Settings row).
let updState = {state: 'none', version: '', current: '', notes: '', title: '', summary: '', progress: null, message: '', command: ''};
const updWatchers = new Set();

// Returns: raw as a text of at most max characters ('' for anything but a string).
const updText = (raw, max) => typeof raw === 'string' ? raw.slice(0, max) : '';

// Returns: the state a host or the backend sent, cleaned: a known state word, short texts, a
//   release link only under Haskap's releases, progress in 0..1 or null.
function updClean(raw){
  const r = raw && typeof raw === 'object' ? raw : {};
  const state = UPDATE_STATES.includes(r.state) ? r.state : 'none';
  const notes = updText(r.notes, 300);
  const p = typeof r.progress === 'number' && isFinite(r.progress) ? Math.min(1, Math.max(0, r.progress)) : null;
  return {state, version: updText(r.version, 64), current: updText(r.current, 64),
    notes: UPDATE_NOTES.test(notes) ? notes : '', title: updText(r.title, 140),
    summary: updText(r.summary, 400), progress: p,
    message: updText(r.message, 1000), command: updText(r.command, 500)};
}

// A wait, in words, for how long until the next update check.
function updWait(seconds){
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s >= 3600) {
    const n = Math.max(1, Math.round(s / 3600));
    return n === 1 ? T('1 hour{#until the next update check}') : T('{n} hours{#until the next update check}', {n});
  }
  if (s >= 60) {
    const n = Math.max(1, Math.round(s / 60));
    return n === 1 ? T('1 minute{#until the next update check}') : T('{n} minutes{#until the next update check}', {n});
  }
  return s === 1 ? T('1 second{#until the next update check}') : T('{n} seconds{#until the next update check}', {n});
}

// Why GitHub could not be asked. A status is shown only when this program wrote it (GitHub
// answered NNN.); anything else stays the plain sentence, so a raw error is not drawn.
function updWhy(a){
  const kind = a && a.error_kind;
  if (kind === 'rate_limit') return T("GitHub's rate limit was reached.{#why an update check failed}");
  if (kind === 'tls') return T("The connection's certificate could not be verified.{#why an update check failed}");
  if (kind === 'dns') return T("GitHub's name could not be looked up.{#why an update check failed}");
  if (kind === 'timeout') return T('GitHub did not answer in time.{#why an update check failed}');
  const said = a && typeof a.error === 'string' ? a.error : '';
  const code = /^GitHub answered (\d{3})\.$/.exec(said);
  if (code) return T('GitHub answered {code}.{#why an update check failed}', {code: code[1]});
  return T('Could not check for updates.');
}

// Why GitHub could not be asked, and how long until another check.
function updFailure(a){
  const why = updWhy(a);
  const force = a && Number(a.force_in);
  const retry = a && Number(a.retry_in);
  if (force > 0) return why + ' ' + T('You can check again in {when}.', {when: updWait(force)});
  if (retry > 0) return why + ' ' + T('Haskap will check again in {when}.', {when: updWait(retry)});
  return why;
}

// Opens the release notes in the browser (the desktop host asks before opening an outside page).
function updOpenNotes(url){ if (url) window.nativeOpen(url, '_blank', 'noopener'); }

// The "Update ready" dialog: the words the host or backend gave, the command with Copy, the notes link.
function updDialog(s){
  const {body, foot, close} = sheet(T('Update ready'));
  // The host's or backend's own words first (a .deb's "install it in your software installer");
  // else the checkout's command wording.
  const text = s.message || (s.command
    ? T('Haskap {version} is available. To update, run this command in the folder Haskap is installed in, then start Haskap again.', {version: s.version})
    : T('Haskap {version} is available.', {version: s.version}));
  body.append(el('p', null, text));
  if (s.title) body.append(el('p', null, s.title));
  if (s.summary) body.append(el('p', 'upd-sum', s.summary));
  if (s.command) {
    const row = el('div', 'upd-cmd'); row.append(el('code', null, s.command));
    const copy = el('button', 'ghost small', T('Copy')); copy.type = 'button';
    copy.onclick = async () => { try { await navigator.clipboard.writeText(s.command); copy.textContent = T('Copied'); }
      catch (e) { copy.textContent = T('Select and copy'); } setTimeout(() => { copy.textContent = T('Copy'); }, 1500); };
    row.append(copy); body.append(row);
  }
  if (s.notes) { const n = el('button', 'ghost small', T("What's new")); n.type = 'button'; n.onclick = () => updOpenNotes(s.notes); foot.append(n); }
  const ok = el('button', 'primary', T('Close')); ok.type = 'button'; ok.onclick = close; foot.append(ok);
}

// The button's words for a state, and whether it can be pressed.
function updWords(s){
  const pct = s.progress === null ? '' : Math.round(s.progress * 100);
  switch (s.state) {
    case 'available': return [T('Update to {version}', {version: s.version}), false];
    case 'downloading': return [pct === '' ? T('Downloading update…') : T('Downloading update… {percent}%', {percent: pct}), true];
    case 'verifying': return [T('Checking the update…'), true];
    case 'installing': return [T('Installing… Haskap restarts'), true];
    case 'failed': return [T('Update failed — retry'), false];
    default: return [T('Update ready'), false];
  }
}

// Draws (or hides) the sidebar's update button above its foot.
function updPaint(){
  let box = $('#upd-box');
  if (!box) {
    const foot = $('.side .foot');
    if (!foot) return;
    box = el('div', 'upd-box'); box.id = 'upd-box'; box.dataset.part = 'update-box'; box.hidden = true;
    foot.parentNode.insertBefore(box, foot);
  }
  const s = updState;
  box.replaceChildren(); box.hidden = s.state === 'none';
  if (s.state === 'none') return;
  const [words, busy] = updWords(s);
  const b = el('button', 'upd-btn' + (s.state === 'failed' ? ' bad' : '')); uiSay(b, words, busy); uiInStep(b); b.type = 'button'; b.id = 'upd-btn';
  b.disabled = busy; if (s.state === 'failed' && s.message) b.title = s.message;
  b.onclick = () => { if (s.state === 'manual') updDialog(s); else requestDesktopAction('haskap://app/update'); };
  box.append(b);
  if (!busy && s.state !== 'failed') {
    if (s.title) box.append(el('p', 'upd-sum', s.title));
    if (s.summary) box.append(el('p', 'upd-sum', s.summary));
  }
  if (s.notes && !busy && s.state !== 'failed') { const n = el('button', 'upd-new', T("What's new")); n.type = 'button'; n.onclick = () => updOpenNotes(s.notes); box.append(n); }
}

window.HaskapUpdates = {
  // Called by the desktop host with the update's state; repaints the button and the Settings row.
  set(raw){ updState = updClean(raw); updPaint(); updWatchers.forEach(f => { try { f(updState); } catch (e) { /* a closed page */ } }); },
};

// Whether the backend sits behind a desktop app (GET /api/meta's desktop_host); null until known.
let updDesktop = null;
async function updHost(){
  if (updDesktop === null) { try { updDesktop = Boolean((await api('/api/meta')).desktop_host); } catch (e) { return false; } }
  return updDesktop;
}

// Returns: the backend's answer (GET /api/update) as the page's state: "manual" when a newer
//   release exists; {enabled:false} and errors as state "none" with the answer kept apart.
async function updAsk(force){
  const a = await api('/api/update' + (force ? '?force=1' : ''));
  if (a && a.available) HaskapUpdates.set({state: 'manual', version: a.latest, current: a.current, notes: a.notes, title: a.title, summary: a.summary, command: a.command, message: a.message});
  return a;
}

// Once, when the page starts: a source installation asks the backend whether a newer release exists.
async function updatesStart(){
  if (await updHost()) return;
  try { await updAsk(false); } catch (e) { /* offline: no button */ }
}

// Settings > System: the installed version and Check for updates, as rows of card ``into`` (System's
// This installation) when given, else a card of its own on ``page``. In the desktop app the check
// is the host's (the answer comes back through HaskapUpdates.set); otherwise the backend's.
async function drawUpdateSettings(page, into){
  let version = '';
  try { version = (await api('/api/meta')).version || ''; } catch (e) { /* shown without */ }
  const card = into || setCard(T('Software update'), null, 'update-card');
  const btn = el('button', null, T('Check for updates')); btn.type = 'button'; btn.id = 'update-check';
  const status = setStatus('update-status');
  const note = el('div', 'upd-note'); note.id = 'update-note'; note.hidden = true;
  const showNote = (title, summary) => {
    note.replaceChildren();
    if (title) note.append(el('p', null, title));
    if (summary) note.append(el('p', null, summary));
    note.hidden = !title && !summary;
  };
  const say = s => {
    const w = {none: T('Haskap is up to date.'), available: T('Version {version} is available.', {version: s.version}),
      downloading: T('Downloading update…'), verifying: T('Checking the update…'), installing: T('Installing… Haskap restarts'),
      manual: T('Version {version} is available.', {version: s.version}), failed: T('Update failed — retry')};
    uiSay(status, w[s.state] || '', updWords(s)[1]);
    showNote(s.title, s.summary);
  };
  // Forgotten at the first state after the card left the page (no observer kept running).
  const watch = s => { if (!document.contains(card)) { updWatchers.delete(watch); return; } say(s); };
  updWatchers.add(watch);
  btn.onclick = async () => {
    uiSay(status, T('Checking…'));
    // The desktop host answers with its own dialog (and set(), whose none says "up to date"); a
    // check it skips or that fails pushes nothing, so "Checking…" is not left standing.
    if (await updHost()) { requestDesktopAction('haskap://app/update-check'); status.textContent = ''; return; }
    btn.disabled = true;
    try {
      const a = await updAsk(true);
      status.textContent = !a.enabled ? T('Update checks are turned off.') : a.error ? updFailure(a)
        : a.available ? T('Version {version} is available.', {version: a.latest}) : T('Haskap is up to date.');
      showNote(a.available ? (a.title || '') : '', a.available ? (a.summary || '') : '');
    } catch (e) { status.textContent = T('Could not check for updates.'); }
    btn.disabled = false;
  };
  const rows = [setRow(T('Installed: {version}', {version: version || '?'}), null, btn), setRow(null, null, status), note];
  rows[1].id = 'update-status-row'; rows[1].hidden = !status.textContent;
  new MutationObserver(() => { rows[1].hidden = !status.textContent; }).observe(status, {childList: true, characterData: true, subtree: true});
  card.append(...rows);
  if (!into) page.append(card);
  if (updState.state !== 'none') say(updState);
}
