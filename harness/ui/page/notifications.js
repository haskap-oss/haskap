// harness/ui/page/notifications.js
// Purpose: One notification layer for every event, drawn from the list Haskap keeps (GET
//   /api/notifications, harness.ui.notifications_routes): three kinds. "Needs you" (an approval,
//   a question, something that failed) is a card with the amber "!" and its button that stays
//   until acted on or closed (× closes the card; the item stays in the list). "Done" (an answer,
//   a run finished, merged, signed in) is a card that goes after 20 s (toastLife: a pointer or
//   focus holds it). "Saved" (a confirmation, Moved to Trash with Undo) is a short line of its
//   own above the message box (notifySaved), never a card and never in the list. At most three
//   cards (one at phone width), what needs you first; past that, "N more in Notifications".
//   The bell in the sidebar's foot, with its count (amber while something needs you), opens the
//   list: "Needs you · N" first, then "Earlier"; each row with its mark, title, words, where and
//   when, its button and Dismiss; Mark all read, Clear earlier and Settings. Read and dismissed
//   are kept by Haskap, so every tab and device agrees.
//   No card for the conversation (or its run) open in a visible, focused page: its item goes in
//   the list already read. Away (the tab hidden or the window not focused), the page's title
//   starts with "(N) ", N being what needs you, and, when Settings > Notifications turns them
//   on, the browser's notification (Web Notification API; one per event across tabs: its tag is
//   the event's id, and a BroadcastChannel lets one tab alert) or, in the desktop app, the
//   system's own (desktop/electron: Electron's Notification, asked for through the app's fixed
//   haskap://app/notify, /tray and /login actions, never a bridge; a click comes back as
//   window.HaskapNotifications.open(id)), with a short sound for what needs you when chosen (never in
//   quiet hours or a voice call; a browser plays it only after the page was used). What needs you
//   rings while the page is in use too, even from the conversation open now (notifRingHere): an
//   agent's @you is heard, as a chat's mention is. Several at
//   once from one conversation are one notification ("3 updates in <conversation>"); clicking
//   one shows Haskap and opens the item. And Settings > Notifications (drawNotificationSettings), with
//   the tray and Start Haskap when I log in (notifLogin, also read by page/workflow_schedules.js).
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html (the bell in the
//   sidebar's foot, syncDocTitle, Settings' section list), page/trash.js,
//   page/myagents.js, page/projects.js, page/projctx.js, index.html renamedToast and the
//   provider cards, and every Settings row through setSaved (page/settings_kit.js) (notifySaved),
//   page/new_planner.js (notifSeen).
//
// Nothing here sends anything outside this computer: no outside push service is used.

const NOTIF_CSS = `
button.notif-bell{position:relative;border:0;background:none;cursor:pointer;font:inherit}
button.notif-bell[aria-expanded=true]{background:var(--panel);color:var(--ink)}
.notif-bell svg{flex:none}
.notif-count{position:absolute;top:1px;inset-inline-end:1px;min-width:16px;height:16px;padding:0 4px;box-sizing:border-box;border-radius:min(8px,var(--r-cap));
  font-size:10.5px;font-weight:700;line-height:16px;text-align:center;color:var(--st-on,#fff);background:var(--accent-fill);font-style:normal}
.notif-count.needs{background:var(--st-warning)}
.notif-count[hidden]{display:none}
/* The "needs you" mark: the amber warning triangle of a catalog card's Needs from you (--mk-warn,
   page/catalog.js). */
.notif-mark{width:22px;height:22px;flex:none;margin-top:1px;background:var(--st-warning);
  -webkit-mask:var(--mk-warn) center/contain no-repeat;mask:var(--mk-warn) center/contain no-repeat}
.notif-ok{width:20px;height:20px;flex:none;display:grid;place-items:center;margin-top:1px}
.notif-ok i{width:8px;height:8px;border-radius:var(--r-dot,50%);background:var(--st-completed)}
.notif-ok.bad i{background:var(--st-failed)}
/* The list, a panel above the bell. */
.notif-panel{position:fixed;z-index:70;width:min(400px,calc(100vw - 24px));max-height:min(560px,calc(100vh - 96px));display:flex;flex-direction:column;
  background:var(--raised);border:1px solid var(--line);border-radius:var(--r-card);box-shadow:var(--shadow-lg);overflow:hidden;animation:rise .15s ease-out}
.notif-head{display:flex;align-items:center;gap:8px;padding:12px 14px 10px;border-bottom:1px solid var(--line-soft)}
.notif-head h3{margin:0;font-size:14.5px;flex:1}
.notif-body{overflow:auto;padding:4px 0 8px}
.notif-foot{border-top:1px solid var(--line-soft);padding:8px 14px;display:flex;flex-wrap:wrap;gap:6px 12px;justify-content:space-between;align-items:center;font-size:12.5px;color:var(--dim)}
.notif-foot .notif-links{display:flex;gap:12px}
.notif-sec{font-size:11.5px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--faint);padding:10px 14px 4px}
.notif-row{display:flex;gap:10px;align-items:flex-start;padding:9px 14px;cursor:pointer;position:relative}
.notif-row:hover,.notif-row:focus-visible{background:var(--panel)}
.notif-row[data-read=false]::after{content:"";position:absolute;inset-inline-end:14px;top:14px;width:7px;height:7px;border-radius:var(--r-dot,50%);background:var(--accent)}
.notif-row .notif-text{flex:1;min-width:0;padding-inline-end:14px}
.notif-row .notif-t{font-size:13.5px;font-weight:600;line-height:1.3;overflow-wrap:anywhere}
.notif-row[data-read=true] .notif-t{font-weight:500}
.notif-row .notif-w{font-size:12.5px;color:var(--ink);opacity:.85;margin-top:1px;overflow-wrap:anywhere}
.notif-row .notif-m{font-size:11.5px;color:var(--faint);margin-top:3px}
.notif-acts{display:flex;gap:6px;margin-top:7px;flex-wrap:wrap;align-items:center}
.notif-acts button{min-height:26px;padding:0 10px;font-size:12px}
.notif-row .notif-x{position:absolute;inset-inline-end:8px;bottom:8px;opacity:0;font-size:12px;min-height:22px;padding:0 6px;color:var(--dim)}
.notif-row:hover .notif-x,.notif-row:focus-within .notif-x{opacity:1}
@media (hover:none){.notif-row .notif-x{opacity:1}}
.notif-empty{padding:18px 14px;color:var(--dim);font-size:13px;margin:0}
/* Cards: Needs you stays (no bar; "Stays until you act"); Done keeps the 20 s bar. */
.toast.notif-needs{border-color:color-mix(in srgb,var(--st-warning) 55%,var(--line));cursor:default}
.toast.notif-needs .tt,.toast.notif-needs .ts2{white-space:normal;overflow-wrap:anywhere}
.toast .notif-acts{margin-top:9px}
.toast .notif-acts button{min-height:28px;padding:0 11px;font-size:12.5px}
.toast .notif-stays{font-size:11px;color:var(--faint);margin-inline-start:auto}
.toast[hidden]{display:none}
.notif-more{align-self:flex-end;font-size:12.5px;background:var(--raised);border:1px solid var(--line);border-radius:var(--r-pill);padding:4px 12px;
  box-shadow:var(--shadow-md);cursor:pointer;color:var(--ink);min-height:0}
/* Saved: a short line of its own, centred above the message box, never in the stack. */
.saved-line{position:fixed;z-index:52;transform:translateX(-50%);display:flex;align-items:center;gap:12px;max-width:calc(100vw - 24px);box-sizing:border-box;
  padding-block:8px;padding-inline:14px 10px;border-radius:var(--r-pill);background:var(--ink);color:var(--bg);font-size:13px;box-shadow:var(--shadow-lg);animation:saved-rise .15s ease-out;
  pointer-events:none}
/* At phone width: at the top, centred (whatever the last placing said). */
@media (max-width:860px){.saved-line{left:50%!important;top:64px!important;bottom:auto!important}}
@keyframes saved-rise{from{opacity:0;transform:translate(-50%,8px)}to{opacity:1;transform:translate(-50%,0)}}
.saved-line>*{pointer-events:auto}
.saved-line .saved-words{overflow-wrap:anywhere}
.saved-line button{min-height:26px;padding:0 10px;font-size:12.5px;background:transparent;color:var(--bg);flex:none;
  border:1px solid color-mix(in srgb,var(--bg) 40%,transparent);border-radius:var(--r-pill)}
.saved-line button:hover:not(:disabled){background:color-mix(in srgb,var(--bg) 14%,transparent);color:var(--bg)}
.saved-line button.saved-x{border:0;padding:0 6px;font-size:15px;line-height:1}
@media (prefers-reduced-motion:reduce){.saved-line,.notif-panel{animation:none}}
/* Settings > Notifications. */
.notif-kinds{width:100%;border-collapse:collapse;font-size:13.5px;margin-top:6px}
.notif-kinds th{text-align:start;font-size:12px;font-weight:600;color:var(--dim);padding:6px 8px;border-bottom:1px solid var(--line-soft)}
.notif-kinds th:not(:first-child),.notif-kinds td:not(:first-child){text-align:center;width:110px}
.notif-kinds td{padding:9px 8px;border-bottom:1px solid var(--line-soft);vertical-align:middle}
.notif-kinds td small{display:block;color:var(--dim);font-size:12px}
.notif-kinds input{width:16px;height:16px;accent-color:var(--accent);min-height:0}
.notif-kinds .notif-always{font-size:12px;color:var(--dim)}
.notif-kinds-off{opacity:.6}
.notif-times{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:13.5px;flex-basis:100%}
.notif-times input{width:auto;min-height:34px;font-size:14px}
.notif-tones{flex-basis:100%;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px;margin-top:4px}
.notif-tone{display:flex;align-items:center;gap:10px;padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-ctl,8px);background:var(--raised);min-width:0}
.notif-tone:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.notif-tone label{display:flex;align-items:center;gap:10px;flex:1;min-width:0;cursor:pointer}
.notif-tone input{margin:0;flex:none}
.notif-tone-words{display:flex;flex-direction:column;min-width:0}
.notif-tone-words b{font-weight:600;font-size:13.5px}
.notif-tone-words small{color:var(--dim);font-size:12px;overflow-wrap:anywhere}
.notif-tone button{flex:none}
@media (max-width:560px){.notif-kinds th:not(:first-child),.notif-kinds td:not(:first-child){width:74px}}
`;
(() => { const s = document.createElement('style'); s.id = 'notif-css'; s.textContent = NOTIF_CSS; document.head.append(s); })();

// What the page last read of the list, and what it shows of it.
const NOTIF = {items: [], needs: 0, unread: 0, settings: null, loaded: false, known: new Set(),
  cards: new Map(), panel: null, seen: new Map(), timer: 0, busy: false, alerted: new Map(), shownOs: new Map()};
// How often the list is read: every 3 s while the page shows and is in use (the page's own poll
// at its fast pace: work live or input in the last minute, index.html pollEvery); every 10 s while
// it shows but nobody uses it, and while it is away (hidden or unfocused: what finishes is still
// alerted, at most 10 s late). Input brings the 3 s pace back at once (notifInput).
const NOTIF_POLL = 3000, NOTIF_POLL_IDLE = 10000, NOTIF_POLL_AWAY = 10000, NOTIF_DONE_MS = 20000;
// The list's pace now (see above).
function notifPace(){
  if (notifAway()) return NOTIF_POLL_AWAY;
  try { if (typeof pollEvery === 'function' && typeof POLL_IDLE !== 'undefined' && pollEvery() >= POLL_IDLE) return NOTIF_POLL_IDLE; }
  catch (_) {}
  return NOTIF_POLL;
}
// In the desktop app (desktop/electron, whose page says Electron in its user agent): its fixed
// application actions, asked for as the page's other ones are (window.open of a haskap://app
// address, which the app intercepts and checks: policy.appAction); null in a browser.
const NOTIF_DESK = /\bElectron\//.test(navigator.userAgent || '') ? Object.freeze({
  notify: n => { const q = new URLSearchParams({id: n.id, title: n.title, body: n.body || ''}); if (n.needs) q.set('needs', '1');
    (window.nativeOpen || window.open)('haskap://app/notify?' + q.toString()); },
  setTray: on => { (window.nativeOpen || window.open)('haskap://app/tray?on=' + (on ? '1' : '0')); },
  setLogin: on => { (window.nativeOpen || window.open)('haskap://app/login?on=' + (on ? '1' : '0')); },
}) : null;
const notifDesk = () => NOTIF_DESK;
// Start Haskap when I log in, as the computer has it: {can (it can be set here), on}; null when that is not
// known. In the desktop app the app says it (window.HaskapLogin, as the page loads and at each change), else
// Haskap's own answer does (harness.runtime.login_start).
const notifLogin = () => (notifDesk() ? NOTIF.deskLogin : NOTIF.login) || null;
// Turns it on or off. Returns: what the computer has then (notifLogin's), or null when nothing answered.
async function notifSetLogin(on){
  const desk = notifDesk();
  if (!desk) { const d = await notifSend('login', {on}); return d && d.login ? {...d.login, error: d.error} : null; }
  return new Promise(done => {
    const late = setTimeout(() => { NOTIF.loginSaid = null; done(null); }, 5000);
    NOTIF.loginSaid = s => { clearTimeout(late); NOTIF.loginSaid = null; done(s); };
    desk.setLogin(on);
  });
}
// Away: the tab is hidden or the window does not have focus.
const notifAway = () => document.hidden || !document.hasFocus();
// The count in the page's title while away: what needs you (0 otherwise).
function notifTitleCount(){ return NOTIF.loaded && notifAway() ? NOTIF.needs : 0; }

