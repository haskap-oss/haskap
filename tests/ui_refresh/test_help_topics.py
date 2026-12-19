# tests/ui_refresh/test_help_topics.py
# Purpose: Checks Help's text against the page: Using a terminal shows a source checkout's steps
#   there and the desktop app's menus behind each desktop host (check_help_topics.js), and every
#   control Help names in bold is one the page (or the server's words) still has.
# Used by: pytest (scripts/run_tests.py collects it).
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from harness import desktop_host

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "harness" / "ui"

# Topics whose bold words are definitions, not controls.
DEFINITIONS = {"terms"}
# Bold words that name something outside Haskap's page (a provider's console, a plan's key type)
# or are run-in headings without a full stop.
OUTSIDE = {"Team Coding Plan → My Plan", "Personal Coding Plan", "Compatible", "Standard",
           "Standard API Key", "Automatic recharge", "It cannot read", "Haskap cannot read or change",
           "To change the plan", "To use a workflow", "After the pull request opens",
           "Haskap’s own count", "Haskap reads", "How it runs", "Merge: Not included"}


def _help_block(html: str) -> str:
    start = html.index("const HELP = [")
    return html[start:html.index("\n];", start)]


class HelpTopicsTests(unittest.TestCase):
    def test_every_bold_control_in_help_is_still_on_the_page(self):
        html = (UI / "index.html").read_text(encoding="utf-8")
        block = _help_block(html)
        rest = html.replace(block, "") + "".join(f.read_text(encoding="utf-8") for f in sorted((UI / "page").glob("*.js")))
        rest += "".join(f.read_text(encoding="utf-8") for f in sorted((ROOT / "harness").rglob("*.py")))
        # The desktop app's own menus and startup window (Backend > Stop backend…).
        rest += "".join((ROOT / "desktop" / "electron" / f).read_text(encoding="utf-8")
                        for f in ("main.cjs", "startup/index.html"))
        rest = rest.replace("\\u2019", "’").replace("\\u2026", "…")
        missing, topic = [], ""
        for line in block.split("\n"):
            if m := re.search(r"\{id: '([^']+)'", line):
                topic = m.group(1)
            if topic in DEFINITIONS:
                continue
            for name in re.findall(r"\*\*([^*]+)\*\*", line.replace("\\u2019", "’")):
                name = name.strip()
                if name.endswith((".", ":", "?")) or name in OUTSIDE:
                    continue   # a run-in heading, or something outside Haskap's page
                # A menu path is each of its parts.
                if any(part not in rest for part in name.split(" > ")):
                    missing.append(f"{topic}: {name}")
        self.assertEqual(missing, [], "Help names controls the page no longer has")

    @unittest.skipUnless(shutil.which("node"), "Node runs the page's own HELP and helpParas")
    def test_terminal_topic_fits_each_install(self):
        hosts = {
            "container": desktop_host.describe({"HASKAP_DESKTOP_CONTAINER": "1"}, "linux"),
            "native-macos": desktop_host.describe({"HASKAP_NATIVE_DESKTOP": "1"}, "darwin"),
            "native-linux": desktop_host.describe({"HASKAP_LINUX_DESKTOP": "1"}, "linux"),
        }
        result = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("check_help_topics.js")),
                                 str(ROOT), json.dumps(hosts)],
                                capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["help_topic_checks"], 4)
