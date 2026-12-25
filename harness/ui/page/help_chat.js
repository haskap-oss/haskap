// harness/ui/page/help_chat.js
// Purpose: The help assistant: a "?" button in the lower corner across from the sidebar (above the
//   composer when it reaches under that corner) that opens a small chat panel. The person asks about Haskap; the assistant
//   (harness.haskap_agents.helper, GET/POST /api/help-chat, POST /api/help-chat/new) answers from
//   Haskap's docs, with the sections it used as links, and may propose a few fixed actions: open a
//   page of Settings or Help (Open), or switch light or dark (Confirm). The page does what is
//   confirmed; the assistant never does anything itself. Without a model connected it answers
//   with the matching doc sections only. The chat is kept (harness.haskap_agents.helper) until
//   New chat; the panel grows from the button and shrinks back into it.
// Used by: startApp in index.html (helpChatStart, once signed in).

const HELP_DOCS = 'https://github.com/haskap-oss/haskap/blob/main/';
// (Under menus, pop-ups and dialogs, z-index 40 and up, so none of them is ever covered by it.)
const HELP_CHAT_CSS = `
.help-fab{position:fixed;right:22px;bottom:calc(22px + var(--help-fab-up, 0px));z-index:28;width:44px;height:44px;min-height:44px;padding:0;
  border-radius:min(999px,var(--r-cap));border:1px solid var(--line);background:var(--raised);color:var(--ink);
  box-shadow:0 6px 18px rgba(0,0,0,.14);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;
  transition:transform .18s cubic-bezier(.2,.8,.2,1),box-shadow .18s ease,background .15s ease,bottom .2s ease}
.help-fab svg{width:20px;height:20px;display:block;flex:none}
.help-fab:hover{transform:translateY(-1px);box-shadow:0 8px 22px rgba(0,0,0,.18)}
.help-fab[hidden]{display:none}
/* On a phone the @ list and the approval pop-up, in the chat box's own layer, reach the button's corner. */
@media (max-width:760px){body:has(.cmp-mention,[data-part=composer-approval-menu]) .help-fab{visibility:hidden}}
.help-fab[aria-expanded=true]{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.help-fab:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.help-chat{position:fixed;right:22px;bottom:calc(78px + var(--help-fab-up, 0px));z-index:29;
  transform-origin:calc(100% - 22px) calc(100% + 34px);opacity:0;transform:translateY(10px) scale(.94);
  transition:opacity .16s ease,transform .22s cubic-bezier(.2,.8,.2,1);width:min(380px,calc(100vw - 24px));
  max-height:min(560px,calc(100vh - 120px - var(--help-fab-up, 0px)));display:flex;flex-direction:column;background:var(--raised);color:var(--ink);
  border:1px solid var(--line);border-radius:min(16px,var(--r-cap));box-shadow:0 12px 36px rgba(0,0,0,.18);overflow:hidden}
.help-chat[hidden]{display:none}
.help-chat.open{opacity:1;transform:none}
.help-chat-msg{animation:help-chat-in .2s ease both}
@keyframes help-chat-in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.help-chat-dots{display:inline-flex;gap:4px;align-items:center;height:16px}
.help-chat-dots i{width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.35;animation:help-chat-dot 1.1s infinite ease-in-out}
.help-chat-dots i:nth-child(2){animation-delay:.15s}.help-chat-dots i:nth-child(3){animation-delay:.3s}
@keyframes help-chat-dot{0%,80%,100%{opacity:.25;transform:none}40%{opacity:.9;transform:translateY(-3px)}}
@media (prefers-reduced-motion:reduce){.help-chat,.help-fab{transition:none}.help-chat-msg,.help-chat-dots i{animation:none}}
.help-chat-head{display:flex;align-items:center;gap:10px;padding:10px 12px 10px 16px;border-bottom:1px solid var(--line-soft)}
.help-chat-head .grow{flex:1}
.help-chat-list{flex:1;min-height:120px;overflow-y:auto;padding:12px 14px;display:flex;flex-direction:column;gap:10px}
.help-chat-intro{margin:0;color:var(--dim);font-size:13px}
.help-chat-try{align-self:flex-start;text-align:start;font-size:13px;padding:6px 10px;min-height:0;border-radius:min(999px,var(--r-cap))}
.help-chat-list.np-msgs{display:flex;flex-direction:column;gap:10px}
.help-chat-list>.np-msg{flex:none;font-size:13.5px;line-height:1.45;min-width:0;overflow-wrap:anywhere;word-break:break-word}
.help-chat-list>.np-msg[data-who=person]{align-self:flex-end;max-width:80%;white-space:pre-wrap}
.help-chat-list>.np-msg[data-who=planner]{align-self:flex-start;width:calc(100% - 40px);box-sizing:border-box}
.help-chat-foot{padding:10px 12px;border-top:1px solid var(--line-soft)}
.help-chat-composer{position:static;padding:0;margin:0;background:none;border:0;box-shadow:none;width:100%}
.help-chat-composer .inner{max-width:none;padding:0}
.help-chat-text{white-space:pre-wrap}
.help-chat-wait{color:var(--dim)}
.help-chat-sources{display:flex;flex-wrap:wrap;gap:4px 10px;margin-top:6px;font-size:12px}
.help-chat-action{display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap}
.help-chat-action button{min-height:28px;padding:0 10px;font-size:13px}
.help-chat-form{display:flex;gap:8px;align-items:flex-end;padding:10px 12px;border-top:1px solid var(--line-soft)}
.help-chat-form textarea{flex:1;resize:none;min-height:40px;max-height:120px;font:inherit;font-size:13.5px}
/* Across from the sidebar: a sidebar on the right (moved there, or a right-to-left language) puts
   Help in the lower left, so it never sits on the sidebar's own buttons. */
html[data-help-side=left] .help-fab,html[data-help-side=left] .help-chat{right:auto;left:22px}
html[data-help-side=left] .help-chat{transform-origin:22px calc(100% + 34px)}
@media (max-width:600px){.help-chat,html[data-help-side=left] .help-chat{right:12px;left:12px;width:auto}}
@media print{.help-fab,.help-chat{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'help-chat-css'; s.textContent = HELP_CHAT_CSS; document.head.append(s); })();
let helpChat = {open: false, busy: false, data: null, panel: null, fab: null};

// Returns: whether the person wants the Help button shown (Settings, Voice & look; this browser,
// on unless turned off).
function helpChatWanted(){ return store.get('help-button', '1') !== '0'; }

// Shows or hides the Help button (and closes the panel when hidden), and remembers it.
function helpChatShow(on){
  store.set('help-button', on ? '1' : '0');
  if (!helpChat.fab) { if (on) helpChatStart(); return; }
  if (!on && helpChat.open) helpChatToggle(false);
  helpChat.fab.hidden = !on;
}

// Puts the "?" button on the page (once) and keeps it clear of the composer; hidden while the
// person turned it off (helpChatShow).
function helpChatStart(){
  if (helpChat.fab) return;
  const fab = el('button', 'help-fab'); fab.type = 'button'; fab.id = 'help-fab';
  fab.setAttribute('aria-label', T('Ask for help')); fab.title = T('Ask for help'); fab.setAttribute('aria-expanded', 'false');
  // A question mark.
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
  for (const [tag, at] of [['path', {d: 'M8.6 8.4a3.5 3.5 0 1 1 4.9 3.2c-.95.42-1.5 1.15-1.5 2.15v.85', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round'}],
    ['circle', {cx: '12', cy: '18.6', r: '1.25', fill: 'currentColor'}]]) {
    const e = document.createElementNS(ns, tag); for (const k in at) e.setAttribute(k, at[k]); svg.append(e); }
  fab.append(svg);
  fab.onclick = () => helpChatToggle();
  fab.hidden = !helpChatWanted();
  document.body.append(fab);
  helpChat.fab = fab;
  // Up above the composer only when the composer reaches under the button's corner (a narrow
  // window); a wide window's composer stops short of it, so the button stays in the corner.
  const place = () => {
    const c = document.getElementById('composer'), inner = c && c.querySelector('.inner');
    const box = (inner || c) && (inner || c).getBoundingClientRect();
    // The corner across from the sidebar, wherever the sidebar is (moved in Look, or mirrored
    // by a right-to-left language); with no sidebar showing, the lower right.
    const side = document.querySelector('.app > .side'), sb = side && side.offsetParent !== null && side.getBoundingClientRect();
    const left = !!(sb && sb.width && sb.left + sb.width / 2 > window.innerWidth / 2);
    if ((document.documentElement.dataset.helpSide === 'left') !== left) {
      if (left) document.documentElement.dataset.helpSide = 'left'; else delete document.documentElement.dataset.helpSide;
    }
    const under = c && c.offsetParent !== null && box && box.bottom > window.innerHeight - 74 &&
      (left ? box.left < 74 : box.right > window.innerWidth - 74);
    const up = under ? Math.max(0, window.innerHeight - box.top - 10) : 0;
    document.documentElement.style.setProperty('--help-fab-up', up + 'px');
  };
  place();
  window.addEventListener('resize', place);
  window.addEventListener('hashchange', () => setTimeout(place, 50));
  const c = document.getElementById('composer');
  if (c && typeof ResizeObserver === 'function') new ResizeObserver(place).observe(c);
  setInterval(place, 1500);
}

// Opens or closes the panel (Escape closes it too, and gives focus back to the button).
function helpChatToggle(force){
  const open = force === undefined ? !helpChat.open : !!force;
  helpChat.open = open;
  helpChat.fab.setAttribute('aria-expanded', String(open));
  const p0 = helpChat.panel;
  if (!open) {
    helpChat.comp?.endVoice?.();
    if (p0) { p0.classList.remove('open');
      const gone = () => { if (!helpChat.open) p0.hidden = true; };
      if (matchMedia('(prefers-reduced-motion: reduce)').matches) gone(); else setTimeout(gone, 220); }
    helpChat.fab.focus(); return;
  }
  if (!helpChat.panel) helpChatBuild();
  const p = helpChat.panel;
  p.hidden = false;
  requestAnimationFrame(() => requestAnimationFrame(() => p.classList.add('open')));
  helpChatLoad();
  setTimeout(() => document.getElementById('help-chat-text')?.focus(), 30);
}

// Builds the panel: its head (title, New chat, close), the messages and the box to ask in.
function helpChatBuild(){
  const p = el('section', 'help-chat'); p.id = 'help-chat'; p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', T('Help'));
  const head = el('div', 'help-chat-head');
  head.append(el('strong', null, T('Help')));
  const fresh = el('button', 'link small', T('New chat')); fresh.type = 'button'; fresh.id = 'help-chat-new';
  fresh.onclick = async () => { const r = await post('/api/help-chat/new', {}).catch(() => null); if (r) { helpChat.data = r; helpChatDraw(); } };
  const close = el('button', 'ghost small', '×'); close.type = 'button'; close.setAttribute('aria-label', T('Close')); close.onclick = () => helpChatToggle(false);
  head.append(el('span', 'grow'), fresh, close);
  const list = el('div', 'help-chat-list np-msgs'); list.id = 'help-chat-list'; list.setAttribute('aria-live', 'polite');
  // The message box: the page's own composer (page/composer.js), as Describe a theme has it: its
  // voice (the round button talks while the box is empty, voice mode included) and its send
  // arrow; no call, no @ list, no model or approval chip.
  let foot, box, send;
  if (window.HaskapComposer) {
    const comp = window.HaskapComposer.create({placeholder: T('Ask about Haskap…'), label: T('Help'), onSend: t => helpChatAsk(t),
      model: null, call: null, approval: false, voice: true, mentions: () => Promise.resolve([])});
    comp.el.classList.add('help-chat-composer'); comp.el.dataset.part = 'help-chat-composer';
    box = comp.el.querySelector('textarea'); send = comp.el.querySelector('.send');
    helpChat.comp = comp; foot = el('div', 'help-chat-foot'); foot.append(comp.el);
  } else {
    foot = el('form', 'help-chat-form');
    box = el('textarea'); box.rows = 2; box.placeholder = T('Ask about Haskap…');
    box.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); foot.requestSubmit(); } };
    send = el('button', 'primary', T('Send')); send.type = 'submit';
    foot.append(box, send); foot.onsubmit = e => { e.preventDefault(); helpChatAsk(box.value); };
  }
  box.id = 'help-chat-text'; box.maxLength = 2000; box.setAttribute('aria-label', T('Ask about Haskap…')); send.id = 'help-chat-send';
  p.append(head, list, foot);
  p.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); helpChatToggle(false); } });
  document.body.append(p);
  helpChat.panel = p;
}

// Loads the chat so far (GET /api/help-chat) and draws it.
async function helpChatLoad(){
  try { helpChat.data = await api('/api/help-chat'); } catch (e) { helpChat.data = {messages: [], error: String(e)}; }
  helpChatDraw();
}

// Asks text (POST /api/help-chat): shown at once, then the answer when it comes.
async function helpChatAsk(text){
  const t = (text || '').trim();
  if (!t || helpChat.busy) return;
  if (helpChat.comp) helpChat.comp.clear(); else document.getElementById('help-chat-text').value = '';
  helpChat.busy = true; helpChat.comp?.setBusy(true);
  const d = helpChat.data || {messages: []};
  d.messages = [...(d.messages || []), {who: 'person', text: t}];
  helpChat.data = d; helpChatDraw();
  const r = await post('/api/help-chat', {text: t}).catch(e => ({error: String(e)}));
  helpChat.busy = false; helpChat.comp?.setBusy(false);
  if (r && r.messages) helpChat.data = r;
  else { d.messages.push({who: 'helper', text: (r && r.error) || T('That did not work.'), failed: true}); }
  helpChatDraw();
}

// Draws the messages: an empty chat's few example questions; each answer with its doc sections
// as links and its proposed actions as buttons; "Thinking…" while one is coming.
function helpChatDraw(){
  const list = document.getElementById('help-chat-list'); if (!list) return;
  const d = helpChat.data || {messages: []};
  list.replaceChildren();
  if (!(d.messages || []).length) {
    list.append(el('p', 'help-chat-intro', T('Ask anything about using Haskap. Answers come from Haskap’s own help, with links to it.')));
    // "What is a crew?" only while the Experiments are on: Help never offers a question about an
    // Experiment feature (Crews, voice calls) while they are off.
    const starters = [T('How do I open Haskap on my phone?'), T('How do I connect a model?')];
    if (typeof experimentsOn === 'function' && experimentsOn()) starters.push(T('What is a crew?'));
    for (const q of starters) {
      const b = el('button', 'help-chat-try', q); b.type = 'button'; b.onclick = () => helpChatAsk(q); list.append(b);
    }
    if (d.model && !d.model.ready) list.append(el('p', 'dim', T('No model is connected, so answers are the matching parts of the help.')));
  }
  // Each message drawn like a conversation with Haskap (page/new_planner.js np-msg), as Describe a
  // theme draws its own: Haskap's in its bubble, its logo beside it and its name inside; the
  // person's on the right.
  for (const m of d.messages || []) {
    const mine = m.who === 'person';
    const msg = el('div', 'np-msg help-chat-msg'); msg.dataset.part = 'help-chat-msg';
    if (mine) msg.dataset.who = 'person';
    else { msg.dataset.who = 'planner'; msg.dataset.logo = ''; msg.dataset.mark = ''; msg.append(el('div', 'np-who', 'Haskap')); }
    msg.append(el('div', 'help-chat-text', m.text || ''));
    if ((m.sources || []).length) {
      const src = el('div', 'help-chat-sources');
      for (const s of m.sources) {
        const a = el('a', null, s.title || s.href); a.href = HELP_DOCS + String(s.href || '').replace(/^\/+/, '');
        a.target = '_blank'; a.rel = 'noopener noreferrer'; src.append(a);
      }
      msg.append(src);
    }
    for (const act of m.actions || []) msg.append(helpChatAction(act));
    list.append(msg);
  }
  if (helpChat.busy) {
    const w = el('div', 'np-msg help-chat-msg help-chat-wait'); w.id = 'help-chat-wait';
    w.dataset.who = 'planner'; w.dataset.logo = ''; w.dataset.mark = ''; w.append(el('div', 'np-who', 'Haskap'));
    const dots = el('span', 'help-chat-dots'); dots.setAttribute('role', 'status'); dots.setAttribute('aria-label', T('Thinking…'));
    dots.append(el('i'), el('i'), el('i')); w.append(dots); list.append(w);
  }
  list.scrollTop = list.scrollHeight;
}

// Returns: the button for one proposed action: open:settings/<section> or open:help/<topic>
// (Open: goes there), theme:light|dark|system (Confirm: switches it). Anything else is not drawn.
function helpChatAction(act){
  const a = String(act.action || ''), label = act.label || '';
  const box = el('div', 'help-chat-action');
  let m = a.match(/^open:(settings|help)\/([a-z0-9-]+)$/);
  if (m) {
    const b = el('button', null, label || T('Open')); b.type = 'button';
    b.onclick = () => { location.hash = '#' + m[1] + '/' + m[2]; };
    box.append(b); return box;
  }
  m = a.match(/^theme:(light|dark|system)$/);
  if (m) {
    const mode = m[1];
    box.append(el('span', null, label + ' '));
    const b = el('button', 'primary', T('Confirm')); b.type = 'button';
    b.onclick = () => { if (typeof theme !== 'undefined') theme = mode; store.set('theme', mode); applyTheme(mode);
      b.disabled = true; b.textContent = T('Done'); };
    box.append(b); return box;
  }
  return el('span');
}