// ------------------------------------------------------------------ reading the list

// Reads the list (scan: the sources first) and shows what is new. Returns the answer, or null.
async function notifPoll(scan){
  let d; try { d = await api('/api/notifications' + (scan ? '?scan=1' : '')); } catch (_) { return null; }
  if (d && Array.isArray(d.items)) notifTake(d);
  return d;
}
// Sends an action and takes the list it answers with. Returns the answer.
async function notifSend(what, body){
  const d = await post('/api/notifications/' + what, body).catch(e => reachError(e));
  if (d && Array.isArray(d.items)) notifTake(d, true);
  return d;
}
// Reads the list again after `wait` ms, then on its pace.
function notifSchedule(wait){
  clearTimeout(NOTIF.timer);
  if (wait == null) wait = notifPace();
  NOTIF.due = Date.now() + wait;
  NOTIF.timer = setTimeout(async () => { await notifPoll(); notifSchedule(); }, wait);
}
// The person did something in the shown page: a read at the 3 s pace if the idle one has it later.
function notifInput(){
  if (!NOTIF.started || !NOTIF.loaded || notifAway()) return;
  if (NOTIF.due - Date.now() > NOTIF_POLL) notifSchedule(NOTIF_POLL);
}
for (const e of ['pointerdown', 'keydown', 'wheel', 'touchstart'])
  document.addEventListener(e, notifInput, {capture: true, passive: true});

