// harness/ui/page/entry_setup.js
// Purpose: An installed catalog entry's Setup, in its catalog pop-up (#catalog/<id>), shown only
//   once it is installed (an uninstalled entry shows its facts, Risk and Install alone): its own
//   accounts (each Connected or Not connected, Connect opening the Connect pop-up: what it lets
//   the entry do, the steps to get the token, a field per value, Save posting them once and
//   clearing the fields; never a value shown back, only a masked tail), its long-lived services
//   (Start, or Running with Open run, where Stop is), its scheduled jobs, what it keeps (its
//   memory and skill files, each opening rendered as Markdown; the packages it installed with
//   their sha256), the platforms it runs on, and Delete what it keeps. Also: Settings' one
//   generic row of the installed entries with something to set up (none: no row), Settings >
//   Memory's entries' memory under each entry's name, and the Connect in place a plan or run
//   card shows for an account a step needs that is not connected (entryAccountsInline), with one
//   quiet line of the optional ones (entryOptionalAccounts). Each account row says whether the
//   entry needs it (for what) or what it adds, and when its service bills the person outside
//   the spending limit; Settings counts only the needed ones. A skill pack's own account with
//   its vendor has Sign in (entrySigninBox: the vendor's own sign-in in a sandbox of its own, a
//   window on your screen or a guided terminal here, never a command or path to copy).
//   A licence the entry asks to be accepted before it is installed (Google's Android SDK
//   licence) is the one part shown before then too: its text, Accept (POST
//   /api/entries/<id>/licence/accept with the shown text's sha256), and once accepted, who
//   accepted it and when; a licence that changed since is asked again.
// Used by: page/catalog.js (catalogWorkflow: drawEntrySetup), index.html drawSystemSection
//   (drawInstalledEntriesRow), page/memory.js (drawEntryMemory), page/plan.js
//   (entryAccountsInline); reads GET /api/entries/<id>/setup, /api/entries/<id>/home-file,
//   /api/entry-setup, /api/entry-memory, /api/entry-signin/<id> and POSTs
//   /api/entry-signin/<id>[/signout|/answer|/cancel], /api/entry-accounts/<id>[/disconnect],
//   /api/entries/<id>/services/<point>/start, /api/entries/<id>/home/delete
//   (harness.ui.entry_accounts_routes, harness.ui.entry_setup_routes).

const ENTRY_SETUP_CSS = `
.es-setup{display:grid;gap:12px;margin-top:16px}.es-setup h4{margin:0}
.es-group{display:grid;gap:6px}.es-group h5{margin:0;font-size:13px;color:var(--dim);font-weight:500}
.es-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:14px}
.es-row .es-grow{flex:1 1 200px;min-width:0}
.es-files{display:flex;gap:6px;flex-wrap:wrap}
.es-mono{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere}
.es-inline{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:13.5px;margin:6px 0}
.es-signin{display:grid;gap:8px;min-width:0}.es-signin p{margin:0}
.es-signin .set-steps,.es-signin ol{margin:0}
.es-signin-log{max-height:220px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:12px;margin:0;padding:10px;
  border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel);color:var(--ink)}
.es-sums summary{cursor:pointer;font-size:12.5px}.es-sums .es-mono{margin-top:3px}
.es-optional{margin:6px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.es-optional .link{font-size:inherit;padding:0;min-height:0}
.es-licence-text{max-height:260px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:12px;margin:0;padding:10px;border:1px solid var(--line, rgba(127,127,127,.3));border-radius:8px}
`;
(() => { const st = document.createElement('style'); st.textContent = ENTRY_SETUP_CSS; document.head.append(st); })();

// Returns: a status tag for account a (Connected or Not connected).
function entryAccountTag(a){
  const t = setTag(a.connected ? 'Connected' : 'Not connected', a.connected ? 'ok' : '');
  t.dataset.part = 'entry-account-state'; return t;
}

