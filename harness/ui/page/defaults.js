// harness/ui/page/defaults.js
// Purpose: The Agent profiles page's Apply recommended setup preview and Restore previous profiles dialog.
// Used by: the page, as one of its parts (harness.ui.server.page_script); page/myagents.js awSplit
//   (defaultsControl: the ▾ menu's Apply recommended setup and Restore previous models).
//
// Apply recommended setup and Restore previous profiles, on the Agent
// profiles page (harness.runtime.profile_defaults; GET /api/profile-defaults,
// POST /api/profile-defaults/apply and /restore). Served inside the page as an
// script after index.html's own (harness.ui.server.page_script), so it
// uses the page's helpers (el, api, post, sentence, announce, kindBadge).
//
// Apply first shows the whole setup as a preview, one compact line per agent:
// its name, the primary it has after Apply, how many backups and what Apply does
// to it. A line opens the agent's full card: what it uses now, what is
// recommended (Primary and Backup 1 for quality, then Backups 2-5 in order, each
// with how it is billed), the reasoning setting and why. Only empty profiles and the ones still holding an
// earlier recommended setup change, and each such change can be unticked; a
// profile you chose yourself is kept unless you tick it. Apply sends the preview's digest, so what is applied is what was
// shown (a stale preview is refused and shown again). The server backs the
// saved profiles up first; one short line says so afterwards. Restore lists
// the backups, newest first, and puts the chosen one back (backing up the
// profiles it replaces). After a subscription is connected, the profiles
// that were still empty are filled by the server: the one line saying so is
// shown above the buttons.
//
// The preview also says, per agent, how far Haskap's own runs back the order (Confidence: Not
// measured yet, Low or Medium, from the local run evidence; published comparisons are cited
// under Sources and are never called proof), why each later backup is there, and has "Apply
// only this", which changes that one profile and nothing else. Its Connections part says which
// connections can be used: a connection that is turned off is Unavailable and never in the
// setup, and a paid API is only a last backup, used when a run's spending is approved.
// "Refresh availability" reads the connections' model lists again (POST /api/catalog/refresh:
// metadata only, never a model request) and says one line per connection; the page asks for
// the connections that are due once when it opens.
const DEF_CSS = `
.def-notice{margin:0 0 8px;padding:6px 10px;border-inline-start:3px solid var(--st-completed);background:var(--panel);border-start-start-radius:0;border-start-end-radius:var(--r-ctl);border-end-end-radius:var(--r-ctl);border-end-start-radius:0;font-size:.9rem}
.def-notice.def-bad{border-inline-start-color:var(--st-failed)}
.def-foot{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px}
dialog.def-dialog{border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);color:inherit;padding:16px 18px;max-width:min(36rem,calc(100vw - 24px));width:100%;box-shadow:var(--shadow-sm)}
dialog.def-dialog::backdrop{background:rgba(0,0,0,.35)}
dialog.def-dialog h3{margin:0 0 6px;font-size:1.05rem}
.def-backups{list-style:none;margin:8px 0 0;padding:0;display:grid;gap:8px}
.def-backups li{border:1px solid var(--line-soft);border-radius:var(--r-box);padding:8px 10px;display:grid;grid-template-columns:1fr auto;gap:2px 10px;align-items:center}
.def-backups .def-when{font-weight:600}
.def-backups .def-what{grid-column:1;color:var(--dim);font-size:.85rem}
.def-backups .def-act{grid-row:1/span 2;grid-column:2;display:flex;gap:6px}
@media (max-width:640px){
  .def-backups li{grid-template-columns:1fr}
  .def-backups .def-act{grid-row:auto;grid-column:1}
}
dialog.def-preview{max-width:min(60rem,calc(100vw - 24px))}
.def-lead{margin:0 0 10px;color:var(--dim);font-size:.9rem}
.def-gaps{list-style:none;margin:0 0 10px;padding:0;display:grid;gap:6px}
.def-gaps li{border-inline-start:3px solid var(--st-warning);background:var(--panel);padding:6px 10px;border-start-start-radius:0;border-start-end-radius:var(--r-ctl);border-end-end-radius:var(--r-ctl);border-end-start-radius:0;font-size:.9rem}
.def-sec{margin:12px 0 4px;font-size:.95rem}
.def-rows{list-style:none;margin:0;padding:0;display:grid;gap:4px}
.def-row{border:1px solid var(--line-soft);border-radius:var(--r-box);font-size:.9rem;min-width:0}
.def-row[data-action=keep],.def-row[data-action=unknown]{border-style:dashed}
.def-sum{display:flex;flex-wrap:wrap;align-items:center;gap:2px 12px;padding-block:2px;padding-inline:2px 10px}
.def-tog{flex:1 1 0;min-width:min(100%,24rem);display:grid;grid-template-columns:1em minmax(6rem,11rem) minmax(0,1fr) auto;gap:2px 10px;align-items:baseline;
  background:none;border:0;border-radius:var(--r-ctl);padding:6px 8px;min-height:40px;text-align:start;color:inherit;font:inherit;cursor:pointer}
.def-tog:hover{background:var(--panel)}
.def-tog .def-chev{color:var(--faint);transition:transform .12s}
.def-tog[aria-expanded=true] .def-chev{transform:rotate(90deg)}
[dir=rtl] .def-tog[aria-expanded=true] .def-chev{transform:rotate(-90deg)}   /* the › is drawn ‹ right to left */
.def-tog .def-prim{min-width:0;overflow-wrap:anywhere}
.def-tog .def-prim .kb{margin-inline-start:6px}
.def-tog .def-nb{color:var(--dim);white-space:nowrap}
.def-side{display:flex;flex-wrap:wrap;align-items:center;gap:2px 12px}
.def-mark{color:var(--dim);font-size:.85rem}
.def-row[data-action=fill] .def-mark,.def-row[data-action=update] .def-mark,.def-row[data-action=replace] .def-mark{color:var(--ink);font-weight:600}
.def-sum label{display:inline-flex;gap:6px;align-items:center;cursor:pointer;font-size:.85rem;min-height:32px}
.def-full{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;align-items:baseline;padding-block:4px 10px;padding-inline:36px 10px;border-top:1px solid var(--line-soft)}
.def-full[hidden]{display:none}
.def-row .def-name{font-weight:600;min-width:0;overflow-wrap:anywhere}
.def-row .k{color:var(--faint);font-size:.82rem}
.def-row .v{min-width:0;overflow-wrap:anywhere}
.def-row .old{color:var(--dim)}
.def-row .def-why{grid-column:1/-1;color:var(--dim);font-size:.85rem}
.def-full .def-tag{grid-column:1/-1;margin:0}
.def-row[data-skip]{opacity:.75}
.def-pos{list-style:none;margin:2px 0 0;padding:0;display:grid;gap:1px;color:var(--dim);font-size:.85rem}
.def-pos .n{display:inline-block;min-width:4.6em;color:var(--faint)}
.def-pos .paid{color:var(--st-warning)}
.def-pos .kb{font-size:11px;padding:0 5px;margin:0 4px}
.def-more,.def-src{margin:0 0 10px;font-size:.85rem;color:var(--dim)}
.def-src{grid-column:1/-1;margin:0}
.def-more summary,.def-src summary{cursor:pointer;width:max-content;max-width:100%}
.def-more p{margin:6px 0 0}
.def-src ul{margin:4px 0 0;padding-inline-start:1.1em;display:grid;gap:3px;overflow-wrap:anywhere}
.def-first{font-weight:600}
.def-row .v .kb{margin-inline-start:6px}
.def-same{margin:10px 0 0;font-size:.9rem}
.def-same summary{cursor:pointer;color:var(--dim)}
.def-pos .def-pr{margin-inline-start:4px}
.def-acts{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;margin-top:2px}
.def-conf{color:var(--faint);font-size:.8rem;margin-inline-start:6px}
.def-tag{color:var(--dim);font-weight:400;font-size:.82rem;margin-inline-start:6px}
.def-row .old .def-off{color:var(--st-failed)}
.def-conns{list-style:none;margin:0 0 10px;padding:0;display:grid;gap:3px;font-size:.88rem}
.def-conns li{display:flex;flex-wrap:wrap;gap:2px 8px;align-items:baseline;min-width:0}
.def-conns .def-cn{font-weight:600}
.def-conns .def-cd{color:var(--dim);overflow-wrap:anywhere;min-width:0}
.def-conns .def-none{color:var(--dim)}
.def-connhead{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:12px 0 4px}
.def-connhead h4{margin:0;font-size:.95rem}
.def-connhead .dim{font-size:.82rem}
.def-done{margin:0 0 10px}
@media (max-width:640px){
  .def-tog{grid-template-columns:1em minmax(0,1fr) auto}
  .def-tog .def-prim{grid-column:2 / -1;grid-row:2}
  .def-full{grid-template-columns:1fr;padding-inline-start:12px}
  .def-side{padding-block:0 4px;padding-inline:34px 0}
  .def-row .k{margin-top:4px}
}`;
// Adds DEF_CSS to the page head once, when this script loads.
(() => { const s = document.createElement('style'); s.id = 'defaults-css'; s.textContent = DEF_CSS; document.head.append(s); })();

