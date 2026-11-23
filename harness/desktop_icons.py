# harness/desktop_icons.py
# Purpose: Writes the desktop app's icon files, each rendered from the one logo art
#   (harness/ui/assets/haskap-oss.svg) by harness.ui.brand, before the app is packaged.
# Used by: desktop/electron/build.cjs and desktop/electron/test/brand_icons.cjs
#   (python -m harness.desktop_icons desktop).
#
# Kept outside harness/ui, which never writes a file itself.

from __future__ import annotations

import sys
from pathlib import Path

from harness.ui import brand


# Writes the desktop app's icons and the startup page's logo, all from the SVG:
#   <electron>/build/icon.png (512 px, the Linux package and window icon),
#   <electron>/build/icon.icns (macOS), <windows>/icon.ico (16 to 256 px, the Windows
#   installer) and <electron>/startup/assets/haskap-oss.svg (the SVG's own bytes).
# Returns: the paths written.
def write_desktop(electron: Path, windows: Path) -> list[Path]:
    files = {electron / "build" / "icon.png": brand.png(512),
             electron / "build" / "icon.icns": brand.icns(),
             windows / "icon.ico": brand.ico((16, 24, 32, 48, 64, 128, 256)),
             electron / "startup" / "assets" / "haskap-oss.svg": brand.svg()}
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
    return list(files)


# `python -m harness.desktop_icons desktop [--electron DIR] [--windows DIR]`: writes the desktop
# app's icons (write_desktop). Returns: the exit status.
def main(argv: list[str]) -> int:
    import argparse

    root = Path(__file__).resolve().parents[1]
    p = argparse.ArgumentParser(prog="python -m harness.desktop_icons")
    p.add_argument("what", choices=["desktop"])
    p.add_argument("--electron", type=Path, default=root / "desktop" / "electron")
    p.add_argument("--windows", type=Path, default=root / "desktop" / "windows")
    a = p.parse_args(argv)
    try:
        written = write_desktop(a.electron, a.windows)
    except ImportError as e:
        print(f"The logo cannot be rendered: {e}. Run ./setup.sh to install Haskap's Python "
              "packages (resvg-py among them), then build again.", file=sys.stderr)
        return 1
    for path in written:
        print(f"brand: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
