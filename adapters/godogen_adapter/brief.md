<!-- adapters/godogen_adapter/brief.md
Purpose: What godogen's host is told before the task: publish godogen's runtime with its own
  publish.sh, what the sandbox has, and where the playable web build goes. {source},
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How godogen runs here

You are running **godogen** (https://github.com/htdt/godogen), unmodified. Its source is at
`{source}` (read-only). Build the game the task at the end asks for, following godogen.

## 1. Publish godogen's runtime into this folder first

Run godogen's own publisher once, exactly as given:

    bash {source}/publish.sh --engine godot-gdscript --agent claude --out .

It writes `CLAUDE.md` (godogen's runtime, written for Claude Code: follow it whichever agent
you are) and `godot-gdscript.md` (the Godot guide) here.
Read both, then follow them for the task. Its warning about `.godogen_assets` is expected.

## 2. What this sandbox has, and what it does not

- **Godot 4.7.2** (the standard build, GDScript) is `godot` on your PATH. Run every `godot`
  call under `timeout`, as the guide says.
- **No network and no asset generators.** godogen's asset-gen tools and its paid APIs are not
  available here: do not try them and do not ask about paid generation. Make every asset in
  code: shapes, procedural meshes, colours, generated textures, fonts Godot ships with.
- **A virtual display with software rendering.** Run Godot with
  `--rendering-driver opengl3` when it must draw (screenshots, movie frames); hardware Vulkan
  and video encoding are not available, so do not make the proof video. Instead, save one
  screenshot of the game in action as `{outputs}/screenshot.png` (for example from a capture
  `SceneTree` script that runs a few frames and saves `get_viewport().get_texture().get_image()`).
- Keep the run small: a compact, working game beats an ambitious unfinished one.

## 3. Deliver a playable web build

When the game passes the guide's build gate (import, `--check-only` on each script, a headless
run whose log has no `SCRIPT ERROR`), export it for the Web with Godot's own exporter:

- Add `export_presets.cfg` with one preset: `name="Web"`, `platform="Web"`, `runnable=true`,
  `export_path="{outputs}/web/index.html"`, and in its options
  `variant/thread_support=false`,
  `custom_template/release="{install}/templates/web_nothreads_release.zip"`,
  `custom_template/debug="{install}/templates/web_nothreads_debug.zip"`.
- Then: `mkdir -p {outputs}/web && timeout 600 godot --headless --path . --export-release "Web" {outputs}/web/index.html`
- Check that `{outputs}/web/` holds `index.html`, `index.js`, `index.wasm` and `index.pck`.

Keep the Godot project itself (`project.godot`, scenes, scripts, the scene builders) in this
folder: it is the game's source. Finish with a short summary of what the game is and how to
play it (its controls).

## The task
