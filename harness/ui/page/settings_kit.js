// harness/ui/page/settings_kit.js
// Purpose: The parts every Settings section is built from: a card (an optional heading and
//   sub-line, then rows), a row (title and one line under it on the left, its control on the
//   right), a switch that says On or Off beside it, an On | Off choice that says its state in words (setOnOff), a status dot, a small tag, a fold (a row with a chevron that opens to show
//   long content), a pop-up (the page's dialog, sheet(), with its title, a close button, Escape
//   and focus handled) and the chevron itself (New agent's ⌄ drawn pointing right when closed and
//   turned down when open). Also the one look of every <details> disclosure in the page: the
//   same chevron in place of the browser's filled triangle.
// Used by: index.html renderSettings and the Settings drawers (drawModelsSettings, drawAccess,
//   drawSystemSection, drawLookSettings), page/machines.js, page/memory.js,
//   page/voice_settings.js, page/running_settings.js, page/storage_settings.js,
//   page/system_settings.js, page/trash.js, page/projects.js.
//
// Every colour is one of the theme's tokens, so each theme and dark mode apply. Served after
// index.html's own script, so it uses the page's helpers (el, sheet).

const SETTINGS_KIT_CSS = `
.set-card{background:var(--raised);border:1px solid var(--line-soft);border-radius:min(16px,var(--r-cap));margin:0 0 14px;min-width:0}
.set-card>.set-hd{padding:16px 20px 4px;font-weight:600;font-size:15px;margin:0}
.set-card>.set-sub{padding:0 20px 10px;color:var(--dim);font-size:13px;margin:0}
.set-row,.set-fold{border-top:1px solid var(--line-soft)}
.set-card>.set-row:first-child,.set-card>.set-fold:first-child,.set-card>.set-hd+.set-row,.set-card>.set-sub+.set-row,
.set-card>.set-hd+.set-fold,.set-card>.set-sub+.set-fold,.set-card>.set-hd+.set-list>:first-child,
.set-card>.set-sub+.set-list>:first-child,.set-card>.set-list:first-child>:first-child{border-top:0}
.set-row{display:flex;align-items:center;gap:10px 14px;padding:13px 20px;flex-wrap:wrap;min-width:0}
.set-row:has(>.set-status:empty:only-child){display:none}
.set-card>.set-hd+div>.set-row:first-child,.set-card>div:first-child>.set-row:first-child{border-top:0}
.set-grow{flex:1 1 220px;min-width:0}
.set-t{font-weight:500;margin:0;overflow-wrap:anywhere}
.set-d{font-size:12.5px;color:var(--dim);font-weight:400;margin:2px 0 0;overflow-wrap:anywhere}
.set-d .link,.set-d a{font-size:inherit}
.set-dot{width:8px;height:8px;border-radius:min(50%,var(--r-cap));flex:none;background:var(--line)}
.set-dot.on{background:var(--st-completed)}.set-dot.warn{background:var(--st-warning)}.set-dot.bad{background:var(--st-failed)}
.set-tag{font-size:11.5px;color:var(--dim);border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:1px 8px;white-space:nowrap;font-weight:400;line-height:1.5}
.set-tag.ok{color:var(--st-completed);border-color:color-mix(in srgb,var(--st-completed) 40%,transparent)}
.set-tag.warn{color:var(--st-warning);border-color:color-mix(in srgb,var(--st-warning) 40%,transparent)}
.set-field{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.set-field input,.set-field select{min-height:34px;width:auto;font-size:13px;padding:0 10px}
.set-field input[type=number],.set-field input.set-num{width:76px}
.set-field .set-unit{font-size:12.5px;color:var(--dim)}
.set-row>select,.set-row>.set-select{width:auto;max-width:100%;min-height:34px;font-size:13px}
.set-status{font-size:12.5px;color:var(--dim);margin:0;flex-basis:100%;min-height:0}
.set-status:empty{display:none}
.set-row .problem,.set-fold-body .problem{flex-basis:100%;margin:0}
.set-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.set-links{display:flex;gap:14px;flex-wrap:wrap;align-items:center}
.set-link{border:0;background:none;color:var(--link);text-decoration:underline;text-underline-offset:3px;cursor:pointer;font-size:13px;padding:0;min-height:0;font-weight:500}
.set-link:hover:not(:disabled){background:none;color:var(--link)}
.set-link.bad{color:var(--st-failed)}
/* A switch whose name is its aria-label (the row's title says it), with its state in words
   beside it: On or Off, following aria-checked. */
button.set-sw{min-height:34px;padding:0 2px;flex:none;gap:8px}
button.set-sw .switch-label{display:none}
button.set-sw::after{content:${JSON.stringify(T('Off'))};font-size:13px;font-weight:600;color:var(--ink);min-width:2.2em;text-align:start}
button.set-sw[aria-checked=true]::after{content:${JSON.stringify(T('On'))}}
/* On | Off in words (setOnOff): the app's segmented control; the one in force is tinted and
   ringed in the accent, with a check before On, so it reads in every theme. */
.set-seg{display:inline-flex;flex:none;padding:2px;border-radius:min(9px,var(--r-cap));background:var(--panel);box-shadow:inset 0 0 0 1px var(--line-soft)}
.set-seg button{flex:none;min-height:30px;min-width:46px;margin:0;padding:0 11px;border:0;border-radius:min(7px,var(--r-cap));background:transparent;color:var(--dim);
  font:inherit;font-size:13px;font-weight:500;cursor:pointer;white-space:nowrap;transition:none}
.set-seg button:not([aria-pressed=true]):hover:not(:disabled){color:var(--ink);background:color-mix(in srgb,var(--ink) 6%,transparent)}
.set-seg button[aria-pressed=true],.set-seg button[aria-pressed=true]:hover:not(:disabled){background:color-mix(in srgb,var(--accent) 18%,var(--raised));color:var(--ink);font-weight:600;box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--accent) 70%,transparent);cursor:default}
.set-seg button:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.set-seg[data-busy="1"]{opacity:.7}
@media(forced-colors:active){.set-seg button[aria-pressed=true]{outline:2px solid Highlight}}
/* A fold: a row whose chevron opens long content under it. */
.set-fold-head{display:flex;align-items:center;justify-content:flex-end;gap:10px 12px;padding:13px 20px;flex-wrap:wrap;cursor:pointer;min-width:0}
.set-fold-toggle{display:flex;align-items:center;gap:10px;flex:1 1 200px;min-width:0;border:0;background:none;padding:0;min-height:0;text-align:start;font:inherit;color:inherit;font-weight:400;cursor:pointer;justify-content:flex-start}
.set-fold-toggle:hover:not(:disabled){background:none}
.set-fold-toggle .set-t{flex:1 1 auto}
/* A block of commands or a file in a Settings pop-up: it scrolls inside its own box (both ways),
   never widening the page. */
pre.code.set-code{white-space:pre;overflow:auto;max-width:100%;max-height:260px;margin:6px 0;padding:10px 12px;
  font-size:12.5px;line-height:1.5;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-box)}
.set-code-more>summary{cursor:pointer;color:var(--link);font-size:13px;margin-top:6px}
.set-pop .set-steps>li{min-width:0}
/* A connection's name with its state under it (Models): one column, the dot beside the name. */
.set-route-label{display:flex;flex-direction:column;flex:1 1 auto;min-width:0}
.set-route-label>.set-t{flex:none}
.set-route-why{display:block;margin:2px 0 0}
.set-route-why.warn{color:var(--st-warning)}
.set-fold-toggle:has(.set-route-why)>.set-dot{align-self:flex-start;margin-top:7px}
.set-fold-toggle:has(.set-route-why)>.ui-chev{align-self:flex-start;margin-top:4px}
/* Turned off with its own switch: its state on the switch's line (the row keeps its shape). */
.set-route-off{white-space:nowrap}
.set-fold-body{padding-block:0 16px;padding-inline:46px 20px;display:grid;gap:10px;font-size:13px;min-width:0}
.set-fold-body[hidden]{display:none}
.set-fold-body>*{margin:0;min-width:0}
/* The chevron: New agent's ⌄, pointing right while closed and turned down when open. */
.ui-chev{width:14px;height:14px;flex:none;color:var(--dim);fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;transition:transform .18s ease}
[aria-expanded=true]>.ui-chev,details[open]>summary>.ui-chev{transform:rotate(90deg)}
@media(prefers-reduced-motion:reduce){.ui-chev{transition:none}}
/* Every <details> in the page: the same chevron, no filled triangle. */
details>summary{list-style:none}
details>summary::-webkit-details-marker{display:none}
details>summary:not(:has(svg)):not(.no-chev)::before{content:"";display:inline-block;width:12px;height:12px;margin-inline-end:7px;vertical-align:-1px;flex:none;background:currentColor;opacity:.65;
  -webkit-mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M4.5 3l3 3-3 3' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center/contain no-repeat;
  mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 12 12'%3E%3Cpath d='M4.5 3l3 3-3 3' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center/contain no-repeat;
  transition:transform .18s ease}
details[open]>summary:not(:has(svg)):not(.no-chev)::before{transform:rotate(90deg)}
@media(prefers-reduced-motion:reduce){details>summary::before{transition:none}}
/* Right to left, a closed chevron points left (toward the inline end, mirrored by scale, which
   composes with the transform that turns it); open, it still turns down. */
[dir=rtl] .ui-chev,[dir=rtl] .cmp-mm-chev,[dir=rtl] details>summary:not(:has(svg)):not(.no-chev)::before{scale:-1 1}
.proj-toggle>.ui-chev{width:12px;height:12px}
@media(forced-colors:active){details>summary:not(:has(svg)):not(.no-chev)::before{background:CanvasText}}
/* A list in a fold: one line each, with its state on the right. */
.set-ask{display:flex;justify-content:space-between;align-items:center;gap:8px 12px;flex-wrap:wrap;border:1px solid var(--line);background:var(--panel);border-radius:min(12px,var(--r-cap));padding:10px 12px}
.set-ask b{font-weight:600}
/* A pop-up: the page's dialog with its title and a close button in one row. */
.modal.set-pop .sheet{width:min(560px,100%);max-height:86vh}
.modal.set-pop.set-wide .sheet{width:min(720px,100%)}
.set-pop-head{display:flex;align-items:center;gap:12px;padding:18px 22px 4px}
.modal.set-pop .set-pop-head h3{flex:1;min-width:0;margin:0;padding:0;border:0;font-size:18px;overflow-wrap:anywhere}
.set-x{width:34px;height:34px;min-height:34px;padding:0;border:0;background:none;border-radius:min(8px,var(--r-cap));display:grid;place-items:center;color:var(--dim);flex:none}
.set-x:hover:not(:disabled){background:var(--panel)}
.set-x svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round}
.modal.set-pop .sheet>.body{padding:8px 22px 18px;gap:14px;font-size:13.5px}
.modal.set-pop .sheet>.foot2:empty{display:none}
/* Facts as a CV's rows, as View details draws an agent: the name in a left column, its words
   beside it, a thin rule between rows. */
.set-facts{display:grid;grid-template-columns:minmax(96px,max-content) minmax(0,1fr);column-gap:0;margin:4px 0;font-size:13.5px;border-block:1px solid var(--line-soft)}
.set-facts>div{display:contents}
.set-facts dt,.set-facts dd{margin:0;padding:9px 0;border-top:1px solid var(--line-soft)}
.set-facts>div:first-child>dt,.set-facts>div:first-child>dd{border-top:0}
.set-facts dt{color:var(--dim);font-weight:500;padding-inline-end:18px}
.set-facts dd{text-align:start;overflow-wrap:anywhere;min-width:0}
@media (max-width:480px){.set-facts{grid-template-columns:minmax(0,1fr)}.set-facts dd{border-top:0;padding-top:0}}
.set-steps{margin:0;padding-inline-start:20px;display:grid;gap:6px}
.copy-icon{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;min-height:26px;min-width:26px;padding:0;font-size:0;vertical-align:middle;margin-inline-start:4px;border-radius:min(7px,var(--r-cap));color:var(--dim)}
.copy-icon:hover{color:var(--ink)}
.set-card>.set-steps{margin:0 20px 16px;padding-inline-start:26px;gap:10px;font-size:13.5px;min-width:0}
.set-card>.set-steps>li{min-width:0;overflow-wrap:anywhere}
.set-card>.set-steps .set-tag{margin-inline-end:6px}
.set-choice{display:flex;gap:8px;flex-wrap:wrap;border:0;margin:0;padding:0}
.set-choice legend{font-size:13px;font-weight:500;padding:0;margin-bottom:6px}
.set-choice label{border:1px solid var(--line);border-radius:min(10px,var(--r-cap));padding:7px 12px;cursor:pointer;font-size:13px;display:flex;gap:6px;align-items:center}
.set-choice label:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.set-choice input{width:auto;margin:0}
.set-label{display:grid;gap:5px;font-size:13px;font-weight:500}
.set-label .set-d{font-weight:400}
.set-mono{font-family:var(--mono);font-size:12.5px}
/* Models: a connected connection is a fold; one to connect is the inside of its pop-up. */
.proute.set-fold{display:block;padding:0;gap:0;border-top:1px solid var(--line-soft)}
.set-list>.proute.set-fold:first-child{border-top:0}
.proute[data-mode=connect]{border-top:0;padding-top:0}
.set-use{display:inline-flex;align-items:center;flex:none}
.set-use .switch-label{display:none}
.set-use button.switch{min-height:34px;padding:0 2px}
.set-use .problem{flex-basis:100%;font-size:12.5px}
.proute .usage-block{display:grid;gap:6px}
.proute .usage-block h5{display:none}
.proute .mstatus{list-style:none;margin:0;padding:0;border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));overflow:hidden}
.proute .mstatus>li{display:flex;justify-content:space-between;align-items:baseline;gap:4px 12px;padding:7px 12px;border-top:1px solid var(--line-soft);flex-wrap:wrap}
.proute .mstatus>li:first-child{border-top:0}
.proute .mstatus .mwhy{flex-basis:100%;font-size:12.5px}
.proute .models-box{display:grid;gap:8px}
.proute .pline{margin:0}
/* Voice & look: the theme tiles and their rows (page/appearance_studio.js) fill the card. */
.set-row.set-appearance{display:block;padding:16px 20px 18px}
/* Haskap's voice (page/voice_call.js's row): its name, the select and Listen on one line. */
#haskap-voice-row .vc-voice-row{gap:8px 12px}
#haskap-voice-row .vc-voice-row label{flex:1 1 160px;font-weight:500}
#haskap-voice-row .vc-voice-row select{width:auto;flex:0 1 260px;min-height:34px;font-size:13px}
#haskap-voice-row .vc-voice-row button{min-height:34px}
#haskap-voice-row .vc-voice-said{flex-basis:100%;font-size:12.5px;color:var(--dim)}
#haskap-voice-row .vc-voice-said:empty{display:none}
@media(max-width:620px){.set-fold-body{padding-inline-start:20px}.set-row,.set-fold-head{padding-inline-start:16px;padding-inline-end:16px}
  /* A connection's row keeps its tag and switch on its line; the key under the name is cut with an ellipsis. */
  .set-fold-head:has(.set-route-label){flex-wrap:nowrap}
  .set-fold-head:has(.set-route-label) .set-fold-toggle{flex:1 1 0}
  .set-route-label .set-t .set-mono{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;overflow-wrap:normal}
  /* Turned off: "Turned off." stands in its tag's place, so the name keeps its width and the row its shape. */
  .set-fold-head:has(.set-route-off) .set-tag{display:none}
  .set-card>.set-hd{padding-inline-start:16px;padding-inline-end:16px}.set-card>.set-sub{padding-inline-start:16px;padding-inline-end:16px}
  .set-row.set-appearance{padding:14px 16px 16px}
  .set-pop-head{padding:14px 16px 4px}.modal.set-pop .sheet>.body{padding:8px 16px 16px}.modal.set-pop{padding:12px}}
`;
(() => { const s = document.createElement('style'); s.id = 'settings-kit-css'; s.textContent = SETTINGS_KIT_CSS; document.head.append(s); })();

