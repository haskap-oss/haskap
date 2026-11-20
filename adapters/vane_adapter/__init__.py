# adapters/vane_adapter/__init__.py
# Purpose: The adapter for Vane (catalog_upstream/vane, MIT), an answer engine in the manner of
#   Perplexity: its manifest, its runner (runner.py), the in-jail driver that asks it one
#   question on its own API (ask.mjs) and the file its build reads its web font from
#   (fonts-offline.cjs); package.json is the project's own and package-lock.json the
#   adapter's lock of it.
# Used by: nothing imports it: harness.entries.run loads runner.py from its file.
