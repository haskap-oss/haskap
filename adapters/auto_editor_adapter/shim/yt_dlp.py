#!/usr/bin/env python3
# adapters/auto_editor_adapter/shim/yt_dlp.py
# Purpose: The `yt-dlp` that auto-editor calls for a video named by its address, in a run of
#   its agent mode: the pinned one of Haskap's data store (AUTO_EDITOR_LINK_TOOLS: manifest
#   install.optional_data link-*), with Deno and FFmpeg beside it on PATH. auto-editor asks for
#   "bestvideo+bestaudio"; a site's plain file is one format with both, so "best" goes beside it.
# Used by: the auto-editor entry's agent mode (manifest pack.adapter_tools),
#   tests/entries/test_auto_editor_skills.py. Standard library only.

import os
import sys
from pathlib import Path


def main(argv):
    folder = os.environ.get("AUTO_EDITOR_LINK_TOOLS", "")
    found = [p for p in sorted(Path(folder, "yt-dlp").glob("yt-dlp*")) if p.is_file()] \
        if folder else []
    if not found:
        print("yt-dlp: a video named by its address cannot be downloaded in this run",
              file=sys.stderr)
        return 2
    os.environ["PATH"] = os.pathsep.join(
        [str(Path(folder, "deno")), str(Path(folder, "ffmpeg")), os.environ.get("PATH", "")])
    args = [a + "/best" if a.startswith("bestvideo") and a.endswith("+bestaudio") else a
            for a in argv]
    os.execv(str(found[0]), [str(found[0]), *args])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
