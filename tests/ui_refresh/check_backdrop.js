'use strict';
// tests/ui_refresh/check_backdrop.js: the page's background module (harness/ui/page/ambient_background.js)
// in Node, with a WebGL test double: preferences (an old Bokeh, layered or removed choice loads as
// None), the settings a shader names in tagged lines, the shader the graphics card is given, compile
// errors in plain words, the renderer policy (hidden, offscreen, reduced motion, paused), the
// readability veil, the six ready-made shaders, and that nothing listens to the pointer.
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const root = process.argv[2] || path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'harness/ui/page/ambient_background.js'), 'utf8');
class Target { constructor(){ this.events = {}; } addEventListener(k, fn){ (this.events[k] ??= new Set()).add(fn); } removeEventListener(k, fn){ this.events[k]?.delete(fn); } fire(k, e = {}){ for (const fn of this.events[k] || []) fn(e); } }
let mockGL = null;
class Element extends Target {
  constructor(tag){ super(); this.tag = tag; this.children = []; this.dataset = {}; this.attributes = {}; this.style = {setProperty(k, v){ this[k] = v; }}; this.hidden = false; this.width = 300; this.height = 150; }
  append(...nodes){ this.children.push(...nodes); for (const node of nodes) node.parent = this; }
  prepend(node){ this.children.unshift(node); node.parent = this; }
  replaceChildren(...nodes){ this.children = []; this.append(...nodes); }
  remove(){ if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); }
  setAttribute(k, v){ this.attributes[k] = v; } getContext(){ return mockGL; }
}
const document = new Target(); document.head = new Element('head'); document.body = new Element('body'); document.hidden = false;
document.createElement = t => new Element(t); document.getElementById = id => document.head.children.find(e => e.id === id);
const window = new Target(), media = new Map(), storage = new Map(), frames = new Map(), timers = new Map(); let next = 0, observed;
window.innerWidth = 1600; window.innerHeight = 1000; window.devicePixelRatio = 2;
window.matchMedia = q => { if (!media.has(q)) { const m = new Target(); m.matches = false; media.set(q, m); } return media.get(q); };
window.requestAnimationFrame = fn => { frames.set(++next, fn); return next; }; window.cancelAnimationFrame = id => frames.delete(id);
window.IntersectionObserver = class { constructor(fn){ this.fn = fn; observed = this; } observe(target){ this.target = target; } disconnect(){ this.disconnected = true; } };
const later = fn => { timers.set(++next, fn); return next; }, drop = id => timers.delete(id);
const context = vm.createContext({window, document, console, performance, crypto: globalThis.crypto, Promise, setTimeout: later, clearTimeout: drop, setInterval: later, clearInterval: drop,
  localStorage: {getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)}});
vm.runInContext(source, context);
const api = window.HaskapBackdrop; let checks = 0;
const same = (x, y) => assert.deepEqual(JSON.parse(JSON.stringify(x)), y);
const tick = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise(r => setImmediate(r)); };

// At startup: one layer, hidden (None), nothing scheduled, the stable workspace observed.
assert.equal(document.body.children.length, 1); assert.equal(document.body.children[0].hidden, true); assert.equal(frames.size, 0);
assert.equal(observed.target, document.body); assert.equal(api.get().effect, 'off'); assert.equal(api.validate({version: 9, effect: 'silk'}).effect, 'off'); checks++;
// The six ready-made backgrounds, then one's own kinds.
same(api.effects(), ['off', 'aurora', 'silk', 'tide', 'fog', 'clouds', 'northern', 'shader', 'code', 'video', 'image']);
same(api.ready().map(r => [r.id, r.name]), [['aurora', 'Aurora'], ['silk', 'Silk'], ['tide', 'Tide'], ['fog', 'Fog'], ['clouds', 'Clouds'], ['northern', 'Northern lights']]); checks++;
// Old choices load as None, never an error: Bokeh, an animation made of layers, and the earlier removed ones.
for (const effect of ['bokeh', 'custom', 'grid', 'fireflies', 'mesh', 'constellation', 'rain', 'contours', 'url(evil)']) {
  const old = api.validate({version: 1, effect, intensity: .4, speed: 30, custom: {name: 'Embers', layers: [{kind: 'blobs', colors: ['#FF0000']}]}});
  assert.equal(old.effect, 'off'); assert.equal('custom' in old, false); assert.equal('intensity' in old, false);
}
checks++;
// Every field is checked: values names and numbers or hex colours only, keys of the right shape.
const safe = api.validate({version: 1, effect: 'aurora', values: {u_speed: 2, 'bad name': 1, u_glow: 'red', u_leaf: '#aabbcc', u_x: Infinity, u_y: '#fff;}'}, image: '../x', item: 'y-<script>',
  paused: 'yes', dim: 500, blur: -3, veil: 200, scale: 9, fps: 47, auto: 'no', name: 'A\u0000 name  here'});
