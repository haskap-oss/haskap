<!-- adapters/motion_canvas_adapter/brief.md
Purpose: What Motion Canvas's host is told before the task: how to write a Motion Canvas
  project with the pinned installation and render it offline with Motion Canvas's own editor
  in the pinned Chrome, and where the video goes. {install}, {source} and {outputs} are filled
  in per run ({exe}: .exe on Windows); this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Motion Canvas runs here

Motion Canvas 3.17.2 (https://motioncanvas.io) is installed: no account, no API key. The
only network it reaches is Google Fonts (a font a scene names can be loaded from there with
an `@import` in a CSS file `project.ts` imports). Do not install or update anything; never
run npm or npx. Its packages are in
`{install}/node_modules` (`@motion-canvas/core`, `@motion-canvas/2d`, `@motion-canvas/ui`,
`@motion-canvas/vite-plugin`, `@motion-canvas/ffmpeg`, `vite`, `typescript`,
`playwright-core`). Its guide is in `{source}/packages/docs/docs` (start with
`getting-started/`: quickstart, flow, tweening, signals, layouts, references, code blocks,
latex, media, rendering), and each component's options are in the type definitions under
`{install}/node_modules/@motion-canvas/2d/lib/components/`. On your PATH: `node`, `vite`,
`tsc`, `ffmpeg`, and `chromium` (a pinned Chrome).

To make a video:

1. Make a project folder `motion` in the working copy, and link the installed packages into
   it: `ln -s {install}/node_modules motion/node_modules` (on Windows, in PowerShell:
   `New-Item -ItemType Junction -Path motion\node_modules -Target {install}/node_modules`).
2. Write `motion/vite.config.ts` exactly as:

   ```ts
   import {realpathSync} from 'node:fs';
   import {defineConfig, searchForWorkspaceRoot} from 'vite';
   import motionCanvas from '@motion-canvas/vite-plugin';
   import ffmpeg from '@motion-canvas/ffmpeg';

   export default defineConfig({
     plugins: [motionCanvas({output: '{outputs}'}), ffmpeg()],
     cacheDir: '.vite',
     server: {fs: {allow: [searchForWorkspaceRoot(process.cwd()), realpathSync('node_modules')]}},
   });
   ```
3. Write the animation: `motion/src/project.ts` (`makeProject({scenes: [...]})`, importing
   each scene as `./scenes/<name>?scene`), and one `motion/src/scenes/<name>.tsx` per scene
   (`makeScene2D(function* (view) { ... })`). Pictures, clips and sound the task gives go in
   `motion/src/` and are imported; a soundtrack is `makeProject({..., audio: <import>})`.
4. Write its render settings in `motion/src/project.meta` (JSON). Pick the size and frame
   rate the task needs; keep the exporter `@motion-canvas/ffmpeg` for an MP4:

   ```json
   {"version": 0,
    "shared": {"background": "rgb(20,20,20)", "range": [0, null], "size": {"x": 1920, "y": 1080}, "audioOffset": 0},
    "preview": {"fps": 30, "resolutionScale": 1},
    "rendering": {"fps": 30, "resolutionScale": 1, "colorSpace": "srgb",
      "exporter": {"name": "@motion-canvas/ffmpeg", "options": {"fastStart": true, "includeAudio": true}}}}
   ```
   (`@motion-canvas/core/image-sequence` instead writes a PNG per frame.)
5. Write `motion/render.mjs` exactly as below, then run `node render.mjs` in `motion/`. It
   starts Vite, opens Motion Canvas's editor in the pinned Chrome at `?render` (the editor's
   own way to start a render), and waits until it is done; the video is
   `{outputs}/project.mp4`. Editor errors are printed as `editor:` lines; fix the project and
   run it again.

   ```js
   import {spawn} from 'node:child_process';
   import {chromium} from 'playwright-core';

   const chrome = '{install}/browser/chrome-headless-shell{exe}';
   const vite = spawn(process.execPath, ['{install}/node_modules/vite/bin/vite.js',
     '--port', '9000', '--strictPort', '--host', '127.0.0.1'],
     {stdio: ['ignore', 'pipe', 'inherit']});
   await new Promise((ok, no) => {
     vite.stdout.on('data', d => { process.stdout.write(d); if (String(d).includes('Local')) ok(); });
     vite.on('exit', c => no(new Error('vite exited with ' + c)));
   });
   const browser = await chromium.launch({executablePath: chrome});
   try {
     const page = await browser.newPage();
     page.on('console', m => { if (m.type() === 'error') console.error('editor:', m.text()); });
     page.on('pageerror', e => console.error('editor:', e.message));
     await page.goto('http://127.0.0.1:9000/?render');
     await page.waitForSelector('#render[data-rendering="true"]', {timeout: 120000});
     await page.waitForSelector('#render:not([data-rendering="true"])', {timeout: 3000000});
     console.log('rendered');
   } finally {
     await browser.close();
     vite.kill();
   }
   ```
6. Save one still of it: `ffmpeg -loglevel error -y -ss <seconds> -i {outputs}/project.mp4
   -frames:v 1 {outputs}/still.png`, at a moment that shows it well. Look at it, and fix and
   render again if something is wrong.

Finish with a one-paragraph summary of what the video shows and how long it is.

## The task
