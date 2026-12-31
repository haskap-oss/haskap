// harness/ui/start.js
// Purpose: What the page needs before anything of it is drawn: the look it had last in this browser, so that it opens in the person's theme at once, and the browser's own window.open.
// Used by: The page as it is served (harness.ui.server.page_bytes), whose head names it after its styles.
(() => {
  // The browser's own window.open, kept before the page's script declares the page's open() (its router), which
  // takes the name.
  window.nativeOpen = window.open.bind(window);
  // The look as it was last written to the page (page/appearance_studio.js apply, which takes these styles' place).
  try {
    const html = document.documentElement, mode = localStorage.getItem('theme');
    if (mode === 'light' || mode === 'dark') html.setAttribute('data-theme', mode);
    const look = JSON.parse(localStorage.getItem('haskap.appearance.drawn') || 'null');
    if (!look) return;
    for (const [name, value] of Object.entries(look.marks)) if (/^data-[a-z-]+$/.test(name)) html.setAttribute(name, value);
    const css = document.createElement('style'); css.id = 'appearance-first'; css.textContent = look.css;
    document.head.append(css);
  } catch (_) { /* a private window, or nothing kept */ }
})();
