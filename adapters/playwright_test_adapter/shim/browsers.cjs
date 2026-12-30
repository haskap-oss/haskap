// adapters/playwright_test_adapter/shim/browsers.cjs
// Purpose: Loaded first by every Node process Playwright runs in (NODE_OPTIONS, set by
//   shim/playwright.mjs), it starts each of Playwright's browsers as this run's sandbox lets it
//   start, whatever a project's configuration says: Chrome's network service inside its browser
//   process, and its socket, when it has a window, where its path is short enough; WebKit with
//   this installation's own players of video and sound and its own check of https, not the
//   computer's. Beside the first browser with a window (not headless) it starts the page that
//   shows the run's display live (shim/window.mjs), for the person to open from the run's page.
//   Nothing else a program starts is changed.
// Used by: shim/playwright.mjs. Node's own modules only.
"use strict";
const childProcess = require("node:child_process");
const { existsSync, readdirSync, writeFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { basename, dirname, join } = require("node:path");
const { crc32 } = require("node:zlib");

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

// Returns: What starts WebKit's build with a window (GTK's), as its own scripts do, with what is
//   installed with its headless one beside its own libraries; null when it is not in this
//   installation. ``command`` is its pw_run.sh and ``env`` the environment ``webkit`` made.
function webkitWindow(command, env) {
  const [own, lib] = [join(dirname(command), "minibrowser-gtk"), webkitLibraries()];
  if (!existsSync(join(own, "bin", "MiniBrowser")) || !lib) return null;
  return {
    program: join(own, "bin", "MiniBrowser"),
    env: { ...env, WEBKIT_FORCE_COMPLEX_TEXT: "1", WEBKIT_EXEC_PATH: join(own, "bin"),
      WEBKIT_INJECTED_BUNDLE_PATH: join(own, "lib"), GDK_BACKEND: "x11",
      GSETTINGS_BACKEND: "memory", GDK_PIXBUF_MODULE_FILE: "/dev/null",
      LD_LIBRARY_PATH: [join(own, "lib"), join(own, "sys", "lib"), lib].join(":") },
  };
}

// Whether program ``command`` with ``args`` is one of Playwright's browsers started with a window.
function visible(command, args) {
  const name = basename(command);
  if (args.some((a) => /^--?headless/.test(a))) return false;
  return name === "chrome" || name === "pw_run.sh"
    || (name === "firefox" && args.some((a) => a.startsWith("-juggler")));
}

// Starts the page that shows this run's display (Linux: a run there has one), on a port of this run's
//   own between 7700 and 7799; a second one ends by itself. The browser does not wait for it.
function showDisplay() {
  if (process.platform !== "linux" || !process.env.DISPLAY || showDisplay.done) return;
  showDisplay.done = true;
  const port = process.env.HASKAP_WINDOW_PORT || String(7700 + crc32(tmpdir()) % 100);
  const { NODE_OPTIONS, ...env } = process.env;
  spawn.call(childProcess, process.execPath, [join(__dirname, "window.mjs"), port],
    { env, detached: true, stdio: "ignore" }).on("error", () => {}).unref();
}

const spawn = childProcess.spawn;
childProcess.spawn = function spawnHere(command, args, options) {
  if (Array.isArray(args) && visible(String(command), args)) showDisplay();
  if (Array.isArray(args) && /^chrome(-headless-shell)?(\.exe)?$/.test(basename(String(command)))) {
    // With a window it keeps a Unix socket in the temporary folder, whose path is at most 107
    // characters: the run's own folder can pass that, the sandbox's own /tmp cannot.
    const env = process.platform === "linux" && visible(String(command), args)
      ? { env: { ...(options?.env || process.env), TMPDIR: "/tmp" } } : {};
    return spawn.call(this, command, chrome(args), { ...options, ...env });
  }
  // Before it starts WebKit, Playwright asks the computer for two libraries by name: the ones
  // installed with it are listed beside the computer's.
  if (command === "/sbin/ldconfig" && Array.isArray(args) && args[0] === "-p" && webkitLibraries()) {
    return spawn.call(this, "/bin/sh", ["-c", '/sbin/ldconfig -p; ls -- "$0"', webkitLibraries()],
      options);
  }
  if (Array.isArray(args) && basename(String(command)) === "pw_run.sh") {
    const env = webkit(command, options?.env);
    const shown = visible(String(command), args) ? webkitWindow(command, env) : null;
    return spawn.call(this, shown?.program || command, args, { ...options, env: shown?.env || env });
  }
  return spawn.apply(this, arguments);
};
