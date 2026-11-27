// adapters/markdownlint_cli2_adapter/shim/haskap_markdownlint_paths.mjs
// Purpose: Lets a project's ES module code (a .mjs options or configuration file, a rule or
//   plugin it imports) import the packages Haskap installed for it into the run's scratch
//   (NODE_PATH), as it imports them from its own node_modules without Haskap: Node's ES
//   module resolution does not read NODE_PATH (CommonJS's require does), so a package it
//   cannot find from the importing file is looked up again from that folder, and only then.
// Used by: adapters/markdownlint_cli2_adapter/runner.py (with_packages: node --import, when it
//   installs packages).

import { registerHooks } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const folders = (process.env.NODE_PATH ?? "").split(path.delimiter).filter(Boolean);

registerHooks({
  resolve(specifier, context, nextResolve) {
    try {
      return nextResolve(specifier, context);
    } catch (error) {
      if (error?.code !== "ERR_MODULE_NOT_FOUND" || /^[./]|^[a-z][a-z0-9+.-]*:/iu.test(specifier)) {
        throw error;
      }
      for (const dir of folders) {
        try {
          // As if imported by a file beside the installed packages' node_modules.
          return nextResolve(specifier, { ...context,
            "parentURL": pathToFileURL(path.join(path.dirname(dir), "haskap.mjs")).href });
        } catch {
          // Not there either.
        }
      }
      throw error;
    }
  }
});
