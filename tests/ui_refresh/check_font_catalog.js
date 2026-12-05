require('./page_t');  // (the page's T in every vm context: page_t.js)
// Ensures every advertised optional face exists locally and its license and
// provenance remain paired with the bytes actually shipped. No browser needed.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const assert = require('node:assert/strict'), crypto = require('node:crypto');
const root = path.resolve(__dirname, '../..'), fonts = path.join(root, 'harness/ui/assets/fonts');
const source = fs.readFileSync(path.join(root, 'harness/ui/page/00_font_catalog.js'), 'utf8');
let injected;
const document = {getElementById: () => injected || null, createElement: () => ({}), head: {append(style) {assert(!injected); injected = style;}}};
const context = vm.createContext({window: {}, document});
vm.runInContext(source, context); vm.runInContext(source, context);
const catalog = context.window.HaskapFontCatalog;
assert.equal(catalog.length, 14);
assert.equal(new Set(catalog.map(font => font.id)).size, catalog.length);
for (const id of ['geist','serif','system','mono','inter','dmsans','outfit','spacegrotesk','jakarta','newsreader','sourceserif','ibmplexmono','jetbrainsmono','manrope']) assert(catalog.some(font => font.id === id), id);
assert.equal(catalog.find(font => font.id === 'serif').style, 'italic');
assert(catalog.filter(font => font.id !== 'serif').every(font => font.style === 'normal'));
assert(Object.isFrozen(catalog));
for (const match of injected.textContent.matchAll(/url\("\/assets\/fonts\/([^"/]+)"\)/g)) {
  const bytes = fs.readFileSync(path.join(fonts, match[1]));
  assert.equal(bytes.subarray(0,4).toString(), 'wOF2');
}
const manifest = JSON.parse(fs.readFileSync(path.join(fonts, 'font-catalog.json')));
assert.equal(manifest.fonts.length, 12);
for (const face of manifest.fonts) {
  assert(face.source.startsWith('https://raw.githubusercontent.com/google/fonts/'));
  const bytes = fs.readFileSync(path.join(fonts, face.file));
  assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'), face.woff2Sha256);
  assert(fs.readFileSync(path.join(fonts, face.license), 'utf8').includes('SIL OPEN FONT LICENSE'));
  assert(face.weight[0] <= face.weight[1]);
  const declaration = injected.textContent.split('\n').find(line => line.includes(face.file));
  const expected = face.weight[0] === face.weight[1] ? String(face.weight[0]) : face.weight.join(' ');
  assert(declaration.includes('font-weight:' + expected + ';'));
}
console.log(JSON.stringify({fontChoices: catalog.length, newFamilies: 9, validatedFaces: manifest.fonts.length, localOnly: true, singleInjection: true}));
