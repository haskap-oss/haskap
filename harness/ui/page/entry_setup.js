// harness/ui/page/entry_setup.js
// Purpose: A catalog entry's Setup, in its catalog pop-up (#catalog/<id>), on every entry, in one
//   layout (drawEntrySetup): the same five groups in this order, each left out when empty except
//   Storage, each opening and closing with its >: Before it can run (what it can't work without,
//   the same needs its card's badge shows: a licence to accept, a required account or vendor
//   sign-in, the program folder an account names, a GPU), Optional features (optional downloads,
//   "Works best with" and companion entries, optional accounts, Python extras grouped by what
//   they add), Runs by itself (services, scheduled jobs), Usage and billing (requests per run,
//   who pays for paid features) and Storage (its size, what it keeps, its packages, its cache).
//   Every row is the same: its name, what it does, what it takes, one action (esItem). Before
//   it is installed only what can be said then is there. Nothing here starts a run: Haskap
//   starts every run itself. Its parts:
//   * its size in one line (entrySizeLine), with its NVIDIA GPU layer's size beside it for an
//     entry that has GPU environments, and whether this computer gets that layer;
//   * its long-lived services (a messaging gateway): Haskap runs one on its own while what it
//     needs is there, so Setup says where it is in one line ("Hermes is answering on Telegram ·
//     for 12345"), what is missing otherwise ("Message Hermes from Telegram, Discord or Slack.
//     Connect one below to start.", each bot's Connect in its accounts below; "Choose who may message Hermes on
//     Telegram."), one labelled Turn off or Turn on, and its spending limit with what it spent
//     (what it did is said in the notifications, not here); what waits on the person (a question, a browser approval) opens its question panel;
//   * its accounts, grouped by what they enable (for its service; optional extras, each billed
//     to the person's own account outside the spending limit), each Connected, Not connected or
//     with nobody allowed yet, Connect opening the Connect pop-up (what it lets the entry do,
//     the steps to get the token and to find who may talk to it, a field per value, Save
//     posting them once and clearing the fields; never a secret value shown back, only a
//     masked tail), and "Who may talk to it" with Change;
//   * its scheduled jobs in words (its name, when it runs, its next time "tomorrow 09:00", who
//     added it and during which run, what a change made of it), each with Turn off or Turn on, those
//     that were taken away, and their own spending limit with what they spent;
//   * what it keeps (entryKeptBlock; Settings > Memory has its own card, page/memory.js
//     memoryEntriesCard, reading the same /api/entry-memory): one compact row ("Hermes Agent ·
//     44 skills, 2 memory files · 3.7 MB · changed 2 h ago") with Show and Forget; Show lists
//     each thing by kind (Skills, Memory, Sessions, Scheduled jobs, Other) by its readable name,
//     each with Open (rendered by the page's Markdown viewer) and Forget, a search box for a
//     long list and the first 10 of each kind with Show all; the packages it installed behind a
//     details toggle (each checked against its sha256);
//   * its Python extras (entryExtrasGroup), one row each by what it adds, grouped (Hermes'
//     Messaging, Voice and speech…), with Add: an install shown inline (Haskap runs its setup
//     step under every control of a run; no run page), its result listed when it ends; what was
//     added (its versions and checks behind a toggle) and what was refused in plain words. An
//     account an extra serves (Hermes' Matrix, Teams…) offers it on its row once connected;
//     connecting never installs it;
//   * the model cache it keeps between runs (entryCacheGroup: DeepSpot-M's gated weights): what
//     it holds and its size, with one button that says its state ("Clear 5.4 GB", "Empty", "In
//     use by a run");
//   * its optional downloads that wait for the person's yes (entryOptionalGroup: godogen_assets,
//     which has no licence; Qwen-Image under the Qwen Research License): what each adds, its
//     size and terms, whether it is on, and Turn on or Turn off (POST
//     /api/entries/<id>/optional/<set> with the shown text's sha256), the answer kept once
//     (harness.entries.optional_terms), so a run asks about it at most once and never waits;
//   Every section opens and closes with its ">" (setupFold: open until the person closes it, kept
//   closed across redraws while the page is open); the catalog's own sections use it too (its
//   "Needs from you" box, its Images and sign-in: page/catalog.js). No recent activity is shown.
//   Where it runs is not listed: adapters are to make entries work on every major system.
//   A licence the entry asks to be accepted before it is installed (Google's Android SDK
//   licence) is the one part shown before then too: its text, Accept (POST
//   /api/entries/<id>/licence/accept with the shown text's sha256), and once accepted, who
//   accepted it and when; a licence that changed since is asked again.
//   Also: Settings' one generic row of the installed entries with something to set up (none: no
//   row), the Connect in place a plan or
//   run card shows for an account its entry can use that is not connected
//   (entryAccountsInline: an account a step needs, an entry's required one or one its task asks
//   for, with "needs your <account> for <what>"), one quiet line of the optional ones
//   (entryOptionalAccounts). (What the services and scheduled jobs do, starting to answer,
//   stopping, reaching a limit, waiting for an answer, a job skipped, is said in the
//   notifications: harness.ui.notifications_routes records it.) Settings' row counts only the accounts an entry needs; its optional ones are one
//   quiet line. A skill pack's own account with its vendor has Sign in (entrySigninBox: the
//   vendor's own sign-in in a sandbox of its own, a window on your screen or a guided terminal
//   here, never a command or path to copy); Haskap says in the notifications when it ends.
// Used by: page/catalog.js (catalogWorkflow: drawEntrySetup), index.html drawSystemSection
//   (drawInstalledEntriesRow), page/memory.js (esSize,
//   esAgo), page/plan.js (entryAccountsInline, entryOptionalAccounts,
//   entrySigninBox), page/catalog.js (drawEntrySetup); reads
//   /api/entry-signin/<id> and POSTs /api/entry-signin/<id>[/signout|/answer|/cancel]; reads GET /api/entries/<id>/setup,
//   /api/entries/<id>/kept-item, /api/entries/<id>/extras/<job>,
//   /api/entry-setup, /api/entry-memory
//   and POSTs /api/entry-accounts/<id>[/disconnect|/certificate|/trust|/forget],
//   /api/entries/<id>/services/<point>, /api/entries/<id>/jobs/<job>,
//   /api/entries/<id>/schedule-limit, /api/entries/<id>/kept/forget, /api/entries/<id>/kept/use,
//   /api/entries/<id>/home/delete, /api/entries/<id>/cache/clear,
//   /api/entries/<id>/extras (harness.ui.entry_accounts_routes,
//   harness.ui.entry_setup_routes).

const ENTRY_SETUP_CSS = `
.es-setup{display:grid;gap:14px;margin-top:16px}.es-setup h4{margin:0}
.es-group{display:grid;gap:8px;min-width:0}.es-group h5{margin:0;font-size:14px;font-weight:600}
.es-group h6{margin:0;font-size:13px;color:var(--dim);font-weight:500}
.es-group .es-group{padding-inline-start:2px}
.es-row{display:flex;gap:8px 10px;align-items:center;flex-wrap:wrap;font-size:14px;min-width:0}
.es-row .es-grow{flex:1 1 200px;min-width:0}
.es-files{display:flex;gap:6px;flex-wrap:wrap}
.es-mono{font-family:var(--mono);font-size:12.5px;overflow-wrap:anywhere}
.es-says{white-space:pre-wrap;margin:3px 0 8px}
.es-inline{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:13.5px;margin:6px 0}
.es-licence-text{max-height:260px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:12px;margin:0;padding:10px;border:1px solid var(--line, rgba(127,127,127,.3));border-radius:8px}
.es-box{border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));background:var(--raised);padding:12px 14px;display:grid;gap:10px;min-width:0}
.es-status{display:flex;gap:9px;align-items:flex-start;font-size:14px;line-height:1.45;min-width:0}
.es-status .set-dot{margin-top:6px}
.es-status b{font-weight:600;overflow-wrap:anywhere}
.es-acts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.es-sub{font-size:12.5px;color:var(--dim);margin:0;overflow-wrap:anywhere}
.es-limit{display:flex;gap:6px 8px;align-items:center;flex-wrap:wrap;font-size:13px}
.es-limit input{width:84px;min-height:32px;height:32px;font-size:13px;padding:0 8px;box-sizing:border-box}
.es-acc{display:grid;gap:4px;padding:8px 0;border-top:1px solid var(--line-soft);min-width:0}
.es-acc:first-of-type{border-top:0}
.es-cert{display:grid;gap:8px;min-width:0}
.es-who{font-size:12.5px;color:var(--dim);display:flex;gap:6px 10px;align-items:center;flex-wrap:wrap}
.es-job{display:grid;gap:3px;padding:8px 0;border-top:1px solid var(--line-soft);min-width:0}
.es-sites{display:grid;gap:2px;max-height:min(46vh,360px);overflow:auto;margin:8px 0;padding:4px 0;border-block:1px solid var(--line-soft)}
.es-site{display:grid;grid-template-columns:auto 1fr auto;gap:8px;align-items:center;min-height:32px;padding:0 4px;overflow-wrap:anywhere}
[data-part=entry-signins-dialog] select,[data-part=entry-signins-dialog] input[type=search]{width:100%;margin-top:4px}
[data-part=entry-signins-dialog] label:not(.es-site){display:block;margin-bottom:8px}
.es-job:first-of-type{border-top:0}
/* What an entry keeps (entryKeptBlock): one row, Show opens the list by kind. */
.kp{display:grid;gap:10px;min-width:0}
.kp-head{display:flex;gap:8px 12px;align-items:center;flex-wrap:wrap;min-width:0}
.kp-head .kp-sum{flex:1 1 240px;min-width:0;font-size:13.5px;overflow-wrap:anywhere}
.kp-head .kp-sum b{font-weight:600}
.kp-body{display:grid;gap:14px;min-width:0}
.kp-body[hidden]{display:none}
.kp-search{width:100%;max-width:360px;min-height:34px;font-size:13px;box-sizing:border-box}
.kp-kind h6{margin:0 0 6px;font-size:12.5px;font-weight:600;color:var(--dim)}
.kp-list{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.kp-list>li{display:flex;gap:4px 10px;align-items:center;flex-wrap:wrap;padding:7px 12px;border-top:1px solid var(--line-soft);min-width:0}
.kp-list>li:first-child{border-top:0}
.kp-list>li[hidden]{display:none}
.kp-name{flex:1 1 220px;min-width:0}
.kp-name b{font-weight:500;overflow-wrap:anywhere}
.kp-name small{display:block;color:var(--dim);font-size:12px;overflow-wrap:anywhere;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kp-more{justify-self:start}
.kp-empty{color:var(--dim);font-size:13px;margin:0}
.es-signin{display:grid;gap:8px;min-width:0}.es-signin p{margin:0}
.es-signin .set-steps,.es-signin ol{margin:0}
.es-signin-log{max-height:220px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--mono);font-size:12px;margin:0;padding:10px;
  border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel);color:var(--ink)}
.es-sums summary{cursor:pointer;font-size:12.5px}.es-sums .es-mono{margin-top:3px}
.es-optional{margin:6px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.es-optional .link{font-size:inherit;padding:0;min-height:0}
.es-details>summary{cursor:pointer;font-size:13px;color:var(--dim)}
.es-details[open]>summary{margin-bottom:6px}
/* A section that opens and closes with its > (setupFold). */
.es-fold>summary{cursor:pointer;display:flex;align-items:center;gap:8px;min-height:36px;border-radius:6px}
.es-fold>summary:focus-visible{outline:2px solid var(--accent, currentColor);outline-offset:2px}
.es-fold>summary>h4,.es-fold>summary>h5,.es-fold>summary>h6{flex:1 1 auto;min-width:0}
/* Its > is the page's one chevron for every <details> (page/settings_kit.js), made bigger here
   (the class three times outweighs that rule). */
details.es-fold.es-fold.es-fold>summary:not(:has(svg))::before{width:20px;height:20px;margin-inline-end:0;opacity:.8}
@media(max-width:520px){.kp-name small{white-space:normal}}
`;
(() => { const st = document.createElement('style'); st.textContent = ENTRY_SETUP_CSS; document.head.append(st); })();

