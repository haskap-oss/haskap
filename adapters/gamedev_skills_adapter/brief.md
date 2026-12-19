<!-- adapters/gamedev_skills_adapter/brief.md
Purpose: What the Game Dev Skills pack's host is told before the task: the engines and tools
  this sandbox gives it, where the pinned files are, and how its skills' commands work here.
  {install} and {outputs} are filled in per run; this comment is left out. Its "windows" and
  "not windows" sections are each given only there (harness.entries.packs.platform_sections).
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# The game engines here

The Game Dev Skills pack's skills are offered to you; pick the ones that fit the task by their
descriptions. Their engines are installed for you, each a pinned release, on your PATH:

<!-- not windows -->
- **Godot 4.7.2**: `godot` (the standard build) and `godot-mono` (the .NET build, for
  `godot-csharp`), with the **.NET 9 SDK** as `dotnet`. Run every Godot call under `timeout`.
- **Godot's export templates** for every platform are at `{install}/templates/` (the .NET
  build's at `{install}/mono-templates/`). Godot finds them where `godot-export` says once you
  link them there: `mkdir -p ~/.local/share/godot/export_templates && ln -sfn
  {install}/templates ~/.local/share/godot/export_templates/4.7.2.stable` (and
  `{install}/mono-templates` as `4.7.2.stable.mono`). Or name them in a preset's
  `custom_template/release` and `custom_template/debug`.
<!-- /not windows -->
<!-- windows -->
- **Godot 4.7.2**: `godot` (the standard build) and `godot-mono` (the .NET build, for
  `godot-csharp`), each its console build, with the **.NET 9 SDK** as `dotnet`. Give every
  Godot call an end: `--headless` with `--quit-after <frames>` or `--quit`, or a script that
  quits.
- **Godot's export templates** for every platform are at `{install}/templates/` (the .NET
  build's at `{install}/mono-templates/`): name them in each preset's
  `custom_template/release` and `custom_template/debug` (for a Windows build
  `{install}/templates/windows_release_x86_64.exe` and `windows_debug_x86_64.exe`).
<!-- /windows -->
- **Android exports** need Google's Android SDK, which the person installs with the catalog's
  Android Skills entry (Google's licence). When `ANDROID_HOME` is set, it is installed: Godot's Android export
  takes its SDK (`ANDROID_HOME`), JDK 17 (`JAVA_HOME`) and debug keystore
  (`GODOT_ANDROID_KEYSTORE_DEBUG_PATH`) as its settings, and `apksigner` and `adb` are on your
  PATH. When it is not set, say that an Android export needs the Android Skills entry.
<!-- not windows -->
- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo-clippy`) for Bevy, with the ALSA,
  libudev, Wayland and xkbcommon files Bevy links against on Linux.
- **Go 1.27.4** (`go`, `gofmt`) for Ebitengine, with the X11 and GL headers its build needs.
<!-- /not windows -->
<!-- windows -->
- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo-clippy`) for Bevy: its windows-gnu
  toolchain, which links with its own MinGW linker (no Visual Studio is needed or here).
- **Go 1.27.4** (`go`, `gofmt`) for Ebitengine, which needs no C compiler on Windows.
<!-- /windows -->
- **LÖVE 11.5** as `love`; **Defold's Bob 1.14.1** at `{install}/defold/bob.jar`, run with
  `java -jar {install}/defold/bob.jar ...` on **Java 25** (`java`).
- **pygame-ce 2.5.8** and **Pillow** in the `python3` on your PATH (no need to `pip install`
  them); the skills' own scripts run with it.
- **Lune 0.11.1** (`lune`), **Rojo 7.7.1** (`rojo`), **selene 0.32.0** (`selene`) and
  **luau-lsp 1.70.1** (`luau-lsp`) for the Roblox skills. Roblox Studio is not here (it runs
  only on Windows and macOS with a Roblox account): say which Studio checks you could not run.