same(safe.values, {u_speed: 2, u_leaf: '#AABBCC'}); assert.equal(safe.image, ''); assert.equal(safe.item, ''); assert.equal(safe.paused, false);
same([safe.dim, safe.blur, safe.veil, safe.scale, safe.fps, safe.auto, safe.name], [80, 0, 95, 1, 60, true, 'A name here']); checks++;
// The earlier animations' three colours become the ready-made shader's own; a file or item is needed by its kind.
same(api.validate({version: 1, effect: 'tide', colors: ['#112233', 'bad', '#445566']}).values, {u_color1: '#112233', u_color3: '#445566'});
for (const effect of ['image', 'video', 'shader', 'code']) assert.equal(api.validate({version: 1, effect}).effect, 'off');
assert.equal(api.validate({version: 1, effect: 'video', image: 'img-y-abcdef123456'}).effect, 'video');
assert.equal(api.validate({version: 1, effect: 'shader', item: 'y-abcdef123456'}).effect, 'shader'); checks++;
// Settings from tagged lines: colours (a hex, a theme colour, or the accent), ranges (ordered,
// clamped default, the middle when none), never a provided uniform, at most 24.
const tagged = '// @color u_leaf "Leaf colour" #d07a3c\n//@color u_glow "Glow" warm\n// @color u_x "X" nonsense\n// @range u_speed  "Speed" 0.1 2.0\n// @range u_count "How many" 40 4 99\n// @range u_bad "Bad" a b\n// @range u_time "Time" 0 1\n// @color u_leaf "Again" #000000\nvoid main(){}';
same(api.params(tagged), [{kind: 'color', name: 'u_leaf', label: 'Leaf colour', def: '#D07A3C'}, {kind: 'color', name: 'u_glow', label: 'Glow', def: 'warm'}, {kind: 'color', name: 'u_x', label: 'X', def: 'accent'},
  {kind: 'range', name: 'u_speed', label: 'Speed', min: 0.1, max: 2, def: 1.05}, {kind: 'range', name: 'u_count', label: 'How many', min: 4, max: 40, def: 40}, {kind: 'range', name: 'u_bad', label: 'Bad', min: 0, max: 1, def: 0.5}]);
