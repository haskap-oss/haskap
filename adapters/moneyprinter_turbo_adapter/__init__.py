# adapters/moneyprinter_turbo_adapter/__init__.py
# Purpose: The adapter for MoneyPrinterTurbo (catalog_upstream/moneyprinter-turbo, MIT), which makes a short
#   narrated, subtitled video about a topic: its manifest, its runner (runner.py) and the
#   program that serves its Kokoro voice and runs its command line inside its jail
#   (shim/haskap_mpt_make.py). Its Kokoro weights are the same pinned files as Kokoro TTS's
#   (each manifest's install.data, stored once).
# Used by: tests import runner.py through it; harness.entries.run loads runner.py from its
#   file.