// Opens account a's Connect pop-up: what it is for, the steps, a field per value and Save; when
// connected, its masked values and Disconnect too. done(account) is told each change.
function entryAccountPop(a, done){
  const s = setPop((a.connected ? '' : 'Connect ') + a.name, {part: 'entry-account-pop'});
  s.wrap.dataset.account = a.id;
  s.body.append(el('p', null, a.what));
  if ((a.steps || []).length) s.body.append(setSteps(a.steps));
  if (a.url) { const p = el('p'), l = el('a', null, 'Where to get it'); l.href = a.url; l.target = '_blank'; l.rel = 'noopener noreferrer'; p.append(l); s.body.append(p); }
  const form = el('form', 'entry-account-form'); form.dataset.part = 'entry-account-form';
  const inputs = {};
  for (const f of a.fields || []) {
    const lab = el('label', 'set-field'); const span = el('span', null, f.label + (f.required ? '' : ' (optional)'));
    const inp = el('input'); inp.type = f.secret ? 'password' : 'text'; inp.autocomplete = 'off';
    inp.name = f.env; inp.dataset.part = 'entry-account-field';
    inp.placeholder = f.set ? (f.secret ? 'Saved (' + f.masked + '). Paste to replace' : f.masked) : '';
    inputs[f.env] = inp; lab.append(span, inp); form.append(lab);
  }
  const msg = setStatus('entry-account-msg-' + a.id);
  const save = el('button', 'primary', 'Save'); save.type = 'submit'; save.dataset.part = 'entry-account-save';
  const row = el('div', 'row pactions'); row.append(save);
  let disc = null;
  if (a.connected) { disc = el('button', 'danger', 'Disconnect'); disc.type = 'button'; disc.dataset.part = 'entry-account-disconnect'; row.append(disc); }
  form.append(row, msg); s.body.append(form);
  form.onsubmit = async ev => {
    ev.preventDefault();
    const values = {};
    for (const [k, inp] of Object.entries(inputs)) if (inp.value.trim()) values[k] = inp.value.trim();
    if (!Object.keys(values).length) { msg.textContent = 'Paste a value to save.'; return; }
    save.disabled = true;
    try {
      const out = await post('/api/entry-accounts/' + a.id, {values});
      for (const inp of Object.values(inputs)) inp.value = '';
      if (out.error) { msg.textContent = out.error; return; }
      if (done) done(out.account);
      msg.textContent = out.account.connected ? 'Connected.' : 'Saved. Fill in the rest to connect it.';
      if (out.account.connected) setTimeout(s.close, 600);
    } catch (err) { msg.textContent = 'Could not save. ' + err; }
    finally { save.disabled = false; }
  };
  if (disc) disc.onclick = async () => {
    disc.disabled = true;
    try { const out = await post('/api/entry-accounts/' + a.id + '/disconnect', {}); if (done) done(out.account); s.close(); }
    catch (err) { msg.textContent = 'Could not disconnect. ' + err; disc.disabled = false; }
  };
  setTimeout(() => { const f = form.querySelector('input'); if (f) f.focus(); }, 0);
}

// What a billed account's row says (harness.entries.accounts.BILLED_WORDS).
const ENTRY_BILLED = 'Billed to your account, outside your spending limit.';

// Returns: account a's row in a Setup: its name, "Needed for <feature>" or "Optional: <what it
// adds>", that it is billed outside your spending limit when it is, its tag, Connect or Change.
function entryAccountRow(a, redraw){
  const r = el('div', 'es-row'); r.dataset.part = 'entry-account'; r.dataset.account = a.id; r.dataset.connected = a.connected ? '1' : '0';
  r.dataset.required = a.required ? '1' : '0';
  const g = el('div', 'es-grow');
  const why = a.why || a.what || '';
  const use = el('div', 'dim', a.required ? 'Needed for ' + why.charAt(0).toLowerCase() + why.slice(1) : 'Optional: ' + why);
  use.dataset.part = 'entry-account-use';
  g.append(el('b', null, a.name), use);
  if (a.billed) { const b = el('div', 'dim', ENTRY_BILLED); b.dataset.part = 'entry-account-billed'; g.append(b); }
  const b = el('button', 'small', a.connected ? 'Change' : 'Connect'); b.type = 'button'; b.dataset.part = 'entry-account-connect';
  b.setAttribute('aria-label', (a.connected ? 'Change ' : 'Connect ') + a.name);
  b.onclick = () => entryAccountPop(a, () => redraw());
  r.append(g, entryAccountTag(a), b); return r;
}

