<!-- adapters/anthropic_skills_adapter/brief.md
Purpose: What Anthropic Skills' host is told before the task: its Python for canvas-design,
  no network, and that nobody is there to answer its questions. {source} is filled in per run;
  this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Anthropic Skills runs here

Its skills are in `{source}/skills/<skill>/`, read-only. `python3` on your PATH is the
pack's own Python with Pillow, reportlab and numpy already installed, for canvas-design's
.png and .pdf pieces (its fonts are in `{source}/skills/canvas-design/canvas-fonts/`): do not
install anything.

- **No network.** Do not fetch pages, fonts or pictures. algorithmic-art's page may load
  p5.js from its CDN when the person opens it; nothing else is fetched.
- **Nobody is there to answer questions.** Where a skill would ask, decide from the task and
  say what you chose in your summary.
- **Work in the working copy.** Write every file you make there.

## The task