// Whether item it comes from what is open in a visible, focused page (its conversation or its
// run), or is an answer drawn there a moment ago (notifSeen).
function notifHere(it){
  if (typeof view === 'undefined') return false;
  const conv = it.conversation, run = it.run;
  const open = (conv && view.kind === 'planner' && view.id === conv)
    || (run && view.kind === 'entryrun' && view.id === run);
  const seenAt = conv ? NOTIF.seen.get(conv) : 0;
  return (open && !notifAway()) || (it.event === 'done' && !!seenAt && seenAt >= it.at * 1000 - 30000);
}
// Conversation id's answer was drawn in its open page, seen (page/new_planner.js): an answer said
// a moment later shows no card.
function notifSeen(id){ if (id && !notifAway()) NOTIF.seen.set(id, Date.now()); }

// Takes the list d: what is new is a card (unless it is from what is open, then read at once), an
// alert when away, and the bell, the panel and the title are drawn again. local: the answer to
// this page's own action: what is new in it is left to the next read, which shows it).
function notifTake(d, local){
  NOTIF.items = d.items; NOTIF.needs = d.needs || 0; NOTIF.unread = d.unread || 0;
  if (d.settings) { NOTIF.settings = d.settings; notifTray(); }
  if (d.login) NOTIF.login = d.login;
  // A card whose item is gone, read (here or on another device) or done is closed.
  for (const [id, t] of NOTIF.cards) {
    const it = d.items.find(i => i.id === id);
    if (!it || it.read || (it.done && t.dataset.kind === 'needs')) { t.remove(); NOTIF.cards.delete(id); }
  }
  if (local) { notifPaint(); return; }
  const first = !NOTIF.loaded;
  NOTIF.loaded = true;
  const fresh = d.items.filter(i => !NOTIF.known.has(i.id)).reverse();
  fresh.forEach(i => NOTIF.known.add(i.id));
  const here = [], alerts = [];
  for (const it of fresh) {
    // On opening: what needs you and was not read is shown as its cards; nothing else old.
    if (first) { if (it.kind === 'needs' && !it.done && !it.read) notifCard(it); continue; }
    if (it.read || (it.kind === 'needs' && it.done)) continue;
    if (notifHere(it)) { here.push(it.id); continue; }
    notifCard(it); alerts.push(it);
  }
  if (here.length) notifSend('read', {ids: here});
  if (alerts.length) notifAlert(alerts);
  // Something that needs you (an agent's @you, a question, an approval) rings while you are
  // here too, in the conversation it came from or elsewhere in the app, as a chat rings for a
  // mention: the sound only (away, notifAlert rings with its notification).
  if (!notifAway() && fresh.some(i => !i.read && i.kind === 'needs' && !i.done)) notifRingHere();
  notifPaint();
}

// Plays the needs-you sound while the page is in use, as Settings > Notifications says: its sound
// on, not in quiet hours, not on a voice call.
function notifRingHere(){
  const s = NOTIF.settings || {};
  if (s.sound && !notifQuiet(s) && !notifInCall()) notifSound();
}

// ------------------------------------------------------------------ the bell and the list

