// tests/ui_refresh/page_t.js
// Purpose: The page's T(text, vars) (harness/ui/index.html) as it is with no catalogue: the English, its {placeholders} filled; required by the checks that run parts of the page in node's vm, it gives every new vm context that T, as the page's own script has it.
// Used by: tests/ui_refresh/check_*.js (require('./page_t')).
'use strict';
const vm = require('node:vm');

function T(text, vars) {
  return vars ? String(text).replace(/\{(\w+)\}/g, (m, k) => Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m) : text;
}

// (Once: every context made after this has T unless it brings its own.)
if (!vm.createContext.haskapPageT) {
  const make = vm.createContext;
  const withT = function (sandbox, options) {
    const s = sandbox || {};
    if (!Object.prototype.hasOwnProperty.call(s, 'T')) s.T = T;
    return make.call(vm, s, options);
  };
  withT.haskapPageT = true;
  vm.createContext = withT;
}

module.exports = {T};
