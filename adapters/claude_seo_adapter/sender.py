# adapters/claude_seo_adapter/sender.py
# Purpose: Google Ads' Keyword Planner on the person's own Google account, for claude-seo's
#   scripts/keyword_planner.py, done by Haskap on this computer (harness.entries.senders). The
#   script in the jail only says what it asks (shim/keyword_planner.py); the person's sign-in,
#   developer token and customer id are added here, so none of them is ever in the jail (the
#   account is ``outside`` in accounts.yaml). Google's Ads permission would also let an app change
#   campaigns, so of the whole API this makes the script's two requests alone: keyword ideas and
#   the search volumes of keywords, which change nothing. Each one is kept with its status in the
#   run's scratch (senders/keyword_planner.jsonl), without any of the account's values.
# Used by: harness.entries.senders (SENDERS, for runs that use claude-seo),
#   tests/entries/test_claude_seo_keyword_planner.py.

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

ACCOUNT = "google-ads-keyword-planner"
HOST = "https://googleads.googleapis.com"
# The version the pinned google-ads 35.1.0 speaks (its client.py: _DEFAULT_VERSION), whose
# messages the script's requests are.
VERSION = "v26"
METHODS = ("generateKeywordIdeas", "generateKeywordHistoricalMetrics")
RECORD = "keyword_planner.jsonl"
TIMEOUT_S = 60
# The most of an answer that is read (10,000 keywords with a year of months are far less).
MAX_BYTES = 64 * 1024 * 1024


# Returns: {"sent", "text"} for the script's request ``req`` ({"method", "body"}) in the run whose
#   sender context is ``ctx``: Google's answer as JSON ({"status", "body"}), or why there is none.
def ask_google(req: dict, ctx) -> dict:
    from harness.entries import accounts
    from harness.runtime.egress_guard import urlopen
    from harness.ui.words import tr

    # Keeps what was asked. Returns: The answer to the script.
    def said(sent: bool, text: str, status: int = 0) -> dict:
        ctx.folder.mkdir(parents=True, exist_ok=True)
        with (ctx.folder / RECORD).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"method": method, "asked": body, "status": status,
                                 **({} if sent else {"why": text})}, ensure_ascii=False) + "\n")
        return {"sent": sent, "text": text}

    method, body = str(req.get("method") or ""), req.get("body")
    if method not in METHODS or not isinstance(body, dict):
        return said(False, "Haskap asks the Keyword Planner for keyword ideas and search volumes, "
                           "and nothing else of the Google Ads account.")
    mine = accounts.held(ACCOUNT)
    if not mine:
        return said(False, tr("No Google Ads account is connected: connect it in claude-seo's Setup."))
    customer, manager = (re.sub(r"[\s-]", "", mine.get(k, "")) for k in (
        "GOOGLE_ADS_PLANNER_CUSTOMER_ID", "GOOGLE_ADS_PLANNER_LOGIN_CUSTOMER_ID"))
    if not re.fullmatch(r"\d{10}", customer) or (manager and not re.fullmatch(r"\d{10}", manager)):
        return said(False, tr("The Google Ads customer ID in claude-seo's Setup is not one: it has "
                              "ten digits, as 123-456-7890."))
    request = urllib.request.Request(
        f"{HOST}/{VERSION}/customers/{customer}:{method}", method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {mine['GOOGLE_ADS_PLANNER_TOKEN']}",
                 "developer-token": mine["GOOGLE_ADS_PLANNER_DEVELOPER_TOKEN"].strip(),
                 **({"login-customer-id": manager} if manager else {}),
                 "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=TIMEOUT_S, redirects=False) as r:
            status, answer = r.status, r.read(MAX_BYTES)
    except urllib.error.HTTPError as exc:
        status, answer = exc.code, exc.read(MAX_BYTES)
    except OSError as exc:
        return said(False, tr("Google did not answer: {why}", why=str(exc)))
    text = answer.decode("utf-8", "replace")
    # (Google's words of an error could name what it was sent.)
    for value in sorted((v for k, v in mine.items() if k.endswith(("TOKEN", "SECRET")) and v),
                        key=len, reverse=True):
        text = text.replace(value.strip(), "***")
    return said(True, json.dumps({"status": status, "body": text}), status)


SENDERS = {"claude-seo-keyword-planner": ask_google}
