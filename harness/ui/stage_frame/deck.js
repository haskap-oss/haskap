// harness/ui/stage_frame/deck.js
// Purpose: The deck frame: renders the Markdown outline the page posts with reveal.js and its Markdown plugin (one section per slide, "Note:" lines as speaker notes, "[[embed plan]]" and the like as the item the page describes), pages it, and tells the page which slide shows.
// Used by: harness/ui/stage_frame/deck.html; harness/ui/page/voice_call.js and new_planner.js talk
//   to it by messages.
//
// Messages from the page (only its own window is listened to):
//   {type: 'deck', markdown, slide, vars, embeds}  present it from slide (1-based) in the theme's
//       colours (vars: --hk-* values); embeds: {plan: {steps: [{n, entry, does}]}, change:
//       {files: [{path, added, removed}]}, run: {title, state}}
//   {type: 'goto', slide}; {type: 'theme', vars} (the theme changed)
// Messages to the page: {type: 'ready'}; {type: 'slide', slide, total} when the slide shown
// changes (by the page or by the person's keys and arrows here).
(function () {
  'use strict';
  let deck = null, embeds = {};
  const post = m => window.parent.postMessage(m, '*');
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  // Returns: the element an embed mark stands for, drawn from what the page described.
  function embed(kind) {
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

  // Tells the page which slide shows, and where its title is in this frame (so Haskap's ink on
  // "region:title" lands on it).
  function tell() {
    const cur = deck.getCurrentSlide(), h = cur && cur.querySelector('h1,h2,h3');
    const r = h ? h.getBoundingClientRect() : null;
    post({type: 'slide', slide: deck.getIndices().h + 1, total: deck.getTotalSlides(),
          title: r ? {x: r.left, y: r.top, w: Math.min(r.width, window.innerWidth - r.left), h: r.height} : null});
  }

  // Sets the theme's colours (only --hk-* values that are colours, numbers or font names).
  function setVars(vars) {
    for (const [k, v] of Object.entries(vars || {})) if (/^--hk-[a-z-]+$/.test(k) && /^[#\w(),.%"'\s-]{1,120}$/.test(String(v))) document.documentElement.style.setProperty(k, v);
  }

  async function present(m) {
    setVars(m.vars);
    embeds = m.embeds && typeof m.embeds === 'object' ? m.embeds : {};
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
      const k = /^\s*\[\[\s*embed\s+(plan|change|run)\s*\]\]\s*$/i.exec(p.textContent || '');
      if (k) p.replaceWith(embed(k[1].toLowerCase()));
    }
    deck.on('slidechanged', () => setTimeout(tell, 60));
    deck.slide(Math.max(0, (Number(m.slide) || 1) - 1));
    deck.layout();
    setTimeout(tell, 60);
  }

  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
    const m = e.data;
    if (m.type === 'deck') present(m).catch(err => post({type: 'error', error: String(err && err.message || err)}));
    else if (m.type === 'goto' && deck) deck.slide(Math.max(0, (Number(m.slide) || 1) - 1));
    else if (m.type === 'theme') setVars(m.vars);
  });
  post({type: 'ready'});
})();
