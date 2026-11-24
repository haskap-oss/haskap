// harness/ui/page/chat_fade.js
// Purpose: The soft edges of a conversation with Haskap: where there is more of it above or below,
//   the top or bottom CHAT_FADE pixels of the scrolling chat fade out instead of being cut off in a
//   line under the header or over the message box. A mask on the scroller, never a strip painted
//   over it, so any background shows through and nothing is covered. None at the top when it is
//   scrolled to the very top, nor at the bottom when it is at the very bottom: each eases over its
//   first pixels of scrolling. A chat that grows while its bottom is in view (a reply streaming in)
//   shows the bottom edge only once it has stayed behind (CHAT_FADE_HOLD), and then eases it in, so
//   one that follows its bottom never flickers. What
//   stays put at the top (the run's strip, "In this chat" under it) comes to the chat's very top edge:
//   its own rounded shape is kept whole, nothing of what scrolls shows above, beside or around it, and
//   the fade starts under it. The scrollbar, and a control with the keyboard's focus ring, are kept
//   solid too. Off while a graph
//   is full screen or its details cover the page, in print, forced colours and higher contrast.
// Used by: index.html (render: chatFade, on for a conversation with Haskap, off everywhere else).

const CHAT_FADE = 24;
// How long the chat must stay behind its growing bottom before that edge shows, in milliseconds, and
// how much of it comes each frame from then.
const CHAT_FADE_HOLD = 160, CHAT_FADE_STEP = .1;
// Between the run's strip and "In this chat" under it, and over how much scrolling the fade's start
// moves down to under one of them once it stays put (less than the room there is below them).
const CHAT_FADE_GAP = 6, CHAT_FADE_OVER = 14;
// The mask's layers: the scrollbar's column, a focused control's rows, then for each of the two strips
// its rounded shape (the rows between its corners, the columns between them, and the four corners), then
// the edges. Each is [image, size, position].
function chatFadeLayers(){
  const solid = 'linear-gradient(#000,#000)', out = [[solid, 'var(--cf-bar,0px) 100%', '100% 0'], [solid, '100% var(--cf-fh,0px)', '0 var(--cf-fy,0px)']];
  for (const i of [1, 2]) {
    const v = k => `var(--cf-${i + k},0px)`, x = v('x'), y = v('y'), w = v('w'), h = v('h'), r = v('r');
    out.push([solid, `${w} calc(${h} - 2*${r})`, `${x} calc(${y} + ${r})`], [solid, `calc(${w} - 2*${r}) ${h}`, `calc(${x} + ${r}) ${y}`]);
    const disc = `radial-gradient(circle,#000 calc(${r} - 1px),transparent ${r})`;
    for (const cx of [x, `calc(${x} + ${w} - 2*${r})`]) for (const cy of [y, `calc(${y} + ${h} - 2*${r})`]) out.push([disc, `calc(2*${r}) calc(2*${r})`, `${cx} ${cy}`]);
  }
  const f = CHAT_FADE, at = px => `calc(var(--cf-y,0px) + ${px}px)`, up = px => `calc(100% - ${px}px)`, a = (k, n) => `rgb(0 0 0/calc(1 - var(${k})*${n}))`;
  out.push([`linear-gradient(${a('--cf', 1)} 0 ${at(0)},${a('--cf', .4)} ${at(f / 2)},#000 ${at(f)},#000 ${up(f)},${a('--cf-b', .4)} ${up(f / 2)},${a('--cf-b', 1)})`, '100% 100%', '0 0']);
  return out;
}
const CHAT_FADE_CSS = `
@property --cf{syntax:'<number>';inherits:false;initial-value:0}
@property --cf-b{syntax:'<number>';inherits:false;initial-value:0}
@media screen and (forced-colors:none) and (not (prefers-contrast:more)){
#chat[data-fade]:not(:has(.g-host.g-full)){${['', '-webkit-'].map(pre => ['image', 'size', 'position'].map((k, n) => pre + 'mask-' + k + ':' + chatFadeLayers().map(l => l[n]).join(',') + ';').join('') + pre + 'mask-repeat:no-repeat;').join('')}}
}
/* (A graph's details are a sheet fixed to the window there.) */
@media (max-width:640px){#chat[data-fade]:has(.g-panel:not([hidden])){-webkit-mask-image:none!important;mask-image:none!important}}
/* What stays put: at the chat's own top edge, not its padding below it. */
[data-part=agent-conversation] > .cr-strip{top:calc(-1*var(--cf-pad,0px))}
[data-part=agent-conversation] .np-here{top:calc(var(--cf-here,0px) - var(--cf-pad,0px))}
`;
(() => { const s = document.createElement('style'); s.id = 'chat-fade-css'; s.textContent = CHAT_FADE_CSS; document.head.append(s); })();

