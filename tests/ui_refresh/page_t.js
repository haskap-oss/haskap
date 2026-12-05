// tests/ui_refresh/page_t.js
// Purpose: The page's T(text, vars) (harness/ui/index.html) as it is with no catalogue: the English, its {placeholders} filled; required by the checks that run parts of the page in node's vm, it gives every new vm context that T (and TS, tParts), as the page's own script has them.
// Used by: tests/ui_refresh/check_*.js (require('./page_t')).
'use strict';
const vm = require('node:vm');

function T(text, vars) {
  return vars ? String(text).replace(/\{(\w+)\}/g, (m, k) => Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m) : text;
}

// The page's TS (a server phrase, as it is with no catalogue) and tParts (a sentence split around
// the elements it names), as index.html defines them.
const TS = text => text;
function tParts(text, nodes) {
  const names = Object.keys(nodes || {});
  if (!names.length) return [text];
  const re = new RegExp('\\{(' + names.join('|') + ')\\}');
  return String(text).split(re).map((x, i) => i % 2 ? nodes[x] : x).filter(x => x !== '');
}

// (Once: every context made after this has T, TS and tParts unless it brings its own.)
if (!vm.createContext.haskapPageT) {
  const make = vm.createContext;
  const withT = function (sandbox, options) {
    const s = sandbox || {};
    for (const [name, f] of [['T', T], ['TS', TS], ['tParts', tParts]]) {
      if (!Object.prototype.hasOwnProperty.call(s, name)) s[name] = f;
    }
    return make.call(vm, s, options);
  };
  withT.haskapPageT = true;
  vm.createContext = withT;
}

module.exports = {T, TS, tParts};
