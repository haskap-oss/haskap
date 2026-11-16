<!-- adapters/godogen_adapter/brief-babylon.md
Purpose: What godogen's host is told before a Babylon.js task (entry point make-game-babylon):
  publish godogen's runtime for its Babylon.js target, the pinned Node.js and Chrome Headless
  Shell, what the sandbox has, and where the web build and screenshot go. {source} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest entry point make-game-babylon's brief). -->
# How godogen runs here (Babylon.js)

You are running **godogen** (https://github.com/htdt/godogen), unmodified. Its source is at
`{source}` (read-only). Build the game the task at the end asks for, following godogen, with
**Babylon.js, Vite and TypeScript**.

## 1. Publish godogen's runtime into this folder first

Run godogen's own publisher once, exactly as given:

    bash {source}/publish.sh --engine babylon --agent claude --out .

It writes `CLAUDE.md` (godogen's runtime, written for Claude Code: follow it whichever agent
you are) and `babylon.md` (the Babylon.js guide) here. Read both, then follow them for the task.
Its warning about `.godogen_assets` is expected.

## 2. What this sandbox has, and what it does not

- **Node.js 24.21.0**: `node`, `npm`, `npx`. Packages (Babylon.js, Vite, TypeScript,
  playwright-core and anything the game uses) install from npm's registry at build time; the
  rest of the network is closed. Use only open-source packages.
- **Physics:** use one of Babylon.js's open-source physics plugins (Ammo.js or Cannon.js:
  `ammo.js` or `cannon-es` from npm). Not Havok (`@babylonjs/havok`): its engine is a binary
  without its source, and Haskap uses only open-source software.
- **Nothing can answer a prompt:** pass every answer as an option (`--yes`, the template
  named), and when a scaffolder still asks (a folder that is not empty), write the few files a
  Vite + TypeScript project needs yourself (`package.json`, `index.html`, `tsconfig.json`,
  `src/main.ts`).
- **A browser for captures:** the Chrome Headless Shell is `chrome-headless-shell` on your
  PATH (`export CHROME_BIN=$(command -v chrome-headless-shell)`). With `playwright-core`,
  launch it as `chromium.launch({ executablePath: process.env.CHROME_BIN, args:
  ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] })`. WebGL renders in software
  here (SwiftShader): that is expected, keep scenes modest. Serve the game on 127.0.0.1 (the
  dev server or `npx vite preview --host 127.0.0.1`) while you capture, and stop it after.
  Nobody watches a dev server here: do not leave one running.
- **No asset generators.** godogen's asset-gen tools and its paid APIs are not available here:
  do not try them and do not ask about paid generation. Make every asset in code.
- Video encoding is not available, so do not make the proof video. Instead, save one
  screenshot of the game in action as `{outputs}/screenshot.png`.
- Keep the run small: a compact, working game beats an ambitious unfinished one.

## 3. Deliver a playable web build

When the game passes the guide's build checks (`npm run build`) and your capture shows it
running, build it once more for delivery, with relative paths so it plays from any folder:

    npx vite build --base ./ --outDir {outputs}/web --emptyOutDir

Check that `{outputs}/web/index.html` is there with its `assets/`. Keep the project itself
(`package.json`, `package-lock.json`, `index.html`, `src/`) in this folder: it is the
game's source; never commit `node_modules/`. Finish with a short summary of what the game is
and how to play it (its controls).

## The task
