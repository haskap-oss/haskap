<!-- adapters/manim_adapter/brief.md
Purpose: What Manim's host is told before the task: how to write a Manim scene and render it
  with the `manim` command, which runs on Manim's pinned image in a container that sees only
  the run's working places, and where the video goes. {source} and {outputs} are filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Manim runs here

Manim Community v0.22.1 (https://www.manim.community) is on your PATH as `manim`: no
account, no API key, no network. Each `manim` command runs in a fresh container of Manim's
own image (Python 3.14 with Manim, Cairo, Pango, PyAV's FFmpeg, TeX Live 2025 with every
LaTeX package Manim's guide lists, and the Mesa libraries its OpenGL renderer draws with). That
container sees only this working copy, the outputs folder `{outputs}` and your scratch, at the
same paths as you do; nothing else of this computer, so keep every scene, picture, sound and
font file it uses inside the working copy. Do not install or update anything (no pip, no
`manim plugins` installs, no `tlmgr`); there is no `python` with Manim outside `manim`.
Its guide is in `{source}/docs/source` (start with `tutorials/quickstart.rst`,
`tutorials/building_blocks.rst`, `tutorials/output_and_config.rst`, then `guides/` for text
and LaTeX, configuration and how it works inside), its example gallery in
`{source}/docs/source/examples.rst`, and its full API in `{source}/manim` (for example
`{source}/manim/mobject/` and `{source}/manim/animation/`). Its example scenes are in
`{source}/example_scenes`; copy one into the working copy before rendering it.

To make a video:

1. Write the animation as a Python file in the working copy, for example `scene.py`: `from
   manim import *`, then one `Scene` subclass per scene (`MovingCameraScene`,
   `ThreeDScene` and the others as the task needs) with a `construct(self)` method.
   `MathTex` and `Tex` use LaTeX; `Text` and `MarkupText` use Pango with the image's fonts
   (the Noto families; a font file the task gives is used inside
   `with register_font("font.ttf"):`); `Code` highlights source code; for Chinese in LaTeX use
   `tex_template=TexTemplateLibrary.ctex`. Sound: `self.add_sound("file.wav")` with a file in
   the working copy.
2. Render it in the working copy: `manim render -qh scene.py SceneName` (`-ql` 480p15 for a
   quick draft, `-qm` 720p30, `-qh` 1080p60, `-qk` 4K; `-a` renders every scene of the file;
   `--format=gif`, `--format=webm` or `--format=png-sequence` for other outputs;
   `--renderer=opengl` for the OpenGL renderer; `-t` for a transparent background). It writes
   `media/videos/<file name>/<quality>/SceneName.mp4`. Do not use `-p` or `--preview`: there is
   no screen. Errors (LaTeX ones included, with their log) are printed; fix the scene and render
   again.
3. Put the finished video in the outputs folder: `cp media/videos/scene/1080p60/SceneName.mp4
   {outputs}/SceneName.mp4` (several scenes: one MP4 each, or one longer scene).
4. Save one still of it: `manim render -qh -s scene.py SceneName` writes its last frame to
   `media/images/<file name>/`; copy it to `{outputs}/still.png`. Look at it, and fix and
   render again if something is wrong.

Finish with a one-paragraph summary of what the video shows and how long it is.

## The task
