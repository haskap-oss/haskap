#!/usr/bin/env python3
# dev/tools/idle_footprint/capture_ui.py
# Purpose: Writes the page HTML the UI server sends for "/" to a file, for idle measurements without a backend.
# Used by: dev/tools/idle_footprint/run.cjs --static-page and .github/workflows/idle-footprint.yml.
"""Write the page HTML the Haskap UI server sends for "/" to a file.

Used by run.cjs --static-page where no Python backend runs (Windows CI). It
calls harness.ui.server.page_bytes, the server's own function (standard
library only; nothing is started). If that module cannot be imported on this
OS, it assembles the same parts page_bytes does (index.html plus the
harness/ui/page/*.js scripts before </body>) without asset version stamps.

    python3 dev/tools/idle_footprint/capture_ui.py OUT.html
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def capture() -> tuple[bytes, str]:
    try:
        from harness.ui.server import page_bytes
        return page_bytes(), "harness.ui.server.page_bytes"
    except Exception as exc:  # noqa: BLE001 - fallback is reported, not hidden
        ui = ROOT / "harness" / "ui"
        html = (ui / "index.html").read_bytes()
        extra = b"".join(b"<script>\n" + b"<\\/script".join(p.read_bytes().split(b"</script"))
                         + b"\n</script>\n" for p in sorted((ui / "page").glob("*.js")))
        at = html.rfind(b"</body>")
        page = html[:at] + extra + html[at:] if at >= 0 else html + extra
        return page, f"fallback assembly ({type(exc).__name__}: {exc})"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    body, how = capture()
    Path(sys.argv[1]).write_bytes(body)
    print(f"captured {len(body)} bytes via {how}")
