// adapters/markdownlint_cli2_adapter/shim/haskap_markdownlint_then.mjs
// Purpose: On Windows, where no POSIX shell starts in Haskap's sandbox, runs one program and,
//   when it succeeds, another: what with_packages' `first || exit $?; exec "$@"` script does
//   elsewhere (the packages a project needs installed first, then markdownlint-cli2).
// Used by: adapters/markdownlint_cli2_adapter/runner.py (with_packages, on Windows).
// Inputs: argv: the first program and its arguments, "--", then the second and its arguments.
// Outputs: The first's exit status when it fails, else the second's; both write to this
//   program's own standard output and error.

import { spawnSync } from "node:child_process";

const args = process.argv.slice(2);
const cut = args.indexOf("--");
const steps = [args.slice(0, cut), args.slice(cut + 1)];
let status = 0;
for (const [program, ...rest] of steps) {
  const done = spawnSync(program, rest, { "stdio": "inherit" });
  status = done.status ?? 1;
  if (status !== 0) {
    break;
  }
}
process.exit(status);
