// harness/runtime/browser_guard.js
// Purpose: The page side of the browser relay's stop for real-world actions
//   (harness.runtime.browser_relay): run by the relay in an isolated world of its own in
//   every page and frame before the page's own scripts, it holds a login (a form or a button
//   with a filled password field), a payment (card number, security code or expiry fields
//   filled) or a purchase (a button or link that buys, checks out, places an order, pays or
//   donates) before it happens, and asks the relay, which stops the run for the person's
//   approval. The relay answers through __haskapGuardRelease(id, approved): approved, the
//   action is done again exactly as it was asked (the form submitted with the same button,
//   the element clicked); declined, nothing is sent and the page says so.
// Used by: harness.runtime.browser_relay (Page.addScriptToEvaluateOnNewDocument, in the
//   world named by the relay; the binding __haskapGuard exists only in that world).
//
// The page's scripts cannot see this world's variables. Its listeners are on the window, in
// the capture phase, added before any of the page's, so they see an action first. A
// submission no event announces (form.submit(), a script's own request) is held by the
// relay's network check instead.
(() => {
  if (globalThis.__haskapGuardOn) return;
  globalThis.__haskapGuardOn = true;
  // The relay's binding: added to this world as it is made, which may be after this script
  // runs, so it is looked up when an action is held. Without it the action stays held.
  const ask = (text) => {
    const f = globalThis.__haskapGuard;
    if (typeof f === 'function') { f(text); return true; }
    return false;
  };
  const held = new Map();
  let next = 0;
  let passing = 0;
  // In the person's own browser (adapters/browser_use_adapter/person_chrome.py) the relay says until when it is
  // there: after that the page is the person's alone, and nothing is held.
  const alone = () => globalThis.__haskapGuardUntil !== undefined && Date.now() > globalThis.__haskapGuardUntil;
  const BUY = /\b(buy|buy now|purchase|check ?out|place (your |the )?order|pay|pay now|complete (your |the )?(order|purchase|payment)|confirm (and pay|order|purchase|payment)|donate)\b/i;
  const CARD = /(card.?num|cc.?num|cc-number|cardnumber|\bcvc\b|\bcvv\b|\bcsc\b|security.?code|card.?code|cc-csc|cc-exp)/i;
  const fields = (root) => Array.from((root || document).querySelectorAll('input, select, textarea'));
  const filled = (f) => typeof f.value === 'string' && f.value.length > 0;
  const hasPassword = (root) => fields(root).some((f) => (f.type || '').toLowerCase() === 'password' && filled(f));
  const hasCard = (root) => fields(root).some((f) => filled(f)
    && CARD.test([f.name, f.id, f.autocomplete, f.getAttribute && f.getAttribute('autocomplete')].join(' ')));
  const words = (el) => (el ? String(el.innerText || el.value || (el.getAttribute && (el.getAttribute('aria-label') || el.title)) || '') : '').trim().slice(0, 200);
  // Returns: "payment", "login", "purchase" or "" for an action on ``el`` in ``form``.
  const kindOf = (form, el) => {
    const scope = form || document;
    if (hasCard(scope)) return 'payment';
    if (hasPassword(scope)) return 'login';
    if (el && BUY.test(words(el))) return 'purchase';
    return '';
  };
  // Holds the event's action and asks the relay; ``again`` does it once approved.
  const hold = (ev, kind, el, form, again) => {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    const id = ++next;
    held.set(id, {again, kind});
    let target = '';
    try { target = form && form.action ? String(form.action) : (el && el.href ? String(el.href) : ''); } catch (e) { target = ''; }
    if (!ask(JSON.stringify({id, kind, url: String(location.href), target, what: words(el)}))) {
      held.delete(id);
      say('Haskap: this ' + kind + ' needs the person\'s approval, which could not be asked here, so it was not done.');
    }
  };
  const say = (text) => {
    try {
      const box = document.createElement('div');
      box.setAttribute('role', 'alert');
      box.textContent = text;
      box.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:8px;background:#fff3cd;color:#000;font:14px sans-serif;border-bottom:1px solid #000';
      (document.body || document.documentElement).appendChild(box);
    } catch (e) { /* a page with no body: the agent is told by the relay's record */ }
  };
  globalThis.__haskapGuardRelease = (id, approved) => {
    const h = held.get(id);
    held.delete(id);
    if (!h) return false;
    if (!approved) { say('Haskap: the person did not approve this ' + h.kind + ', so it was not done.'); return false; }
    passing += 1;
    try { h.again(); } finally { passing -= 1; }
    return true;
  };
  const submitted = (ev) => {
    if (passing || alone()) return;
    const form = ev.target instanceof HTMLFormElement ? ev.target : null;
    const by = ev.submitter || null;
    const kind = kindOf(form, by);
    if (!kind) return;
    hold(ev, kind, by, form, () => { if (form.requestSubmit) form.requestSubmit(by || undefined); else form.submit(); });
  };
  const clicked = (ev) => {
    if (passing || alone()) return;
    const el = ev.target && ev.target.closest ? ev.target.closest('button, input[type=submit], input[type=button], input[type=image], a, [role=button]') : null;
    if (!el) return;
    const form = el.form || (el.closest ? el.closest('form') : null);
    const submits = form && ((el.tagName === 'BUTTON' && (el.type || 'submit') === 'submit') || (el.tagName === 'INPUT' && /^(submit|image)$/i.test(el.type)));
    // A form's own submit button is held at its submission, with the same button.
    if (submits) return;
    const kind = kindOf(form, el);
    if (!kind) return;
    hold(ev, kind, el, form, () => el.click());
  };
  const keyed = (ev) => {
    if (passing || alone() || ev.key !== 'Enter') return;
    const el = ev.target;
    if (!el || (el.type || '').toLowerCase() !== 'password' || el.form) return;
    const kind = kindOf(null, el);
    if (!kind) return;
    hold(ev, kind, el, null, () => el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})));
  };
  // A page that writes itself anew (document.open, which also empties it) loses every listener it had,
  // these too: they are put back each time the document's own children change (one that is there stays).
  const listen = () => {
    addEventListener('submit', submitted, true);
    addEventListener('click', clicked, true);
    addEventListener('keydown', keyed, true);
  };
  listen();
  new MutationObserver(listen).observe(document, {childList: true});
})();
