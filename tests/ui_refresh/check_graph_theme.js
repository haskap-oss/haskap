// Exercise the actual graph stylesheet builder. Browser/computed-paint QA is separate.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const original = fs.readFileSync(path.join(root, 'harness/ui/page/graph.js'), 'utf8');
const source = original.replace('window.HaskapGraph = {mountGraph,',
  'window.__graphThemeTest = {styles, execStyles, procStyles};\nwindow.HaskapGraph = {mountGraph,');
assert.notEqual(source, original);
const head = {children: [], appendChild(element) {this.children.push(element);}};
const context = vm.createContext({window: {}, document: {head,
  createElement: tag => ({tag, textContent: ''}),
  getElementById: id => head.children.find(element => element.id === id)}});
vm.runInContext(source, context);
const builders = Object.values(context.window.__graphThemeTest);
for (const build of builders) build();
assert.equal(head.children.length, 3);
for (const build of builders) build();
assert.equal(head.children.length, 3, 'mounted graphs share one stylesheet, not a theme snapshot');
const css = head.children.map(element => element.textContent).join('\n');
const host = /\.g-host\{([^}]+)\}/.exec(css)[1];
const local = Object.fromEntries([...host.matchAll(/(--[\w-]+):([^;\n}]+)/g)].map(match => [match[1], match[2]]));
let checks = 1;
for (const token of ['--pend','--skip','--line-soft']) {
  assert(local[token], token + ' must be scoped to the active graph');
  assert(local[token].includes('var('), token + ' must derive from live palette variables');
  assert(!/#|rgba?\(|hsla?\(/.test(local[token]), token + ' must not retain a fixed theme colour');
  checks++;
}
// How steps connect has the theme's own colours (page/appearance_studio.js GRAPH_COLORS), or its accent.
for (const [token, theme] of [['--together','--g-split'],['--inside','--g-team'],['--round','--g-loop']]) {
  assert.equal(local[token], 'var(' + theme + ',var(--accent))');
  assert(css.includes('var(' + token + ')'), token + ' must be used');
  checks++;
}
// A state's colour is the page's own (index.html), never one of the graph's: the same in the graph as in
// the sidebar and the Activity rows. That each reads on every theme: check_appearance.js.
const page = fs.readFileSync(path.join(root, 'harness/ui/index.html'), 'utf8');
for (const token of ['--st-running','--st-retrying','--st-warning','--st-waiting','--st-paused','--st-interrupted','--st-failed',
  '--st-blocked','--st-completed','--st-planned','--st-not-reached','--st-skipped','--st-on']) {
  assert(!local[token], token + ' must be the page\'s own');
  assert(page.includes(token + ':#'), token + ' must be defined by the page');
  assert(css.includes('var(' + token + ')'), token + ' must be used');
  checks++;
}
for (const [state, token] of [['waiting', 'waiting'], ['failed', 'failed'], ['blocked', 'blocked'], ['interrupted', 'interrupted'], ['refused', 'warning'], ['warning', 'warning']]) {
  assert(new RegExp('\\.g-flow (?::is\\([^)]*)?\\.s-' + state + '[^{]*\\{--c:var\\(--st-' + token + '\\)\\}').test(css), state + ' on a workflow\'s card');
  checks++;
}
const palettes = [
  {'--bg':'#F3F4F3','--ink':'#222A29','--dim':'#58615F','--line':'#D6DCD9','--accent':'#394F48'},
  {'--bg':'#10151D','--ink':'#E7EEF5','--dim':'#B2C3D6','--line':'#374B62','--accent':'#AEC5E7'},
  {'--bg':'#17100D','--ink':'#FFF1DC','--dim':'#D5B899','--line':'#624331','--accent':'#FF9F4A'},
  {'--bg':'#211528','--ink':'#F9F2F7','--dim':'#D1B9CA','--line':'#75546D','--accent':'#E7ABC8'},
];
// CSS substitutions remain live: changing each base palette changes the same mounted
// graph's pending/skipped/line expressions, without a render or JS colour cache.
function resolve(token, base, depth = 0) {
  assert(depth < 10, 'graph colour references must not cycle');
  const expression = local[token] || base[token];
  assert(expression, 'missing colour dependency ' + token);
  return expression.replace(/var\((--[\w-]+)\)/g, (_all, dependency) => resolve(dependency, base, depth + 1));
}
for (const token of ['--pend','--skip','--line-soft']) {
  assert.equal(new Set(palettes.map(palette => resolve(token, palette))).size, palettes.length,
    token + ' must follow light, dark, preset and arbitrary custom palettes');
  checks++;
}
assert(css.includes('.g-canvas{position:relative'));
assert(/\.g-canvas\{[^}]*background:var\(--bg\)/.test(css));
// A box has the colour of what its step is part of (--k: one after another, at the same time, leading others, or repeating),
// and so has each line; a plain step's box is the faintest.
assert(/\.g-node \.g-card\{[^}]*fill:color-mix\(in srgb,var\(--k\) 5%,var\(--raised\)\)/.test(css));
assert(/\.g-node:is\(\.t-together,\.t-inside,\.t-again\) \.g-card\{fill:color-mix\(in srgb,var\(--k\) 13%,var\(--raised\)\)/.test(css));
assert(/\.g-node \.g-title\{[^}]*fill:var\(--ink\)/.test(css));
assert(css.includes('background-image:radial-gradient(var(--line-soft)'));
assert(/\.t-again[^{]*\{--k:var\(--round\)/.test(css) && /\.g-again-line\{fill:none;stroke:var\(--rail\)/.test(css), 'the line back has the colour of steps that repeat');
checks++;
assert(!/(?:fill|stroke):#(?:fff|fffFFF)(?:;|\})/i.test(css));
assert(css.includes('.g-node .g-glyph path{stroke:var(--st-on)}'));
assert(css.includes('stroke:var(--on-accent)'));
assert(css.includes('@media (forced-colors:active)'));
assert(css.includes('--st-on:Canvas;--on-accent:HighlightText'));
assert(css.includes('@media (prefers-reduced-motion:reduce)') || css.includes('@media(prefers-reduced-motion:reduce)') || /prefers-reduced-motion/.test(css));
checks++;
for (const state of ['working','retrying','waiting','paused','completed','failed','blocked','interrupted','skipped','not_reached']) {
  assert(context.window.HaskapGraph.glyphs[state]);
  assert(context.window.HaskapGraph.words[state]);
}
assert.notEqual(context.window.HaskapGraph.glyphs.failed, context.window.HaskapGraph.glyphs.completed);
assert.notEqual(context.window.HaskapGraph.glyphs.working, context.window.HaskapGraph.glyphs.retrying);
assert(css.includes('stroke-dasharray'));
assert(original.includes("probe.className = 'light-theme-vars'"), 'existing print-light export is preserved');
checks++;
console.log(JSON.stringify({graph_theme_checks: checks, browser: false}));