// How much of the bottom edge shows with rest pixels of the chat below what is in view, scrolled to
// top, at time now: what the distance says when the person scrolled up to it or it got less; when
// the chat grew (or the room for it shrank) instead, after a while and step by step.
function chatFadeLow(rest, top, now){
  const n = chatFadeNow, want = Math.max(0, Math.min(1, (rest - 1) / CHAT_FADE)), up = top < n.top - .5;
  n.top = top;
  if (want <= n.low || up || n.first) { n.since = 0; n.low = want; }
  else {
    if (!n.since) n.since = now;
    if (now - n.since >= CHAT_FADE_HOLD) n.low = Math.min(want, n.low + CHAT_FADE_STEP);
    if (n.low < want) chatFadeSoon(); else n.since = 0;
  }
  n.first = false;
  return n.low;
}

// The fade's state: whether it is on, whether an update waits for the next frame, the properties set.
const chatFadeNow = {on: false, queued: false, set: new Map(), watch: null,
  // Of the bottom edge: how much shows, where the chat was scrolled, since when it has been behind.
  low: 0, top: 0, since: 0};

// Sets custom property k of the chat to v when that changes it.
function chatFadeSet(chat, k, v){
  if (chatFadeNow.set.get(k) === v) return;
  chatFadeNow.set.set(k, v); chat.style.setProperty(k, v);
}

// What stays put at the chat's top: [the run's strip, "In this chat"], each {e, at (where it stays, from
// the chat's top), past (how far it was scrolled past that, negative while it has not come there)} or null.
// "In this chat" stays under the strip when both are there.
function chatFadeStrips(chat){
  const strip = chat.querySelector('[data-part=agent-conversation] > .cr-strip:not([hidden])'), now = chat.querySelector('.np-here'),
    // (On a phone "In this chat" scrolls with the messages.)
    here = now && getComputedStyle(now).position === 'sticky' ? now : null;
  const high = strip ? strip.offsetHeight : 0, below = high ? high + CHAT_FADE_GAP : 0, top = chat.getBoundingClientRect().top;
  if (here) chatFadeSet(chat, '--cf-here', below + 'px');
  // Where each would be without staying put: after what comes before it, or at its parent's top.
  const own = e => { const p = e.previousElementSibling; return p && p.offsetHeight ? p.getBoundingClientRect().bottom + (parseFloat(getComputedStyle(e.parentNode).rowGap) || 0) : e.parentNode.getBoundingClientRect().top; };
  return [high ? {e: strip, at: 0, past: top - own(strip)} : null, here && here.offsetHeight ? {e: here, at: below, past: top + below - own(here)} : null];
}