// Returns: a small icon button that copies text (a check mark for a moment once copied).
function copyIcon(text){
  const ns = 'http://www.w3.org/2000/svg';
  const icon = d => { const svg = document.createElementNS(ns, 'svg'); svg.setAttribute('viewBox', '0 0 16 16'); svg.setAttribute('width', '14'); svg.setAttribute('height', '14');
    svg.setAttribute('aria-hidden', 'true'); svg.style.cssText = 'width:14px;height:14px;flex:none;display:block'; const p = document.createElementNS(ns, 'path'); p.setAttribute('d', d); p.setAttribute('fill', 'none');
    p.setAttribute('stroke', 'currentColor'); p.setAttribute('stroke-width', '1.4'); p.setAttribute('stroke-linejoin', 'round'); svg.append(p); return svg; };
  const two = 'M5.5 5.5h7v7h-7z M3.5 10.5v-7h7', done = 'M3.5 8.5l3 3 6-7';
  const b = el('button', 'ghost small copy-icon'); b.type = 'button'; b.setAttribute('aria-label', T('Copy')); b.title = T('Copy');
  b.append(icon(two));
  b.onclick = async () => { try { await navigator.clipboard.writeText(text); b.replaceChildren(icon(done)); announce(T('Copied')); }
    catch (e) { announce(T('Select and copy')); } setTimeout(() => b.replaceChildren(icon(two)), 1500); };
  return b; }

