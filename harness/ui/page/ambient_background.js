// harness/ui/page/ambient_background.js
// Purpose: The page's background: none (the default); one of six ready-made animations (Aurora,
//   Silk, Tide, Fog, Clouds, Northern lights); or one of the person's own, kept in "Yours": a
//   shader the person or Haskap wrote, a picture, a video or GIF, or code (an .html or .js file).
//   One engine draws every animation: a WebGL fragment shader, given u_res (the drawing size),
//   u_time (seconds) and the theme's colours (u_bg, u_ink, u_accent, u_panel), with the shared
//   noise functions (snoise(vec3), stegu/webgl-noise, pinned and served by
//   harness.ui.background_frame) put before it. A shader names its own settings in tagged
//   comment lines ("// @color u_leaf "Leaf colour" #D07A3C", "// @range u_speed "Speed" 0.1 2.0 1.0"),
//   which Settings shows as colour pickers and sliders (params below).
// Used by: Appearance (page/appearance_studio.js, page/theme_wizard.js) and production page
//   assembly.
//
//   Safety: code written by a person or a model never runs in this page. A shader runs only
//   through WebGL (it reaches nothing but its own pixels); code runs only in the sealed frame
//   (/background-frame/, an iframe sandboxed with allow-scripts alone, no same origin, a policy
//   with no network, pointer-events none). Nothing here evaluates text as JavaScript.
//
//   A background is idle: it never reacts to the mouse, a click, a touch or tilt (no listener and
//   no mouse uniform). It stops while the tab is hidden, shows one still frame when the system
//   asks for reduced motion, and stays still while paused. It draws at a lower internal
//   resolution and a capped frame rate by default (both adjustable); after it starts, its frame
//   time is measured and a slow one is reported (state().heavy) for a warning, never refused.
//   Readability: nothing is ever laid over the background in the page's colour. With "Match text
//   to the background" on (the default), Haskap reads the background's brightness behind each
//   main area of the page (the sidebar, the top bar, the conversation, the composer, and a
//   see-through pop-up) from a small grid of samples, and an area over a dark part takes on the
//   theme's dark look all around (light text, dark panels, borders, buttons and fields: data-tone
//   on the area, page/appearance_studio.js and index.html), an area over a light part the light
//   look, whichever reads better (aiming at 4.5 to 1). The look most of the page has is given to
//   the body too, so pop-ups, menus and the phone's sidebar opening match the page around them. An area keeps its look until the other
//   reads clearly better, so a drifting animation does not make it flicker; the areas are looked
//   at again every two seconds and on resize, the background sampled again every four. Pictures
//   and videos are sampled as shown. Code runs where Haskap cannot read it: Haskap's helper in the
//   sealed frame reports only brightness numbers (background_frame/index.html), and when it cannot
//   tell, the areas take the dark look. With the switch off the theme's colours stay exactly as
//   chosen and state().plain says how well its text reads, for a warning. "Calmer behind the
//   conversation" softly blurs and dims the background behind the message column only, its
//   edges feathered and the rest of the page left vivid.
//
//   Yours, pictures and videos are kept in this browser's IndexedDB; when that storage is
//   unavailable nothing is kept and the page simply goes on without them.
// No network beyond this server's own noise file; no framework or execution access.
(() => {
  'use strict';
  // The page's T (index.html) when it is there; a check may load this file on its own.
  const T = typeof window.T === 'function' ? window.T : text => text;
  const KEY = 'haskap_backdrop_v1', listeners = new Set();
  const HEX = /^#[0-9a-f]{6}$/i, NAME_RE = /^[A-Za-z_][A-Za-z0-9_]{0,39}$/;
  const IMG_KEY = /^img-[a-z0-9-]{1,64}$/, ITEM_KEY = /^y-[a-z0-9]{6,32}$/;
  const NOISE_URL = '/background-frame/webgl-noise-22434e0/noise3D.glsl';
  const FRAME_URL = '/background-frame/index.html';
  // The theme colours a colour setting may follow (warm and cool: the accent turned round the
  // colour wheel a little), and the uniforms every shader is given.
  const THEME_KEYS = ['accent', 'warm', 'cool', 'bg', 'ink', 'panel'];
  const PROVIDED = ['u_res', 'u_time', 'u_bg', 'u_ink', 'u_accent', 'u_panel'];

  // ---------------------------------------------------------------- the six ready-made shaders
  // Haskap's own, written for these backgrounds. Aurora, Silk and Tide keep the look the page's
  // earlier animations had (soft colour over the page); Fog, Clouds and Northern lights fill it.
  const READY = {
    aurora: {name: 'Aurora', about: T('Soft colored light drifting slowly.'), source: `// Aurora: soft coloured light drifting slowly over the page. By Haskap.
// @color u_color1 "First colour" accent
// @color u_color2 "Second colour" cool
// @color u_color3 "Third colour" warm
// @range u_speed "Speed" 0.2 3.0 1.0
// @range u_strength "Strength" 0.0 1.0 0.45
float glow(vec2 p, vec2 c, float r){ vec2 d = p - c; return exp(-dot(d, d) / r); }
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = (uv - 0.5) * vec2(u_res.x / u_res.y, 1.0);
  float t = u_time * u_speed * 0.07;
  p += 0.06 * vec2(snoise(vec3(p * 1.2, t)), snoise(vec3(p * 1.2 + 7.3, t)));
  float a1 = glow(p, vec2(-0.38 + 0.2 * sin(t * 1.1), 0.12 + 0.12 * cos(t * 0.9)), 0.16);
  float a2 = glow(p, vec2(0.40 + 0.16 * cos(t * 0.8), -0.16 + 0.14 * sin(t * 1.3)), 0.14);
  float a3 = glow(p, vec2(0.08 + 0.22 * sin(t * 0.6 + 1.0), 0.34 + 0.1 * cos(t * 1.2)), 0.12);
  float a = a1 + a2 + a3;
  vec3 col = (u_color1 * a1 + u_color2 * a2 + u_color3 * a3) / max(a, 0.001);
  gl_FragColor = vec4(col, clamp(a, 0.0, 1.0) * u_strength);
}`},
    silk: {name: 'Silk', about: T('Flowing ribbons of color.'), source: `// Silk: flowing ribbons of colour, folded and turning slowly. By Haskap.
// @color u_color1 "First colour" accent
// @color u_color2 "Second colour" cool
// @color u_color3 "Sheen" warm
// @range u_speed "Speed" 0.2 3.0 1.0
// @range u_strength "Strength" 0.0 1.0 0.5
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = (uv - 0.5) * vec2(u_res.x / u_res.y, 1.0);
  float ph = u_time * u_speed * 0.26;
  float warp = sin(p.y * 3.6 + sin(p.x * 2.4 + ph)) * 0.45;
  float ribbon = sin(p.x * 3.7 + warp + sin(ph) * 0.7);
  float fold = sin(p.y * 4.1 + cos(ph) * 0.65 + ribbon * 0.8);
  float sheen = pow(0.5 + 0.5 * sin(ribbon * 3.0 + fold * 1.6), 2.0);
  vec3 col = mix(u_color1, u_color2, smoothstep(-1.0, 1.0, fold));
  col = mix(col, u_color3, smoothstep(0.1, 0.95, sheen) * 0.7);
  float alpha = (0.1 + sheen * 0.4) * (1.0 - smoothstep(0.1, 1.3, length(p * 0.65)));
  gl_FragColor = vec4(col, clamp(alpha * u_strength * 2.0, 0.0, 1.0));
}`},
    tide: {name: 'Tide', about: T('Gentle waves rolling along the bottom.'), source: `// Tide: three gentle waves rolling along the bottom of the page. By Haskap.
// @color u_color1 "Back wave" accent
// @color u_color2 "Middle wave" cool
// @color u_color3 "Front wave" warm
// @range u_speed "Speed" 0.2 3.0 1.0
// @range u_height "Height" 0.3 1.6 1.0
// @range u_strength "Strength" 0.0 1.0 0.55
float wave(vec2 q, float h, float amp, float k, float ph){
  float y = h + amp * sin(q.x * k + ph) + amp * 0.35 * sin(q.x * k * 2.1 - ph * 1.3);
  return smoothstep(y + 0.006, y - 0.006, q.y);
}
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 q = vec2(uv.x * u_res.x / u_res.y, uv.y / u_height);
  float t = u_time * u_speed * 0.22;
  vec4 c = vec4(0.0);
  float w = wave(q, 0.34, 0.045, 2.2, t) * 0.42;
  c = vec4(mix(c.rgb, u_color1, w / max(c.a + w * (1.0 - c.a), 0.001)), c.a + w * (1.0 - c.a));
  w = wave(q, 0.25, 0.04, 2.9, -t * 1.3 + 1.0) * 0.36;
  c = vec4(mix(c.rgb, u_color2, w / max(c.a + w * (1.0 - c.a), 0.001)), c.a + w * (1.0 - c.a));
  w = wave(q, 0.16, 0.03, 3.7, t * 1.8 + 2.0) * 0.32;
  c = vec4(mix(c.rgb, u_color3, w / max(c.a + w * (1.0 - c.a), 0.001)), c.a + w * (1.0 - c.a));
  gl_FragColor = vec4(c.rgb, clamp(c.a * u_strength * 1.8, 0.0, 1.0));
}`},
    fog: {name: 'Fog', about: T('Banks of colored fog moving through.'), source: `// Fog: banks of coloured fog folding slowly through each other (warped layered noise). By Haskap.
// @color u_base "Background" bg
// @color u_low "Shadow" cool
// @color u_mid "Fog" accent
// @color u_high "Light" warm
// @range u_speed "Speed" 0.1 3.0 1.0
// @range u_size "Size" 0.4 3.0 1.0
// @range u_glow "Brightness" 0.0 1.0 0.6
float layered(vec3 p){
  float v = 0.0, a = 0.5;
  for (int i = 0; i < 4; i++){ v += a * snoise(p); p = p * 2.03 + vec3(17.1, -3.7, 1.3); a *= 0.45; }
  return v;
}
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = vec2(uv.x * u_res.x / u_res.y, uv.y) * 0.8 / u_size;
  float t = u_time * u_speed * 0.035;
  vec2 q = vec2(layered(vec3(p, t)), layered(vec3(p + vec2(4.2, 1.7), t)));
  vec2 r = vec2(layered(vec3(p + 0.9 * q + vec2(1.3, 7.9), t * 1.3)),
                layered(vec3(p + 0.9 * q + vec2(6.1, 2.4), t * 1.1)));
  float f = 0.5 + 0.5 * layered(vec3(p + 0.8 * r, t * 0.8));
  vec3 col = mix(u_base, u_low, smoothstep(0.25, 0.85, f) * 0.7);
  col = mix(col, u_mid, smoothstep(0.2, 1.0, length(q)) * 0.6);
  col = mix(col, u_high, smoothstep(0.3, 1.0, r.x + 0.3) * u_glow * 0.8);
  gl_FragColor = vec4(col, 1.0);
}`},
    clouds: {name: 'Clouds', about: T('A sky of drifting clouds.'), source: `// Clouds: a sky of soft clouds drifting past, two layers apart. By Haskap.
// @color u_sky "Sky" #7FA8D2
// @color u_cloud "Clouds" #F5F7FB
// @color u_shade "Cloud shadow" #8395B4
// @range u_speed "Speed" 0.1 3.0 1.0
// @range u_cover "How cloudy" 0.0 1.0 0.5
// @range u_size "Size" 0.5 2.5 1.0
float layered(vec3 p){
  float v = 0.0, a = 0.5;
  for (int i = 0; i < 5; i++){ v += a * snoise(p); p = p * 2.07 + vec3(5.2, 1.3, -2.1); a *= 0.5; }
  return v;
}
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = vec2(uv.x * u_res.x / u_res.y, uv.y);
  float t = u_time * u_speed * 0.015;
  vec3 col = mix(u_sky * 1.12, u_sky * 0.82, uv.y);
  for (int i = 0; i < 2; i++){
    float k = float(i);
    vec2 q = p * (1.4 + k * 1.1) / u_size + vec2(t * (1.0 + k * 0.7) * 3.0, k * 11.0);
    float n = 0.5 + 0.5 * layered(vec3(q, t * 2.0 + k));
    float cover = smoothstep(0.75 - u_cover * 0.5, 1.05 - u_cover * 0.5, n);
    float lit = 0.5 + 0.5 * layered(vec3(q + vec2(-0.05, 0.07), t * 2.0 + k));
    vec3 cloud = mix(u_shade, u_cloud, smoothstep(0.35, 0.8, lit + 0.15 * (1.0 - k)));
    col = mix(col, cloud, cover * (0.7 + 0.3 * k));
  }
  gl_FragColor = vec4(col, 1.0);
}`},
    northern: {name: 'Northern lights', about: T('Ribbons of green and violet light.'), source: `// Northern lights: curtains of green and violet light rippling over a night sky. By Haskap.
// @color u_sky "Sky" #060A16
// @color u_green "First light" #3DE8A0
// @color u_violet "Second light" #8C6BF0
// @range u_speed "Speed" 0.1 3.0 1.0
// @range u_height "Height" 0.3 1.0 0.62
// @range u_stars "Stars" 0.0 1.0 0.5
float curtain(vec2 p, float t, float seed){
  float x = p.x * 1.2 + seed;
  float base = u_height + 0.1 * snoise(vec3(x * 0.7, seed, t * 0.35)) + 0.04 * snoise(vec3(x * 2.4, seed + 3.0, t * 0.6));
  float d = p.y - base;
  float rays = 0.35 + 0.65 * pow(0.5 + 0.5 * snoise(vec3(x * 9.0, seed * 2.0, t * 1.1)), 2.0);
  float shape = d > 0.0 ? exp(-d * 2.6) * rays : exp(d * 9.0) * 0.55;
  return shape * (0.6 + 0.4 * snoise(vec3(x * 1.6, seed + 9.0, t * 0.5)));
}
float star(vec2 p){
  vec2 q = p * vec2(60.0, 34.0), cell = floor(q), f = fract(q) - 0.5;
  float h = fract(sin(dot(cell, vec2(12.9898, 78.233))) * 43758.5453);
  vec2 at = vec2(fract(h * 17.0), fract(h * 31.0)) * 0.6 - 0.3;
  return step(0.985, h) * smoothstep(0.09, 0.0, length(f - at)) * (0.55 + 0.45 * sin(u_time * 0.8 + h * 60.0));
}
void main(){
  vec2 uv = gl_FragCoord.xy / u_res;
  vec2 p = vec2(uv.x * u_res.x / u_res.y, uv.y);
  float t = u_time * u_speed * 0.12;
  vec3 col = mix(u_sky * 1.6, u_sky, uv.y);
  col += vec3(star(p)) * u_stars * smoothstep(0.3, 0.9, uv.y);
  float g = curtain(p, t, 1.7), v = curtain(p + vec2(0.4, 0.08), t * 0.9, 5.3);
  col += u_green * g * 0.9 + u_violet * v * 0.7;
  gl_FragColor = vec4(col, 1.0);
}`}
  };
  const EFFECTS = ['off', ...Object.keys(READY), 'shader', 'code', 'video', 'image'];

  // ---------------------------------------------------------------- settings from tagged lines
  const TAG = /^[ \t]*\/\/[ \t]*@(color|range)[ \t]+([A-Za-z_][A-Za-z0-9_]{0,39})[ \t]+"([^"\n]{1,60})"[ \t]*([^\n]*)$/gm;
  // Returns: the settings a shader's tagged lines name, in order (at most 24; the first of a name
  //   counts; a provided uniform is never a setting): {kind: 'color', name, label, def} where def
  //   is "#RRGGBB" or a theme colour's name, or {kind: 'range', name, label, min, max, def}.
  function params(src){
    const out = [], seen = new Set();
    for (const m of String(src || '').matchAll(TAG)) {
      const [, kind, name, label, rest] = m;
      if (seen.has(name) || PROVIDED.includes(name) || out.length >= 24) continue;
      seen.add(name);
      const words = rest.trim().split(/\s+/).filter(Boolean);
      if (kind === 'color') {
        const d = words[0] || '';
        out.push({kind, name, label, def: HEX.test(d) ? d.toUpperCase() : THEME_KEYS.includes(d) ? d : 'accent'});
      } else {
        let [a, b, c] = words.map(Number);
        if (!Number.isFinite(a) || !Number.isFinite(b) || a === b) { a = 0; b = 1; }
        if (a > b) [a, b] = [b, a];
        out.push({kind, name, label, min: a, max: b, def: Number.isFinite(c) ? Math.min(b, Math.max(a, c)) : (a + b) / 2});
      }
    }
    return out;
  }
  // Returns: values with only settings' names, each a finite number or "#RRGGBB" (at most 32).
  function cleanValues(raw){
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    for (const [k, v] of Object.entries(raw).slice(0, 64)) {
      if (Object.keys(out).length >= 32 || !NAME_RE.test(k)) continue;
      if (typeof v === 'number' && Number.isFinite(v)) out[k] = Math.max(-1e6, Math.min(1e6, v));
      else if (typeof v === 'string' && HEX.test(v)) out[k] = v.toUpperCase();
    }
    return out;
  }
  const cleanName = (v, max = 60) => typeof v === 'string' ? v.replace(/[\u0000-\u001f\u007f]/g, ' ').split(/\s+/).filter(Boolean).join(' ').slice(0, max).trim() : '';

  // ---------------------------------------------------------------- preferences
  const defaults = () => ({version: 1, effect: 'off', paused: false, image: '', item: '', name: '', values: {}, dim: 30, blur: 0,
    match: true, calm: false, scale: 0.5, fps: 30});
  const copy = value => JSON.parse(JSON.stringify(value));
  // Returns: raw as preferences the page can use. A choice no longer offered (Bokeh, an animation
  //   made of layers, Dot grid and the rest) loads as None, never an error. The earlier veil's
  //   settings are read without error: "Keep text readable automatically" (auto) becomes Match
  //   text to the background; the veil and its column (veil, focus) are gone.
  function validate(raw){
    const out = defaults(); if (!raw || raw.version !== 1) return out;
    if (EFFECTS.includes(raw.effect)) out.effect = raw.effect;
    if (typeof raw.paused === 'boolean') out.paused = raw.paused;
    if (typeof raw.match === 'boolean') out.match = raw.match; else if (typeof raw.auto === 'boolean') out.match = raw.auto;
    if (typeof raw.calm === 'boolean') out.calm = raw.calm;
    for (const [k, min, max] of [['dim', 0, 80], ['blur', 0, 24], ['scale', 0.25, 1]])
      if (typeof raw[k] === 'number' && Number.isFinite(raw[k])) out[k] = Math.min(max, Math.max(min, raw[k]));
    if (typeof raw.fps === 'number' && Number.isFinite(raw.fps)) out.fps = [15, 30, 60].reduce((a, b) => Math.abs(b - raw.fps) < Math.abs(a - raw.fps) ? b : a);
    if (typeof raw.image === 'string' && IMG_KEY.test(raw.image)) out.image = raw.image;
    if (typeof raw.item === 'string' && ITEM_KEY.test(raw.item)) out.item = raw.item;
    out.name = cleanName(raw.name);
    out.values = cleanValues(raw.values);
    // The earlier animations' three colours become the ready-made shader's own.
    if (READY[out.effect] && !Object.keys(out.values).length && Array.isArray(raw.colors))
      raw.colors.slice(0, 3).forEach((c, i) => { if (typeof c === 'string' && HEX.test(c)) out.values['u_color' + (i + 1)] = c.toUpperCase(); });
    // A picture or video names the file it shows; a shader or code of one's own, its item in Yours.
    if ((out.effect === 'image' || out.effect === 'video') && !out.image) out.effect = 'off';
    if ((out.effect === 'shader' || out.effect === 'code') && !out.item) out.effect = 'off';
    return out;
  }
  let prefs; try { prefs = validate(JSON.parse(localStorage.getItem(KEY) || 'null')); } catch (_) { prefs = defaults(); }
  let instance = null;
  function publish(){ if (instance) instance.refresh(); for (const fn of listeners) fn(copy(prefs));
    if (typeof window.CustomEvent === 'function') window.dispatchEvent(new CustomEvent('haskap-backdrop-change', {detail: copy(prefs)})); }
  function apply(partial = {}){ prefs = validate({...prefs, ...partial, version: 1}); try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch (_) {} publish(); return copy(prefs); }
  function reset(){ prefs = defaults(); try { localStorage.removeItem(KEY); } catch (_) {} publish(); return copy(prefs); }
  function subscribe(fn){ listeners.add(fn); return () => listeners.delete(fn); }
  // Returns: what draws value: 'shader' (a ready-made one or one's own), 'code', 'video', 'image' or 'off'.
  const kindOf = effect => READY[effect] ? 'shader' : effect;
  // Pure policy shared by the renderer and tests. Nothing runs when None, hidden, offscreen, in
  // forced colours, or (for an animation) with reduced transparency. One's own shader or code
  // shows once its text is loaded (env.source), a picture or video once its file is (env.media).
  function rendererState(value, env = {}){
    const p = validate(value), kind = kindOf(p.effect);
    const media = kind === 'image' || kind === 'video';
    const loaded = READY[p.effect] ? true : media ? env.media === true : (kind === 'shader' || kind === 'code') ? env.source === true : false;
    const enabled = p.effect !== 'off' && !env.forcedColors && loaded && (media || !env.reducedTransparency) && !(kind === 'shader' && env.webgl === false);
    const visible = enabled && !env.hidden && env.inView !== false;
    const renderer = enabled ? kind : 'off';
    return {enabled, visible, renderer, animate: visible && renderer !== 'image' && !p.paused && !env.reducedMotion};
  }

  // ---------------------------------------------------------------- colours
  const rgbOf = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16) / 255);
  const hexOf = v => '#' + v.map(x => Math.round(Math.min(1, Math.max(0, x)) * 255).toString(16).padStart(2, '0')).join('').toUpperCase();
  function cssColor(text, fallback){
    const s = String(text || '').trim();
    if (HEX.test(s)) return s.toUpperCase();
    if (/^#[0-9a-f]{3}$/i.test(s)) return ('#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3]).toUpperCase();
    const m = s.match(/^rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)/i);
    return m ? hexOf([m[1], m[2], m[3]].map(n => Number(n) / 255)) : fallback;
  }
  // Returns: hex turned round the colour wheel by deg (its lightness and saturation kept).
  function turn(hex, deg){
    const [r, g, b] = rgbOf(hex), max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
    if (!d) return hex;
    const s = d / (1 - Math.abs(2 * l - 1));
    let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h = ((h * 60 + deg) % 360 + 360) % 360;
    const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs((h / 60) % 2 - 1)), m = l - c / 2;
    const [a, bb, cc] = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x] : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
    return hexOf([a + m, bb + m, cc + m]);
  }
  // Returns: the page's theme colours now ({bg, ink, accent, panel}, "#RRGGBB").
  function themeColors(){
    let cs = null; try { cs = getComputedStyle(document.documentElement); } catch (_) {}
    const v = name => cs ? cs.getPropertyValue(name) : '';
    return {bg: cssColor(v('--bg'), '#F7F7F5'), ink: cssColor(v('--ink'), '#1B1D21'), accent: cssColor(v('--accent'), '#5E63AE'), panel: cssColor(v('--panel'), '#FFFFFF')};
  }
  function themeValue(theme, key){
    if (key === 'warm') return turn(theme.accent, 32);
    if (key === 'cool') return turn(theme.accent, -48);
    return theme[key] || theme.accent;
  }
  // Returns: {name: number | [r, g, b]} for every setting of src, values chosen over defaults.
  function resolved(src, values, theme){
    const out = {};
    for (const p of params(src)) {
      const v = values ? values[p.name] : undefined;
      if (p.kind === 'color') out[p.name] = rgbOf(typeof v === 'string' && HEX.test(v) ? v : HEX.test(p.def) ? p.def : themeValue(theme, p.def));
      else out[p.name] = typeof v === 'number' && Number.isFinite(v) ? Math.min(p.max, Math.max(p.min, v)) : p.def;
    }
    return out;
  }
  // Returns: the hex a colour setting shows now.
  const colorOf = (p, values, theme) => { const v = values ? values[p.name] : undefined; return typeof v === 'string' && HEX.test(v) ? v.toUpperCase() : HEX.test(p.def) ? p.def : themeValue(theme, p.def); };

  // ---------------------------------------------------------------- shaders on WebGL
  let noiseText = null, noisePromise = null;
  // Loads the shared noise functions once (this server's pinned copy). Resolves to their text, or
  // '' when they cannot be had (a shader that uses snoise then reports it as an error).
  function loadNoise(){
    if (noiseText !== null) return Promise.resolve(noiseText);
    if (!noisePromise) noisePromise = (typeof fetch === 'function' ? fetch(NOISE_URL, {credentials: 'omit'}).then(r => r.ok ? r.text() : '').catch(() => '') : Promise.resolve(''))
      .then(t => { noiseText = String(t || ''); return noiseText; });
    return noisePromise;
  }
  const HEAD = '#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\nprecision mediump float;\n#endif\n'
    + PROVIDED.map(n => 'uniform ' + (n === 'u_res' ? 'vec2' : n === 'u_time' ? 'float' : 'vec3') + ' ' + n + ';').join('') + '\n';
  // Returns: the fragment shader the graphics card is given for src: the head (precision and the
  //   provided uniforms), the noise functions, a declaration for each setting src does not
  //   declare, then src from line 1 (so an error's line is src's own). A declaration of a
  //   provided uniform or a #version line becomes an empty line; a character the shading
  //   language does not take becomes a space; a Shadertoy-style mainImage gets a main.
  function prepare(src, noise){
    let body = String(src || '').replace(/[^\x09\x0A\x0D\x20-\x7E]/g, ' ');
    body = body.replace(/^[ \t]*#[ \t]*version[^\n]*$/gm, '');
    body = body.replace(new RegExp('^[ \\t]*uniform[ \\t]+(?:(?:lowp|mediump|highp)[ \\t]+)?(?:vec2|vec3|float)[ \\t]+(?:' + PROVIDED.join('|') + ')[ \\t]*;[ \\t]*$', 'gm'), '');
    const decl = params(src).filter(p => !new RegExp('\\buniform\\b[^;]*\\b' + p.name + '\\b').test(body))
      .map(p => 'uniform ' + (p.kind === 'color' ? 'vec3' : 'float') + ' ' + p.name + ';').join('\n');
    let tail = '', shadertoy = '';
    if (/\bmainImage\s*\(/.test(body) && !/\bvoid\s+main\s*\(/.test(body)) {
      shadertoy = '#define iTime u_time\n#define iResolution vec3(u_res, 1.0)\n';
      tail = '\nvoid main(){ vec4 c = vec4(0.0); mainImage(c, gl_FragCoord.xy); gl_FragColor = c; }';
    }
    return HEAD + (noise || '') + '\n' + decl + '\n' + shadertoy + '#line 1\n' + body + tail;
  }
  // Returns: a compile log in plain words: at most three lines, each "Line N: what is wrong".
  function plainError(log){
    const words = msg => {
      let m;
      if ((m = msg.match(/^'([^']*)'\s*:\s*undeclared identifier/))) return '“' + m[1] + '” is used but never declared.';
      if ((m = msg.match(/^'([^']*)'\s*:\s*syntax error/))) return 'Something is wrong just before “' + m[1] + '” (a missing semicolon or bracket?).';
      if ((m = msg.match(/^'([^']*)'\s*:\s*no matching overloaded function found/))) return '“' + m[1] + '” is not given the kinds of values it takes.';
      if ((m = msg.match(/^'([^']*)'\s*:\s*wrong operand types/))) return 'The two sides of “' + m[1] + '” are different kinds of value (a number and a vector, say).';
      if ((m = msg.match(/^'([^']*)'\s*:\s*cannot convert from\s*'([^']*)'\s*to\s*'([^']*)'/))) return 'A ' + m[2] + ' is given where a ' + m[3] + ' is needed.';
      if ((m = msg.match(/^'([^']*)'\s*:\s*(?:function |variable )?(?:already has a body|redefinition)/))) return '“' + m[1] + '” is declared twice.';
      if (/missing main/i.test(msg)) return 'There is no main() function.';
      return msg.replace(/'([^']*)'/g, '“$1”');
    };
    const out = [];
    for (const raw of String(log || '').split('\n')) {
      const l = raw.trim().replace(/\u0000/g, ''); if (!l) continue;
      const m = l.match(/^(ERROR|WARNING):\s*\d+:(-?\d+|\?):\s*(.*)$/);
      if (!m) { if (!/compilation errors?|^ERROR:\s*$/i.test(l)) out.push(l); }
      else if (m[1] === 'ERROR') out.push((Number(m[2]) > 0 ? 'Line ' + m[2] + ': ' : '') + words(m[3]));
      if (out.length >= 3) break;
    }
    return out.join('\n') || 'The graphics card did not take this shader.';
  }
  const VERTEX = 'attribute vec2 a_pos;void main(){gl_Position=vec4(a_pos,0.,1.);}';
  // A shader drawn on canvas. opts: theme() gives the theme colours; scale (of the canvas's CSS
  //   size, default 1) and maxSide bound its drawing size; fps caps its frame rate (default 30).
  // Returns: null without WebGL, else {setSource(src) → Promise {ok, error}, setValues(values),
  //   start(), stop(), still(), draw(time), measure(frames) → ms, sample() → [[r,g,b,a] 0..1],
  //   running(), dispose()}. Never reads the pointer.
  function shaderView(canvas, opts = {}){
    let gl = null;
    try { gl = canvas.getContext('webgl', {alpha: true, premultipliedAlpha: false, antialias: false, depth: false, stencil: false, powerPreference: 'low-power', preserveDrawingBuffer: false}); } catch (_) {}
    if (!gl) return null;
    let program = null, locs = {}, source = '', values = {}, buffer = null, raf = 0, wait = 0, running = false, clock = 0, last = 0, lastDraw = -Infinity, disposed = false, settings = [], lost = false;
    const theme = () => (typeof opts.theme === 'function' ? opts.theme() : null) || themeColors();
    function setup(){
      buffer = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    }
    setup();
    function build(src){
      const shaders = [], prog = gl.createProgram();
      const drop = () => { for (const s of shaders) gl.deleteShader(s); gl.deleteProgram(prog); };
      for (const [kind, text] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, prepare(src, noiseText)]]) {
        const sh = gl.createShader(kind); shaders.push(sh); gl.shaderSource(sh, text); gl.compileShader(sh);
        if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) { const log = gl.getShaderInfoLog(sh); drop(); return {error: plainError(log)}; }
        gl.attachShader(prog, sh);
      }
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { const log = gl.getProgramInfoLog(prog); drop(); return {error: plainError(log)}; }
      for (const s of shaders) gl.deleteShader(s);
      return {prog};
    }
    async function setSource(src){
      await loadNoise(); if (disposed) return {ok: false, error: 'Closed.'};
      if (lost) return {ok: false, error: 'The graphics card is not available just now.'};
      const got = build(src);
      if (got.error) return {ok: false, error: got.error};
      if (program) gl.deleteProgram(program);
      program = got.prog; source = String(src); settings = params(source);
      gl.useProgram(program);
      const pos = gl.getAttribLocation(program, 'a_pos'); gl.bindBuffer(gl.ARRAY_BUFFER, buffer); gl.enableVertexAttribArray(pos); gl.vertexAttribPointer(pos, 2, gl.FLOAT, false, 0, 0);
      locs = {}; for (const n of [...PROVIDED, ...settings.map(p => p.name)]) locs[n] = gl.getUniformLocation(program, n);
      draw(); return {ok: true, error: ''};
    }
    function size(){
      const w = Math.max(1, canvas.clientWidth || canvas.width || 1), h = Math.max(1, canvas.clientHeight || canvas.height || 1);
      const max = opts.maxSide || 1600, k = Math.min((opts.scale || 1) * Math.min(window.devicePixelRatio || 1, 2), max / w, max / h);
      const cw = Math.max(1, Math.round(w * k)), ch = Math.max(1, Math.round(h * k));
      if (canvas.width !== cw) canvas.width = cw; if (canvas.height !== ch) canvas.height = ch;
    }
    function draw(time){
      if (!program || disposed || lost) return;
      size(); gl.viewport(0, 0, canvas.width, canvas.height); gl.useProgram(program);
      const th = theme(), t = time === undefined ? clock : time;
      if (locs.u_res) gl.uniform2f(locs.u_res, canvas.width, canvas.height);
      if (locs.u_time) gl.uniform1f(locs.u_time, t);
      for (const k of ['bg', 'ink', 'accent', 'panel']) if (locs['u_' + k]) gl.uniform3fv(locs['u_' + k], rgbOf(th[k]));
      const r = resolved(source, values, th);
      for (const p of settings) { const l = locs[p.name]; if (!l) continue; if (p.kind === 'color') gl.uniform3fv(l, r[p.name]); else gl.uniform1f(l, r[p.name]); }
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (opts.onDraw) opts.onDraw();
    }
    function frame(now){
      raf = 0; if (!running || disposed) return;
      if (last) clock += Math.min((now - last) / 1000, 0.1); last = now;
      const real = performance.now(), gap = 1000 / (opts.fps || 30) - 2;
      if (real - lastDraw >= gap) { draw(); lastDraw = real; }
      // The next frame is asked for only when one is due, so the display's full rate does not
      // wake the page for frames that would draw nothing.
      wait = setTimeout(() => { wait = 0; if (running && !disposed) raf = window.requestAnimationFrame(frame); }, Math.max(0, lastDraw + gap - performance.now()));
    }
    const stop = () => { running = false; if (raf) window.cancelAnimationFrame(raf); raf = 0; if (wait) clearTimeout(wait); wait = 0; last = 0; };
    const onLost = e => { e.preventDefault(); lost = true; stop(); program = null; if (opts.onLost) opts.onLost(); };
    const onRestored = () => { lost = false; setup(); if (source) setSource(source).then(() => { if (opts.onRestored) opts.onRestored(); }); };
    canvas.addEventListener('webglcontextlost', onLost); canvas.addEventListener('webglcontextrestored', onRestored);
    // Returns: the median time (ms) a frame takes to draw and finish at the present size.
    function measure(frames = 6){
      if (!program) return 0; const px = new Uint8Array(4), times = [];
      for (let i = 0; i < frames; i++) { const a = performance.now(); draw(clock + i / 30); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); times.push(performance.now() - a); }
      times.sort((a, b) => a - b); return times[Math.floor(times.length / 2)] || 0;
    }
    // Returns: a 12 by 8 grid of the pixels drawn now, as [r, g, b, a] from 0 to 1, the top row
    //   first (as the page lies; the graphics card counts rows from the bottom).
    function sample(time){
      if (!program) return []; draw(time); const out = [], px = new Uint8Array(4);
      for (let j = 0; j < 8; j++) for (let i = 0; i < 12; i++) {
        gl.readPixels(Math.floor((i + 0.5) / 12 * canvas.width), Math.floor((7.5 - j) / 8 * canvas.height), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
        out.push([px[0] / 255, px[1] / 255, px[2] / 255, px[3] / 255]);
      }
      return out;
    }
    return {setSource, setValues(v){ values = cleanValues(v); if (!running) draw(); }, values: () => copy(values), source: () => source,
      start(){ if (running || !program) return; running = true; raf = window.requestAnimationFrame(frame); }, stop, still(){ stop(); draw(); }, draw, measure, sample,
      running: () => running, time: () => clock, setOptions(o){ Object.assign(opts, o || {}); if (!running) draw(); },
      dispose(){ if (disposed) return; stop(); disposed = true; canvas.removeEventListener('webglcontextlost', onLost); canvas.removeEventListener('webglcontextrestored', onRestored);
        try { if (program) gl.deleteProgram(program); if (buffer) gl.deleteBuffer(buffer); gl.getExtension('WEBGL_lose_context')?.loseContext(); } catch (_) {} program = null; }};
  }
  // Test-renders src on a small canvas of its own: compiles it, draws three frames (at 0, 1.5 and
  // 3 seconds) and reads them back.
  // Returns: Promise {ok, compiled, error, moving, blank, flat, ms}: ok when it compiles, moves,
  //   and is neither blank (nothing drawn) nor one flat colour; ms is a frame's time at 640 by 400.
  async function testRender(src, values){
    const canvas = document.createElement('canvas'); canvas.width = 160; canvas.height = 100;
    const view = shaderView(canvas, {maxSide: 160, scale: 1, theme: () => themeColors()});
    if (!view) return {ok: false, compiled: false, error: 'This browser has no WebGL, so a shader cannot be drawn here.', moving: false, blank: true, flat: true, ms: 0};
    try {
      const got = await view.setSource(src); if (!got.ok) return {ok: false, compiled: false, error: got.error, moving: false, blank: true, flat: true, ms: 0};
      if (values) view.setValues(values);
      const frames = [0, 1.5, 3].map(t => view.sample(t));
      const lum = s => 0.2126 * s[0] + 0.7152 * s[1] + 0.0722 * s[2];
      const blank = frames.every(f => f.every(s => s[3] < 0.02));
      const flat = frames.every(f => { const v = f.map(s => lum(s) * s[3]); return Math.max(...v) - Math.min(...v) < 0.015; });
      const diff = (a, b) => a.reduce((n, s, i) => n + Math.abs(lum(s) * s[3] - lum(b[i]) * b[i][3]), 0) / a.length;
      const moving = diff(frames[0], frames[1]) > 0.002 || diff(frames[1], frames[2]) > 0.002;
      const ms = view.measure(4) * (640 * 400) / (canvas.width * canvas.height);
      const error = blank ? 'It draws nothing.' : flat ? 'It draws one flat colour.' : !moving ? 'It does not move.' : '';
      return {ok: !error, compiled: true, error, moving, blank, flat, ms: Math.round(ms * 10) / 10};
    } finally { view.dispose(); }
  }

  // ---------------------------------------------------------------- readability
  // No colour is ever laid over the background. Each area of the page takes on the theme's light
  // or dark look as a whole, whichever reads better over what is behind it (see the header).
  const lumOf = rgb => { const v = rgb.map(x => x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4); return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
  const ratio = (a, b) => { const [hi, lo] = [lumOf(a), lumOf(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
  // How much better the other look must read before an area changes (the hysteresis).
  const TONE_MARGIN = 1.15;
  // Returns: sample s ([r, g, b, a] 0..1) as it shows over the colour B ([r, g, b]).
  const over = (s, B) => [0, 1, 2].map(i => B[i] + (s[i] - B[i]) * (s[3] ?? 1));
  // Returns: the samples of a 12 by 8 grid (top row first) that rect ({left, top, right, bottom},
  //   in a box of width w and height h) covers: at least the nearest one; [] without a grid.
  function cellsIn(samples, rect, w, h){
    if (!Array.isArray(samples) || samples.length !== 96 || !rect) return [];
    const col = x => Math.min(11, Math.max(0, Math.floor(x / w * 12))), row = y => Math.min(7, Math.max(0, Math.floor(y / h * 8)));
    const out = [];
    for (let j = row(rect.top); j <= row(Math.max(rect.top, rect.bottom - 1)); j++)
      for (let i = col(rect.left); i <= col(Math.max(rect.left, rect.right - 1)); i++) out.push(samples[j * 12 + i]);
    return out.filter(s => Array.isArray(s) && s.length >= 3 && s.every(Number.isFinite));
  }
  // Returns: the contrast text in ink (hex) reaches over nine in ten of cells shown on base (hex):
  //   the tenth lowest in a hundred, so a few specks do not decide. Infinity with no cells.
  function lowContrast(cells, ink, base){
    if (!cells || !cells.length) return Infinity;
    const I = rgbOf(ink), B = rgbOf(base), r = cells.map(s => ratio(I, over(s, B))).sort((a, b) => a - b);
    return r[Math.floor((r.length - 1) * 0.1)];
  }
  // Returns: 'light' or 'dark': the look whose text (inks: {light, dark}, hex) reads better over
  //   cells shown on base. An area in look current keeps it unless the other reads clearly better.
  function toneFor(cells, inks, base, current){
    if (!cells || !cells.length) return current === 'dark' ? 'dark' : 'light';
    const L = lowContrast(cells, inks.light, base), D = lowContrast(cells, inks.dark, base);
    if (current === 'light') return D > L * TONE_MARGIN ? 'dark' : 'light';
    if (current === 'dark') return L > D * TONE_MARGIN ? 'light' : 'dark';
    return D > L ? 'dark' : 'light';
  }
  // Gives each of areas ([{node, rect}], rect in a box of width w and height h, an area before
  // the areas inside it) the look that reads over what is behind it: data-tone="light" or "dark"
  // when that is not the look it would have anyway, none when it is. opts: {samples (a 12 by 8
  // grid, top row first, or null), w, h, base (the colour under the background, hex), inks
  // ({light, dark}: each look's text colour), scheme (the page's look), fallback ('dark' when
  // nothing can be read, as for code that reports nothing; '' keeps each area as it is), match
  // (false: every area keeps the page's look), paint(node, tone or null) after a change, top (the page
  // around the areas, the body by default), under (the look top has been given, so pop-ups have
  // it too; by default top's data-tone): an area that differs from it keeps a look of its own even when that is
  // the page's}.
  // Returns: {tones: each area's look, contrast: the lowest contrast its text reaches now, plain:
  //   the lowest the page's own look would reach} (Infinity when nothing could be read).
  function applyTones(areas, opts){
    const out = {tones: [], contrast: Infinity, plain: Infinity}, inks = opts.inks;
    // By default the page around is the body, with the look it has been given (a preview's areas
    // in a pop-up are looked at the same way).
    const top = opts.top !== undefined ? opts.top : (typeof document !== 'undefined' && document.body) || null;
    const under = opts.under !== undefined ? opts.under : (top && top.getAttribute && top.getAttribute('data-tone')) || null;
    for (const {node, rect} of areas || []) {
      const up = node.parentElement && node.parentElement.closest ? node.parentElement.closest('[data-tone]') : null;
      const own = up && up !== top ? up.getAttribute('data-tone') : null;
      // inherited: the area's look without the page's; shown: what it shows with no look of its own.
      const inherited = own || opts.scheme, shown = own || under || opts.scheme, now = node.getAttribute('data-tone') || shown;
      const cells = opts.samples ? cellsIn(opts.samples, rect, opts.w, opts.h) : [];
      const tone = opts.match === false ? inherited : cells.length ? toneFor(cells, inks, opts.base, now) : opts.fallback || now;
      const want = tone === inherited && tone === shown ? null : tone;
      if ((node.getAttribute('data-tone') || null) !== want) { if (want) node.setAttribute('data-tone', want); else node.removeAttribute('data-tone'); if (opts.paint) opts.paint(node, want); }
      out.tones.push(tone);
      if (cells.length) { out.contrast = Math.min(out.contrast, lowContrast(cells, inks[tone], opts.base)); out.plain = Math.min(out.plain, lowContrast(cells, inks[opts.scheme], opts.base)); }
    }
    return out;
  }
  // Returns: a 12 by 8 grid of pixels of an image or video now (top row first), as shown
  //   covering a box of aspect (width / height) when given, or null when it cannot be read.
  function sampleMedia(media, aspect){
    try {
      const c = document.createElement('canvas'); c.width = 12; c.height = 8; const x = c.getContext('2d'); if (!x) return null;
      const iw = media.videoWidth || media.naturalWidth || media.width || 0, ih = media.videoHeight || media.naturalHeight || media.height || 0;
      if (aspect && iw && ih) {
        let sx = 0, sy = 0, sw = iw, sh = ih;
        if (iw / ih > aspect) { sw = ih * aspect; sx = (iw - sw) / 2; } else { sh = iw / aspect; sy = (ih - sh) / 2; }
        x.drawImage(media, sx, sy, sw, sh, 0, 0, 12, 8);
      } else x.drawImage(media, 0, 0, 12, 8);
      const d = x.getImageData(0, 0, 12, 8).data, out = [];
      for (let i = 0; i < d.length; i += 4) out.push([d[i] / 255, d[i + 1] / 255, d[i + 2] / 255, d[i + 3] / 255]);
      return out;
    } catch (_) { return null; }
  }
  // Returns: samples with a picture's Dim (k, 0 to 1: the colour bg laid over it as the person
  //   asked) taken into account.
  const dimmed = (samples, bg, k) => !samples || !k ? samples : samples.map(s => { const B = rgbOf(bg), c = over(s, B); return [0, 1, 2].map(i => c[i] + (B[i] - c[i]) * k).concat(1); });
  // The sealed frame's brightness reports: Haskap's helper inside it sends a 12 by 8 grid of
  // numbers (each cell's relative luminance and coverage, 0 to 1), never anything else. They only
  // choose light or dark text; a report the person's code forges can do no more than that.
  const reporters = typeof WeakMap === 'function' ? new WeakMap() : null;
  const toChannel = l => l <= 0.0031308 ? 12.92 * l : 1.055 * l ** (1 / 2.4) - 0.055;
  // Returns: the samples a report stands for (a grey of each cell's brightness), or null when the
  //   frame could not tell; undefined for anything that is not a report.
  function readReport(d){
    if (!d || typeof d !== 'object' || d.type !== 'background-brightness') return undefined;
    if (d.known !== true) return null;
    const cells = d.cells; if (!Array.isArray(cells) || cells.length !== 192) return undefined;
    const out = [];
    for (let i = 0; i < 192; i += 2) { const l = cells[i], a = cells[i + 1];
      if (typeof l !== 'number' || typeof a !== 'number' || !(l >= 0 && l <= 1) || !(a >= 0 && a <= 1)) return undefined;
      const c = toChannel(l); out.push([c, c, c, a]); }
    return out;
  }
  if (window.addEventListener) window.addEventListener('message', e => {
    const fn = reporters && e && e.source ? reporters.get(e.source) : null; if (!fn) return;
    const got = readReport(e.data); if (got !== undefined) fn(got);
  });
  // The calm behind the conversation: a soft blur and a little less colour and contrast of what
  // is behind the message column, its edges feathered. Never a colour of its own.
  const CALM_CSS = '.haskap-calm{position:absolute;z-index:0;pointer-events:none;'
    + '-webkit-backdrop-filter:blur(16px) saturate(.75) contrast(.85);backdrop-filter:blur(16px) saturate(.75) contrast(.85);'
    + '-webkit-mask-image:linear-gradient(90deg,transparent,#000 56px,#000 calc(100% - 56px),transparent),linear-gradient(transparent,#000 40px,#000 calc(100% - 40px),transparent);-webkit-mask-composite:source-in;'
    + 'mask-image:linear-gradient(90deg,transparent,#000 56px,#000 calc(100% - 56px),transparent),linear-gradient(transparent,#000 40px,#000 calc(100% - 40px),transparent);mask-composite:intersect}'
    + '.haskap-calm[hidden]{display:none}';
  // Places calm node over rect ({left, top, right, bottom}), widened so its feathered edges fall
  // outside the text; hidden with no rect.
  function placeCalm(node, rect){
    if (!rect || rect.right - rect.left < 40 || rect.bottom - rect.top < 40) { node.hidden = true; return; }
    node.hidden = false;
    const pad = 40, st = node.style;
    st.left = Math.round(rect.left - pad) + 'px'; st.top = Math.round(rect.top) + 'px';
    st.width = Math.round(rect.right - rect.left + pad * 2) + 'px'; st.height = Math.round(rect.bottom - rect.top) + 'px';
  }

  // ---------------------------------------------------------------- storage: pictures, videos, Yours
  const DB = 'haskap-appearance', STORE = 'images', YOURS = 'yours';
  function openDB(){ return new Promise(resolve => { try {
    if (typeof indexedDB === 'undefined' || !indexedDB) { resolve(null); return; }
    const req = indexedDB.open(DB, 2);
    req.onupgradeneeded = () => { try { const db = req.result; if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE); if (!db.objectStoreNames.contains(YOURS)) db.createObjectStore(YOURS); } catch (_) {} };
    req.onsuccess = () => resolve(req.result); req.onerror = () => resolve(null); req.onblocked = () => resolve(null);
  } catch (_) { resolve(null); } }); }
  async function inStore(store, mode, fn){ const db = await openDB(); if (!db) return undefined;
    return new Promise(resolve => { let out; try { const t = db.transaction(store, mode); const req = fn(t.objectStore(store)); req.onsuccess = () => { out = req.result; };
      t.oncomplete = () => { try { db.close(); } catch (_) {} resolve(out === undefined ? null : out); }; t.onerror = t.onabort = () => { try { db.close(); } catch (_) {} resolve(undefined); }; }
    catch (_) { try { db.close(); } catch (__) {} resolve(undefined); } }); }
  const images = {
    // Returns: true when blob was kept under key.
    async put(key, blob){ if (!IMG_KEY.test(key) || typeof Blob === 'undefined' || !(blob instanceof Blob)) return false; const r = await inStore(STORE, 'readwrite', s => s.put(blob, key)); if (r !== undefined) forget(key); return r !== undefined; },
    // Returns: the file kept under key, or null.
    async get(key){ if (!IMG_KEY.test(key)) return null; const r = await inStore(STORE, 'readonly', s => s.get(key)); return typeof Blob !== 'undefined' && r instanceof Blob ? r : null; },
    async remove(key){ if (!IMG_KEY.test(key)) return false; forget(key); return (await inStore(STORE, 'readwrite', s => s.delete(key))) !== undefined; },
    async copy(from, to){ const blob = await images.get(from); return blob ? images.put(to, blob) : false; }
  };
  const cache = new Map();
  function forget(key){ cache.delete(key); if (instance) instance.forget(key); }
  const newId = () => 'y-' + Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(36).padStart(2, '0')).join('').slice(0, 12);
  const KINDS = ['shader', 'code', 'video', 'image'], ORIGINS = ['you', 'haskap', 'upload'];
  // A record in Yours: {id, name, kind (shader, code, video or image), origin (you, haskap or
  // upload), lang (html or js, for code), source (a shader's or code's text), media (the key of
  // its file, for a picture or video), mime, size (bytes), made (ms), values, file (the name of the
  // file it was uploaded from)}.
  function cleanRecord(r){
    if (!r || typeof r !== 'object' || !ITEM_KEY.test(r.id) || !KINDS.includes(r.kind)) return null;
    const out = {id: r.id, name: cleanName(r.name) || 'Untitled', kind: r.kind, origin: ORIGINS.includes(r.origin) ? r.origin : 'you',
      size: Number.isFinite(r.size) ? Math.max(0, r.size) : 0, made: Number.isFinite(r.made) ? r.made : 0, values: cleanValues(r.values)};
    if (cleanName(r.file, 120)) out.file = cleanName(r.file, 120);
    if (r.kind === 'shader' || r.kind === 'code') out.source = typeof r.source === 'string' ? r.source : '';
    if (r.kind === 'code') out.lang = r.lang === 'js' ? 'js' : 'html';
    if (r.kind === 'video' || r.kind === 'image') { out.media = IMG_KEY.test(r.media) ? r.media : 'img-' + r.id; out.mime = typeof r.mime === 'string' ? r.mime.slice(0, 80) : ''; }
    return out;
  }
  const textSize = s => typeof Blob !== 'undefined' ? new Blob([s]).size : String(s).length;
  const yours = {
    // Returns: every background in Yours, newest first ([] without storage).
    async list(){ const all = await inStore(YOURS, 'readonly', s => s.getAll()); return (Array.isArray(all) ? all : []).map(cleanRecord).filter(Boolean).sort((a, b) => b.made - a.made); },
    async get(id){ if (!ITEM_KEY.test(id || '')) return null; return cleanRecord(await inStore(YOURS, 'readonly', s => s.get(id))); },
    // Adds a background: {name, kind, origin, source | blob, lang, mime, values}.
    // Returns: its record, or null when this browser keeps nothing.
    async add(spec){
      const id = newId(), rec = cleanRecord({...spec, id, made: Date.now(), size: spec.blob ? spec.blob.size : textSize(spec.source || ''), mime: spec.blob ? spec.blob.type : spec.mime});
      if (!rec) return null;
      if (spec.blob) { if (!(await images.put(rec.media, spec.blob))) return null; }
      const r = await inStore(YOURS, 'readwrite', s => s.put(rec, id)); if (r === undefined) { if (spec.blob) await images.remove(rec.media); return null; }
      return rec;
    },
    // Changes a record (its name, source or values). Returns: the record, or null.
    async update(id, change){
      const rec = await yours.get(id); if (!rec) return null;
      const next = cleanRecord({...rec, ...change, id, kind: rec.kind, media: rec.media});
      if (typeof change.source === 'string') next.size = textSize(change.source);
      const r = await inStore(YOURS, 'readwrite', s => s.put(next, id)); if (r === undefined) return null; sources.delete(id); if (instance) instance.forgetItem(id); return next;
    },
    rename(id, name){ return cleanName(name) ? yours.update(id, {name}) : Promise.resolve(null); },
    // Deletes a record and its file. Returns: the bytes freed (0 when nothing was deleted).
    async remove(id){
      const rec = await yours.get(id); if (!rec) return 0;
      if (rec.media) await images.remove(rec.media);
      const r = await inStore(YOURS, 'readwrite', s => s.delete(id)); sources.delete(id); if (instance) instance.forgetItem(id);
      return r === undefined ? 0 : rec.size;
    },
    // Copies a record (its file too) under "<name> copy". Returns: the new record, or null.
    async duplicate(id, name){
      const rec = await yours.get(id); if (!rec) return null;
      const blob = rec.media ? await images.get(rec.media) : null; if (rec.media && !blob) return null;
      return yours.add({...rec, name: cleanName(name) || (rec.name + ' copy').slice(0, 60), origin: rec.origin === 'upload' ? 'upload' : 'you', blob: blob || undefined});
    },
    // Returns: a small file holding the background (its text, or its file as a data address).
    async exportBlob(id){
      const rec = await yours.get(id); if (!rec) return null;
      const out = {haskap: 'background', version: 1, name: rec.name, kind: rec.kind, values: rec.values};
      if (rec.source !== undefined) out.source = rec.source; if (rec.lang) out.lang = rec.lang;
      if (rec.media) { const blob = await images.get(rec.media); if (!blob) return null; out.mime = blob.type; out.data = await new Promise(r => { const f = new FileReader(); f.onload = () => r(String(f.result)); f.onerror = () => r(''); f.readAsDataURL(blob); }); }
      return new Blob([JSON.stringify(out)], {type: 'application/json'});
    }
  };
  // Yours' texts already read, by id.
  const sources = new Map();
  async function itemOf(id){ if (sources.has(id)) return sources.get(id); const rec = await yours.get(id); if (rec) sources.set(id, rec); return rec; }

  // ---------------------------------------------------------------- files the person chooses
  const LIMIT_SIDE = 2560, LIMIT_BYTES = 3 * 1024 * 1024, TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/avif'];
  const VIDEO_TYPES = ['video/mp4', 'video/webm', 'image/gif', 'image/webp'];
  // Sizes over which a file is warned about (never refused).
  const WARN = {image: 25e6, video: 40e6, code: 2e6};
  // Turns a chosen picture into one fit to keep: JPEG, PNG, WebP or AVIF; one larger than 2560 px
  // on its long side or 3 MB is scaled and re-encoded (the smallest made is kept, however large).
  // Returns: a Blob. Errors: Error with .reason 'type' or 'unreadable'.
  async function prepareImage(file){
    const fail = reason => { const e = new Error(reason); e.reason = reason; return e; };
    if (!file || !TYPES.includes(file.type)) throw fail('type');
    let bitmap; try { bitmap = await decode(file); } catch (_) { throw fail('unreadable'); }
    const w = bitmap.width, h = bitmap.height; if (!w || !h) throw fail('unreadable');
    if (Math.max(w, h) <= LIMIT_SIDE && file.size <= LIMIT_BYTES) { bitmap.close?.(); return file; }
    let scale = Math.min(1, LIMIT_SIDE / Math.max(w, h)), best = null;
    for (let attempt = 0; attempt < 6; attempt++) {
      const canvas = document.createElement('canvas'); canvas.width = Math.max(1, Math.round(w * scale)); canvas.height = Math.max(1, Math.round(h * scale));
      const ctx = canvas.getContext('2d'); ctx.fillStyle = '#FFFFFF'; ctx.fillRect(0, 0, canvas.width, canvas.height); ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      for (const quality of [0.86, 0.72]) {
        let blob = await new Promise(r => canvas.toBlob(r, 'image/webp', quality));
        if (!blob || blob.type !== 'image/webp') blob = await new Promise(r => canvas.toBlob(r, 'image/jpeg', quality));
        if (blob && (!best || blob.size < best.size)) best = blob;
        if (blob && blob.size <= LIMIT_BYTES) { bitmap.close?.(); return blob; }
      }
      scale *= 0.8;
    }
    bitmap.close?.(); if (best) return best; throw fail('unreadable');
  }
  async function decode(blob){
    if (typeof createImageBitmap === 'function') return createImageBitmap(blob);
    const url = URL.createObjectURL(blob);
    try { const img = new Image(); img.src = url; await img.decode(); return img; } finally { URL.revokeObjectURL(url); }
  }
  // Returns: what a chosen file is: 'image', 'video' (MP4, WebM, GIF or animated WebP chosen as a
  //   video), 'shader' (.glsl, .frag), 'code' (.html, .htm, .js) or '' for anything else.
  function fileKind(file, wanted){
    const name = String(file?.name || '').toLowerCase(), type = String(file?.type || '');
    if (/\.(glsl|frag)$/.test(name)) return 'shader';
    if (/\.(html?|m?js)$/.test(name) || type === 'text/html' || type === 'text/javascript') return 'code';
    if (wanted === 'video' && (VIDEO_TYPES.includes(type) || /\.(mp4|webm|gif|webp)$/.test(name))) return 'video';
    if (TYPES.includes(type)) return 'image';
    if (VIDEO_TYPES.includes(type)) return 'video';
    return '';
  }
  const playsAsImage = mime => /^image\//.test(mime || '');

  // ---------------------------------------------------------------- a background drawn in a box
  // Draws background b (preferences, or {effect, source, values, ...}) into host: the page's
  // previews (Settings, Describe a theme). opts: theme() for the colours, scale, fps, still
  // (one frame), onReady({ok, error}), onSample() when code in its sealed frame reports how
  // bright it is.
  // Returns: {stop(), setValues(v), setSource(src) → Promise, sample() → samples (12 by 8, top row
  //   first, as shown) | null, view}.
  function preview(host, b, opts = {}){
    const box = document.createElement('div'); box.className = 'ab-preview'; box.style.cssText = 'position:absolute;inset:0;overflow:hidden;pointer-events:none';
    host.append(box);
    const effect = b?.effect || 'off', kind = kindOf(effect); let view = null, url = '', media = null, stopped = false, reported = null;
    const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const still = opts.still || b?.paused || reduced;
    const api = {view: null, stop(){ stopped = true; view?.dispose(); if (url) try { URL.revokeObjectURL(url); } catch (_) {} box.remove(); },
      setValues(v){ view?.setValues(v); }, async setSource(src){ if (!view) return {ok: false, error: ''}; const r = await view.setSource(src); if (r.ok && !still) view.start(); else if (r.ok) view.still(); return r; },
      sample(){
        if (view) return view.sample();
        if (media) { const r = box.getBoundingClientRect ? box.getBoundingClientRect() : null, aspect = r && r.height ? r.width / r.height : 0;
          const got = sampleMedia(media, aspect); return kind === 'image' ? dimmed(got, ((typeof opts.theme === 'function' && opts.theme()) || themeColors()).bg, (b.dim ?? 30) / 100) : got; }
        return reported; }};
    if (kind === 'shader') {
      const canvas = document.createElement('canvas'); canvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%'; box.append(canvas);
      view = api.view = shaderView(canvas, {theme: opts.theme, scale: opts.scale || 1, fps: opts.fps || 30, maxSide: opts.maxSide || 900});
      const src = READY[effect] ? READY[effect].source : b.source;
      if (!view) opts.onReady?.({ok: false, error: T('This browser has no WebGL.')});
      else { view.setValues(b.values || {}); (async () => { const s = typeof src === 'string' ? src : (await itemOf(b.item))?.source || ''; const r = await view.setSource(s); if (stopped) return; if (r.ok) { if (still) view.still(); else view.start(); } opts.onReady?.(r); })(); }
    } else if (kind === 'image' || kind === 'video') {
      (async () => {
        const blob = b.blob || (b.image ? await images.get(b.image) : null); if (stopped || !blob) { opts.onReady?.({ok: !!blob, error: ''}); return; }
        url = URL.createObjectURL(blob);
        const asImage = kind === 'image' || playsAsImage(blob.type);
        media = document.createElement(asImage ? 'img' : 'video'); media.src = url; media.alt = '';
        media.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;object-fit:cover';
        media.style.filter = b.blur ? 'blur(' + Math.round(b.blur / 2) + 'px)' : 'none'; media.style.transform = b.blur ? 'scale(1.06)' : 'none';
        if (!asImage) { media.muted = true; media.loop = true; media.playsInline = true; if (!still) media.autoplay = true; }
        box.append(media);
        if (kind === 'image') { const dim = document.createElement('div'); dim.style.cssText = 'position:absolute;inset:0;background:var(--bg)'; dim.style.opacity = String((b.dim ?? 30) / 100); box.append(dim); }
        opts.onReady?.({ok: true, error: ''});
      })();
    } else if (kind === 'code') {
      (async () => { const rec = typeof b.source === 'string' ? {source: b.source, lang: b.lang} : await itemOf(b.item); if (stopped || !rec) return; sealedFrame(box, rec.lang === 'js' ? 'js' : 'html', rec.source, still, got => { if (stopped) return; reported = got; opts.onSample?.(); }); opts.onReady?.({ok: true, error: ''}); })();
    }
    return api;
  }
  // Puts code in a sealed frame inside host: sandbox allow-scripts (no same origin), the frame's
  // own policy with no network, pointer-events none. onReport(samples or null) gets its helper's
  // brightness reports (numbers only). Returns: the iframe.
  function sealedFrame(host, lang, code, still, onReport){
    const f = document.createElement('iframe'); f.setAttribute('sandbox', 'allow-scripts'); f.setAttribute('aria-hidden', 'true'); f.tabIndex = -1;
    f.setAttribute('referrerpolicy', 'no-referrer'); f.title = T('Background'); f.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;border:0;pointer-events:none;background:transparent';
    f.addEventListener('load', () => { try { f.contentWindow.postMessage({type: 'run', kind: lang === 'js' ? 'js' : 'html', code: String(code || '')}, '*');
      if (still) setTimeout(() => { try { f.contentWindow.postMessage({type: 'pause', paused: true}, '*'); } catch (_) {} }, 400); } catch (_) {} }, {once: true});
    f.src = FRAME_URL; host.append(f);
    if (onReport && reporters && f.contentWindow) reporters.set(f.contentWindow, onReport);
    return f;
  }

  // ---------------------------------------------------------------- the page's background
  const css = `
.haskap-backdrop{position:fixed;inset:0;z-index:0;overflow:hidden;pointer-events:none;isolation:isolate;contain:strict}
.haskap-backdrop[hidden]{display:none}.haskap-backdrop~.app,.haskap-backdrop~.demo-banner{position:relative;z-index:1}
.haskap-backdrop canvas,.haskap-backdrop iframe,.haskap-backdrop video,.haskap-backdrop img{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;border:0}
.haskap-backdrop>[data-only]{display:none}
.haskap-backdrop[data-renderer=shader]>[data-only~=shader],.haskap-backdrop[data-renderer=image]>[data-only~=image],.haskap-backdrop[data-renderer=video]>[data-only~=video],.haskap-backdrop[data-renderer=code]>[data-only~=code]{display:block}
.haskap-backdrop video,.haskap-backdrop img{object-fit:cover}
.haskap-backdrop-picture canvas{transform:scale(var(--ab-zoom,1))}
.haskap-backdrop-dim{position:absolute;inset:0;background:var(--ab-base,var(--bg));opacity:var(--ab-dim,0)}
${CALM_CSS}
@media(forced-colors:active){.haskap-backdrop{display:none!important}}
@media(prefers-reduced-transparency:reduce){.haskap-backdrop:not([data-renderer=image]):not([data-renderer=video]){display:none!important}}
`;
  function scene(layer){
    const part = (tag, cls, only) => { const node = document.createElement(tag); node.className = cls; if (only) node.setAttribute('data-only', only); return node; };
    const canvas = part('canvas', 'haskap-backdrop-shader', 'shader'); canvas.setAttribute('aria-hidden', 'true');
    const picture = part('div', 'haskap-backdrop-picture', 'image'), photo = document.createElement('canvas'); photo.setAttribute('aria-hidden', 'true'); picture.append(photo);
    const video = part('div', 'haskap-backdrop-media', 'video'), code = part('div', 'haskap-backdrop-code', 'code');
    const dim = part('div', 'haskap-backdrop-dim', 'image video'), calm = part('div', 'haskap-calm'); calm.hidden = true;
    // Two marks the looks are read from: each look's text colour as the theme sets it.
    const probes = {light: part('i', 'haskap-backdrop-probe'), dark: part('i', 'haskap-backdrop-probe')};
    probes.light.setAttribute('data-tone', 'light'); probes.dark.setAttribute('data-tone', 'dark'); probes.light.hidden = probes.dark.hidden = true;
    layer.append(canvas, picture, video, code, dim, calm, probes.light, probes.dark);
    return {canvas, photo, video, code, calm, probes};
  }
  function mount(container = document.body){
    if (instance) instance.destroy();
    ensureCSS();
    const layer = document.createElement('div'); layer.className = 'haskap-backdrop'; layer.setAttribute('aria-hidden', 'true'); layer.setAttribute('inert', '');
    const {canvas, photo, video, code, calm, probes} = scene(layer); container.prepend(layer);
    const media = query => typeof window.matchMedia === 'function' ? window.matchMedia(query) : {matches: false};
    const reduced = media('(prefers-reduced-motion: reduce)'), transparency = media('(prefers-reduced-transparency: reduce)'), forced = media('(forced-colors: active)');
    let view = null, failed = false, failureReason = '', inView = true, destroyed = false, observer = null, state = rendererState(prefs), shown = '', error = '';
    let frameMs = 0, heavy = false, samples = null, sampleTimer = 0, toneTimer = 0, drawnIn = null;
    // Returns: the page's theme colours, read once after each refresh, and only where something is drawn in them.
    const colors = () => drawnIn || (drawnIn = themeColors());
    // The areas' looks now (by the area's class), the lowest contrast text reaches, and what the
    // page's own look would reach; what a sealed frame last reported; the areas given a look.
    let tones = {}, contrastNow = Infinity, plainNow = Infinity, reported = null; const toned = new Set();
    // What is loaded: one's own shader or code (by item), a picture or video (by key).
    let src = {key: '', rec: null, loading: false}, file = {key: '', blob: null, image: null, loading: false, drawn: ''};
    let frame = null, mediaNode = null, mediaURL = '';
    const shaderSource = () => READY[prefs.effect] ? READY[prefs.effect].source : prefs.effect === 'shader' && src.rec ? src.rec.source : '';
    function release(){ if (view) view.dispose(); view = null; shown = ''; }
    function loadSource(){
      const key = prefs.effect === 'shader' || prefs.effect === 'code' ? prefs.item : '';
      if (key === src.key && (src.loading || src.rec || !key)) return;
      src = {key, rec: null, loading: !!key}; if (!key) return;
      itemOf(key).then(rec => { if (destroyed || src.key !== key) return; src.rec = rec && (rec.kind === 'shader' || rec.kind === 'code') ? rec : null; src.loading = false; refresh(); });
    }
    function loadFile(){
      const key = prefs.effect === 'image' || prefs.effect === 'video' ? prefs.image : '';
      if (key === file.key && (file.loading || file.blob || !key)) return;
      file = {key, blob: null, image: null, loading: !!key, drawn: ''}; if (!key) return;
      (async () => { let blob = cache.get(key); if (!blob) { blob = await images.get(key); if (blob) cache.set(key, blob); }
        let image = null; if (blob && prefs.effect === 'image') { try { image = await decode(blob); } catch (_) { image = null; } }
        if (destroyed || file.key !== key) return; file.blob = blob; file.image = image; file.loading = false; refresh(); })();
    }
    // Draws the picture to cover the window, blurred as asked (on the canvas, once per change).
    function paintPicture(){
      const image = file.image; if (!image) return;
      const w = Math.max(1, window.innerWidth || 1), h = Math.max(1, window.innerHeight || 1), r = Math.min(window.devicePixelRatio || 1, 2);
      const signature = [file.key, w, h, r, prefs.blur].join(':'); if (file.drawn === signature) return; file.drawn = signature;
      photo.width = Math.round(w * r); photo.height = Math.round(h * r);
      const ctx = photo.getContext && photo.getContext('2d'); if (!ctx) return;
      const iw = image.width, ih = image.height, scale = Math.max(photo.width / iw, photo.height / ih), dw = iw * scale, dh = ih * scale, dx = (photo.width - dw) / 2, dy = (photo.height - dh) / 2;
      const blur = prefs.blur * r;
      if (blur && 'filter' in ctx) { ctx.filter = 'blur(' + blur + 'px)'; ctx.drawImage(image, dx, dy, dw, dh); ctx.filter = 'none'; }
      else if (blur) { const f = Math.max(1, blur / 2), tmp = document.createElement('canvas'); tmp.width = Math.max(1, Math.round(photo.width / f)); tmp.height = Math.max(1, Math.round(photo.height / f));
        const t = tmp.getContext('2d'); t.imageSmoothingQuality = 'high'; t.drawImage(image, dx / f, dy / f, dw / f, dh / f); ctx.imageSmoothingQuality = 'high'; ctx.drawImage(tmp, 0, 0, photo.width, photo.height); }
      else ctx.drawImage(image, dx, dy, dw, dh);
      layer.style.setProperty('--ab-zoom', blur ? String(1 + Math.min(0.08, prefs.blur / 300)) : '1');
      samples = sampleMedia(photo);
    }
    const aspect = () => (window.innerWidth || 1) / (window.innerHeight || 1);
    // The video or GIF: played muted and looped, blurred as asked; still when it should not move.
    function paintVideo(animate){
      if (!file.blob) return;
      const sig = file.key;
      if (!mediaNode || mediaNode.dataset.key !== sig) {
        video.replaceChildren(); if (mediaURL) URL.revokeObjectURL(mediaURL); mediaURL = URL.createObjectURL(file.blob);
        const asImage = playsAsImage(file.blob.type);
        mediaNode = document.createElement(asImage ? 'img' : 'video'); mediaNode.dataset.key = sig; mediaNode.alt = '';
        if (!asImage) { mediaNode.muted = true; mediaNode.loop = true; mediaNode.playsInline = true; mediaNode.addEventListener('loadeddata', () => { samples = sampleMedia(mediaNode, aspect()); paintTones(); }); }
        else mediaNode.addEventListener('load', () => { samples = sampleMedia(mediaNode, aspect()); paintTones(); });
        mediaNode.src = mediaURL; video.append(mediaNode);
      }
      mediaNode.style.filter = prefs.blur ? 'blur(' + prefs.blur + 'px)' : 'none'; mediaNode.style.transform = prefs.blur ? 'scale(1.06)' : 'none';
      if (mediaNode.tagName === 'VIDEO') { if (animate) mediaNode.play?.().catch?.(() => {}); else mediaNode.pause?.(); }
      else {
        // A GIF cannot be held: a still copy is drawn over it and the moving one hidden.
        let still = video.querySelector('canvas');
        if (!animate) { if (!still && mediaNode.complete && mediaNode.naturalWidth) { still = document.createElement('canvas'); still.width = mediaNode.naturalWidth; still.height = mediaNode.naturalHeight;
          still.style.cssText = 'object-fit:cover'; try { still.getContext('2d').drawImage(mediaNode, 0, 0); } catch (_) {} still.style.filter = mediaNode.style.filter; video.append(still); }
          mediaNode.style.visibility = still ? 'hidden' : 'visible'; }
        else { still?.remove(); mediaNode.style.visibility = 'visible'; }
      }
    }
    function dropVideo(){ if (mediaNode) { mediaNode.pause?.(); video.replaceChildren(); mediaNode = null; } if (mediaURL) { URL.revokeObjectURL(mediaURL); mediaURL = ''; } }
    function paintCode(animate){
      if (!src.rec) return;
      const sig = src.rec.id + ':' + src.rec.size;
      if (!frame || frame.dataset.sig !== sig) { code.replaceChildren(); reported = null; const mine = frame = sealedFrame(code, src.rec.lang, src.rec.source, !animate, got => { if (frame !== mine) return; reported = got; paintTones(); }); frame.dataset.sig = sig; }
      else try { frame.contentWindow.postMessage({type: 'pause', paused: !animate}, '*'); } catch (_) {}
    }
    function dropCode(){ if (frame) { code.replaceChildren(); frame = null; } reported = null; }
    // The page's main areas: the sidebar, each part of the main column (the top bar, the
    // conversation, the composer...) and a pop-up that is see-through, so sits over the background.
    function pageAreas(w, h){
      if (typeof document.querySelectorAll !== 'function') return [];
      const all = sel => { try { return [...document.querySelectorAll(sel)]; } catch (_) { return []; } };
      const seeThrough = n => { try { const m = getComputedStyle(n).backgroundColor.match(/rgba\([^)]*,\s*([\d.]+)\)/); return !!m && Number(m[1]) < 0.85; } catch (_) { return false; } };
      return [...all('.app > .side'), ...all('.app > .main > *'), ...all('.modal > .sheet').filter(seeThrough)]
        .map(node => ({node, rect: node.getBoundingClientRect()}))
        .filter(({rect: r}) => r.width > 0 && r.height > 0 && r.right > 0 && r.bottom > 0 && r.left < w && r.top < h);
    }
    // Returns: each look's text colour ({light, dark}) as the theme sets it.
    function lookInks(){
      const out = {light: '#222A29', dark: '#ECEFF1'};
      try { for (const t of ['light', 'dark']) out[t] = cssColor(getComputedStyle(probes[t]).getPropertyValue('--ink'), out[t]); } catch (_) {}
      return out;
    }
    const pageScheme = () => { try { const m = window.HaskapAppearance?.mode?.(); if (m === 'light' || m === 'dark') return m; } catch (_) {} return lumOf(rgbOf(colors().bg)) < 0.2 ? 'dark' : 'light'; };
    // What the areas are looked at against: the samples as shown (a picture dimmed as asked),
    // or what a sealed frame reported.
    function behind(){
      if (state.renderer === 'code') return reported;
      return state.renderer === 'image' ? dimmed(samples, colors().bg, prefs.dim / 100) : samples;
    }
    // The look the page around its areas is given (on the body, so a pop-up, a menu or the phone's
    // sidebar opening has it at once): the one most of the page's areas have, by size, when that
    // is not the page's own; none otherwise. The body keeps the page's own colour under the
    // background.
    let pageTone = null;
    function setPageTone(t){
      if (t === pageTone || !document.body) return; pageTone = t;
      try { if (t) { document.body.setAttribute('data-tone', t); document.body.style.backgroundColor = colors().bg; }
        else { document.body.removeAttribute('data-tone'); document.body.style.backgroundColor = ''; } } catch (_) {}
    }
    function mostOf(areas, got, scheme){
      const size = {light: 0, dark: 0};
      areas.forEach((a, i) => { if (!(a.node.classList && a.node.classList.contains('sheet')) && size[got.tones[i]] !== undefined) size[got.tones[i]] += a.rect.width * a.rect.height; });
      if (!size.light && !size.dark) return pageTone;
      const most = size.dark > size.light ? 'dark' : 'light';
      return most === scheme ? null : most;
    }
    function clearTones(){ for (const n of toned) { try { n.removeAttribute('data-tone'); } catch (_) {} } toned.clear(); setPageTone(null); tones = {}; contrastNow = plainNow = Infinity; }
    // Gives each area its look and places the calm behind the conversation.
    function paintTones(){
      if (destroyed) return;
      if (!state.visible) { clearTones(); calm.hidden = true; return; }
      const w = window.innerWidth || 1, h = window.innerHeight || 1, areas = pageAreas(w, h);
      const scheme = pageScheme(), args = {samples: behind(), w, h, base: colors().bg, inks: lookInks(), scheme, top: document.body, under: pageTone,
        fallback: state.renderer === 'code' ? 'dark' : '', match: prefs.match, paint: node => toned.add(node)};
      let got = applyTones(areas, args);
      const most = prefs.match === false ? null : mostOf(areas, got, scheme);
      if (most !== pageTone) { setPageTone(most); got = applyTones(areas, {...args, under: most}); }
      // An area gone from the page gives up its look. One hidden for now (the phone's sidebar
      // while it is closed) keeps a look that differs from the page around it, so it opens in
      // the look it had, not a flash of the other; with matching off it gives it up too.
      const now = new Set(areas.map(a => a.node));
      for (const n of [...toned]) if (!now.has(n) && (!n.isConnected || prefs.match === false || n.getAttribute('data-tone') === (pageTone || scheme))) { try { n.removeAttribute('data-tone'); } catch (_) {} toned.delete(n); }
      tones = {}; areas.forEach((a, i) => { tones[String(a.node.classList?.[0] || a.node.id || 'area')] = got.tones[i]; });
      contrastNow = got.contrast; plainNow = got.plain;
      if (!prefs.calm) { calm.hidden = true; return; }
      const thread = document.querySelector?.('#thread'), chat = document.querySelector?.('.app > .main > .chat');
      const t = thread && thread.getBoundingClientRect ? thread.getBoundingClientRect() : null, c = chat && chat.getBoundingClientRect ? chat.getBoundingClientRect() : null;
      placeCalm(calm, c ? {left: t && t.width > 40 ? t.left : c.left, right: t && t.width > 40 ? t.right : c.right, top: c.top, bottom: c.bottom} : null);
    }
    function measureAndSample(){
      if (!view || destroyed || !state.visible) return;
      if (!frameMs) { frameMs = Math.round(view.measure(6) * 10) / 10; heavy = frameMs > 14; }
      samples = view.sample(view.time()); paintTones();
    }
    function refresh(){
      if (destroyed) return;
      drawnIn = null; loadSource(); loadFile();
      const env = {hidden: document.hidden, inView, reducedMotion: reduced.matches, reducedTransparency: transparency.matches, forcedColors: forced.matches, webgl: !failed,
        source: !!src.rec, media: prefs.effect === 'image' ? !!file.image : !!file.blob};
      state = rendererState(prefs, env);
      layer.hidden = !state.visible; layer.dataset.animate = String(state.animate); layer.dataset.renderer = state.renderer;
      layer.style.setProperty('--ab-dim', prefs.effect === 'image' ? String(prefs.dim / 100) : '0');
      // The dim is the page's own colour, whatever look the page around the areas has been given.
      if (state.visible) layer.style.setProperty('--ab-base', colors().bg); if (pageTone && document.body) document.body.style.backgroundColor = colors().bg;
      // Shaders: built once per source, drawn with the latest settings, moving or still.
      const wanted = state.visible && state.renderer === 'shader' ? shaderSource() : '';
      // A lost context keeps its view (it is drawn again when the context comes back).
      if (!wanted && view) { if ((!state.enabled || kindOf(prefs.effect) !== 'shader') && !(failureReason === 'webgl-context-lost' && kindOf(prefs.effect) === 'shader')) release(); else view.stop(); }
      if (wanted) {
        if (!view) { view = shaderView(canvas, {theme: colors, scale: prefs.scale, fps: prefs.fps, maxSide: 1600, onLost: () => { failed = true; failureReason = 'webgl-context-lost'; refresh(); },
          onRestored: () => { failed = false; failureReason = ''; refresh(); }});
          if (!view) { failed = true; failureReason = 'webgl-unavailable'; return refresh(); } }
        view.setOptions({scale: prefs.scale, fps: prefs.fps}); view.setValues(prefs.values);
        if (shown !== wanted) {
          shown = wanted; frameMs = 0; heavy = false; error = '';
          view.setSource(wanted).then(r => { if (destroyed || shown !== wanted) return; error = r.ok ? '' : r.error; if (!r.ok) { layer.hidden = true; return; } go(); setTimeout(measureAndSample, 600); });
        } else go();
      }
      function go(){ if (!view || destroyed) return; if (state.animate) view.start(); else view.still(); }
      if (state.visible && state.renderer === 'image') paintPicture();
      if (state.visible && state.renderer === 'video') paintVideo(state.animate); else if (state.renderer !== 'video') dropVideo();
      if (state.visible && state.renderer === 'code') paintCode(state.animate); else if (state.renderer !== 'code') dropCode(); else if (frame) try { frame.contentWindow.postMessage({type: 'pause', paused: true}, '*'); } catch (_) {}
      if (state.renderer === 'off' || state.renderer === 'code') samples = null;
      if (sampleTimer) { clearInterval(sampleTimer); sampleTimer = 0; }
      if (toneTimer) { clearInterval(toneTimer); toneTimer = 0; }
      // The background is sampled again every four seconds while it moves; the areas are looked
      // at every two (the page's parts come and go), both cheap: a 12 by 8 grid.
      if (state.animate && state.renderer === 'shader') sampleTimer = setInterval(measureAndSample, 4000);
      if (state.animate && state.renderer === 'video') sampleTimer = setInterval(() => { if (mediaNode) { samples = sampleMedia(mediaNode, aspect()); paintTones(); } }, 4000);
      if (state.visible) toneTimer = setInterval(paintTones, 2000);
      layer.dataset.fallback = kindOf(prefs.effect) === 'shader' && failed ? failureReason : '';
      paintTones();
    }
    const onResize = () => refresh();
    const bindings = [];
    for (const [target, event, fn] of [[document, 'visibilitychange', refresh], [window, 'resize', onResize], [reduced, 'change', refresh], [transparency, 'change', refresh], [forced, 'change', refresh], [document, 'haskap-appearance', refresh], [media('(prefers-color-scheme: dark)'), 'change', refresh]]) {
      if (target.addEventListener) { target.addEventListener(event, fn); bindings.push(() => target.removeEventListener(event, fn)); }
      else if (target.addListener) { target.addListener(fn); bindings.push(() => target.removeListener(fn)); }
    }
    if (typeof window.IntersectionObserver === 'function') {
      observer = new window.IntersectionObserver(entries => { inView = entries[0]?.isIntersecting !== false; refresh(); });
      // Observe the stable workspace, never the layer hidden when None: observing that layer
      // traps it offscreen and prevents later activation.
      observer.observe(container);
    }
    const round = n => Number.isFinite(n) ? Math.round(n * 100) / 100 : null;
    const api = {refresh, destroy(){ if (destroyed) return; destroyed = true; release(); dropVideo(); dropCode(); clearTones(); if (sampleTimer) clearInterval(sampleTimer); if (toneTimer) clearInterval(toneTimer); bindings.forEach(fn => fn()); if (observer) observer.disconnect(); layer.remove(); if (instance === api) instance = null; },
      // tones: each area's look by its class; contrast: the lowest contrast text reaches over the
      // background now; plain: what the theme's own look would reach (null: nothing read yet).
      state: () => ({...state, picture: !!file.image, media: !!file.blob, source: !!src.rec, loading: file.loading || src.loading, frameMs, heavy, error, fallback: layer.dataset.fallback || '',
        tones: {...tones}, contrast: round(contrastNow), plain: round(plainNow), reported: !!reported, calm: !calm.hidden}),
      forget(key){ if (file.key === key) { file = {key: '', blob: null, image: null, loading: false, drawn: ''}; dropVideo(); refresh(); } },
      forgetItem(id){ if (src.key === id) { src = {key: '', rec: null, loading: false}; shown = ''; dropCode(); refresh(); } }};
    instance = api; refresh(); return api;
  }
  // The styles the background needs.
  function ensureCSS(){ if (!document.getElementById('haskap-backdrop-css')) { const style = document.createElement('style'); style.id = 'haskap-backdrop-css'; style.textContent = css; document.head.append(style); } }
  window.HaskapBackdrop = Object.freeze({get: () => copy(prefs), apply, reset, validate, rendererState, mount, subscribe, images: Object.freeze(images), yours: Object.freeze(yours), prepareImage, fileKind,
    effects: () => [...EFFECTS], ready: () => Object.entries(READY).map(([id, r]) => ({id, ...r})), readySource: id => READY[id]?.source || '', params, colorOf, themeColors, themeKeys: () => [...THEME_KEYS],
    plainError, prepare, shaderView, testRender, preview, sealedFrame, loadNoise, cleanValues,
    cellsIn, lowContrast, toneFor, applyTones, readReport, placeCalm, contrast: (a, b) => ratio(rgbOf(cssColor(a, '#000000')), rgbOf(cssColor(b, '#FFFFFF'))),
    state: () => instance ? instance.state() : null, limits: Object.freeze({side: LIMIT_SIDE, bytes: LIMIT_BYTES, types: [...TYPES], video: [...VIDEO_TYPES], warn: {...WARN}})});
  // The module is assembled after the body. Mount once at startup so a saved background appears
  // on Home without opening Settings; None (the default) draws nothing.
  if (document.body) mount(document.body);
})();