// The Setup sections the person closed (by entry and section), kept while the page is open so a
// redraw leaves them closed.
const ES_CLOSED = new Set();
// Returns: section node (its first element its heading, an h4, h5 or h6) as one that opens and
// closes with its ">": a details, open unless the person closed it, with the node's class, id
// and data kept. key names it across redraws ("<entry>|<section>").
function setupFold(node, key){
  const d = el('details', (node.className ? node.className + ' ' : '') + 'es-fold');
  for (const [k, v] of Object.entries(node.dataset)) d.dataset[k] = v;
  if (node.id) d.id = node.id;
  d.dataset.fold = key;
  d.open = !ES_CLOSED.has(key);
  // (Its > is the page's own chevron for a <details>: page/settings_kit.js.)
  const sum = el('summary');
  sum.append(node.firstElementChild);
  d.append(sum, ...node.childNodes);
  d.ontoggle = () => { if (d.open) ES_CLOSED.delete(key); else ES_CLOSED.add(key); };
  return d;
}

// Returns: a size as a person reads it ("1.2 MB"), '' for none.
function esSize(n){
  n = Number(n) || 0; if (!n) return '';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
  if (n < 1024 ** 3) return (n / 1024 / 1024).toFixed(1) + ' MB';
  return (n / 1024 ** 3).toFixed(1) + ' GB';
}
// Returns: how long ago Unix time ts was ("2 h ago"), '' for none.
function esAgo(ts){
  if (!ts) return '';
  const s = Date.now() / 1000 - Number(ts);
  if (s < 60) return T('just now');
  if (s < 3600) return T('{n} min ago', {n: Math.round(s / 60)});
  if (s < 86400) return T('{n} h ago', {n: Math.round(s / 3600)});
  if (s < 2 * 86400) return T('yesterday');
  if (s < 30 * 86400) return T('{n} days ago', {n: Math.round(s / 86400)});
  return new Date(ts * 1000).toLocaleDateString(viewerLocale(), {day: 'numeric', month: 'short', year: 'numeric'});
}
// Returns: a dollar amount ("$1.20").
function esUsd(x){ return '$' + (Number(x) || 0).toFixed(2); }
// Returns: entry e's size in one line (e.size, harness.entries.sizes estimate): its own ("Its
// size: about 2.1 GB") and, for an entry with GPU environments (install.environments gpu:
// nvidia), its NVIDIA GPU layer's beside it, with whether this computer gets it (gpu_here: it
// has an NVIDIA GPU, so the layer is installed and counted here; else it never is); null when
// neither size is known.
function entrySizeLine(e){
  const s = e.size || {};
  if (!s.words && !s.gpu_words) return null;
  const p = el('p', 'es-sub'); p.dataset.part = 'entry-setup-size';
  const own = el('span', null, T('Its size: {size}', {size: s.words || T('not measured yet')}) + entryMachineSize(s)); own.dataset.part = 'entry-setup-own-size';
  p.append(own);
  if (s.gpu_words) {
    const g = el('span', null, ' · ' + (s.gpu_here
      ? T('its NVIDIA GPU layer: {size} more, installed here for this computer’s NVIDIA GPU', {size: s.gpu_words})
      : T('its NVIDIA GPU layer: {size}, not installed here: it is only for a computer with an NVIDIA GPU', {size: s.gpu_words})));
    g.dataset.part = 'entry-setup-gpu-size'; g.dataset.here = s.gpu_here ? 'yes' : 'no';
    p.append(g);
  }
  return p;
}
// Returns: a button (type button) with class cls, words and data-part part.
function esButton(words, cls, part){ const b = el('button', cls || 'small', words); b.type = 'button'; if (part) b.dataset.part = part; return b; }
// Returns: one Setup row, the same in every group: its name, what it does, what it takes (each
// left out when '') and its one action (a node, a list of nodes, or null), with data-part part.
function esItem(part, name, does, takes, action){
  const r = el('div', 'es-acc'); r.dataset.part = part;
  const top = el('div', 'es-row'), g = el('div', 'es-grow');
  g.append(el('b', null, name));
  if (does) g.append(el('div', 'dim', does));
  if (takes) { const t = el('div', 'es-sub', takes); t.dataset.part = 'entry-setup-takes'; g.append(t); }
  top.append(g); if (action) top.append(...[].concat(action)); r.append(top);
  return r;
}

// Returns: a status tag for account a (Connected, Not connected, or nobody allowed yet).
function entryAccountTag(a){
  const t = setTag(a.connected ? T('Connected') : a.needs_who ? T('Nobody may message it yet') : T('Not connected'),
    a.connected ? 'ok' : a.needs_who ? 'warn' : '');
  t.dataset.part = 'entry-account-state'; return t;
}

// Opens account a's Connect pop-up: what it is for, the steps, a field per value and Save; when
// connected, its masked values and Disconnect too. done(account) is told each change.
// said: words it opens with (why a sign-in needs more of the person than it asked for before).
function entryAccountPop(a, done, said){
  const s = setPop(a.connected ? a.name : T('Connect {name}', {name: a.name}), {part: 'entry-account-pop'});
  s.wrap.dataset.account = a.id;
  s.body.append(el('p', null, ...setCode(a.what || '')));
  if (a.billed) s.body.append(el('p', 'dim', T('Billed to your own {name} account, outside your spending limit.', {name: a.name})));
  if ((a.steps || []).length) s.body.append(setSteps(a.steps));
  if (a.url) { const p = el('p'), l = el('a', null, T('Where to get it')); l.href = a.url; l.target = '_blank'; l.rel = 'noopener noreferrer'; p.append(l); s.body.append(p); }
  const form = el('form', 'entry-account-form'); form.dataset.part = 'entry-account-form';
  const inputs = {};
  for (const f of a.fields || []) {
    const lab = el('label', 'set-field'); const span = el('span', null, f.required ? f.label : T('{label} (optional)', {label: f.label}));
    // A file's content (a service account's JSON) is pasted whole into a box of its own.
    const inp = f.file ? el('textarea') : el('input');
    if (!f.file) inp.type = f.secret ? 'password' : 'text';
    inp.autocomplete = 'off'; if (f.file) inp.rows = 4;
    inp.name = f.env; inp.dataset.part = 'entry-account-field'; if (f.allows) inp.dataset.allows = '1';
    // Who may talk to it is a plain setting: shown as saved, to change in place.
    if (f.allows && f.set) inp.value = f.masked;
    else inp.placeholder = f.set ? (f.secret ? T('Saved ({masked}). Paste to replace', {masked: f.masked}) : f.masked) : '';
    inputs[f.env] = inp; lab.append(span, inp); form.append(lab);
  }
  const msg = setStatus('entry-account-msg-' + a.id); msg.textContent = said || '';
  const save = el('button', 'primary', T('Save')); save.type = 'submit'; save.dataset.part = 'entry-account-save';
  const row = el('div', 'row pactions'); row.append(save);
  // An account that signs in with OAuth: its other fields (the person's own OAuth client, where
  // the service registers none) are saved first, then the service's own sign-in page opens in
  // a new tab, and the pop-up watches until the account changes: connected, with a newer
  // sign-in than before the tab opened (signed_in_at: signing in again to an account already
  // connected is done only once its new token is saved). One watch at a time, stopped when the pop-up
  // closes or after 15 minutes.
  if (a.oauth) {
    if (!(a.fields || []).length) save.hidden = true;
    const sign = el('button', 'primary', a.connected ? T('Sign in again with {name}', {name: a.name}) : T('Sign in with {name}', {name: a.name}));
    sign.type = 'button'; sign.dataset.part = 'entry-account-oauth'; row.prepend(sign);
    const mineOf = async () => ((await api('/api/entry-accounts')).accounts || []).find(x => x.id === a.id);
    const marks = x => JSON.stringify(x ? [!!x.connected, x.signed_in_at || 0] : null);
    sign.onclick = async () => {
      sign.disabled = true; msg.textContent = '';
      if (s.wrap._watch) { clearInterval(s.wrap._watch); s.wrap._watch = null; }
      try {
        const values = {};
        for (const [k, inp] of Object.entries(inputs)) if (inp.value.trim()) values[k] = inp.value.trim();
        if (Object.keys(values).length) {
          const saved = await post('/api/entry-accounts/' + a.id, {values});
          if (saved.error) { msg.textContent = saved.error; return; }
        }
        const before = marks(await mineOf().catch(() => a));
        const out = await post('/api/entry-accounts/' + a.id + '/oauth', {});
        if (out.error && out.account) { s.close(); entryAccountPop(out.account, done, out.error); return; }
        if (out.error || !out.url) { msg.textContent = out.error || T('Could not start the sign-in.'); return; }
        (window.nativeOpen || window.open)(out.url, '_blank', 'noopener');
        msg.textContent = T('Finish signing in in the new tab.');
        const started = Date.now();
        const watch = setInterval(async () => {
          if (Date.now() - started > 900000 || !s.wrap.isConnected) { clearInterval(watch); if (s.wrap._watch === watch) s.wrap._watch = null; return; }
          try {
            const mine = await mineOf();
            if (mine && mine.connected && marks(mine) !== before) {
              clearInterval(watch); s.wrap._watch = null;
              msg.textContent = T('Signed in.'); if (done) done(mine); setTimeout(s.close, 600);
            }
          } catch (_) { /* tries again */ }
        }, 2000);
        s.wrap._watch = watch;
      } catch (err) { msg.textContent = T('Could not start the sign-in. {error}', {error: err}); }
      finally { sign.disabled = false; }
    };
  }
  let disc = null;
  if (a.connected || a.needs_who) { disc = el('button', 'danger', T('Disconnect')); disc.type = 'button'; disc.dataset.part = 'entry-account-disconnect'; row.append(disc); }
  form.append(row, msg); s.body.append(form);
  if (a.certificate && a.certificate.where && !a.certificate.where.startsWith(':')) s.body.append(entryAccountCertificate(a, done));
  form.onsubmit = async ev => {
    ev.preventDefault();
    const values = {};
    for (const [k, inp] of Object.entries(inputs)) if (inp.value.trim()) values[k] = inp.value.trim();
    if (!Object.keys(values).length) { msg.textContent = T('Paste a value to save.'); return; }
    save.disabled = true;
    try {
      const out = await post('/api/entry-accounts/' + a.id, {values});
      for (const inp of Object.values(inputs)) if (!inp.dataset.allows) inp.value = '';
      if (out.error) { msg.textContent = out.error; return; }
      if (done) done(out.account);
      msg.textContent = out.account.connected ? T('Connected.') : out.account.needs_who
        ? T('Saved. Now say who may message it.') : T('Saved. Fill in the rest to connect it.');
      if (out.account.connected) setTimeout(s.close, 600);
    } catch (err) { msg.textContent = T('Could not save. {error}', {error: err}); }
    finally { save.disabled = false; }
  };
  if (disc) disc.onclick = async () => {
    disc.disabled = true;
    try { const out = await post('/api/entry-accounts/' + a.id + '/disconnect', {}); if (done) done(out.account); s.close(); }
    catch (err) { msg.textContent = T('Could not disconnect. {error}', {error: err}); disc.disabled = false; }
  };
  setTimeout(() => { const f = form.querySelector('input'); if (f) f.focus(); }, 0);
}

