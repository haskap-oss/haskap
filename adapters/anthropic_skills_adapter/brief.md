<!-- adapters/anthropic_skills_adapter/brief.md
Purpose: What Anthropic Skills' host is told before the task: where its skills are, the
  programs and packages already installed for them, the little network it has, and that
  nobody is there to answer its questions. {source} is filled in per run; this comment is
  left out.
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
- **Nobody is there to answer questions.** Where a skill would ask, decide from the task and
  say what you chose in your summary.
- **Work in the working copy.** Write every file you make there.

## The task