// Returns: the chevron (an SVG pointing right; turned down by CSS when its button is expanded).
function uiChevron(){
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 12 12'); svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('class', 'ui-chev');
  const p = document.createElementNS(ns, 'path'); p.setAttribute('d', 'M4.5 3l3 3-3 3'); svg.append(p);
  return svg;
}

// Returns: a card (section.set-card) with heading `title` and line `sub` when given.
function setCard(title, sub, id){
  const c = el('section', 'set-card'); if (id) c.id = id; c.dataset.part = 'settings-card';
  if (title) { const h = el('h3', 'set-hd', title); if (id) { h.id = id + '-h'; c.setAttribute('aria-labelledby', h.id); } c.append(h); }
  if (sub) c.append(el('p', 'set-sub', sub));
  return c;
}

// Brings row box, which the address names, into the middle of the page with the focus on control()
// (asked then), once it is there: a page puts its rows in when the last of them has loaded, so it
// is waited for, up to 20 s. Returns nothing.
function setGoTo(box, control, until = Date.now() + 20000){
  setTimeout(() => {
    if (!box.isConnected) { if (Date.now() < until) setGoTo(box, control, until); return; }
    box.scrollIntoView({block: 'center'}); control().focus({preventScroll: true});
  }, 60);
}

// Returns: a row: title `title` with line `desc` (text or a node) under it, then `controls`.
function setRow(title, desc, ...controls){
  const r = el('div', 'set-row'); r.dataset.part = 'settings-row';
  if (title != null || desc != null) {
    const g = el('div', 'set-grow');
    if (title != null) g.append(typeof title === 'string' ? el('p', 'set-t', title) : title);
    if (desc != null && desc !== '') { const d = el('p', 'set-d'); d.append(desc); g.append(d); }
    r.append(g);
  }
  for (const c of controls) if (c) r.append(c);
  return r;
}

