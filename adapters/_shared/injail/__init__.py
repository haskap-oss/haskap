# adapters/_shared/injail/__init__.py
# Purpose: Standard-library-only helpers that run inside an entry's jail, under the
#   entry's own Python: they import nothing from Haskap and trust nothing they are told
#   beyond what the supervisor answers.
