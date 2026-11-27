# adapters/pdf_math_translate_adapter/shim/argos/argotranslate/__init__.py
# Purpose: The module name PDFMathTranslate's Argos translator imports by a misspelling. At
#   its pinned v1.9.11 (and on its main branch), ArgosTranslator.translate (pdf2zh/
#   translator.py) runs ``import argotranslate.translate`` and then calls
#   ``argostranslate.translate.get_installed_languages()`` by a name that function never
#   bound, so without this every paragraph fails with ModuleNotFoundError (its issues #1029
#   and #1037; its pull request #1214 fixes both lines). This module stands for argostranslate
#   under that name, and gives pdf2zh.translator the ``argostranslate`` name its next line
#   reads, so its Argos translator runs as that fix makes it run. Nothing of PDFMathTranslate
#   or argostranslate is changed.
# Used by: adapters/pdf_math_translate_adapter/runner.py (its folder, shim/argos, is on
#   PYTHONPATH inside the jail when the service is argos).

import sys

import argostranslate
import argostranslate.translate

_translator = sys.modules.get("pdf2zh.translator")
if _translator is not None and not hasattr(_translator, "argostranslate"):
    _translator.argostranslate = argostranslate
