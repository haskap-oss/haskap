<!-- adapters/claude_seo_adapter/brief.md
Purpose: What claude-seo's host is told before the task: a page through Haskap's fetch tool
  and its checks on the saved page, or a site audit whose scripts crawl through Haskap's
  public-web way out; its own Python and browser; its services on the person's accounts; and
  where the report goes. {source} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How claude-seo runs here

You work with **claude-seo** (https://github.com/AgriciDaniel/claude-seo), unmodified. Its
scripts are in `{source}/scripts` (read-only), and `python3` on your PATH is a Python with the
packages they need: do not install anything, and do not use its `claude-seo` launcher (it
would set itself up from the network). Run its scripts as `python3 {source}/scripts/<script>.py
...`. Use the skill the task asks for:

- **One page** (the task names a page to review): load its `seo-page` skill. Read the page
  with the `fetch` tool of the `haskap-web` server, giving `save_as` (such as `page.html`),
  then run its checks on the saved page:
  `python3 {source}/scripts/page_checks.py --file page.html --base-url <url> --headers-json page.html.headers.json`
  and `python3 {source}/scripts/parse_html.py page.html --url <url> --json`.
- **A whole site** (the task asks for an audit): load its `seo-audit` skill and follow it.
  Its own scripts fetch and crawl public pages themselves (`fetch_page.py`, `crawl` options,
  robots and sitemap checks): use them, not the `fetch` tool, for an audit. Every
  connection goes through Haskap's way out, which
  admits public addresses on ports 80 and 443 only and counts each against this run's web
  limit, so keep the crawl small (at most 20 pages unless the task says otherwise). Its
  specialist agents are here (seo-technical, seo-content, seo-visual...): hand each its part
  as the skill says. Run its scripts with no proxy variables set: they refuse a proxy at a
  loopback address, and need none here. In a POSIX shell, `env -u HTTPS_PROXY -u https_proxy
  -u HTTP_PROXY -u http_proxy python3 ...`; in PowerShell, `Remove-Item Env:HTTPS_PROXY,
  Env:https_proxy, Env:HTTP_PROXY, Env:http_proxy -ErrorAction SilentlyContinue` first.

Every one of its skills is offered (`seo` routes to them). Its browser works: Playwright and
the pinned Chrome Headless Shell are installed (screenshots, rendering, visual checks with
`capture_screenshot.py` and the like). Its services work on the person's own accounts,
connected on claude-seo's page, their keys already in your environment under the variables
its scripts read: DataForSEO (`DATAFORSEO_USERNAME`, `DATAFORSEO_PASSWORD`), Moz
(`MOZ_API_KEY`), Bing Webmaster (`BING_WEBMASTER_API_KEY`), Keywords Everywhere
(`KEYWORDSEVERYWHERE_API_KEY`), Matomo (`MATOMO_URL`, `MATOMO_TOKEN`), IndexNow
(`INDEXNOW_KEY`), Google's API key (`GOOGLE_API_KEY`: PageSpeed, CrUX) and a Google service
account (`GOOGLE_APPLICATION_CREDENTIALS` names its file; `GA4_PROPERTY_ID`, `GSC_PROPERTY`).
Two MCP servers are here too: `dataforseo` (DataForSEO's own, when the person connected
DataForSEO: what seo-dataforseo and seo-maps' Tier 1 look for) and `banana` (seo-image-gen's
extension, installed: its Gemini images go through Haskap's Gemini route, paid by the person's
Gemini API key). Where one is not connected, do what its skill's free tier does and say in the
report which account would add what. Never print or copy a key.

Write the report to `{outputs}/report.md` (an audit's own files may also go in its audit
folder in the working copy): every finding with its evidence (quote the page's own words where
you cite them), and what was not checked. Finish with a one-line summary.

## The task
