// harness/ui/page/00_menu_motion.js
// Purpose: How every small menu opens and closes, in one place: the composer's approval and model
//   pop-ups and its @ list (page/composer.js), the page's popovers and ⋯ menus (index.html
//   popover, actionMenu), New agent ▾ (page/myagents.js), the run page's "Show: … ▾" menus
//   (page/entry_run.js), the sidebar's conversation menu (page/trash.js) and the header's Hidden
//   sections menu (page/appearance_studio.js). A menu fades in with a small rise (or drop) and
//   scale from the side of the control that opened it (about 150ms, ease-out); it closes with a
//   quicker fade (about 100ms) and is removed only then. With reduced motion (index.html stills
//   every transition) or a menu not drawn, it opens and is removed at once. Opacity and transform
//   only: nothing moves the layout. Rows ease into their highlight (80ms), ticks fade in, and the
//   chips that open the menus give a little when pressed. The large centred sheets and the page
//   loader are not menus and are not touched here.
// Used by: the files above. Sorts before them (00_) so it is there when they draw.
//
// API (globals):
//   uiMenuOpen(el, anchor, opts?) -> el   el is on the page and placed: it is shown with the open
//     motion. anchor is the control that opened it; its side picks where the motion comes from
//     (opts.from 'top'|'bottom' and opts.side 'left'|'center'|'right' say it instead; a named side
//     is the left-to-right page's and is mirrored when the page is right to left). A menu of
//     the same anchor still closing is removed first: never two from one control. An el still
//     closing is opened again where it is.
//   uiMenuClose(el, opts?) -> void        el closes with the close motion, then is removed (or
//     opts.done() is called instead, for a menu that stays, such as a <details>' own); opts.now
//     removes it at once. It takes no clicks and no focus while it closes. Closing twice is once.
//   uiMenuRepeat(event) -> bool           true for the second click of a double-click on a chip:
//     the chip keeps its menu open instead of closing it again.
// The state is el.dataset.uiMenu: 'opening', 'open' (at rest), 'closing'; gone once removed.

