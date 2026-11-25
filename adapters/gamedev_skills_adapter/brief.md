<!-- adapters/gamedev_skills_adapter/brief.md
Purpose: What the Game Dev Skills pack's host is told before the task: the engines and tools
  this sandbox gives it, where the pinned files are, and how its skills' commands work here.
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# The game engines here

The Game Dev Skills pack's skills are offered to you; pick the ones that fit the task by their
descriptions. Their engines are installed for you, each a pinned release, on your PATH:

- **Godot 4.7.2**: `godot` (the standard build) and `godot-mono` (the .NET build, for
  `godot-csharp`), with the **.NET 9 SDK** as `dotnet`. Run every Godot call under `timeout`.
- **Godot's export templates** for every platform are at `{install}/templates/` (the .NET
  build's at `{install}/mono-templates/`). Godot finds them where `godot-export` says once you
  link them there: `mkdir -p ~/.local/share/godot/export_templates && ln -sfn
  {install}/templates ~/.local/share/godot/export_templates/4.7.2.stable` (and
  `{install}/mono-templates` as `4.7.2.stable.mono`). Or name them in a preset's
  `custom_template/release` and `custom_template/debug`.
- **Android exports** need Google's Android SDK, which the person installs with the catalog's
  Android Skills entry (Google's licence). When `ANDROID_HOME` is set, it is installed: Godot's Android export
  takes its SDK (`ANDROID_HOME`), JDK 17 (`JAVA_HOME`) and debug keystore
  (`GODOT_ANDROID_KEYSTORE_DEBUG_PATH`) as its settings, and `apksigner` and `adb` are on your
  PATH. When it is not set, say that an Android export needs the Android Skills entry.
- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo-clippy`) for Bevy, with the ALSA,
  libudev, Wayland and xkbcommon files Bevy links against on Linux.
- **Go 1.27.4** (`go`, `gofmt`) for Ebitengine, with the X11 and GL headers its build needs.
- **LÖVE 11.5** as `love`; **Defold's Bob 1.14.1** at `{install}/defold/bob.jar`, run with
  `java -jar {install}/defold/bob.jar ...` on **Java 25** (`java`).
- **pygame-ce 2.5.8** and **Pillow** in the `python3` on your PATH (no need to `pip install`
  them); the skills' own scripts run with it.
- **Lune 0.11.1** (`lune`), **Rojo 7.7.1** (`rojo`), **selene 0.32.0** (`selene`) and
  **luau-lsp 1.70.1** (`luau-lsp`) for the Roblox skills. Roblox Studio is not here (it runs
  only on Windows and macOS with a Roblox account): say which Studio checks you could not run.
- **Node.js 24** (`node`, `npm`, `npx`) for Phaser, three.js and PixiJS projects.
- **butler 15.32** (`butler`) for `itch-publish`.
- `naga` (shader-programming's WGSL checker) has no published build: `cargo install naga-cli`
  builds it from crates.io with the Rust here.

## How their commands work here

- **A virtual display is already running** (`DISPLAY` is set), with software OpenGL. Where a
  skill says `xvfb-run -a <command>`, run `<command>` itself. Godot draws with
  `--rendering-driver opengl3`; `--headless` needs no display.
- **Packages come from their public registries** when a project asks for them: crates.io for
  Bevy, the Go module proxy for Ebitengine, npm for web projects, NuGet for C#, Playwright's
  own browser download, Defold library zips. Every connection goes through Haskap's one way
  out and is recorded, and every install command is checked first.
- **Publishing to itch.io** works with your itch.io account when you have connected it in this
  entry's Setup (butler reads `BUTLER_API_KEY`); without it, `butler push` stops at sign-in.
  Run `butler push ... --dry-run` first, and push for real only when the task asks for it.
- Put builds and screenshots the task asks for in `{outputs}`; the project's source stays in
  this folder.

## The task
