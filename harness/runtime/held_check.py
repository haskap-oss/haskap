# harness/runtime/held_check.py
# Purpose: Refuses to start a jail's program where a place bound in the jail is not the one Haskap
#   checked: for a bubblewrap that cannot bind a place by a descriptor (older than --bind-fd), which
#   opens each place again by its name, when a program of another jail that writes in the folder
#   above it may have put a link in its place. Run in the jail before anything else, while no
#   program of the entry's has started there; each place must be the very file or folder (device and
#   inode) Haskap holds open outside.
# Used by: harness.runtime.jail (bound into such a jail at HELD_CHECK_INSIDE and run by the system
#   Python with -I). Standard library only.
#
#   python3 -I held_check.py DEVICE:INODE PLACE [DEVICE:INODE PLACE...] -- COMMAND [ARGS...]

import os
import sys


def main(argv: list[str]) -> None:
    at = argv.index("--") if "--" in argv else 0
    if at < 2 or at % 2 or len(argv) < at + 2:
        raise SystemExit("usage: held_check.py DEVICE:INODE PLACE [...] -- COMMAND [ARGS...]")
    for ident, place in zip(argv[:at:2], argv[1:at:2], strict=True):
        try:
            st = os.lstat(place)
            found = f"{st.st_dev}:{st.st_ino}"
        except OSError:
            found = ""
        if found != ident:
            raise SystemExit(f"{place} was changed while this sandbox was made; not started")
    os.execvp(argv[at + 1], argv[at + 1:])


if __name__ == "__main__":
    main(sys.argv[1:])
