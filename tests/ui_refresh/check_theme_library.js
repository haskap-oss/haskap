// Checks for the Appearance studio's saved theme templates (Save as theme), run with Node.
'use strict';
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'harness/ui/page/appearance_studio.js'), 'utf8');
class Element {
  constructor(tag = 'div') { this.tagName = tag; this.dataset = {}; this.children = []; this.attributes = {}; this.textContent = ''; this.className = ''; this.value = ''; this.style = {cssText: ''}; this.events = {}; this.isConnected = true;
    this.classList = {toggle: (name, on) => { let c = new Set(this.className.split(/\s+/).filter(Boolean)); if (on) c.add(name); else c.delete(name); this.className = [...c].join(' '); }, add: name => this.classList.toggle(name, true), remove: name => this.classList.toggle(name, false), contains: name => this.className.split(/\s+/).includes(name)}; }
  get firstChild() { return this.children[0] || null; } get nextSibling() { if (!this.parentElement) return null; return this.parentElement.children[this.parentElement.children.indexOf(this) + 1] || null; }
  closest(s) { let n = this; while (n) { if (s === '[data-appearance-region]' && n.dataset.appearanceRegion) return n; if (s.startsWith('.') && n.className.split(/\s+/).includes(s.slice(1))) return n; n = n.parentElement; } return null; }
  setPointerCapture() {} releasePointerCapture() {}
  addEventListener(type, fn) { this.events[type] = fn; } querySelector(s) { return this.querySelectorAll(s)[0] || null; }
  querySelectorAll(s) { const all = this.children.flatMap(n => [n, ...n.querySelectorAll('*')]); if (s === '*') return all; if (s.startsWith('.')) return all.filter(n => n.className.split(/\s+/).includes(s.slice(1))); if (s === 'img[data-brand-logo]') return all.filter(n => n.tagName.toLowerCase() === 'img' && n.getAttribute('data-brand-logo') !== null); return all.filter(n => n.tagName.toLowerCase() === s.toLowerCase()); }
  focus() { this.focused = true; }
  append(...nodes) { for (const n of nodes) { if (n.parentElement) n.remove(); n.parentElement = this; this.children.push(n); } }
  prepend(n) { this.insertBefore(n, this.children[0] || null); }
  insertBefore(node, anchor) { if (node === anchor) return; if (node.parentElement) node.remove(); let index = anchor ? this.children.indexOf(anchor) : this.children.length; this.children.splice(index < 0 ? this.children.length : index, 0, node); node.parentElement = this; }
  remove() { if (this.parentElement) { const p = this.parentElement; p.children.splice(p.children.indexOf(this), 1); this.parentElement = null; } }
  replaceChildren(...nodes) { for (const n of [...this.children]) n.remove(); this.append(...nodes); }
  cloneNode(deep) { const node = new Element(this.tagName); node.className = this.className; node.dataset = {...this.dataset}; node.attributes = {...this.attributes}; node.textContent = this.textContent; node.value = this.value; if (deep) node.append(...this.children.map(c => (typeof c === 'object' ? c.cloneNode(true) : c))); return node; }
  setAttribute(k, v) { this.attributes[k] = String(v); } getAttribute(k) { return this.attributes[k] ?? null; } removeAttribute(k) { delete this.attributes[k]; }
  get id() { return this.attributes.id; } set id(v) { this.attributes.id = String(v); }
}
function boot(saved) {
  const values = new Map(saved ? [[saved[0], saved[1]]] : []), head = new Element('head'), html = new Element('html'), welcome = new Element(), run = new Element();
  for (const id of ['intro', 'setup', 'suggestions']) { const e = new Element(); e.dataset.appearanceRegion = id; welcome.append(e); }
  for (const id of ['status', 'tabs']) { const e = new Element(); e.dataset.appearanceRegion = id; run.append(e); }
  html.setAttribute('data-theme', 'light');
  const body = new Element('body'), header = new Element('header'), side = new Element(), composer = new Element();
  header.className = 'hdr'; side.className = 'side'; composer.className = 'composer';
  body.append(header, side, composer, welcome, run);
  const docEvents = {};
  const document = {elementFromPoint: () => null, body, head, documentElement: html,
    addEventListener: (type, fn) => { docEvents[type] = fn; }, createElementNS: (ns, t) => new Element(t),
    createElement: t => new Element(t), createTextNode: t => { const e = new Element('text'); e.textContent = t; return e; },
    querySelector: s => s === '[data-part=welcome]' ? welcome : body.querySelector(s),
    querySelectorAll: s => s.includes('region=status') ? run.children : body.querySelectorAll(s)};
  const storage = {getItem: k => values.get(k) || null, setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k)};
  class ResizeObserver { constructor() {} observe() {} disconnect() {} }
  const context = vm.createContext({document, localStorage: storage,
    window: {ResizeObserver, HaskapFontCatalog: [], matchMedia: () => ({matches: false})}, console,
    setTimeout: fn => 0, clearTimeout: () => {}});
  vm.runInContext(source, context);
  return {api: context.window.HaskapAppearance, values, head, html, body};
}
function descendants(node, predicate) {
  return node.children.flatMap(child => typeof child === 'object' ? [...(predicate(child) ? [child] : []), ...descendants(child, predicate)] : []);
}
let checks = 0;
const container = new Element();
{
  // Save the appearance as it stands under a name, then bring it back after moving away.
  const fixture = boot(), api = fixture.api;
  api.mount(container);
  const studio = () => container.children[container.children.length - 1];
  const withId = id => descendants(studio(), x => x.attributes.id === id)[0];
  const isTileButton = x => (x.tagName || '').toLowerCase() === 'button' && x.className.split(' ').includes('as-theme-tile');
  const tiles = () => descendants(studio(), isTileButton);
  const byAria = label => tiles().find(x => x.getAttribute('aria-label') === label);
  // Built-in themes only, in their own order, before anything is saved.
  assert.equal(tiles().length, 14);
  assert.equal(tiles()[0].getAttribute('aria-label'), 'Apply Pearl theme'); checks++;
  // A name is required: an empty one is refused, nothing is saved.
  const p = api.defaults(); p.colors.light.accent = '#31A96B'; p.text.fontSize = 17; p.material.radius = 21; p.brandLogo = 'halloween';
  api.setPreferences(p);
  withId('as-theme-name').value = '  ';
  withId('as-save-theme').onclick();
  assert.equal(api.getPreferences().savedThemes.length, 0);
  assert(withId('as-theme-name-error').textContent.length > 0); checks++;
  // Save: the theme is kept and its tile appears after every built-in one.
  withId('as-theme-name').value = '  Harbour  ';
  withId('as-save-theme').onclick();
  const saved = api.getPreferences().savedThemes;
  assert.equal(saved.length, 1); assert.equal(saved[0].name, 'Harbour');
  assert(/^st-[a-z0-9]{4,}$/.test(saved[0].id)); checks++;
  assert.equal(tiles().length, 15);
  assert.equal(tiles()[13].getAttribute('aria-label'), 'Apply Halloween theme');
  assert.equal(tiles()[14].getAttribute('aria-label'), 'Apply Harbour theme'); checks++;
  // Move away to a built-in theme, then restore: every saved setting returns.
  byAria('Apply Smoke theme').onclick();
  const moved = api.getPreferences();
  assert.equal(moved.theme, 'smoke'); assert.notEqual(moved.colors.light.accent, '#31A96B'); checks++;
  byAria('Apply Harbour theme').onclick();
  const back = api.getPreferences();
  assert.equal(back.theme, saved[0].id);
  assert.equal(back.colors.light.accent, '#31A96B');
  assert.equal(back.colors.dark.accent, '#31A96B');
  assert.equal(back.text.fontSize, 17); assert.equal(back.material.radius, 21);
  assert.equal(back.brandLogo, 'halloween'); checks++;
  // Rename, then delete: the library follows, and built-ins are untouched throughout.
  withId('as-rename-' + saved[0].id).onclick();
  const input = descendants(studio(), x => (x.tagName || '').toLowerCase() === 'input' && (x.getAttribute('aria-label') || '').startsWith('New name for '))[0];
  input.value = 'Harbour night';
  descendants(input.parentElement, x => (x.tagName || '').toLowerCase() === 'button').find(b => b.textContent === 'Save').onclick();
  assert.equal(api.getPreferences().savedThemes[0].name, 'Harbour night');
  assert.equal(tiles()[14].getAttribute('aria-label'), 'Apply Harbour night theme'); checks++;
  withId('as-delete-' + saved[0].id).onclick();
  assert.equal(api.getPreferences().savedThemes.length, 0);
  assert.equal(tiles().length, 14); checks++;
  // What was saved persists in the browser's storage, and a reload reads it again.
  withId('as-theme-name').value = 'Kept';
  withId('as-save-theme').onclick();
  const stored = fixture.values.get(api.storageKey);
  const again = boot([api.storageKey, stored]);
  assert.equal(again.api.getPreferences().savedThemes[0].name, 'Kept'); checks++;
  // A saved theme holds only what a theme may hold: broken entries are dropped and
  // numbers are clamped exactly like the live preferences.
  const poisoned = again.api.defaults();
  poisoned.savedThemes = [{id: 'st-abc', name: '  '}, {id: '../evil', name: 'x'},
    {id: 'st-abcdefghijklmnop', name: 'Good', colors: {light: {accent: '#31A96B'}}, text: {fontSize: 99}}];
  again.api.setPreferences(poisoned);
  const kept = again.api.getPreferences().savedThemes;
  assert.equal(kept.map(x => x.name).join(','), 'Good');
  assert.equal(kept[0].text.fontSize, 20, 'a saved theme is clamped like the live values');
  assert.equal(kept[0].colors.light.accent, '#31A96B'); checks++;
}
console.log(JSON.stringify({theme_library_checks: checks, browser: false}));