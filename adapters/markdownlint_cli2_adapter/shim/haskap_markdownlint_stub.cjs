// adapters/markdownlint_cli2_adapter/shim/haskap_markdownlint_stub.cjs
// Purpose: The stand-in haskap_markdownlint_needs.mjs gives a project's code for a package it
//   requires that is not installed yet: a callable, endlessly nested value, so the file runs
//   on and names the other packages it needs.
// Used by: shim/haskap_markdownlint_needs.mjs (its module hook).

const p = new Proxy(function stub() {}, {
  "get": (t, k) => {
    if (k === Symbol.toPrimitive) {
      return () => "";
    }
    return (k === "then" || k === "__esModule") ? undefined : p;
  },
  "apply": () => p,
  "construct": () => ({})
});
module.exports = p;
