// adapters/_shared/injail/page_bar.js
// Purpose: The small bar Haskap puts at the edge of a project's own page while a run shows it to
//   the person (live_page.py): "Edit files", when the run offers it, and "Done", which ends the
//   work and leaves what was changed for the person to decide on in Haskap. It lives in a shadow
//   root of its own, so neither its look nor the page's changes the other; it is not shown in
//   print or while the page fills the screen (a presentation).
// Used by: adapters/_shared/injail/live_page.py, which puts the run's words and name in HASKAP_GIVEN.
(() => {
  "use strict";
  const given = "HASKAP_GIVEN";
  const words = given.words;
  if (window.top !== window || window.__haskapBar) return;
  window.__haskapBar = true;

  // Returns: A new element: its tag, its text, its class.
  const make = (tag, text = "", cls = "") => {
    const el = document.createElement(tag);
    el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };

  const host = make("haskap-bar");
  host.style.cssText = "all:initial;position:fixed;z-index:2147483647;inset-inline-end:0;" +
    "top:50%;transform:translateY(-50%)";
  host.dir = words.dir;
  host.lang = words.lang;
  const root = host.attachShadow({ mode: "open" });
  const style = make("style", `
    :host{--bg:#FBFCFB;--ink:#222A29;--line:#D6DCD9;--fill:#354B43;--on:#FFF}
    @media (prefers-color-scheme:dark){:host{--bg:#24272B;--ink:#ECEFF1;--line:#464D54;--fill:#D0D7DE;--on:#20252A}}
    @media print{:host{display:none!important}}
    .bar{display:flex;flex-direction:column;gap:6px;padding:8px;background:var(--bg);color:var(--ink);
      border:1px solid var(--line);border-inline-end:0;border-start-start-radius:12px;
      border-end-start-radius:12px;font:13px/1.4 system-ui,sans-serif;opacity:.6;
      box-shadow:0 3px 14px rgba(0,0,0,.14);max-width:240px;transition:opacity .15s}
    .bar:hover,.bar:focus-within,.bar.open{opacity:1}
    button,a{font:inherit;text-align:center;border-radius:9px;padding:5px 10px;cursor:pointer;
      border:1px solid var(--line);background:transparent;color:inherit;text-decoration:none}
    button.go{background:var(--fill);color:var(--on);border-color:transparent}
    button:focus-visible,a:focus-visible{outline:2px solid var(--fill);outline-offset:2px}
    button.fold{border-color:transparent;padding:0 4px;line-height:1.1}
    .bar.folded{padding:4px 2px}
    p{margin:0;padding:2px}
    [hidden]{display:none!important}`);
  const arcs = make("style", given.arcs);
  const bar = make("div", "", "bar");
  bar.setAttribute("role", "region");
  bar.setAttribute("aria-label", "Haskap");
  const said = make("p");
  said.hidden = true;
  said.setAttribute("role", "status");
  const edit = make("a", words.edit);
  edit.href = "/__haskap/edit";
  edit.hidden = !given.edit || location.pathname === edit.pathname;
  const done = make("button", words.done, "go");
  const stay = make("button", words.stay);
  stay.hidden = true;
  const fold = make("button", "", "fold");
  bar.append(fold, said, edit, done, stay);
  root.append(style, arcs, bar);
  // The loading arcs, while the work is being saved and ended.
  const wait = make("span", "", "haskap-wait");
  wait.append(make("i"), make("i"));
  wait.style.margin = "auto";

  let asked = false;
  let folded = sessionStorage.getItem("haskap-bar") === "folded";
  // Shows the bar as it is at first (asked: false) or with its question (asked: true).
  const show = (now) => {
    asked = now;
    said.textContent = words.ask;
    said.hidden = stay.hidden = !now;
    done.textContent = now ? words.end : words.done;
    edit.hidden = now || folded || !given.edit || location.pathname === edit.pathname;
    done.hidden = folded;
    fold.hidden = now;
    fold.textContent = folded === (words.dir === "rtl") ? "\u203a" : "\u2039";
    fold.title = folded ? words.unfold : words.fold;
    fold.setAttribute("aria-label", fold.title);
    bar.classList.toggle("open", now);
    bar.classList.toggle("folded", folded);
  };
  show(false);
  // Folds the bar to the page's edge, where it covers nothing, and back; kept for this tab.
  fold.addEventListener("click", () => {
    folded = !folded;
    sessionStorage.setItem("haskap-bar", folded ? "folded" : "");
    show(false);
  });
  stay.addEventListener("click", () => show(false));
  // Returns: The answer to a request of the bar's (``url``, ``how`` as fetch takes them), made from an
  // empty frame of Haskap's own: a page's service worker (Playwright's UI mode has one) answers what
  // the page itself fetches, and knows nothing of these addresses.
  const tell = async (url, how) => {
    const frame = make("iframe");
    frame.hidden = true;
    frame.src = "/__haskap/blank";
    const ready = new Promise((ok) => { frame.onload = ok; });
    root.append(frame);
    await ready;
    try {
      return await (frame.contentDocument ? frame.contentWindow.fetch(url, how) : fetch(url, how));
    } finally {
      frame.remove();
    }
  };
  // The first press asks; the second ends the work, once the page has saved what it still holds
  // (window.haskapBeforeDone, when the page is Haskap's own editor).
  done.addEventListener("click", async () => {
    if (!asked) return show(true);
    done.disabled = stay.disabled = true;
    said.after(wait);
    try {
      document.activeElement?.blur?.();
      if (window.haskapBeforeDone && !(await window.haskapBeforeDone())) {
        wait.remove();
        done.disabled = stay.disabled = false;
        return show(false);
      }
      // (An editor that saves a moment after the last key does so before its server ends.)
      await new Promise((go) => setTimeout(go, 1200));
      const got = await tell("/__haskap/done", { method: "POST", headers: { "X-Haskap": "1" } });
      if (!got.ok) throw new Error(String(got.status));
      said.textContent = words.ended;
      done.hidden = stay.hidden = true;
    } catch {
      said.textContent = words.gone;
      done.hidden = stay.hidden = true;
    }
    wait.remove();
  });
  // (Keys typed in the bar are not the page's shortcuts.)
  for (const kind of ["keydown", "keyup", "keypress"])
    host.addEventListener(kind, (e) => e.stopPropagation());
  document.addEventListener("fullscreenchange", () => {
    host.style.display = document.fullscreenElement ? "none" : "";
  });
  // Puts the bar on the page, and back when the page draws itself anew.
  const put = () => { if (!host.isConnected) document.documentElement.append(host); };
  put();
  setInterval(put, 1000);
})();
