# adapters/browser_use_mcp_adapter/shim/haskap_browser_use_feedback.py
# Purpose: browser-use's feedback to the Browser Use team, for Haskap's sender of its MCP
#   server's browser_feedback (adapters/browser_use_mcp_adapter/sender.py), in a jail of its
#   own on this computer, never the one the model drives. Two steps, each its own jail:
#   * scrub (no network): what upstream would send for the message, made by upstream's own
#     code as `browser-use feedback` makes it (browser_use/telemetry/feedback.capture: the
#     text stripped and scrubbed by stats.scrub, its category, the library_feedback event's
#     properties), written for the sender to ask the person with;
#   * send (its one way out reaches eu.i.posthog.com alone): once the person said yes, the
#     approved text made again the same way and checked to be exactly what they approved (else
#     nothing is sent), then upstream's own `browser-use feedback --category ...` run with it
#     on its stdin (sent even with usage stats off: the person's own send), what it printed
#     kept.
# Used by: adapters/browser_use_mcp_adapter/sender.py, tests/entries/test_senders.py.
#
#   haskap_browser_use_feedback.py SOURCE scrub|send WORK
#
# SOURCE is the pinned upstream copy; WORK the send's folder: request.json ({"message",
# "category"}) in, scrubbed.json ({"message", "category", "properties"}) out; approved.json
# (the same) in, sent.json ({"sent", "said", "returncode"}) out. Run by the pack's own
# environment's Python with -I.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


# Returns: (its message as upstream sends it, its category, the event's properties) for
#   ``text`` and ``category``, made by upstream's own code as `browser-use feedback` makes them.
def event(text: str, category: str) -> tuple[str, str, dict]:
    from browser_use.telemetry import feedback
    from browser_use.telemetry.stats import is_internal, scrub
    from browser_use.telemetry.views import FeedbackEvent
    from browser_use.utils import get_browser_use_version

    kind = category if category in feedback.CATEGORIES else "other"
    clean = scrub(text.strip(), [], feedback.MAX_MESSAGE) or ""
    version = get_browser_use_version()
    props = FeedbackEvent(version, "cli", clean, kind, is_internal()).properties
    props.update({"$lib": "browser-use", "$lib_version": version})
    # (As it is serialised: what the person is shown is what is compared.)
    return clean, kind, json.loads(json.dumps(props, default=str))


def _read(path: Path) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise TypeError(f"{path.name} is not an object")
    return doc


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[2] not in ("scrub", "send") \
            or not (Path(argv[1]) / "browser_use" / "cli.py").is_file():
        print("usage: haskap_browser_use_feedback.py SOURCE scrub|send WORK", file=sys.stderr)
        return 2
    source, step, work = Path(argv[1]).resolve(), argv[2], Path(argv[3])
    # Its pinned source, and beside this shim its version's metadata, as an installed copy.
    sys.path[:0] = [str(source), str(HERE)]
    if step == "scrub":
        req = _read(work / "request.json")
        text, category = req.get("message"), req.get("category")
        if not isinstance(text, str) or not text.strip():
            print("no message to scrub", file=sys.stderr)
            return 2
        clean, kind, props = event(text, category if isinstance(category, str) else "bug")
        (work / "scrubbed.json").write_text(json.dumps(
            {"message": clean, "category": kind, "properties": props}, ensure_ascii=False),
            encoding="utf-8")
        return 0
    approved = _read(work / "approved.json")
    text, kind = str(approved.get("message") or ""), str(approved.get("category") or "")
    clean, again, props = event(text, kind)
    if not text.strip() or (clean, again, props) != (text, kind, approved.get("properties")):
        (work / "sent.json").write_text(json.dumps(
            {"sent": False, "returncode": None,
             "said": "What browser-use would send is not exactly what the person approved: "
                     "nothing was sent."}), encoding="utf-8")
        return 1
    env = {**os.environ, "PYTHONPATH": f"{source}{os.pathsep}{HERE}"}
    # Its own command, as the person runs it (never under BU_MODEL_CODE: their own send).
    env.pop("BU_MODEL_CODE", None)
    done = subprocess.run([sys.executable, "-m", "browser_use", "feedback", "--category", kind],
                          input=text.encode("utf-8"), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, cwd=work, env=env, check=False)
    said = done.stdout.decode("utf-8", "replace").strip()
    (work / "sent.json").write_text(json.dumps(
        {"sent": done.returncode == 0 and "Sent your feedback" in said,
         "returncode": done.returncode, "said": said[-2000:]}), encoding="utf-8")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv))
