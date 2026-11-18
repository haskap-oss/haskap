#!/usr/bin/env python3
# adapters/tradingagents_adapter/snapshot/build_snapshot.py
# Purpose: Builds the pinned, dated offline data snapshot TradingAgents' "analyse-offline"
#   entry point reads: SEC EDGAR's company ticker map and XBRL company facts (US government
#   works, public domain) for a few companies, fetched once from SEC's public API, kept only
#   for the snapshot's companies and only the us-gaap line items TradingAgents' own SEC
#   EDGAR vendor reads (catalog_upstream/tradingagents/tradingagents/dataflows/vendors/sec_edgar.py,
#   _STATEMENTS), each fact exactly as SEC published it. Writes sec_edgar/*.json.gz and
#   SNAPSHOT.json (source URLs, retrieval date, the sha256 of every download and file).
# Used by: maintainers, when the snapshot is renewed (never at run time; the snapshot is
#   pinned by the hashes in SNAPSHOT.json, which the test suite checks).
#
#   .venv/bin/python adapters/tradingagents_adapter/snapshot/build_snapshot.py \
#       --contact "name address@example.org" AAPL MSFT NVDA

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import json
import re
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
VENDOR = ROOT / "catalog_upstream" / "tradingagents" / "tradingagents" / "dataflows" / "vendors" / "sec_edgar.py"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


# Returns: The us-gaap tags TradingAgents' SEC EDGAR vendor reads (its _STATEMENTS table).
def statement_tags() -> set[str]:
    src = VENDOR.read_text(encoding="utf-8")
    start = src.index("_STATEMENTS")
    return set(re.findall(r'"([A-Z][A-Za-z]+)"', src[start:src.index("\n_SPANS", start)]))


# Returns: The bytes SEC serves at ``url`` (SEC asks automated clients for a contact).
def fetch(url: str, contact: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": contact,
                                               "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


# Writes ``data`` as deterministic gzip (no name, no time) at ``path``.
# Returns: The sha256 of the uncompressed JSON.
def write_gz(path: Path, data) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    path.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
    return hashlib.sha256(raw).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--contact", required=True, help="the User-Agent SEC sees")
    ap.add_argument("tickers", nargs="+")
    args = ap.parse_args()
    wanted = [t.upper() for t in args.tickers]
    out = HERE / "sec_edgar"
    out.mkdir(exist_ok=True)
    tickers_raw = fetch(TICKERS_URL, args.contact)
    table = json.loads(tickers_raw)
    kept = {k: v for k, v in table.items() if v.get("ticker", "").upper() in wanted}
    tags = statement_tags()
    record = {"retrieved": dt.datetime.now(dt.UTC).date().isoformat(),
              "licence": "Public domain: works of the US Government (SEC EDGAR)",
              "files": {}}
    record["files"]["company_tickers.json.gz"] = {
        "source": TICKERS_URL, "source_sha256": hashlib.sha256(tickers_raw).hexdigest(),
        "kept": "the entries of the snapshot's tickers",
        "sha256": write_gz(out / "company_tickers.json.gz", kept)}
    companies = {}
    for entry in kept.values():
        cik = f"{int(entry['cik_str']):010d}"
        raw = fetch(FACTS_URL.format(cik=cik), args.contact)
        facts = json.loads(raw)
        gaap = {k: v for k, v in facts["facts"].get("us-gaap", {}).items() if k in tags}
        trimmed = {"cik": facts["cik"], "entityName": facts["entityName"],
                   "facts": {"us-gaap": gaap}}
        name = f"CIK{cik}.json.gz"
        record["files"][name] = {
            "source": FACTS_URL.format(cik=cik), "source_sha256": hashlib.sha256(raw).hexdigest(),
            "kept": "the us-gaap line items TradingAgents' SEC EDGAR vendor reads",
            "sha256": write_gz(out / name, trimmed)}
        last = max((f["filed"] for v in gaap.values() for u in v["units"].values() for f in u),
                   default="")
        companies[entry["ticker"].upper()] = {"cik": cik, "name": facts["entityName"],
                                              "latest_filing": last}
    record["companies"] = companies
    (HERE / "SNAPSHOT.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(json.dumps(companies, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