// Returns: database account a's Server certificate part of its Connect pop-up. A server whose
// certificate cannot be checked for its name (a self-signed one) is given its password only by a
// scramble, or not at all (harness.entries.key_wire); its certificate can be trusted here by its
// fingerprint, never on its own: Look up its certificate asks the server at the host:port the
// account names (POST /api/entry-accounts/<id>/certificate), shows its whole SHA-256 fingerprint,
// who it was issued to and by and until when, and only then offers Trust this certificate (POST
// .../trust with that fingerprint and host:port). One trusted shows its fingerprint in full with
// Forget it (POST .../forget). done(account) is told each change.
function entryAccountCertificate(a, done){
  const box = el('div', 'es-box'); box.dataset.part = 'entry-account-certificate';
  box.append(el('h5', null, T('Server certificate')));
  const where = a.certificate.where;
  const msg = setStatus(); msg.dataset.part = 'entry-account-certificate-msg';
  const body = el('div', 'es-cert');
  const fp = text => { const d = el('div', 'es-mono', text); d.dataset.part = 'entry-account-certificate-sha256'; return d; };
  const draw = cert => {
    body.replaceChildren();
    if (cert.trusted) {
      body.append(el('p', 'es-sub', T('You trust this certificate for {where} (SHA-256):', {where})), fp(cert.trusted));
      const forget = esButton(T('Forget it'), 'small', 'entry-account-certificate-forget');
      forget.onclick = async () => {
        forget.disabled = true; msg.textContent = '';
        try { const out = await post('/api/entry-accounts/' + a.id + '/forget', {});
          if (out.error) { msg.textContent = out.error; return; }
          if (done) done(out.account); draw(out.account.certificate); msg.textContent = T('Forgotten.'); }
        catch (err) { msg.textContent = T('Could not save. {error}', {error: err}); }
        finally { forget.disabled = false; }
      };
      const acts = el('div', 'es-acts'); acts.append(forget); body.append(acts);
      return;
    }
    body.append(el('p', 'es-sub', T('When your server’s certificate cannot be checked for its name (a self-signed one), a run on a machine logs in to it only in ways that never send your password itself, and a server that asks for it is refused. You can trust that one certificate by its fingerprint.')));
    const look = esButton(T('Look up its certificate'), 'small', 'entry-account-certificate-look');
    look.onclick = async () => {
      look.disabled = true; msg.textContent = '';
      try {
        const got = await post('/api/entry-accounts/' + a.id + '/certificate', {});
        if (got.error) { msg.textContent = got.error; return; }
        const shown = el('div', 'es-cert'); shown.dataset.part = 'entry-account-certificate-shown';
        shown.append(el('p', 'es-sub', T('{where} shows this certificate (SHA-256):', {where: got.where})), fp(got.sha256),
          el('p', 'es-sub', T('Issued to {subject} by {issuer}, until {date}.', {subject: got.subject, issuer: got.issuer, date: got.not_after})));
        if (got.checked) {
          shown.append(el('p', 'es-sub', T('It is checked for its name already: there is nothing to trust.')));
        } else {
          shown.append(el('p', 'es-sub', T('Compare it with your server’s own (on the server: openssl x509 -noout -fingerprint -sha256 -in its certificate file). Trust it only if they are the same: a different one means someone else may be answering.')));
          const trust = esButton(T('Trust this certificate'), 'small primary', 'entry-account-certificate-trust');
          trust.onclick = async () => {
            trust.disabled = true; msg.textContent = '';
            try {
              const out = await post('/api/entry-accounts/' + a.id + '/trust', {where: got.where, sha256: got.sha256});
              if (out.error) { msg.textContent = out.error; return; }
              if (done) done(out.account); draw(out.account.certificate); msg.textContent = T('Trusted.');
            } catch (err) { msg.textContent = T('Could not save. {error}', {error: err}); }
            finally { trust.disabled = false; }
          };
          const acts = el('div', 'es-acts'); acts.append(trust); shown.append(acts);
        }
        body.querySelector('[data-part=entry-account-certificate-shown]')?.remove();
        body.append(shown);
      } catch (err) { msg.textContent = T('Could not look it up. {error}', {error: err}); }
      finally { look.disabled = false; }
    };
    const acts = el('div', 'es-acts'); acts.append(look); body.append(acts);
  };
  draw(a.certificate);
  box.append(body, msg);
  return box;
}

// Returns: account a's row in a Setup: its name and what it is for, its tag, Connect or Change,
// and for a bot, who may talk to it with Change.
function entryAccountRow(a, redraw){
  const r = el('div', 'es-acc'); r.dataset.part = 'entry-account'; r.dataset.account = a.id; r.dataset.connected = a.connected ? '1' : '0';
  const top = el('div', 'es-row');
  r.dataset.required = a.required ? '1' : '0';
  const g = el('div', 'es-grow'); g.append(el('b', null, a.name), el('div', 'dim', a.why || a.what));
  const b = esButton(a.connected || a.needs_who ? T('Change') : T('Connect'), 'small', 'entry-account-connect');
  b.setAttribute('aria-label', a.connected || a.needs_who ? T('Change {name}', {name: a.name}) : T('Connect {name}', {name: a.name}));
  b.onclick = () => entryAccountPop(a, () => redraw());
  top.append(g, entryAccountTag(a), b); r.append(top);
  if (a.billed) { const p = el('p', 'es-sub', T('Billed to your own {name} account, outside your spending limit.', {name: a.name})); p.dataset.part = 'entry-account-billed'; r.append(p); }
  const allows = (a.fields || []).some(f => f.allows);
  if (allows && (a.connected || a.needs_who)) {
    const w = el('div', 'es-who'); w.dataset.part = 'entry-account-who';
    w.append(el('span', null, T('Who may talk to it: {who}', {who: (a.who || []).length ? a.who.join(', ') : T('nobody yet')})));
    const c = setLink(T('Change')); c.dataset.part = 'entry-account-who-change'; c.setAttribute('aria-label', T('Change who may talk to {name}', {name: a.name}));
    c.onclick = () => entryAccountPop(a, () => redraw()); w.append(c); r.append(w);
  }
  return r;
}

// What a billed account's row says (harness.entries.accounts.BILLED_WORDS).
const ENTRY_BILLED = T('Billed to your account, outside your spending limit.');

// ---- A skill pack's own account with its vendor: Sign in, run in a sandbox of its own ----
// (GET/POST /api/entry-signin/<id>..., harness.entries.vendor_signin_session.) A "window" sign-in
// opens the vendor's own window on your screen; a "terminal" one shows its words here, with one
// field for its next answer (a password field when it asks for one). Nothing typed is kept.

// Returns: the Sign in box of entry id's own account a (its sign-in card: harness.entries.
// vendor_signins.card): its state (Signed in; Not signed in, for one it needs; "Optional: <what
// signing in adds>"), then Sign in (its question's field first when it asks one), or Sign out
// (Open <vendor> for a window sign-in) once signed in; while one runs, what it says, and for a
// terminal sign-in its words with one answer field, Send and Stop. done(view) after one ends.
// opts.row: drawn as one Setup row like an account's (its name, what signing in adds, its state
// and a small Sign in), its steps left to the vendor's own sign-in once it starts.
function entrySigninBox(id, a, done, opts){
  const asRow = !!(opts && opts.row);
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
    if (asRow) {
      const top = el('div', 'es-row');
      const g = el('div', 'es-grow'); g.append(el('b', null, a.name));
      const what = !a.signed_in && !a.required && a.adds ? el('div', 'dim', a.adds) : el('div', 'dim', a.why || a.what || '');
      if (!a.signed_in && !a.required && a.adds) what.dataset.part = 'entry-signin-optional';
      if (what.textContent) g.append(what);
      const tag = setTag(a.signed_in ? T('Signed in') : a.required ? T('Not signed in') : T('Optional'), a.signed_in ? 'ok' : '');
      tag.dataset.part = 'entry-signin-state'; top.append(g, tag);
      const act = !a.can_sign_in ? '' : a.signed_in ? (a.how === 'window' ? 'Open' : a.can_sign_out ? 'Sign out' : '') : 'Sign in';
      if (act) {
        const out = a.signed_in && a.how !== 'window';
        const b = esButton({Open: T('Open'), 'Sign out': T('Sign out'), 'Sign in': T('Sign in')}[act], 'small', out ? 'entry-signout' : 'entry-signin-button');
        b.setAttribute('aria-label', act === 'Sign out' ? T('Sign out of {vendor}', {vendor: a.vendor})
          : act === 'Open' ? T('Open to {vendor}', {vendor: a.vendor}) : T('Sign in to {vendor}', {vendor: a.vendor}));
        b.onclick = async () => { b.disabled = true;
          const r = await post(url + (out ? '/signout' : ''), {}).catch(e => reachError(e));
          if (!r || r.error) { idle((r && r.error) || T('It could not start.'), true); return; }
          show(r); };
        top.append(b);
      }
      box.append(top);
      if (said) { const p = el('p', problem ? 'problem' : 'es-sub', said); p.dataset.part = 'entry-signin-said'; p.setAttribute('role', problem ? 'alert' : 'status'); box.append(p); }
      return;
    }
    const head = el('div', 'es-row');
    const tag = setTag(a.signed_in ? T('Signed in') : a.required ? T('Not signed in') : T('Optional'), a.signed_in ? 'ok' : '');
    tag.dataset.part = 'entry-signin-state'; head.append(tag);
    if (!a.signed_in && !a.required && a.adds) { const o = el('span', 'dim', a.adds); o.dataset.part = 'entry-signin-optional'; head.append(o); }
    box.append(head);
    if (said) { const p = el('p', problem ? 'problem' : 'dim', said); p.dataset.part = 'entry-signin-said'; p.setAttribute('role', problem ? 'alert' : 'status'); box.append(p); }
    if (!a.can_sign_in) { box.append(el('p', 'dim', T('Install it first; then you can sign in here.'))); return; }
    if (!a.signed_in && (a.steps || []).length) { const s = setSteps(a.steps); s.dataset.part = 'entry-signin-steps'; box.append(s); }
    const row = el('div', 'es-row');
    const act = a.signed_in ? (a.how === 'window' ? T('Open {vendor}', {vendor: a.vendor}) : a.can_sign_out ? T('Sign out') : '') : T('Sign in to {vendor}', {vendor: a.vendor});
    if (act) {
      const b = el('button', a.signed_in ? 'ghost small' : 'primary small', act); b.type = 'button'; b.dataset.part = a.signed_in && a.how !== 'window' ? 'entry-signout' : 'entry-signin-button';
      b.onclick = async () => {
        b.disabled = true;
        const out = await post(url + (a.signed_in && a.how !== 'window' ? '/signout' : ''), {}).catch(e => reachError(e));
        if (!out || out.error) { idle((out && out.error) || T('It could not start.'), true); return; }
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
        // (Haskap says it in the notifications: harness.entries.vendor_signin_session.)
        if (a.signed_in !== was && typeof notifPoll === 'function') notifPoll();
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
      log.setAttribute('aria-label', T('{vendor}’s sign-in', {vendor: a.vendor})); log.textContent = (v.lines || []).slice(-40).join('\n') + (v.prompt ? '\n' + v.prompt : '');
      box.append(log); setTimeout(() => { log.scrollTop = log.scrollHeight; }, 0);
      for (const l of v.links || []) { const p = el('p'), aa = el('a', null, T('Open {vendor}’s sign-in page', {vendor: a.vendor})); aa.href = l; aa.target = '_blank'; aa.rel = 'noopener noreferrer'; aa.dataset.part = 'entry-signin-link'; p.append(aa); box.append(p); }
      if (v.can_answer) {
        const form = el('form', 'es-row'); form.dataset.part = 'entry-signin-form';
        const lab = el('label', 'set-field es-grow'); lab.append(el('span', null, v.secret ? T('Password (sent to {vendor}, never kept)', {vendor: a.vendor}) : T('Your answer')));
        const inp = el('input'); inp.type = v.secret ? 'password' : 'text'; inp.autocomplete = 'off'; inp.dataset.part = 'entry-signin-answer';
        inp.value = typed; lab.append(inp);
        const send = el('button', 'primary small', T('Send')); send.type = 'submit'; send.dataset.part = 'entry-signin-send';
        form.append(lab, send);
        form.onsubmit = async ev => { ev.preventDefault(); send.disabled = true;
          const out = await post(url + '/answer', {text: inp.value}).catch(e => reachError(e)); inp.value = '';
          if (out && !out.error) show(out); else { send.disabled = false; said.textContent = (out && out.error) || T('It could not be sent.'); } };
        box.append(form);
        if (focused) setTimeout(() => inp.focus(), 0);
      }
    }
    const stop = el('button', 'ghost small', T('Stop')); stop.type = 'button'; stop.dataset.part = 'entry-signin-stop';
    stop.onclick = async () => { stop.disabled = true; const out = await post(url + '/cancel', {}).catch(e => reachError(e)); if (out && !out.error) show(out); };
    const r = el('div', 'es-row'); r.append(stop); box.append(r);
    poll();
  };
  idle('');
  // One already under way in this Haskap (opened elsewhere) is shown as it is.
  api(url).then(v => { if (v && v.state === 'running') show(v); }).catch(() => {});
  return box;
}

