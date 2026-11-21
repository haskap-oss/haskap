<!-- adapters/anthropic_skills_adapter/brief.md
Purpose: What Anthropic Skills' host is told before the task: where its skills are, the
  programs and packages already installed for them, the little network it has, that it asks
  the person through Haskap's ask_person tool, and how its tools reach Anthropic's models on
  the run's grant (mcp-builder's evaluation, skill-creator's claude -p). {source} is filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Anthropic Skills runs here

Its skills are in `{source}/skills/<skill>/`, read-only; run their scripts from there (for
example `python3 {source}/skills/docx/scripts/office/soffice.py ...`). Everything they say is
preinstalled is: do not install it again.

- `python3` is the pack's own Python, with Pillow, reportlab, numpy, openpyxl, pandas,
  markitdown, python-pptx, lxml, defusedxml, pypdf, pdfplumber, pypdfium2, pdf2image,
  pytesseract, imageio, Playwright, anthropic and mcp.
- `node` (with `npm`, `npx` and `pnpm`) is its own Node; `require()` finds docx, pptxgenjs,
  react, react-dom, react-icons, sharp, pdf-lib, pdfjs-dist and jszip from any script.
- `soffice` (LibreOffice), `pandoc`, `qpdf`, `pdftoppm` and `tesseract` are on your PATH where
  this computer has them pinned (LibreOffice is built for Linux alone); if one is missing, say
  so and do what you can without it.
- **Network:** only the npm registry and PyPI, for the packages a project you make needs
  (web-artifacts-builder, mcp-builder). Nothing else is reachable; algorithmic-art's page may
  load p5.js when the person opens it.
- **Ask the person when a skill says to.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. Ask what the task does not already answer, one
  question at a time; if no answer comes, decide from the task and say what you chose in your
  summary.
- **Anthropic's models for its tools.** `$SKILLS_ANTHROPIC_BASE_URL` and
  `$SKILLS_ANTHROPIC_API_KEY` reach Anthropic's models on this run's grant through Haskap (the
  key is a grant token, not a real key; never print or change it). Run mcp-builder's
  evaluation with them for that command alone:
  `ANTHROPIC_BASE_URL="$SKILLS_ANTHROPIC_BASE_URL" ANTHROPIC_API_KEY="$SKILLS_ANTHROPIC_API_KEY" python3 {source}/skills/mcp-builder/scripts/evaluation.py -m <model> ...`,
  with `-m` a Claude model this run can use (the one you run on, on the Claude plan). Never
  set them for your own session. `claude` on your PATH is the pinned Claude Code for
  skill-creator's `claude -p` steps (`run_eval.py`, `improve_description.py`, `run_loop.py`):
  it already runs on that grant, under the same checks as you; it takes only the arguments
  skill-creator passes.
- **Work in the working copy.** Write every file you make there.

## The task