// The page's state across redraws: the last answer, a request in flight, the notice to show once,
// the backup awaiting confirmation, the drawing number, and the preview's ticks (replace, skip).
// Also: the connections as Model providers lists them (conns), the last refresh's answer (refreshed),
// the agents' profile views (views: custom agents), when the due connections were last asked for
// (expiryAt), the line said after Apply only this (done), the agents whose full card is open (open)
// and the server's line about the last automatic fill this page view showed ({text, at, dismissed}):
// kept across redraws until dismissed, and marked shown on the server, so a reload says it no more.
const defState = {data: null, busy: false, error: '', flash: '', flashBad: false, confirmRestore: '', seq: 0, replace: new Set(), skip: new Set(),
  conns: null, refreshed: null, views: null, expiryAt: 0, done: '', open: new Set(), fill: null};

// A Unix time as a short local date and time ("17 Oct 14:05"), as the page says every time.
function defWhen(t){
  return whenText(new Date((t || 0) * 1000).toISOString());
}

// Reads GET /api/profile-defaults (the proposal, backups, notice and digest); include and skip are
// profile ids to replace or leave out. Stores the answer in defState.data (null on failure, with
// defState.error) and returns it.
async function defLoad(include, skip){
  const parts = [];
  if ((include || []).length) parts.push('include=' + encodeURIComponent(include.join(',')));
  if ((skip || []).length) parts.push('skip=' + encodeURIComponent(skip.join(',')));
  const q = parts.length ? '?' + parts.join('&') : '';
  const r = await api('/api/profile-defaults' + q).catch(e => ({ok: false, error: String(e)}));
  defState.data = r && r.ok ? r : null; defState.at = Date.now();
  defState.error = r && r.ok ? '' : ((r && r.error) || T('no answer'));
  return defState.data;
}