// Opens a pop-up with Markdown text `text` titled `title` (the page's viewer).
function entryDocPop(title, load){
  const s = setPop(title, {wide: true, part: 'entry-home-file-pop'});
  const doc = el('div', 'mem-doc'); doc.dataset.part = 'entry-home-doc'; s.body.append(doc);
  Promise.resolve(load()).then(text => doc.append(md(text || '')))
    .catch(e => doc.append(el('p', 'problem', T('Could not read it. {error}', {error: e && e.message || e}))));
  const close = el('button', 'primary', T('Close')); close.type = 'button'; close.onclick = s.close; s.foot.append(close);
}

// Opens what entry id keeps as `item` (named `name`), rendered as Markdown.
function entryKeptOpen(id, item, name){
  entryDocPop(name, async () => (await api('/api/entries/' + encodeURIComponent(id) + '/kept-item?item=' + encodeURIComponent(item))).text);
}

// Returns: the button that lets entry id use it (a thing it keeps that waits for the person's yes: its
// `use`, the button's words); done() after, else msg says why not.
function entryKeptUse(id, it, msg, done){
  const b = esButton(it.use, 'ghost small', 'memory-entry-item-use'); b.setAttribute('aria-label', it.use + ': ' + it.name);
  b.onclick = async () => {
    b.disabled = true; msg.textContent = '';
    const out = await post('/api/entries/' + encodeURIComponent(id) + '/kept/use', {item: it.id}).catch(x => ({error: String(x)}));
    if (!out || out.error) { msg.textContent = (out && out.error) || ''; b.disabled = false; return; }
    b.remove(); done();
  };
  return b;
}

// Returns: what an entry keeps (k: harness.entries.setup.kept) as one compact row with Show and
// Forget; Show lists each thing by kind with Open and Forget, a search box for a long list and
// the first KEPT_FIRST of each kind with Show all. opts: {changed() after a Forget}.
const KEPT_FIRST = 10;
function entryKeptBlock(k, opts){
  const o = opts || {};
  const box = el('div', 'kp'); box.dataset.part = 'memory-entry'; box.dataset.entry = k.id;
  const head = el('div', 'kp-head');
  const sum = el('div', 'kp-sum');
  const facts = [k.summary || T('Nothing yet'), esSize(k.size), k.changed ? T('changed {when}', {when: esAgo(k.changed)}) : ''].filter(Boolean);
  sum.append(el('b', null, k.name), document.createTextNode(' · ' + facts.join(' · ')));
  sum.dataset.part = 'memory-entry-summary';
  const show = esButton(T('Show'), 'small', 'memory-entry-show'); show.setAttribute('aria-expanded', 'false');
  show.setAttribute('aria-label', T('Show what {name} keeps', {name: k.name}));
  const forget = esButton(T('Forget'), 'ghost small', 'memory-entry-forget');
  forget.setAttribute('aria-label', T('Forget everything {name} keeps', {name: k.name}));
  const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status'); msg.dataset.part = 'memory-entry-msg';
  head.append(sum, show);
  if ((k.groups || []).length) head.append(forget); else forget.remove();
  const body = el('div', 'kp-body'); body.hidden = true; body.dataset.part = 'memory-entry-body';
  box.append(head, msg, body);
  const bid = 'kp-body-' + k.id; body.id = bid; show.setAttribute('aria-controls', bid);
  let drawn = false;
  show.onclick = () => {
    const open = body.hidden; body.hidden = !open;
    show.textContent = open ? T('Hide') : T('Show'); show.setAttribute('aria-expanded', String(open));
    if (open && !drawn) { drawn = true; entryKeptList(body, k, o, msg); }
  };
  forget.onclick = async () => {
    if (forget.dataset.armed !== '1') { forget.dataset.armed = '1'; forget.textContent = T('Forget all of it?');
      msg.textContent = T('Everything {name} keeps (its memory, skills, sessions, jobs and packages) is deleted. This cannot be undone.', {name: k.name})
        + (k.moved ? ' ' + T('It is kept in {folder}, where you moved it: everything in that folder is deleted.', {folder: k.moved}) : ''); return; }
    forget.disabled = true;
    const out = await post('/api/entries/' + encodeURIComponent(k.id) + '/home/delete', {confirm: true}).catch(x => ({error: String(x)}));
    if (out && out.error) { msg.textContent = out.error; forget.disabled = false; return; }
    announce(T('Forgot everything {name} kept.', {name: k.name})); if (o.changed) o.changed();
  };
  return box;
}

// Draws k's things by kind into body (entryKeptBlock's Show).
function entryKeptList(body, k, o, msg){
  const total = (k.groups || []).reduce((n, g) => n + g.items.length, 0);
  if (!total) { body.append(el('p', 'kp-empty', T('Nothing yet: what it keeps appears here after its runs.'))); return; }
  let q = null;
  if (total > KEPT_FIRST) {
    q = el('input', 'kp-search'); q.type = 'search'; q.dataset.part = 'memory-entry-search';
    q.placeholder = T('Search {n} things {name} keeps', {n: total, name: k.name}); q.setAttribute('aria-label', q.placeholder);
    body.append(q);
  }
  const kinds = [];
  for (const g of k.groups) {
    const sec = el('section', 'kp-kind'); sec.dataset.part = 'memory-entry-kind'; sec.dataset.kind = g.kind;
    const h = el('h6', null, g.name + ' · ' + g.count + (g.size ? ' · ' + esSize(g.size) : '')); sec.append(h);
    const ul = el('ul', 'kp-list');
    const rows = g.items.map(it => {
      const li = el('li'); li.dataset.part = 'memory-entry-item'; li.dataset.item = it.id || '';
      const n = el('div', 'kp-name'); n.append(el('b', null, it.name));
      const detail = [it.detail, esSize(it.size), it.changed ? esAgo(it.changed) : ''].filter(Boolean).join(' · ');
      if (detail) { const sm = el('small', null, detail); sm.title = detail; n.append(sm); }
      li.append(n);
      li._text = (it.name + ' ' + (it.detail || '')).toLowerCase();
      if (it.id) {
        const op = esButton(T('Open'), 'ghost small', 'memory-entry-open'); op.setAttribute('aria-label', T('Open {name}', {name: it.name}));
        op.setAttribute('aria-haspopup', 'dialog'); op.onclick = () => entryKeptOpen(k.id, it.id, it.name);
        const fg = esButton(T('Forget'), 'ghost small', 'memory-entry-item-forget'); fg.setAttribute('aria-label', T('Forget {name}', {name: it.name}));
        fg.onclick = async () => {
          if (fg.dataset.armed !== '1') { fg.dataset.armed = '1'; fg.textContent = T('Forget it?'); fg.setAttribute('aria-label', T('Yes, forget {name}', {name: it.name})); return; }
          fg.disabled = true;
          const out = await post('/api/entries/' + encodeURIComponent(k.id) + '/kept/forget', {item: it.id}).catch(x => ({error: String(x)}));
          if (!out || out.error) { msg.textContent = (out && out.error) || T('It could not be forgotten.'); fg.disabled = false; return; }
          li.remove(); g.count -= 1; h.textContent = g.name + ' · ' + g.count;
          msg.textContent = T('Forgot {name}.', {name: it.name}); announce(T('Forgot {name}.', {name: it.name}));
          if (o.changed) o.changed();
        };
        li.append(op, ...(it.use ? [entryKeptUse(k.id, it, msg, () => { if (o.changed) o.changed(); })] : []), fg);
      }
      ul.append(li); return li;
    });
    sec.append(ul);
    const more = esButton(T('Show all {n}', {n: g.items.length}), 'link small kp-more', 'memory-entry-more');
    let all = false;
    more.onclick = () => { all = !all; paint(); };
    sec.append(more);
    // Shows the first ones (or all), or the matches of the search.
    const paint = () => {
      const word = q ? q.value.trim().toLowerCase() : '';
      let shown = 0;
      rows.forEach((li, i) => { const hit = !word || li._text.includes(word);
        li.hidden = !hit || (!word && !all && i >= KEPT_FIRST); if (!li.hidden) shown++; });
      more.hidden = !!word || rows.length <= KEPT_FIRST;
      more.textContent = all ? T('Show fewer') : T('Show all {n}', {n: rows.length});
      sec.hidden = !!word && !shown;
    };
    kinds.push(paint); paint();
    body.append(sec);
  }
  if (q) q.oninput = () => kinds.forEach(p => p());
}