// A line that says what the choice in force does, for a row whose options behave differently
// (crew rules, switches whose On and Off do different things): ``says`` maps each choice's value
// (a switch's: true and false) to its sentence, and ``note`` follows whatever is chosen.
// Returns: the line (a span) with .say(value), called once the new choice is kept.
function setSays(says, value, note){
  const s = el('span'); s.dataset.part = 'settings-says';
  s.say = v => { s.textContent = [says[String(v)], note].filter(Boolean).join(' '); };
  s.say(value);
  return s;
}

// Returns: a status dot ('on', 'warn', 'bad' or '' for off).
function setDot(kind){ const d = el('span', 'set-dot' + (kind ? ' ' + kind : '')); d.setAttribute('aria-hidden', 'true'); return d; }

// Returns: a small tag ('ok' or 'warn' tone when given).
function setTag(text, tone, going){ const t = el('span', 'set-tag' + (tone ? ' ' + tone : '')); uiSay(t, text, going); t.dataset.part = 'settings-tag'; return uiInStep(t); }

// Returns: a link-styled button.
function setLink(text, cls){ const b = el('button', 'set-link' + (cls ? ' ' + cls : ''), text); b.type = 'button'; return b; }

// A switch (its name is `label`), on when `on`, that says its state in words beside it: On or
// Off (drawn by CSS from aria-checked, so it always matches). onChange(next) saves the change and
// resolves to true when it was kept; the switch is put back when it was not.
// Returns: the button (role switch, aria-checked).
function setSwitch(on, label, onChange, id){
  const b = el('button', 'switch set-sw'); b.type = 'button'; if (id) b.id = id;
  b.setAttribute('role', 'switch'); b.setAttribute('aria-checked', String(!!on)); b.setAttribute('aria-label', label);
  const track = el('span', 'switch-track'); track.setAttribute('aria-hidden', 'true'); track.append(el('span', 'switch-thumb'));
  b.append(track, el('span', 'switch-label', label));
  b.onclick = async e => {
    e.stopPropagation();
    if (b.disabled || !onChange) return;
    const next = b.getAttribute('aria-checked') !== 'true';
    b.disabled = true; b.setAttribute('aria-checked', String(next));
    let kept = false; try { kept = await onChange(next); } catch (_) { kept = false; }
    if (kept === false) b.setAttribute('aria-checked', String(!next));
    b.disabled = false;
  };
  return b;
}

