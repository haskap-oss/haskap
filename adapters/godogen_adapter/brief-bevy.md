<!-- adapters/godogen_adapter/brief-bevy.md
Purpose: What godogen's host is told before a Bevy task (entry point make-game-bevy): publish
  godogen's runtime for its Bevy target, the pinned Rust toolchain, what the sandbox has, and
  where the screenshot goes. {source} and {outputs} are filled in per run; this comment is
  left out.
Used by: harness.entries.packs.brief (manifest entry point make-game-bevy's brief). -->
# How godogen runs here (Bevy)

You are running **godogen** (https://github.com/htdt/godogen), unmodified. Its source is at
`{source}` (read-only). Build the game the task at the end asks for, following godogen, in
**Rust with Bevy**.

## 1. Publish godogen's runtime into this folder first

Run godogen's own publisher once, exactly as given:

    bash {source}/publish.sh --engine bevy --agent claude --out .

It writes `CLAUDE.md` (godogen's runtime, written for Claude Code: follow it whichever agent
you are) and `bevy.md` (the Bevy guide) here. Read both, then follow them for the task. Its
warning about `.godogen_assets` is expected.

## 2. What this sandbox has, and what it does not

- **Rust 1.99.1**: `cargo`, `rustc`, `rustfmt` (`cargo fmt`). Crates (Bevy and anything the
  game uses) download from crates.io at build time; the rest of the network is closed. Use
  only open-source crates. The ALSA, libudev, Wayland and xkbcommon files Bevy links against
  are installed with the toolchain and already found by its builds: change nothing about pkg-config or linking.
- **Builds are slow here**: Cargo runs two compiler jobs at a time. Build once with
  `cargo build` and reuse it; prefer `cargo check` while iterating. Keep Bevy's default
  features.
- **No asset generators.** godogen's asset-gen tools and its paid APIs are not available here:
  do not try them and do not ask about paid generation. Make every asset in code: Bevy's
  meshes, colours and generated textures.
- **A virtual display with software rendering** (Vulkan through llvmpipe). Use the guide's
  offscreen capture binary; video encoding is not available, so do not make the proof video.
  Instead, save one frame of the game in action as `{outputs}/screenshot.png`.
- Nothing can answer a prompt: pass every answer as an option.
- Keep the run small: a compact, working game beats an ambitious unfinished one.

## 3. Deliver

When the game passes the guide's build checks (`cargo fmt`, `cargo check`, `cargo build`) and
its capture runs, save the screenshot above. Keep the Cargo project (`Cargo.toml`,
`Cargo.lock`, `src/`, `assets/`) in this folder: it is the game's source; never commit
`target/`. Finish with a short summary of what the game is and how to play it (its controls).

## The task
