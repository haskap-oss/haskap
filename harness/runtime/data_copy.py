# harness/runtime/data_copy.py
# Purpose: A deep copy of Haskap's own data (what json and yaml read), as copy.deepcopy makes it and many
#   times faster (harness/platform/shared/native/src/copied.rs).
# Used by: harness.runtime.toolchains, harness.haskap_agents (conversations, ledgers, plans),
#   harness.custom_entries.accounts, harness.crews, harness.ui.crews_routes.

from __future__ import annotations

from harness.platform import native

# deepcopy(value) -> its copy: what is in it twice is in the copy twice, and anything that is not plain
#   data is copied by Python's own.
try:
    deepcopy = native.part("data_copy").copied
except ImportError:
    # ./setup.sh reads the pinned tools (harness.runtime.toolchains) to build the library itself.
    from copy import deepcopy  # noqa: F401