// Brings both edges up to where the chat is scrolled and what stays put at its top.
function chatFadeDraw(now = performance.now()){
  chatFadeNow.queued = false;
  const chat = document.getElementById('chat');
  if (!chat || !chatFadeNow.on) return;
  const pad = parseFloat(getComputedStyle(chat).paddingTop) || 0;
  chatFadeSet(chat, '--cf-pad', pad + 'px');
  const strips = chatFadeStrips(chat);
  const top = chat.scrollTop, f = Math.max(0, Math.min(1, top / CHAT_FADE)), b = chatFadeLow(chat.scrollHeight - chat.clientHeight - top, top, now);
  if (!f && !b) { delete chat.dataset.fade; return; }
  const r = chat.getBoundingClientRect(), px = n => Math.round(n * 100) / 100 + 'px';
  // The strips' own shapes, whole; the fade starts under those that stay put now.
  let y = 0;
  strips.forEach((k, i) => {
    const q = k && k.e.getBoundingClientRect(), near = !!q && q.top - r.top < pad + k.at + 1 + CHAT_FADE && q.bottom > r.top;
    const rad = near ? Math.min(parseFloat(getComputedStyle(k.e).borderTopLeftRadius) || 0, q.height / 2) : 0;
    const set = {x: near ? q.left - r.left : 0, y: near ? q.top - r.top : 0, w: near ? q.width : 0, h: near ? q.height : 0, r: rad};
    for (const n of Object.keys(set)) chatFadeSet(chat, '--cf-' + (i + 1) + n, px(set[n]));
    if (near) y += (q.bottom - r.top - y) * Math.max(0, Math.min(1, k.past / CHAT_FADE_OVER));
  });
  chatFadeSet(chat, '--cf-y', px(y));
  // A control with a focus ring near either edge, whole (not its rows behind a strip).
  const a = document.activeElement, focus = a && a !== chat && chat.contains(a) && a.matches(':focus-visible')
    && !strips.some(k => k && k.e.contains(a)) ? a.getBoundingClientRect() : null;
  const fy = focus ? Math.max(y, focus.top - r.top - 8) : 0, fh = focus ? focus.bottom - r.top + 8 - fy : 0;
  const ring = fh > 0 && fy < r.height && (fy < y + CHAT_FADE + 8 || r.bottom - focus.bottom < CHAT_FADE + 8);
  chatFadeSet(chat, '--cf-fy', px(ring ? fy : 0)); chatFadeSet(chat, '--cf-fh', px(ring ? fh : 0));
  chatFadeSet(chat, '--cf-bar', (chat.offsetWidth - chat.clientWidth) + 'px');
  chatFadeSet(chat, '--cf', String(Math.round(f * 100) / 100));
  chatFadeSet(chat, '--cf-b', String(Math.round(b * 100) / 100));
  if (!('fade' in chat.dataset)) chat.dataset.fade = '';
}
// Asks for that on the next frame, once.
function chatFadeSoon(){ if (chatFadeNow.on && !chatFadeNow.queued) { chatFadeNow.queued = true; requestAnimationFrame(chatFadeDraw); } }

// Turns the fade on (a conversation with Haskap is open) or off.
function chatFade(on){
  const chat = document.getElementById('chat'), thread = document.getElementById('thread'), n = chatFadeNow;
  if (!chat || n.on === !!on) { if (on) chatFadeSoon(); return; }
  n.on = !!on; n.first = true; n.low = n.since = 0;
  const way = n.on ? 'addEventListener' : 'removeEventListener';
  chat[way]('scroll', chatFadeSoon, {passive: true});
  for (const k of ['focusin', 'focusout']) chat[way](k, chatFadeSoon);
  if (n.watch) { n.watch.disconnect(); n.watch = null; }
  if (!n.on) { delete chat.dataset.fade; for (const k of n.set.keys()) chat.style.removeProperty(k); n.set.clear(); return; }
  // (What grows, folds or goes, the strip included, changes the thread's height, and the message box,
  // a panel or the window the chat's: seen before that is painted.)
  if (window.ResizeObserver && thread) { n.watch = new ResizeObserver(() => chatFadeDraw()); n.watch.observe(thread); n.watch.observe(chat); }
  chatFadeSoon();
}