const NOTIF_BELL = '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>';
// When it happened, in words: "just now", "5 min ago", "3 h ago", else the day.
function notifWhen(at){
  const m = Math.max(0, Math.round((Date.now() - at * 1000) / 60000));
  if (m < 1) return T('just now');
  if (m < 60) return T('{n} min ago', {n: m});
  if (m < 24 * 60) return T('{n} h ago', {n: Math.round(m / 60)});
  const d = new Date(at * 1000); return dayText(d);
}
const notifOpenNeeds = () => NOTIF.items.filter(i => i.kind === 'needs' && !i.done);
// Returns: item it's mark: the amber "!" for what needs you, else a dot (red when it went wrong).
function notifMark(it){
  if (it.kind === 'needs' && !it.done) { const m = el('span', 'notif-mark'); m.setAttribute('aria-hidden', 'true'); return m; }
  const m = el('span', 'notif-ok' + (it.bad ? ' bad' : '')); m.setAttribute('aria-hidden', 'true'); m.append(el('i')); return m;
}
// Draws the bell's count and label, the open panel and the page's title.
function notifPaint(){
  const b = $('#notif-bell');
  if (b) {
    const needs = NOTIF.needs, n = needs || NOTIF.unread;
    const c = b.querySelector('.notif-count');
    c.hidden = !n; c.textContent = n > 99 ? '99+' : String(n); c.classList.toggle('needs', !!needs);
    b.dataset.needs = String(needs); b.dataset.unread = String(NOTIF.unread);
    const label = needs ? plural(needs, T('Notifications: {n} needs you', {n: needs}), T('Notifications: {n} need you', {n: needs}))
      : NOTIF.unread ? T('Notifications: {n} unread', {n: NOTIF.unread}) : T('Notifications');
    b.setAttribute('aria-label', label); b.title = label;
  }
  if (NOTIF.panel) notifDrawPanel();
  if (typeof syncDocTitle === 'function') syncDocTitle();
}
// Returns: one row of the list for item it.
function notifRow(it){
  const r = el('div', 'notif-row'); r.dataset.part = 'notif-row'; r.dataset.id = it.id; r.dataset.read = String(!!it.read);
  r.dataset.kind = it.kind === 'needs' && !it.done ? 'needs' : 'done';
  r.tabIndex = 0; r.setAttribute('role', 'button');
  const tx = el('div', 'notif-text');
  tx.append(el('div', 'notif-t', it.title));
  if (it.words) tx.append(el('div', 'notif-w', it.words));
  tx.append(el('div', 'notif-m', [it.where, notifWhen(it.at)].filter(Boolean).join(' · ')));
  if (it.kind === 'needs' && !it.done && it.action) {
    const acts = el('div', 'notif-acts'); const a = el('button', 'primary small', it.action); a.type = 'button';
    a.dataset.part = 'notif-row-action';
    a.onclick = e => { e.stopPropagation(); notifPanelClose(); notifOpen(it, true); };
    acts.append(a); tx.append(acts);
  }
  const x = el('button', 'ghost small notif-x', T('Dismiss')); x.type = 'button'; x.dataset.part = 'notif-dismiss';
  x.setAttribute('aria-label', T('Dismiss: {title}', {title: it.title}));
  x.onclick = e => { e.stopPropagation(); const c = NOTIF.cards.get(it.id); if (c) { c.remove(); NOTIF.cards.delete(it.id); }
    notifSend('dismiss', {id: it.id}).then(() => { const f = NOTIF.panel && NOTIF.panel.querySelector('.notif-row'); if (f) f.focus(); }); };
  r.append(notifMark(it), tx, x);
  r.onclick = () => { notifPanelClose(); notifOpen(it, true); };
  r.onkeydown = e => { if (e.key === 'Enter' && e.target === r) { e.preventDefault(); r.onclick(); } };
  return r;
}
// Draws the panel's list: Needs you first, then Earlier.
function notifDrawPanel(){
  const body = NOTIF.panel && NOTIF.panel.querySelector('.notif-body'); if (!body) return;
  const keep = document.activeElement && body.contains(document.activeElement) ? document.activeElement.closest('.notif-row') : null;
  const keepId = keep ? keep.dataset.id : '';
  body.textContent = '';
  const needs = notifOpenNeeds(), rest = NOTIF.items.filter(i => !(i.kind === 'needs' && !i.done));
  if (!NOTIF.items.length) body.append(el('p', 'notif-empty', T('Nothing yet. When a run finishes or something needs you, Haskap lists it here.')));
  if (needs.length) { const s = el('div', 'notif-sec', T('Needs you · {n}', {n: needs.length})); s.dataset.part = 'notif-needs-head'; body.append(s, ...needs.map(notifRow)); }
  if (rest.length) { const s = el('div', 'notif-sec', T('Earlier')); s.dataset.part = 'notif-earlier-head'; body.append(s, ...rest.map(notifRow)); }
  if (keepId) { const r = body.querySelector('.notif-row[data-id="' + CSS.escape(keepId) + '"]'); if (r) r.focus(); }
  notifPlacePanel();
}
// Places the panel above the bell, inside the window.
function notifPlacePanel(){
  const p = NOTIF.panel, b = $('#notif-bell'); if (!p || !b) return;
  const r = b.getBoundingClientRect(), w = p.offsetWidth;
  // The bell out of sight (a phone's closed sidebar): the panel at the foot of the screen, centred.
  if (!r.width || r.right <= 0 || r.left >= innerWidth || r.bottom <= 0 || r.top >= innerHeight) {
    p.style.left = Math.max(12, (innerWidth - w) / 2) + 'px'; p.style.bottom = '12px'; return;
  }
  // Its inline start on the bell's (the right edge on a right-to-left page).
  const start = getComputedStyle(b).direction === 'rtl' ? r.right - w : r.left;
  p.style.left = Math.max(12, Math.min(start, innerWidth - w - 12)) + 'px';
  p.style.bottom = Math.max(12, innerHeight - r.top + 8) + 'px';
}
// Opens or closes the list.
function notifPanelToggle(){ if (NOTIF.panel) notifPanelClose(); else notifPanelOpen(); }
function notifPanelOpen(){
  if (NOTIF.panel) return;
  const p = el('div', 'notif-panel'); p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', T('Notifications'));
  p.dataset.part = 'notif-panel'; p.id = 'notif-panel';
  const head = el('div', 'notif-head'); head.append(el('h3', null, T('Notifications')));
  const ra = setLink(T('Mark all read')); ra.dataset.part = 'notif-read-all'; ra.onclick = () => notifSend('read', {all: true});
  head.append(ra);
  const body = el('div', 'notif-body');
  const foot = el('div', 'notif-foot'); foot.append(el('span', null, T('Haskap keeps the last 50.')));
  const links = el('span', 'notif-links');
  const cl = setLink(T('Clear earlier')); cl.dataset.part = 'notif-clear'; cl.onclick = () => notifSend('clear', {});
  const st = setLink(T('Settings')); st.dataset.part = 'notif-settings';
  st.onclick = () => { notifPanelClose(false); if (typeof goSection === 'function') goSection('notifications'); };
  links.append(cl, st); foot.append(links);
  p.append(head, body, foot);
  p.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); notifPanelClose(); } });
  document.body.append(p); NOTIF.panel = p;
  $('#notif-bell').setAttribute('aria-expanded', 'true');
  notifDrawPanel();
  setTimeout(() => { const f = p.querySelector('.notif-row') || ra; if (f && NOTIF.panel === p) f.focus(); }, 0);
}
// Closes the list; focus goes back to the bell unless refocus is false.
function notifPanelClose(refocus){
  if (!NOTIF.panel) return;
  NOTIF.panel.remove(); NOTIF.panel = null;
  const b = $('#notif-bell'); if (b) { b.setAttribute('aria-expanded', 'false'); if (refocus !== false) b.focus(); }
}
document.addEventListener('mousedown', e => {
  if (NOTIF.panel && !NOTIF.panel.contains(e.target) && !e.target.closest('#notif-bell')) notifPanelClose(false);
}, true);
addEventListener('resize', () => { notifPlacePanel(); notifStack(); notifPlaceSaved(); });

// Opens item it's page (its conversation, its run, its entry) and says it was acted on (acted:
// its button or its row; a card's own click too): read, and a failure seen is done.
function notifOpen(it, acted){
  notifSend(acted ? 'act' : 'read', acted ? {id: it.id} : {ids: [it.id]});
  const c = NOTIF.cards.get(it.id); if (c) { c.remove(); NOTIF.cards.delete(it.id); notifStack(); }
  if (typeof catalogPop !== 'undefined' && catalogPop && catalogPop.dismiss) catalogPop.dismiss(false);
  if (typeof setNav === 'function' && document.body.classList.contains('nav-open')) setNav(false, {restoreFocus: false});
  const o = it.open || {};
  // (A workflow before a merge, or at a set time, that could not start: the Workflows tab,
  // page/before_merge.js, page/workflow_schedules.js.)
  if (o.kind === 'profiles' && typeof awOpenWorkflow === 'function') awOpenWorkflow(null, o.schedule);
  else if (o.kind && o.id && typeof open === 'function') open(o.kind, o.id);
}
// Opens item id from a system notification (the desktop app's click, a browser notification's).
function notifOpenId(id){
  const it = NOTIF.items.find(i => i.id === id);
  if (it) notifOpen(it, true); else notifPoll().then(() => { const x = NOTIF.items.find(i => i.id === id); if (x) notifOpen(x, true); });
}

