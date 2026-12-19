// adapters/strudel_adapter/render.mjs
// Purpose: Renders a Strudel pattern to a WAV file, as the Strudel REPL's own "Export to WAV"
//   does: the pattern is evaluated by Strudel and rendered by its renderPatternAudio (an
//   OfflineAudioContext, faster than real time) in the pinned Chrome Headless Shell, with the
//   sounds Strudel's embeddable REPL (@strudel/repl) loads by default. Strudel itself is run
//   unchanged, from its published npm packages in the installation.
// Used by: the Strudel pack's host (adapters/strudel_adapter/brief.md), from the run's working
//   copy of the pack (manifest pack.workdir), whose node_modules is the installation's.
//
//   node render.mjs PATTERN.js --out FILE.wav [--cycles N | --begin B --end E] [--cps X]
//       [--sample-rate 48000] [--max-polyphony 1024] [--single-channel-orbits] [--browser PATH]
//       [--workdir DIR]
//
// The page is served on loopback by this program: the installed packages as ES modules under
// one import map, so every Strudel module shares one @strudel/web (core, mini, tonal,
// transpiler, webaudio and superdough, as one build) beside the REPL's soundfonts, draw,
// microtonal (xen), Csound and Mondo modules. Its MIDI, OSC, Hydra and editor modules stand
// empty here: they reach devices, visuals or an editor, not sound. Sample banks and soundfonts
// are fetched from where the REPL names them, through the run's way out; a pattern's own
// samples in the working copy (samples('./my-samples')) are served from --workdir (the working
// copy, where this program is run), so the person's own sounds can be used too.

import { access, readFile, stat } from "node:fs/promises";
import { constants } from "node:fs";
import { createServer } from "node:http";
import { delimiter, dirname, extname, join, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const MODULES = join(HERE, "node_modules");
const WEB = "/m/@strudel/web/dist/index.mjs";
const STUB = "/haskap/empty.mjs";
const IMPORTS = {
  "@strudel/web": WEB, "@strudel/core": WEB, "@strudel/mini": WEB, "@strudel/tonal": WEB,
  "@strudel/transpiler": WEB, "@strudel/webaudio": WEB, superdough: WEB,
  "@strudel/draw": "/m/@strudel/draw/dist/index.mjs",
  "@strudel/soundfonts": "/m/@strudel/soundfonts/dist/index.mjs",
  sfumato: "/m/sfumato/dist/sfumato.js",
  soundfont2: "/haskap/soundfont2.mjs",
  "@strudel/xen": "/m/@strudel/xen/dist/index.mjs",
  "@strudel/csound": "/m/@strudel/csound/dist/index.mjs",
  "@csound/browser": "/m/@csound/browser/dist/csound.js",
  "@strudel/mondo": "/m/@strudel/mondo/dist/mondough.mjs",
  mondolang: "/m/mondolang/dist/mondo.mjs",
  "@strudel/repl/prebake.mjs": "/m/@strudel/repl/prebake.mjs",
  "@strudel/codemirror": STUB, "@strudel/hydra": STUB, "@strudel/midi": STUB,
  "@strudel/osc": STUB,
};
// @strudel/web's one build leaves out core's `logger` (superdough has one of the same name),
// which only the Csound module imports: it is given @strudel/web with a logger that writes
// where core's does (the console, and the page's strudel.log event).
const SCOPES = { "/m/@strudel/csound/": { "@strudel/core": "/haskap/core-with-logger.mjs" } };
const CORE_WITH_LOGGER = `export * from "${WEB}";
export function logger(message, type, data = {}) {
  console.log(message);
  document.dispatchEvent(new CustomEvent("strudel.log", { detail: { message, type, data } }));
}`;
const PAGE = `<!doctype html><meta charset="utf-8"><title>Strudel render</title>
<script type="importmap">${JSON.stringify({ imports: IMPORTS, scopes: SCOPES })}</script>
<script type="module">
import * as strudel from "@strudel/web";
import { prebake } from "@strudel/repl/prebake.mjs";
const extra = [import("@strudel/xen"), import("@strudel/csound"), import("@strudel/mondo")];
// When a sample bank cannot be fetched, the REPL's prebake stops at the first failure: what
// needs no fetching (its modules, synths, ZZFX sounds and soundfont names) is set up again
// here, as its prebake does, so a pattern that names no missing sound still renders.
const unfetched = async () => {
  const { registerSoundfonts } = await import("@strudel/soundfonts");
  await strudel.evalScope(strudel, import("@strudel/draw"), import("@strudel/soundfonts"));
  await Promise.all([strudel.registerSynthSounds(), strudel.registerZZFXSounds(),
    registerSoundfonts()]);
};
window.haskapStrudel = { strudel, prebake, extra, unfetched };
document.title = "ready";
</script>`;
// soundfont2 is published as a UMD build only: loaded as a classic script, its global exported.
const SOUNDFONT2 = `await new Promise((ok, no) => {
  const s = document.createElement("script");
  s.src = "/m/soundfont2/lib/SoundFont2.js"; s.onload = ok; s.onerror = no;
  document.head.append(s);
});
const m = window.SoundFont2;
export const SoundFont2 = m.SoundFont2; export const DEFAULT_GENERATOR_VALUES = m.DEFAULT_GENERATOR_VALUES;
export default m;`;
const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
  ".wasm": "application/wasm", ".css": "text/css", ".wav": "audio/wav", ".mp3": "audio/mpeg",
  ".ogg": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".opus": "audio/ogg",
  ".aac": "audio/aac", ".webm": "audio/webm" };