// ---- A skill pack's own account with its vendor: Sign in, run in a sandbox of its own ----
// (GET/POST /api/entry-signin/<id>..., harness.entries.vendor_signin_session.) A "window" sign-in
// opens the vendor's own window on your screen; a "terminal" one shows its words here, with one
// field for its next answer (a password field when it asks for one). Nothing typed is kept.

// A corner notification that entry's sign-in with vendor ended signed in (or out).
function entrySigninToast(words){
  if (!document.querySelector('#toasts') || typeof toastLife !== 'function') { announce(words); return; }
  const t = el('div', 'toast'); t.setAttribute('role', 'status'); t.dataset.part = 'entry-signin-toast';
  const body = el('div', 'tb'); body.append(el('div', 'tt', words));
  const x = el('button', 'icon ghost x', '×'); x.setAttribute('aria-label', 'Dismiss'); x.onclick = ev => { ev.stopPropagation(); t.remove(); };
  t.append(el('span', 'dot ok'), body, x); t.onclick = () => t.remove();
  document.querySelector('#toasts').append(toastLife(t, 12000));
}

// Returns: the Sign in box of entry id's own account a (its sign-in card: harness.entries.
// vendor_signins.card): its state (Signed in; Not signed in, for one it needs; "Optional: <what
// signing in adds>"), then Sign in (its question's field first when it asks one), or Sign out
// (Open <vendor> for a window sign-in) once signed in; while one runs, what it says, and for a
// terminal sign-in its words with one answer field, Send and Stop. done(view) after one ends.
function entrySigninBox(id, a, done){
  const box = el('div', 'es-signin'); box.dataset.part = 'entry-signin'; box.dataset.entry = id;
  const url = '/api/entry-signin/' + encodeURIComponent(id);
  let timer = null, last = '';
  const stopPoll = () => { if (timer) clearTimeout(timer); timer = null; };
  const poll = () => { stopPoll(); timer = setTimeout(async () => {
    if (!box.isConnected) return;
    const v = await api(url).catch(() => null);
    if (v) show(v); }, 1500); };
  const idle = (said, problem) => {
    box.textContent = ''; box.dataset.state = 'idle';
    const head = el('div', 'es-row');
    const tag = setTag(a.signed_in ? 'Signed in' : a.required ? 'Not signed in' : 'Optional', a.signed_in ? 'ok' : '');
    tag.dataset.part = 'entry-signin-state'; head.append(tag);
    if (!a.signed_in && !a.required && a.adds) { const o = el('span', 'dim', a.adds); o.dataset.part = 'entry-signin-optional'; head.append(o); }
    box.append(head);
    if (said) { const p = el('p', problem ? 'problem' : 'dim', said); p.dataset.part = 'entry-signin-said'; p.setAttribute('role', problem ? 'alert' : 'status'); box.append(p); }
    if (!a.can_sign_in) { box.append(el('p', 'dim', 'Install it first; then you can sign in here.')); return; }
    if (!a.signed_in && (a.steps || []).length) { const s = setSteps(a.steps); s.dataset.part = 'entry-signin-steps'; box.append(s); }
    const row = el('div', 'es-row');
    let answer = null;
    if (!a.signed_in && a.asks) {
      const lab = el('label', 'set-field es-grow'); lab.append(el('span', null, a.asks));
      answer = el('input'); answer.type = 'text'; answer.autocomplete = 'username'; answer.dataset.part = 'entry-signin-ask';
      lab.append(answer); row.append(lab);
    }
    const act = a.signed_in ? (a.how === 'window' ? 'Open ' + a.vendor : a.can_sign_out ? 'Sign out' : '') : 'Sign in to ' + a.vendor;
    if (act) {
      const b = el('button', a.signed_in ? 'ghost small' : 'primary small', act); b.type = 'button'; b.dataset.part = a.signed_in && a.how !== 'window' ? 'entry-signout' : 'entry-signin-button';
      b.onclick = async () => {
        if (answer && !answer.value.trim()) { answer.focus(); return; }
        b.disabled = true;
        const out = await post(url + (a.signed_in && a.how !== 'window' ? '/signout' : ''), answer ? {answer: answer.value.trim()} : {}).catch(e => reachError(e));
        if (!out || out.error) { idle((out && out.error) || 'It could not start.', true); return; }
        show(out);
      };
      row.append(b);
    }
    if (row.childNodes.length) box.append(row);
  };
  const show = v => {
    if (v.state !== 'running') {
      stopPoll();
      const was = a.signed_in; a.signed_in = !!v.signed_in;
      if (v.state !== 'idle' && last === 'running') {
        if (a.signed_in !== was || a.signed_in) entrySigninToast(a.signed_in ? 'Signed in to ' + a.vendor : 'Signed out of ' + a.vendor);
        if (done) done(v);
      }
      last = v.state; idle(v.state === 'idle' ? '' : v.said, v.state !== 'idle' && !v.signed_in && v.action !== 'signout');
      return;
    }
    last = 'running'; box.dataset.state = 'running';
    const keep = box.querySelector('[data-part=entry-signin-answer]');
    const typed = keep ? keep.value : '', focused = keep && document.activeElement === keep;
    box.textContent = '';
    const said = el('p', null, v.said); said.dataset.part = 'entry-signin-said'; said.setAttribute('role', 'status'); box.append(said);
    if (v.how === 'terminal') {
      const log = el('pre', 'es-signin-log'); log.dataset.part = 'entry-signin-log'; log.tabIndex = 0;
      log.setAttribute('aria-label', a.vendor + '’s sign-in'); log.textContent = (v.lines || []).slice(-40).join('\n') + (v.prompt ? '\n' + v.prompt : '');
      box.append(log); setTimeout(() => { log.scrollTop = log.scrollHeight; }, 0);
      for (const l of v.links || []) { const p = el('p'), aa = el('a', null, 'Open ' + a.vendor + '’s sign-in page'); aa.href = l; aa.target = '_blank'; aa.rel = 'noopener noreferrer'; aa.dataset.part = 'entry-signin-link'; p.append(aa); box.append(p); }
      if (v.can_answer) {
        const form = el('form', 'es-row'); form.dataset.part = 'entry-signin-form';
        const lab = el('label', 'set-field es-grow'); lab.append(el('span', null, v.secret ? 'Password (sent to ' + a.vendor + ', never kept)' : 'Your answer'));
        const inp = el('input'); inp.type = v.secret ? 'password' : 'text'; inp.autocomplete = 'off'; inp.dataset.part = 'entry-signin-answer';
        inp.value = typed; lab.append(inp);
        const send = el('button', 'primary small', 'Send'); send.type = 'submit'; send.dataset.part = 'entry-signin-send';
        form.append(lab, send);
        form.onsubmit = async ev => { ev.preventDefault(); send.disabled = true;
          const out = await post(url + '/answer', {text: inp.value}).catch(e => reachError(e)); inp.value = '';
          if (out && !out.error) show(out); else { send.disabled = false; said.textContent = (out && out.error) || 'It could not be sent.'; } };
        box.append(form);
        if (focused) setTimeout(() => inp.focus(), 0);
      }
    }
    const stop = el('button', 'ghost small', 'Stop'); stop.type = 'button'; stop.dataset.part = 'entry-signin-stop';
    stop.onclick = async () => { stop.disabled = true; const out = await post(url + '/cancel', {}).catch(e => reachError(e)); if (out && !out.error) show(out); };
    const r = el('div', 'es-row'); r.append(stop); box.append(r);
    poll();
  };
  idle('');
  // One already under way in this Haskap (opened elsewhere) is shown as it is.
  api(url).then(v => { if (v && v.state === 'running') show(v); }).catch(() => {});
  return box;
}

