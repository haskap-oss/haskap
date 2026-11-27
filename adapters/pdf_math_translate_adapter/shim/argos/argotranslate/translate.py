# adapters/pdf_math_translate_adapter/shim/argos/argotranslate/translate.py
# Purpose: argostranslate.translate under the misspelled name PDFMathTranslate's Argos
#   translator imports (``import argotranslate.translate``; see __init__.py here).
# Used by: pdf2zh/translator.py's ArgosTranslator.translate, inside the jail.

from argostranslate.translate import *