function usage(why) {
  process.stderr.write(`${why}\nusage: node render.mjs PATTERN.js --out FILE.wav [--cycles N | ` +
    "--begin B --end E] [--cps X] [--sample-rate 48000] [--max-polyphony 1024] " +
    "[--single-channel-orbits] [--workdir DIR]\n");
  process.exit(2);
}

function args(argv) {
  const o = { cycles: 8, begin: null, end: null, cps: null, sampleRate: 48000, poly: 1024,
    multi: true, workdir: null };
  const rest = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const num = () => {
      const v = Number(argv[++i]);
      if (!Number.isFinite(v)) usage(`${a} takes a number`);
      return v;
    };
    if (a === "--out") o.out = argv[++i];
    else if (a === "--cycles") o.cycles = num();
    else if (a === "--begin") o.begin = num();
    else if (a === "--end") o.end = num();
    else if (a === "--cps") o.cps = num();
    else if (a === "--sample-rate") o.sampleRate = num();
    else if (a === "--max-polyphony") o.poly = num();
    else if (a === "--single-channel-orbits") o.multi = false;
    else if (a === "--browser") o.browser = argv[++i];
    else if (a === "--workdir") o.workdir = argv[++i];
    else if (a.startsWith("--")) usage(`unknown option ${a}`);
    else rest.push(a);
  }
  if (rest.length !== 1 || !o.out) usage("give one pattern file and --out");
  if (!o.out.endsWith(".wav")) usage("--out names a .wav file");
  o.pattern = rest[0];
  // The working copy, so a pattern's own samples (samples('./my-samples')) are served from it;
  // by default where this program is run from (the working copy).
  o.workdir = o.workdir ? resolve(o.workdir) : process.cwd();
  o.begin = o.begin ?? 0;
  o.end = o.end ?? o.begin + o.cycles;
  if (!(o.end > o.begin) || o.begin < 0) usage("the end cycle must come after the begin cycle");
  return o;
}

// Returns: The path of program ``name`` on PATH (the pinned Chrome is `chromium` there).
// (On Windows a program is name.exe, and PATH's folders are split by ";".)
async function onPath(name) {
  const file = process.platform === "win32" ? `${name}.exe` : name;
  for (const d of (process.env.PATH || "").split(delimiter)) {
    try {
      await access(join(d, file), constants.X_OK);
      return join(d, file);
    } catch {}
  }
  usage(`${name} is not on PATH (or give --browser)`);
}

