# tests/support/webapp_fixture.py
# Purpose: A small web application that needs its dependencies prepared, a build and a server, for the browser checks.
# Used by: tests/support/standin.py (seed_github with webapp="build"),
#   tests/execution/test_webapp_build.py, tests/execution/test_browser_resume.py,
#   tests/execution/test_launch_contract.py.
# * requirements.txt names `counterfmt`, a page-template library, which is installed from
#   vendor/wheels with `pip --no-index`: the sandbox has no network, so a dependency is usable only
#   if the repository carries it.
# * build.py fills src/page.html with counterfmt into dist/ and fails, naming the placeholder, when
#   the template has one it cannot fill.
# * serve.py imports counterfmt too and serves dist/ on $PORT.
# The page is the counter of tests/support/standin.py, with its ids, so the scripted browser checks
# read it the same way; its seeded bug is the same too: "Add one" adds two. The wheel is written
# here, deterministically, rather than committed as a binary.

from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from pathlib import Path

WHEEL = "counterfmt-1.0-py3-none-any.whl"

LIBRARY = '''"""Fills a page template; a placeholder left unfilled is an error."""
import re


def render(template, **values):
    out = template
    for key, value in values.items():
        out = out.replace("{{" + key + "}}", str(value))
    left = re.findall(r"{{\\s*\\w+\\s*}}", out)
    if left:
        raise ValueError("unfilled placeholder " + left[0])
    return out
'''

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{{title}}</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main><h1>{{title}}</h1><p>Count: <span id="count">0</span></p>
<button id="inc">Add one</button></main>
<script src="app.js"></script></body></html>
"""

# The seeded bug: "Add one" adds two.
SCRIPT = """let count = 0;
document.getElementById('inc').onclick = () => {
  count += 2;
  document.getElementById('count').textContent = String(count);
};
"""
FIXED = SCRIPT.replace("count += 2;", "count += 1;")

BUILD = '''"""Builds dist/ from src/: the page filled by counterfmt, and the script."""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(".deps").resolve()))
try:
    import counterfmt
except ImportError:
    sys.exit("build: counterfmt is not installed; prepare the dependencies (requirements.txt)")
src, dist = Path("src"), Path("dist")
dist.mkdir(exist_ok=True)
try:
    page = counterfmt.render((src / "page.html").read_text(), title="Counter")
except ValueError as exc:
    sys.exit(f"build: src/page.html: {exc}")
(dist / "index.html").write_text(page)
shutil.copy(src / "app.js", dist / "app.js")
print("build: wrote dist/index.html and dist/app.js")
'''

SERVE = '''"""Serves dist/ on 127.0.0.1:$PORT."""
import functools
import http.server
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(".deps").resolve()))
import counterfmt  # noqa: E402,F401 - the dependency the page is built with

if not Path("dist/index.html").exists():
    sys.exit("serve: dist/ is missing; run the build first")
port = int(os.environ.get("PORT", "8000"))
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="dist")
with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
    print(f"serve: ready on {port}", flush=True)
    httpd.serve_forever()
'''

SUITE = '''import sys
from pathlib import Path


def test_the_page_template_fills():
    sys.path.insert(0, "vendor/wheels/counterfmt-1.0-py3-none-any.whl")
    import counterfmt

    page = counterfmt.render(Path("src/page.html").read_text(), title="Counter")
    assert 'id="inc"' in page
'''

# The launch its builder states (harness.agents.schemas.LaunchOut): one python service that
# prepares counterfmt from vendor/wheels into .deps, builds dist/ and serves it on $PORT,
# ready on /.
LAUNCH = {"services": [{"name": "web", "runtime": "python", "argv": ["python", "serve.py"],
                        "readiness_path": "/",
                        "prepare": ["python", "-m", "pip", "install", "--no-index", "--find-links",
                                    "vendor/wheels", "--target", ".deps", "-r",
                                    "requirements.txt"],
                        "build": ["python", "build.py"]}],
          "open_path": "/"}


# Returns: LAUNCH (or `declared`) resolved for the tree at app_dir
#   (harness.specialists.launch.resolve).
def launch_of(app_dir: Path, declared: dict | None = None) -> dict:
    from harness.specialists import launch

    return launch.resolve(app_dir, declared or LAUNCH)


# A wheel RECORD hash entry: "sha256=" and the unpadded base64url digest.
def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


# counterfmt 1.0 as a pure-Python wheel, the same bytes every time (fixed dates and modes).
def wheel_bytes() -> bytes:
    files = {
        "counterfmt/__init__.py": LIBRARY.encode(),
        "counterfmt-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: counterfmt\nVersion: 1.0\n",
        "counterfmt-1.0.dist-info/WHEEL": (b"Wheel-Version: 1.0\nGenerator: haskap-tests\n"
                                           b"Root-Is-Purelib: true\nTag: py3-none-any\n"),
    }
    record = "".join(f"{name},{_record_hash(data)},{len(data)}\n" for name, data in files.items())
    record += "counterfmt-1.0.dist-info/RECORD,,\n"
    files["counterfmt-1.0.dist-info/RECORD"] = record.encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out.getvalue()


# Writes the application's files under `root` (page, script and requirements overridable).
# Returns: root.
def write(root: Path, *, page: str = PAGE, script: str = SCRIPT,
          requirements: str = "counterfmt==1.0\n") -> Path:
    root = Path(root)
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "vendor" / "wheels").mkdir(parents=True, exist_ok=True)
    (root / "vendor" / "wheels" / WHEEL).write_bytes(wheel_bytes())
    (root / "requirements.txt").write_text(requirements)
    (root / "src" / "page.html").write_text(page)
    (root / "src" / "app.js").write_text(script)
    (root / "build.py").write_text(BUILD)
    (root / "serve.py").write_text(SERVE)
    (root / "test_page.py").write_text(SUITE)
    (root / ".gitignore").write_text(".deps/\ndist/\n")
    return root
