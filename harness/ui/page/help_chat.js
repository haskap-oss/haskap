// harness/ui/page/help_chat.js
// Purpose: The help assistant: a "?" button in the lower right of every page (above the composer
//   when there is one) that opens a small chat panel. The person asks about Haskap; the assistant
//   (harness.haskap_agents.helper, GET/POST /api/help-chat, POST /api/help-chat/new) answers from
//   Haskap's docs, with the sections it used as links, and may propose a few fixed actions: open a
//   page of Settings or Help (Open), or switch light or dark (Confirm). The page does what is
//   confirmed; the assistant never does anything itself. Without a model connected it answers
//   with the matching doc sections only.
// Used by: startApp in index.html (helpChatStart, once signed in).

const HELP_DOCS = 'https://github.com/haskap-oss/haskap/blob/main/';
const HELP_CHAT_CSS = `
.help-fab{position:fixed;right:20px;bottom:calc(20px + var(--help-fab-up, 0px));z-index:60;width:42px;height:42px;min-height:42px;padding:0;
  border-radius:min(999px,var(--r-cap));border:1px solid var(--line);background:var(--raised);color:var(--ink);font-size:18px;font-weight:600;
  box-shadow:0 4px 14px rgba(0,0,0,.12);display:inline-flex;align-items:center;justify-content:center;cursor:pointer}
.help-fab:hover{background:var(--line-soft)}
.help-fab[aria-expanded=true]{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.help-fab:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.help-chat{position:fixed;right:20px;bottom:calc(72px + var(--help-fab-up, 0px));z-index:61;width:min(380px,calc(100vw - 24px));
  max-height:min(560px,calc(100vh - 120px - var(--help-fab-up, 0px)));display:flex;flex-direction:column;background:var(--raised);color:var(--ink);
  border:1px solid var(--line);border-radius:min(16px,var(--r-cap));box-shadow:0 12px 36px rgba(0,0,0,.18);overflow:hidden}
.help-chat[hidden]{display:none}
.help-chat-head{display:flex;align-items:center;gap:10px;padding:10px 12px 10px 16px;border-bottom:1px solid var(--line-soft)}
.help-chat-head .grow{flex:1}
.help-chat-list{flex:1;min-height:120px;overflow-y:auto;padding:12px 14px;display:flex;flex-direction:column;gap:10px}
.help-chat-intro{margin:0;color:var(--dim);font-size:13px}
.help-chat-try{align-self:flex-start;text-align:start;font-size:13px;padding:6px 10px;min-height:0;border-radius:min(999px,var(--r-cap))}
.help-chat-msg{max-width:88%;font-size:13.5px;line-height:1.45;padding:8px 11px;border-radius:min(12px,var(--r-cap));overflow-wrap:anywhere}
.help-chat-msg.mine{align-self:flex-end;background:var(--accent);color:var(--on-accent)}
.help-chat-msg.theirs{align-self:flex-start;background:var(--line-soft)}
.help-chat-text{white-space:pre-wrap}
.help-chat-wait{color:var(--dim)}
.help-chat-sources{display:flex;flex-wrap:wrap;gap:4px 10px;margin-top:6px;font-size:12px}
.help-chat-action{display:flex;align-items:center;gap:8px;margin-top:8px;flex-wrap:wrap}
.help-chat-action button{min-height:28px;padding:0 10px;font-size:13px}
.help-chat-form{display:flex;gap:8px;align-items:flex-end;padding:10px 12px;border-top:1px solid var(--line-soft)}
.help-chat-form textarea{flex:1;resize:none;min-height:40px;max-height:120px;font:inherit;font-size:13.5px}
@media (max-width:600px){.help-chat{right:12px;left:12px;width:auto}}
@media print{.help-fab,.help-chat{display:none}}
`;
(() => { const s = document.createElement('style'); s.id = 'help-chat-css'; s.textContent = HELP_CHAT_CSS; document.head.append(s); })();
let helpChat = {open: false, busy: false, data: null, panel: null, fab: null};

// Puts the "?" button on the page (once) and keeps it clear of the composer.
function helpChatStart(){
  if (helpChat.fab) return;
  const fab = el('button', 'help-fab'); fab.type = 'button'; fab.id = 'help-fab';
  fab.setAttribute('aria-label', T('Ask for help')); fab.title = T('Ask for help'); fab.setAttribute('aria-expanded', 'false');
  fab.append(el('span', null, '?'));
  fab.onclick = () => helpChatToggle();
  document.body.append(fab);
  helpChat.fab = fab;
  const place = () => {
    const c = document.getElementById('composer');
    const up = c && c.offsetParent !== null ? c.getBoundingClientRect().height + 12 : 0;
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
  if (!open) { if (helpChat.panel) helpChat.panel.hidden = true; helpChat.fab.focus(); return; }
  if (!helpChat.panel) helpChatBuild();
  helpChat.panel.hidden = false;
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
  const list = el('div', 'help-chat-list'); list.id = 'help-chat-list'; list.setAttribute('aria-live', 'polite');
  const form = el('form', 'help-chat-form');
  const box = el('textarea'); box.id = 'help-chat-text'; box.rows = 2; box.maxLength = 2000;
  box.placeholder = T('Ask about Haskap…'); box.setAttribute('aria-label', T('Ask about Haskap…'));
  box.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } };
  const send = el('button', 'primary', T('Send')); send.type = 'submit'; send.id = 'help-chat-send';
  form.append(box, send);
  form.onsubmit = e => { e.preventDefault(); helpChatAsk(box.value); };
  p.append(head, list, form);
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
  const box = document.getElementById('help-chat-text'); box.value = '';
  helpChat.busy = true;
  const d = helpChat.data || {messages: []};
  d.messages = [...(d.messages || []), {who: 'person', text: t}];
  helpChat.data = d; helpChatDraw();
  const r = await post('/api/help-chat', {text: t}).catch(e => ({error: String(e)}));
  helpChat.busy = false;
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
    for (const q of [T('How do I open Haskap on my phone?'), T('How do I connect a model?'), T('What is a crew?')]) {
      const b = el('button', 'help-chat-try', q); b.type = 'button'; b.onclick = () => helpChatAsk(q); list.append(b);
    }
    if (d.model && !d.model.ready) list.append(el('p', 'dim', T('No model is connected, so answers are the matching parts of the help.')));
  }
  for (const m of d.messages || []) {
    const mine = m.who === 'person';
    const msg = el('div', 'help-chat-msg ' + (mine ? 'mine' : 'theirs')); msg.dataset.part = 'help-chat-msg';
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
  if (helpChat.busy) { const w = el('div', 'help-chat-msg theirs help-chat-wait', T('Thinking…')); w.id = 'help-chat-wait'; list.append(w); }
  const send = document.getElementById('help-chat-send'); if (send) send.disabled = helpChat.busy;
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
