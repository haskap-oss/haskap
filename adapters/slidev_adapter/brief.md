<!-- adapters/slidev_adapter/brief.md
Purpose: What Slidev's host is told before the task: the `slidev` command, that everything is
  installed, how to export and build a deck here, and where the results go. {install},
  {source} and {outputs} are filled in per run ({exe}: .exe on Windows); this comment is left
  out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Slidev runs here

The `slidev` command (Slidev 53.1.0, https://github.com/slidevjs/slidev) is on your PATH. No
account or API key is needed. Your `slidev` skill describes its Markdown and every feature (its
references are in `{source}/skills/slidev/references`, the full documentation in
`{source}/docs`). Everything it needs is already installed: Node, Slidev, its official themes
(default, seriph, apple-basic, bricks, shibainu), the icon collections carbon, ph, mdi, logos,
twemoji and uim, and Playwright with a pinned Chrome for exporting. Skip the skill's setup
steps: do not run pnpm or `create slidev`, and do not install or update Slidev itself.

Another theme or add-on the task names or would be better for (Slidev's gallery:
`{source}/docs/resources`) comes from npm's registry: in the deck's folder,
`npm install slidev-theme-<name>` or `npm install slidev-addon-<name>` (an official one is
`@slidev/theme-<name>`), before you name it in the headmatter's `theme:` or `addons:`. Take only
one with an open-source licence, and say in your summary what you installed and its licence.

Slidev's own tools (`slidev-get-info`, `slidev-list-slides`, `slidev-get-slide`,
`slidev-update-slide`, `slidev-insert-slide`, `slidev-remove-slide`, `slidev-move-slide`) are among
your tools: use them to change a deck slide by slide once its file is written; `deck` names its
file when it is not `slides.md`.

To make the deck the task asks for:

1. Write it as Slidev Markdown in `slides.md` in the working copy, with any pictures it uses
   beside it (in `public/`).
2. Write `vite.config.mts` beside it exactly as follows, so Vite keeps its cache in the
   working copy and serves the installed packages' files (Slidev itself is read-only here):

   ```ts
   export default {
     plugins: [{
       name: 'installed-slidev', enforce: 'post',
       config: () => ({ cacheDir: '.vite-cache', server: { fs: { allow: ['{install}/node_modules'] } } }),
     }],
   }
   ```
3. Export and build it, each as a command of its own (the browser is
   `{install}/browser/chrome-headless-shell{exe}`):
   * `slidev export slides.md --format pdf --output {outputs}/slides --executable-path {install}/browser/chrome-headless-shell{exe}`
   * `slidev export slides.md --format pptx --output {outputs}/slides --executable-path {install}/browser/chrome-headless-shell{exe}`
   * pictures of its slides, to look at them: `slidev export slides.md --format png --output
     {outputs}/slides --executable-path {install}/browser/chrome-headless-shell{exe}`
   * the deck as a web app, in the working copy: `slidev build slides.md --out dist`
   Add `--with-clicks` to an export when each click's step should be its own page. Fix every
   problem it reports and run it again.
4. Look at the pictures of the slides, and fix what looks wrong.

The public web can be reached: a deck may show pictures, tweets (`<Tweet>`), videos (`<Youtube>`)
and other pages from their addresses, its web fonts come from Google Fonts and its PlantUML
diagrams from www.plantuml.com. Give an export of a deck that shows them time to load
(`--wait 3000`, or `--wait-until networkidle`), and look at its pictures for one that did not. A
picture the deck cannot do without is safer in `public/`. Do not start its dev server (`slidev`
with no command) or `--remote`.

Finish with a one-paragraph summary of the deck and which files you made.

## The task
