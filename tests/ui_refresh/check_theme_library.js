// Checks for the person's own themes (saved from the theme pop-up, page/theme_wizard.js): saved,
// applied, edited, duplicated, deleted and kept, run with Node. The pop-up itself is exercised in
// Chrome by tests/ui/test_theme_styles_ui.py; here a stand-in records what Settings asks it.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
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
  replaceWith(node) { const p = this.parentElement; if (!p) return; p.insertBefore(node, this); this.remove(); }
  cloneNode(deep) { const node = new Element(this.tagName); node.className = this.className; node.dataset = {...this.dataset}; node.attributes = {...this.attributes}; node.textContent = this.textContent; node.value = this.value; if (deep) node.append(...this.children.map(c => (typeof c === 'object' ? c.cloneNode(true) : c))); return node; }
  setAttribute(k, v) { this.attributes[k] = String(v); } getAttribute(k) { return this.attributes[k] ?? null; } removeAttribute(k) { delete this.attributes[k]; }
  get id() { return this.attributes.id; } set id(v) { this.attributes.id = String(v); }
}
const opened = [], pops = [];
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
    window: {ResizeObserver, HaskapFontCatalog: [], matchMedia: () => ({matches: false}),
      HaskapThemeWizard: {open: o => opened.push(o), openBackground: () => opened.push('background')}}, console,
    setTimeout: fn => 0, clearTimeout: () => {},
    // settings_kit.js's pop-up, stood in: its body and foot are kept to be looked into.
    setPop: title => { const s = {title, body: new Element(), foot: new Element(), closed: false}; s.close = () => { s.closed = true; }; pops.push(s); return s; }});
  vm.runInContext(source, context);
  return {api: context.window.HaskapAppearance, values, head, html, body};
}
function descendants(node, predicate) {
  return node.children.flatMap(child => typeof child === 'object' ? [...(predicate(child) ? [child] : []), ...descendants(child, predicate)] : []);
}
let checks = 0;
const container = new Element();
(async () => {
  const fixture = boot(), api = fixture.api;
  api.mount(container);
  const studio = () => container.children[container.children.length - 1];
  const withId = id => descendants(studio(), x => x.attributes.id === id)[0];
  const isTileButton = x => (x.tagName || '').toLowerCase() === 'button' && x.className.split(' ').includes('as-theme-tile');
  const tiles = () => descendants(studio(), isTileButton);
  const byAria = label => tiles().find(x => x.getAttribute('aria-label') === label);
  // Built-in themes only, in their own order, before anything is saved.
  assert.equal(tiles().length, 10);
  assert.equal(tiles()[0].getAttribute('aria-label'), 'Use Opal theme'); checks++;
  // Create a theme and Change background open the pop-up; on a built-in theme the second
  // button offers a copy of it.
  withId('as-create-theme').onclick(); withId('as-change-background').onclick(); withId('as-customize-theme').onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(opened)), [{}, 'background', {from: 'pearl'}]);
  assert.equal(withId('as-customize-theme').textContent, 'Change a copy of this theme'); checks++;
  // A theme with no name is refused; nothing is saved.
  assert.equal(api.saveTheme({name: '  ', colors: {light: {}, dark: {}}}), '');
  assert.equal(api.getPreferences().savedThemes.length, 0); checks++;
  // Save: the theme is kept, applied, and its tile appears after every built-in one.
  const id = api.saveTheme({name: '  Harbour  ', colors: {light: {accent: '#31A96B'}, dark: {accent: '#8FD9B0'}},
    style: {material: 'flat', corners: 'sharp', borders: 'strong', shadows: 'none'}, text: {fontSize: 17}, material: {radius: 21}, background: {effect: 'off'}});
  const saved = api.getPreferences().savedThemes;
  assert.equal(saved.length, 1); assert.equal(saved[0].name, 'Harbour'); assert.equal(saved[0].id, id);
  assert(/^st-[a-z0-9]{4,}$/.test(id)); assert.equal(api.current(), id); checks++;
  assert.equal(tiles().length, 11);
  assert.equal(tiles()[9].getAttribute('aria-label'), 'Use Neon theme');
  assert.equal(tiles()[10].getAttribute('aria-label'), 'Use Harbour theme');
  assert.equal(tiles()[10].getAttribute('aria-pressed'), 'true');
  assert.equal(withId('as-customize-theme').textContent, 'Edit this theme'); checks++;
  // Move away to a built-in theme, then restore: every saved setting returns, light and dark.
  byAria('Use Opal · Ocean theme').onclick();
  const moved = api.getPreferences();
  assert.equal(moved.theme, 'ocean'); assert.notEqual(moved.colors.light.accent, '#31A96B'); assert.equal(moved.style.corners, 'rounded'); checks++;
  byAria('Use Harbour theme').onclick();
  const back = api.getPreferences();
  assert.equal(back.theme, id);
  assert.equal(back.colors.light.accent, '#31A96B');
  assert.equal(back.colors.dark.accent, '#8FD9B0');
  assert.equal(back.style.corners, 'sharp'); assert.equal(back.style.material, 'flat');
  assert.equal(back.text.fontSize, 17); assert.equal(back.material.radius, 21);
  assert.equal(fixture.html.getAttribute('data-corners'), 'sharp');
  assert(!('brandLogo' in back) && !('brandLogo' in saved[0])); checks++;
  // Edit opens the pop-up on that theme; saving under the same id changes it in place.
  withId('as-edit-' + id).onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(opened.at(-1))), {edit: id});
  api.saveTheme({...api.resolve(id), name: 'Harbour night', style: {...api.resolve(id).style, corners: 'pill'}});
  assert.equal(api.getPreferences().savedThemes.length, 1);
  assert.equal(api.getPreferences().savedThemes[0].name, 'Harbour night');
  assert.equal(tiles()[10].getAttribute('aria-label'), 'Use Harbour night theme');
  assert.equal(fixture.html.getAttribute('data-corners'), 'pill'); checks++;
  // Duplicate: a copy of one's own (or a built-in) theme, not applied.
  await withId('as-duplicate-' + id).onclick();
  assert.equal(api.getPreferences().savedThemes.length, 2);
  assert.equal(api.getPreferences().savedThemes[1].name, 'Harbour night copy');
  assert.equal(api.current(), id);
  const builtinCopy = await api.duplicateTheme('terminal');
  assert.equal(api.resolve(builtinCopy).name, 'Terminal copy'); assert.equal(api.resolve(builtinCopy).style.material, 'outlined'); checks++;
  // Delete asks first in a pop-up (saying it is the theme in use), then removes; the theme in
  // use goes back to Opal.
  withId('as-delete-' + id).onclick();
  assert.equal(api.getPreferences().savedThemes.length, 3);
  const pop = pops[pops.length - 1];
  assert.equal(pop.title, 'Delete the theme “Harbour night”?');
  assert.ok(descendants(pop.body, x => /Opal · Pearl takes its place/.test(x.textContent)).length);
  descendants(pop.foot, x => x.attributes.id === 'as-delete-yes-' + id)[0].onclick();
  assert.ok(pop.closed);
  assert.equal(api.getPreferences().savedThemes.length, 2);
  assert.equal(api.current(), 'pearl'); assert.equal(fixture.html.getAttribute('data-corners'), 'rounded');
  assert.equal(tiles().length, 12); checks++;
  // What was saved persists in the browser's storage, and a reload reads it again.
  const stored = fixture.values.get(api.storageKey);
  const again = boot([api.storageKey, stored]);
  assert.equal(JSON.stringify(again.api.getPreferences().savedThemes.map(x => x.name)), JSON.stringify(['Harbour night copy', 'Terminal copy'])); checks++;
  // A saved theme holds only what a theme may hold: broken entries are dropped and
  // numbers are clamped exactly like the live preferences.
  const poisoned = again.api.defaults();
  poisoned.savedThemes = [{id: 'st-abc', name: '  '}, {id: '../evil', name: 'x'},
    {id: 'st-abcdefghijklmnop', name: 'Good', colors: {light: {accent: '#31A96B'}}, text: {fontSize: 99}, style: {corners: 'blob', material: 'flat'}}];
  again.api.setPreferences(poisoned);
  const kept = again.api.getPreferences().savedThemes;
  assert.equal(kept.map(x => x.name).join(','), 'Good');
  assert.equal(kept[0].text.fontSize, 20, 'a saved theme is clamped like the live values');
  assert.equal(kept[0].colors.light.accent, '#31A96B');
  assert.equal(kept[0].style.corners, 'rounded'); assert.equal(kept[0].style.material, 'flat'); checks++;
  console.log(JSON.stringify({theme_library_checks: checks, browser: false}));
})().catch(error => { console.error(error); process.exitCode = 1; });
