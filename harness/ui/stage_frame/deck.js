// harness/ui/stage_frame/deck.js
// Purpose: The deck frame: renders the Markdown outline the page posts with reveal.js and its Markdown plugin (one section per slide, "Note:" lines as speaker notes, "[[embed plan]]" and the like as the item the page describes: a simple diagram, or the pictures the page made of the real card or the plan's graph), pages it, and tells the page which slide shows and where its title and pictures are.
// Used by: harness/ui/stage_frame/deck.html; harness/ui/page/voice_call.js and new_planner.js talk
//   to it by messages.
//
// Messages from the page (only its own window is listened to):
//   {type: 'deck', markdown, slide, vars, embeds}  present it from slide (1-based) in the theme's
//       colours (vars: --hk-* values); embeds: {plan: {steps: [{n, entry, does}]}, change:
//       {files: [{path, added, removed}]}, run: {title, state}, pictures: {"plan card" | "change
//       card" | "run card": {png (a Blob, image/png), w, h, alt}, "plan graph": {svg (its text),
//       w, h, alt}}}
//   {type: 'goto', slide}; {type: 'theme', vars} (the theme changed)
// Messages to the page: {type: 'ready'}; {type: 'slide', slide, total, moved, title, pics} when
// the slide shown changes (moved: by the person's keys and arrows here, not by the page) or is
// laid out again:
// title the box of its heading, pics [{kind, form, x, y, w, h}] the box of each picture on it,
// in this frame's pixels.
//
// The pictures are made by the page and shown here as images from this frame's own blob:
// addresses: a card's picture as the PNG it is; the graph's SVG first cleaned (only drawing
// elements, no script, no event handler, no link or reference outside itself). An image fetches
// nothing, and this frame has no network and no access to the page (stage_view.POLICY).
(function () {
  'use strict';
  let deck = null, embeds = {}, pics = {}, urls = [], asked = 0;
  const post = m => window.parent.postMessage(m, '*');
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const SVGNS = 'http://www.w3.org/2000/svg';
  // The SVG elements a picture keeps: drawing only (no script, foreignObject, a, image, animate or set).
  const DRAW = new Set(['svg', 'g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'text', 'tspan',
    'title', 'desc', 'defs', 'marker', 'style', 'clipPath', 'linearGradient', 'radialGradient', 'stop', 'pattern', 'mask', 'symbol', 'use']);
  // Whether every url(...) in css names a part of the picture itself (#id) or a font inlined in it.
  const ownUrls = css => [...String(css).matchAll(/url\(\s*(['"]?)([^'")]*)\1\s*\)/gi)].every(m => /^#[\w.:-]+$/.test(m[2]) || /^data:font\/[\w.+-]+;base64,[A-Za-z0-9+/=]+$/.test(m[2]));

  // Returns: the text of SVG text cleaned (see the header), or '' when it is not an SVG picture.
  function cleanSvg(text) {
    const doc = new DOMParser().parseFromString(String(text || ''), 'image/svg+xml');
    const root = doc.documentElement;
    if (!root || root.namespaceURI !== SVGNS || root.localName !== 'svg' || doc.getElementsByTagName('parsererror').length) return '';
    const clean = el => {
      for (const a of [...el.attributes]) {
        const n = a.name.toLowerCase(), v = a.value;
        if (n.startsWith('on') || ((n === 'href' || n === 'xlink:href') && !/^#[\w.:-]+$/.test(v)) || (/url\(/i.test(v) && !ownUrls(v)) || /javascript:/i.test(v)) el.removeAttribute(a.name);
      }
      if (el.localName === 'style') {
        // No @import; any other address but its own parts and inlined fonts left out.
        el.textContent = String(el.textContent || '').replace(/@import[^;]*;?/gi, '')
          .replace(/url\(\s*(['"]?)([^'")]*)\1\s*\)/gi, (m, q, u) => (ownUrls(m) ? m : 'none'));
      }
      for (const c of [...el.children]) { if (c.namespaceURI !== SVGNS || !DRAW.has(c.localName)) c.remove(); else clean(c); }
    };
    clean(root);
    return new XMLSerializer().serializeToString(root);
  }

  // Returns: this frame's own address of picture p (made once per deck), or '' for none.
  function picUrl(p) {
    if (!p || typeof p !== 'object') return '';
    if (p.url) return p.url;
    let blob = null;
    if (typeof p.svg === 'string') { const svg = cleanSvg(p.svg); if (svg) blob = new Blob([svg], {type: 'image/svg+xml'}); }
    else if (p.png instanceof Blob && p.png.type === 'image/png') blob = p.png;
    if (!blob) return '';
    p.url = URL.createObjectURL(blob); urls.push(p.url);
    return p.url;
  }

  // Returns: the element an embed mark stands for: the picture of the real card or graph (form
  //   "card" or "graph") when the page made it, else the simple diagram drawn from what the page
  //   described.
  function embed(kind, form) {
    const p = form ? pics[kind + ' ' + form] : null, url = picUrl(p);
    if (url && Number(p.w) > 0 && Number(p.h) > 0) {
      const img = mk('img', 'hk-pic'); img.dataset.embed = kind; img.dataset.form = form;
      img.alt = String(p.alt || ''); img.width = Number(p.w); img.height = Number(p.h); img.decoding = 'async';
      img.addEventListener('load', () => { if (deck && deck.getCurrentSlide() && deck.getCurrentSlide().contains(img)) tell(); });
      img.src = url;
      return img;
    }
    const box = mk('div', 'hk-embed'); box.dataset.embed = kind;
    if (kind === 'plan') {
      const steps = (embeds.plan && embeds.plan.steps) || [];
      steps.forEach((s, i) => { if (i) box.append(mk('span', 'a', '→')); const n = mk('div', 'n'); n.append(mk('b', null, s.entry), mk('span', null, s.does || '')); box.append(n); });
      if (!steps.length) box.append(mk('span', 'f', 'No plan yet.'));
    } else if (kind === 'change') {
      for (const f of (embeds.change && embeds.change.files) || []) { const r = mk('div', 'f'); r.append(mk('b', null, f.path), document.createTextNode(' +' + f.added + ' −' + f.removed)); box.append(r); }
      if (!box.children.length) box.append(mk('span', 'f', 'No change yet.'));
    } else if (kind === 'run') {
      const r = embeds.run || {}; box.append(mk('span', 'f', (r.title || 'The run') + (r.state ? ': ' + r.state : '')));
    }
    return box;
  }

  // Tells the page which slide shows, where its title is in this frame (so Haskap's ink on
  // "region:title" lands on it) and where each picture on it is (so ink on a step or a line of a
  // card lands on it there).
  // moved: the person paged here (its keys or arrows), not the page.
  function tell(moved) {
    const cur = deck.getCurrentSlide(), h = cur && cur.querySelector('h1,h2,h3');
    const r = h ? h.getBoundingClientRect() : null;
    const shown = cur ? [...cur.querySelectorAll('img.hk-pic')].map(img => { const b = img.getBoundingClientRect();
      return {kind: img.dataset.embed, form: img.dataset.form, x: b.left, y: b.top, w: b.width, h: b.height}; }).filter(b => b.w > 0 && b.h > 0) : [];
    post({type: 'slide', slide: deck.getIndices().h + 1, total: deck.getTotalSlides(), moved: !!moved,
          title: r ? {x: r.left, y: r.top, w: Math.min(r.width, window.innerWidth - r.left), h: r.height} : null, pics: shown});
  }

  // Sets the theme's colours (only --hk-* values that are colours, numbers or font names).
  function setVars(vars) {
    for (const [k, v] of Object.entries(vars || {})) if (/^--hk-[a-z-]+$/.test(k) && /^[#\w(),.%"'\s-]{1,120}$/.test(String(v))) document.documentElement.style.setProperty(k, v);
  }

  async function present(m) {
    setVars(m.vars);
    embeds = m.embeds && typeof m.embeds === 'object' ? m.embeds : {};
    for (const u of urls) URL.revokeObjectURL(u);
    urls = [];
    pics = embeds.pictures && typeof embeds.pictures === 'object' ? embeds.pictures : {};
    const slides = document.getElementById('slides');
    if (deck) { try { deck.destroy(); } catch (e) { /* gone */ } deck = null; }
    slides.textContent = '';
    const sec = document.createElement('section');
    sec.setAttribute('data-markdown', ''); sec.setAttribute('data-separator', '^\\n---\\n$');
    sec.setAttribute('data-separator-notes', '^Note:');
    const t = document.createElement('textarea'); t.setAttribute('data-template', '');
    t.textContent = String(m.markdown || ''); sec.append(t); slides.append(sec);
    deck = new window.Reveal(document.querySelector('.reveal'), {embedded: true, hash: false, history: false,
      controls: true, progress: true, keyboard: true, center: false, transition: 'none', overview: false,
      width: 960, height: 600, margin: 0.06, plugins: [window.RevealMarkdown]});
    await deck.initialize();
    // Each embed mark (a paragraph of its own) becomes what it stands for.
    for (const p of document.querySelectorAll('.slides p')) {
      const k = /^\s*\[\[\s*embed\s+(plan|change|run)(?:\s+(card|graph))?\s*\]\]\s*$/i.exec(p.textContent || '');
      if (k) p.replaceWith(embed(k[1].toLowerCase(), (k[2] || '').toLowerCase()));
    }
    // A slide the page did not ask for was paged to by the person here.
    deck.on('slidechanged', () => { const own = deck.getIndices().h + 1 !== asked; asked = 0; setTimeout(() => tell(own), 60); });
    // Laid out again at another size: the title and pictures moved with it.
    deck.on('resize', () => setTimeout(() => tell(false), 30));
    asked = Math.max(1, Number(m.slide) || 1);
    deck.slide(asked - 1);
    deck.layout();
    setTimeout(() => tell(false), 60);
  }

  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
    const m = e.data;
    if (m.type === 'deck') present(m).catch(err => post({type: 'error', error: String(err && err.message || err)}));
    else if (m.type === 'goto' && deck) { asked = Math.max(1, Number(m.slide) || 1); deck.slide(asked - 1); }
    else if (m.type === 'theme') setVars(m.vars);
  });
  post({type: 'ready'});
})();
