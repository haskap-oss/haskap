# harness/entries/__init__.py
# Purpose: Catalog entries: popular open-source AI projects Haskap runs unmodified, each
#   through a complete adapter (adapters/<id>_adapter/) over its pinned upstream source
#   (oss/<id>/). This package reads and checks the adapters' manifests (manifest),
#   lists the entries (registry), says on which connections and compute an entry is
#   supported (support), installs them (install) and runs them under Haskap's controls.
# Used by: harness.cli (`harness entries`), harness.loop (the adapter step), harness.ui.
#
# The Python word "adapter" is avoided here: harness.providers.Adapter already names a
# connection's declaration. The repository folders keep the owner's names (adapters/,
# oss/).