// An On | Off choice that says its state in words: two buttons in a group named `label`, the one
// in force pressed (tinted and ringed in the theme's accent, as the app's other segmented
// controls). Each button's title says what choosing it does ("Turn memory off for
// demo-repository": opts.action(next) gives the words). onChange(next) saves the change and
// resolves to true when it was kept; the choice goes back when it was not. opts: {id, part,
// on: 'On', off: 'Off' (the words)}. Returns: the group, with .value() and .set(on).
function setOnOff(on, label, onChange, opts){
  const o = opts || {};
  const g = el('div', 'set-seg'); g.setAttribute('role', 'group'); g.setAttribute('aria-label', label);
  if (o.id) g.id = o.id; if (o.part) g.dataset.part = o.part;
  let now = !!on;
  const mk = (value, words) => {
    const b = el('button', null, words); b.type = 'button'; b.dataset.value = value ? 'on' : 'off';
    b.title = o.action ? o.action(value) : (value ? T('Turn on: {name}', {name: label}) : T('Turn off: {name}', {name: label}));
    b.onclick = async e => {
      e.stopPropagation();
      if (g.dataset.busy === '1' || value === now) return;
      const was = now; set(value); g.dataset.busy = '1';
      let kept = false; try { kept = await onChange(value); } catch (_) { kept = false; }
      if (kept === false) set(was);
      delete g.dataset.busy;
    };
    return b;
  };
  const yes = mk(true, o.on || T('On')), no = mk(false, o.off || T('Off'));
  const set = v => { now = !!v; g.dataset.on = now ? '1' : '0';
    yes.setAttribute('aria-pressed', String(now)); no.setAttribute('aria-pressed', String(!now)); };
  g.append(yes, no); set(now);
  g.value = () => now; g.set = set;
  return g;
}

