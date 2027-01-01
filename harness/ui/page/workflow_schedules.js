// harness/ui/page/workflow_schedules.js
// Purpose: The saved workflows that run by themselves at set times (harness.ui.workflow_schedules). On
//   the Workflows tab: a workflow's ⋯ "Run at set times…"; the line on its card with each schedule's
//   times and its next one; the pop-up that lists its schedules, each with its next time, its last runs,
//   what keeps it from running, what to confirm for it (once, for all its runs: wfsAsks), Run now, Pause,
//   Change and Delete (with Undo); and the pop-up that sets
//   one: how often, the workflow's inputs, the project, the model, the spending limit, whether a missed
//   time runs once Haskap is back, and that Haskap has to be running for it. A schedule whose workflow
//   was deleted is listed above the cards. wfsRuleWords also says the times on the chat's card
//   (page/new_planner.js npSchedule).
// Used by: page/myagents.js (wfsOpen, wfsCardLine, wfsInto), page/notifications.js (awOpenWorkflow with a
//   schedule), page/new_planner.js; reads and POSTs /api/workflow-schedules.

const WORKFLOW_TIMES_CSS = `
.aw-card [data-part=workflow-schedules]{display:grid;gap:4px;justify-items:start}
.aw-card [data-part=workflow-schedules] button{font-size:12.5px;text-align:start;white-space:normal;overflow-wrap:anywhere}
.aw-card [data-part=workflow-schedules] .problem{margin:0;font-size:12.5px}
.wfs-asks{display:grid;gap:6px;min-width:0}
.wfs-asks > *{margin:0;overflow-wrap:anywhere}
.wfs-gone{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);padding:12px 16px}
.wfs-gone p{margin:0;flex:1 1 260px;font-size:13.5px;overflow-wrap:anywhere}
.wfs-row{display:grid;gap:6px;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));padding:12px 14px;min-width:0}
.wfs-row > *{margin:0;min-width:0}
.wfs-row h4{margin:0 !important;font-size:15px !important;overflow-wrap:anywhere}
.wfs-row .dim{font-size:13px;overflow-wrap:anywhere}
.wfs-row .problem:empty{display:none}
.wfs-past{display:grid;gap:4px;padding:0;list-style:none;font-size:13px}
.wfs-past li{display:flex;flex-wrap:wrap;gap:0 8px;align-items:baseline;overflow-wrap:anywhere}
.wfs-past button{font-size:13px}
.wfs-acts{display:flex;flex-wrap:wrap;gap:8px}
.wfs-days{display:flex;flex-wrap:wrap;gap:6px}
.wfs-days button{min-width:46px}
.wfs-days button[aria-pressed=true]{background:var(--accent-soft);border-color:var(--accent);font-weight:600}
.wfs-when{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:end}
.wfs-when > div{display:grid;gap:4px;min-width:0}
.wfs-when input{width:auto;max-width:100%}
.wfs-when :is(input[type=time],input[type=date]){font:inherit;font-size:15px;color:inherit;background:var(--raised);border:1px solid var(--line);border-radius:min(12px,var(--r-cap));padding:7px 12px;min-height:40px}
[data-theme=dark] .wfs-when input{color-scheme:dark}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]) .wfs-when input{color-scheme:dark}}
.wfs-when input[type=number]{width:90px}
`;
(() => { const s = document.createElement('style'); s.id = 'workflow-schedules-css'; s.textContent = WORKFLOW_TIMES_CSS; document.head.append(s); })();

// ------------------------------------------------------------------ in words

// Returns: weekday d's name (0 is Monday) in the person's language, style 'long' or 'short'.
function wfsDay(d, style){
  return new Intl.DateTimeFormat(viewerLocale(), {weekday: style || 'long', timeZone: 'UTC'}).format(new Date(Date.UTC(2024, 0, 1 + d)));
}

