<!-- adapters/godogen_adapter/brief-csharp.md
Purpose: What godogen's host is told before a Godot C# task (entry point make-game-csharp):
  publish godogen's runtime for its Godot .NET target, the pinned .NET toolchain, what the
  sandbox has, and where the screenshot goes. {source}, {install} and {outputs} are filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest entry point make-game-csharp's brief). -->
# How godogen runs here (Godot C#)

You are running **godogen** (https://github.com/htdt/godogen), unmodified. Its source is at
`{source}` (read-only). Build the game the task at the end asks for, following godogen, in
**C# on Godot's .NET build**.

## 1. Publish godogen's runtime into this folder first

Run godogen's own publisher once, exactly as given:

    bash {source}/publish.sh --engine godot --agent claude --out .

It writes `CLAUDE.md` (godogen's runtime, written for Claude Code: follow it whichever agent
you are) and `godot.md` (the Godot C# guide) here. Read both, then follow them for the task.
Its warning about `.godogen_assets` is expected. When `$GODOGEN_ASSETS` is set, this run has
godogen_assets' local generators (below): record its checkout first, as godogen's
setup.md says, in a copy of godogen (its source here is read-only), and publish from
that copy instead:

    cp -r {source} /tmp/godogen && echo "$GODOGEN_ASSETS" > /tmp/godogen/.godogen_assets
    bash /tmp/godogen/publish.sh --engine godot --agent claude --out .

## 2. What this sandbox has, and what it does not

- **Godot 4.7.2, .NET build** is `godot-mono` on your PATH: wherever the guide says `godot`,
  run `godot-mono` (the plain `godot` is the GDScript-only build and cannot run C#). Run every
  call under `timeout`, as the guide says.
- **The .NET 9 SDK** (9.0.319) is `dotnet`. In the `.csproj` use `Godot.NET.Sdk/4.7.2` and
  `<TargetFramework>net9.0</TargetFramework>`.
- **Packages:** NuGet packages (Godot's own SDK packages and any library the game uses)
  restore from nuget.org at build time; the rest of the network is closed. Godot's own
  packages are also at `{install}/mono/GodotSharp/Tools/nupkgs`. Use only open-source
  packages.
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
  Its Python (xai-sdk, google-genai, rembg, pymatting) is the `python3` on your PATH,
  rembg's model is already installed, and `ffmpeg`, `ffprobe`, `magick` and `tripo` are on your PATH. Gemini
  images, TTS and Lyria go through Haskap's Gemini route on the person's Gemini API key
  (`GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL` are set for you); Grok images and sprite video need the person's xAI account (`XAI_API_KEY`), and Tripo
  3D their Tripo account (`TRIPO_API_KEY`), each connected on Godogen's page. Every call costs
  the person money: generate only what the task asks for, and if a key is missing, say which
  account to connect and make that asset in code.
- **A virtual display.** Run Godot with `--rendering-driver opengl3` for stills on software
  rendering. Make the proof video as the guide's Capture section says (Godot's movie writer,
  then the `ffmpeg` on your PATH) into `{outputs}/video.mp4` when the run has a GPU (hardware
  Vulkan, as the guide requires for video); without one, say so. Either way save one screenshot
  of the game in action as `{outputs}/screenshot.png` (for example from a capture
  `SceneTree` script that runs a few frames and saves
  `GetViewport().GetTexture().GetImage()`).
- Nothing can answer a prompt: pass every answer as an option.
- Keep the run small: a compact, working game beats an ambitious unfinished one.

## 3. Deliver

When the game passes the guide's build checks (`dotnet build`, `godot-mono --headless --import`,
a headless run with no errors), save the screenshot above. Keep the Godot project itself
(`project.godot`, the `.csproj`, scenes, scripts, the scene builders) in this folder: it is the
game's source. Finish with a short summary of what the game is and how to play it (its
controls).

## The task