// A memory or skill file of entry id's home in a pop-up, rendered as Markdown.
async function entryHomeFilePop(id, name, path){
  const s = setPop(name + ' · ' + entryHomeWords(path), {wide: true, part: 'entry-home-file-pop'});
  const doc = el('div', 'mem-doc'); doc.dataset.part = 'entry-home-doc'; s.body.append(doc);
  try {
    const d = await api('/api/entries/' + encodeURIComponent(id) + '/home-file?path=' + encodeURIComponent(path));
    doc.append(md(d.text || ''));
  } catch (e) { doc.append(el('p', 'problem', 'Could not read it. ' + e)); }
  const close = el('button', 'primary', 'Close'); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// Returns: the checksums of packages list ([{name, version, sha256?, commit?}]) behind a
// "Checksums" details, one line each ("name version · sha256 …" or "· commit …"), never on the
// rows themselves.
function entryChecksums(list){
  const d = el('details', 'es-sums'); d.dataset.part = 'entry-checksums';
  d.append(el('summary', 'dim', 'Checksums'));
  for (const p of list || []) {
    const sum = p.commit ? 'commit ' + p.commit : p.sha256 ? 'sha256 ' + p.sha256 : '';
    if (sum) d.append(el('div', 'es-mono', p.name + ' ' + p.version + ' · ' + sum));
  }
  return d;
}

// Returns: what a file of an entry's home is called on its chip, in words: "Skill: greet" for a
// skill's SKILL.md, "Memory: MEMORY" for a memory file (never its folder path).
function entryHomeWords(path){
  const parts = String(path).split('/');
  if (/^skill\.md$/i.test(parts[parts.length - 1]) && parts.length > 1) return 'Skill: ' + parts[parts.length - 2];
  return 'Memory: ' + parts[parts.length - 1].replace(/\.md$/i, '');
}

// Returns: a chip that opens file path of entry id's home (its name e.name).
function entryHomeChip(id, name, path){
  const b = el('button', 'ghost small', entryHomeWords(path)); b.type = 'button';
  b.dataset.part = 'entry-home-file'; b.dataset.path = path;
  b.onclick = () => entryHomeFilePop(id, name, path); return b;
}

// Returns: the Licence group of a Setup for licence l of entry e (harness.entries.licence_accept):
// its text to read, and Accept, or who accepted it and when. done(licence) is told an acceptance.
function entryLicenceGroup(e, l, done){
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-licence';
  g.dataset.accepted = l.accepted ? '1' : '0';
  g.append(el('h5', null, 'Licence to accept'));
  const head = el('div', 'es-row');
  head.append(el('b', 'es-grow', l.title), setTag(l.accepted ? 'Accepted' : 'Not accepted', l.accepted ? 'ok' : ''));
  g.append(head);
  if (l.accepted) {
    const when = (l.accepted_at || '').replace('T', ' ').replace('+00:00', ' UTC');
    const p = el('p', 'dim', 'Accepted by ' + (l.accepted_by || 'you') + (when ? ' on ' + when : '') + '.');
    p.dataset.part = 'entry-licence-who'; g.append(p);
  } else {
    g.append(el('p', 'dim', (l.changed ? 'The licence changed since you accepted it. ' : '')
      + 'Haskap installs ' + e.name + ' only after you read and accept this licence.'));
  }
  if (l.problem) { const p = el('p', 'problem', l.problem); p.dataset.part = 'entry-licence-problem'; g.append(p); }
  if (l.text) {
    const t = el('pre', 'es-licence-text', l.text); t.dataset.part = 'entry-licence-text';
    t.tabIndex = 0; t.setAttribute('aria-label', l.title); g.append(t);
  }
  if (!l.accepted && l.text) {
    const row = el('div', 'es-row');
    const b = el('button', 'primary small', 'Accept'); b.type = 'button'; b.dataset.part = 'entry-licence-accept';
    const msg = el('span', 'dim'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-licence-msg';
    b.onclick = async () => { b.disabled = true; msg.textContent = 'Saving…';
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/licence/accept', {sha256: l.sha256}).catch(x => ({error: String(x)}));
      if (!out || out.error || !out.licence) { b.disabled = false; msg.textContent = (out && out.error) || 'It could not be saved.'; return; }
      if (done) done(out.licence); };
    row.append(b, msg); g.append(row);
  }
  return g;
}

// Draws entry e's Setup into box (after its facts): an installed one's, or, for one not
// installed, the licence it asks to be accepted before it is installed (nothing when none).
async function drawEntrySetup(box, e){
  box.textContent = '';
  if (!e.installed && !e.licence_accept) return;
  let d; try { d = await api('/api/entries/' + encodeURIComponent(e.id) + '/setup'); } catch (_) { return; }
  const s = d.setup; if (!s) return;
  const sec = el('section', 'es-setup'); sec.dataset.part = 'entry-setup'; sec.id = 'entry-setup-' + e.id;
  const h = el('h4', null, 'Setup'); h.id = 'entry-setup-h-' + e.id; sec.setAttribute('aria-labelledby', h.id); sec.append(h);
  const redraw = () => drawEntrySetup(box, e);
  const group = (title, part) => { const g = el('div', 'es-group'); g.dataset.part = part; g.append(el('h5', null, title)); sec.append(g); return g; };
  if (s.licence) sec.append(entryLicenceGroup(e, s.licence, l => { if (e.licence_accept) e.licence_accept.accepted = l.accepted; redraw(); }));
  if (!s.installed) { box.append(sec); return; }
  if ((s.accounts || []).length) {
    const g = group('Accounts', 'entry-setup-accounts');
    for (const a of s.accounts) g.append(entryAccountRow(a, redraw));
  }
  if ((s.services || []).length) {
    const g = group('Services', 'entry-setup-services');
    for (const sv of s.services) {
      const run = (d.running || {})[sv.id];
      const r = el('div', 'es-row'); r.dataset.part = 'entry-service'; r.dataset.service = sv.id;
      const gg = el('div', 'es-grow'); gg.append(el('b', null, sv.summary));
      const msg = el('span', 'dim'); msg.setAttribute('role', 'status');
      r.append(gg, setTag(run ? 'Running' : 'Stopped', run ? 'ok' : ''));
      if (run) {
        const o = el('button', 'small', 'Open run (Stop is there)'); o.type = 'button'; o.dataset.part = 'entry-service-open';
        o.onclick = () => { if (catalogPop) catalogPop.dismiss(false); open('entryrun', run); }; r.append(o);
      } else {
        const b = el('button', 'small primary', 'Start'); b.type = 'button'; b.dataset.part = 'entry-service-start';
        b.onclick = async () => { b.disabled = true; msg.textContent = 'Starting…';
          const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/services/' + sv.id + '/start', {}).catch(x => ({error: String(x)}));
          if (!out || out.error || !out.run_id) { b.disabled = false; msg.textContent = (out && out.error) || 'It could not be started.'; return; }
          redraw(); };
        r.append(b);
      }
      r.append(msg); g.append(r);
    }
  }
  if ((s.schedules || []).length) {
    const g = group('Scheduled jobs (Haskap starts a run at each time)', 'entry-setup-schedules');
    for (const j of s.schedules) {
      const r = el('div', 'es-row'); r.dataset.part = 'entry-schedule';
      r.append(el('span', 'es-grow', j.name || j.id), el('span', 'dim', (j.schedule || '') + (j.next ? ' · next ' + j.next : '')),
        setTag(j.enabled ? 'Runs on schedule' : 'Paused', j.enabled ? 'ok' : ''));
      g.append(r);
    }
  }
  if (s.home) {
    const g = group('What it keeps across runs', 'entry-setup-home');
    const files = el('div', 'es-files'); files.dataset.part = 'entry-setup-files';
    for (const p of s.memory || []) files.append(entryHomeChip(e.id, e.name, p));
    for (const p of s.skills || []) files.append(entryHomeChip(e.id, e.name, p));
    g.append(files.childNodes.length ? files : el('p', 'dim', 'Nothing yet: its memory and skills appear here after its runs.'));
    if ((s.packages || []).length) {
      const pk = el('div'); pk.dataset.part = 'entry-setup-packages';
      pk.append(el('div', 'dim', 'Packages it installed, each checked before it was installed'));
      for (const p of s.packages) pk.append(el('div', null, p.name + ' ' + p.version));
      pk.append(entryChecksums(s.packages));
      g.append(pk);
    }
    const ex = s.extras || {};
    if ((ex.available || []).length || (ex.installed || []).length || (ex.refused || []).length || (ex.own || []).length) {
      const xg = el('div'); xg.dataset.part = 'entry-setup-extras';
      xg.append(el('div', 'dim', 'Python extras (only what its own lock pins, each checked before it was installed)'));
      for (const p of ex.installed || []) { const r = el('div', null, p.name + ' ' + p.version + (p.source ? ' · built from source' : '') + (p['for'] ? ' · for ' + p['for'] : '')); r.dataset.part = 'entry-extra'; if (p.source) r.dataset.source = '1'; xg.append(r); }
      if ((ex.installed || []).length) xg.append(entryChecksums(ex.installed));
      if ((ex.own || []).length) {
        const o = el('div', 'es-mono', 'Added by its own installer when a tool asked: ' + ex.own.join(', ') + ' (every file checked against its lock)');
        o.dataset.part = 'entry-extra-own'; xg.append(o);
      }
      if ((ex.available || []).length) {
        const row = el('div', 'es-row');
        const pick = el('select'); pick.dataset.part = 'entry-extra-pick'; pick.setAttribute('aria-label', 'Python extra to add');
        for (const n of ex.available) { const o = el('option', null, n); o.value = n; pick.append(o); }
        const add = el('button', 'small', 'Add extra'); add.type = 'button'; add.dataset.part = 'entry-extra-add';
        const msg = el('span', 'dim'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-extra-msg';
        add.onclick = async () => { add.disabled = true; msg.textContent = 'Checking it against its lock…';
          const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/extras', {request: 'hermes-agent[' + pick.value + ']'}).catch(x => ({error: String(x)}));
          if (!out || out.error || !out.run_id) { add.disabled = false; msg.textContent = (out && out.error) || 'It could not be installed.'; return; }
          msg.textContent = 'Installing in a run of its own' + ((out.source || []).length ? ' (building ' + out.source.join(', ') + ' from source)' : '') + '; it is listed here when the run ends.';
          const o = el('button', 'small', 'Open run'); o.type = 'button'; o.dataset.part = 'entry-extra-run';
          o.onclick = () => { if (catalogPop) catalogPop.dismiss(false); open('entryrun', out.run_id); }; row.append(o); };
        row.append(pick, add, msg); xg.append(row);
      }
      for (const r of (ex.refused || []).slice(0, 10)) {
        const d = el('div', 'problem'); d.dataset.part = 'entry-extra-refused';
        d.textContent = 'Refused ' + r.request + (r.where === 'run' ? ' (asked in a run)' : '') + ': ' + r.why;
        xg.append(d);
      }
      g.append(xg);
    }
    if (s.has_data) {
      const del = el('button', 'danger small', 'Delete what it keeps'); del.type = 'button'; del.dataset.part = 'entry-setup-delete';
      const ask = el('span', 'dim'); ask.setAttribute('role', 'status');
      del.onclick = async () => {
        if (del.dataset.armed !== '1') { del.dataset.armed = '1'; del.textContent = 'Delete its memory, skills, jobs and packages?'; ask.textContent = 'This cannot be undone.'; return; }
        del.disabled = true;
        const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/home/delete', {confirm: true}).catch(x => ({error: String(x)}));
        if (out && out.error) { ask.textContent = out.error; del.disabled = false; return; }
        redraw();
      };
      const row = el('div', 'es-row'); row.append(del, ask); g.append(row);
    }
  }
  // Where it runs is one of its page's rows (and on its card), not repeated here.
  box.append(sec);
}

// Settings: one row of the installed entries with something to set up, each a link to its
// Setup; no row when there is none.
async function drawInstalledEntriesRow(page){
  let d; try { d = await api('/api/entry-setup'); } catch (_) { return; }
  const list = d.entries || []; if (!list.length) return;
  const card = setCard('Installed entries', null, 'settings-group-installed-entries');
  card.dataset.part = 'installed-entries';
  const links = el('div', 'es-files');
  for (const x of list) {
    // Only the accounts an entry needs are counted; optional ones are on one quiet line below.
    const b = el('button', 'ghost small', x.name + ((x.missing || []).length ? ' · ' + x.missing.length + ' to connect' : ''));
    b.type = 'button'; b.dataset.part = 'installed-entry-link'; b.dataset.entry = x.id;
    if ((x.missing || []).length) b.title = 'Needs ' + x.missing.join(', ');
    b.onclick = () => open('catalog', x.id); links.append(b);
  }
  const box = el('div'); box.append(links);
  const optional = [...new Set(list.flatMap(x => x.optional || []))];
  if (optional.length) {
    const p = el('p', 'es-optional', 'Optional: ' + optional.join(', ')); p.dataset.part = 'installed-entries-optional';
    box.append(p);
  }
  card.append(setRow('Set up what an entry uses', 'Accounts, services, scheduled jobs and what it keeps, on each entry’s page.', box));
  page.append(card);
}

// Settings > Memory: each installed entry's memory and skill files, under its name, below
// Haskap's own; nothing when no installed entry has any.
async function drawEntryMemory(page){
  let d; try { d = await api('/api/entry-memory'); } catch (_) { return; }
  const list = d.entries || []; if (!list.length) return;
  const card = setCard('Catalog entries', 'What installed entries keep from run to run. Each entry reads only its own.', 'memory-entries');
  card.dataset.part = 'memory-entries';
  for (const x of list) {
    const files = el('div', 'es-files');
    for (const f of x.files) files.append(entryHomeChip(x.id, x.name, f.path));
    const r = setRow(x.name, null, files); r.dataset.part = 'memory-entry'; r.dataset.entry = x.id;
    card.append(r);
  }
  page.append(card);
}

// Returns: the Connect in place for missing (a plan's accounts_missing: [{entry, name, accounts,
// for?}], the accounts it needs: an entry's required ones and those a step's task needs): one
// line per account, "<entry> needs your <account> for <what>." (billed outside your spending
// limit, when it is) with Connect (its Connect pop-up); null when nothing is missing.
// onChange(account) after one is connected.
function entryAccountsInline(missing, onChange){
  if (!(missing || []).length) return null;
  const box = el('div'); box.dataset.part = 'entry-accounts-inline';
  for (const m of missing) for (const a of m.accounts || []) {
    const r = el('div', 'es-inline'); r.dataset.part = 'entry-account-inline'; r.dataset.account = a.id;
    const what = m.for || (a.required && a.why ? a.why.charAt(0).toLowerCase() + a.why.slice(1).replace(/\.$/, '') : '');
    r.append(el('span', null, m.name + ' needs your ' + a.name + (what ? ' for ' + what : '') + '.'
      + (a.billed ? ' ' + ENTRY_BILLED : '')));
    const b = el('button', 'small', 'Connect ' + a.name); b.type = 'button'; b.dataset.part = 'entry-account-inline-connect';
    b.onclick = () => entryAccountPop(a, acc => { if (acc && acc.connected) { r.remove(); if (onChange) onChange(acc); } });
    r.append(b); box.append(r);
  }
  return box;
}

// Returns: one quiet line of the optional accounts not connected (a plan's accounts_optional:
// [{entry, name, accounts}]): "Optional: Pexels, Pixabay, Upload-Post", each name opening its
// Connect pop-up; null when there are none. onChange(account) after one is connected.
function entryOptionalAccounts(optional, onChange){
  const seen = new Map();
  for (const m of optional || []) for (const a of m.accounts || []) if (!seen.has(a.id)) seen.set(a.id, a);
  if (!seen.size) return null;
  const p = el('p', 'es-optional'); p.dataset.part = 'entry-accounts-optional';
  p.append('Optional: ');
  [...seen.values()].forEach((a, i) => {
    if (i) p.append(', ');
    const b = el('button', 'link small', a.name); b.type = 'button'; b.dataset.part = 'entry-account-optional'; b.dataset.account = a.id;
    b.title = (a.why || a.what || '') + (a.billed ? ' ' + ENTRY_BILLED : '');
    b.setAttribute('aria-label', 'Connect ' + a.name + ' (optional)');
    b.onclick = () => entryAccountPop(a, acc => { if (acc && acc.connected && onChange) onChange(acc); });
    p.append(b);
  });
  return p;
}