// The page's hook: the notice above the bar (what was just done, else the server's last automatic
// fill, once, with Dismiss) and the two buttons in it, Apply recommended setup (the preview) and
// Restore previous profiles (enabled once a backup exists). rerender redraws the page after a
// change. Sends GET /api/profile-defaults (only the newest drawing's answer is used), and POST
// /api/profile-defaults/notice-seen once the fill line is shown.
function defaultsControl(page, bar, rerender){
  // The page is redrawn after every change: only the newest drawing's answer counts.
  const mine = ++defState.seq;
  const notice = el('p', 'def-notice'); notice.id = 'defaults-notice'; notice.hidden = true; notice.dataset.part = 'defaults-notice';
  notice.setAttribute('role', 'status');
  bar.before(notice);
  const applyBtn = el('button', 'ghost', T('Apply recommended setup')); applyBtn.type = 'button'; applyBtn.id = 'defaults-apply';
  applyBtn.disabled = defState.busy;
  const restoreBtn = el('button', 'ghost', T('Restore previous profiles')); restoreBtn.type = 'button'; restoreBtn.id = 'defaults-restore-open';
  restoreBtn.disabled = true;
  bar.append(applyBtn, restoreBtn);
  // Shows a line in the notice (in the failure tone when bad); hides it when empty.
  const say = (line, bad) => { notice.textContent = line; notice.classList.toggle('def-bad', !!bad); notice.hidden = !line; };
  // The server's line about the last automatic fill: told the server once it is shown (it is then
  // not said after a reload), kept for this page view until Dismiss is pressed.
  const fillNotice = d => {
    if (!defState.fill && d.notice) {
      defState.fill = {text: d.notice, at: d.notice_at, dismissed: false};
      post('/api/profile-defaults/notice-seen', {at: d.notice_at}).catch(() => null);
    }
    const f = defState.fill; if (!f || f.dismissed) return;
    say(f.text);
    const x = el('button', 'link small', T('Dismiss')); x.type = 'button'; x.dataset.part = 'defaults-notice-dismiss';
    x.setAttribute('aria-label', T('Dismiss this notice'));
    x.onclick = () => { f.dismissed = true; notice.hidden = true; };
    notice.append(' ', x);
  };
  // What was just done here (applied, restored) first; else the last automatic fill.
  if (defState.flash) { say(defState.flash, defState.flashBad); defState.flash = ''; defState.flashBad = false; }
  applyBtn.onclick = () => defPreviewDialog(rerender);
  restoreBtn.onclick = () => defRestoreDialog(rerender);
  // The connections whose model list is due are read again once when the page opens (nothing
  // is sent for one that is not due), at most every ten minutes from here.
  if (Date.now() - defState.expiryAt > 600000) {
    defState.expiryAt = Date.now();
    post('/api/catalog/refresh', {why: 'expiry'}).catch(() => null);
  }
  // The backups and the last automatic fill. Read with the page (renderProfilesPage) when it can
  // be: then shown at once, and the later answer only updates Restore (the notice never appears
  // late above the buttons, moving them).
  const show = (d, notice_) => { if (notice_ && notice.hidden) fillNotice(d);
    restoreBtn.disabled = !(d.backups || []).length;
    restoreBtn.title = (d.backups || []).length ? '' : T('No backup yet: one is kept each time a setup is applied.'); };
  const early = defState.data && Date.now() - (defState.at || 0) < 5000;
  if (early) show(defState.data, true);
  defLoad().then(d => { if (d && mine === defState.seq) show(d, !early); });
}

// Opens the Restore dialog: the backups listed newest first, each restored after a confirmation
// (POST /api/profile-defaults/restore), then the page is redrawn with rerender. A refusal is said in
// the dialog.
async function defRestoreDialog(rerender){
  let dlg = document.getElementById('defaults-restore');
  if (!dlg) { dlg = el('dialog', 'def-dialog'); dlg.id = 'defaults-restore'; dlg.setAttribute('aria-labelledby', 'defaults-restore-h'); document.body.append(dlg); }
  const d = await defLoad();
  // Draws the dialog's list, with Restore and Cancel on the backup being confirmed.
  const draw = () => {
    dlg.textContent = '';
    const h = el('h3', null, T('Restore previous profiles')); h.id = 'defaults-restore-h';
    dlg.append(h, el('p', 'dim', T('A backup is kept each time a setup is applied or restored. Restoring one puts its profiles back; the profiles it replaces are backed up too.')));
    const rows = (d && d.backups) || [];
    if (!rows.length) dlg.append(el('p', null, T('No backup yet.')));
    const ul = el('ul', 'def-backups');
    for (const b of rows) {
      const li = el('li'); li.dataset.backup = b.name;
      li.append(el('span', 'def-when', defWhen(b.taken_at)));
      const what = ((d.reasons || {})[b.reason] || T('Backup')) + ' · ' + plural(b.profiles, T('{n} saved profile', {n: b.profiles}), T('{n} saved profiles', {n: b.profiles}));
      li.append(el('span', 'def-what', what));
      const act = el('span', 'def-act');
      if (defState.confirmRestore === b.name) {
        const yes = el('button', 'primary small', T('Restore')); yes.type = 'button'; yes.className = 'primary small'; yes.dataset.part = 'defaults-restore-confirm';
        yes.onclick = async () => {
          yes.disabled = true;
          const r = await post('/api/profile-defaults/restore', {backup: b.name}).catch(e => ({ok: false, error: String(e)}));
          defState.confirmRestore = '';
          if (!r || !r.ok) { const e = el('p', 'problem', T('Not restored: {error}', {error: sentence((r && r.error) || T('no answer'))})); e.setAttribute('role', 'alert'); dlg.append(e); return; }
          defState.flash = T('Restored the profiles from {when}. The profiles it replaced were backed up.', {when: defWhen(b.taken_at)});
          dlg.close(); announce(defState.flash); rerender();
        };
        const no = el('button', 'ghost small', T('Cancel')); no.type = 'button';
        no.onclick = () => { defState.confirmRestore = ''; draw(); };
        act.append(yes, no);
      } else {
        const go = el('button', 'small', T('Restore…')); go.type = 'button'; go.dataset.part = 'defaults-restore-pick';
        go.setAttribute('aria-label', T('Restore the backup from {when}', {when: defWhen(b.taken_at)}));
        go.onclick = () => { defState.confirmRestore = b.name; draw(); };
        act.append(go);
      }
      li.append(act); ul.append(li);
    }
    dlg.append(ul);
    const foot = el('div', 'def-foot'); const close = el('button', 'ghost', T('Close')); close.type = 'button'; close.id = 'defaults-restore-close';
    close.onclick = () => { defState.confirmRestore = ''; dlg.close(); };
    foot.append(close); dlg.append(foot);
  };
  defState.confirmRestore = '';
  draw();
  if (!dlg.open) dlg.showModal();
}

// A profile's current chain: the first model, then "Backups: 1. ...", or "Not set"; an entry that
// cannot be used now (off[i], its reason) says "(Unavailable)" with the reason as its title.
// Returns the span.
function defChain(labels, off){
  const v = el('span', 'v');
  if (!labels || !labels.length) { v.append(el('span', 'old', T('Not set'))); return v; }
  // One entry's label, marked when it cannot be used now.
  const one = (l, i) => { const x = el('span', null, l); const why = (off || [])[i];
    if (why) { const u = el('span', 'def-off', ' (' + T('Unavailable') + ')'); u.title = sentence(why); u.dataset.part = 'defaults-now-unavailable'; x.append(u); }
    return x; };
  v.append(one(labels[0], 0));
  if (labels.length > 1) { const b = el('div', 'old', T('Backups:') + ' ');
    labels.slice(1).forEach((l, i) => { if (i) b.append('; '); b.append((i + 1) + '. ', one(l, i + 1)); }); v.append(b); }
  return v;
}