assert.equal(api.params(Array.from({length: 30}, (_, i) => '// @range u_' + i + ' "S' + i + '" 0 1').join('\n')).length, 24); checks++;
// The shader the graphics card is given: the head, the noise, a declaration for an undeclared
// setting, then the source from line 1; a provided uniform declared again is an empty line; a
// character outside the language is a space; a Shadertoy-style mainImage gets a main.
const prepared = api.prepare('// @range u_speed "Speed" 0 1\nuniform vec2 u_res;\nuniform float u_time;\nvoid main(){ gl_FragColor = vec4(u_speed); } // é', 'float snoise(vec3 p){return 0.;}');
assert(prepared.includes('float snoise(vec3 p)')); assert(prepared.includes('uniform float u_speed;')); assert(/\n#line 1\n\/\/ @range u_speed "Speed" 0 1\n\n\nvoid main/.test(prepared));
assert(!/[^\x09\x0A\x0D\x20-\x7E]/.test(prepared)); assert.equal((prepared.match(/uniform vec2 u_res;/g) || []).length, 1);
assert(api.prepare('void mainImage(out vec4 c, in vec2 f){ c = vec4(iTime); }', '').includes('mainImage(c, gl_FragCoord.xy)')); checks++;
// Compile errors in plain words, by the source's own line.
assert.equal(api.plainError("ERROR: 0:12: 'leaf' : undeclared identifier\nERROR: 1 compilation errors.  No code generated."), 'Line 12: “leaf” is used but never declared.');
assert.equal(api.plainError("ERROR: 0:3: '}' : syntax error"), 'Line 3: Something is wrong just before “}” (a missing semicolon or bracket?).');
assert.equal(api.plainError("ERROR: 0:?: '}' : syntax error"), 'Something is wrong just before “}” (a missing semicolon or bracket?).');
assert.equal(api.plainError(''), 'The graphics card did not take this shader.'); checks++;
// The renderer policy: a ready-made one runs; hidden, offscreen, forced colours, reduced
// transparency, reduced motion and Pause stop it; one's own needs its source or file.
const active = {version: 1, effect: 'fog'};
same(api.rendererState(active), {enabled: true, visible: true, renderer: 'shader', animate: true});
for (const env of [{hidden: true}, {inView: false}, {forcedColors: true}, {reducedTransparency: true}, {reducedMotion: true}]) { assert.equal(api.rendererState(active, env).animate, false); checks++; }
assert.equal(api.rendererState(active, {reducedMotion: true}).visible, true); assert.equal(api.rendererState({...active, paused: true}).animate, false);
assert.equal(api.rendererState(active, {webgl: false}).renderer, 'off');
const mine = {version: 1, effect: 'shader', item: 'y-abcdef123456'};
assert.equal(api.rendererState(mine).enabled, false); assert.equal(api.rendererState(mine, {source: true}).renderer, 'shader');
const pic = {version: 1, effect: 'image', image: 'img-current'};
assert.equal(api.rendererState(pic).enabled, false); same(api.rendererState(pic, {media: true}), {enabled: true, visible: true, renderer: 'image', animate: false});
assert.equal(api.rendererState(pic, {media: true, reducedTransparency: true}).visible, true);
const vid = {version: 1, effect: 'video', image: 'img-y-abcdef123456'};
assert.equal(api.rendererState(vid, {media: true}).animate, true); assert.equal(api.rendererState(vid, {media: true, reducedMotion: true}).animate, false);
assert.equal(api.rendererState({version: 1, effect: 'code', item: 'y-abcdef123456'}, {source: true}).renderer, 'code'); checks++;
// Readability: the veil makes the ink read at 4.5 to 1 over what is drawn.
assert.equal(api.veilFor([[0.96, 0.96, 0.95, 1]], '#F7F7F5', '#1B1D21'), 0);
const dark = Array.from({length: 96}, () => [0.05, 0.06, 0.1, 1]), v = api.veilFor(dark, '#F7F7F5', '#1B1D21');
assert(v > 0.5 && v <= 0.95, v); assert.equal(api.veilFor([[0, 0, 0, 0]], '#F7F7F5', '#1B1D21'), 0); assert.equal(api.veilFor([], '#FFFFFF', '#000000'), 0); checks++;
// The six ready-made shaders: each names Speed and its colours, none has a mouse, a texture or a directive.
for (const r of api.ready()) {
  const ps = api.params(r.source), names = ps.map(p => p.name);
  assert(names.includes('u_speed'), r.id); assert(ps.filter(p => p.kind === 'color').length >= 3, r.id); assert(/void main\(\)/.test(r.source), r.id);
  assert(!/mouse|sampler|texture2D|#version|#extension/i.test(r.source), r.id); assert.equal(api.readySource(r.id), r.source);
}
checks++;
// Idle: nothing in the module listens to the pointer, a touch, a key or tilt, and no shader is
// given a mouse uniform.
assert(!/addEventListener\(\s*['"](?:pointer|mouse|touch|click|key|deviceorientation|devicemotion|wheel)/.test(source));
assert(!/u_mouse|iMouse/.test(source)); assert(!/\beval\s*\(|new Function\s*\(/.test(source)); checks++;

// The renderer with a WebGL test double.
let draws = 0, deletes = 0, compiled = [], failNext = '';
mockGL = {VERTEX_SHADER: 1, FRAGMENT_SHADER: 2, COMPILE_STATUS: 3, LINK_STATUS: 4, ARRAY_BUFFER: 5, STATIC_DRAW: 6, FLOAT: 7, TRIANGLES: 8, COLOR_BUFFER_BIT: 9, RGBA: 10, UNSIGNED_BYTE: 11,
  createProgram: () => ({}), createShader: kind => ({kind}), shaderSource(s, text){ s.text = text; }, compileShader(s){ if (s.kind === 2) compiled.push(s.text); },
  getShaderParameter: s => !(failNext && s.kind === 2), getShaderInfoLog: () => { const m = failNext; failNext = ''; return m; }, attachShader(){}, linkProgram(){}, getProgramParameter: () => true, getProgramInfoLog: () => '',
  useProgram(){}, createBuffer: () => ({}), bindBuffer(){}, bufferData(){}, getAttribLocation: () => 0, enableVertexAttribArray(){}, vertexAttribPointer(){}, getUniformLocation: (p, n) => ({n}),
  viewport(){}, uniform2f(){}, uniform1f(){}, uniform3fv(){}, clearColor(){}, clear(){}, drawArrays(){ draws++; }, readPixels(x, y, w, h, f, t, px){ px[0] = 20; px[1] = 20; px[2] = 40; px[3] = 255; },
  deleteBuffer(){ deletes++; }, deleteShader(){}, deleteProgram(){ deletes++; }, getExtension: () => null};
(async () => {
  const gpu = api.mount(), layer = document.body.children[0], canvas = layer.children[0];
  assert.equal(layer.attributes['aria-hidden'], 'true'); assert('inert' in layer.attributes);
  api.apply({effect: 'northern'}); await tick();
  assert.equal(layer.dataset.renderer, 'shader'); assert.equal(layer.hidden, false); assert.equal(layer.dataset.animate, 'true'); assert(frames.size >= 1); assert(draws >= 1);
  assert(compiled.at(-1).includes('uniform vec3 u_green;') && compiled.at(-1).includes('#line 1\n// Northern lights')); checks++;
  // A hidden tab stops it; it starts again when the tab is back.
  document.hidden = true; document.fire('visibilitychange'); assert.equal(frames.size, 0); assert.equal(layer.hidden, true);
  document.hidden = false; document.fire('visibilitychange'); assert(frames.size >= 1); checks++;
  // Pause holds it still (drawn, nothing scheduled); reduced motion gives one still frame.
  frames.clear(); api.apply({paused: true}); assert.equal(frames.size, 0); assert.equal(layer.dataset.animate, 'false'); assert.equal(layer.hidden, false);
  api.apply({paused: false}); assert(frames.size >= 1);
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)'); frames.clear(); const held = draws; reduced.matches = true; reduced.fire('change');
  assert.equal(frames.size, 0); assert.equal(layer.dataset.animate, 'false'); assert(draws > held); reduced.matches = false; reduced.fire('change'); checks++;
  // Its settings reach the shader; the frame time is measured and a slow one reported.
  api.apply({values: {u_speed: 2}}); for (const [id, fn] of [...timers]) { timers.delete(id); fn(); }
  const st = api.state(); assert.equal(typeof st.frameMs, 'number'); assert.equal(typeof st.heavy, 'boolean'); assert(st.veil >= 0); checks++;
  // A lost context stops it, and it comes back when restored.
  let prevented = false; canvas.fire('webglcontextlost', {preventDefault(){ prevented = true; }}); assert(prevented); assert.equal(frames.size, 0); assert.equal(layer.dataset.fallback, 'webgl-context-lost');
  canvas.fire('webglcontextrestored'); await tick(); assert.equal(layer.dataset.fallback, ''); checks++;
  // A view of its own reports a compile error in plain words.
  const c2 = new Element('canvas'), view = api.shaderView(c2, {}); failNext = "ERROR: 0:4: 'leaf' : undeclared identifier";
  const bad = await view.setSource('void main(){\n\n\n gl_FragColor = vec4(leaf);\n}'); same(bad, {ok: false, error: 'Line 4: “leaf” is used but never declared.'});
  const good = await view.setSource('void main(){ gl_FragColor = vec4(1.0); }'); assert.equal(good.ok, true); view.dispose(); checks++;
  // Off releases it; destroy leaves nothing behind.
  api.apply({effect: 'off'}); assert.equal(frames.size, 0); assert(deletes >= 1); gpu.destroy();
  assert.equal(document.body.children.length, 0); assert.equal(document.events.visibilitychange.size, 0); assert.equal(window.events.resize.size, 0); assert.equal(observed.disconnected, true); checks++;
  // A stored choice renders on a new load without Settings; a later mount replaces it.
  api.apply({effect: 'aurora', paused: false}); vm.runInContext(source, context); await tick();
  assert.equal(document.body.children.length, 1); assert.equal(document.body.children[0].dataset.renderer, 'shader'); window.HaskapBackdrop.mount().destroy(); checks++;
  // With no IndexedDB the stores answer "nothing kept" and never throw.
  const B = window.HaskapBackdrop;
  assert.equal(await B.images.get('img-current'), null); assert.equal(await B.images.put('img-current', {}), false); assert.equal(await B.images.put('../evil', null), false);
  same(await B.yours.list(), []); assert.equal(await B.yours.get('y-abcdef123456'), null); assert.equal(await B.yours.remove('y-abcdef123456'), 0);
  let reason = ''; try { await B.prepareImage({type: 'text/plain', size: 4}); } catch (e) { reason = e.reason; } assert.equal(reason, 'type'); checks++;
  // Files the person chooses: what each is.
  same(['a.glsl', 'b.frag', 'c.html', 'd.js', 'e.mp4', 'f.gif', 'g.png', 'h.txt'].map((name, i) => B.fileKind({name, type: ['', '', 'text/html', 'text/javascript', 'video/mp4', 'image/gif', 'image/png', 'text/plain'][i]}, i === 5 ? 'video' : '')),
    ['shader', 'shader', 'code', 'code', 'video', 'video', 'image', '']); checks++;
  B.reset(); assert.equal(B.get().effect, 'off'); assert.equal(storage.has('haskap_backdrop_v1'), false);
  assert(/prefers-reduced-transparency:reduce\)\{\.haskap-backdrop:not\(\[data-renderer=image\]\)/.test(source)); checks++;
  console.log(JSON.stringify({backdrop_checks: checks, webgl_pixels_verified: false}));
})().catch(e => { console.error(e); process.exitCode = 1; });