// ------------------------------------------------------------------ cards

// A card for item it in the corner stack: Needs you stays until acted on or closed (×: read, kept
// in the list); Done goes after NOTIF_DONE_MS unless held, and clicking it opens the item.
function notifCard(it){
  const box = $('#toasts'); if (!box || NOTIF.cards.has(it.id)) return;
  const needs = it.kind === 'needs' && !it.done;
  const t = el('div', 'toast notif-card' + (needs ? ' notif-needs' : ''));
  t.setAttribute('role', needs ? 'alert' : 'status'); t.dataset.part = it.part || 'notif-card';
  t.dataset.id = it.id; t.dataset.kind = needs ? 'needs' : 'done'; t.dataset.event = it.event;
  const tb = el('div', 'tb');
  const said = it.words || it.where || '';
  const words = el('div', 'ts2', said); words.title = said;
  tb.append(el('div', 'tt', it.title), words);
  const x = el('button', 'icon ghost x', '×'); x.type = 'button'; x.setAttribute('aria-label', T('Dismiss (it stays in the list)'));
  x.dataset.part = 'notif-card-close';
  x.onclick = e => { e.stopPropagation(); t.remove(); NOTIF.cards.delete(it.id); notifStack(); notifSend('read', {ids: [it.id]}); };
  t.onclick = e => { if (e.target.closest('button')) return; notifOpen(it, true); };
  if (needs) {
    const acts = el('div', 'notif-acts'); const a = el('button', 'primary small', it.action || T('Open')); a.type = 'button';
    a.dataset.part = 'notif-card-action';
    a.onclick = e => { e.stopPropagation(); notifOpen(it, true); };
    acts.append(a, el('span', 'notif-stays', T('Stays until you act'))); tb.append(acts);
    t.append(notifMark(it), tb, x);
  } else {
    t.append(el('span', 'dot ' + (it.bad ? 'err' : 'ok')), tb, x);
    toastLife(t, NOTIF_DONE_MS);
  }
  NOTIF.cards.set(it.id, t); box.append(t);
  if (typeof announce === 'function') announce(it.title + (said ? '. ' + said : ''));
  notifStack();
}
// At most three cards (one at phone width, where they would cover the conversation): what needs you
// first, then the newest; past that, one "N more in Notifications" that opens the list.
function notifStack(){
  const box = $('#toasts'); if (!box) return;
  for (const [id, t] of NOTIF.cards) if (!t.isConnected) NOTIF.cards.delete(id);
  const shown = [...box.querySelectorAll(':scope > .toast')], max = innerWidth <= 860 ? 1 : 3;
  const keep = new Set([...shown.filter(t => t.dataset.kind === 'needs').reverse(),
    ...shown.filter(t => t.dataset.kind !== 'needs').reverse()].slice(0, max));
  shown.forEach(t => { t.hidden = !keep.has(t); });
  let more = box.querySelector(':scope > .notif-more');
  const extra = shown.length - keep.size;
  if (extra > 0) {
    if (!more) { more = el('button', 'notif-more'); more.type = 'button'; more.dataset.part = 'notif-more';
      more.onclick = e => { e.stopPropagation(); notifPanelOpen(); }; }
    more.textContent = T('{n} more in Notifications', {n: extra});
    if (box.firstChild !== more) box.prepend(more);
  } else if (more) more.remove();
}
{ const box = document.getElementById('toasts');
  if (box) new MutationObserver(() => notifStack()).observe(box, {childList: true}); }

// ------------------------------------------------------------------ Saved

let notifSavedLine = null, notifSavedTimer = 0;
// A short line of its own, centred above the message box (at the top on a phone), saying that
// something was saved: text, with opts.undo ({id, onClick, label}) a button, opts.part its
// data-part. It replaces the line before it and goes after a few seconds (a pointer or focus on it
// holds it); never a card, never in the list. Announced too. Returns the line.
function notifySaved(text, opts){
  const o = opts || {};
  if (notifSavedLine) notifSavedLine.remove();
  clearTimeout(notifSavedTimer);
  const s = el('div', 'saved-line'); s.setAttribute('role', 'status'); s.dataset.part = o.part || 'saved-line'; s.id = 'saved-line';
  s.append(el('span', 'saved-words', text));
  const gone = () => { clearTimeout(notifSavedTimer); s.remove(); if (notifSavedLine === s) notifSavedLine = null; };
  if (o.undo) {
    const u = el('button', 'undo', o.undo.label || T('Undo')); u.type = 'button'; if (o.undo.id) u.id = o.undo.id;
    u.onclick = e => { e.stopPropagation(); u.disabled = true; gone(); o.undo.onClick(); };
    s.append(u);
  }
  const x = el('button', 'saved-x', '×'); x.type = 'button'; x.setAttribute('aria-label', T('Dismiss')); x.onclick = gone;
  s.append(x);
  const ms = o.ms || (o.undo ? 10000 : 4000);
  let left = ms, since = Date.now();
  const run = () => { since = Date.now(); notifSavedTimer = setTimeout(gone, Math.max(0, left)); };
  const hold = () => { clearTimeout(notifSavedTimer); left -= Date.now() - since; };
  s.addEventListener('pointerenter', hold); s.addEventListener('pointerleave', run);
  s.addEventListener('focusin', hold); s.addEventListener('focusout', () => setTimeout(() => { if (!s.contains(document.activeElement)) run(); }, 0));
  document.body.append(s); notifSavedLine = s; notifPlaceSaved(); run();
  if (typeof announce === 'function') announce(o.announce || text);
  return s;
}
// Places the Saved line: centred over the page, just above the message box or action bar (or the
// page's foot on a page without one); at the top on a phone.
function notifPlaceSaved(){
  const s = notifSavedLine; if (!s || !s.isConnected) return;
  const main = document.querySelector('main.main'); if (!main) return;
  const m = main.getBoundingClientRect();
  if (innerWidth <= 860) { s.style.left = '50%'; s.style.top = '64px'; s.style.bottom = 'auto'; return; }
  const under = [$('#composer'), $('#actionbar')].find(x => x && !x.hidden && x.offsetHeight);
  const top = under ? under.getBoundingClientRect().top : m.bottom;
  s.style.left = (m.left + m.width / 2) + 'px'; s.style.top = 'auto';
  s.style.bottom = Math.max(12, innerHeight - top + 12) + 'px';
}

// ------------------------------------------------------------------ away: system notifications and sound

