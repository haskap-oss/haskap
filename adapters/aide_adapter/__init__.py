# adapters/aide_adapter/__init__.py
# Purpose: The adapter for AIDE (catalog_upstream/aide, WecoAI/aideml, MIT), a machine-learning
#   engineering agent that drafts, runs, debugs and improves Python solutions to a modelling
#   task in a tree search, run as itself from its pinned source on a trimmed, CPU-only,
#   hash-locked environment. The scripts its model writes run inside AIDE's own process (a
#   child that exec()s them), so each script is not checked before it runs; every program
#   one starts is checked at the kernel (risky_commands: execve-audit), in a jail with no
#   network, its model reached only through Haskap's proxy.