// How far Haskap's own runs on this computer back a model for this kind of work (model_evidence:
// none, under 20 steps, 20 or more): a word for none and few, and for more what is known of them,
// counted. Never a claim that a model is better.
const DEF_CONF = {none: T('Not measured yet'), low: T('Low'), medium: ''};
// Returns: what local evidence ``c`` of a model counts, in words.
const defSteps = c => T('Finished {done} steps here and did not do {missed}; steps that failed for a reason Haskap cannot tell are not counted.',
  {done: c.accepted || 0, missed: (c.n || 0) - (c.accepted || 0)});

// The agent's confidence line from its primary's local evidence. Returns the span.
function defConfidence(a){
  const c = (((a.positions || [])[0] || {}).confidence) || {};
  const label = c.label in DEF_CONF ? c.label : 'none';
  const v = el('span', 'v'); v.dataset.part = 'defaults-confidence'; v.dataset.conf = label;
  if (label === 'medium') { v.append(defSteps(c)); return v; }
  const rest = label === 'low' ? T('Few Haskap runs of this kind here.')
    : T('No Haskap runs of this kind here; the order rests on the sources below.');
  v.append(el('b', null, DEF_CONF[label]), ' · ' + rest);
  return v;
}

// The recommended order: the primary first and plainest, then each backup on one short line with how
// it is billed, in the same badge as the primary's (smaller). A paid API is never said as if it will
// run: it is used only if it is enabled and the run's spending is approved. Returns the span.
function defPositions(a){
  const v = el('span', 'v');
  const pos = a.positions || [];
  if (!pos.length) { v.append(el('span', 'old', T('Not set'))); return v; }
  const first = el('span', 'def-first', pos[0].label); v.append(first, kindBadge(pos[0].billing));
  if (pos.length > 1) {
    const ol = el('ol', 'def-pos'); ol.dataset.part = 'defaults-positions';
    pos.slice(1).forEach((p, i) => {
      const li = el('li'); li.dataset.billing = p.billing;
      li.append(el('span', 'n', T('Backup {n}', {n: i + 1})), p.label, kindBadge(p.billing));
      // The same words as the profile editor's note.
      // (A paid API's condition is said once, under Connections, not on each backup.)
      const note = p.billing === 'api' || p.shared_with === null || p.shared_with === undefined ? ''
        : p.shared_with === 0 ? T('Shares the primary’s usage limit') : T('Shares backup {n}’s usage limit', {n: p.shared_with});
      if (note) { const s = el('span', null, note); s.dataset.part = 'defaults-position-note'; li.append(s); }
      // Why a later backup is there, in the notes' short words (the server's sentence is its
      // title): Backup 1's reason is in the agent's reason, a shared plan's in the note above, a
      // paid API's under Connections.
      if (i >= 1 && p.reason && !note && p.billing !== 'api') { const r = el('span', 'def-pr', T('Its own usage limit')); r.title = p.reason; r.dataset.part = 'defaults-position-reason';
        r.append(el('span', 'sr-only', ': ' + p.reason)); li.append(r); }
      // Haskap's own runs, where there are any for this model and work.
      const c = p.confidence || {};
      if (c.label === 'low' || c.label === 'medium') { const k = el('span', 'def-conf', c.label === 'low' ? T('Low confidence') : defSteps(c)); if (c.label === 'low') k.title = T('Few Haskap runs of this kind here.'); k.dataset.part = 'defaults-position-confidence'; li.append(k); }
      ol.append(li);
    });
    v.append(ol);
  }
  return v;
}

// What the reason rests on, folded: the figures each of Primary and Backup 1 is cited from (and
// whether that is provisional), then each source as read. Returns the details, or null when there
// is nothing to cite.
function defSources(a){
  const ev = a.evidence || {}, texts = (defState.data || {}).sources || {};
  const ul = el('ul');
  for (const k of ['primary', 'backup1']) {
    if (!ev[k + '_cited'] && !ev[k + '_provisional']) continue;
    ul.append(el('li', null, ev[k + '_model'] + ': ' + (ev[k + '_cited'] ? ev[k + '_cited'] + '.' : '')
      + (ev[k + '_provisional'] ? ' ' + T('Provisional: vendor-reported, or no accepted Haskap run.') : '')));
  }
  for (const k of new Set([...(ev.sources || []), ...(a.sources || [])])) if (texts[k]) ul.append(el('li', null, texts[k]));
  if (!ul.childNodes.length) return null;
  const det = el('details', 'def-src'); det.dataset.part = 'defaults-sources';
  det.append(el('summary', null, T('Sources')), ul);
  return det;
}

// The short word for what Apply does to an agent, on its compact line (the server's sentence,
//   action_words, is its title).
const DEF_MARK = {fill: T('Will fill'), update: T('Will update'), replace: T('Will replace your choice'), keep: T('Your choice, kept'),
  unknown: T('No record of who chose this'), skip: T('Left as it is'), same: T('Already matches')};

