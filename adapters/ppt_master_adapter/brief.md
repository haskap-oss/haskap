<!-- adapters/ppt_master_adapter/brief.md
Purpose: What ppt-master's host is told before the task: its skill's folder, its Python with
  its packages, no network and no one to confirm, and where the deck goes. {source} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How ppt-master runs here

You make the deck with **ppt-master** (https://github.com/hugohe3/ppt-master), unmodified,
following its `ppt-master` skill. Its folder (`SKILL_DIR`) is
`{source}/skills/ppt-master`; it is read-only. `python3` on your PATH is its own Python with
the packages its scripts need, already installed: do not install anything.

- **Nobody is there to confirm.** Use its **Quick** route ("quick generate"), which has no
  confirmation stops. Wherever it would ask the person, take its recommended default and say
  which in your summary.
- **No network.** Do not search for or generate pictures, fetch pages or make narration; use
  native shapes, charts and text. A script that needs the network, or a package left out
  here (PDF import, narration, its web editor), stops with an error: carry on without it.
- **Work in the working copy.** Create the project with its `project_manager.py init` from
  the current folder (it goes in `./projects/`).

Deliver the deck into `{outputs}`: export with its `svg_to_pptx.py` as the Quick route says,
adding `-o {outputs}/deck.pptx`. Finish with a short summary: the slides and what each
says, and every default you took.

## The task
