<!-- adapters/frontend_slides_adapter/brief.md
Purpose: What Frontend Slides' host is told before the task: where its skill is, that it asks
  the person where the skill asks (its content questions, its outline check and its style
  pick) through Haskap's ask_person tool, and how the person sees its style previews (the
  run's live preview). {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Frontend Slides runs here

Its skill is in `{source}/plugins/frontend-slides/skills/frontend-slides/`, read-only; follow
it as it is written.

- **Ask the person where the skill asks.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run
  page and waits for the answer, the run held meanwhile. That is its structured-question
  mechanism: Phase 1's questions (purpose, length, content, density) go together in one
  question, numbered, with the person's own words as the answer; its outline check and its
  style pick (Step 2.1) are questions with its options as the choices. Ask what the task does
  not already answer; if no answer comes, decide from the task and say what you chose and why
  in your summary.
- **Show its previews before the pick.** After writing the three previews in
  `.frontend-slides/slide-previews/`, serve that folder on a local port (for example
  `python3 -m http.server 8000 --bind 127.0.0.1 --directory .frontend-slides/slide-previews`,
  started in the background). The person opens it from the run's page ("Open live preview");
  name each preview's file and its style in the style question, then stop the server once
  they have picked.
- **Its PowerPoint conversion works.** `python` on your PATH has python-pptx: run
  `python {source}/plugins/frontend-slides/skills/frontend-slides/scripts/extract-pptx.py
  <input.pptx> <output_dir>` as its Phase 4 says; do not install anything.
- **Work in the working copy.** Write the deck there as one HTML file, as the skill says, and
  finish with a short summary of the style chosen and the slides.

## The task
