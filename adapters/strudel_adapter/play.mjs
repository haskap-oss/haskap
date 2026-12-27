// adapters/strudel_adapter/play.mjs
// Purpose: Serves Strudel's own live editor on a pattern of the working copy, for the person to
//   play (entry point "play"): the published @strudel/repl web component, unchanged, with its code
//   editor, its highlighting of what sounds, its sliders and visuals (pianoroll, scope, Hydra), its
//   MIDI, and Strudel's default sounds, which the person's browser fetches from where Strudel
//   names them. Its microtonal (xen) and Csound modules are added to it. What is written is saved
//   to the pattern's file a moment after the last key, through the run's page (live_page.py's
//   /__haskap/file: never over a file changed by something else, unless the person says so).
//   A pattern's own samples (samples('./my-samples')) are served from the working copy.
// Used by: adapters/strudel_adapter/runner.py.
//
//   node play.mjs --port PORT --modules NODE_MODULES --pattern PATH --words WORDS.json

import { readFile, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, resolve, sep } from "node:path";

const given = {};
for (let i = 2; i < process.argv.length; i += 2) given[process.argv[i].slice(2)] = process.argv[i + 1];
const MODULES = resolve(given.modules) + sep;
const WORK = process.cwd() + sep;
const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
  ".wasm": "application/wasm", ".css": "text/css", ".wav": "audio/wav", ".mp3": "audio/mpeg",
  ".ogg": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".opus": "audio/ogg",
  ".aac": "audio/aac", ".webm": "audio/webm", ".svg": "image/svg+xml", ".png": "image/png",
  ".jpg": "image/jpeg" };
// The editor's build keeps its modules to itself and gives a pattern their functions as globals
// (its evalScope): what xen and csound import of Strudel's is taken from there.
const CORE = `export const { register, parseNumeral, _mod, logger, getFrequency, getAudioContext } = globalThis;`;
const IMPORTS = { "@strudel/core": "/haskap/core.mjs", "@strudel/webaudio": "/haskap/core.mjs",
  "@strudel/xen": "/m/@strudel/xen/dist/index.mjs",
  "@strudel/csound": "/m/@strudel/csound/dist/index.mjs",
  "@csound/browser": "/m/@csound/browser/dist/csound.js" };

// Returns: The editor's page.
async function pageHtml() {
  const words = await readFile(given.words, "utf8");
  const put = JSON.stringify({ path: given.pattern, words: JSON.parse(words) })
    .replaceAll("<", "\\u003c");
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Strudel</title>
<style>
  html,body{margin:0;min-height:100%;background:#222;color:#eee;font:14px system-ui,sans-serif}
  header{position:sticky;top:0;z-index:5;display:flex;gap:8px;align-items:center;padding:8px 12px;background:#111c}
  button{font:inherit;color:inherit;background:#333;border:1px solid #555;border-radius:9px;padding:5px 14px;cursor:pointer}
  button.go{background:#c9d6d0;color:#1b2622;border-color:transparent}
  button:focus-visible{outline:2px solid #c9d6d0;outline-offset:2px}
  #said.bad{color:#ff8a80}[hidden]{display:none!important}
</style>
<link rel="stylesheet" href="/__haskap/wait.css">
<script type="importmap">${JSON.stringify({ imports: IMPORTS })}</script>
<script src="/m/@strudel/repl/dist/index.js"></script>
</head>
<body>
<header>
  <button id="play" class="go" disabled></button><button id="stop"></button>
  <span id="wait" class="haskap-wait"><i></i><i></i></span>
  <span id="name" dir="ltr"></span><span id="said" role="status"></span>
  <button id="again" hidden></button><button id="mine" hidden></button>
</header>
<main dir="ltr"></main>
<script type="module">
const given = ${put};
const { words, path } = given;
const at = (id) => document.getElementById(id);
document.documentElement.lang = words.lang;
document.documentElement.dir = words.dir;
for (const id of ["play", "stop", "again", "mine"]) at(id).textContent = words[id];
at("name").textContent = path;
const file = "/__haskap/file";
// The pattern as it is in its file: its text and its mark.
let kept = "", mark = "", timer = 0;
// Says words beside the buttons; bad: as a problem.
const say = (what, bad = false) => { at("said").textContent = what; at("said").classList.toggle("bad", bad); };
// Returns: The pattern's file as it is now.
const read = async () => (await fetch(file + "?path=" + encodeURIComponent(path))).json();
const first = await read();
[kept, mark] = [first.text ?? "", first.mark ?? ""];
const el = document.createElement("strudel-editor");
el.setAttribute("code", kept);
document.querySelector("main").append(el);
const editor = el.editor;
window.strudelEditor = editor;
// Saves what is in the editor. Returns: whether it is saved.
const save = async () => {
  clearTimeout(timer);
  const text = editor.code;
  if (text === kept) return true;
  const got = await fetch(file, { method: "POST", headers: { "X-Haskap": "1" },
    body: JSON.stringify({ path, text, mark }) });
  const said = await got.json();
  if (said.changed) {
    say(words.changed, true);
    at("again").hidden = at("mine").hidden = false;
    return false;
  }
  if (said.error) { say(said.error, true); return false; }
  [kept, mark] = [text, said.mark];
  say(words.saved);
  return true;
};
window.haskapBeforeDone = save;
addEventListener("beforeunload", (e) => { if (editor.code !== kept) { save(); e.preventDefault(); } });
setInterval(() => {
  if (editor.code === kept || timer || !at("mine").hidden) return;
  say(words.unsaved);
  timer = setTimeout(() => { timer = 0; save(); }, 500);
}, 200);
at("play").addEventListener("click", () => editor.evaluate());
at("stop").addEventListener("click", () => editor.stop());
at("again").addEventListener("click", async () => {
  const now = await read();
  [kept, mark] = [now.text, now.mark];
  editor.setCode(kept);
  at("again").hidden = at("mine").hidden = true;
  say(words.saved);
});
at("mine").addEventListener("click", async () => {
  mark = (await read()).mark ?? "";
  at("again").hidden = at("mine").hidden = true;
  await save();
});
document.addEventListener("strudel.log", (e) => {
  if (e.detail.type === "error") say(e.detail.message, true);
});
// The sounds Strudel loads as it starts: without the network it still plays its synths.
try { await editor.prebaked; } catch (e) { say(String(e.message), true); }
try {
  await globalThis.evalScope(import("@strudel/xen"), import("@strudel/csound"));
} catch (e) { say(String(e.message), true); }
at("play").disabled = false;
at("wait").hidden = true;
</script>
</body>
</html>`;
}

// Answers with the file at path inside folder root, never one outside it.
async function file(root, path, send) {
  const abs = resolve(root, "." + sep + path);
  try {
    if (abs.startsWith(root) && (await stat(abs)).isFile()) {
      return send(200, await readFile(abs), TYPES[extname(abs)] || "application/octet-stream");
    }
  } catch {}
  return send(404, "not found", "text/plain");
}

createServer(async (req, res) => {
  const path = decodeURIComponent(new URL(req.url, "http://x").pathname);
  const send = (code, body, type) => {
    res.writeHead(code, { "content-type": type, "cache-control": "no-store" });
    res.end(body);
  };
  if (path === "/") return send(200, await pageHtml(), "text/html; charset=utf-8");
  if (path === "/haskap/core.mjs") return send(200, CORE, "text/javascript");
  if (path.startsWith("/m/")) return file(MODULES, path.slice(3), send);
  return file(WORK, path.slice(1), send);
}).listen(Number(given.port), "127.0.0.1");