// One agent's row in the preview, compact: a line with its name, the primary it has after Apply,
//   how many backups and what Apply does, with its "Apply this change" or "Replace" tick (a tick
//   works the preview out again, keeping the ticks in defState). The line opens the full card:
//   now, recommended, reasoning, confidence, why and its sources, and "Apply only this" where the
//   recommendation differs from what is saved. Which cards are open is kept in defState.open
//   across a tick. Returns the list item.
function defRow(a){
  const li = el('li', 'def-row'); li.dataset.part = 'defaults-row'; li.dataset.profile = a.profile; li.dataset.action = a.action;
  const view = (defState.views || {})[a.profile];
  const fullId = 'defaults-full-' + a.profile;
  // The line: what the agent has after Apply (the recommendation when it changes, else what it uses now).
  const changes = ['fill', 'update', 'replace'].includes(a.action);
  const after = changes ? (a.positions || []).map(p => ({label: p.label, billing: p.billing}))
    : (a.current_labels || []).map((label, i) => ({label, billing: ((a.current_billing || [])[i]) || ''}));
  const tog = el('button', 'def-tog'); tog.type = 'button'; tog.dataset.part = 'defaults-row-toggle';
  tog.setAttribute('aria-controls', fullId);
  const chev = el('span', 'def-chev', '›'); chev.setAttribute('aria-hidden', 'true');
  const name = el('span', 'def-name', a.name);
  if (view && view.custom) { const t = el('span', 'def-tag', T('My agent')); name.append(t); }
  const prim = el('span', 'def-prim'); prim.dataset.part = 'defaults-primary';
  // (A paid API is marked; a subscription's connection name already says what it is.)
  if (after[0]) { prim.append(after[0].label); if (after[0].billing === 'api') prim.append(kindBadge('api', true)); }
  else prim.append(el('span', 'old', T('Not set')));
  const n = Math.max(0, after.length - 1);
  const nb = el('span', 'def-nb', n ? plural(n, T('+{n} backup', {n}), T('+{n} backups', {n})) : T('No backups')); nb.dataset.part = 'defaults-backups';
  tog.append(chev, name, prim, nb);
  const mark = el('span', 'def-mark', DEF_MARK[a.action] || a.action_words || ''); mark.dataset.part = 'defaults-mark';
  if (a.action_words) mark.title = a.action_words;
  const side = el('span', 'def-side'); side.append(mark);
  const sum = el('div', 'def-sum'); sum.append(tog, side);
  if (['fill', 'update', 'skip'].includes(a.action)) {
    // A change can be left out: the profile then stays as it is.
    const lab = el('label'); const cb = el('input'); cb.type = 'checkbox'; cb.dataset.part = 'defaults-take';
    cb.checked = !defState.skip.has(a.profile);
    if (a.action === 'skip') li.dataset.skip = '';
    cb.onchange = () => { if (cb.checked) defState.skip.delete(a.profile); else defState.skip.add(a.profile);
      defCount(); defPreviewDialog(defState.rerender, a.profile); };
    lab.append(cb, T('Apply this change')); side.append(lab);
  }
  if (['keep', 'unknown', 'replace'].includes(a.action)) {
    const lab = el('label'); const cb = el('input'); cb.type = 'checkbox'; cb.dataset.part = 'defaults-replace';
    cb.checked = defState.replace.has(a.profile);
    // Replacing one can re-fit another (the Evaluator around Research): the
    // preview is worked out again with it, so Apply applies what is shown.
    cb.onchange = () => { if (cb.checked) defState.replace.add(a.profile); else defState.replace.delete(a.profile);
      defCount(); defPreviewDialog(defState.rerender, a.profile); };
    // Short on the line, beside what is kept; nothing records who chose an 'unknown' one, so it
    // is not called "my choice".
    cb.setAttribute('aria-label', a.standing === 'custom' ? T('Replace my choice with the recommendation') : T('Replace it with the recommendation'));
    lab.append(cb, T('Replace'));
    side.append(lab);
  }
  // The full card, open when the person opened it.
  const full = el('div', 'def-full'); full.id = fullId; full.dataset.part = 'defaults-full';
  if (view && view.custom) {
    const rank = view.template_name || view.base_name || (defState.views[view.template || view.base] || {}).name || '';
    if (rank) { const t = el('p', 'def-tag', T('Ranked as {name}', {name: rank})); t.dataset.part = 'defaults-custom'; full.append(t); }
  }
  const now = defChain(a.current_labels, a.current_unavailable); now.classList.add('old');
  full.append(el('span', 'k', T('Now')), now, el('span', 'k', T('Recommended')), defPositions(a));
  full.append(el('span', 'k', T('Reasoning')), el('span', 'v', a.reasoning_words || ''));
  if ((a.positions || []).length) full.append(el('span', 'k', T('Confidence')), defConfidence(a));
  full.append(el('div', 'def-why', (a.rationale ? a.rationale + ' ' : '') + (a.reason || '')));
  const src = defSources(a); if (src) full.append(src);
  if (a.proposed && a.changed && ['fill', 'update', 'skip', 'keep', 'unknown', 'replace'].includes(a.action)) {
    const acts = el('div', 'def-acts');
    const one = el('button', 'small', T('Apply only this')); one.type = 'button'; one.dataset.part = 'defaults-apply-one';
    one.setAttribute('aria-label', T('Apply the recommendation to {name} only', {name: a.name}));
    one.onclick = () => defApplyOne(a, one);
    acts.append(one); full.append(acts);
  }
  // Opens or folds the card; the line never moves.
  const show = on => { full.hidden = !on; tog.setAttribute('aria-expanded', String(on)); li.dataset.open = String(on);
    if (on) defState.open.add(a.profile); else defState.open.delete(a.profile); };
  tog.onclick = () => show(full.hidden);
  show(defState.open.has(a.profile));
  li.append(sum, full);
  return li;
}

