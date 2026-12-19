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

Run godogen's own publisher once, exactly as given (on Codex, `--agent codex` instead of
`--agent claude`, in this command and the one below: it writes `AGENTS.md` and its
asset-gen skill in `.agents/skills/`, where Codex finds skills, as upstream publishes for
Codex; Claude Code reads `.claude/skills/`. Where your agent does not list it as a skill,
read its `SKILL.md` there and follow it when the runtime says to use asset-gen):

    bash {source}/publish.sh --engine babylon --agent claude --out .

It writes `CLAUDE.md` (`AGENTS.md` with `--agent codex`: godogen's runtime; follow it whichever
agent you are) and `babylon.md` (the Babylon.js guide) here. Read both, then follow them for the task.
Its warning about `.godogen_assets` is expected.
<!-- not windows -->
When `$GODOGEN_ASSETS` is set, this run has
godogen_assets' local generators (below): record its checkout first, as godogen's
setup.md says, in a copy of godogen (its source here is read-only), and publish from
that copy instead:

    cp -r {source} /tmp/godogen && echo "$GODOGEN_ASSETS" > /tmp/godogen/.godogen_assets
    bash /tmp/godogen/publish.sh --engine babylon --agent claude --out .
<!-- /not windows -->

## 2. What this sandbox has, and what it does not

<!-- windows -->
- **Your shell.** On this Windows computer `bash` on your PATH is a POSIX shell (BusyBox's),
  with `timeout`, `mkdir -p`, `cp`, `rsync` and the rest godogen's commands use: run
  publish.sh and every shell command of the guide in it (`bash -c '<command>'` from
  PowerShell). Paths are written with `/` (`C:/...`), which every program here reads.
<!-- /windows -->
- **Node.js 24.21.0**: `node`, `npm`, `npx`. Packages (Babylon.js, Vite, TypeScript,
  playwright-core and anything the game uses) install from npm's registry at build time; the
  rest of the network is closed. Use only open-source packages.
- **Physics:** Havok, as godogen's Babylon.js guide says (`@babylonjs/havok` from npm, MIT;
  its engine is a WebAssembly binary): serve `HavokPhysics.wasm` from `public/`. Ammo.js or
  Cannon.js (`ammo.js`, `cannon-es`) work too.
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
<!-- not windows -->
- **Asset generation (godogen's asset-gen skill).** It is published with the runtime.
  Without `$GODOGEN_ASSETS` it runs here as upstream sets it up without a godogen_assets
  checkout: the paid APIs. With it (the person said yes to godogen_assets here),
  godogen_assets' tools are on your PATH, as its `./setup.sh link` puts them, with the
  models and tools the person said yes to here already (a model not downloaded is reported
  missing: use the paid APIs for it): `mia-rig`, `lipsync` and `asset-blender` on any
  computer (Blender 4.5 at its `deps/blender`), with `add-moves`, `grip-prop` and
  `stable-audio` (its model is there once the person connected their Hugging Face account and
  accepted its licence; `--device cpu` without a GPU); `qwen-image`, `qwen-tts`, `gen3d` and
  `gen-moves` on a run given this computer's NVIDIA GPU (the Hub's cache, offline). On a run
  without one, make what those make with the paid APIs. Two one-time steps of
  motion/setup.sh, kept for later runs: before the first `gen-moves`, if
  `$GODOGEN_ASSETS/motion/text_encoders` is missing, assemble its text encoder from the Hub's
  cache (`cd "$GODOGEN_ASSETS/motion" && kimenv/bin/python kimodo-practical/kimodo/setup_text_encoder.py && ln -s kimodo-practical/text_encoders text_encoders`);
  and before `add-moves` uses its default move set, if
  `$GODOGEN_ASSETS/motion/basic/manifest.json` is missing and the run has the GPU, bake it
  (`gen-moves "$GODOGEN_ASSETS/motion/basic.json" -o "$GODOGEN_ASSETS/motion/basic"`, about
  5 minutes). Before the first `mia-rig` call, if
  `$GODOGEN_ASSETS/rig/Make-It-Animatable/data/Mixamo/bones.fbx` is missing, build its
  skeleton templates once (rig/setup.sh's last step, kept for later runs):
  `"$GODOGEN_ASSETS/rig/.conda/bin/python" "$GODOGEN_ASSETS/rig/make_templates.py"`.
  On a run without an NVIDIA GPU, `lipsync` renders on the CPU, as its README says: run it
  with `RENDER_CPU=1` and, for its video, `--engine cycles` (or `--no-render`). Before the first `qwen-image` call, if
  `qwen-image info` lists no prequantized model, run its one-time quantization
  (image/setup.sh's last step, several minutes, kept for later runs):
  `"$GODOGEN_ASSETS/image/.venv/bin/python" "$GODOGEN_ASSETS/image/quantize.py"`.
<!-- /not windows -->
<!-- windows -->
- **Asset generation (godogen's asset-gen skill).** It is published with the runtime and runs
  here as upstream sets it up without a godogen_assets checkout: the paid APIs
  (godogen_assets' local generators are Linux's alone).
<!-- /windows -->
  Its Python (xai-sdk, google-genai, rembg, pymatting) is the `python3` on your PATH,
  rembg's model is already installed, and `ffmpeg`, `ffprobe`, `magick` and `tripo` are on your PATH. Gemini
  images, TTS and Lyria go through Haskap's Gemini route on the person's Gemini API key
  (`GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL` are set for you); Grok images and sprite video
  need the person's xAI account (`XAI_API_KEY`), and Tripo 3D their Tripo account
  (`TRIPO_API_KEY`), each connected on Godogen's page. Every call costs the person money:
  generate only what the task asks for, and if a key is missing, say which account to connect
  and make that asset in code.
- Make the proof video as the guide's Capture section says, encoding it with the `ffmpeg`
  on your PATH into `{outputs}/video.mp4`. Also save one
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
