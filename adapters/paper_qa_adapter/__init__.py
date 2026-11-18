# adapters/paper_qa_adapter/__init__.py
# Purpose: The adapter for PaperQA (catalog_upstream/paper-qa, Apache-2.0), which answers questions from
#   scientific papers with citations: its manifest, its runner (runner.py) and the small
#   program that asks it through its documented Python API inside its jail
#   (shim/haskap_pqa_ask.py).
# Used by: nothing imports it: harness.entries.run loads runner.py from its file.