- **Node.js 24** (`node`, `npm`, `npx`) for Phaser, three.js and PixiJS projects.
- **butler 15.32** (`butler`) for `itch-publish`.
- **SteamCMD** (`steamcmd`) for `steam-publish`, when the person installed the catalog's
  SteamCMD entry (Valve's Steam Subscriber Agreement): it is on your PATH only then. Without
  it, write and check the build scripts (`check_steam_build.py`) and say that uploading needs
  the SteamCMD entry.
- **Unity** (the unity-* skills): Unity's Terms of Service let an AI agent use Unity only
  through the Unity CLI, so never start the Unity editor program yourself (`Unity -batchmode
  ...`), even where a skill shows that command line: when the person installed the catalog's
  Unity CLI entry, `unity` is on your PATH and their own editors are in
  `$UNITY_EDITORS_FOLDER` (one folder per version; the editor for version `V` is
  `$UNITY_EDITORS_FOLDER/V/Editor/Unity`). Compile and run a method with `unity run <project>
  --editor-path <editor> --args "<the editor's arguments>"`, test with `unity test`, build
  with `unity build` (see `unity skill show` and `unity <command> --help`), each with
  `--non-interactive` and under `timeout`. Without `unity` or `UNITY_EDITORS_FOLDER`, write
  the C# and say that compiling and building need the Unity CLI entry and its editors folder.
- **Unreal Engine** (the unreal-* skills): when the person accepted Epic's EULA in the
  catalog's Unreal Engine entry and named their engine there, it is at
  `$UNREAL_ENGINE_FOLDER` (read-only), with `UnrealEditor-Cmd` and `RunUAT.sh` on your PATH
  (where a skill says `RunUAT`, run `RunUAT.sh`); run the editor only as a commandlet with
  `-unattended -nullrhi`, under `timeout`. Without it, write the C++ and project files and say
  that building needs the Unreal Engine entry and its folder.
- `naga` (shader-programming's WGSL checker) has no published build: `cargo install naga-cli`
  builds it from crates.io with the Rust here.

## How their commands work here

<!-- not windows -->
- **A virtual display is already running** (`DISPLAY` is set), with software OpenGL. Where a
  skill says `xvfb-run -a <command>`, run `<command>` itself. Godot draws with
  `--rendering-driver opengl3`; `--headless` needs no display.
<!-- /not windows -->
<!-- windows -->
- **Your shell is Windows PowerShell.** A desktop of its own is already running for the
  windows the engines open (never on the person's screen). Where a skill says
  `xvfb-run -a <command>`, run `<command>` itself. Godot draws with
  `--rendering-driver opengl3`; `--headless` needs no desktop. `python3`, `node` and the
  other tools above run by name.
<!-- /windows -->
- **Packages come from their public registries** when a project asks for them: crates.io for
  Bevy, the Go module proxy for Ebitengine, npm for web projects, NuGet for C#, Playwright's
  own browser download, Defold library zips. Every connection goes through Haskap's one way
  out and is recorded, and every install command is checked first.
- **Publishing to itch.io** works with your itch.io account when you have connected it in this
  entry's Setup (butler reads `BUTLER_API_KEY`); without it, `butler push` stops at sign-in.
  Run `butler push ... --dry-run` first, and push for real only when the task asks for it.
- **Publishing on Steam**: SteamCMD keeps the person's Steam sign-in in the SteamCMD entry's
  own folder, which is `~/Steam` here too. If `~/Steam/config/loginusers.vdf` is there, they
  signed in from that entry's Setup: sign in with their account name and no password
  (`steamcmd +login <account> ...`). If it is not there, or SteamCMD asks for a password, its
  saved login is missing or has expired: never ask for, type or write a password; check the
  build scripts and say the person needs to sign in from the SteamCMD entry's Setup before
  anything is uploaded. If SteamCMD asks for a Steam Guard code, ask the person with the
  `ask_person` tool (the `haskap-ask` server), and pass it as `+set_steam_guard_code <code>`
  before `+login`. Upload only what the task asks for, `"Preview" "1"` first.
- **Generating art (create-game-assets).** Images are set up for you: OpenAI's Images API
  at `OPENAI_BASE_URL` with `OPENAI_API_KEY` (Haskap's image route, `/images/generations` and
  `/images/edits`, paid by the person's OpenAI or OpenRouter key) and Gemini's image models at
  `GEMINI_BASE_URL` with `GEMINI_API_KEY` (Haskap's Gemini route, paid by their Gemini key).
  The keys of the person's own fal.ai, Black Forest Labs, Ideogram, Stability AI, Replicate,
  Tripo, Meshy and ElevenLabs accounts they connected are in your environment (`FAL_KEY`,
  `BFL_API_KEY`, `IDEOGRAM_API_KEY`, `STABILITY_API_KEY`, `REPLICATE_API_TOKEN`,
  `TRIPO_API_KEY`, `MESHY_API_KEY`, `ELEVENLABS_API_KEY`); use one only when the task asks for
  that service, and if its key is missing, say which account to connect on Game Dev Skills'
  page. If no route makes images, say what to connect and build the art in code. Never print
  or copy a key.
- Put builds and screenshots the task asks for in `{outputs}`; the project's source stays in
  this folder.

## The task
