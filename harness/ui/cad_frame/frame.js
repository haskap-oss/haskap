// harness/ui/cad_frame/frame.js
// Purpose: The model frame's messages: takes the model and each view change from the run page, answers with the view's state.
// Used by: harness/ui/cad_frame/index.html; the run page's Model view (page/model.js) posts to it.
//
// The frame holds no session and asks the server for nothing: the run page sends it the viewer
// data it read. Only messages from the page that embeds it, on this server's origin, are taken.
// A message is {type: "load", shapes} or {type: "call", id, fn, args} with fn one of CALLS; the
// answer is {type: "ready", parts, state}, {type: "state", id, state} or {type: "error", id, error}.
import { start } from "./viewer.js";

const CALLS = ["view", "orbit", "zoom", "pan", "frame", "show", "section", "state"];
let api = null, drawn = "";
const say = m => parent.postMessage(m, location.origin);
const size = () => [Math.max(200, document.documentElement.clientWidth), Math.max(160, document.documentElement.clientHeight)];
// Draws the view at the frame's size whenever that changed (the page's layout settling, a
// resized window, a phone turned).
const fit = () => { const s = size(); if (api && String(s) !== drawn) { drawn = String(s); api.resize(...s); } };

addEventListener("message", e => {
  if (e.origin !== location.origin || e.source !== parent) return;
  const m = e.data || {};
  try {
    if (m.type === "load") {
      const el = document.getElementById("cad"); el.textContent = "";
      const s = size();
      api = start(el, m.shapes, ...s);
      let down = null;
      el.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; });
      el.addEventListener('pointerup', e => {
        if (!down || e.button !== 0 || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
        const rect = el.getBoundingClientRect(), x = e.clientX - rect.left, y = e.clientY - rect.top;
        say({type: 'pick', ray: api.ray(x, y), state: api.state(),
             additive: e.ctrlKey || e.metaKey || e.shiftKey});
      });
      drawn = String(s);
      requestAnimationFrame(fit);
      say({type: "ready", parts: api.parts(), state: api.state()});
    } else if (m.type === "call" && api && CALLS.includes(m.fn)) {
      api[m.fn](...(Array.isArray(m.args) ? m.args : []));
      say({type: "state", id: m.id, state: api.state()});
    }
  } catch (err) {
    say({type: "error", id: m.id, error: String((err && err.message) || err)});
  }
});
// The frame follows the page's layout (a phone's width, a resized window).
new ResizeObserver(fit).observe(document.documentElement);
addEventListener("resize", fit);
say({type: "hello"});
