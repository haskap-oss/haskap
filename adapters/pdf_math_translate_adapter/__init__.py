# adapters/pdf_math_translate_adapter/__init__.py
# Purpose: The adapter for PDFMathTranslate (catalog_upstream/pdf-math-translate, AGPL-3.0, run
#   unmodified), which translates PDFs keeping their layout, formulas and figures: its
#   manifest (with its pinned layout model and fonts as install.data) and its runner
#   (runner.py).
# Used by: tests import runner.py through it; harness.entries.run loads runner.py from its
#   file.
