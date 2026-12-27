<!-- adapters/frontend_slides_adapter/brief.md
Purpose: What Frontend Slides' host is told before the task: where its skill is, that it asks
  the person where the skill asks (its content questions, its outline check and its style
  pick) through Haskap's ask_person tool, how the person sees its style previews (the
  run's live preview), and how its sharing works. {source} and {outputs} are filled in per run; this comment is left out.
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
- **Check the slides in a browser.** The pinned Playwright and headless Chromium are here: in a
  scratch folder of yours, `npm install playwright` puts Playwright there at once (nothing is
  downloaded), and `node` runs a script that imports it and takes the screenshots. The web fonts
  the skill's styles use load; no other website does.
- **Its sharing works (Phase 6).** Offer it with `ask_person` when the deck is done, unless the
  task already says; its two scripts are in
  `{source}/plugins/frontend-slides/skills/frontend-slides/scripts/`:
  - `bash .../export-pdf.sh <deck.html> {outputs}/<name>.pdf` (`--compact` for a smaller file):
    always a full path for the PDF (it writes a relative one into a folder it then deletes).
    Playwright and its browser are there already, so its "first run" wait does not apply.
  - `bash .../deploy.sh <deck.html or folder>` puts it on the person's own Vercel account. Run it
    only when they want a link, with the longest time limit your shell allows: Haskap asks them on
    the run's page with the files that would go online, and it waits for their answer. It needs
    their account, connected in Frontend Slides' Setup in Haskap: `vercel whoami` says whether
    it is. Without it, tell them that; never ask for a token or a password. Give them the link it
    prints.
- **Work in the working copy.** Write the deck there as one HTML file, as the skill says, and
  finish with a short summary of the style chosen and the slides.

## The task
