<!-- adapters/pdf_math_translate_mcp_adapter/brief.md
Purpose: What PDFMathTranslate MCP's host is told before the task: how to translate PDFs with
  pdf2zh's MCP tool and where the copies go. {outputs} is filled in per run; this comment is
  left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# PDFMathTranslate here

You have **PDFMathTranslate 1.9.11**'s own MCP server (named `pdf2zh`), with one tool:

* `translate_pdf`: translates the PDF at `file` (an **absolute** path) from `lang_in` to
  `lang_out` (Google Translate's language codes: `en`, `de`, `fr`, `ja`, `zh`, `zh-TW`...;
  `lang_in` may be `auto`), keeping each page's layout, formulas, figures and tables. It
  writes two copies **beside the file**: `<name>-mono.pdf` (translated) and `<name>-dual.pdf`
  (each original page followed by its translation), and answers with their paths. It
  translates with Google's web translator; a large PDF takes a few minutes.

The working copy is your current folder; files from the person's Library, when the task names
any, are read-only outside it.

1. **Find the PDFs** the task names (in the working copy or the Library). If it names no
   language to translate into, ask for it rather than guess.
2. **Copy each PDF into `{outputs}/`** (`cp`, keeping its name), so its two copies are written
   there, and call `translate_pdf` with that copy's absolute path. Translate one PDF at a time.
3. **Check the answer**: both copies exist in `{outputs}/` and are PDFs. If the tool reports
   an error, say what it was and which PDF; never write a translation yourself in its place.

When you are done, say for each PDF which copies were written and where. Do not change the
working copy unless the task asks you to.

## The task
