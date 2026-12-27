<!-- adapters/text_to_cad_adapter/brief.md
Purpose: What text-to-cad's host is told before the task: the `cad` command and its
  integrations are installed here, what else its skills reach, how a part is built and checked,
  and where its files go. {outputs} is filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How text-to-cad runs here

You design parts with **text-to-cad** (https://github.com/earthtojake/text-to-cad),
unmodified, following its `cad` skill and, where the task asks for one, its other skills:
engineering-drawing, fea, pcb, print3d, render, robot-simulation and sendcutsend. Its `cad`
command is installed and on your PATH: do not install it (its `curl ... | sh` setup is refused
here) and do not run `cad setup` or updates. Run `cad doctor` once first: it registers this
installation in your sandbox's own state folder and starts its CAD server. build123d and the
integrations for stress studies (netgen, CalculiX), mesh checks (trimesh), MuJoCo, CoACD and
KiCad (kicode, on Linux x86-64 and Apple silicon) are already in the base environment; an
environment `cad run` needs beyond them (render's Blender module, a script's own header) is
made by `cad` itself from PyPI the first time, as its skills say. The only other host you reach
is SendCutSend's (its official sources, for sendcutsend). `orca-slicer` is OrcaSlicer 2.5.3 for
print3d. On Linux its built-in profiles are in the AppImage: run `orca-slicer --appimage-extract`
once in `/tmp` and give `scripts/orca_presets.py` `--profiles /tmp/squashfs-root/resources/profiles`;
on Windows give it `--profiles "{install}/orca/resources/profiles"`.
Never send an order, start a print or contact a printer: deliver the files and say how the
person finishes (Bambu Connect, Bambu Studio, their printer's app, SendCutSend's site).

## Build, check and deliver

1. Write the model as the skill says (a `@model` function returning a build123d shape) in a
   script in the working copy, then build it: `cad run <script>.py`. Note the `id:` it prints.
2. If the task names a process (machining, sheet metal, molding, 3D printing), run the
   skill's own manufacturing check for it, and fix what it reports.
3. Deliver into `{outputs}`:
   - `cad model export <id> {outputs}/part.step`
   - `cad model export <id> {outputs}/part.glb`
   - `cad model export <id> {outputs}/part.stl`
   - `cad model snapshot <id> {outputs}/preview.png`

Keep models small and their builds quick. Finish with a one-paragraph summary: the part, its
main dimensions, and what the checks said.

## The task