// Apply only this: changes agent a's profile and no other. The setup for a alone is worked out
//   with every other agent kept as it is now (GET /api/profile-defaults with a included and the
//   others' changes skipped); when that differs from the row shown, the row is shown again with
//   it and nothing is saved (press again to apply what is shown). Else POST
//   /api/profile-defaults/apply with that preview's digest (the profiles are backed up first),
//   then the preview is worked out again with one line saying what was done, and the page behind
//   it is redrawn.
async function defApplyOne(a, btn){
  if (defState.busy) return;
  defState.busy = true; btn.disabled = true; btn.setAttribute('aria-busy', 'true');
  const d = defState.data || {};
  const others = ((d.proposal || {}).agents || []).filter(x => x.profile !== a.profile && ['fill', 'update', 'skip'].includes(x.action)).map(x => x.profile);
  const include = ['keep', 'unknown', 'replace'].includes(a.action) ? [a.profile] : [];
  const q = (include.length ? 'include=' + encodeURIComponent(include.join(',')) + '&' : '') + 'skip=' + encodeURIComponent(others.join(','));
  const alone = await api('/api/profile-defaults?' + q).catch(e => ({ok: false, error: String(e)}));
  const row = alone && alone.ok ? ((alone.proposal || {}).agents || []).find(x => x.profile === a.profile) : null;
  const dlg = document.getElementById('defaults-preview');
  // Says a line at the top of the preview (the failure tone when bad).
  const say = (line, bad) => { const p = dlg && dlg.querySelector('[data-part=defaults-done]');
    if (p) { p.textContent = line; p.classList.toggle('def-bad', !!bad); p.hidden = !line; } };
  if (!row || !row.proposed) { defState.busy = false; btn.disabled = false; btn.removeAttribute('aria-busy');
    say(T('Not applied: {error}', {error: sentence((alone && alone.error) || T('no recommendation for {name}', {name: a.name}))}), true); return; }
  if (JSON.stringify(row.proposed) !== JSON.stringify(a.proposed)) {
    // With the others as they are now, the recommendation for this agent is another one.
    defState.busy = false;
    const li = dlg && dlg.querySelector('[data-part=defaults-row][data-profile="' + CSS.escape(a.profile) + '"]');
    if (li) { defState.open.add(a.profile); const fresh = defRow({...row, action: a.action, action_words: a.action_words}); li.replaceWith(fresh);
      const n = el('p', 'def-why', T('With the other agents as they are now, this is the recommendation for {name}. Nothing was saved.', {name: a.name}));
      n.setAttribute('role', 'status'); fresh.querySelector('[data-part=defaults-full]').append(n); const b = fresh.querySelector('[data-part=defaults-apply-one]'); if (b) b.focus(); }
    return;
  }
  const r = await post('/api/profile-defaults/apply', {digest: alone.digest, include, skip: others}).catch(e => ({ok: false, error: String(e)}));
  defState.busy = false;
  if (!r || !r.ok) {
    btn.disabled = false; btn.removeAttribute('aria-busy');
    say((r && r.stale) ? T('Your profiles changed meanwhile. Look at the recommendation again.') : T('Not applied: {error}', {error: sentence((r && r.error) || T('no answer'))}), true);
    return;
  }
  defState.done = r.changed ? T('Applied to {name} only. The other agents are unchanged; Restore previous profiles puts the old one back.', {name: a.name})
    : T('{name} already matches the recommendation.', {name: a.name});
  announce(defState.done);
  if (defState.rerender) defState.rerender();
  defPreviewDialog(defState.rerender, '');
}

// A Unix time as a local hour and minute ("22:12").
const defClock = t => defWhen(t).split(' ').pop();

// One connection's short line from what its last refresh did (x: a refresh answer's route entry,
// or the cached one; when: 'now' read by this page's refresh, 'earlier' answered from a check
// under ten minutes old, 'cache' the last check before this page): the model list read and how
// many models, or runtime checked where no list exists, or not read; with the check's time
// unless it is now. '' when nothing was checked yet.
function defListLine(x, when){
  const n = x.offered_count, ns = x.listed_not_supported || [];
  const count = n === null || n === undefined ? '' : plural(n, T('{n} model', {n}), T('{n} models', {n}));
  const extra = ns.length ? ' ' + T('{n} not supported by Haskap yet: {names}.', {n: ns.length, names: ns.slice(0, 3).join(', ') + (ns.length > 3 ? ', …' : '')}) : '';
  const now = when === 'now' || !x.at, earlier = when === 'earlier', time = x.at ? defClock(x.at) : '', day = x.at ? defWhen(x.at) : '';
  if (x.state === 'unsupported') return (now ? T('Runtime checked') : earlier ? T('Runtime checked at {time}', {time})
    : T('Runtime checked {when}', {when: day})) + '.';
  if (x.state === 'failed') return T('Model list not read; Haskap kept what it knew.');
  if (x.state === 'deduplicated') return T('Answered from the check at {time}', {time: defClock(x.at)}) + (count ? ': ' + count : '') + '.' + extra;
  if (x.state === 'refreshed') return (now ? T('Model list read') : earlier ? T('Model list read at {time}', {time})
    : T('Model list read {when}', {when: day})) + (count ? ': ' + count : '') + '.' + extra;
  return '';
}

// A connection's name, a paid API named as one (the Anthropic API, not Anthropic).
const defConnName = c => routeKind(c.id) === 'api' && !/API/.test(c.name) ? c.name + ' API' : c.name;

