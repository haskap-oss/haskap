// adapters/gstack_adapter/shim/chrome.ts: shim/chrome for Windows, which runs no #! script by its
// name: compiled by the pinned Bun into gstack's installation at install (bin/chrome.exe), the
// Chrome gstack's browser starts there (GSTACK_CHROMIUM_PATH, found with its .exe). Every launch
// runs the pinned Chrome Headless Shell, without Chrome's own sandbox (the jail is its sandbox):
// the full Chrome cannot start in Windows' sandbox (an AppContainer), whose programs may make a
// named pipe only under \\.\pipe\LOCAL\, and Chrome's crash reporter makes its own elsewhere and
// stops Chrome when it cannot (a headed Chrome would also open its window on the person's own
// desktop, outside the run). A launch that is not headless-only (gstack's headed browser, its
// sidebar extension's) is given its DevTools on this jail's loopback (port 9222) and gstack's
// live view of it (live-view.ts beside this program, on port 7690), which the person opens from
// the run's page as its preview, as shim/chrome gives on Linux; its extension is not loaded (the
// shell runs none). Chrome is given this program's standard handles and Playwright's DevTools pipe
// (descriptors 3 and 4) as they are, and its exit code is this program's. Asked only its version
// (gstack reads it for its user agent), it answers the pinned version itself: Chrome on Windows
// prints none.
import { spawn } from "bun";
import { dirname, join } from "node:path";

const here = dirname(process.execPath);
const shell = join(here, "..", "browsers", "chromium_headless_shell-1254",
  "chrome-headless-shell-win64", "chrome-headless-shell.exe");
const args = process.argv.slice(2);
// Descriptors 3 and 4 passed on only when Playwright gave them (--remote-debugging-pipe).
const stdio: any[] = ["inherit", "inherit", "inherit"];
if (args.includes("--remote-debugging-pipe")) stdio.push(3, 4);

if (args.includes("--version")) {
  console.log("Google Chrome for Testing 158.0.8127.18");
  process.exit(0);
}
let argv = [shell, "--no-sandbox", ...args];
if (!args.includes("--headless")) {
  const port = process.env.GSTACK_LIVE_VIEW_PORT || "7690";
  const cdp = process.env.GSTACK_LIVE_VIEW_CDP_PORT || "9222";
  spawn([join(here, "..", "bun", "bun.exe"), join(here, "live-view.ts"), port, cdp], {
    stdio: ["ignore", "ignore", "ignore"], windowsHide: true,
  }).unref();
  argv = [shell, "--no-sandbox", "--remote-debugging-address=127.0.0.1",
    `--remote-debugging-port=${cdp}`, ...args];
}
const child = spawn(argv, { stdio, windowsHide: true });
process.exit(await child.exited);
