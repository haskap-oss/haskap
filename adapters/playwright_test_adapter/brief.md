<!-- adapters/playwright_test_adapter/brief.md
Purpose: What Playwright Test's host is told before the task: how to test the app in a
  browser with the pinned Playwright Test in this sandbox (the app started by Playwright's
  own webServer, headless Chrome), and where the test report and screenshots go. {install}
  and {outputs} are filled in per run; this comment is left out.
  Its Windows section has the same steps with its commands as PowerShell (its hosts' shell
  there) runs them, Windows' paths as TypeScript reads them (String.raw), and a static server
  on the pinned Node (there is no python3 in its host's jail on Windows).
Used by: harness.entries.packs.brief (manifest pack.brief). -->
<!-- not windows -->
# How browser testing runs here

You test the app in this folder in a real browser with **Playwright Test 1.64.1**
(https://playwright.dev, unmodified). Do the task at the end this way.

## What this sandbox has, and what it does not

- `playwright` (Playwright Test's own command line) and `node` (Node 24) are on your PATH.
  Its packages are in `{install}/packages/node_modules`: start every `playwright` command with
  `NODE_PATH={install}/packages/node_modules` so tests and the config can import `@playwright/test`.
  Nothing can be installed (`npm install`, `npx playwright install`): there is no network.
- Requests to the app must not go through a proxy: run every `playwright` command (and
  anything else that talks to the app) with the proxy variables unset, as below.
- The browser is **Chrome Headless Shell** at `{install}/browser/chrome-headless-shell`. It
  runs headless only; there is no display. Keep the launch options below as they are: its
  network service must run inside the browser process here.
- The app runs only inside this sandbox, on `127.0.0.1`. Start it with Playwright's own
  `webServer` setting (it starts the app, waits for its URL and stops it after), using what
  the app already has (its start script, `python3 -m http.server` for static files). If the
  app needs packages that are not installed in this folder, say so and test what you can.

## 1. Write the tests in this folder

Put the tests in `e2e/` as `*.spec.ts`, importing from `@playwright/test`, using relative
URLs (`page.goto('/')`) so they work anywhere. Cover what the task asks for; keep it small.
In each test save at least one screenshot of what it checked:
`await page.screenshot({ path: '{outputs}/screenshots/<test-name>.png' })`.

## 2. Run them with this configuration

Write this file as `{outputs}/playwright.config.ts` (it is this run's own; do not put it in
this folder), changing only the `webServer` command, its port and `testDir` if needed:

```ts
import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: '<this folder>/e2e',
  outputDir: '{outputs}/test-results',
  reporter: [['json', { outputFile: '{outputs}/report.json' }],
             ['html', { outputFolder: '{outputs}/report', open: 'never' }], ['list']],
  webServer: { command: '<how this app starts>', url: 'http://127.0.0.1:<port>',
               cwd: '<this folder>', timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:<port>', headless: true, screenshot: 'on',
         launchOptions: { executablePath: '{install}/browser/chrome-headless-shell',
                          args: ['--no-proxy-server', '--enable-features=CDPScreenshotNewSurface,'
                                 + 'NetworkServiceInProcess2,NetworkServiceInProcess'] } },
});
```

Then run, as one command:

    env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy NODE_PATH={install}/packages/node_modules playwright test --config {outputs}/playwright.config.ts

If the browser cannot load the app (a `net::ERR_...` error) while the server answers, run
the same command once more with `DEBUG=pw:browser` added and report what Chrome printed;
do not try other ways around it.

## 3. Deliver

`{outputs}/report.json` (Playwright's JSON report) and `{outputs}/screenshots/*.png` are what
the person sees. If a test fails because the app is wrong, keep the test and report the
failure; fix a test only when the test itself is wrong. Finish with a short summary: what was
tested, what passed and what failed.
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
- The browser is **Chrome Headless Shell** at `{install}/browser/chrome-headless-shell.exe`.
  It runs headless only; there is no display. Keep the launch options below as they are: its
  network service must run inside the browser process here.
- The app runs only inside this sandbox, on `127.0.0.1`. Start it with Playwright's own
  `webServer` setting (it starts the app, waits for its URL and stops it after), using what
  the app already has (its start script). For static files use the server on Node below
  (there is no Python here). If the app needs packages that are not installed in this
  folder, say so and test what you can.
- Write Windows paths in TypeScript as ``String.raw`C:\...` `` (as below), so their
  backslashes stay as they are.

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
         launchOptions: { executablePath: String.raw`{install}/browser/chrome-headless-shell.exe`,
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