let notifChannel = null;
try { notifChannel = new BroadcastChannel('haskap-notifications'); } catch (_) { notifChannel = null; }
// Events another tab has claimed (it alerts for them; this one does not).
const notifClaimed = new Set();
if (notifChannel) notifChannel.onmessage = e => { const d = e.data || {}; (d.claim || []).forEach(id => notifClaimed.add(id)); };
// Whether it is quiet hours now (settings s).
function notifQuiet(s){
  const q = (s || {}).quiet || {}; if (!q.on) return false;
  const mins = t => { const [h, m] = String(t || '').split(':').map(Number); return h * 60 + m; };
  const d = new Date(), now = d.getHours() * 60 + d.getMinutes(), from = mins(q.from), to = mins(q.to);
  if (isNaN(from) || isNaN(to) || from === to) return false;
  return from < to ? now >= from && now < to : now >= from || now < to;
}
const notifInCall = () => !!(window.HaskapCall && typeof window.HaskapCall.current === 'function' && window.HaskapCall.current());
// Alerts for the new items `items` while away, as Settings says: one notification each, or one
// for several from one conversation; a sound for what needs you. One tab alerts per event.
async function notifAlert(items){
  const s = NOTIF.settings || {};
  if (!notifAway() || notifQuiet(s)) return;
  const desk = notifDesk();
  const system = !!s.system && (!!desk || ('Notification' in window && Notification.permission === 'granted'));
  const ring = !!s.sound && !notifInCall();
  let pick = items.filter(i => (system && (s.kinds || {})[i.event]) || (ring && i.kind === 'needs'));
  if (!pick.length) return;
  // One tab alerts: a short wait, then whatever another tab claimed is left to it.
  await new Promise(r => setTimeout(r, Math.random() * 250));
  pick = pick.filter(i => !notifClaimed.has(i.id));
  if (!pick.length) return;
  if (notifChannel) notifChannel.postMessage({claim: pick.map(i => i.id)});
  if (ring && pick.some(i => i.kind === 'needs')) notifSound();
  pick = system ? pick.filter(i => (s.kinds || {})[i.event]) : [];
  // Bursts: several from one conversation (or one place) within a minute are one notification.
  const groups = new Map();
  for (const it of pick) { const k = it.conversation || it.run || it.id; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(it); }
  for (const [k, list] of groups) {
    const was = NOTIF.alerted.get(k), now = Date.now();
    const n = (was && now - was.at < 60000 ? was.n : 0) + list.length;
    NOTIF.alerted.set(k, {n, at: now});
    const last = list[list.length - 1];
    const name = last.name || (last.where || '').replace(/^Conversation · /, '') || 'Haskap';
    const title = n > 1 ? T('{n} updates in {name}', {n, name}) : last.title;
    const body = n > 1 ? list.map(i => i.title).join(' · ') : [last.words, last.where].filter(Boolean).join(' · ');
    const needs = list.some(i => i.kind === 'needs');
    const tag = n > 1 ? 'burst-' + k : last.id;
    if (desk) { Promise.resolve().then(() => desk.notify({id: last.id, title, body, needs})).catch(() => {}); continue; }
    try {
      const old = NOTIF.shownOs.get(k); if (old) old.close();
      const note = new Notification(title, {body, tag, renotify: n > 1, requireInteraction: needs});
      note.onclick = () => { try { window.focus(); } catch (_) {} note.close(); notifOpenId(last.id); };
      NOTIF.shownOs.set(k, note);
    } catch (_) { /* the browser refused: nothing more to do */ }
  }
}
let notifAudio = null;
// The decoded sounds, by key (each file fetched once, from this server's own assets).
const notifBuffers = {};
// The sounds a notification may play: Haskap's own, in the sounds folder of harness/ui/assets (<key>.mp3),
// fetched from this server and played through WebAudio. The keys are the server's TONES
// (harness.runtime.notifications): [key, name, what it sounds like, its file]. Each file is
// written out whole so the server versions it as it does every asset (?v=, page_bytes).
const NOTIF_TONES = [
  ['soft-ping', T('Soft ping'), T('One soft, short ping'), '/assets/sounds/soft-ping.mp3'],
  ['double-chime', T('Double chime'), T('Two bright chimes'), '/assets/sounds/double-chime.mp3'],
  ['rising-sparkle', T('Rising sparkle'), T('A quick sparkle going up'), '/assets/sounds/rising-sparkle.mp3'],
  ['wooden-tick', T('Wooden tick'), T('A dry wooden tick'), '/assets/sounds/wooden-tick.mp3'],
  ['friendly-bloop', T('Friendly bloop'), T('A round, friendly bloop'), '/assets/sounds/friendly-bloop.mp3'],
  ['glass-triad', T('Glass triad'), T('Three glassy notes'), '/assets/sounds/glass-triad.mp3']];
// Returns: the tone called key, or Soft ping.
function notifTone(key){ return NOTIF_TONES.find(t => t[0] === key) || NOTIF_TONES[0]; }
// Plays tone key (the chosen one when none is given). A browser plays it only after the page
// was used: otherwise it is silent.
function notifSound(key){
  try {
    const AC = window.AudioContext || window.webkitAudioContext; if (!AC) return;
    notifAudio = notifAudio || new AC();
    const ctx = notifAudio, tone = notifTone(key || (NOTIF.settings || {}).tone), name = tone[0];
    const buffer = notifBuffers[name] || (notifBuffers[name] = fetch(tone[3])
      .then(r => { if (!r.ok) throw new Error(String(r.status)); return r.arrayBuffer(); })
      .then(b => new Promise((ok, bad) => ctx.decodeAudioData(b, ok, bad)))
      .catch(e => { delete notifBuffers[name]; throw e; }));
    const play = () => buffer.then(b => { const src = ctx.createBufferSource(); src.buffer = b; src.connect(ctx.destination); src.start(); }).catch(() => {});
    if (ctx.state === 'suspended') ctx.resume().then(play, () => {}); else play();
  } catch (_) { /* no sound here */ }
}
// The desktop app's tray choice follows Settings (desktop/electron: only when the app asks).
function notifTray(){
  const desk = notifDesk();
  const want = !!(NOTIF.settings || {}).tray;
  if (NOTIF.traySent === want) return;
  NOTIF.traySent = want;
  if (desk && typeof desk.setTray === 'function') Promise.resolve().then(() => desk.setTray(!!(NOTIF.settings || {}).tray)).catch(() => {});
}
// Away and back: the title says the count, and coming back reads the list now.
function notifAwayChanged(){
  if (typeof syncDocTitle === 'function') syncDocTitle();
  if (!notifAway() && NOTIF.loaded) notifSchedule(0);
}
document.addEventListener('visibilitychange', notifAwayChanged);
addEventListener('focus', notifAwayChanged); addEventListener('blur', notifAwayChanged);

// ------------------------------------------------------------------ Settings > Notifications