// Returns: a spending limit row: "Spending limit $[5.00] · $1.20 spent" with Save, saving with
// save(usd) (a Promise of {error} or anything else for done).
function entryLimitRow(label, max, spent, save, part){
  const r = el('div', 'es-limit'); r.dataset.part = part;
  const id = part + '-input';
  const lab = el('label', null, label + ' $'); lab.htmlFor = id;
  const inp = el('input'); inp.type = 'number'; inp.min = '0.5'; inp.step = '0.5'; inp.id = id; inp.value = Number(max).toFixed(2);
  inp.dataset.part = part + '-usd';
  const ok = esButton(T('Save'), 'small', part + '-save');
  const said = el('span', 'es-sub', T('{amount} spent so far', {amount: esUsd(spent)})); said.dataset.part = part + '-spent';
  const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status');
  ok.onclick = async () => { ok.disabled = true; msg.textContent = '';
    const out = await save(Number(inp.value)).catch(x => ({error: String(x)}));
    ok.disabled = false; if (out && out.error) msg.textContent = out.error; };
  r.append(lab, inp, ok, said, msg);
  return r;
}

// What each state of a service looks like (its dot).
const ES_DOT = {answering: 'on', asking: 'warn', starting: 'warn', limit: 'warn', retrying: 'warn',
  needs_bot: '', needs_who: 'warn', needs_model: 'warn', off: ''};

// Returns: service sv's block in entry e's Setup (see the header). accounts: the entry's
// accounts by id (for Connect); redraw() draws the Setup again.
function entryServiceBlock(e, sv, accounts, redraw){
  const box = el('div', 'es-box'); box.dataset.part = 'entry-service'; box.dataset.service = sv.id; box.dataset.state = sv.state;
  // What it is for, above where it is (unless the line says it already).
  if (sv.state !== 'needs_bot') box.append(el('p', 'es-sub', sv.for));
  const line = el('div', 'es-status'); line.setAttribute('role', 'status');
  const words = el('b', null, sv.line); words.dataset.part = 'entry-service-line';
  line.append(setDot(ES_DOT[sv.state] || ''), words); box.append(line);
  const acts = el('div', 'es-acts'); acts.dataset.part = 'entry-service-actions';
  const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-service-msg';
  const connect = (a, words) => {
    const acc = accounts[a.id]; if (!acc) return;
    const b = esButton(words, 'small', 'entry-service-connect'); b.dataset.account = a.id;
    b.onclick = () => entryAccountPop(acc, () => redraw()); acts.append(b);
  };
  const needs = sv.state === 'needs_bot' || sv.state === 'needs_who';
  // (Needing a bot: its line says to connect one below, where each has its Connect line.)
  if (sv.state === 'needs_who') for (const a of sv.accounts.filter(x => x.state === 'who')) connect(a, T('Choose who on {platform}', {platform: a.platform}));
  if (sv.state === 'asking' && sv.run_id) {
    const b = esButton(T('Answer'), 'primary small', 'entry-service-answer');
    b.onclick = () => { if (typeof catalogPop !== 'undefined' && catalogPop) catalogPop.dismiss(false); open('entryrun', sv.run_id); };
    acts.append(b);
  }
  // One labelled button, only once what it needs is there (or to turn it back on).
  if (!needs || !sv.on) {
    const t = esButton(sv.on ? T('Turn off') : T('Turn on'), sv.on ? 'small' : 'primary small', 'entry-service-turn');
    t.title = sv.on ? T('Stop {name} answering until you turn it on again', {name: sv.name}) : T('Let {name} answer again', {name: sv.name});
    t.onclick = async () => { t.disabled = true; uiSay(msg, sv.on ? T('Turning off…') : T('Turning on…'));
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/services/' + sv.id, {on: !sv.on}).catch(x => ({error: String(x)}));
      if (!out || out.error) { t.disabled = false; msg.textContent = (out && out.error) || T('It could not be changed.'); return; }
      announce(out.service.line); redraw(); };
    acts.append(t);
  }
  // Bots set up but not ready, beside one that is: what to do about them.
  if (!needs && sv.on) for (const a of sv.accounts.filter(x => x.state === 'who')) connect(a, T('Choose who on {platform}', {platform: a.platform}));
  acts.append(msg); box.append(acts);
  if (sv.notice) { const p = el('p', 'problem', sv.notice); p.dataset.part = 'entry-service-notice'; box.append(p); }
  if (!needs) box.append(entryLimitRow(T('Spending limit'), sv.max_usd, sv.spent_usd, async usd => {
    const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/services/' + sv.id, {max_usd: usd});
    if (!out.error) { announce(T('Spending limit saved.')); redraw(); }
    return out;
  }, 'entry-service-limit'));
  return box;
}

