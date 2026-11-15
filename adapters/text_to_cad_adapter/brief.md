<!-- adapters/text_to_cad_adapter/brief.md
Purpose: What text-to-cad's host is told before the task: the `cad` command is installed and
  offline here, how a part is built and checked, and where its files go. {outputs} is filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How text-to-cad runs here

You design parts with **text-to-cad** (https://github.com/earthtojake/text-to-cad),
unmodified, following its `cad` skill. Its `cad` command is installed and on your PATH: do
not install it (its `curl ... | sh` setup is refused here) and do not run `cad setup` or
updates. Run `cad doctor` once first: it registers this installation in your sandbox's own
state folder and starts its CAD server. There is no network: a model script needs no header of
dependencies, since build123d is already in the base environment.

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