// The Connections part of the preview: one line per connection that is connected or turned off
// (Available or Unavailable, with what the last refresh said of it), one line for the ones not
// connected, and the Refresh availability button. A connection that is turned off is never in
// the setup; a paid API is only a last backup, used when a run's spending is approved.
// Returns the fragment (heading line and list).
function defConnections(){
  const out = document.createDocumentFragment();
  const head = el('div', 'def-connhead'); head.dataset.part = 'defaults-connections-head';
  const h = el('h4', null, T('Connections')); h.id = 'defaults-connections-h';
  const btn = el('button', 'ghost small', T('Refresh availability')); btn.type = 'button'; btn.id = 'defaults-refresh';
  btn.disabled = !!defState.refreshing;
  const when = el('span', 'dim'); when.dataset.part = 'defaults-checked';
  head.append(h, btn, when);
  const ul = el('ul', 'def-conns'); ul.dataset.part = 'defaults-connections'; ul.setAttribute('aria-labelledby', h.id);
  ul.setAttribute('aria-live', 'polite');
  const cat = (defState.data || {}).catalog || {}, got = ((defState.refreshed || {}).routes) || {};
  const list = defState.conns || [];
  // The facts several connections share, said once under the list: no model list, paid API.
  const off = [], noList = [], paid = [];
  let last = 0;
  for (const c of list) {
    const e = cat[c.id] || {}; if (e.at) last = Math.max(last, e.at);
    if (!c.connected && !c.disconnected) { off.push(defConnName(c)); continue; }
    const li = el('li'); li.dataset.part = 'defaults-connection'; li.dataset.route = c.id;
    const ok = c.connected && c.switch && c.usable;
    li.dataset.state = ok ? 'available' : 'unavailable';
    const chip = el('span', 'avail ' + (ok ? 'ok' : 'bad'), ok ? T('Available') : T('Unavailable'));
    li.append(el('span', 'def-cn', defConnName(c)), chip);
    let detail;
    if (!c.switch) detail = T('Turned off: never in this setup or a run.');
    else if (!c.connected) detail = T('Disconnected: never in this setup or a run.');
    else if (!c.usable) detail = sentence(c.status_reason || c.reason || c.status || T('Cannot be used now.'));
    else {
      // What the last refresh did for this connection: this page's refresh answer, else the cache.
      // (A connection answered from an earlier check keeps that check's kind: one without a list
      // is still one without a list.)
      const g = got[c.id];
      const x = g && g.state === 'deduplicated' && e.state === 'unsupported' ? {...g, state: 'unsupported'} : g || e;
      if (x.state === 'unsupported') noList.push(defConnName(c));
      if (routeKind(c.id) === 'api') paid.push(defConnName(c));
      detail = defListLine(x, !g ? 'cache' : g.state === 'deduplicated' ? 'earlier' : 'now');
    }
    if (detail) { const x = el('span', 'def-cd', detail); x.dataset.part = 'defaults-connection-line'; li.append(x); }
    ul.append(li);
  }
  if (off.length) { const li = el('li', 'def-none', T('Not connected: {names}.', {names: off.join(', ')})); li.dataset.part = 'defaults-not-connected'; ul.append(li); }
  const both = n => n.length === 1 ? n[0] : T('{list} and {last}', {list: n.slice(0, -1).join(', '), last: n[n.length - 1]});
  if (noList.length) { const names = both(noList);
    const li = el('li', 'def-none', plural(noList.length, T('{names} has no model list; Haskap checks its models against the runtime it installs.', {names}),
      T('{names} have no model list; Haskap checks their models against the runtime it installs.', {names})));
    li.dataset.part = 'defaults-no-list'; ul.append(li); }
  // What is true of paid APIs for this setup: the recommendation puts them last; a list kept as it
  // is may have one first (said, with the agents); any of them runs only with approved spending.
  if (paid.length) {
    const kept = (((defState.data || {}).proposal || {}).agents || []).filter(a => ['keep', 'unknown', 'none'].includes(a.action)
      && !defState.replace.has(a.profile) && (a.current_billing || [])[0] === 'api').map(a => a.name);
    const names = kept.length ? both(kept) : '';
    const li = el('li', 'def-none', T('The recommendation puts a paid API only last.') + ' '
      + (kept.length ? plural(kept.length, T('Kept as they are, {names} uses a paid API first.', {names}), T('Kept as they are, {names} use a paid API first.', {names})) + ' ' : '')
      + T('A run uses a paid API only when its spending is approved.'));
    li.dataset.part = 'defaults-paid'; ul.append(li); }
  const r = defState.refreshed;
  when.textContent = r ? plural(r.requests, T('Checked now: {n} model-list read, no model requests.', {n: r.requests}),
    T('Checked now: {n} model-list reads, no model requests.', {n: r.requests}))
    : last ? T('Model lists checked {when}.', {when: defWhen(last)}) : '';
  // Reads the connections' model lists again (metadata only), then works the preview out again.
  btn.onclick = async () => {
    defState.refreshing = true; btn.disabled = true; btn.setAttribute('aria-busy', 'true'); uiSay(when, T('Checking…'));
    const r = await post('/api/catalog/refresh', {why: 'user'}).catch(e => ({ok: false, error: String(e)}));
    defState.refreshing = false;
    if (!r || !r.ok) { btn.disabled = false; btn.removeAttribute('aria-busy'); when.textContent = T('Not checked: {error}', {error: sentence((r && r.error) || T('no answer'))}); return; }
    defState.refreshed = r;
    await defPreviewDialog(defState.rerender, '');
    const again = document.getElementById('defaults-refresh'); if (again) again.focus();
  };
  out.append(head, ul);
  return out;
}

// Updates the preview's Apply button to the number of changes it would make.
function defCount(){
  const d = defState.data; const btn = document.getElementById('defaults-preview-apply');
  if (!d || !btn) return;
  const n = (d.changes || []).filter(c => !defState.skip.has(c.profile)).length + [...defState.replace].filter(p => !(d.changes || []).some(c => c.profile === p)).length;
  btn.textContent = n ? plural(n, T('Apply {n} change', {n}), T('Apply {n} changes', {n})) : T('Nothing to apply');
  btn.disabled = !n || defState.busy;
}