// Returns: the Licence group of a Setup for licence l of entry e (harness.entries.licence_accept):
// its text to read, and Accept, or who accepted it and when. done(licence) is told an acceptance.
function entryLicenceGroup(e, l, done){
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-licence';
  g.dataset.accepted = l.accepted ? '1' : '0';
  g.append(el('h6', null, T('Licence to accept')));
  const head = el('div', 'es-row');
  head.append(el('b', 'es-grow', l.title), setTag(l.accepted ? T('Accepted') : T('Not accepted'), l.accepted ? 'ok' : ''));
  g.append(head);
  if (l.accepted) {
    const when = (l.accepted_at || '').replace('T', ' ').replace('+00:00', ' UTC');
    const who = l.accepted_by || T('you');
    const p = el('p', 'dim', when ? T('Accepted by {who} on {when}.', {who, when}) : T('Accepted by {who}.', {who}));
    p.dataset.part = 'entry-licence-who'; g.append(p);
  } else {
    g.append(el('p', 'dim', (l.changed ? T('The licence changed since you accepted it.') + ' ' : '')
      + T('Haskap installs {name} only after you read and accept this licence.', {name: e.name})));
  }
  if (l.problem) { const p = el('p', 'problem', l.problem); p.dataset.part = 'entry-licence-problem'; g.append(p); }
  if (l.text) {
    const t = el('pre', 'es-licence-text', l.text); t.dataset.part = 'entry-licence-text';
    t.tabIndex = 0; t.setAttribute('aria-label', l.title); g.append(t);
  }
  if (!l.accepted && l.text) {
    const row = el('div', 'es-row');
    const b = el('button', 'primary small', T('Accept')); b.type = 'button'; b.dataset.part = 'entry-licence-accept';
    const msg = el('span', 'dim'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-licence-msg';
    b.onclick = async () => { b.disabled = true; uiSay(msg, T('Saving…'));
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/licence/accept', {sha256: l.sha256}).catch(x => ({error: String(x)}));
      if (!out || out.error || !out.licence) { b.disabled = false; msg.textContent = (out && out.error) || T('It could not be saved.'); return; }
      if (done) done(out.licence); };
    row.append(b, msg); g.append(row);
  }
  return g;
}

// Returns: the optional downloads group of entry e's Setup (opts: harness.entries.optional_terms
// .status): each with what it adds, its size and terms, on or off, and Turn on or Turn off.
// redraw() is called once an answer is saved.
function entryOptionalGroup(e, opts, redraw){
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-optional';
  g.append(el('h6', null, T('Optional downloads')));
  g.append(el('p', 'dim', T('Each is downloaded by the next run that can use it, once you turn it on.') + ' '
    + T('A run asks about one at most once and never waits for an answer.')));
  for (const o of opts) {
    const r = el('div', 'es-job'); r.dataset.part = 'entry-optional'; r.dataset.set = o.set;
    r.dataset.answer = o.answer || 'none';
    const top = el('div', 'es-row');
    const n = el('div', 'es-grow'); n.append(el('b', null, o.set));
    const state = o.answer === 'on' ? (o.here ? T('On, downloaded') : T('On, downloaded by the next run'))
      : o.answer === 'off' ? T('Off') : o.answer === 'asked' ? T('Off (asked on a run, not answered)')
      : (o.changed ? T('Its terms changed: off until you turn it on again') : T('Off'));
    n.append(el('div', 'es-sub', esSize(o.bytes) + (o.gpu === 'nvidia' ? ' · ' + T('for an NVIDIA GPU') : '') + ' · ' + state));
    const on = o.answer === 'on';
    const t = esButton(on ? T('Turn off') : T('Turn on'), 'small', 'entry-optional-turn');
    t.setAttribute('aria-label', on ? T('Turn off {name}', {name: o.set}) : T('Turn on {name}', {name: o.set}));
    const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status');
    t.onclick = async () => { t.disabled = true; uiSay(msg, T('Saving…'));
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/optional/' + encodeURIComponent(o.set), {on: !on, sha256: o.sha256}).catch(x => ({error: String(x)}));
      if (!out || out.error || !out.optional) { t.disabled = false; msg.textContent = (out && out.error) || T('It could not be saved.'); return; }
      redraw(); };
    top.append(n, t, msg); r.append(top);
    r.append(el('p', 'dim', o.why));
    if (o.terms) { const p = el('p', 'dim', T('Under {terms}. Turning it on accepts that.', {terms: o.terms})); p.dataset.part = 'entry-optional-terms'; r.append(p); }
    if (o.answer) {
      const when = (o.at || '').replace('T', ' ').replace('+00:00', ' UTC');
      const who = o.by || T('you');
      r.append(el('p', 'es-sub', o.where === 'run' ? (when ? T('Answered by {who} on a run on {when}.', {who, when}) : T('Answered by {who} on a run.', {who}))
        : (when ? T('Answered by {who} here on {when}.', {who, when}) : T('Answered by {who} here.', {who}))));
    }
    g.append(r);
  }
  return g;
}

// Returns: why scheduled job j waits for the person and what it does, as its files say it; empty for one
// that does not wait.
function entryJobWaits(j){
  const w = el('div'); w.hidden = !j.waits;
  if (!j.waits) return w;
  w.dataset.part = 'entry-schedule-waits';
  const shows = j.shows || {}, text = (label, t, part) => { if (!t) return;
    const d = el('div', 'es-mono es-says', t); d.dataset.part = part; w.append(el('p', 'es-sub', label), d); };
  w.append(el('p', 'es-sub', j.waits));
  for (const n of shows.notes || []) w.append(el('p', 'es-sub', n));
  text(T('What it starts itself:'), shows.starts, 'entry-schedule-starts');
  text(T('What it says now:'), shows.says, 'entry-schedule-says');
  return w;
}

// Returns: the scheduled jobs group (jobs: harness.entries.schedules.jobs_view) of entry e.
function entryJobsGroup(e, jobs, redraw){
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-schedules';
  g.append(el('h6', null, T('Scheduled jobs (Haskap runs each at its time)')));
  const box = el('div', 'es-box');
  for (const j of jobs.jobs || []) {
    const r = el('div', 'es-job'); r.dataset.part = 'entry-schedule'; r.dataset.job = j.id; r.dataset.on = j.on ? '1' : '0';
    const top = el('div', 'es-row');
    const n = el('div', 'es-grow'); n.append(el('b', null, j.name));
    const when = [j.when, j.on ? (j.next ? T('next {when}', {when: j.next}) : '') : T('turned off')].filter(Boolean).join(' · ');
    n.append(el('div', 'es-sub', when));
    const t = esButton(j.on ? T('Turn off') : T('Turn on'), 'small', 'entry-schedule-turn');
    t.setAttribute('aria-label', j.on ? T('Turn off {name}', {name: j.name}) : T('Turn on {name}', {name: j.name}));
    const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status');
    t.onclick = async () => { t.disabled = true;
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/jobs/' + encodeURIComponent(j.id), {on: !j.on, seen: j.seen || ''}).catch(x => ({error: String(x)}));
      // (One changed again is shown as it is now, to be read before the next click.)
      const now = !j.on && out && out.error && out.jobs && (out.jobs.jobs || []).find(x => x.id === j.id);
      if (now) { Object.assign(j, now); const w = entryJobWaits(j); waits.replaceWith(w); waits = w; }
      if (!out || out.error) { t.disabled = false; msg.textContent = (out && out.error) || T('It could not be changed.'); return; }
      announce(j.on ? T('{name} is turned off.', {name: j.name}) : T('{name} is turned on.', {name: j.name})); redraw(); };
    top.append(n, j.waits ? setTag(T('Waits for you'), 'warn') : setTag(j.on ? T('On') : T('Off'), j.on ? 'ok' : ''), t);
    r.append(top);
    let waits = entryJobWaits(j); r.append(waits);
    if (j.unknown) { const p = el('p', 'es-sub', j.unknown); p.dataset.part = 'entry-schedule-unknown'; r.append(p); }
    if (j.changed) { const p = el('p', 'es-sub', j.changed); p.dataset.part = 'entry-schedule-changed'; r.append(p); }
    const more = [j.added, j.last].filter(Boolean).join(' ');
    if (more) r.append(el('p', 'es-sub', more));
    r.append(msg); box.append(r);
  }
  if (!(jobs.jobs || []).length) box.append(el('p', 'es-sub', T('None yet. {name} adds a job when you ask it to do something at a time.', {name: e.name})));
  for (const x of jobs.taken || []) { const p = el('p', 'es-sub', x); p.dataset.part = 'entry-schedule-taken'; box.append(p); }
  const lim = jobs.limit || {};
  if (lim.point) {
    box.append(entryLimitRow(T('Spending limit for its jobs'), lim.max_usd, lim.spent_usd, async usd => {
      const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/schedule-limit', {max_usd: usd});
      if (!out.error) { announce(T('Spending limit saved.')); redraw(); }
      return out;
    }, 'entry-schedule-limit'));
  }
  g.append(box);
  return g;
}

// Returns: the packages entry e installed (s: its Setup), behind a details toggle, each with its
// sha256; null for none. (Storage.)
function entryPackagesList(s){
  if (!(s.packages || []).length) return null;
  const d = el('details', 'es-details'); d.dataset.part = 'entry-setup-packages';
  d.append(el('summary', null, T('Packages it installed: {n} (each checked against its sha256)', {n: s.packages.length})));
  for (const p of s.packages) d.append(el('div', 'es-mono', p.name + ' ' + p.version + (p.sha256 ? ' · sha256 ' + p.sha256.slice(0, 16) + '…' : '')));
  return d;
}

// Starts adding Python extra x to entry e (POST /api/entries/<id>/extras) from button b, saying
// how it goes in msg, then redraw().
async function entryExtraAdd(e, x, b, msg, redraw){
  b.disabled = true; uiSay(msg, T('Checking it against its lock…'));
  const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/extras', {request: e.id + '[' + x + ']'}).catch(err => ({error: String(err)}));
  if (!out || out.error || !out.job) { b.disabled = false; msg.textContent = (out && out.error) || T('It could not be added.'); return; }
  entryExtraFollow(e, out.job, msg, () => { b.disabled = false; redraw(); });
}

// Returns: entry e's Python extras as rows of its Optional features (s: its Setup's extras),
// grouped by what they add ("Messaging", "Voice and speech"…: its adapter's about, else by
// name), each with what it adds, what it takes and Add; then what was added, with its versions
// and checks, and what was refused. null when it offers none.
function entryExtrasGroup(e, s, redraw){
  const ex = s.extras || {};
  if (!((ex.available || []).length || (ex.installed || []).length || (ex.refused || []).length || (ex.own || []).length)) return null;
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-extras';
  g.append(el('h6', null, T('Python extras')));
  g.append(el('p', 'es-sub', (ex.help || T('Optional features {name} can add to itself, each a set of Python packages.', {name: e.name})) + ' '
    + T('Haskap installs only the exact versions its developers locked, checks every file before installing it, and builds any that come only as source code inside its sandbox.')));
  if (ex.problem) g.append(el('p', 'problem', ex.problem));
  const rows = (ex.about && ex.about.length) ? ex.about : (ex.available || []).map(n => ({name: n, group: '', adds: n}));
  let group = null;
  for (const x of rows) {
    if (x.group && x.group !== group) { group = x.group; const h = el('p', 'es-sub', group); h.dataset.part = 'entry-extra-kind'; g.append(h); }
    const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-extra-msg';
    const add = esButton(T('Add'), 'small', 'entry-extra-add'); add.dataset.extra = x.name;
    add.setAttribute('aria-label', T('Add {what}', {what: x.adds}));
    add.onclick = () => entryExtraAdd(e, x.name, add, msg, redraw);
    const r = esItem('entry-extra-row', x.adds, '', T('Python packages: {request}', {request: e.id + '[' + x.name + ']'}), add);
    r.dataset.extra = x.name; r.append(msg); g.append(r);
  }
  if ((ex.included || []).length) { const p = el('p', 'es-sub', T('Already included: {names}.', {names: ex.included.join(', ')})); p.dataset.part = 'entry-extras-included'; g.append(p); }
  const names = (ex.installed || []).map(p => p['for'] ? T('{name} (for {what})', {name: p.name, what: String(p['for']).replace(/^.*\[(.*)\]$/, '$1')}) : p.name);
  if (names.length) {
    const p = el('p', null, T('Added: {names}.', {names: names.join(', ')}));
    p.dataset.part = 'entry-extras-added'; g.append(p);
    const d = el('details', 'es-details'); d.dataset.part = 'entry-extras-hashes';
    d.append(el('summary', null, T('Versions and checks')));
    for (const p of ex.installed || []) { const r = el('div', 'es-mono', p.name + ' ' + p.version + (p.source ? ' · ' + T('built from source') : '') + (p.commit ? ' · ' + T('commit {id}', {id: String(p.commit).slice(0, 12)}) : ' · sha256 ' + String(p.sha256 || '').slice(0, 16) + '…')); r.dataset.part = 'entry-extra'; if (p.source) r.dataset.source = '1'; d.append(r); }
    g.append(d);
  }
  // (Those its own installer added in a run, or an earlier version had: Haskap installs them again.)
  if ((ex.own || []).length) { const o = el('p', 'es-sub', T('Installed before its next run: {names} (every file checked against its lock)', {names: ex.own.join(', ')})); o.dataset.part = 'entry-extra-own'; g.append(o); }
  for (const r of (ex.refused || []).slice(0, 10)) {
    const p = el('p', 'es-sub'); p.dataset.part = 'entry-extra-refused';
    p.textContent = (r.where === 'run' ? T('Not added: {request} (asked for while it worked).', {request: r.request}) : T('Not added: {request}.', {request: r.request}))
      + ' ' + sentence(r.why);
    g.append(p);
  }
  return g;
}

// Returns: the model cache entry e keeps between runs (c: its Setup's cache,
// harness.entries.entry_cache.view): what it holds and its size in one line, and one button
// that says its state in words: "Clear 5.4 GB" while it holds files (asking once more, then
// clearing), "Empty" while it holds none, "In use by a run" while a run of it uses it (both
// disabled). Haskap fills it during the entry's runs; nothing here starts one.
function entryCacheGroup(e, c, redraw){
  const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-cache';
  g.append(el('h6', null, T('Kept between runs')));
  const row = el('div', 'es-row');
  const full = Number(c.bytes) > 0, size = String(c.size_words || '').replace(/^about /, '');
  // Its checked files' share (all it holds for a cache that keeps nothing else), then its other
  // Hugging Face downloads' when it keeps them too (Scientific Skills'), never checked.
  const pinned = c.pinned_bytes === undefined ? full : Number(c.pinned_bytes) > 0;
  const pinnedSize = String(c.pinned_words || c.size_words || '').replace(/^about /, '');
  const sum = el('span', 'es-grow'); sum.dataset.part = 'entry-cache-summary';
  sum.textContent = pinned
    ? T('{what}: {size}, each file checked against the sha256 Haskap recorded before every run.', {what: c.what, size: pinnedSize})
    : T('{what}: none yet. Its next run downloads them once, and Haskap keeps them here for later runs.', {what: c.what});
  if (Number(c.others_bytes) > 0) sum.textContent += ' ' + T('Its other Hugging Face downloads: {size}, kept as downloaded.', {size: String(c.others_words || '').replace(/^about /, '')});
  const b = esButton(c.in_use ? T('In use by a run') : full ? T('Clear {size}', {size}) : T('Empty'), 'ghost small', 'entry-cache-clear');
  b.dataset.state = c.in_use ? 'in-use' : full ? 'full' : 'empty';
  b.disabled = !full || !!c.in_use;
  if (full && !c.in_use) b.setAttribute('aria-label', T('Clear {what} ({size})', {what: c.what, size}));
  const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-cache-msg';
  b.onclick = async () => {
    if (b.dataset.armed !== '1') { b.dataset.armed = '1'; b.textContent = T('Clear {size}?', {size});
      b.setAttribute('aria-label', T('Yes, clear {what}', {what: c.what})); msg.textContent = T('Its next run downloads {what} again.', {what: c.what}); return; }
    b.disabled = true;
    const out = await post('/api/entries/' + encodeURIComponent(e.id) + '/cache/clear', {confirm: true}).catch(x => ({error: String(x)}));
    if (!out || out.error) { msg.textContent = (out && out.error) || T('It could not be cleared.'); b.disabled = false; return; }
    announce(T('Cleared {what}.', {what: c.what})); redraw();
  };
  row.append(sum, b); g.append(row, msg);
  return g;
}

// Follows adding a Python extra (its setup step `job`) inline in msg until it ends, then done().
async function entryExtraFollow(e, job, msg, done){
  for (;;) {
    let j; try { j = await api('/api/entries/' + encodeURIComponent(e.id) + '/extras/' + encodeURIComponent(job)); }
    catch (err) { msg.textContent = T('Could not read how it is going: {error}', {error: err}); return; }
    uiSay(msg, j.words, j.state === 'adding'); uiInStep(msg); msg.dataset.state = j.state;
    if (j.state !== 'adding' || !msg.isConnected) { if (j.state !== 'adding') { announce(j.words); setTimeout(done, 1200); } return; }
    await new Promise(r => setTimeout(r, 2000));
  }
}

// The Setup's groups, in their order: each left out when empty, except Storage.
const ES_GROUPS = [['before', T('Before it can run')], ['optional', T('Optional features')],
  ['own', T('Runs by itself')], ['billing', T('Usage and billing')], ['storage', T('Storage')]];

// Returns: the rows of entry e's Before it can run (s: its Setup, accounts: its accounts by id,
// signin: its vendor sign-in's row or null, redraw): each need of e.needs once (the same needs
// its card's badge shows, harness.ui.catalog_needs), as its own row: a licence its text and
// Accept, a required account its Connect, a required vendor sign-in its Sign in; before it is
// installed (or for a GPU, or what the computer can't give) a row saying what it is, with its
// action off and why; then what Haskap holds back until they are done.
function entryBeforeRows(e, s, accounts, signin, redraw){
  const out = [], needs = e.needs || [];
  const open = needs.filter(n => !(n.met && n.done));
  for (const n of needs) {
    const met = !open.includes(n);
    if (n.kind === 'licence' && s.licence) {
      out.push(entryLicenceGroup(e, s.licence, l => {
        if (e.licence_accept) e.licence_accept.accepted = l.accepted;
        if (typeof catalogNeedMet === 'function') catalogNeedMet(e, 'licence', !!l.accepted);
        redraw(); }));
      continue;
    }
    if (n.kind === 'account' && accounts[n.account]) { out.push(entryAccountRow(accounts[n.account], redraw)); continue; }
    if (n.kind === 'signin' && signin) { out.push(signin); continue; }
    const tag = setTag(met ? T('Done') : n.from_you ? T('Needed') : T('Not on this computer'), met ? 'ok' : 'warn');
    const act = met || typeof catalogNeedAction !== 'function' ? [] : catalogNeedAction(e, n);
    const r = esItem('catalog-need-row', met ? catalogDone(n.done) : (n.thing || n.text), '', '', [tag, ...act]);
    r.dataset.kind = n.kind || ''; r.dataset.met = String(met);
    out.push(r);
  }
  const until = [...new Set(open.map(n => n.until).filter(Boolean))];
  if (until.length) { const p = el('p', 'es-sub cat-needs-until', until.join(' ')); p.dataset.part = 'catalog-needs-until'; out.push(p); }
  return out;
}

// Returns: entry e's "Works best with" (its works_best: a GPU it uses when there is one, a
// companion entry, the person's own programs) as rows of its Optional features, a companion's
// action opening its page.
function entryWorksBestRows(e){
  return (e.works_best || []).map(x => {
    let name = T('Works best with'), act = null, takes = '';
    if (x.kind === 'gpu') name = T('A GPU');
    else if (x.kind === 'companion' && x.entry) {
      name = x.name;
      act = esButton(T('Open {name}', {name: x.name}), 'ghost small', 'catalog-works-companion'); act.dataset.entry = x.entry;
      act.setAttribute('aria-label', T('Open {name}’s page', {name: x.name}));
      act.onclick = ev => { ev.stopPropagation(); if (typeof catalogPopOpen === 'function') catalogPopOpen(x.entry, 'workflow', true); };
    } else if (x.kind === 'tools') { name = T('Your own programs'); takes = x.how || ''; }
    const r = esItem('entry-works-best', name, String(x.text || '').replace(/\.$/, '') + '.', takes, act);
    r.dataset.kind = x.kind || ''; return r;
  });
}

// Draws entry e's Setup into box (after its facts), on every entry, installed or not, in the
// five groups of ES_GROUPS, each opening and closing with its > (setupFold): Before it can run
// (entryBeforeRows), Optional features (its optional downloads, "Works best with", its optional
// accounts and vendor sign-in, its Python extras), Runs by itself (its services with their
// accounts, its scheduled jobs), Usage and billing (requests per run, who pays for its pictures,
// the accounts billed to the person), Storage (its size, what it keeps, its packages, its model
// cache). Before it is installed only what can be said then is there.
async function drawEntrySetup(box, e){
  const got = api('/api/entries/' + encodeURIComponent(e.id) + '/setup');
  let d; try { d = await (box.firstChild ? got : uiWait(box, got, T('Loading…'))); } catch (_) { return; }
  const s = d.setup; if (!s) { box.textContent = ''; return; }
  const sec = el('section', 'es-setup'); sec.dataset.part = 'entry-setup'; sec.id = 'entry-setup-' + e.id;
  sec.dataset.installed = s.installed ? '1' : '0';
  const h = el('h4', null, T('Setup'));
  h.id = 'entry-setup-h-' + e.id; sec.setAttribute('aria-labelledby', h.id); sec.append(h);
  const redraw = () => drawEntrySetup(box, e);
  const G = {};
  for (const [k, title] of ES_GROUPS) { const g = el('div', 'es-group'); g.dataset.part = 'entry-setup-' + k; g.append(el('h5', null, title)); G[k] = g; }
  // A block of its own inside a group (an h6 that opens and closes too).
  const block = (into, title, part, kind) => { const g = el('div', 'es-group'); g.dataset.part = part; if (kind) g.dataset.kind = kind; g.append(el('h6', null, title)); into.append(g); return g; };
  const accounts = Object.fromEntries((s.accounts || []).map(a => [a.id, a]));
  // Up to four names, else the first three and how many more (Hermes has 26 platforms).
  const few = names => names.length <= 4 ? names.join(', ') : T('{names} and {n} more', {names: names.slice(0, 3).join(', '), n: names.length - 3});
  const short = name => name.replace(/\s*\([^)]*\)/g, '').replace(/\s+(bot|app|account)$/i, '').trim() || name;
  // Its own account with its vendor (a skill pack's sign-in): one row like an account's.
  let signin = null;
  if (e.signin && s.installed) {
    signin = el('div', 'es-acc'); signin.dataset.part = 'catalog-account';
    signin.append(entrySigninBox(e.id, e.signin, v => { const was = e.signin.signed_in; e.signin.signed_in = !!v.signed_in;
      if (typeof catalogNeedMet === 'function') catalogNeedMet(e, 'signin', e.signin.signed_in);
      if (was !== e.signin.signed_in) redraw(); }, {row: true}));
  }
  const before = entryBeforeRows(e, s, accounts, e.signin && e.signin.required ? signin : null, redraw);
  G.before.append(...before);
  if (signin && e.signin.required) signin = null;
  // A licence it asks accepted that is not one of its needs (one of its own, accepted since).
  if (s.licence && !(e.needs || []).some(n => n.kind === 'licence')) G.before.append(entryLicenceGroup(e, s.licence, () => redraw()));
  const inBefore = new Set((e.needs || []).filter(n => n.kind === 'account').map(n => n.account));
  // Optional features.
  if ((s.optional || []).length) G.optional.append(entryOptionalGroup(e, s.optional, redraw));
  G.optional.append(...entryWorksBestRows(e));
  const forService = new Set((d.services || []).flatMap(sv => (sv.accounts || []).map(a => a.id)));
  const forAccount = (s.extras || {}).for_account || {};
  const aboutOf = Object.fromEntries(((s.extras || {}).about || []).map(x => [x.name, x]));
  // An account an extra serves (Hermes' Matrix needs its matrix extra): Add on its row, once
  // it is connected. Adding it stays the person's choice: an install, never done by connecting.
  const accountRow = a => {
    const r = entryAccountRow(a, redraw), x = forAccount[a.id];
    if (x && a.connected) {
      const msg = el('span', 'es-sub'); msg.setAttribute('role', 'status'); msg.dataset.part = 'entry-extra-msg';
      const add = esButton(T('Add its Python extra'), 'small', 'entry-account-extra'); add.dataset.extra = x;
      const p = el('div', 'es-who'); p.dataset.part = 'entry-account-needs-extra';
      p.append(el('span', null, (aboutOf[x] || {}).adds
        ? T('It needs the extra for {what}, not added yet.', {what: aboutOf[x].adds.charAt(0).toLowerCase() + aboutOf[x].adds.slice(1)})
        : T('It needs the Python extra {name}, not added yet.', {name: x})), add, msg);
      add.onclick = () => entryExtraAdd(e, x, add, msg, redraw);
      r.append(p);
    }
    return r;
  };
  const rest = (s.accounts || []).filter(a => !forService.has(a.id) && !inBefore.has(a.id));
  if (rest.length || signin) {
    const names = rest.map(a => a.name).concat(signin ? [e.signin.name] : []);
    const g = block(G.optional, forService.size ? T('Optional extras: {names}', {names: few(names)}) : T('Accounts'), 'entry-setup-accounts', 'optional');
    for (const a of rest) g.append(accountRow(a));
    if (signin) { g.append(signin); signin = null; }
  }
  const ex = entryExtrasGroup(e, s, redraw); if (ex) G.optional.append(ex);
  if (s.browser_signins) G.optional.append(entryBrowserSigninsRow(e, s.browser_signins, redraw));
  if ((s.desktop || []).length) G.optional.append(entryDesktopGroup(e, s.desktop));
  // Runs by itself.
  for (const sv of d.services || []) {
    const g = block(G.own, T('Its {name}', {name: sv.service_name}), 'entry-setup-services');
    g.append(entryServiceBlock(e, sv, accounts, redraw));
  }
  const mine = (s.accounts || []).filter(a => forService.has(a.id) && !inBefore.has(a.id));
  if (mine.length) {
    const g = block(G.own, T('For its {service}: {names}', {service: ((d.services || [])[0] || {}).service_name, names: few(mine.map(a => short(a.name)))}), 'entry-setup-accounts', 'service');
    for (const a of mine) g.append(accountRow(a));
  }
  if (d.jobs) G.own.append(entryJobsGroup(e, d.jobs, redraw));
  // Usage and billing.
  if (e.request_limit && typeof requestLimitSetupRow === 'function') G.billing.append(requestLimitSetupRow(e));
  if (e.images) G.billing.append(esItem('catalog-images', T('Images'), e.images.how, '', null));
  const billed = (s.installed ? (s.accounts || []) : (e.accounts || [])).filter(a => a.billed).map(a => a.name);
  if (billed.length) G.billing.append(esItem('entry-setup-billed', T('Paid features'), T('{names}: billed to your account, outside your spending limit.', {names: billed.join(', ')}), '', null));
  // Storage: always (its size at least).
  const size = entrySizeLine(e); if (size) G.storage.append(size);
  if (s.version) G.storage.append(entryVersionRow(e, s.version, redraw));
  if (s.installed && s.home) {
    const g = block(G.storage, T('What it keeps across runs'), 'entry-setup-home');
    const slot = el('div'); slot.dataset.part = 'entry-setup-files'; g.append(slot);
    api('/api/entry-memory?entry=' + encodeURIComponent(e.id)).then(m => {
      const k = (m.entries || [])[0];
      slot.replaceChildren(k && (k.groups || []).length ? entryKeptBlock(k, {changed: redraw})
        : el('p', 'es-sub', T('Nothing yet: its memory and skills appear here after its runs.')));
    }).catch(err => slot.replaceChildren(el('p', 'problem', T('Could not read what it keeps: {error}', {error: err}))));
  }
  const pk = s.installed ? entryPackagesList(s) : null; if (pk) G.storage.append(pk);
  if (s.cache) G.storage.append(entryCacheGroup(e, s.cache, redraw));
  if (G.storage.children.length === 1) G.storage.append(el('p', 'es-sub', s.installed ? T('It keeps nothing of its own between runs.') : T('Not installed yet.')));
  G.before.dataset.met = String(!(e.needs || []).some(n => !(n.met && n.done)));
  if (G.before.dataset.met === 'false') G.before.classList.add('cat-needbox');
  // Each group and each block in it opens and closes with its >; an empty group is left out.
  const fold = (g, key) => {
    for (const c of [...g.children]) if (c.classList.contains('es-group') && /^H6$/.test((c.firstElementChild || {}).tagName || ''))
      c.replaceWith(setupFold(c, key + '|' + c.dataset.part + '|' + (c.dataset.kind || '')));
    return setupFold(g, key);
  };
  for (const [k] of ES_GROUPS) if (k === 'storage' || G[k].children.length > 1) sec.append(fold(G[k], e.id + '|' + k));
  box.replaceChildren(sec);
}