// Settings > Notifications: the browser's (or the system's, in the desktop app) notifications and
// what sends one, the sound, quiet hours, the list, in the desktop app the tray, and the start at login.
async function drawNotificationSettings(page){
  const d = await api('/api/notifications');
  if (d && Array.isArray(d.items)) notifTake(d, true);
  const s = JSON.parse(JSON.stringify(d.settings || {}));
  const desk = notifDesk();
  const sysName = desk ? T('System notifications') : T('Browser notifications');
  const said = setStatus('notif-status');
  const save = async (changes, words) => {
    said.textContent = T('Saving…');
    const r = await post('/api/notifications/settings', changes).catch(e => reachError(e));
    if (!r || !r.ok) { said.textContent = (r && r.error) || T('Not saved.'); return false; }
    Object.assign(s, r.settings); NOTIF.settings = r.settings; notifTray();
    said.textContent = words; return true;
  };
  const card = setCard(desk ? T('When Haskap’s window isn’t showing') : T('When Haskap’s tab isn’t showing'), null, 'notif-away-card');
  // A saved value that could not be used: said as a note (Retry cannot mend what was saved; the
  // next change saves good values over it).
  if ((s.problems || []).length) card.append(el('p', 'notice', sentence(s.problems.join('. ') + '.')));
  // 1. The browser's (the system's) notifications.
  const sw = setSwitch(!!s.system, sysName, async on => {
    if (on && !desk) {
      if (!('Notification' in window)) { said.textContent = T('This browser cannot show notifications.'); return false; }
      let perm = Notification.permission;
      if (perm !== 'granted') { try { perm = await Notification.requestPermission(); } catch (_) { perm = 'denied'; } }
      if (perm !== 'granted') { said.textContent = T('The browser blocked notifications, so they stay off. They can be allowed in the browser’s site settings.'); return false; }
    }
    const ok = await save({system: on}, desk ? (on ? T('System notifications are on.') : T('System notifications are off.'))
      : on ? T('Browser notifications are on.') : T('Browser notifications are off.'));
    if (ok) {
      kinds.forEach(cb => { cb.disabled = !on; });
      table.classList.toggle('notif-kinds-off', !on); hint.hidden = on;
    }
    return ok;
  }, 'notif-system');
  card.append(setRow(sysName, desk
    ? T('Your computer’s notification centre shows one when something chosen below happens and Haskap’s window isn’t showing. Do Not Disturb is respected. Nothing goes through an outside service.')
    : T('The browser shows a notification when something chosen below happens and Haskap’s tab isn’t showing. It comes from this browser, through no outside service. The first time, the browser asks to allow it.'), sw));
  // 2. What sends one.
  const row = el('div', 'set-row'); row.dataset.part = 'notif-kinds-row'; const g = el('div', 'set-grow');
  g.append(el('p', 'set-t', T('What sends one')));
  const table = el('table', 'notif-kinds' + (s.system ? '' : ' notif-kinds-off')); table.dataset.part = 'notif-kinds';
  const hd = el('tr'); hd.append(el('th', null, T('Event')), el('th', null, T('In Haskap')), el('th', null, desk ? T('System') : T('Browser')));
  const thead = el('thead'); thead.append(hd);
  const tbody = el('tbody'); const kinds = [];
  for (const [key, name, sub, needs] of [
    ['approval', T('Approval needed'), T('Before a push to GitHub, a run’s decision or a spending limit'), true],
    ['question', T('A question for you'), T('From a conversation, a run or a scheduled job'), true],
    ['failed', T('Something failed'), T('A pull request’s check, a run, a service or a scheduled job'), true],
    ['done', T('Finished'), T('A turn, a run, a merge or a sign-in'), false]]) {
    const tr = el('tr'); tr.dataset.kind = key;
    const a = el('td'); a.append(name, el('small', null, sub));
    const inH = el('td'); inH.append(el('span', 'notif-always', needs ? T('Stays until done') : T('20 seconds')));
    const td = el('td'); const cb = el('input'); cb.type = 'checkbox'; cb.checked = !!(s.kinds || {})[key]; cb.disabled = !s.system;
    cb.id = 'notif-kind-' + key; cb.setAttribute('aria-label', desk ? T('{name}: system notification', {name}) : T('{name}: browser notification', {name}));
    cb.onchange = async () => { cb.disabled = true;
      const ok = await save({kinds: {[key]: cb.checked}}, cb.checked ? T('{name}: sends a notification.', {name}) : T('{name}: no notification.', {name}));
      if (!ok) cb.checked = !cb.checked; cb.disabled = !s.system; };
    td.append(cb); tr.append(a, inH, td); tbody.append(tr); kinds.push(cb);
  }
  table.append(thead, tbody); g.append(table);
  const hint = el('p', 'set-d', desk ? T('Turn on system notifications to choose these.') : T('Turn on browser notifications to choose these.')); hint.hidden = !!s.system; g.append(hint);
  row.append(g); card.append(row);
  // 3. Sound, and which one: each can be listened to (Play), whether the sound is on or off.
  const tones = el('div', 'notif-tones'); tones.dataset.part = 'notif-tones'; tones.setAttribute('role', 'radiogroup'); tones.setAttribute('aria-label', T('Notification sound'));
  for (const [key, name, sub] of NOTIF_TONES) {
    const row = el('div', 'notif-tone'); row.dataset.tone = key;
    const lab = el('label'); const r = el('input'); r.type = 'radio'; r.name = 'notif-tone'; r.value = key; r.id = 'notif-tone-' + key;
    r.checked = (s.tone || 'soft-ping') === key;
    r.onchange = async () => { if (!r.checked) return; notifSound(key);
      const ok = await save({tone: key}, '');
      if (!ok) { const was = tones.querySelector('#notif-tone-' + (s.tone || 'soft-ping')); if (was) was.checked = true; } };
    const words = el('span', 'notif-tone-words'); words.append(el('b', null, name), el('small', null, sub));
    lab.append(r, words);
    const play = el('button', 'small', T('Play')); play.type = 'button'; play.dataset.play = key; play.setAttribute('aria-label', T('Play {name}', {name}));
    play.onclick = () => { notifSound(key); said.textContent = T('Playing {name}.', {name}); };
    row.append(lab, play); tones.append(row);
  }
  const snd = setSwitch(!!s.sound, T('Sound'), on => save({sound: on}, on ? T('A sound plays for what needs you.') : T('No sound.')), 'notif-sound');
  const srow = setRow(T('Sound'), T('A short sound when something needs you while Haskap isn’t showing. Never in quiet hours or during a voice call.')
    + (desk ? '' : ' ' + T('The browser plays it only after the page was used.')) + ' ' + T('Choose which one below; Play lets you hear each first.'), snd);
  srow.append(tones); card.append(srow);
  // 4. Quiet hours.
  const times = el('div', 'notif-times'); times.dataset.part = 'notif-quiet-times';
  const from = el('input'); from.type = 'time'; from.value = (s.quiet || {}).from || '22:00'; from.id = 'notif-quiet-from'; from.setAttribute('aria-label', T('Quiet hours from'));
  const to = el('input'); to.type = 'time'; to.value = (s.quiet || {}).to || '08:00'; to.id = 'notif-quiet-to'; to.setAttribute('aria-label', T('Quiet hours to'));
  const saveTimes = () => save({quiet: {from: from.value, to: to.value}}, T('Quiet hours: {from} to {to}.', {from: from.value, to: to.value}));
  from.onchange = saveTimes; to.onchange = saveTimes;
  // The two times where the sentence puts them ("From [22:00] to [08:00]").
  for (const w of T('From {from} to {to}').split(/(\{from\}|\{to\})/)) {
    if (w === '{from}') times.append(from); else if (w === '{to}') times.append(to); else if (w.trim()) times.append(w.trim());
  }
  times.hidden = !(s.quiet || {}).on;
  const qsw = setSwitch(!!(s.quiet || {}).on, T('Quiet hours'), async on => {
    const ok = await save({quiet: {on}}, on ? T('Quiet hours are on, {from} to {to}.', {from: from.value, to: to.value}) : T('Quiet hours are off.'));
    if (ok) times.hidden = !on; return ok;
  }, 'notif-quiet');
  const qrow = setRow(T('Quiet hours'), desk ? T('No system notifications or sound between these times. Everything is still in the list.')
    : T('No browser notifications or sound between these times. Everything is still in the list.'), qsw);
  qrow.append(times); card.append(qrow);
  page.append(card);
  // 5. The list.
  const list = setCard(T('The list'), null, 'notif-list-card');
  const clr = el('button', 'danger', T('Clear the list')); clr.type = 'button'; clr.id = 'notif-clear-list';
  clr.onclick = () => {
    const p = setPop(T('Clear the list?'), {part: 'notif-clear-pop'});
    p.body.append(el('p', null, T('Haskap removes what finished from the list. What still needs you stays until it’s done.')));
    const no = el('button', null, T('Keep it')), yes = el('button', 'danger', T('Clear')); no.type = yes.type = 'button';
    no.id = 'notif-clear-keep'; yes.id = 'notif-clear-yes';
    no.onclick = p.close;
    yes.onclick = async () => { yes.disabled = true; const r = await notifSend('clear', {}); p.close();
      said.textContent = r && r.ok ? T('The list is cleared. What needs you stays.') : ((r && r.error) || T('Not cleared.')); };
    p.foot.append(no, yes); setTimeout(() => no.focus(), 0);
  };
  list.append(setRow(T('Keep the last 50'), T('Haskap keeps the last 50 notifications, newest first, on the computer it runs on: every tab and device shows the same list. Older ones go as new ones come.'), clr));
  page.append(list);
  // 6. The desktop app: the tray.
  if (desk && typeof desk.setTray === 'function') {
    const app = setCard(T('The app'), null, 'notif-app-card');
    // A Mac has a menu bar, not a tray, and no GNOME to warn about.
    const mac = /Mac/.test(navigator.platform || navigator.userAgent || '');
    // Each label whole, as Help names it (Help's check finds a control by its words).
    const label = mac ? T('Keep running in the menu bar when the window is closed')
      : T('Keep running in the tray when the window is closed');
    // (On Linux the backend is a program of its own, which the app leaves running.)
    const quits = /Linux/.test(navigator.userAgent) ? T('Closing the window closes the app. Haskap goes on in the background.')
      : T('Closing the window quits Haskap.');
    const traySays = setSays({true: mac ? T('Closing the window hides Haskap to an icon in the menu bar, with Open and Quit, so notifications keep coming.')
      : T('Closing the window hides Haskap to an icon in the tray, with Open and Quit, so notifications keep coming.'),
      false: quits}, !!s.tray,
      mac ? '' : T('Plain GNOME shows no tray icons without the AppIndicator extension; without it, open Haskap again from the app launcher.'));
    const kept = mac ? T('Closing the window keeps Haskap running in the menu bar.') : T('Closing the window keeps Haskap running in the tray.');
    const tsw = setSwitch(!!s.tray, label,
      async on => { const ok = await save({tray: on}, on ? kept : quits); if (ok) traySays.say(on); return ok; }, 'notif-tray');
    app.append(setRow(label, traySays, tsw));
    if ((notifLogin() || {}).can) app.append(notifLoginRow(said));
    page.append(app);
  } else {
    // Haskap in a browser: run from its source on Linux it sets this itself; else the desktop app does.
    const start = setCard(T('Starting Haskap'), null, 'notif-start-card');
    start.append((notifLogin() || {}).can ? notifLoginRow(said)
      : setRow(T('Start Haskap when I log in'), T('This setting is for the Haskap desktop app: turn it on there, in Settings, Notifications.')));
    page.append(start);
  }
  page.append(said);
}