(() => {
  const CSS = `
.ui-menu-in{transition:opacity .15s cubic-bezier(0,0,.2,1),transform .15s cubic-bezier(0,0,.2,1);transform-origin:var(--ui-menu-origin,center top)}
.ui-menu-from{opacity:0;transform:translateY(var(--ui-menu-dy,-5px)) scale(.98)}
.ui-menu-out{opacity:0;transform:translateY(calc(var(--ui-menu-dy,-5px) * .4)) scale(.99);transform-origin:var(--ui-menu-origin,center top);
  transition:opacity .1s cubic-bezier(.4,0,1,1),transform .1s cubic-bezier(.4,0,1,1);pointer-events:none}
@media (prefers-reduced-motion:reduce){.ui-menu-from,.ui-menu-out{transform:none}}
/* Rows ease into their hover and selected highlight; the tick fades in. */
.cmp-apm-opt,.cmp-mention-opt,.cmp-mm-opt,.menu-item,.aw-menu button,.er-dd-opt,.as-visibility-menu button{
  transition:background-color 80ms ease-out,box-shadow 80ms ease-out,color 80ms ease-out}
.cmp-apm-opt .cmp-apm-tick,.cmp-mm-opt .cmp-mm-tick{opacity:0;transition:opacity .12s ease-out,visibility 0s linear .12s}
.cmp-apm-opt[aria-selected=true] .cmp-apm-tick,.cmp-mm-opt[aria-selected=true] .cmp-mm-tick{opacity:1;transition:opacity .12s ease-out,visibility 0s}
/* The chips that open a menu give a little when pressed. */
.box-bar .cmp-approval,.box-bar .cmp-model,.aw-split > button,.er-dd > summary{
  transition:background .16s ease-out,border-color .16s ease-out,box-shadow .16s ease-out,transform 80ms ease-out}
.box-bar .cmp-approval:active,.box-bar .cmp-model:active,.aw-split > button:active:not(:disabled),.er-dd > summary:active{transform:scale(.97)}
`;
  const style = document.createElement('style'); style.id = 'ui-menu-css'; style.textContent = CSS; document.head.append(style);

  const waits = new WeakMap();      // el -> its motion's end {t, on}
  const closing = new WeakMap();    // anchor -> its menu still closing
  const anchors = new WeakMap();    // el -> the anchor it opened from
  const dones = new WeakMap();      // el -> what its close does at the end

  // Stops waiting for el's motion.
  function settle(el) {
    const w = waits.get(el); if (!w) return;
    clearTimeout(w.t); waits.delete(el);
  }
  // Calls fn once el's own motion has ended: at once when there is none (reduced motion, or el not
  // drawn). Its transitions' own end is waited for, so a slowed-down page (DevTools) is followed;
  // a motion that stops moving (a page that draws no frames) is taken as ended.
  function after(el, fn) {
    settle(el);
    const moving = el.isConnected && el.getClientRects().length && el.getAnimations
      ? el.getAnimations().filter(a => a.playState !== 'finished') : [];
    if (!moving.length) { fn(); return; }
    const w = {};
    const end = () => { if (waits.get(el) !== w) return; settle(el); fn(); };
    waits.set(el, w);
    Promise.all(moving.map(a => a.finished)).then(end, end);
    const watch = last => { w.t = setTimeout(() => {
      const now = moving.map(a => a.currentTime);
      if (now.every((x, i) => x === last[i])) end(); else watch(now);
    }, 400); };
    watch(moving.map(a => a.currentTime));
  }
  // Where the motion comes from: the side of el nearest anchor.
  function aim(el, anchor, opts) {
    let from = opts.from, side = opts.side;
    // A side named by the caller is the left-to-right page's: mirrored on a right-to-left page.
    if ((side === 'left' || side === 'right') && document.documentElement.dir === 'rtl')
      side = side === 'left' ? 'right' : 'left';
    if (anchor && anchor.getBoundingClientRect && (!from || !side)) {
      const a = anchor.getBoundingClientRect(), m = el.getBoundingClientRect();
      if (!from) from = m.top + m.height / 2 < a.top + a.height / 2 ? 'bottom' : 'top';
      if (!side) {
        const x = a.left + a.width / 2;
        side = x < m.left + m.width / 3 ? 'left' : x > m.right - m.width / 3 ? 'right' : 'center';
      }
    }
    from = from || 'top'; side = side || 'center';
    el.style.setProperty('--ui-menu-origin', side + ' ' + from);
    // From below when it opens upward (it rises), from above when it opens downward.
    el.style.setProperty('--ui-menu-dy', from === 'bottom' ? '5px' : '-5px');
  }
  // Ends el's close now: removed, or its done called.
  function finish(el) {
    settle(el);
    const a = anchors.get(el); if (a && closing.get(a) === el) closing.delete(a);
    const done = dones.get(el); dones.delete(el);
    el.classList.remove('ui-menu-in', 'ui-menu-from', 'ui-menu-out'); el.inert = false; delete el.dataset.uiMenu;
    if (done) done(); else el.remove();
  }

  function uiMenuOpen(el, anchor, opts) {
    if (!el) return el;
    opts = opts || {};
    const before = anchor && closing.get(anchor);
    if (before && before !== el) finish(before);
    settle(el); dones.delete(el);
    if (anchor) { anchors.set(el, anchor); if (closing.get(anchor) === el) closing.delete(anchor); }
    el.inert = false;
    const again = el.dataset.uiMenu === 'closing';
    el.dataset.uiMenu = 'opening';
    if (again) {
      // Opened again while closing: it turns back from where it is.
      el.classList.remove('ui-menu-out'); el.classList.add('ui-menu-in'); aim(el, anchor, opts);
    } else {
      // Put in the start state at once (no transition: an el already drawn would fade out to it),
      // then moved from there to where it rests.
      el.classList.remove('ui-menu-in', 'ui-menu-out'); el.classList.add('ui-menu-from');
      aim(el, anchor, opts);
      getComputedStyle(el).opacity;
      el.classList.add('ui-menu-in'); el.classList.remove('ui-menu-from');
    }
    after(el, () => { el.classList.remove('ui-menu-in'); el.dataset.uiMenu = 'open'; });
    return el;
  }

  function uiMenuClose(el, opts) {
    if (!el) return;
    opts = opts || {};
    if (opts.done) dones.set(el, opts.done);
    if (opts.now || !el.isConnected) { finish(el); return; }
    if (el.dataset.uiMenu === 'closing') return;
    const a = anchors.get(el); if (a) closing.set(a, el);
    el.dataset.uiMenu = 'closing';
    // It gives up focus and clicks while it fades.
    if (el.contains(document.activeElement)) document.activeElement.blur();
    el.inert = true;
    el.classList.remove('ui-menu-in', 'ui-menu-from'); el.classList.add('ui-menu-out');
    after(el, () => finish(el));
  }

  const uiMenuRepeat = e => !!e && e.detail > 1;

  Object.assign(window, {uiMenuOpen, uiMenuClose, uiMenuRepeat});
})();