// Returns: time ts (seconds) as "Fri 25 Dec 08:00" in the person's language, on the clocks of zone (the
//   computer Haskap runs on), else of this browser.
function wfsWhen(ts, zone){
  const opts = {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'};
  const d = new Date(ts * 1000);
  if (d.getFullYear() !== new Date().getFullYear()) opts.year = 'numeric';
  const say = o => new Intl.DateTimeFormat(viewerLocale(), o).format(d);
  try { return say(zone ? {...opts, timeZone: zone} : opts); } catch (e) { return say(opts); }
}

// Returns: when rule (harness.record.schedule_times) runs, in words: "Every weekday at 08:00".
function wfsRuleWords(rule){
  const time = rule.at, days = rule.days || [];
  if (rule.every === 'day' || (rule.every === 'week' && days.length === 7)) return T('Every day at {time}', {time});
  if (rule.every === 'week') return days.join() === '0,1,2,3,4' ? T('Every weekday at {time}', {time})
    : T('{days} at {time}{#the days of the week and the time a workflow runs}', {days: rcAnd(days.map(d => wfsDay(d))), time});
  if (rule.every === 'month') return T('Day {n} of every month at {time}', {n: rule.day, time});
  if (rule.every === 'hours') return rule.n === 1 ? T('Every hour, from {time}', {time}) : T('Every {n} hours, from {time}', {n: rule.n, time});
  if (rule.every === 'minutes') return rule.n === 1 ? T('Every minute') : T('Every {n} minutes, from {time}', {n: rule.n, time});
  if (rule.every === 'once') {
    const day = new Intl.DateTimeFormat(viewerLocale(), {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'}).format(new Date(rule.date + 'T00:00:00Z'));
    return T('Once, on {date} at {time}', {date: day, time}); }
  return T('At the times of cron line {line}', {line: rule.cron});
}

// Returns: schedule s's next time in words.
function wfsNext(s, zone){
  if (s.gone) return T('It does not run: its workflow was deleted.');
  if (s.paused) return T('Paused');
  return s.next ? T('Next: {when}', {when: wfsWhen(s.next, zone)}) : T('It has no more times.');
}

// Returns: what became of past time h of a schedule, in words, without its time.
function wfsPast(h){
  const n = h.times || 1;
  if (h.what === 'missed') return n > 1 ? T('Missed {n} times: Haskap was not running', {n}) : T('Missed: Haskap was not running');
  if (h.what === 'skipped') return n > 1 ? T('Skipped {n} times: the last run was still going', {n}) : T('Skipped: the last run was still going');
  if (h.what === 'blocked') return h.why ? T('Could not run: {why}', {why: h.why}) : T('Waited for your confirmation');
  const word = {running: h.waiting ? T('Waits for you') : T('Running'), done: T('Finished'), failed: T('Did not finish'),
    stopped: T('Stopped'), rejected: T('Turned down by you')}[h.state] || h.state;
  return h.late ? T('{state}, after a missed time', {state: word}) : word;
}

// Returns: what stops schedule s, as a line to act on ('' when nothing does).
function wfsTrouble(s){
  const t = s.trouble; if (!t) return '';
  if (t.kind === 'confirm') return t.again ? T('Confirm it again before it runs: the schedule, its workflow or the text you confirmed has changed.')
    : T('It needs your confirmation before it runs.');
  if (t.kind === 'blocked') return T('It could not run at its last time: {why}', {why: sentence(t.why)});
  return t.why ? T('Its last run did not finish: {why}', {why: sentence(t.why)}) : T('Its last run did not finish.');
}

// Returns: what the person confirms for all runs of a schedule, xs ([{entry, name, text}]), in each entry's
//   own words, with what their press does; null when there is nothing to confirm.
function wfsAsks(xs){
  if (!(xs || []).length) return null;
  const box = el('div', 'wfs-asks'); box.dataset.part = 'schedule-confirms';
  box.append(...xs.map(c => { const q = el('p'); q.append(el('b', null, c.name + ': '), c.text); return q; }),
    el('p', 'dim', T('You confirm this once, for all runs of this schedule. Haskap asks again when the schedule, its workflow or this text changes.')));
  return box;
}

// Returns: xs of wfsAsks as a press sends them: {entry: the words shown}.
const wfsRead = xs => Object.fromEntries((xs || []).map(c => [c.entry, c.text]));

// Returns: whether Haskap keeps running for it, in words: whether the desktop app's window or this page may be
//   closed (on Linux Haskap goes on without the app's window; on a Mac and Windows it ends with the app),
//   and whether it starts again after the computer does.
function wfsRunningWords(){
  const desk = typeof notifDesk === 'function' && notifDesk(), login = typeof notifLogin === 'function' && notifLogin();
  const tray = !!((typeof NOTIF !== 'undefined' && NOTIF.settings) || {}).tray;
  return [T('Haskap has to be running at these times.'),
    desk && tray ? T('It keeps running with its window closed, until you quit it.')
      : desk && /Linux/.test(navigator.userAgent) ? T('It keeps running after you close its window, until you stop it.')
      : desk ? T('Closing its window quits it, unless you turn on **Keep running in the tray when the window is closed** in Settings, Notifications.')
      : T('It keeps running after you close this page, until you stop it.'),
    login && login.on ? T('After the computer restarts, it starts by itself when you log in.')
      : login && login.can ? T('After the computer restarts, start Haskap again, or turn on **Start Haskap when I log in** in Settings, Notifications.')
      : T('After the computer restarts, start Haskap again.')].join(' ');
}

// Returns: wfsRunningWords as a tag element, its controls' names in bold.
function wfsRunning(tag){
  const box = el(tag, 'dim'); box.append(...wfsRunningWords().split('**').map((x, i) => i % 2 ? el('b', null, x) : x)); return box;
}

// ------------------------------------------------------------------ on the Workflows tab

// Returns: the place on workflow w's card where its schedules are listed (wfsInto fills it in), or null
//   when it has none.
function wfsCardLine(w){
  if (!w.schedules) return null;
  const box = el('div'); box.dataset.part = 'workflow-schedules'; return box;
}

// Lists each workflow's schedules on its card (panel: the Workflows tab; workflows: its cards'), and
// above the cards those whose workflow was deleted; then opens the schedule asked for
// (awState.showSchedule, kept until then: the tab may be drawn again while this reads them).
async function wfsInto(panel, workflows){
  const d = await api('/api/workflow-schedules').catch(() => null);
  // (The tab is filled in before the page shows it: its loading moves out first.)
  if (!d || !Array.isArray(d.schedules) || view.kind !== 'profiles') return;
  for (const old of panel.querySelectorAll('[data-part=workflow-schedule-gone]')) old.remove();
  const first = panel.firstChild;
  for (const s of d.schedules.filter(x => x.gone)) {
    const row = el('div', 'wfs-gone'); row.dataset.part = 'workflow-schedule-gone';
    row.append(el('p', null, T('“{name}” was deleted, so its schedule does not run: {when}. Restore the workflow from Trash, or delete the schedule.', {name: s.name, when: wfsRuleWords(s.rule)})),
      rcButton(T('Delete the schedule'), 'ghost small', () => wfsDelete(s, () => { if (view.kind === 'profiles') render(); }), {part: 'schedule-delete'}));
    panel.insertBefore(row, first);
  }
  for (const w of workflows) {
    const box = panel.querySelector('#workflow-card-' + CSS.escape(w.id) + ' [data-part=workflow-schedules]'); if (!box) continue;
    const mine = d.schedules.filter(s => s.workflow === w.id);
    box.replaceChildren(...mine.flatMap(s => {
      const b = rcLink(wfsRuleWords(s.rule) + ' · ' + wfsNext(s, d.zone), '', () => wfsList(w), 'workflow-schedule-line');
      const bad = wfsTrouble(s); if (!bad) return [b];
      const p = el('p', 'problem', bad); p.dataset.part = 'workflow-schedule-problem'; return [b, p]; }));
  }
  const show = awState.showSchedule; awState.showSchedule = null;
  const want = show && d.schedules.find(s => s.id === show), of = want && workflows.find(w => w.id === want.workflow);
  if (of) wfsList(of);
}

// The ⋯'s Run at set times…: workflow w's schedules, or, with none yet, a first one to set.
function wfsOpen(w){ if (w.schedules) wfsList(w); else wfsForm(w, null); }

// Draws the Workflows tab again when it is what the page shows.
function wfsRedraw(){ if (view.kind === 'profiles') render(); }

// ------------------------------------------------------------------ a workflow's schedules

// Opens the pop-up of workflow w's schedules. It reads them again while one of them runs.
async function wfsList(w){
  const {wrap, body, foot, close} = sheet(T('When “{name}” runs', {name: w.name}));
  wrap.dataset.part = 'schedules-dialog';
  const add = el('button', null, T('Add a schedule')); add.type = 'button'; add.id = 'schedule-add'; add.onclick = () => { close(); wfsForm(w, null); };
  const done = el('button', 'primary', T('Close')); done.type = 'button'; done.id = 'schedules-close'; done.onclick = close;
  foot.append(add, done);
  const list = el('div'); list.style.cssText = 'display:grid;gap:12px'; body.append(list);
  list.append(uiAreaLoader());
  let last = '', timer = 0;
  const load = async () => {
    clearTimeout(timer);
    const d = await api('/api/workflow-schedules').catch(e => reachError(e));
    if (!wrap.isConnected) return;
    if (!d || !Array.isArray(d.schedules)) { list.replaceChildren(el('p', 'problem', sentence((d && d.error) || T('Not read: try again.')))); return; }
    const mine = d.schedules.filter(s => s.workflow === w.id), key = JSON.stringify(mine);
    if (key !== last) {
      last = key;
      const at = document.activeElement, id = at && list.contains(at) ? [at.closest('.wfs-row').dataset.id, at.dataset.part] : null;
      list.replaceChildren(...mine.map(s => wfsRow(w, s, d.zone, close, load)));
      if (!mine.length) list.append(el('p', 'dim', T('It has no schedule now.')));
      const again = id && list.querySelector(`[data-id="${id[0]}"] [data-part="${id[1]}"]`); if (again) again.focus();
    }
    if (mine.some(s => s.going)) timer = setTimeout(load, 4000);
  };
  await load(); if (wrap.isConnected && !list.contains(document.activeElement)) done.focus();
}

// Returns: schedule s of workflow w as a row of its pop-up; close() closes that; again() reads it anew.
function wfsRow(w, s, zone, close, again){
  const box = el('section', 'wfs-row'); box.dataset.part = 'schedule'; box.dataset.id = s.id;
  const line = (t, cls, part) => { const p = el('p', cls || 'dim', t); if (part) p.dataset.part = part; box.append(p); return p; };
  box.append(el('h4', null, wfsRuleWords(s.rule)));
  line(wfsNext(s, zone), null, 'schedule-next');
  line([...Object.entries(s.inputs || {}).map(([k, v]) => k + ': ' + v), s.project_name, (s.protected || []).length ? T('Files it may not change') + ': ' + s.protected.map(x => '\u2066' + x + '\u2069').join(', ') : '', s.model_name, s.spread ? T('Spread models') : '',
    s.model ? T('at most {limit} a run', {limit: money(s.max_usd)}) : ''].filter(Boolean).join(' · '), null, 'schedule-settings');
  const bad = wfsTrouble(s); if (bad) line(bad, 'problem', 'schedule-problem');
  const asks = el('div'); asks.style.cssText = 'display:grid;gap:6px;justify-items:start'; box.append(asks);
  const why = el('p', 'problem'); why.setAttribute('role', 'alert'); why.dataset.part = 'schedule-why';
  const acts = el('div', 'wfs-acts');
  // Sends a press; what the server refuses stays on the row.
  const press = async (what, more) => {
    for (const b of box.querySelectorAll('button')) b.disabled = true;
    const r = await post('/api/workflow-schedules', {id: s.id, press: what, ...more}).catch(e => reachError(e));
    for (const b of box.querySelectorAll('button')) b.disabled = false;
    if (r && (r.confirm || []).length) { confirmIt(r.confirm, what); why.textContent = more && more.confirmed ? sentence(r.error) : ''; return null; }
    if (!r || !r.ok) { why.textContent = sentence((r && r.error) || T('Not saved: try again.')); return null; }
    why.textContent = ''; return r;
  };
  // (A dual-use entry: the person confirms it once for the schedule, in the words it asks with; what is
  // 'run' when they pressed Run now.)
  const confirmIt = (xs, what) => {
    asks.replaceChildren(wfsAsks(xs), what === 'run' ? rcButton(T('Confirm and run it'), 'primary small', () => run(wfsRead(xs)), {part: 'schedule-confirm'})
      : rcButton(T('Confirm it'), 'primary small', () => confirm(wfsRead(xs)), {part: 'schedule-confirm'}));
    if (what) asks.querySelector('button').focus();
  };
  const run = async confirmed => { if (await press('run', confirmed ? {confirmed} : null)) { asks.replaceChildren(); notifySaved(T('“{name}” is running.', {name: s.name}), {part: 'schedule-toast'}); again(); } };
  const confirm = async confirmed => { if (await press('confirm', {confirmed})) { notifySaved(T('Confirmed. It runs by itself at its times.'), {part: 'schedule-toast'}); again(); wfsRedraw(); } };
  if (s.trouble && s.trouble.kind === 'confirm') confirmIt(s.trouble.confirm);
  const go = rcButton(T('Run now'), 'ghost small', () => run(), {part: 'schedule-run'}); go.disabled = !!s.going;
  acts.append(go,
    rcButton(s.paused ? T('Go on') : T('Pause'), 'ghost small', async () => { if (await press(s.paused ? 'resume' : 'pause')) { again(); wfsRedraw(); } }, {part: 'schedule-pause'}),
    rcButton(T('Change'), 'ghost small', () => { close(); wfsForm(w, s); }, {part: 'schedule-change'}),
    rcButton(T('Delete'), 'ghost small', () => wfsDelete(s, () => { again(); wfsRedraw(); }), {part: 'schedule-delete'}));
  box.append(acts, why);
  if (s.history.length) {
    line(T('Last times'), 'dim', 'schedule-past-title');
    const ul = el('ul', 'wfs-past'); ul.dataset.part = 'schedule-past';
    for (const h of s.history) {
      const li = el('li'); li.append(el('span', null, wfsWhen(h.due || h.at, zone)), el('span', 'dim', wfsPast(h) + (h.due ? '' : ' · ' + T('Run now'))));
      if (h.what === 'run' && h.run_id) li.append(rcLink(T('Open the run'), '', () => { close(); open('entryrun', h.run_id); }, 'schedule-open-run'));
      ul.append(li);
    }
    box.append(ul);
  }
  return box;
}

// Deletes schedule s, offers Undo, and calls then().
async function wfsDelete(s, then){
  const r = await post('/api/workflow-schedules', {id: s.id, press: 'delete'}).catch(e => reachError(e));
  if (!r || !r.ok) { notifySaved(sentence((r && r.error) || T('Not deleted. Try again.')), {part: 'schedule-toast'}); return; }
  notifySaved(T('The schedule was deleted.'), {part: 'schedule-toast', undo: {id: 'schedule-undo', onClick: async () => {
    const back = await post('/api/workflow-schedules', {id: s.id, press: 'restore'}).catch(e => reachError(e));
    notifySaved(back && back.ok ? T('Restored.') : T('Not restored.'), {part: 'schedule-toast'}); then(); }}});
  then();
}

// ------------------------------------------------------------------ setting one

// Opens the pop-up that sets schedule s of workflow w, or a new one (s null).
async function wfsForm(w, s){
  const {wrap, body, foot, close} = sheet(s ? T('Change when “{name}” runs', {name: w.name}) : T('Run “{name}” at set times', {name: w.name}));
  wrap.dataset.part = 'schedule-form';
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = close; foot.append(cancel);
  const loading = uiAreaLoader(); body.append(loading);
  const f = await api('/api/workflow-schedules/form?workflow=' + encodeURIComponent(w.id)).catch(e => reachError(e));
  loading.remove();
  if (!wrap.isConnected) return;
  if (!f || f.error) { body.append(el('p', 'problem', sentence((f && f.error) || T('Not read: try again.')))); cancel.focus(); return; }
  const was = s || {}, rule = was.rule || {every: 'day', at: '08:00'};
  // (A control with its name above it, and a hint below it, in box.)
  const field = (label, control, hint, box) => { const l = el('label', 'field-label', label); l.htmlFor = control.id; (box || body).append(l, control);
    if (hint) { const h = el('p', 'dim', hint); h.id = control.id + '-hint'; control.setAttribute('aria-describedby', h.id); (box || body).append(h); } return control; };
  const input = (id, type, value) => { const i = el('input'); i.type = type; i.id = 'schedule-' + id; i.value = value == null ? '' : value; return i; };
  const tick = (id, words, on) => { const lab = el('label', 'check'), cb = input(id, 'checkbox'); cb.checked = on; lab.append(cb, ' ' + words); body.append(lab); return cb; };
  // How often, and what that asks for.
  const every = el('select'); every.id = 'schedule-every';
  for (const [v, words] of [['day', T('Every day')], ['week', T('On days of the week')], ['month', T('Every month')], ['hours', T('Every few hours')], ['minutes', T('Every few minutes')], ['once', T('Once')], ['cron', T('Cron line')]]) {
    const o = el('option', null, words); o.value = v; every.append(o); }
  every.value = rule.every; field(T('How often'), every);
  const days = new Set(rule.days || [0, 1, 2, 3, 4]);
  const week = el('div', 'wfs-days'); week.setAttribute('role', 'group'); week.setAttribute('aria-label', T('Days')); week.id = 'schedule-days';
  for (let d = 0; d < 7; d++) { const b = el('button', 'small', wfsDay(d, 'short')); b.type = 'button'; b.dataset.day = d; b.setAttribute('aria-label', wfsDay(d)); b.setAttribute('aria-pressed', String(days.has(d)));
    b.onclick = () => { if (days.has(d)) days.delete(d); else days.add(d); b.setAttribute('aria-pressed', String(days.has(d))); }; week.append(b); }
  const when = el('div', 'wfs-when'); body.append(week, when);
  const part = (label, control) => { const b = el('div'); field(label, control, '', b); when.append(b); return b; };
  const n = input('n', 'number', rule.n || (rule.every === 'minutes' ? 30 : 6)); n.min = '1'; n.step = '1'; n.dir = 'ltr';
  const dom = input('day', 'number', rule.day || 1); dom.min = '1'; dom.max = '31'; dom.dir = 'ltr';
  const date = input('date', 'date', rule.date || ''), time = input('time', 'time', rule.at || '08:00');
  const cron = input('cron', 'text', rule.cron || '0 8 * * 1-5'); cron.dir = 'ltr'; cron.spellcheck = false;
  const nBox = part(T('Hours between runs'), n), domBox = part(T('Day of the month'), dom), dateBox = part(T('Date'), date), timeBox = part(T('Time'), time), cronBox = part(T('Cron line'), cron);
  const about = el('p', 'dim'); about.id = 'schedule-when-hint'; body.append(about);
  // Shows what the choice of how often asks for.
  const show = () => {
    const v = every.value, spaced = v === 'hours' || v === 'minutes';
    week.hidden = v !== 'week'; nBox.hidden = !spaced; domBox.hidden = v !== 'month'; dateBox.hidden = v !== 'once'; timeBox.hidden = v === 'cron'; cronBox.hidden = v !== 'cron';
    nBox.querySelector('label').textContent = v === 'minutes' ? T('Minutes between runs') : T('Hours between runs');
    timeBox.querySelector('label').textContent = spaced ? T('Counted from') : T('Time');
    about.textContent = [v === 'month' ? T('In a month without that day, it runs on the last day.') : '', v === 'cron' ? T('Minute, hour, day of the month, month, day of the week.') : '',
      f.zone ? T('Times are in this computer’s time zone, {zone}.', {zone: f.zone}) : ''].filter(Boolean).join(' ');
  };
  every.onchange = () => { if (every.value === 'minutes' && n.value === '6') n.value = '30'; if (every.value === 'hours' && n.value === '30') n.value = '6'; show(); };
  show();
  // Returns: the rule set here; an interval left as it was goes on from where it counts.
  const chosen = () => {
    const v = every.value, at = time.value;
    if (v === 'day') return {every: v, at};
    if (v === 'week') return {every: v, days: [...days].sort(), at};
    if (v === 'month') return {every: v, day: Number(dom.value), at};
    if (v === 'once') return {every: v, date: date.value, at};
    if (v === 'cron') return {every: v, cron: cron.value};
    const same = rule.every === v && rule.n === Number(n.value) && rule.at === at;
    return {every: v, n: Number(n.value), at, ...(same ? {from: rule.from} : {})};
  };
  const boxes = (f.inputs || []).map((i, k) => { const b = input('input-' + k, 'text', (was.inputs || {})[i.name] || i.default || ''); b.dataset.name = i.name; return field(i.name, b, i.hint); });
  // The project, the model, the limit.
  let project = null, model = null, spread = null, usd = null;
  const option = (sel, value, words) => { const o = el('option', null, words); o.value = value; sel.append(o); };
  if (f.files) {
    project = el('select'); project.id = 'schedule-project';
    for (const p of f.projects) option(project, p.path, p.name);
    if (was.project && !f.projects.some(p => p.path === was.project)) option(project, was.project, T('{name} (its folder is not there)', {name: was.project_name}));
    option(project, '', f.code ? T('A new empty project each time') : T('No project'));
    project.value = s ? was.project : f.project; field(T('Project'), project, f.code ? T('It works on a copy. A change goes to a branch of your project once the checks pass and you approve it.') : '');
  }
  if (f.needs_model) {
    model = el('select'); model.id = 'schedule-model';
    for (const m of f.models.filter(x => x.works)) option(model, m.ref, m.name + ' · ' + m.route_name);
    if (was.model && ![...model.options].some(o => o.value === was.model)) option(model, was.model, T('{name} (it cannot run now)', {name: was.model_name}));
    model.value = was.model || f.model; field(T('Model'), model, T('It always runs on this model. When the model cannot run, the schedule says so.'));
    spread = tick('spread', T('Spread models: steps on models of different families'), !!was.spread);
    usd = input('usd', 'number', was.max_usd || f.max_usd); usd.min = '0'; usd.step = 'any'; usd.dir = 'ltr';
    field(T('Spending limit for each run ($)'), usd, T('It counts only for models you pay for by use. Your plans have their own limits.'));
  }
  const keys = (f.run_keys || []).length ? runKeysPick(f) : null;
  if (keys) { body.append(keys.node); for (const k of was.run_keys || []) { const b = keys.node.querySelector('[data-key="' + CSS.escape(k) + '"] input'); if (b) b.checked = true; } }
  // (The files its runs may not change: the schedule's own, else the person's last ones for the project chosen.)
  const lists = f.protected || {}, last = () => (project && lists[project.value]) || [];
  const kept = f.protected && project ? protectedPick(was.protected || last(), 'schedule', entries => post('/api/workflow-schedules', {press: 'look', project: project.value, protected: entries}), {}) : null;
  if (kept) { body.append(kept.node); const shown = () => { kept.node.style.display = project.value ? '' : 'none'; }; shown();
    project.onchange = () => { shown(); if (project.value) kept.begin(was.protected || last()); }; }
  const missed = tick('catch-up', T('Run a missed time once when Haskap is back'), was.catch_up !== false);
  const running = wfsRunning('p'); running.dataset.part = 'schedule-running'; body.append(running);
  // (What saving it confirms, first in the form so that it is read; as the server says it is now, by the
  // reason it was not saved.)
  let asked = f.confirm, asks = wfsAsks(asked); if (asks) body.prepend(asks);
  if (f.why) { const p = el('p', 'warn-note', T('It could not run now: {why}', {why: sentence(f.why)})); p.dataset.part = 'schedule-now'; body.append(p); }
  const why = el('p', 'problem'); why.id = 'schedule-form-why'; why.setAttribute('role', 'alert'); body.append(why);
  const save = el('button', 'primary', T('Save')); save.type = 'button'; save.id = 'schedule-save'; foot.append(save);
  save.onclick = async () => {
    save.disabled = true;
    const r = await post('/api/workflow-schedules', {id: was.id || '', workflow: w.id, when: chosen(), inputs: Object.fromEntries(boxes.map(b => [b.dataset.name, b.value])),
      ...(project ? {project: project.value} : {}), ...(model ? {model: model.value, spread: spread.checked, max_usd: usd.value} : {}),
      run_keys: keys ? keys.chosen() : [], ...(kept && project.value ? {protected: kept.chosen()} : {}), catch_up: missed.checked, confirmed: wfsRead(asked)}).catch(e => reachError(e));
    save.disabled = false;
    if (r && (r.confirm || []).length) { asked = r.confirm; if (asks) asks.remove(); asks = wfsAsks(asked); why.before(asks); }
    if (!r || !r.ok) { why.textContent = sentence((r && r.error) || T('Not saved: try again.')); why.scrollIntoView({block: 'nearest'}); return; }
    close(); notifySaved(wfsRuleWords(r.schedule.rule) + ' · ' + wfsNext(r.schedule, f.zone), {part: 'schedule-toast'});
    wfsRedraw(); wfsList(w);
  };
  every.focus();
}
