// adapters/playwright_test_adapter/shim/browsers.cjs
// Purpose: Loaded first by every Node process Playwright runs in (NODE_OPTIONS, set by
//   shim/playwright.mjs), it starts each of Playwright's browsers as this run's sandbox lets it
//   start, whatever a project's configuration says: Chrome's network service inside its browser
//   process. Nothing else a program starts is changed.
// Used by: shim/playwright.mjs. Node's own modules only.
"use strict";
const childProcess = require("node:child_process");
const { basename } = require("node:path");

const IN_PROCESS = ["NetworkServiceInProcess2", "NetworkServiceInProcess"];

// Returns: Chrome's arguments ``args`` with its network service in its browser process, beside the
//   features they already turn on (Chrome reads the last --enable-features alone).
function chrome(args) {
  const name = "--enable-features=";
  const on = args.filter((a) => a.startsWith(name)).flatMap((a) => a.slice(name.length).split(","));
  const rest = args.filter((a) => !a.startsWith(name));
  return [`${name}${[...new Set([...on, ...IN_PROCESS])].filter(Boolean).join(",")}`, ...rest];
}

const spawn = childProcess.spawn;
childProcess.spawn = function spawnHere(command, args, options) {
  if (Array.isArray(args) && /^chrome-headless-shell(\.exe)?$/.test(basename(String(command)))) {
    return spawn.call(this, command, chrome(args), options);
  }
  return spawn.apply(this, arguments);
};
