<!-- adapters/playwright_test_adapter/brief.md
Purpose: What Playwright Test's host is told before the task: how to test the app in a
  browser with the pinned Playwright Test in this sandbox (the app started by Playwright's
  own webServer, its headless browsers), its agents, tools and skills, and where the test
  report and screenshots go. {install} and {outputs} are filled in per run; this comment is
  left out.
  Its Windows section has the same steps with its commands as PowerShell (its hosts' shell
  there) runs them, Windows' paths as TypeScript reads them (String.raw), and a static server
  on the pinned Node (there is no python3 in its host's jail on Windows).
Used by: harness.entries.packs.brief (manifest pack.brief). -->
<!-- not windows -->
# How browser testing runs here

You test the app in this folder in a real browser with **Playwright Test 1.64.1**
(https://playwright.dev, unmodified). Do the task at the end this way.

## What this sandbox has, and what it does not

- `playwright` (its own command line, also as `npx playwright`), `playwright-cli` and `node`
  (Node 24) are on your PATH, and tests and a config can import `@playwright/test`. Nothing can be
  installed (`npm install`, `npx playwright install`): there is no network.
- The browsers are Playwright's own **Chrome**, and on Linux **Firefox** and **WebKit**
  (`devices['Desktop Chrome']`, `'Desktop Firefox'`, `'Desktop Safari'`; a phone's device too), headless
  as a rule; a branded `channel` is not here. Test in Chrome; add the others when the task or the
  project's own configuration asks for them.
- On Linux, when `DISPLAY` is set, a browser can also be **visible**: `--headed`, `headless: false`,
  `--debug` (the Inspector), `playwright codegen <url>`, `playwright-cli open --headed`. It draws on a
  display of this sandbox, and the person sees it live from this run's page in Haskap (its live
  preview, a port from 7700 to 7799) and can click and type in it. Use it when the task asks to see
  the browser or to do a step by hand; the person needs a moment to open the page, so keep the browser
  open for them (`--workers=1`, `page.pause()` with `--debug`, or codegen, which stays open until they
  close it), and start what stays open with `setsid <command> &`.
- On Linux a page of Playwright's own opens the same way, on the port you give it (1024 or higher):
  UI mode (`setsid playwright test --ui --ui-host=127.0.0.1 --ui-port=9325 &`), a trace
  (`playwright show-trace --host 127.0.0.1 --port 9322 <trace.zip>`), the HTML report
  (`playwright show-report --host 127.0.0.1 --port 9323 <folder>`), its dashboard (`playwright-cli
  show --port 9324`). Say which port to open.
- The app runs only inside this sandbox, on `127.0.0.1`. Start it with Playwright's own
  `webServer` setting (it starts the app, waits for its URL and stops it after), using what
  the app already has (its start script, `python3 -m http.server` for static files). If the
  app needs packages that are not installed in this folder, say so and test what you can.

## What you have besides

- The **playwright-test** tools (an MCP server): they list and run this folder's tests, pause one
  that fails, and drive its page. They read the `playwright.config.ts` of this folder.
- Three sub-agents that work with them: **playwright-test-planner** (explores the app and
  writes a test plan in `specs/`), **playwright-test-generator** (writes one test of the plan)
  and **playwright-test-healer** (finds out why a test fails, and repairs it). Use them when the
  task asks for a plan, for tests of a whole app, or for broken tests to be fixed: the planner
  first, then the generator for each test one after another, then the healer. The planner needs
  a seed test: a `seed.spec.ts` in the tests folder that opens the app.
- The skills `playwright-cli` (a browser from the shell), `playwright-component-testing` and
  `playwright-trace` (what happened in a recorded run).
  The browser `playwright-cli open` starts stays open for your next commands. An app started for
  it in one command may end with that command: on Linux start it as `setsid <command> &`.

## 1. Write the tests in this folder

A project with tests of its own keeps its folders and its configuration. Otherwise put the tests
in `e2e/` as `*.spec.ts`, importing from `@playwright/test`, using relative URLs
(`page.goto('/')`) so they work anywhere. Cover what the task asks for; keep it small.
In each new test save at least one screenshot of what it checked:
`await page.screenshot({ path: '{outputs}/screenshots/<test-name>.png' })`.

## 2. Run them with this configuration

A project without a `playwright.config.ts` gets this one, in this folder (change the
`webServer` command, its port and `testDir` as needed):

```ts
import { defineConfig, devices } from '@playwright/test';
export default defineConfig({
  testDir: './e2e',
  webServer: { command: '<how this app starts>', url: 'http://127.0.0.1:<port>', timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:<port>', screenshot: 'on' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
});
```

Then run, as one command:

    PLAYWRIGHT_JSON_OUTPUT_FILE={outputs}/report.json PLAYWRIGHT_HTML_OUTPUT_DIR={outputs}/report playwright test --output {outputs}/test-results --reporter=json,html,list

If the browser cannot load the app (a `net::ERR_...` error) while the server answers, run
the same command once more with `DEBUG=pw:browser` added and report what Chrome printed;
do not try other ways around it.

## 3. Deliver

`{outputs}/report.json` (Playwright's JSON report) and `{outputs}/screenshots/*.png` are what
the person sees. If a test fails because the app is wrong, keep the test and report the
failure; fix a test only when the test itself is wrong. Finish with a short summary: what was
tested, in which browsers, what passed and what failed.
<!-- /not windows -->
<!-- windows -->
# How browser testing runs here

You test the app in this folder in a real browser with **Playwright Test 1.64.1**
(https://playwright.dev, unmodified). Do the task at the end this way.

## What this sandbox has, and what it does not

- Your shell is PowerShell. `playwright` (Playwright Test's own command line) and `node`
  (Node 24) are on your PATH. Its packages are in `{install}/packages/node_modules`: set
  `$env:NODE_PATH` to that folder in every `playwright` command so tests and the config can
  import `@playwright/test`. Nothing can be installed (`npm install`, `npx playwright
  install`): there is no network.
- Requests to the app must not go through a proxy: run every `playwright` command (and
  anything else that talks to the app) with the proxy variables removed, as below.
- The browser is **Chrome Headless Shell** at `{install}/browsers/chromium_headless_shell-1248/chrome-headless-shell-win64/chrome-headless-shell.exe`.
  It runs headless only; there is no display. Keep the launch options below as they are: its
  network service must run inside the browser process here.
- The app runs only inside this sandbox, on `127.0.0.1`. Start it with Playwright's own
  `webServer` setting (it starts the app, waits for its URL and stops it after), using what
  the app already has (its start script). For static files use the server on Node below
  (there is no Python here). If the app needs packages that are not installed in this
  folder, say so and test what you can.
- Write Windows paths in TypeScript as ``String.raw`C:\...` `` (as below), so their
  backslashes stay as they are.

## What you have besides

- The **playwright-test** tools (an MCP server): they list and run this folder's tests, pause one
  that fails, and drive its page. They read the `playwright.config.ts` of this folder.
- Three sub-agents that work with them: **playwright-test-planner** (explores the app and
  writes a test plan in `specs\`), **playwright-test-generator** (writes one test of the plan)
  and **playwright-test-healer** (finds out why a test fails, and repairs it). Use them when the
  task asks for a plan, for tests of a whole app, or for broken tests to be fixed. The planner
  needs a seed test: a `seed.spec.ts` in the tests folder that opens the app.
- The skills `playwright-cli` (a browser from the shell), `playwright-component-testing` and
  `playwright-trace` (what happened in a recorded run). Firefox and WebKit are not here.

## 1. Write the tests in this folder

Put the tests in `e2e\` as `*.spec.ts`, importing from `@playwright/test`, using relative
URLs (`page.goto('/')`) so they work anywhere. Cover what the task asks for; keep it small.
In each test save at least one screenshot of what it checked:
``await page.screenshot({ path: String.raw`{outputs}/screenshots/<test-name>.png` })``.

## 2. Run them with this configuration

Write this file as `{outputs}/playwright.config.ts` (it is this run's own; do not put it in
this folder), changing only the `webServer` command, its port and `testDir` if needed:

```ts
import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: String.raw`<this folder>\e2e`,
  outputDir: String.raw`{outputs}/test-results`,
  reporter: [['json', { outputFile: String.raw`{outputs}/report.json` }],
             ['html', { outputFolder: String.raw`{outputs}/report`, open: 'never' }], ['list']],
  webServer: { command: '<how this app starts>', url: 'http://127.0.0.1:<port>',
               cwd: String.raw`<this folder>`, timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:<port>', headless: true, screenshot: 'on',
         launchOptions: { executablePath: String.raw`{install}/browsers/chromium_headless_shell-1248/chrome-headless-shell-win64/chrome-headless-shell.exe`,
                          args: ['--no-proxy-server', '--enable-features=CDPScreenshotNewSurface,'
                                 + 'NetworkServiceInProcess2,NetworkServiceInProcess'] } },
});
```

For static files, this `webServer` command serves the folder on port 8791:

```ts
command: `node -e "require('http').createServer((q,s)=>require('fs').readFile('.'+decodeURIComponent((q.url.split('?')[0]=='/'?'/index.html':q.url.split('?')[0])),(e,d)=>{s.writeHead(e?404:200);s.end(e?'':d)})).listen(8791,'127.0.0.1')"`,
```

Then run, as one command:

    Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY -ErrorAction SilentlyContinue; $env:NODE_PATH = '{install}/packages/node_modules'; playwright test --config '{outputs}/playwright.config.ts'

If the browser cannot load the app (a `net::ERR_...` error) while the server answers, run
the same command once more with `$env:DEBUG = 'pw:browser';` added at its start and report
what Chrome printed; do not try other ways around it.

## 3. Deliver

`{outputs}/report.json` (Playwright's JSON report) and `{outputs}/screenshots/*.png` are what
the person sees. If a test fails because the app is wrong, keep the test and report the
failure; fix a test only when the test itself is wrong. Finish with a short summary: what was
tested, what passed and what failed.
<!-- /windows -->