// Serves the page, the stand-ins and the installed packages (under /m/), and the person's own
// sounds from the working copy ``workdir`` (a pattern's samples('./my-samples'), which the
// REPL fetches under a path of its own); never a path outside the packages or the working copy.
function serve(workdir) {
  const modulesRoot = resolve(MODULES) + sep;
  const workRoot = resolve(workdir) + sep;
  const server = createServer(async (req, res) => {
    const path = decodeURIComponent(new URL(req.url, "http://x").pathname);
    const send = (code, body, type = "text/plain") => {
      res.writeHead(code, { "content-type": type, "cache-control": "no-store" });
      res.end(body);
    };
    const file = async (abs, bad) => {
      try {
        if ((await stat(abs)).isFile()) {
          return send(200, await readFile(abs), TYPES[extname(abs)] || "application/octet-stream");
        }
      } catch {}
      return bad();
    };
    if (path === "/") return send(200, PAGE, "text/html");
    if (path === STUB) return send(200, "export {};\n", "text/javascript");
    if (path === "/haskap/core-with-logger.mjs") return send(200, CORE_WITH_LOGGER, "text/javascript");
    if (path === "/haskap/soundfont2.mjs") return send(200, SOUNDFONT2, "text/javascript");
    if (path.startsWith("/m/")) {
      const mod = resolve(MODULES, path.slice(3));
      if (!mod.startsWith(modulesRoot)) return send(403, "outside the packages");
      return file(mod, () => send(404, "not found"));
    }
    // A file of the working copy (its samples), only when it stays inside the working copy.
    const local = resolve(workRoot, "." + path);
    if (local.startsWith(workRoot)) return file(local, () => send(404, "not found"));
    send(404, "not found");
  });
  return new Promise((ok) => server.listen(0, "127.0.0.1", () => ok(server)));
}

async function main() {
  const o = args(process.argv.slice(2));
  const code = await readFile(o.pattern, "utf8");
  const { chromium } = await import(pathToFileURL(join(MODULES, "playwright-core", "index.mjs")).href);
  const server = await serve(o.workdir);
  const port = server.address().port;
  const browser = await chromium.launch({
    executablePath: o.browser || (await onPath("chromium")),
    args: ["--autoplay-policy=no-user-gesture-required"],
  });
  let failed = "";
  try {
    const page = await browser.newPage({ acceptDownloads: true });
    page.on("console", (m) => process.stderr.write(`[strudel] ${m.text()}\n`));
    page.on("pageerror", (e) => process.stderr.write(`[strudel] page error: ${e.message}\n`));
    await page.goto(`http://127.0.0.1:${port}/`);
    await page.waitForFunction(() => document.title === "ready", null, { timeout: 60000 });
    const download = page.waitForEvent("download", { timeout: 0 });
    download.catch(() => {}); // when nothing was rendered, the page closes with it pending
    // As the REPL's export does (website/src/repl/useReplContext.jsx, handleExport): evaluate
    // without playing, stop the scheduler, render the pattern from its cps.
    failed = await page.evaluate(async (o) => {
      const { strudel, prebake, extra, unfetched } = window.haskapStrudel;
      // As in the REPL, only double-quoted and backtick strings are mini notation.
      const repl = await strudel.initStrudel({
        miniAllStrings: false,
        prebake: async () => {
          try {
            await prebake();
          } catch (e) {
            console.log(`[render] some of the REPL's default sounds could not be loaded ` +
              `(${e.message}); patterns that use them will not sound`);
            await unfetched();
          }
          await strudel.evalScope(...extra);
        },
      });
      await repl.evaluate(o.code, false);
      repl.scheduler.stop();
      if (repl.state.evalError) return String(repl.state.evalError.message || repl.state.evalError);
      if (!repl.state.pattern) return "the code made no pattern";
      const cps = o.cps ?? repl.scheduler.cps;
      await strudel.renderPatternAudio(repl.state.pattern, cps, o.begin, o.end, o.sampleRate,
        o.poly, o.multi, "render");
      return "";
    }, { ...o, code });
    if (!failed) {
      const d = await download;
      await d.saveAs(resolve(o.out));
    }
  } finally {
    await browser.close();
    server.close();
  }
  if (failed) {
    process.stderr.write(`Strudel could not render the pattern: ${failed}\n`);
    process.exit(1);
  }
  const head = (await readFile(o.out)).subarray(0, 44);
  const seconds = (head.readUInt32LE(40) / head.readUInt32LE(28)).toFixed(2);
  process.stdout.write(`rendered ${o.end - o.begin} cycles (${seconds} s) to ${o.out}\n`);
}

main().catch((e) => {
  process.stderr.write(`${e.stack || e}\n`);
  process.exit(1);
});