// Returns: the row of Start Haskap when I log in; what became of a press is said in said. The switch is what the
// computer has, also when that changes outside Haskap.
function notifLoginRow(said){
  const label = T('Start Haskap when I log in'), on = !!(notifLogin() || {}).on;
  const says = setSays({true: T('Haskap starts by itself when you log in to the computer, without opening a window, so workflows with set times go on after a restart.'),
    false: T('After a restart, workflows with set times go on once you start Haskap.')}, on);
  const sw = setSwitch(on, label, async want => {
    said.textContent = T('Saving…');
    const got = await notifSetLogin(want).catch(() => null), ok = !!got && got.on === want;
    said.textContent = !ok ? sentence((got && got.error) || T('Not saved.')) : want ? T('Haskap starts when you log in.') : T('Haskap does not start when you log in.');
    if (ok) says.say(want); return ok;
  }, 'notif-login');
  NOTIF.loginShown = s => { if (!sw.isConnected || sw.disabled) return; sw.setAttribute('aria-checked', String(s.on)); says.say(s.on); };
  return setRow(label, says, sw);
}

// ------------------------------------------------------------------ start

{ const b = document.getElementById('notif-bell');
  if (b) { b.onclick = e => { e.preventDefault(); e.stopPropagation(); notifPanelToggle(); }; } }
// The desktop app's notification click: it shows the window and calls this with the item's id.
window.HaskapNotifications = Object.freeze({open: id => notifOpenId(String(id || ''))});
// The desktop app says whether it starts at login (desktop/electron/login_start.cjs pageScript).
window.HaskapLogin = Object.freeze({set: s => { NOTIF.deskLogin = {can: !!(s && s.can), on: !!(s && s.on)};
  if (NOTIF.loginSaid) NOTIF.loginSaid(NOTIF.deskLogin); if (NOTIF.loginShown) NOTIF.loginShown(NOTIF.deskLogin); }});
// The first read waits for the page's sign-in (the app's start): a locked page asks nothing.
function notifStart(){ if (NOTIF.started) return; NOTIF.started = true; notifPoll().finally(() => notifSchedule()); }
