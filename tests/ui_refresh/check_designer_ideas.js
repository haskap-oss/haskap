// harness/ui/page checks for the Designer conversation's introduction, run with Node.
'use strict';
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'harness/ui/page/myworkflows.js'), 'utf8');
const start = source.indexOf('function designerNewInLine(');
assert(start >= 0, 'designerNewInLine is defined');
const fn = source.slice(start, source.indexOf('\n}', start) + 2);
assert(!source.includes('DESIGNER_IDEAS'));
assert(!source.includes('data-part=designer-idea'));
class Element {
  constructor(tag = 'div', cls = '', text = '') { this.tagName = (tag || 'div').toUpperCase(); this.className = cls || '';
    this.textContent = text || ''; this.children = []; this.dataset = {}; this.attributes = {}; }
  append(...nodes) { for (const n of nodes) { this.children.push(n); if (typeof n === 'object') n.parentElement = this; } }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  focus() { this.focused = true; }
}
function descendants(node, predicate) {
  return node.children.flatMap(child => typeof child === 'object'
    ? [...(predicate(child) ? [child] : []), ...descendants(child, predicate)] : []);
}
const context = vm.createContext({el: (tag, cls, text) => new Element(tag, cls, text),
  $: () => new Element('textarea'), announce: () => {}, dzNewIn: null});
vm.runInContext(fn, context);
assert.equal(context.designerNewInLine(), null, 'no Designer line without a Designer conversation');
context.dzNewIn = {id: '', name: ''};
const line = context.designerNewInLine();
assert.equal(line.dataset.part, 'new-designer');
assert(descendants(line, x => x.tagName === 'P').some(x => x.textContent.includes('Say what the workflow should do.')));
assert.equal(descendants(line, x => x.dataset.part === 'designer-idea').length, 0);
console.log(JSON.stringify({designer_intro_checks: 4, browser: false}));
