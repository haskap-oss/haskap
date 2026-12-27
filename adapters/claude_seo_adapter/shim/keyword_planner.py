#!/usr/bin/env python3
# adapters/claude_seo_adapter/shim/keyword_planner.py
# Purpose: The `keyword-planner` command claude-seo's host runs: claude-seo's own
#   scripts/keyword_planner.py, unmodified, with the arguments as given (`ideas "<seeds>"`,
#   `volume "<kw1>,<kw2>"`, --limit, --language, --location, --json). That script builds a Google
#   Ads client from a sign-in kept in a file, which a command here could read. So here the client
#   it is given holds no sign-in: each request it makes is Google's own message, handed as JSON
#   through the run's ask socket to Haskap's sender on this computer
#   (adapters/claude_seo_adapter/sender.py), which adds the person's account and makes the
#   request; Google's answer, or its error, is given back to the script as its library gives it.
# Used by: the claude-seo pack (manifest pack.adapter_tools, a link first on its host's PATH), on
#   the pack's own Python (pack.python); tests/entries/test_claude_seo_keyword_planner.py.

import json
import os
import runpy
import shutil
import subprocess
import sys

# What the sender does, by the method of Google's library (KeywordPlanIdeaService): Google's REST
# name of each, and the message its answer is.
METHODS = {
    "generate_keyword_ideas": ("generateKeywordIdeas", "GenerateKeywordIdeaResponse"),
    "generate_keyword_historical_metrics": ("generateKeywordHistoricalMetrics",
                                            "GenerateKeywordHistoricalMetricsResponse"),
}
# Said where the script wants a setting that Haskap keeps (it only checks that there is one).
KEPT = "kept by Haskap"


# Asks Haskap's sender for ``method`` with ``body``.
# Returns: (Google's status, its answer as text). Errors: ConnectionError with why there is none.
def ask(method: str, body: dict) -> tuple[int, str]:
    import socket

    got = b""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(os.environ.get("HASKAP_ASK_SOCKET") or "/run/haskap-ask.sock")
            s.sendall(json.dumps({"op": "send", "sender": "claude-seo-keyword-planner",
                                  "method": method, "body": body}).encode() + b"\n")
            while b"\n" not in got and (chunk := s.recv(1 << 16)):
                got += chunk
        doc = json.loads(got.split(b"\n")[0] or b"{}")
        if not doc.get("sent"):
            raise ConnectionError(str(doc.get("text") or doc.get("why") or "Haskap did not answer"))
        said = json.loads(doc["text"])
        return int(said["status"]), str(said["body"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, ConnectionError) and exc.errno is None:
            raise
        raise ConnectionError(f"Haskap could not be asked ({exc})") from exc


# Google's KeywordPlanIdeaService as the script uses it, each request made by Haskap's sender.
class Service:

    # ``client``: the library's own client, for its messages.
    def __init__(self, client) -> None:
        self._client = client

    # Returns: The function that does ``name``'s request (METHODS).
    def __getattr__(self, name: str):
        if name not in METHODS:
            raise AttributeError(f"Haskap's sender does {' and '.join(METHODS)} alone, not {name}")

        def call(request=None, **_):
            from google.ads.googleads.errors import GoogleAdsException
            from google.protobuf import json_format

            method, answer = METHODS[name]
            body = json_format.MessageToDict(type(request).pb(request))
            body.pop("customerId", None)
            status, said = ask(method, body)
            if status == 200:
                reply = self._client.get_type(answer)
                json_format.Parse(said, type(reply).pb(reply), ignore_unknown_fields=True)
                return reply
            # Google's own words of what is wrong, in its library's error when it says them so.
            try:
                error = json.loads(said)["error"]
            except (ValueError, KeyError, TypeError):
                error = {}
            error = error if isinstance(error, dict) else {}
            for detail in error.get("details") or []:
                if isinstance(detail, dict) and detail.get("errors"):
                    failure = self._client.get_type("GoogleAdsFailure")
                    json_format.ParseDict({"errors": detail["errors"]}, type(failure).pb(failure),
                                          ignore_unknown_fields=True)
                    raise GoogleAdsException(None, None, failure,
                                             str(detail.get("requestId") or ""))
            raise ConnectionError(f"Google answered {status}: {error.get('message') or said[:300]}")

        return call


# Runs the script at ``path`` with ``args``, its client and its settings Haskap's.
def run(path: str, args: list[str]) -> None:
    from google.ads.googleads.client import GoogleAdsClient
    from google.auth.credentials import AnonymousCredentials

    # Returns: The library's client with no sign-in in it, its one service Haskap's.
    def load_from_dict(_config, version=None):
        client = GoogleAdsClient(credentials=AnonymousCredentials(), developer_token=KEPT,
                                 version=version, use_proto_plus=True)
        client.get_service = lambda *_a, **_k: Service(client)
        return client

    GoogleAdsClient.load_from_dict = staticmethod(load_from_dict)
    sys.path.insert(0, os.path.dirname(path))
    import google_auth

    own = google_auth.load_config
    google_auth.load_config = lambda: {**own(), "ads_developer_token": KEPT,
                                       "ads_customer_id": KEPT, "ads_login_customer_id": ""}
    sys.argv = [path, *args]
    runpy.run_path(path, run_name="__main__")


# Runs claude-seo's script with ``args``. Returns: The exit status when another Python runs it.
def main(args: list[str]) -> int:
    import importlib.util

    try:
        here = importlib.util.find_spec("google.ads.googleads") is not None
    except ImportError:
        here = False
    if not here:
        # (Started by another Python than the pack's, as a Windows command file does.)
        other = shutil.which("python3") or shutil.which("python")
        if other and not os.environ.get("HASKAP_KEYWORD_PLANNER_AGAIN"):
            return subprocess.run([other, "-B", os.path.abspath(__file__), *args], check=False,
                                  env={**os.environ, "HASKAP_KEYWORD_PLANNER_AGAIN": "1"}).returncode
        print("The Python here has no google-ads library.", file=sys.stderr)
        return 1
    run(os.path.join(os.environ["SEO_SCRIPTS_DIR"], "keyword_planner.py"), args)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
