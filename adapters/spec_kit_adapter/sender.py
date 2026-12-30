# adapters/spec_kit_adapter/sender.py
# Purpose: GitHub for spec-kit's workflows, on the person's computer (harness.entries.senders): its
#   "github" step (specify_cli/workflows/step/github), which puts one label on an issue or a pull
#   request. Upstream asks GitHub with the person's own `gh`; here the step says what it would ask
#   (shim/haskap_specify.py), and this asks it with the token the person connected on Spec Kit's page:
#   the issue or pull request is read as the step asks, and the label is put on only on the person's
#   yes. Nothing else is sent: a request that is not one of the step's own two is refused, and the
#   token never enters the workflow's jail. It is sent from a jail of its own whose one way out is
#   GitHub's API (shim/haskap_github_step.py).
# Used by: harness.entries.senders (SENDERS, for Spec Kit's runs), tests/entries/test_spec_kit_github.py.

from __future__ import annotations

import base64
import json
import re
import zlib
from pathlib import Path

from adapters._shared import show_parts

SHIM = Path(__file__).resolve().parent / "shim" / "haskap_github_step.py"
API = "api.github.com"
# The step's two requests: read an issue or a pull request, put a label on it.
_AT = r"https://api\.github\.com/repos/(?!\.\.?/)([A-Za-z0-9_.-]+)/(?!\.\.?/)([A-Za-z0-9_.-]+)"
READ = re.compile(_AT + r"/(issues|pulls)/([1-9][0-9]*)")
LABEL = re.compile(_AT + r"/issues/([1-9][0-9]*)/labels")


# Returns: {"sent", "text"} for the step's request ``req`` ({"url", "labels"}: a label to put on, or
#   None to read): "text" is GitHub's answer as JSON, or why there is none.
def github(req: dict, ctx) -> dict:
    from harness.entries import accounts, broker, senders

    url, labels = str(req.get("url") or ""), req.get("labels")
    if labels is None and READ.fullmatch(url):
        ask = {"method": "GET"}
    elif (m := LABEL.fullmatch(url)) and isinstance(labels, list) and len(labels) == 1 \
            and isinstance(labels[0], str) and 0 < len(labels[0]) <= 50 and labels[0].isprintable():
        ask = {"method": "POST", "body": json.dumps({"labels": labels})}
    else:
        return {"sent": False, "text": "that is not a request of spec-kit's github step"}
    token = accounts.env_for(ctx.entry.manifest).get("GH_TOKEN")
    if not token:
        return {"sent": False, "text": "GitHub is not connected: connect it in Spec Kit's Setup"}
    if labels is not None:
        got = show_parts.asked(
            ctx, "Do this on GitHub with your account? Spec Kit's workflow asks to",
            f'Put the label "{labels[0]}" on number {m.group(3)} of {m.group(1)}/{m.group(2)}\n'
            f"https://github.com/{m.group(1)}/{m.group(2)}/issues/{m.group(3)}")
        if no := show_parts.refused(got, "GitHub"):
            return {"sent": False, "text": no}
    work = ctx.work("github")
    try:
        last, _ = ctx.jailed(
            ["/usr/bin/python3", "-I", str(SHIM)], ro=[SHIM.parent], rw=[work], chdir=work, hosts=(API,),
            env={"HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                 "HTTPS_PROXY": f"http://127.0.0.1:{broker.PROXY_PORT}", "GH_TOKEN": token,
                 "HASKAP_GITHUB_REQUEST": json.dumps({**ask, "path": url.partition(API)[2]})})
    finally:
        senders.done(work)
    said = str(last.get("output") or "").strip()
    if last.get("event") != "exited" or last.get("returncode") != 0:
        return {"sent": False, "text": "GitHub could not be asked "
                                       f"({str(last.get('reason') or said)[-300:] or 'no reason given'})"}
    try:
        answer = json.loads(zlib.decompress(base64.b64decode(said.splitlines()[-1], validate=True)))
    except (ValueError, IndexError, zlib.error):
        return {"sent": False, "text": "GitHub's answer could not be read"}
    if answer["answer"] is None:
        return {"sent": False, "text": f"GitHub answered with status {answer['status']}"}
    return {"sent": True, "text": json.dumps(answer["answer"])}


SENDERS = {"github": github}
