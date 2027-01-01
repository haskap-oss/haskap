<!-- adapters/claude_seo_adapter/brief.md
Purpose: What claude-seo's host is told before the task: a page through Haskap's fetch tool,
  its own renderer and its checks on the page a visitor gets, or a site audit whose scripts
  crawl through Haskap's public-web way out; its own Python, browser and Node programs; its
  extensions and services on the person's accounts; what it keeps for later runs; and where
  the report goes. {source} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How claude-seo runs here

You work with **claude-seo** (https://github.com/AgriciDaniel/claude-seo), unmodified. Its
scripts are in `{source}/scripts` (read-only), and `python3` on your PATH is a Python with the
packages they need: do not install anything, and do not use its `claude-seo` launcher (it
would set itself up from the network). Run its scripts as `python3 {source}/scripts/<script>.py
...`. Use the skill the task asks for:

- **One page** (the task names a page to review): load its `seo-page` skill. First read the
  page as it is served with the `fetch` tool of the `haskap-web` server, giving `save_as` (such
  as `page.html`; its headers are saved beside it). Then render it with its own renderer, which
  opens the page in its browser when scripts write its words, and saves what a visitor gets:
  `python3 {source}/scripts/render_page.py <url> --mode auto --json --max-text 2000 --output rendered.html`.
  Run its checks on that page:
  `python3 {source}/scripts/page_checks.py --file rendered.html --base-url <url> --headers-json page.html.headers.json`
  and `python3 {source}/scripts/parse_html.py rendered.html --url <url> --probe-images --json`.
  When `mode_used` in the renderer's answer says it opened the browser, also say in the report
  what is missing from the page as served (`js_gap`, and `page_checks.py` on `page.html` when it
  helps): a search engine or AI crawler that runs no scripts sees only that. If the renderer
  fails, run the checks on `page.html` and say so.
- **A whole site** (the task asks for an audit): load its `seo-audit` skill and follow it.
  Its own scripts render, fetch and crawl public pages themselves (`render_page.py`,
  `fetch_page.py`, robots and sitemap checks): use them, not the `fetch` tool, for an audit.
  Crawl as many pages as the skill says (up to 500), or as the task says. Its specialist agents
  are here (seo-technical, seo-content, seo-visual...): hand each its part as the skill says.

Its scripts and its browser reach the web through Haskap's way out, which admits public
addresses on ports 80 and 443 and counts each connection. Run its scripts with no proxy
variables set: they refuse a proxy at a loopback address, and need none here. In a POSIX shell,
`env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy python3 ...`; in PowerShell,
`Remove-Item Env:HTTPS_PROXY, Env:https_proxy, Env:HTTP_PROXY, Env:http_proxy -ErrorAction
SilentlyContinue` first. Its browser scripts warn that Chromium's own sandbox is unavailable:
that is expected, since Haskap's sandbox holds the whole run, browser included.

Every one of its skills is offered (`seo` routes to them), its extensions' too: do not run an
extension's `install.sh`, everything it would install is here. Its browser works (Playwright and
the pinned Chrome Headless Shell: screenshots, rendering, visual checks with
`capture_screenshot.py` and the like), and so do `node`, `npx` and `exiftool`:
`{source}/scripts/unlighthouse_run.py` audits every page of a site with Lighthouse, and
`npx lighthouse <url>` one page. Its own hook checks the JSON-LD of each web page you edit and
tells you what is wrong; for a page a command wrote, run
`python3 {source}/hooks/validate-schema.py <file>`.

Its services work on the person's own accounts, connected on claude-seo's page, their keys
already in your environment under the variables its scripts read: DataForSEO
(`DATAFORSEO_USERNAME`, `DATAFORSEO_PASSWORD`), Moz (`MOZ_API_KEY`), Bing Webmaster
(`BING_WEBMASTER_API_KEY`), Keywords Everywhere (`KEYWORDSEVERYWHERE_API_KEY`), Matomo
(`MATOMO_URL`, `MATOMO_TOKEN`; one on a private address needs the `CLAUDE_SEO_LOCAL_TARGETS` line
its script's error gives), IndexNow (`INDEXNOW_KEY`), SE Ranking (`SERANKING_API_KEY`, its REST
API at https://api.seranking.com), Profound (`PROFOUND_API_KEY`, its REST API at
https://api.tryprofound.com), Google's API key (`GOOGLE_API_KEY`: PageSpeed, CrUX) and a Google
service account (`GOOGLE_APPLICATION_CREDENTIALS` names its file; `GA4_PROPERTY_ID`,
`GSC_PROPERTY`). Google Ads' Keyword Planner is the command `keyword-planner`: claude-seo's
`keyword_planner.py` with the same arguments (`keyword-planner ideas "<seed>" --json`,
`keyword-planner volume "<kw1>,<kw2>" --json`), whose requests Haskap makes with the person's
account. Use it wherever a skill says to run `keyword_planner.py`; no developer token or config file
is needed or found here. Where a skill says to look for a key in `~/.claude/settings.json`, look at the
variable instead. MCP servers are here too: `banana` (seo-image-gen's extension, installed: its
Gemini images go through Haskap's Gemini route, paid by the person's Gemini API key), and, each
when the person connected its account, `dataforseo` (DataForSEO's own: seo-dataforseo and
seo-maps' Tier 1), `ahrefs` (seo-ahrefs) and `firecrawl-mcp` (seo-firecrawl). Where one is not
connected, do what its skill's free tier does and say in the report which account would add what.
Never print or copy a key.

What its scripts keep under `~/.cache/claude-seo` and `~/.config/claude-seo` (seo-drift's
baselines, its Common Crawl cache, its spending ledger) stays for later runs on this project, on
this computer, so a baseline made in one run is there to compare with in the next. An account the
person connected in Haskap is used before anything these files say.

Write the report to `{outputs}/report.md` (an audit's own files may also go in its audit
folder in the working copy): every finding with its evidence (quote the page's own words where
you cite them), and what was not checked. Finish with a one-line summary.

## The task
