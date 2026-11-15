<!-- adapters/claude_seo_adapter/brief.md
Purpose: What claude-seo's host is told before the task: a page through Haskap's fetch tool
  and its checks on the saved page, or a site audit whose scripts crawl through Haskap's
  public-web way out; its own Python; what is skipped; and where the report goes. {source} and {outputs} are filled in per run; this comment is left out.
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
  limit, so keep the crawl small (at most 20 pages unless the task says otherwise). Run its
  specialists inline, one after another: there are no sub-agents here. Run its scripts
  with `env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy python3 ...`: they
  refuse a proxy at a loopback address, and need none here.

Either way, **skip what needs another service or a browser**: Google (PageSpeed, CrUX, Search
Console, Analytics), DataForSEO, Moz, Bing, maps, image generation, screenshots and
rendering. Say in the report what was not checked and why.

Write the report to `{outputs}/report.md` (an audit's own files may also go in its audit
folder in the working copy): every finding with its evidence (quote the page's own words where
you cite them), and what was not checked. Finish with a one-line summary.

## The task
