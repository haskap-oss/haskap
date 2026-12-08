# harness/runtime/file_lock.py
# Purpose: The os.open flag that refuses to follow a final symbolic link, the same name on
#   Linux/macOS and Windows (where O_NOFOLLOW does not exist).
# Used by: harness.entries.run, harness.entries.broker, harness.entries.ask_person.

from __future__ import annotations

import os

# open() flags that Windows lacks are 0 there; O_BINARY (0 on POSIX) keeps os.open from
# translating line ends in the files these flags are used on.
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
