// harness/ui/page/crews.js
// Purpose: Crews in the page (harness.crews, harness/ui/crews_routes.py): Settings, Crews (the
//   switch, which asks for your password and an emailed code to turn on, and the name your
//   teammates see; your people, each added by a one-time link and six emoji checked together;
//   the rules new crews start with), and each crew's conversation: the strip at its top (who is
//   in it, who hosts it, Bring people in, Crew settings), teammates' messages on the left with
//   their initials and name, a message of yours still sending, and Crew settings (the rules for
//   the lead, handing over the lead, pausing, leaving).
// Used by: index.html (SETTINGS' crews section: drawCrewsSettings), page/new_planner.js
//   (crewStrip before who's here, crewMate in npMessage, crewPolls in its refresh),
//   page/projects.js (a conversation's ⋯ menu: crewMenuItems).
//
// Served after index.html's own script and page/settings_kit.js (alphabetical order puts this
// file before settings_kit.js, but nothing here runs before the page draws), so it uses their
// helpers: el, api, post, sheet, setCard, setRow, setPop, setSwitch, setStatus, setLink, field,
// secretField, codeStep, copyLine, wzNote, whenText, announce, render, view, renderSeq.

const CREWS_CSS = `
.crew-av{--c:var(--accent);flex:none;width:28px;height:28px;border-radius:min(50%,var(--r-cap));display:inline-grid;place-items:center;
  font-size:11px;font-weight:700;color:var(--c);background:color-mix(in srgb,var(--c) 14%,var(--raised));box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--c) 70%,transparent)}
.crew-av.sm{width:22px;height:22px;font-size:9.5px}
.crew-av[data-tone="1"]{--c:var(--st-completed)}.crew-av[data-tone="2"]{--c:var(--st-warning)}.crew-av[data-tone="3"]{--c:var(--link)}
.crew-av[data-tone="4"]{--c:var(--st-failed)}
.crew-av.off{opacity:.45}
.crew-person{display:flex;align-items:center;gap:12px;padding:11px 20px;border-top:1px solid var(--line-soft);min-width:0}
.set-card>.set-sub+.crew-person,.set-card>.set-hd+.crew-person{border-top:0}
.crew-person .who{flex:1 1 auto;min-width:0}
.crew-person .who p{margin:0;overflow-wrap:anywhere}
.crew-person .who .s{font-size:12.5px;color:var(--dim)}
.crew-empty{padding:4px 20px 12px;margin:0;color:var(--dim);font-size:13px}
.crew-pop .body{display:grid;gap:12px}
.crew-pop .body>p{margin:0}
.crew-step{font-size:12.5px;color:var(--dim);margin:0}
.crew-wait{display:flex;align-items:center;gap:8px;margin:0;font-size:13px;color:var(--dim)}
.crew-spin{width:14px;height:14px;border-radius:50%;border:2px solid var(--line);border-top-color:var(--accent);animation:crew-spin 1s linear infinite;flex:none}
@keyframes crew-spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.crew-spin{animation:none}}
.crew-emoji{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:6px;margin:0;padding:0;list-style:none}
.crew-emoji li{display:grid;justify-items:center;gap:2px;padding:8px 2px;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));background:var(--panel)}
.crew-emoji .e{font-size:28px;line-height:1.1}
.crew-emoji small{font-size:11px;color:var(--dim);text-align:center;overflow-wrap:anywhere}
@media (max-width:520px){.crew-emoji{grid-template-columns:repeat(3,minmax(0,1fr))}}
.crew-found{display:flex;align-items:center;gap:10px}
.crew-found p{margin:0}
.crew-rule{display:flex;align-items:center;gap:8px 14px;flex-wrap:wrap;padding:10px 0;border-top:1px solid var(--line-soft)}
.crew-rule:first-of-type{border-top:0}
.crew-rule .set-grow p{margin:0}
/* A rule with long choices ("Ask them to install it") wraps its buttons on a narrow
   screen, never scrolling sideways. */
.crew-rule .set-seg,#crews-defaults .set-seg{flex:0 1 auto;flex-wrap:wrap;max-width:100%}
.crew-rule .set-seg button,#crews-defaults .set-seg button{flex:0 1 auto;white-space:normal;text-align:center;min-height:30px}
.crew-strip{display:flex;align-items:center;gap:8px 14px;flex-wrap:wrap;padding:10px 14px;margin:0 0 12px;border:1px solid var(--line-soft);
  border-radius:min(14px,var(--r-cap));background:var(--raised)}
.crew-strip .crew-what{display:flex;align-items:center;gap:8px;flex:1 1 240px;min-width:0;flex-wrap:wrap}
.crew-strip .crew-name{font-weight:600}
.crew-strip .crew-facts{font-size:12.5px;color:var(--dim)}
.crew-strip .crew-faces{display:inline-flex}
.crew-strip .crew-faces .crew-av{margin-left:-5px;box-shadow:0 0 0 2px var(--raised),inset 0 0 0 1.5px color-mix(in srgb,var(--c) 70%,transparent)}
.crew-strip .crew-faces .crew-av:first-child{margin-left:0}
.crew-strip .crew-acts{display:flex;gap:6px;flex-wrap:wrap}
.crew-strip[data-state=off],.crew-strip[data-state=gone]{background:var(--panel)}
.crew-members{display:grid;gap:0;margin:0;padding:0;list-style:none}
.crew-members li{display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--line-soft)}
.crew-members li:first-child{border-top:0}
.crew-members .n{flex:1 1 auto;min-width:0;overflow-wrap:anywhere}
.np-msgs > .np-msg[data-who=teammate]{position:relative;margin-left:40px;max-width:min(680px,calc(88% - 40px));background:var(--raised);border:1px solid var(--line);
  border-radius:min(4px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap)) min(16px,var(--r-cap))}
.np-msgs > .np-msg[data-who=teammate][data-mark]::before{--c:var(--accent);background:color-mix(in srgb,var(--c) 14%,var(--raised));color:var(--c);box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--c) 70%,transparent)}
.np-msgs > .np-msg[data-who=teammate][data-mark][data-tone="1"]::before{--c:var(--st-completed)}
.np-msgs > .np-msg[data-who=teammate][data-mark][data-tone="2"]::before{--c:var(--st-warning)}
.np-msgs > .np-msg[data-who=teammate][data-mark][data-tone="3"]::before{--c:var(--link)}
.np-msgs > .np-msg[data-who=teammate][data-mark][data-tone="4"]::before{--c:var(--st-failed)}
.np-msgs > .np-msg[data-sending="1"]{opacity:.75}
.np-msg .crew-sending{font-size:12px;color:var(--dim);margin-top:4px}
.plan-card .plan-owner{display:flex;align-items:center;gap:6px}
.np-msg .crew-copy{margin-top:6px}
.crew-strip .crew-rows{flex:1 1 100%;display:grid;gap:0;margin:2px 0 0;padding:0;list-style:none}
.crew-strip .crew-row{display:flex;align-items:center;gap:8px 12px;flex-wrap:wrap;padding:8px 0 0;border-top:1px solid var(--line-soft);margin-top:6px}
.crew-strip .crew-row .set-grow{flex:1 1 220px;min-width:0}
.crew-strip .crew-row p{margin:0;overflow-wrap:anywhere}
.crew-strip .crew-row .s{font-size:12.5px;color:var(--dim)}
.crew-strip .crew-chip{font-size:12px;color:var(--dim);border:1px solid var(--line-soft);border-radius:min(999px,var(--r-cap));padding:1px 8px;white-space:nowrap}
/* A member's copy of a crew's conversation: its plan is started on the host's Haskap. */
.np-page[data-crew-role=member] .plan-card .plan-acts{display:none}
@media (max-width:600px){.np-msgs > .np-msg[data-who=teammate]{margin-left:0;max-width:100%}.np-msgs > .np-msg[data-who=teammate]::before{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'crews-css'; s.textContent = CREWS_CSS; document.head.append(s); })();

// GET /api/crews as last read (null before the first read), and when it was read.
let crewsState = null, crewsReadAt = 0;
// Who you are in the crew of the conversation drawn now ('' in none): teammates' messages are
// those from anyone else.
let crewYou = '';
// Reads GET /api/crews again. Returns: the state (null when it could not be read).
async function crewsLoad(){
  try { const d = await api('/api/crews'); if (d && !d.error) { crewsNote(d); } }
  catch (_) { /* signed out, or Haskap not reachable: the last state stays */ }
  return crewsState;
}
// Keeps state d; tells the chat box's @ list (page/composer.js) when your people or the switch
// changed.
function crewsNote(d){
  const key = s => s ? JSON.stringify([!!(s.me || {}).on, (s.people || []).map(p => p.id + p.name)]) : '';
  const changed = key(d) !== key(crewsState);
  crewsState = d; crewsReadAt = Date.now();
  if (changed) dispatchEvent(new Event('haskap-people-changed'));
}
// The state, read again when older than 30 s (in the background: the last one is returned).
function crewsNow(){ if (Date.now() - crewsReadAt > 30000) { crewsReadAt = Date.now(); crewsLoad(); } return crewsState; }

// A name's initials: its first and last words' first letters ("Sam Rivera": SR).
function crewInitials(name){
  const w = String(name || '?').trim().split(/\s+/).filter(Boolean);
  return ((w[0] || '?')[0] + (w.length > 1 ? w[w.length - 1][0] : '')).toUpperCase();
}
// One of five theme colours for a person, the same everywhere they appear (from their id).
function crewTone(id){ let h = 0; for (const c of String(id || '')) h = (h * 31 + c.charCodeAt(0)) >>> 0; return String(h % 5); }
// A person's round mark: their initials in their colour; off when they cannot be reached.
function crewFace(p, small){
  const a = el('span', 'crew-av' + (small ? ' sm' : '') + (p.reachable === false ? ' off' : ''), crewInitials(p.name));
  a.dataset.tone = crewTone(p.id); a.setAttribute('aria-hidden', 'true'); return a;
}
// A segmented choice (the Settings look, page/settings_kit.js .set-seg): one button per choice
// [{key, words}], the one in force pressed. onPick(key) saves it and resolves to true when kept;
// the choice goes back when not. Returns: the group.
function crewSeg(label, choices, value, onPick, disabled){
  const g = el('div', 'set-seg'); g.setAttribute('role', 'group'); g.setAttribute('aria-label', label);
  let now = value;
  const set = v => { now = v; for (const b of g.children) b.setAttribute('aria-pressed', String(b.dataset.value === v)); };
  for (const c of choices) {
    const b = el('button', null, c.words); b.type = 'button'; b.dataset.value = c.key; b.disabled = !!disabled;
    b.onclick = async e => {
      e.stopPropagation();
      if (g.dataset.busy === '1' || c.key === now) return;
      const was = now; set(c.key); g.dataset.busy = '1';
      let kept = false; try { kept = await onPick(c.key); } catch (_) { kept = false; }
      if (kept === false) set(was);
      delete g.dataset.busy;
    };
    g.append(b);
  }
  set(value);
  return g;
}
// A pop-up's two buttons (Cancel, then the main one), put in its foot. Returns: [cancel, go].
function crewFoot(s, goText, cancelText){
  const no = el('button', 'ghost', cancelText || 'Cancel'); no.type = 'button'; no.onclick = s.close;
  const go = el('button', 'primary', goText); go.type = 'button';
  s.foot.replaceChildren(no, go); return [no, go];
}

// ------------------------------------------------------------------ Settings, Crews

// Draws Settings, Crews into page (renderSettings; mine: its render sequence).
async function drawCrewsSettings(page, mine){
  page.classList.add('crews');
  let d; try { d = await api('/api/crews'); } catch (e) { d = {error: String(e)}; }
  if (mine !== renderSeq) return;
  if (d.error) { page.append(el('div', 'problem', 'Could not load Crews: ' + d.error)); return; }
  crewsNote(d);
  const redraw = () => { if (view.kind === 'settings' && view.id === 'crews') render(); };
  page.append(crewSwitchCard(d, redraw));
  if (!d.available || !d.me.on) return;
  // A crew whose record on this Haskap could not be read: said, never left out quietly.
  const damaged = (d.crews || []).filter(c => c.damaged);
  if (damaged.length) {
    const n = el('div', 'problem', (damaged.length === 1 ? 'One crew’s record' : damaged.length + ' crews’ records')
      + ' on this Haskap could not be read, so ' + (damaged.length === 1 ? 'it isn’t' : 'they aren’t') + ' shown: '
      + damaged.map(c => c.id).join(', ') + '. Each is a file in Haskap’s crews folder.');
    n.id = 'crews-damaged'; page.append(n);
  }
  if ((d.invites || []).length) page.append(crewInvitesCard(d, redraw));
  page.append(crewPeopleCard(d, redraw), crewDefaultsCard(d));
}

// The crews you were asked to join (with Ask before joining a crew on), each with Join and
// Decline.
function crewInvitesCard(d, redraw){
  const card = setCard('Asked to join', 'You’re in a crew only once you choose Join.', 'crews-invites');
  const status = setStatus('crews-invites-said');
  for (const inv of d.invites || []) {
    const row = el('div', 'crew-person'); row.dataset.part = 'crews-invite'; row.dataset.crew = inv.crew;
    const who = el('div', 'who');
    const when = whenText(new Date((inv.at || 0) * 1000).toISOString());
    who.append(el('p', 'n', inv.name), el('p', 's', 'From ' + (inv.host_name || 'someone you added') + (when ? ' · ' + when : '')
      + (inv.joining ? ' · Joining…' : '')));
    const answer = (yes, b) => async () => {
      b.disabled = true;
      const r = await post('/api/crews/invites/' + (yes ? 'join' : 'decline'), {crew: inv.crew}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not done.'; b.disabled = false; return; }
      crewsNote(r);
      announce(yes ? 'You joined ' + inv.name + '. It appears in your conversations once its host’s Haskap sends it.' : 'You declined ' + inv.name + '.');
      redraw();
    };
    const join = el('button', 'small', 'Join'); join.type = 'button'; join.setAttribute('aria-label', 'Join ' + inv.name);
    join.onclick = answer(true, join);
    const no = setLink('Decline', 'bad'); no.setAttribute('aria-label', 'Decline ' + inv.name);
    no.onclick = answer(false, no);
    const acts = el('div', 'set-actions'); acts.append(join, no);
    row.append(crewFace({id: inv.crew, name: inv.name}), who, acts); card.append(row);
  }
  card.append(setRow(null, null, status));
  return card;
}

// The switch, and once on, your name.
function crewSwitchCard(d, redraw){
  const card = setCard(null, null, 'crews-switch');
  if (!d.available) {
    const row = setRow('Crews', d.why || 'Crews can’t run on this computer yet.');
    row.id = 'crews-unavailable'; card.append(row); return card;
  }
  const on = !!d.me.on;
  const sw = setSwitch(on, 'Crews', async next => {
    if (next) { crewTurnOn(redraw); return false; }
    crewTurnOff(redraw); return false;
  }, 'crews-switch-button');
  const row = setRow('Crews', on ? 'On. Only people you add can reach you.' : 'Off. No one can find or reach this Haskap.', sw);
  row.id = 'crews-switch-row'; card.append(row);
  if (on && !d.running) {
    const warn = setRow('Crews didn’t start', 'Haskap could not open its connection. Turn Crews off and on again, or restart Haskap.');
    warn.id = 'crews-not-running'; card.append(warn);
  }
  if (on) {
    const change = setLink('Change'); change.id = 'crews-name-change';
    change.setAttribute('aria-label', 'Change the name your teammates see');
    change.onclick = () => crewRename(d.me.name, redraw);
    const nm = setRow('Your name', (d.me.name || '') + ' · what your teammates see', change);
    nm.id = 'crews-name-row'; card.append(nm);
    // Whether being brought into a crew waits for your Join.
    const askLine = setSays({true: 'When someone brings you into a crew, it waits here for your Join or Decline, and the bell tells you.',
      false: 'Anyone you added can bring you into a crew, and you’re in at once. You can leave any time.'}, !!d.me.ask_first);
    const said = setStatus('crews-ask-first-said');
    const ask = setSwitch(!!d.me.ask_first, 'Ask before joining a crew', async next => {
      const r = await post('/api/crews/ask-first', {on: next}).catch(err => reachError(err));
      if (!r.ok) { said.textContent = r.error || 'Not changed.'; return false; }
      crewsNote(r); askLine.say(next); said.textContent = ''; return true;
    }, 'crews-ask-first');
    const ar = setRow('Ask before joining a crew', askLine, ask);
    ar.id = 'crews-ask-first-row'; ar.querySelector('.set-grow').append(said); card.append(ar);
  }
  return card;
}

// Turning Crews on: your password and the name your teammates see, then the code emailed to
// you (the same check as changing your password: harness.access.web change_start).
function crewTurnOn(redraw){
  const s = setPop('Turn on Crews', {cls: 'crew-pop', part: 'crews-turn-on'});
  const form = el('form', 'wz-form'); form.noValidate = true; form.id = 'crews-turn-on-form';
  const name = el('input'); name.type = 'text'; name.id = 'crews-turn-on-name'; name.maxLength = 40; name.autocomplete = 'name';
  name.value = (crewsState && crewsState.me && crewsState.me.name) || '';
  const nf = field('crews-turn-on-name', 'Your name', name); nf.append(el('div', 'dim', 'Your teammates see it.'));
  const {f: pf, input: pw} = secretField('crews-turn-on-password', 'Haskap password', 'current-password');
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  form.append(el('p', null, 'First, confirm it’s you. Haskap then emails you a code.'), nf, pf,
    el('p', 'set-d', 'Then Haskap makes your key. It stays on this computer.'), note);
  s.body.append(form);
  const [, go] = crewFoot(s, 'Send code'); go.id = 'crews-turn-on-send'; go.setAttribute('form', form.id); go.type = 'submit';
  form.onsubmit = async e => {
    e.preventDefault();
    if (!name.value.trim()) { note.replaceChildren(wzNote('err', 'Enter the name your teammates will see', '')); name.focus(); return; }
    if (!pw.value) { note.replaceChildren(wzNote('err', 'Enter your Haskap password', '')); pw.focus(); return; }
    go.disabled = true; note.replaceChildren();
    const r = await post('/api/crews/turn-on', {current_password: pw.value, name: name.value.trim()}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(r.reason === 'mail' && typeof MAIL_FAILED !== 'undefined'
      ? wzNote('err', MAIL_FAILED[r.kind] || 'The code was not sent', r.error, typeof mailFix === 'function' ? mailFix(r.kind) : '')
      : wzNote('err', 'Crews is still off', r.error)); return; }
    pw.value = '';
    codeStep(s.body, s.foot, {id: 'crews-code', sentTo: r.sent_to, resendIn: r.resend_in, restartText: 'Cancel', verifyText: 'Turn on',
      verify: codes => post('/api/crews/turn-on/verify', {pending: r.pending, code: codes.owner || ''})
        .then(x => ({...x, status: x.ok ? 200 : (x.status || 400)})).catch(err => ({status: 0, error: String(err)})),
      resend: () => post('/api/crews/turn-on/resend', {pending: r.pending}).then(x => ({...x, status: x.ok ? 200 : 400})).catch(err => reachError(err, {status: 0})),
      done: x => { s.close(); announce(x.warning ? 'Crews is on, but ' + x.warning : 'Crews is on.'); redraw(); },
      restart: () => s.close()});
  };
  setTimeout(() => (name.value ? pw : name).focus(), 0);
}

// Turning Crews off: said first, since no one can reach you then.
function crewTurnOff(redraw){
  const s = setPop('Turn off Crews?', {cls: 'crew-pop', part: 'crews-turn-off'});
  s.body.append(el('p', null, 'No one can reach this Haskap until you turn Crews on again. Your people, your crews and their conversations stay here.'));
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert'); s.body.append(note);
  const [, go] = crewFoot(s, 'Turn off'); go.id = 'crews-turn-off-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const r = await post('/api/crews/turn-off', {}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', 'Crews is still on', r.error)); return; }
    s.close(); announce('Crews is off.'); redraw();
  };
}

// Changing the name your teammates see.
function crewRename(now, redraw){
  const s = setPop('Your name', {cls: 'crew-pop', part: 'crews-rename'});
  const input = el('input'); input.type = 'text'; input.id = 'crews-rename-input'; input.maxLength = 40; input.value = now || '';
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  s.body.append(field('crews-rename-input', 'The name your teammates see', input),
    el('p', 'set-d', 'People you add from now on see it. Crews you are in show it from your next message.'), note);
  const [, go] = crewFoot(s, 'Save'); go.id = 'crews-rename-save';
  const save = async () => {
    go.disabled = true;
    const r = await post('/api/crews/name', {name: input.value}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', 'The name was not changed', r.error)); input.focus(); return; }
    s.close(); redraw();
  };
  go.onclick = save;
  input.onkeydown = e => { if (e.key === 'Enter' && !imeBusy(e)) { e.preventDefault(); save(); } };
  setTimeout(() => { input.focus(); input.select(); }, 0);
}

// Your people: each with when they were added and Remove; Add a person and Open a link.
function crewPeopleCard(d, redraw){
  const card = setCard('Your people', 'Only people you add can reach you, and only you can bring them into your crews.', 'crews-people');
  const people = d.people || [];
  if (!people.length) card.append(el('p', 'crew-empty', 'No one yet. Add someone you trust: send them a link, then check six emoji together.'));
  for (const p of people) {
    const row = el('div', 'crew-person'); row.dataset.part = 'crews-person'; row.dataset.id = p.id;
    const who = el('div', 'who');
    const when = whenText(new Date((p.added || 0) * 1000).toISOString());
    who.append(el('p', 'n', p.name), el('p', 's', (p.how === 'joined' ? 'You opened their link' : 'Opened your link') + (when ? ' · ' + when : '')));
    const rm = setLink('Remove', 'bad'); rm.setAttribute('aria-label', 'Remove ' + p.name);
    rm.onclick = () => crewRemovePerson(p, redraw);
    row.append(crewFace(p), who, rm); card.append(row);
  }
  const add = el('button', 'small', 'Add a person'); add.type = 'button'; add.id = 'crews-add';
  add.onclick = () => crewAddPerson(redraw);
  const open = el('button', 'ghost small', 'Open a link'); open.type = 'button'; open.id = 'crews-open-link';
  open.title = 'Someone sent you a link to add each other';
  open.onclick = () => crewOpenLink(redraw);
  const row = el('div', 'set-row'); const acts = el('div', 'set-actions'); acts.append(add, open); row.append(acts);
  card.append(row);
  return card;
}

function crewRemovePerson(p, redraw){
  const s = setPop('Remove ' + p.name + '?', {cls: 'crew-pop', part: 'crews-remove'});
  s.body.append(el('p', null, p.name + ' can no longer reach this Haskap except for crews you are both in, and you can’t bring them into crews. Those crews keep going: to take them out of one, choose Take out in its Crew settings (as its lead). To add them again, send a new link.'));
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert'); s.body.append(note);
  const [, go] = crewFoot(s, 'Remove'); go.id = 'crews-remove-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const r = await post('/api/crews/remove', {person: p.id}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', p.name + ' was not removed', r.error)); return; }
    s.close(); announce(p.name + ' was removed.'); redraw();
  };
}

// Add a person: a one-time link to send, then (once they open it) the six emoji to check
// together, then They match or They're different. Reads the adding's state every 1.5 s.
async function crewAddPerson(redraw){
  const s = setPop('Add a person', {cls: 'crew-pop', part: 'crews-add'});
  let closed = false; const close = s.close; s.close = () => { closed = true; close(); };
  s.x.onclick = s.close;
  s.wrap.addEventListener('keydown', e => { if (e.key === 'Escape') closed = true; });
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  s.body.append(el('p', 'crew-wait', 'Making a link…'));
  const r = await post('/api/crews/link', {}).catch(err => reachError(err));
  if (closed) return;
  if (!r.ok) { s.body.replaceChildren(wzNote('err', 'No link was made', r.error)); crewFoot(s, 'Close').pop().onclick = s.close; return; }
  const aid = r.adding.id;
  s.body.replaceChildren(el('p', 'crew-step', 'Step 1 of 2'), el('p', null, 'Send this link to the person you want to add, in any chat you already use.'),
    copyLine(r.link, 'crews-link'), el('p', 'set-d', 'It works once and stops working in 10 minutes. They open it in their Haskap: Settings, Crews, Open a link.'));
  const wait = el('p', 'crew-wait'); wait.setAttribute('role', 'status'); wait.append(el('span', 'crew-spin'), el('span', null, 'Waiting for them to open it…'));
  s.body.append(wait, note);
  const [cancel] = crewFoot(s, 'Waiting…'); s.foot.lastChild.disabled = true;
  cancel.onclick = async () => { s.close(); await post('/api/crews/different', {adding: aid}).catch(() => {}); };
  crewFollowAdding(s, aid, () => closed, redraw);
}

// Open a link someone sent you: paste it, then the same emoji check.
function crewOpenLink(redraw){
  const s = setPop('Open a link', {cls: 'crew-pop', part: 'crews-open'});
  let closed = false; const close = s.close; s.close = () => { closed = true; close(); };
  s.x.onclick = s.close;
  const input = el('textarea'); input.id = 'crews-open-input'; input.rows = 3; input.spellcheck = false;
  input.placeholder = 'haskap://add#…';
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  s.body.append(field('crews-open-input', 'The link they sent you', input),
    el('p', 'set-d', 'Open it while they are with you, in person or on a call: next you check six emoji together.'), note);
  const [, go] = crewFoot(s, 'Open'); go.id = 'crews-open-go';
  go.onclick = async () => {
    if (!input.value.trim()) { note.replaceChildren(wzNote('err', 'Paste the link first', '')); input.focus(); return; }
    go.disabled = true; note.replaceChildren();
    const r = await post('/api/crews/open', {link: input.value.trim()}).catch(err => reachError(err));
    go.disabled = false;
    if (closed) return;
    if (!r.ok) { note.replaceChildren(wzNote('err', 'The link didn’t open', r.error)); input.focus(); return; }
    crewEmojiStep(s, r.adding, () => closed, redraw);
  };
  setTimeout(() => input.focus(), 0);
}

// Reads adding aid's state until it is opened (then the emoji), done or failed.
async function crewFollowAdding(s, aid, closed, redraw){
  let shown = '';
  while (!closed()) {
    await new Promise(res => setTimeout(res, 1500));
    if (closed()) return;
    const d = await crewsLoad(); if (!d) continue;
    const a = (d.addings || []).find(x => x.id === aid);
    if (!a) { crewAddFailed(s, 'The link stopped working.', redraw); return; }
    if (a.state === 'failed') { crewAddFailed(s, a.why || 'It didn’t work.', redraw); return; }
    if (a.state === 'done') { crewAddDone(s, a, redraw); return; }
    if (a.state === 'opened' && shown !== 'emoji') { shown = 'emoji'; crewEmojiStep(s, a, closed, redraw); return; }
  }
}

// The six emoji to check together, and They match / They're different.
function crewEmojiStep(s, a, closed, redraw){
  const name = (a.other && a.other.name) || 'They';
  const found = el('div', 'crew-found');
  const words = el('div'), who = el('p'); who.append(el('b', null, name));
  words.append(who, el('p', 'set-d', a.side === 'inviter' ? 'opened your link' : 'sent you this link'));
  found.append(crewFace({id: (a.other || {}).id, name}), words);
  const list = el('ul', 'crew-emoji'); list.id = 'crews-emoji'; list.setAttribute('aria-label', 'The six emoji, in order');
  for (const e of a.emoji || []) { const li = el('li'); li.append(el('span', 'e', e.emoji), el('small', null, e.name)); list.append(li); }
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  s.body.replaceChildren(el('p', 'crew-step', 'Step 2 of 2'), found,
    el('p', null, 'Check together, in person or on a call, that ' + name + ' sees these six, in this order:'), list,
    el('p', 'set-d', 'Not by text message: someone in between could change both.'), note);
  const no = el('button', 'ghost', 'They’re different'); no.type = 'button'; no.id = 'crews-different';
  const yes = el('button', 'primary', 'They match: add ' + name); yes.type = 'button'; yes.id = 'crews-match';
  s.foot.replaceChildren(no, yes);
  no.onclick = async () => {
    no.disabled = yes.disabled = true;
    await post('/api/crews/different', {adding: a.id}).catch(() => {});
    crewAddFailed(s, 'Nobody was added. Someone may have changed the link on its way: make a new one and send it another way.', redraw);
  };
  yes.onclick = async () => {
    no.disabled = yes.disabled = true; note.replaceChildren();
    const r = await post('/api/crews/match', {adding: a.id}).catch(err => reachError(err));
    if (!r.ok) { note.replaceChildren(wzNote('err', name + ' was not added', r.error)); no.disabled = yes.disabled = false; return; }
    if (r.adding.state === 'done') { crewAddDone(s, r.adding, redraw); return; }
    if (r.adding.state === 'failed') { crewAddFailed(s, r.adding.why || 'It didn’t work.', redraw); return; }
    const wait = el('p', 'crew-wait'); wait.setAttribute('role', 'status');
    wait.append(el('span', 'crew-spin'), el('span', null, 'Waiting for ' + name + ' to say they match too…'));
    note.replaceChildren(wait);
    crewFollowAdding(s, a.id, closed, redraw);
  };
}

function crewAddDone(s, a, redraw){
  const name = (a.other && a.other.name) || 'They';
  s.body.replaceChildren(el('p', null, name + ' is one of your people now. Bring them into a conversation with @' + name.split(/\s+/)[0] + '.'));
  const done = el('button', 'primary', 'Done'); done.type = 'button'; done.id = 'crews-add-done';
  done.onclick = () => { s.close(); redraw(); };
  s.foot.replaceChildren(done); done.focus();
  announce(name + ' was added.');
}

function crewAddFailed(s, why, redraw){
  s.body.replaceChildren(wzNote('err', 'Nobody was added', why));
  const done = el('button', 'primary', 'Close'); done.type = 'button'; done.id = 'crews-add-close';
  done.onclick = () => { s.close(); redraw(); };
  s.foot.replaceChildren(done); done.focus();
}

// The rules a crew you start begins with.
function crewDefaultsCard(d){
  const card = setCard('New crews start with', 'Crews you start begin with these rules. As lead, you can change them for one crew in its Crew settings.', 'crews-defaults');
  if (d.defaults.problem) card.append(el('div', 'problem', d.defaults.problem));
  for (const rule of d.defaults.rules) {
    const status = setStatus(), line = el('span');
    const say = crewRuleLine(rule, line);
    const seg = crewSeg(rule.name, rule.choices, rule.value, async key => {
      status.textContent = '';
      const r = await post('/api/crews/defaults', {changes: {[rule.key]: key}}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not saved.'; return false; }
      say(key); return true;
    });
    seg.id = 'crews-default-' + rule.key;
    const row = setRow(rule.name, line, seg); row.append(status); card.append(row);
  }
  return card;
}

// Fills ``line`` with what ``rule``'s chosen choice does (then the rule's note), as the line
// under a rule says it. Returns: a function that says it again for another choice's key.
function crewRuleLine(rule, line){
  const say = key => {
    const c = (rule.choices || []).find(x => x.key === key);
    line.textContent = [c && c.says, rule.note].filter(Boolean).join(' ');
  };
  say(rule.value);
  return say;
}

// ------------------------------------------------------------------ a crew's conversation

// The strip at the top of a crew's conversation: its name and faces, who hosts it, what holds
// it (paused, ended, messages sending), Bring people in and Crew settings. Null for a
// conversation that is no crew's. Notes who you are for crewMate.
// The crew of the conversation drawn now and its guests, for crewAgentCopy (null in none).
let crewCtx = null;
function crewStrip(cid, v, refresh){
  const c = v && v.crew_info;
  crewYou = c && c.you ? c.you : '';
  crewCtx = c && !c.off && !c.gone ? {crew: c, guests: (v && v.guests) || []} : null;
  crewsNow();
  if (!c) return null;
  const strip = el('div', 'crew-strip'); strip.dataset.part = 'crew-strip'; strip.id = 'crew-strip';
  const what = el('div', 'crew-what');
  what.append(el('span', 'crew-name', c.name || 'Crew'));
  if (c.off || c.gone) {
    strip.dataset.state = c.off ? 'off' : 'gone';
    what.append(el('span', 'crew-facts', c.off ? 'Crews is off, so this conversation is not kept up to date. Turn it on in Settings, Crews.'
      : 'This crew is no longer on this Haskap.'));
    strip.append(what); return strip;
  }
  strip.dataset.state = c.state || 'open';
  const faces = el('span', 'crew-faces');
  for (const m of c.members || []) { const f = crewFace(m, true); f.title = m.name + (m.you ? ' (you)' : '') + (m.lead ? ' · lead' : '') + (m.reachable === false ? ' · not reachable now' : ''); f.removeAttribute('aria-hidden'); f.setAttribute('role', 'img'); f.setAttribute('aria-label', f.title); faces.append(f); }
  what.append(faces);
  const host = (c.members || []).find(m => m.host), facts = [];
  if (!c.host_is_you && host) facts.push('hosted on ' + host.name + '’s Haskap');
  if (c.state === 'ended') facts.push('ended');
  else if (c.state === 'left') facts.push(c.removed ? 'you were taken out' : c.leaving ? 'you left (its host hears once it can be reached)' : 'you left');
  else if ((c.pause || {}).all) facts.push('everything is paused');
  else if (((c.pause || {}).people || []).includes(c.you)) facts.push('your steps are paused');
  if (c.outbox) facts.push(c.outbox === 1 ? '1 message sending' : c.outbox + ' messages sending');
  const vote = c.vote || {};
  if (c.host_is_you && vote.version && (vote.waiting || []).length)
    facts.push('plan version ' + vote.version + ' waits for a yes from ' + crewAnd(vote.waiting));
  if (facts.length) what.append(el('span', 'crew-facts', facts.join(' · ')));
  if (!c.host_is_you && c.state === 'open') {
    // Your Crew work mode here: how your Haskap takes the steps offered to it.
    const mode = (c.work_modes || []).find(m => m.key === c.work_mode);
    const chip = el('span', 'crew-chip', 'Crew work: ' + (mode ? mode.words : 'Ask')); chip.id = 'crew-mode-chip';
    chip.title = (mode && mode.says ? mode.says + ' ' : '') + 'Change it in Crew settings.';
    what.append(chip);
  }
  strip.append(what);
  if (c.state === 'open') {
    const acts = el('div', 'crew-acts');
    if (c.may_add) { const b = el('button', 'ghost small', 'Bring people in'); b.type = 'button'; b.id = 'crew-bring';
      b.onclick = () => crewBring(cid, c, refresh); acts.append(b); }
    const st = el('button', 'ghost small', 'Crew settings'); st.type = 'button'; st.id = 'crew-settings';
    st.onclick = () => crewSettings(c, refresh); acts.append(st);
    strip.append(acts);
    const rows = el('div', 'crew-rows');
    const v1 = crewVoteRow(c, refresh); if (v1) rows.append(v1);
    const v2 = crewGoAheadRow(c, refresh); if (v2) rows.append(v2);
    for (const o of c.offers || []) { const r = crewOfferRow(c, o, refresh); if (r) rows.append(r); }
    for (const w0 of c.waiting || []) rows.append(crewWaitRow(c, w0, refresh));
    if (rows.childNodes.length) strip.append(rows);
  }
  return strip;
}

// The host's or lead's: the plan's version waits for a yes from someone (away, say): Don't wait
// starts it with the yes it has. Null when it waits for no one.
function crewGoAheadRow(c, refresh){
  const v = c.vote || {};
  if (!v.version || !(c.host_is_you || c.lead_is_you)) return null;
  const waiting = (v.waiting || []).filter(n => !(c.members || []).some(m => m.you && m.name === n));
  if (!waiting.length) return null;
  const row = el('div', 'crew-row'); row.id = 'crew-go-ahead'; row.dataset.part = 'crew-go-ahead';
  const w = el('div', 'set-grow');
  w.append(el('p', null, 'Plan version ' + v.version + ' waits for a yes from ' + crewAnd(waiting) + '.'),
    el('p', 's', 'Don’t wait starts it with the yes it has. Everyone sees that you chose it.'));
  const b = el('button', 'ghost small', 'Don’t wait'); b.type = 'button'; b.id = 'crew-go-ahead-go';
  b.onclick = async () => {
    b.disabled = true;
    const r = await post('/api/crews/c/' + c.id + '/go-ahead', {version: v.version}).catch(err => reachError(err));
    b.disabled = false;
    if (!r.ok) { announce(r.error || 'Not done.'); return; }
    announce('Plan version ' + v.version + ' no longer waits.'); if (refresh) refresh();
  };
  row.append(w, b); return row;
}

// "A, B and C".
function crewAnd(names){ const n = (names || []).filter(Boolean); return n.length < 2 ? (n[0] || '') : n.slice(0, -1).join(', ') + ' and ' + n[n.length - 1]; }

// The yes the plan's version waits for from you (a member it needs, by the crew's rule): Yes,
// or Take back once said. Null when it waits for nothing of yours.
function crewVoteRow(c, refresh){
  const v = c.vote || {};
  if (!v.version || !v.yours) return null;
  const row = el('div', 'crew-row'); row.id = 'crew-vote'; row.dataset.part = 'crew-vote';
  const w = el('div', 'set-grow');
  w.append(el('p', null, v.said ? 'You said yes to plan version ' + v.version + '.' : 'Plan version ' + v.version + ' waits for your yes before it starts.'));
  const others = (v.waiting || []).filter(n => !(c.members || []).some(m => m.you && m.name === n));
  if (others.length) w.append(el('p', 's', 'Still waiting for ' + crewAnd(others) + '.'));
  // Your steps in it need entries this Haskap does not have: your yes installs them too (your
  // choice, said on the button; the plan card offers each install on its own as well).
  const need = v.said ? [] : (c.to_install || []);
  const b = el('button', v.said ? 'ghost small' : 'primary small', v.said ? 'Take back'
    : need.length ? 'Yes, and install ' + crewAnd(need.map(x => x.name)) : 'Yes'); b.type = 'button';
  b.id = v.said ? 'crew-vote-back' : 'crew-vote-yes';
  if (need.length) w.append(el('p', 's', 'Your steps need ' + crewAnd(need.map(x => x.name)) + ' on your Haskap.'));
  b.onclick = async () => {
    b.disabled = true;
    const r = await post('/api/crews/c/' + c.id + '/vote', {version: v.version, yes: !v.said}).catch(err => reachError(err));
    if (r.ok && need.length && typeof entryInstallStart === 'function') {
      for (const x of need) { const j = await entryInstallStart(x.entry); if (j && j.error) announce(sentence(j.error)); }
    }
    b.disabled = false;
    if (!r.ok) { announce(r.error || 'Not said.'); return; }
    announce(v.said ? 'Your yes was taken back.' : need.length ? 'You said yes. Installing ' + crewAnd(need.map(x => x.name)) + '.' : 'You said yes.'); if (refresh) refresh();
  };
  row.append(w, b); return row;
}

// A step the crew's host offered your Haskap: Accept or Decline while it waits for you (or
// Install and run, when its entry is not installed here; Try again, when something here must be
// done first: a sign-in, a connection); then what became of it (running, with its run; sent
// back; declined; why it failed).
const CREW_OFFER_WORDS = {held: 'waits: your steps are paused', starting: 'is starting on your Haskap', running: 'is running on your Haskap',
  sending: 'is being sent back', sent: 'was sent back', declined: 'you declined', cancelled: 'was taken back', failed: 'did not finish'};
function crewOfferRow(c, o, refresh){
  if (!o.open && Date.now() / 1000 - (o.at || 0) > 86400) return null;
  const host = (c.members || []).find(m => m.host) || {};
  const row = el('div', 'crew-row'); row.dataset.state = o.state; row.dataset.part = 'crew-offer'; row.id = 'crew-offer-' + o.step;
  const w = el('div', 'set-grow'), label = o.label || o.entry, name = o.entry_name || o.entry;
  const btns = [];
  const act = async (what, body, done) => {
    btns.forEach(b => { b.disabled = true; });
    const r = await post('/api/crews/c/' + c.id + '/offers/' + o.step + '/' + what, body).catch(err => reachError(err));
    btns.forEach(b => { b.disabled = false; });
    if (!r.ok) { announce(r.error || 'Not done.'); w.append(el('p', 's', r.error || '')); return; }
    announce(r.said ? sentence(r.said) : done); if (refresh) refresh();
  };
  const button = (text, id, cls, onclick) => { const b = el('button', cls, text); b.type = 'button'; b.id = id; b.onclick = onclick; btns.push(b); return b; };
  const decline = button('Decline', 'crew-offer-decline', 'ghost small', () => act('decline', {}, 'Declined.'));
  const accept = text => button(text, 'crew-offer-accept', 'primary small', () => {
    if (!o.confirm) { act('accept', {}, 'Started on your Haskap.'); return; }
    // A dual-use entry starts only on your own confirmation, never by your Crew work mode.
    const s = setPop('Run “' + label + '”?', {cls: 'crew-pop', part: 'crew-offer-confirm'});
    s.body.append(el('p', null, o.confirm));
    const [, ok] = crewFoot(s, 'Confirm and run'); ok.id = 'crew-offer-confirmed';
    ok.onclick = () => { s.close(); act('accept', {confirmed: true}, 'Started on your Haskap.'); };
  });
  if (o.state === 'asked') {
    w.append(el('p', null, (host.name || 'The host') + '’s Haskap asks yours to run “' + label + '”.'),
      el('p', 's', name + ' · on your connections, from a copy of the work. What it makes goes back to ' + (host.name || 'the host') + '.'));
    row.append(w, decline, accept('Accept')); return row;
  }
  if (o.state === 'needs_install') {
    // Its entry is not installed here: installing it is always your choice (or this crew's
    // plans install what they need, when you let them in Crew settings).
    w.append(el('p', null, '“' + label + '” needs ' + name + ' installed on your Haskap.'),
      el('p', 's', o.why && !/isn.t installed/.test(o.why) ? sentence(o.why) : 'Install it to run the step here, or decline and the crew’s rule decides who runs it.'));
    row.append(w, decline, button('Install and run', 'crew-offer-install', 'primary small', () => act('install', {}, 'Installing ' + name + '.')));
    return row;
  }
  if (o.state === 'installing') {
    w.append(el('p', null, 'Installing ' + name + ' for “' + label + '”…'), el('p', 's', 'It starts once ' + name + ' is installed.'));
    row.append(w, decline); return row;
  }
  if (o.state === 'blocked') {
    w.append(el('p', null, '“' + label + '” cannot start on your Haskap yet.'));
    if (o.why) w.append(el('p', 's', sentence(o.why)));
    row.append(w, decline, accept('Try again')); return row;
  }
  w.append(el('p', null, '“' + label + '” ' + (CREW_OFFER_WORDS[o.state] || o.state) + '.'));
  if (o.why) w.append(el('p', 's', o.why));
  row.append(w);
  if (o.run_id && ['running', 'starting', 'sending', 'sent', 'failed'].includes(o.state)) {
    // (Your run of it, on its page as any run of an entry: page/plan.js, "Open the run".)
    const a = el('a', 'small', 'Open its run'); a.href = '#entryrun/' + o.run_id;
    a.onclick = e => { e.preventDefault(); open('entryrun', o.run_id); }; row.append(a);
  }
  return row;
}

// On the host: a step of the plan's run that waits for its owner to start it (to install what
// it needs, sign in or accept it): until when, what the crew's rule then does, and Run it here
// or Give it to someone now.
const CREW_WAIT_WORDS = {not_sent: 'not offered yet (they cannot be reached, or paused)', offered: 'waits for them to accept it',
  needs_install: 'needs its entry installed there', installing: 'is installing what it needs', blocked: 'cannot start there yet', paused: 'waits: their steps are paused'};
function crewWaitRow(c, w0, refresh){
  const row = el('div', 'crew-row'); row.dataset.part = 'crew-wait'; row.id = 'crew-wait-' + w0.step; row.dataset.state = w0.state;
  const w = el('div', 'set-grow'), label = w0.label || w0.entry;
  const after = (c.rules_view || []).find(r => r.key === 'after_wait') || {};
  const afterSays = ((after.choices || []).find(x => x.key === after.value) || {}).says || '';
  w.append(el('p', null, '“' + label + '” on ' + (w0.owner.name || 'its owner') + '’s Haskap ' + (CREW_WAIT_WORDS[w0.state] || 'waits for them') + '.'));
  const until = w0.until ? new Date(w0.until * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}) : '';
  w.append(el('p', 's', (w0.words ? sentence(w0.words) + ' ' : '') + (until ? 'It waits until ' + until + '. ' + (afterSays ? 'Then ' + afterSays.charAt(0).toLowerCase() + afterSays.slice(1) : '') : '')));
  row.append(w);
  const act = async (path, body, done) => {
    row.querySelectorAll('button').forEach(b => { b.disabled = true; });
    const r = await post('/api/crews/c/' + c.id + '/steps/' + w0.step + '/' + path, body).catch(err => reachError(err));
    row.querySelectorAll('button').forEach(b => { b.disabled = false; });
    if (!r.ok) { announce(r.error || 'Not done.'); w.append(el('p', 's', r.error || '')); return; }
    announce(done); if (refresh) refresh();
  };
  const here = el('button', 'ghost small', 'Run it here'); here.type = 'button'; here.dataset.part = 'crew-wait-here';
  here.disabled = !w0.here; here.title = w0.here ? 'Run it on your Haskap now.' : (w0.entry + ' isn’t installed on your Haskap.');
  here.onclick = () => act('here', {}, 'It runs on your Haskap.');
  row.append(here);
  for (const o of (w0.others || []).filter(x => x.can).slice(0, 3)) {
    const g = el('button', 'ghost small', 'Give it to ' + o.name); g.type = 'button'; g.dataset.part = 'crew-wait-give'; g.dataset.to = o.id;
    g.onclick = () => act('give', {to: o.id}, 'Given to ' + o.name + '.');
    row.append(g);
  }
  return row;
}

// What npMessage needs for a teammate's message (someone else's, in the crew drawn now):
// {name, mark, tone}; null for anyone else's message (yours, Haskap's, an agent's).
function crewMate(m){
  if (!m || m.who !== 'person' || !m.from || !crewYou || m.from === crewYou) return null;
  return {name: m.name || 'Teammate', mark: crewInitials(m.name), tone: crewTone(m.from)};
}

// Save a copy, under a teammate's agent's message on your copy of their crew's conversation
// (one of the host's saved agents: "Ray's Reviewer"): it becomes an agent of yours, checked as
// any agent file is. Null for any other message.
function crewAgentCopy(m){
  if (!crewCtx || crewCtx.crew.host_is_you || !m || m.who !== 'guest' || !m.agent_name) return null;
  const row = crewCtx.guests.find(g => g.id === m.guest);
  if (!row || !row.agent_def) return null;
  const b = el('button', 'ghost small', 'Save a copy'); b.type = 'button'; b.dataset.part = 'crew-save-agent';
  b.title = 'Make a copy of ' + m.agent_name + ' one of your agents (Agents and workflows).';
  const cid = crewCtx.crew.id;
  b.onclick = async () => {
    b.disabled = true;
    const r = await post('/api/crews/c/' + cid + '/save-agent', {guest: m.guest}).catch(err => reachError(err));
    if (!r.ok) { b.disabled = false; announce(r.error || 'Not saved.'); return; }
    b.textContent = 'Saved as ' + r.agent.name; announce('Saved as ' + r.agent.name + ' in Agents and workflows.');
  };
  const wrap = el('div', 'crew-copy'); wrap.append(b); return wrap;
}

// Whether a crew conversation's view should be read again now and then (teammates speak).
function crewPolls(v){ return !!(v && v.crew_info && !v.crew_info.off && !v.crew_info.gone && v.crew_info.state === 'open'); }

// Bring people in: your people not in the crew yet, each with Bring in. For a conversation that
// is no crew's yet (c null): its name first, and the people chosen are brought in once it is one.
async function crewBring(cid, c, refresh){
  const s = setPop(c ? 'Bring people into ' + c.name : 'Make it a crew', {cls: 'crew-pop', part: 'crew-bring'});
  const d = await crewsLoad();
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert');
  const inCrew = new Set(((c || {}).members || []).map(m => m.id));
  const people = ((d || {}).people || []).filter(p => !inCrew.has(p.id));
  if (!d || !d.me || !d.me.on) {
    s.body.append(el('p', null, 'Turn Crews on first, in Settings, Crews.'));
    const go = el('button', 'primary', 'Open Settings, Crews'); go.type = 'button';
    go.onclick = () => { s.close(); goSection('crews'); }; s.foot.append(go); return;
  }
  let name = null;
  if (!c) {
    name = el('input'); name.type = 'text'; name.id = 'crew-new-name'; name.maxLength = 40;
    const t = document.getElementById('title'); name.value = ((t && t.textContent) || '').trim().slice(0, 40);
    s.body.append(el('p', null, 'You host it: this conversation stays on your Haskap, and each person’s steps run on theirs.'),
      field('crew-new-name', 'Crew name', name));
  }
  if (!people.length) {
    s.body.append(el('p', 'set-d', c ? 'Everyone you added is in this crew already.' : 'Add people in Settings, Crews first.'));
  }
  const picks = [];
  const list = el('ul', 'crew-members');
  for (const p of people) {
    const li = el('li'); const box = el('input'); box.type = 'checkbox'; box.id = 'crew-pick-' + p.id.slice(0, 12); box.value = p.id;
    const lab = el('label', 'n', p.name); lab.htmlFor = box.id;
    li.append(box, crewFace(p, true), lab); list.append(li); picks.push(box);
  }
  if (people.length) s.body.append(list);
  s.body.append(note);
  const [, go] = crewFoot(s, c ? 'Bring in' : 'Make it a crew'); go.id = 'crew-bring-go';
  go.onclick = async () => {
    const chosen = picks.filter(b => b.checked).map(b => b.value);
    if (c && !chosen.length) { note.replaceChildren(wzNote('err', 'Choose someone to bring in', '')); return; }
    go.disabled = true; note.replaceChildren();
    let crew = c;
    if (!crew) {
      const r = await post('/api/crews/start', {conversation: cid, name: name.value}).catch(err => reachError(err));
      if (!r.ok) { go.disabled = false; note.replaceChildren(wzNote('err', 'It is not a crew yet', r.error)); return; }
      crew = r.crew;
    }
    const failed = [];
    for (const pid of chosen) {
      const r = await post('/api/crews/c/' + crew.id + '/bring', {person: pid}).catch(err => reachError(err));
      if (!r.ok) failed.push((people.find(p => p.id === pid) || {}).name + ': ' + r.error);
    }
    go.disabled = false;
    crewsLoad();
    if (failed.length) { note.replaceChildren(wzNote('err', 'Not everyone was brought in', failed.join(' '))); if (refresh) refresh(); return; }
    s.close(); if (refresh) refresh();
  };
}

// Crew settings: the crew's rules (the lead changes them), who is in it, the lead and Hand
// over, pausing your steps (and everyone's, when the crew lets you), and Leave.
function crewSettings(c, refresh){
  const s = setPop(c.name + ' · Crew settings', {cls: 'crew-pop', part: 'crew-settings'});
  const lead = (c.members || []).find(m => m.lead) || {};
  const after = r => { if (r && r.crew) { c = {...c, ...r.crew}; } if (refresh) refresh(); };
  s.body.append(el('p', 'set-d', c.lead_is_you
    ? (c.host_is_you ? 'You started this crew, so it began with your defaults from Settings, Crews. ' : '') + 'Changes here are for ' + c.name + ' only. Everyone sees a note in the chat when one changes.'
    : 'Only the lead, ' + (lead.name || 'someone else') + ', changes these.'));
  const status = setStatus('crew-settings-status');
  const rules = el('div');
  for (const rule of c.rules_view || []) {
    const row = el('div', 'crew-rule'); const words = el('div', 'set-grow'), line = el('p', 'set-d');
    words.append(el('p', 'set-t', rule.name), line);
    const say = crewRuleLine(rule, line);
    const seg = crewSeg(rule.name, rule.choices, rule.value, async key => {
      status.textContent = '';
      const r = await post('/api/crews/c/' + c.id + '/rules', {changes: {[rule.key]: key}}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not changed.'; return false; }
      say(key); after(r); return true;
    }, !c.lead_is_you);
    seg.id = 'crew-rule-' + rule.key;
    row.append(words, seg); rules.append(row);
  }
  s.body.append(rules, status);
  // Who is in it.
  const ul = el('ul', 'crew-members'); ul.id = 'crew-members';
  for (const m of c.members || []) {
    const li = el('li'); const tags = [];
    if (m.you) tags.push('you'); if (m.lead) tags.push('lead'); if (m.host) tags.push('host');
    if (m.reachable === false) tags.push('not reachable now');
    li.append(crewFace(m, true), el('span', 'n', m.name));
    for (const t of tags) li.append(setTag(t));
    // The lead takes someone out (never the host, whose Haskap keeps the conversation).
    if (c.lead_is_you && c.state === 'open' && !m.you && !m.host) {
      const out = el('button', 'ghost small', 'Take out'); out.type = 'button';
      out.id = 'crew-remove-' + m.id.slice(0, 12); out.setAttribute('aria-label', 'Take ' + m.name + ' out of ' + c.name);
      out.onclick = () => crewRemoveMember(c, m, s, refresh);
      li.append(out);
    }
    ul.append(li);
  }
  s.body.append(el('p', 'set-t', 'People'), ul);
  // The lead, and handing it over.
  if (c.lead_is_you && (c.members || []).length > 1) {
    const sel = el('select'); sel.id = 'crew-lead-to'; sel.setAttribute('aria-label', 'Hand over the lead to');
    for (const m of c.members) if (!m.you) { const o = el('option', null, m.name); o.value = m.id; sel.append(o); }
    const hand = el('button', 'ghost small', 'Hand over'); hand.type = 'button'; hand.id = 'crew-lead-go';
    hand.onclick = async () => {
      hand.disabled = true; status.textContent = '';
      const r = await post('/api/crews/c/' + c.id + '/lead', {to: sel.value}).catch(err => reachError(err));
      hand.disabled = false;
      if (!r.ok) { status.textContent = r.error || 'The lead was not handed over.'; return; }
      s.close(); after(r); announce('The lead was handed over.');
    };
    const row = el('div', 'crew-rule'); const w = el('div', 'set-grow');
    w.append(el('p', 'set-t', 'Lead'), el('p', 'set-d', 'You. The lead changes these rules.'));
    const f = el('div', 'set-field'); f.append(sel, hand);
    row.append(w, f); s.body.append(row);
  }
  // Your Crew work mode here (a member's): how your Haskap takes the steps offered to it, held
  // to the crew's most automatic.
  if (!c.host_is_you) {
    const mr = el('div', 'crew-rule'); const mw = el('div', 'set-grow');
    const modeSays = Object.fromEntries((c.work_modes || []).map(m => [m.key, m.says]));
    const modeLine = setSays(modeSays, c.work_mode, 'Never past what this crew lets run without asking.');
    const ml = el('p', 'set-d'); ml.append(modeLine);
    mw.append(el('p', 'set-t', 'Your Crew work'), ml);
    const seg = crewSeg('Your Crew work', (c.work_modes || []).map(m => ({key: m.key, words: m.words})), c.work_mode, async key => {
      status.textContent = '';
      const r = await post('/api/crews/c/' + c.id + '/mode', {mode: key}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not changed.'; return false; }
      modeLine.say(key); after(r); return true;
    });
    for (const b of seg.children) { const m = (c.work_modes || []).find(x => x.key === b.dataset.value); if (m && !m.allowed) { b.disabled = true; b.title = 'Past what this crew lets run without asking'; } }
    seg.id = 'crew-mode';
    mr.append(mw, seg); s.body.append(mr);
    // Whether this crew's plans install the catalog entries your steps need without asking.
    const ir = el('div', 'crew-rule'); const iw = el('div', 'set-grow');
    const instLine = setSays({true: 'Catalog entries your steps need install from the Catalog without asking. A licence, a sign-in or a confirmation still asks you.',
      false: 'You are asked each time a step needs something installed.'}, !!c.auto_install);
    const il = el('p', 'set-d'); il.append(instLine);
    iw.append(el('p', 'set-t', 'Install what this crew’s steps need'), il);
    const isw = setSwitch(!!c.auto_install, 'Install what this crew’s steps need without asking', async on => {
      const r = await post('/api/crews/c/' + c.id + '/auto-install', {on}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not changed.'; return false; }
      instLine.say(on); after(r); return true;
    }, 'crew-auto-install');
    ir.append(iw, isw); s.body.append(ir);
  }
  // Pausing.
  const pause = c.pause || {all: false, people: []};
  const mineOn = (pause.people || []).includes(c.you);
  const pr = el('div', 'crew-rule'); const pw = el('div', 'set-grow');
  pw.append(el('p', 'set-t', 'Pause your steps'), el('p', 'set-d', 'Your Haskap takes no new step of this crew until you resume.'));
  const sw = setSwitch(mineOn, 'Pause your steps', async on => {
    const r = await post('/api/crews/c/' + c.id + '/pause', {scope: 'mine', on}).catch(err => reachError(err));
    if (!r.ok) { status.textContent = r.error || 'Not changed.'; return false; }
    after(r); return true;
  }, 'crew-pause-mine');
  pr.append(pw, sw); s.body.append(pr);
  if (c.may_pause_all) {
    const ar = el('div', 'crew-rule'); const aw = el('div', 'set-grow');
    aw.append(el('p', 'set-t', 'Pause all'), el('p', 'set-d', 'No one’s Haskap takes a new step of this crew until it is resumed.'));
    const asw = setSwitch(!!pause.all, 'Pause all', async on => {
      const r = await post('/api/crews/c/' + c.id + '/pause', {scope: 'all', on}).catch(err => reachError(err));
      if (!r.ok) { status.textContent = r.error || 'Not changed.'; return false; }
      after(r); return true;
    }, 'crew-pause-all');
    ar.append(aw, asw); s.body.append(ar);
  }
  // Leaving, or ending it (the host: the conversation is theirs).
  const done = el('button', 'primary', 'Done'); done.type = 'button'; done.id = 'crew-settings-done'; done.onclick = s.close;
  if (c.state === 'open' && !c.host_is_you) {
    const leave = el('button', 'ghost', 'Leave ' + c.name); leave.type = 'button'; leave.id = 'crew-leave';
    leave.onclick = () => crewLeave(c, s, refresh);
    s.foot.append(leave);
  } else if (c.state === 'open') {
    const end = el('button', 'ghost', 'End ' + c.name); end.type = 'button'; end.id = 'crew-end';
    end.onclick = () => crewEnd(c, s, refresh);
    s.foot.append(end);
  }
  s.foot.append(done);
}

function crewRemoveMember(c, m, parent, refresh){
  const s = setPop('Take ' + m.name + ' out of ' + c.name + '?', {cls: 'crew-pop', part: 'crew-remove'});
  s.body.append(el('p', null, m.name + ' stops getting its messages, and their steps in it go on as the crew’s rule for a step that waited too long says. Their copy of the conversation stays on their Haskap. Bring them in again any time.'));
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert'); s.body.append(note);
  const [, go] = crewFoot(s, 'Take out'); go.id = 'crew-remove-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const r = await post('/api/crews/c/' + c.id + '/remove', {person: m.id}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', m.name + ' is still in ' + c.name, r.error)); return; }
    s.close(); parent.close(); announce(m.name + ' is no longer in ' + c.name + '.'); if (refresh) refresh();
  };
}

function crewEnd(c, parent, refresh){
  const s = setPop('End ' + c.name + '?', {cls: 'crew-pop', part: 'crew-end'});
  s.body.append(el('p', null, 'Everyone’s copy says it ended, and the steps given to teammates come back: each runs on your Haskap when its entry is installed here, or ends. The conversation stays, yours alone again.'));
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert'); s.body.append(note);
  const [, go] = crewFoot(s, 'End it'); go.id = 'crew-end-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const r = await post('/api/crews/c/' + c.id + '/end', {}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', c.name + ' did not end', r.error)); return; }
    s.close(); parent.close(); announce(c.name + ' ended.'); if (refresh) refresh();
  };
}

function crewLeave(c, parent, refresh){
  const s = setPop('Leave ' + c.name + '?', {cls: 'crew-pop', part: 'crew-leave'});
  s.body.append(el('p', null, 'Your steps in it stop, and you stop getting its messages. Your copy of the conversation stays here.' + (c.lead_is_you ? ' The lead goes back to the host.' : '')));
  const note = el('div', 'wz-result'); note.setAttribute('role', 'alert'); s.body.append(note);
  const [, go] = crewFoot(s, 'Leave'); go.id = 'crew-leave-confirm';
  go.onclick = async () => {
    go.disabled = true;
    const r = await post('/api/crews/c/' + c.id + '/leave', {}).catch(err => reachError(err));
    go.disabled = false;
    if (!r.ok) { note.replaceChildren(wzNote('err', 'You are still in ' + c.name, r.error)); return; }
    s.close(); parent.close(); announce('You left ' + c.name + '.'); if (refresh) refresh();
  };
}

// The Crews entries of conversation cid's ⋯ menu: Crew settings and Bring people in for a crew's
// conversation, Make it a crew for a conversation of yours with Haskap, while Crews is on.
function crewMenuItems(cid){
  const d = crewsNow();
  if (!d || !d.me || !d.me.on || !/^planner-[0-9a-f]{16}$/.test(String(cid || ''))) return [];
  const c = (d.crews || []).find(x => x.conversation === cid);
  const refresh = () => { crewsLoad(); if (typeof npRefresh === 'function' && npRefresh) npRefresh(); };
  if (!c) return [{id: 'menu-crew-start', label: 'Make it a crew', run: () => crewBring(cid, null, refresh)}];
  const items = [{id: 'menu-crew-settings', label: 'Crew settings', run: () => crewSettings(c, refresh)}];
  if (c.may_add && c.state === 'open') items.unshift({id: 'menu-crew-bring', label: 'Bring people in', run: () => crewBring(cid, c, refresh)});
  return items;
}

// Your people for the chat box's @ list (page/composer.js), while Crews is on.
async function crewMentionPeople(){
  const d = crewsState || await crewsLoad();
  if (!d || !d.me || !d.me.on) return [];
  return (d.people || []).map(p => ({name: p.name, handle: String(p.name).trim().toLowerCase().split(/\s+/).join('-'),
    by: 'Your people', does: 'Brings ' + p.name + ' into this conversation', person: true}));
}
