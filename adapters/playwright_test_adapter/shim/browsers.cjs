// adapters/playwright_test_adapter/shim/browsers.cjs
// Purpose: Loaded first by every Node process Playwright runs in (NODE_OPTIONS, set by
//   shim/playwright.mjs), it starts each of Playwright's browsers as this run's sandbox lets it
//   start, whatever a project's configuration says: Chrome's network service inside its browser
//   process; WebKit with this installation's own players of video and sound and its own check of
//   https, not the computer's. Nothing else a program starts is changed.
// Used by: shim/playwright.mjs. Node's own modules only.
"use strict";
const childProcess = require("node:child_process");
const { existsSync, readdirSync, writeFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { basename, dirname, join } = require("node:path");

const IN_PROCESS = ["NetworkServiceInProcess2", "NetworkServiceInProcess"];

// Returns: Chrome's arguments ``args`` with its network service in its browser process, beside the
//   features they already turn on (Chrome reads the last --enable-features alone).
function chrome(args) {
  const name = "--enable-features=";
  const on = args.filter((a) => a.startsWith(name)).flatMap((a) => a.slice(name.length).split(","));
  const rest = args.filter((a) => !a.startsWith(name));
  return [`${name}${[...new Set([...on, ...IN_PROCESS])].filter(Boolean).join(",")}`, ...rest];
}

// The folder of the libraries installed with WebKit ("" when it is not in this installation). It is
//   the one Playwright's own check of what this computer has is told of.
function webkitLibraries() {
  const at = process.env.PLAYWRIGHT_BROWSERS_PATH || "";
  const found = existsSync(at) ? readdirSync(at).find((n) => n.startsWith("webkit-")) : "";
  const lib = found ? join(at, found, "minibrowser-wpe", "sys", "lib") : "";
  return lib && existsSync(join(lib, "gstreamer-1.0")) ? lib : "";
}

// Returns: a file that names the fonts installed with WebKit (its libraries' folder ``lib``), written
//   in the temporary folder, for a computer that has no list of fonts of its own; "" where it has.
function fonts(lib) {
  if (existsSync("/etc/fonts/fonts.conf")) return "";
  const at = join(tmpdir(), "haskap-webkit-fonts.conf");
  writeFileSync(at, `<?xml version="1.0"?>\n<fontconfig><dir>${join(lib, "truetype")}</dir>`
    + `<dir>/usr/share/fonts</dir><cachedir>${join(tmpdir(), "haskap-webkit-fonts")}</cachedir>`
    + "</fontconfig>\n");
  return at;
}

// Returns: the environment ``env`` for WebKit, started by ``command`` (its pw_run.sh), with what is
//   beside its libraries: the plugins of GStreamer and GIO, and the drawing of OpenGL in software
//   (it does not start without one; a run has no graphics card). What it keeps while it plays, and
//   GStreamer's list of its plugins, are in the temporary folder.
function webkit(command, env) {
  const lib = join(dirname(command), "minibrowser-wpe", "sys", "lib");
  if (!existsSync(join(lib, "gstreamer-1.0"))) return env;
  const { GST_PLUGIN_PATH, GST_PLUGIN_PATH_1_0, GIO_EXTRA_MODULES, ...rest } = env || process.env;
  const listed = fonts(lib);
  return {
    ...rest,
    ...(listed ? { FONTCONFIG_FILE: listed } : {}),
    GIO_MODULE_DIR: join(lib, "gio", "modules"),
    __EGL_VENDOR_LIBRARY_DIRS: join(lib, "egl_vendor.d"),
    LIBGL_DRIVERS_PATH: join(lib, "dri"),
    GST_PLUGIN_SYSTEM_PATH_1_0: join(lib, "gstreamer-1.0"),
    GST_PLUGIN_SCANNER: join(lib, "gstreamer-1.0", "gst-plugin-scanner"),
    GST_REGISTRY: join(tmpdir(), "haskap-webkit-players.bin"),
    WPE_SHELL_MEDIA_DISK_CACHE_PATH: tmpdir(),
  };
}

const spawn = childProcess.spawn;
childProcess.spawn = function spawnHere(command, args, options) {
  if (Array.isArray(args) && /^chrome-headless-shell(\.exe)?$/.test(basename(String(command)))) {
    return spawn.call(this, command, chrome(args), options);
  }
  // Before it starts WebKit, Playwright asks the computer for two libraries by name: the ones
  // installed with it are listed beside the computer's.
  if (command === "/sbin/ldconfig" && Array.isArray(args) && args[0] === "-p" && webkitLibraries()) {
    return spawn.call(this, "/bin/sh", ["-c", '/sbin/ldconfig -p; ls -- "$0"', webkitLibraries()],
      options);
  }
  if (Array.isArray(args) && basename(String(command)) === "pw_run.sh") {
    return spawn.call(this, command, args, { ...options, env: webkit(command, options?.env) });
  }
  return spawn.apply(this, arguments);
};