// The preview: nothing is saved until "Apply" in it. Rows that change come first, then your own
//   choices (kept unless ticked), then the ones with no record of who chose them, then the ones
//   that already match, folded.
// Inputs: ticked is the profile whose tick was just changed (the ticks are kept, the preview is
//   worked out again and the footer stays); '' after a stale Apply (ticks kept, dialog drawn again);
//   absent, a new preview with no ticks.
// Side effects: GET /api/profile-defaults with the ticks; Apply waits for a preview in progress,
//   then posts /api/profile-defaults/apply with the preview's digest and ticks (the server refuses
//   a stale digest, and the preview is shown again), closes the dialog, announces the outcome and
//   calls rerender.
async function defPreviewDialog(rerender, ticked){
  let dlg = document.getElementById('defaults-preview');
  if (!dlg) { dlg = el('dialog', 'def-dialog def-preview'); dlg.id = 'defaults-preview'; dlg.setAttribute('aria-labelledby', 'defaults-preview-h'); document.body.append(dlg); }
  defState.rerender = rerender;
  if (ticked === undefined) { defState.replace = new Set(); defState.skip = new Set(); defState.refreshed = null; defState.done = ''; defState.views = null; defState.open = new Set(); }
  const h = el('h3', null, T('Recommended setup')); h.id = 'defaults-preview-h';
  // Worked out again after a tick: the rows stay in place until the new ones come.
  const top = dlg.scrollTop;
  if (!ticked) { dlg.textContent = ''; dlg.append(h, uiAreaLoader(T('Working out the setup…'))); }
  else dlg.setAttribute('aria-busy', 'true');
  if (!dlg.open) dlg.showModal();
  // An Apply pressed while it is worked out again waits for it (go.onclick).
  defState.loading = defLoad([...defState.replace], [...defState.skip]);
  // The connections (GET /api/providers) and, once, the agents' views (custom agents and their
  // base, GET /api/agent-profiles), read with it; a tick reads neither again.
  const side = [];
  if (!ticked) side.push(api('/api/providers').then(r => { defState.conns = (r && r.providers) || []; }, () => { defState.conns = defState.conns || []; }));
  if (!defState.views) side.push(api('/api/agent-profiles').then(r => { defState.views = Object.fromEntries(((r && r.profiles) || []).map(p => [p.id, p])); }, () => {}));
  await Promise.all(side);
  const d = await defState.loading;
  dlg.removeAttribute('aria-busy');
  // After a tick the footer stays where it is (an Apply being pressed is not
  // replaced under the pointer); the rest is drawn again before it.
  const kept = ticked ? dlg.querySelector(':scope > .def-foot') : null;
  for (const n of [...dlg.childNodes]) if (n !== kept) n.remove();
  const body = document.createDocumentFragment();
  body.append(h);
  if (!d) { const e = el('p', 'problem', T('Could not make a proposal: {error}', {error: sentence(defState.error || T('no answer'))})); e.setAttribute('role', 'alert'); body.append(e); }
  else {
    const done = el('p', 'def-notice def-done', defState.done); done.dataset.part = 'defaults-done'; done.setAttribute('role', 'status');
    done.hidden = !defState.done; defState.done = ''; body.append(done);
    body.append(el('p', 'def-lead', T('Each agent gets a model ranked for its kind of work, then backups for when a plan runs out. Your own choices are kept unless you tick them, and your profiles are backed up first.')));
    const more = el('details', 'def-more'); more.dataset.part = 'defaults-how';
    more.append(el('summary', null, T('How it is chosen')),
      el('p', null, T('The primary and backup 1 are chosen for how well they do the role, from published comparisons (each agent\'s Sources). Backups 2 to 5 keep the work going when a plan is used up: other subscriptions first, then a second model on one already listed (it shares that plan\'s limit), and a paid API last, used only if it is enabled and the run\'s spending is approved.')),
      el('p', null, T('Confidence says how many of Haskap\'s own runs on this computer back the primary for this kind of work: Not measured yet, Low (fewer than 20 results) or Medium. Published comparisons are not proof that a model is better for your task.')),
      el('p', null, T('Empty profiles and profiles that still hold an earlier recommended setup change unless you untick them; saved ones with no record of who chose them are kept unless you tick them.')));
    body.append(more);
    body.append(defConnections());
    const p = d.proposal || {};
    if ((p.gaps || []).length) {
      const ul = el('ul', 'def-gaps'); ul.setAttribute('aria-label', T('Gaps and usage limits in this setup'));
      // A connection placed after the others for a usage limit says so (p.limits).
      for (const g of p.gaps) { const li = el('li', null, g); li.dataset.part = (p.limits || []).includes(g) ? 'defaults-limit' : 'defaults-gap'; ul.append(li); }
      body.append(ul);
    }
    const agents = p.agents || [];
    const groups = [[T('Will change'), a => ['fill', 'update', 'skip'].includes(a.action), 'defaults-change'],
                    [T('Your own choices, kept'), a => a.action === 'keep' || (a.action === 'replace' && a.standing === 'custom'), 'defaults-kept'],
                    // Saved, but nothing records who chose them: said so, kept unless ticked.
                    [T('No record of who chose this, kept'), a => a.action === 'unknown' || (a.action === 'replace' && a.standing !== 'custom'), 'defaults-unknown']];
    for (const [title, test, part] of groups) {
      const rows = agents.filter(test);
      if (!rows.length) continue;
      const hh = el('h4', 'def-sec', title + ' (' + rows.length + ')'); body.append(hh);
      const ul = el('ul', 'def-rows'); ul.dataset.part = part;
      for (const a of rows) ul.append(defRow(a));
      body.append(ul);
    }
    const same = agents.filter(a => a.action === 'same');
    if (same.length) {
      const det = el('details', 'def-same'); det.dataset.part = 'defaults-same';
      det.append(el('summary', null, plural(same.length, T('{n} agent already matches', {n: same.length}), T('{n} agents already match', {n: same.length}))));
      const ul = el('ul', 'def-rows'); for (const a of same) ul.append(defRow(a)); det.append(ul);
      body.append(det);
    }
    const none = agents.filter(a => a.action === 'none');
    if (none.length) body.append(el('p', 'dim', T('Kept as they are: {names}.', {names: none.map(a => a.name).join(', ')})));
  }
  if (kept) {
    kept.before(body); defCount();
    if (!d) document.getElementById('defaults-preview-apply').disabled = true;
    dlg.scrollTop = top;
    const cb = dlg.querySelector('[data-part=defaults-row][data-profile="' + CSS.escape(ticked) + '"] [data-part=defaults-replace]'); if (cb) cb.focus();
    return;
  }
  dlg.append(body);
  const foot = el('div', 'def-foot');
  const go = el('button', 'primary', T('Apply')); go.type = 'button'; go.id = 'defaults-preview-apply';
  const no = el('button', 'ghost', T('Cancel')); no.type = 'button'; no.id = 'defaults-preview-cancel';
  no.onclick = () => dlg.close();
  // Apply: POST /api/profile-defaults/apply {digest, include, skip}; a stale answer redraws the preview.
  go.onclick = async () => {
    if (defState.loading) await defState.loading;
    if (defState.busy || !defState.data) return;
    defState.busy = true; go.disabled = true; go.setAttribute('aria-busy', 'true');
    const r = await post('/api/profile-defaults/apply', {digest: defState.data.digest, include: [...defState.replace], skip: [...defState.skip]}).catch(e => ({ok: false, error: String(e)}));
    defState.busy = false;
    if (r && r.stale) { defPreviewDialog(rerender, ''); return; }
    if (!r || !r.ok) {
      defState.flash = T('Not applied: {error}', {error: sentence((r && r.error) || T('no answer'))}); defState.flashBad = true;
    } else {
      const unknown = r.unknown ? '; ' + plural(r.unknown, T('{n} profile with no record of who chose it kept', {n: r.unknown}),
        T('{n} profiles with no record of who chose them kept', {n: r.unknown})) : '';
      defState.flash = r.changed ? plural(r.changed, T('Applied to {n} agent', {n: r.changed}), T('Applied to {n} agents', {n: r.changed}))
        + (r.kept ? '; ' + T('{n} of your own choices kept', {n: r.kept}) : '') + unknown + '. ' + T('Restore previous profiles puts the old ones back.')
        : r.kept || r.unknown ? T('Nothing changed: every agent already matches the recommended setup or is kept as it is.')
        : T('Nothing changed: every agent already matches the recommended setup.');
    }
    dlg.close(); announce(defState.flash); rerender();
  };
  foot.append(go, no); dlg.append(foot);
  defCount();
  if (!d) { go.disabled = true; }
  if (ticked) { dlg.scrollTop = top; const cb = dlg.querySelector('[data-part=defaults-row][data-profile="' + CSS.escape(ticked) + '"] [data-part=defaults-replace]'); if (cb) cb.focus(); }
}
