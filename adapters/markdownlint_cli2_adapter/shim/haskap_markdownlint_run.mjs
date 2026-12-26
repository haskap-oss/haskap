// adapters/markdownlint_cli2_adapter/shim/haskap_markdownlint_run.mjs
// Purpose: Starts markdownlint-cli2 (its pinned, unmodified markdownlint-cli2.mjs) in a
//   person's own run exactly as its markdownlint-cli2-bin.mjs does, in the working copy
//   itself, so it reads every configuration it reads there (its .markdownlint-cli2.* and
//   .markdownlint.* files in every folder, .cjs and .mjs ones included, their "extends",
//   custom rules, plugins, ignores, gitignore and inline comments), with three things set
//   through its documented optionsOverride: Haskap's SARIF findings written beside the
//   project's own outputFormatters (or, where it names none, its default formatter), and no
//   --fix (the working copy is read-only here; its fix entry point fixes). Report files the
//   project's own formatters write in the working copy are written into the run's outputs
//   (reports/) instead, at the same relative path.
// Used by: adapters/markdownlint_cli2_adapter/runner.py (a person's own lint run).
// Inputs: argv[2] is a JSON file: {"cli": its markdownlint-cli2.mjs, "sarif": its SARIF
//   formatter, "default": its default formatter, "resolve": markdownlint's
//   resolve-module.cjs, "findings": where the SARIF goes, "reports": the outputs folder its
//   own formatters' files go to, "keep": folders a write is left in (the run's own),
//   "library": the person's Library folder or null}; the rest are its own arguments (globs).

import fs from "node:fs";
import { createRequire, syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const spec = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const args = process.argv.slice(3);
const require = createRequire(import.meta.url);
const load = async (file) => (await import(pathToFileURL(file).href)).default;
const baseDir = process.cwd();

// Its own options files, in the order it takes the first of in a folder
// (markdownlint-cli2.mjs: optionsFiles).
const OPTIONS_FILES = [".markdownlint-cli2.jsonc", ".markdownlint-cli2.yaml",
  ".markdownlint-cli2.cjs", ".markdownlint-cli2.mjs"];

// Returns: The outputFormatters of the project's own options file at the top (the only one it
//   takes them from), read as it reads it; undefined where it has none or it cannot be read
//   (markdownlint-cli2 then reports why itself).
const projectFormatters = async () => {
  const name = OPTIONS_FILES.find((n) => {
    try {
      fs.accessSync(path.join(baseDir, n));
      return true;
    } catch {
      return false;
    }
  });
  if (!name) {
    return undefined;
  }
  const file = path.join(baseDir, name);
  try {
    let options;
    if (name.endsWith(".jsonc") || name.endsWith(".yaml")) {
      const parser = path.join(path.dirname(spec.cli), "parsers",
        name.endsWith(".jsonc") ? "jsonc-parse.mjs" : "yaml-parse.mjs");
      options = (await load(parser))(fs.readFileSync(file, "utf8"));
    } else {
      // Imported by the same URL it imports it by (markdownlint's resolveModule), so the
      // module runs once: its later import of it is Node's cached one.
      const { resolveModule } = require(spec.resolve);
      options = await load(resolveModule(file, [baseDir]));
    }
    return options?.outputFormatters;
  } catch {
    return undefined;
  }
};

// The person's Library files are linted beside the working copy; in Haskap's findings they
// are named library/<path>, as in a check. (It names a file by its / path, on Windows too.)
const libraryPrefix = spec.library
  ? `${path.relative(baseDir, spec.library).split(path.sep).join("/")}/` : null;
const sarif = await load(spec.sarif);
const findings = (options, params) => sarif({
  ...options,
  "results": options.results.map((r) => (libraryPrefix && r.fileName.startsWith(libraryPrefix))
    ? { ...r, "fileName": `library/${r.fileName.slice(libraryPrefix.length)}` }
    : r)
}, params);

const theirs = await projectFormatters();
const outputFormatters = [
  ...(Array.isArray(theirs) ? theirs : [ [ await load(spec.default) ] ]),
  [ findings, { "name": spec.findings } ]
];

// A file it (its formatters) writes in the working copy, read-only here, is written into the
// run's outputs (reports/) instead, at the same relative path: node:fs's writeFile,
// writeFileSync and promises.writeFile, as every formatter writes its report.
const inside = (p, dir) => {
  const rel = path.relative(dir, p);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
};
const toReports = (file) => {
  if ((typeof file !== "string") && !(file instanceof URL)) {
    return file;
  }
  const target = path.resolve(baseDir, (file instanceof URL) ? fileURLToPath(file) : file);
  if (!inside(target, baseDir) || spec.keep.some((dir) => inside(target, dir))) {
    return file;
  }
  const moved = path.join(spec.reports, path.relative(baseDir, target));
  fs.mkdirSync(path.dirname(moved), { "recursive": true });
  return moved;
};
const writes = {
  "promises": fs.promises.writeFile, "async": fs.writeFile, "sync": fs.writeFileSync
};
fs.promises.writeFile = (file, ...rest) => writes.promises(toReports(file), ...rest);
fs.writeFile = (file, ...rest) => writes.async(toReports(file), ...rest);
fs.writeFileSync = (file, ...rest) => writes.sync(toReports(file), ...rest);
syncBuiltinESMExports();

const { main } = await import(pathToFileURL(spec.cli).href);
// As markdownlint-cli2-bin.mjs starts it.
try {
  process.exitCode = await main({
    "argv": args,
    "logMessage": console.log,
    "logError": console.error,
    "allowStdin": true,
    "optionsOverride": { "fix": false, "noProgress": false, outputFormatters }
  });
} catch (error) {
  console.error(error);
  process.exitCode = 2;
}
