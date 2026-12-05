// harness/ui/page/title_gutter.js
// Purpose: The page's title sits in the left gutter only: it ends (with an ellipsis) before the
//   content column starts, so the column runs to the top of the page instead of under a header
//   strip. Where the gutter is too narrow for it (under 72px), the title stays for screen
//   readers only; on a phone-width page the header is the ordinary bar with the menu button.
//   The header's own controls (a conversation's More) stay at its right; a conversation with Haskap,
//   whose Workspace button is there, has the header as a row of its own (page/workspace_panel.js).
// Used by: inlined into the page by harness.ui.server.page_bytes; fits after every render (the
//   thread changes) and on resize.

const TITLE_GUTTER_CSS = `
@media (min-width:861px){
.main.gutter-title > .hdr{position:absolute;top:0;left:0;right:0;z-index:5;pointer-events:none;background:transparent!important;border-color:transparent!important;box-shadow:none!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}
.main.gutter-title > .hdr > *{pointer-events:auto}
.main.gutter-title > .hdr .title{max-width:var(--gutter-title,240px);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.main.gutter-title > .hdr .title.gutter-narrow{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap}
.main.gutter-title > .hdr .right{margin-inline-start:auto}
}
`;
(() => { const s = document.createElement('style'); s.id = 'title-gutter-css'; s.textContent = TITLE_GUTTER_CSS; document.head.append(s); })();

// Fits the title to the room left of the content column.
function fitTitleGutter(){
  const main = document.querySelector('.main'), hdr = main && main.querySelector(':scope > .hdr');
  const title = document.getElementById('title'), thread = document.getElementById('thread');
  if (!main || !hdr || !title || !thread) return;
  if (innerWidth <= 860) { main.classList.remove('gutter-title'); title.classList.remove('gutter-narrow'); return; }
  const col = [...thread.children].find(c => c.offsetWidth > 0 && getComputedStyle(c).position !== 'absolute') || thread;
  const left = Math.max(col.getBoundingClientRect().left, thread.getBoundingClientRect().left);
  const room = Math.round(left - main.getBoundingClientRect().left - 16 - title.offsetLeft);
  main.classList.add('gutter-title');
  main.style.setProperty('--gutter-title', Math.max(0, room) + 'px');
  title.classList.toggle('gutter-narrow', room < 72);
}
(() => {
  let queued = false;
  const later = () => { if (queued) return; queued = true; requestAnimationFrame(() => { queued = false; fitTitleGutter(); }); };
  addEventListener('resize', later);
  const start = () => {
    const thread = document.getElementById('thread');
    if (thread) new MutationObserver(later).observe(thread, {childList: true});
    later();
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else setTimeout(start, 0);
})();