// Its version (an entry its own upgrade skill can upgrade on this computer with the person's
// approval: harness.entries.local_pins, gstack's gstack-upgrade): the one Haskap ships; an
// upgrade being installed; the person's upgrade, with Go back to the shipped one; or an upgrade
// that did not finish, with why, Try again and Go back (POST /api/entries/<id>/version).
// Returns the row.
function entryVersionRow(e, v, redraw){
  const shipped = (v.shipped || {}).tag || '', l = v.local;
  const send = async (body, b) => { b.disabled = true;
    const r = await post('/api/entries/' + encodeURIComponent(e.id) + '/version', body).catch(err => ({error: String(err)}));
    b.disabled = false; if (r && r.version) redraw(); else if (r && r.error) say.textContent = r.error; };
  const say = el('span', 'es-sub'); say.setAttribute('role', 'status');
  const back = () => { const b = esButton(T('Go back to {tag}', {tag: shipped}), 'small', 'entry-version-back');
    b.onclick = () => send({back: true}, b); return b; };
  let state = T('{tag}, the version Haskap ships. An upgrade you approve in a run installs a newer release on this computer.', {tag: shipped}), acts = null;
  if (l && l.state === 'ready') { state = T('{new}, upgraded on this computer (Haskap ships {shipped}).', {new: l.tag, shipped}); acts = [back()]; }
  else if (l && (l.state === 'installing' || l.state === 'approved') && l.busy) state = T('Upgrading to {new} on this computer. Runs use {old} until it is installed.', {new: l.tag, old: shipped});
  else if (l) {
    state = T('The upgrade to {new} did not finish: {error} Runs use {shipped}.', {new: l.tag, error: l.error || '', shipped});
    const again = esButton(T('Try again'), 'small', 'entry-version-retry'); again.onclick = () => send({retry: true}, again);
    acts = [again, back()];
  }
  const r = esItem('entry-setup-version', T('Version'), '', state, acts);
  r.dataset.state = l ? l.state : 'shipped'; r.append(say);
  return r;
}