// A fold: a row whose chevron button opens `body` under it. head holds the toggle's own words
// (`parts`, nodes put after the chevron) and `trailing` controls after it (a tag, a switch),
// which never toggle it. open: shown at first; onToggle(open) is told each change.
// Returns: {fold, head, body, toggle, set(open)}.
function setFold(parts, trailing, opts){
  const o = opts || {};
  const fold = el(o.tag || 'div', 'set-fold'); fold.dataset.part = 'settings-fold';
  const head = el('div', 'set-fold-head');
  const toggle = el('button', 'set-fold-toggle'); toggle.type = 'button';
  toggle.append(uiChevron(), ...parts);
  const body = el('div', 'set-fold-body'); body.dataset.part = 'settings-fold-body';
  const bid = (o.id || 'set-fold-' + (++setFoldSeq)) + '-body'; body.id = bid;
  toggle.setAttribute('aria-controls', bid);
  head.append(toggle, ...(trailing || []).filter(Boolean));
  const set = open => { body.hidden = !open; toggle.setAttribute('aria-expanded', String(!!open)); if (o.onToggle) o.onToggle(!!open); };
  toggle.onclick = e => { e.stopPropagation(); set(body.hidden); };
  // The rest of the head opens it too, except its own controls.
  head.onclick = e => { if (e.target.closest('button,a,input,select,textarea,label')) return; set(body.hidden); };
  body.hidden = !o.open; toggle.setAttribute('aria-expanded', String(!!o.open));
  fold.append(head, body);
  return {fold, head, body, toggle, set};
}
let setFoldSeq = 0;

