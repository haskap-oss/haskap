// adapters/markdownlint_cli2_adapter/shim/haskap_markdownlint_needs.mjs
// Purpose: Learns which npm packages a project's .cjs and .mjs options and configuration files
//   (code) need that the project has not installed, by running each in the jail as
//   markdownlint-cli2 runs it (imported by its URL) with a module hook that records every
//   package it requires or imports that cannot be found (each answered by a stand-in, so the
//   file runs on and names the rest), then reading the options it exports: each customRules
//   string, markdownItPlugins name and (the top folder's) outputFormatters name it cannot
//   resolve from that folder and its modulePaths, as markdownlint-cli2 resolves them
//   (markdownlint's resolveModule). Those packages, with the ones the runner found in the
//   project's .jsonc and .yaml options files, are then installed by the pinned npm (its argv
//   given), scripts never run, into the run's scratch, before markdownlint-cli2 starts.
// Used by: adapters/markdownlint_cli2_adapter/runner.py (with_packages, when the project has
//   code options files).
// Inputs: argv[2] is a JSON file: {"files": [[folder, file, is it an options file (not a
//   .markdownlint.* configuration), is it the top folder's]], "versions": {package: the
//   version its lockfile locks or the range its package.json gives}, "static": [npm specs the
//   runner found], "resolve": markdownlint's resolve-module.cjs, "stub": a CommonJS stand-in
//   module, "npm": the npm argv up to its specs}.
// Outputs: Exit 0 when nothing was needed or npm installed it; 3 when npm could not.

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import { createRequire, registerHooks } from "node:module";
import { pathToFileURL } from "node:url";

const NPM_FAILED = 3;
const spec = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const require = createRequire(import.meta.url);
const NPM_NAME = /^(@[a-z0-9][a-z0-9._~-]*\/)?[a-z0-9][a-z0-9._~-]*$/u;

// Returns: The npm package module id ``mid`` names ("x", "@scope/pkg/sub" -> its package),
//   or "" for a path, a URL, a built-in module or anything else (runner.py: package_of).
const packageOf = (mid) => {
  if (typeof mid !== "string" || /^[./~]/u.test(mid) || mid.includes("\\")
      || mid.includes(":")) {
    return "";
  }
  const parts = mid.split("/");
  const name = mid.startsWith("@") ? parts.slice(0, 2).join("/") : parts[0];
  return NPM_NAME.test(name) ? name : "";
};

// The packages it needs: each package name found missing.
const needed = new Set();
// The export names an ESM import of a missing module asked for (by its id), so its stand-in
// gives them on the next try.
const names = new Map();
const NOT_FOUND = new Set(["ERR_MODULE_NOT_FOUND", "MODULE_NOT_FOUND"]);

// An ESM stand-in for missing module ``mid``: a callable, endlessly nested value as its
// default and as each export name an import of it asked for.
const esmStub = (mid) => {
  const own = [...(names.get(mid) ?? [])].filter((n) => n !== "default");
  const code = "const p = new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive"
    + " ? () => '' : (k === 'then' ? undefined : p), apply: () => p, construct: () => ({})});\n"
    + "export default p;\n"
    + own.map((n) => `export { p as ${JSON.stringify(n)} };\n`).join("");
  return `data:text/javascript,${encodeURIComponent(code)}`;
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      const name = packageOf(specifier);
      if (!NOT_FOUND.has(error?.code) || !name) {
        throw error;
      }
      needed.add(name);
      return (context.conditions ?? []).includes("require")
        ? { "url": pathToFileURL(spec.stub).href, "format": "commonjs", "shortCircuit": true }
        : { "url": esmStub(specifier), "format": "module", "shortCircuit": true };
    }
  }
});

// Returns: What ``file`` exports by default, imported as markdownlint-cli2 imports it (again,
//   by a new URL, while an import of a missing module asks for export names its stand-in
//   lacks); undefined when it cannot be run (markdownlint-cli2 then says why itself).
const run = async (file) => {
  for (let attempt = 0; attempt < 16; attempt++) {
    const url = pathToFileURL(file);
    if (attempt) {
      url.search = `haskap-try=${attempt}`;
    }
    try {
      return (await import(url.href)).default;
    } catch (error) {
      const asked = /export named '([^']+)'/u.exec(String(error?.message))
        ?? /requested module '[^']*' does not provide an export named '([^']+)'/u
          .exec(String(error?.message));
      const from = /requested module '([^']+)'/u.exec(String(error?.message));
      if (!asked || !from || !needed.has(packageOf(from[1]))) {
        return undefined;
      }
      names.set(from[1], new Set([...(names.get(from[1]) ?? []), asked[1]]));
    }
  }
  return undefined;
};

const { resolveModule } = require(spec.resolve);
const listed = (options, key) => (Array.isArray(options?.[key]) ? options[key] : []);
for (const [dir, file, isOptions, top] of spec.files) {
  const options = await run(file);
  if (!isOptions || !options || typeof options !== "object") {
    continue;
  }
  const modulePaths = listed(options, "modulePaths").filter((p) => typeof p === "string");
  const ids = [
    ...listed(options, "customRules").filter((r) => typeof r === "string"),
    ...[...listed(options, "markdownItPlugins"),
      ...(top ? listed(options, "outputFormatters") : [])]
      .filter((p) => Array.isArray(p) && typeof p[0] === "string").map((p) => p[0])
  ];
  for (const id of ids) {
    if (!packageOf(id)) {
      continue;
    }
    try {
      resolveModule(id, [dir, ...modulePaths.map((p) => `${dir}/${p}`)]);
    } catch {
      needed.add(packageOf(id));
    }
  }
}

const already = new Set(spec.static.map((s) => s.replace(/(?<=.)@.*$/u, "")));
const specs = [...spec.static, ...[...needed].filter((n) => !already.has(n)).sort()
  .map((n) => (spec.versions[n] ? `${n}@${spec.versions[n]}` : n))];
if (specs.length) {
  const [program, ...args] = spec.npm;
  const done = spawnSync(program, [...args, ...specs], { "stdio": ["ignore", 2, 2] });
  if (done.status !== 0) {
    console.error(`npm could not install ${specs.join(" ")}`);
    process.exit(NPM_FAILED);
  }
}
process.exit(0);