// The sign-ins of sites the person chose from a browser on this computer, for an entry whose own
// cookie import reads them (gstack's setup-browser-cookies: GET/POST
// /api/entries/<id>/browser-signins): one row saying what is shared, with Choose sites (or
// Change) and Stop sharing. Returns the row.
function entryBrowserSigninsRow(e, v, redraw){
  const c = v.chosen;
  const few = s => s.length <= 4 ? s.join(', ') : T('{names} and {n} more', {names: s.slice(0, 3).join(', '), n: s.length - 3});
  const state = c ? T('{browser} · {profile}: {sites}', {browser: c.browser, profile: c.label || c.profile, sites: few(c.sites)}) : T('None chosen');
  const pick = esButton(c ? T('Change') : T('Choose sites'), 'small', 'entry-signins-choose');
  pick.setAttribute('aria-haspopup', 'dialog');
  pick.onclick = () => entryBrowserSigninsDialog(e, c, redraw);
  const acts = [pick];
  if (c) {
    const stop = esButton(T('Stop sharing'), 'small', 'entry-signins-forget');
    stop.onclick = async () => { stop.disabled = true;
      const r = await post('/api/entries/' + encodeURIComponent(e.id) + '/browser-signins', {forget: true}).catch(() => ({}));
      stop.disabled = false; if (r && 'chosen' in r) redraw(); };
    acts.push(stop);
  }
  const r = esItem('entry-setup-browser-signins', T('Sign-ins from your browser'),
    T('Its setup-browser-cookies imports your sign-ins to the sites you choose here, from your browser on this computer. A run is given those sites’ cookies alone, under a key of its own: never your keyring’s password or any other site’s.'),
    state, acts);
  r.dataset.chosen = c ? '1' : '0';
  return r;
}

// The dialog choosing them: a browser profile of this computer, then its sites (each with how
// many cookies it has), searchable, the ones chosen before ticked; Save keeps them and says how
// many of their cookies Haskap could read.
async function entryBrowserSigninsDialog(e, was, redraw){
  const url = '/api/entries/' + encodeURIComponent(e.id) + '/browser-signins';
  const {body, foot, close} = sheet(T('Sign-ins from your browser'));
  body.dataset.part = 'entry-signins-dialog';
  let d; try { d = await uiWait(body, api(url)); } catch (err) { body.append(el('p', 'problem', String(err))); return; }
  const profiles = d.profiles || [];
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = close;
  if (!profiles.length) {
    body.append(el('p', null, T('No browser with cookies was found on this computer. gstack reads Chrome, Chromium, Brave and Edge, and on a Mac Arc and Comet too.')));
    foot.append(cancel); return;
  }
  const chosen = new Set((was && was.sites) || []);
  const lab = el('label', null, T('Browser profile')); const sel = el('select'); sel.dataset.part = 'entry-signins-profile';
  profiles.forEach((p, i) => { const o = el('option', null, p.browser + ' · ' + p.label); o.value = String(i);
    if (was && was.browser === p.browser && was.profile === p.profile) o.selected = true; sel.append(o); });
  lab.append(sel);
  const find = el('input'); find.type = 'search'; find.placeholder = T('Search sites'); find.setAttribute('aria-label', T('Search sites'));
  find.dataset.part = 'entry-signins-search';
  const list = el('div', 'es-sites'); list.dataset.part = 'entry-signins-sites'; list.setAttribute('role', 'group'); list.setAttribute('aria-label', T('Sites'));
  const said = el('p', 'dim'); said.setAttribute('role', 'status'); said.dataset.part = 'entry-signins-said';
  body.append(lab, find, list, said);
  let sites = [];
  const SHOWN = 100;
  const draw = () => {
    const q = find.value.trim().toLowerCase();
    const match = sites.filter(s => !q || s.site.includes(q));
    // The chosen ones first, then the rest by how many cookies they have.
    match.sort((a, b) => (chosen.has(b.site) - chosen.has(a.site)) || (b.cookies - a.cookies));
    list.replaceChildren(...match.slice(0, SHOWN).map(s => {
      const row = el('label', 'es-site'); const box = el('input'); box.type = 'checkbox'; box.checked = chosen.has(s.site);
      box.dataset.site = s.site;
      box.onchange = () => { if (box.checked) chosen.add(s.site); else chosen.delete(s.site); save.disabled = !chosen.size; };
      row.append(box, el('span', null, s.site), el('span', 'dim', T('Cookies: {n}', {n: s.cookies})));
      return row; }));
    if (match.length > SHOWN) list.append(el('p', 'dim', T('Showing the first {n}; search for the others.', {n: SHOWN})));
  };
  const load = async () => {
    const p = profiles[Number(sel.value)]; said.textContent = '';
    if (!was || was.browser !== p.browser || was.profile !== p.profile) chosen.clear();
    try { sites = (await api(url + '/sites?browser=' + encodeURIComponent(p.browser) + '&profile=' + encodeURIComponent(p.profile))).sites || []; }
    catch (err) { sites = []; said.textContent = T('That browser profile’s cookies could not be read.'); }
    draw(); save.disabled = !chosen.size;
  };
  find.oninput = draw;
  const save = el('button', 'primary', T('Save')); save.type = 'button'; save.dataset.part = 'entry-signins-save';
  save.onclick = async () => {
    const p = profiles[Number(sel.value)]; save.disabled = true;
    const r = await post(url, {browser: p.browser, profile: p.profile, sites: [...chosen]}).catch(err => ({error: String(err)}));
    save.disabled = false;
    if (!r || r.error || !r.chosen) { said.textContent = (r && r.error) || T('Not saved: try again.'); return; }
    const all = r.readable === r.cookies;
    said.textContent = all ? T('Saved. Haskap read all {n} of their cookies.', {n: r.cookies})
      : r.problem === 'keyring' ? T('Saved, but Haskap read only {readable} of their {n} cookies: the others are locked by your system’s keyring, which it could not read here (on Linux it reads it with secret-tool, from libsecret).', {readable: r.readable, n: r.cookies})
      : T('Saved, but Haskap read only {readable} of their {n} cookies: the others are in a form it cannot read.', {readable: r.readable, n: r.cookies});
    redraw();
    if (all) close();
  };
  sel.onchange = load;
  foot.append(cancel, save);
  await load();
}

// Settings: one row of the installed entries with something to set up, each a link to its
// Setup; no row when there is none.
async function drawInstalledEntriesRow(page){
  let d; try { d = await api('/api/entry-setup'); } catch (_) { return; }
  const list = d.entries || []; if (!list.length) return;
  const card = setCard(T('Installed entries'), null, 'settings-group-installed-entries');
  card.dataset.part = 'installed-entries';
  const links = el('div', 'es-files');
  for (const x of list) {
    const b = el('button', 'ghost small', x.name + ((x.missing || []).length ? ' · ' + T('{n} to connect', {n: x.missing.length}) : ''));
    b.type = 'button'; b.dataset.part = 'installed-entry-link'; b.dataset.entry = x.id;
    b.onclick = () => open('catalog', x.id); links.append(b);
  }
  // (Only the accounts an entry needs are counted; its optional ones are on its own page.)
  const box = el('div'); box.append(links);
  card.append(setRow(T('Set up what an entry uses'), T('Accounts, services, scheduled jobs and what it keeps, on each entry’s page.'), box));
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
    r.append(el('span', null, (what ? T('{entry} needs your {account} for {what}.', {entry: m.name, account: a.name, what})
      : T('{entry} needs your {account}.', {entry: m.name, account: a.name})) + (a.billed ? ' ' + ENTRY_BILLED : '')));
    const b = el('button', 'small', T('Connect {name}', {name: a.name})); b.type = 'button'; b.dataset.part = 'entry-account-inline-connect';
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
  p.append(T('Optional:') + ' ');
  [...seen.values()].forEach((a, i) => {
    if (i) p.append(', ');
    const b = el('button', 'link small', a.name); b.type = 'button'; b.dataset.part = 'entry-account-optional'; b.dataset.account = a.id;
    b.title = (a.why || a.what || '') + (a.billed ? ' ' + ENTRY_BILLED : '');
    b.setAttribute('aria-label', T('Connect {name} (optional)', {name: a.name}));
    b.onclick = () => entryAccountPop(a, acc => { if (acc && acc.connected && onChange) onChange(acc); });
    p.append(b);
  });
  return p;
}
