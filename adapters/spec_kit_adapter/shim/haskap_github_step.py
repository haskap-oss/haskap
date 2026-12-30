# adapters/spec_kit_adapter/shim/haskap_github_step.py
# Purpose: Sends one request of spec-kit's "github" workflow step to GitHub's API, from a jail of its
#   own that no agent is in, and prints GitHub's answer: {"status", "answer"}, of the answer only what
#   the step reads (the number, the labels' names, whether it is a pull request), packed, as only the
#   end of what a jail says is kept (harness.entries.broker) and an issue may have a hundred labels.
#   Its request is HASKAP_GITHUB_REQUEST ({"method", "path", "body"}), its token GH_TOKEN and its way
#   out HTTPS_PROXY. Run as: python3 -I haskap_github_step.py
# Used by: adapters/spec_kit_adapter/sender.py. Standard library only.

import base64
import http.client
import json
import os
import ssl
import sys
import urllib.parse
import zlib

HOST = "api.github.com"


# Returns: What the step is given of GitHub's answer ``doc``.
def told(doc):
    if isinstance(doc, list):
        return [{"name": x.get("name")} for x in doc if isinstance(x, dict)]
    if not isinstance(doc, dict):
        return None
    return {"number": doc.get("number"), "labels": told(doc.get("labels") or []),
            **({"pull_request": {}} if "pull_request" in doc else {})}


def main() -> int:
    ask = json.loads(os.environ["HASKAP_GITHUB_REQUEST"])
    way = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
    link = http.client.HTTPSConnection(way.hostname, way.port, timeout=60,
                                       context=ssl.create_default_context())
    link.set_tunnel(HOST, 443)
    link.request(ask["method"], ask["path"], body=ask.get("body"), headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"], "User-Agent": "gh",
        "Accept": "application/vnd.github+json", "Content-Type": "application/json"})
    got = link.getresponse()
    data = got.read()
    said = json.dumps({"status": got.status,
                       "answer": told(json.loads(data)) if 200 <= got.status < 300 else None})
    print(base64.b64encode(zlib.compress(said.encode(), 9)).decode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