// Returns: the close button's cross (an SVG).
function setCross(){
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 14 14'); svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS(ns, 'path'); p.setAttribute('d', 'M3 3l8 8M11 3l-8 8'); svg.append(p);
  return svg;
}

// A Settings pop-up: the page's dialog (sheet(): Escape and a click outside close it, Tab stays
// inside, focus goes back where it was) with its title and a close button in one row.
// opts.wide: a wider sheet (a memory file); opts.part: its data-part.
// Returns: sheet()'s {wrap, body, foot, close} plus x (the close button).
function setPop(title, opts){
  const o = opts || {};
  const s = sheet(title, 'set-pop' + (o.wide ? ' set-wide' : '') + (o.cls ? ' ' + o.cls : ''));
  const sh = s.wrap.querySelector('.sheet'); if (o.part) sh.dataset.part = o.part;
  const h = sh.querySelector('h3'), head = el('div', 'set-pop-head');
  h.replaceWith(head);
  const x = el('button', 'set-x'); x.type = 'button'; x.setAttribute('aria-label', T('Close')); x.dataset.part = 'pop-close';
  x.append(setCross()); x.onclick = s.close;
  head.append(h, x);
  return {...s, x};
}

// Returns: a facts box (dl.set-facts) of [name, value] pairs (a value may be a node).
function setFacts(pairs){
  const dl = el('dl', 'set-facts'); dl.dataset.part = 'facts';
  for (const [k, v] of pairs) { if (v == null || v === '') continue;
    const row = el('div'); const dd = el('dd'); dd.append(v); row.append(el('dt', null, k), dd); dl.append(row); }
  return dl;
}

// Returns: a numbered list of steps (each text or nodes).
function setSteps(items){
  const ol = el('ol', 'set-steps'); ol.dataset.part = 'steps';
  for (const x of items) { const li = el('li'); li.append(...(Array.isArray(x) ? x : [typeof x === 'string' ? setCode(x) : x]).flat()); ol.append(li); }
  return ol;
}

// Returns: text as a list of nodes with each SQL snippet (ATTACH '...' AS x (TYPE y), SELECT * FROM
// a.b;) in its own left-to-right <code dir="ltr">, so a right-to-left sentence cannot scramble it.
function setCode(text){
  const out = [];
  let at = 0;
  for (const m of String(text).matchAll(/ATTACH\s+'[^']*'(?:\s+AS\s+\w+(?:\s*\(TYPE\s+\w+\))?)?;?|SELECT\s+\*\s+FROM\s+[\w.]+(?:\.<table>)?;?/g)) {
    if (m.index > at) out.push(text.slice(at, m.index));
    const c = el('code', null, m[0]); c.dir = 'ltr'; out.push(c);
    at = m.index + m[0].length;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

// A setting saved: said in the Saved line (notifySaved, page/notifications.js), never beside its
// control, and its row's status line (setStatus) emptied, so only progress (Saving…) and what
// went wrong are said there.
function setSaved(status, text){ if (status) status.textContent = ''; notifySaved(text); }

// Returns: a status line (role status) for a row or a pop-up.
function setStatus(id){ const p = el('p', 'set-status'); p.setAttribute('role', 'status'); if (id) p.id = id; return p; }
