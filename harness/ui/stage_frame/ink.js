// harness/ui/stage_frame/ink.js
// Purpose: The ink layer's frame: Excalidraw on a transparent canvas, showing the ink of what the stage shows, adding the shapes the page laid out for Haskap's anchors, moving ink where the page lays it out again, letting the person draw, and telling the page what changed (with a picture of it).
// Used by: harness/ui/stage_frame/ink.html; harness/ui/page/voice_call.js talks to it by messages.
//
// Messages from the page (only its own window is listened to):
//   {type: 'theme', dark, vars}             Excalidraw's light or dark look and the theme's colours
//   {type: 'scene', key, elements, gen}     show ink layer key (its elements; [] for none)
//   {type: 'place', key, elements, gen}     the page laid these elements out again (what it is on
//                                           moved or reflowed): each replaces the one of its id;
//                                           the rest (a stroke being drawn) stays
//   {type: 'add', key, skeletons, anc, member}  add shapes (Excalidraw element skeletons, each with
//                                           its id) to layer key; anc: {id: where it sits on its
//                                           anchor}, kept in each element's customData
//   {type: 'clear', key, member}            remove member's ink from layer key
//   {type: 'mode', draw, color}             the person draws (Excalidraw's tools shown) or not
// Messages to the page: {type: 'ready'}; {type: 'changed', key, elements, png, gen} after a
// change (at most every CHANGED_MS), png a picture of the layer (data: address, PNG), gen the
// last scene or layout from the page it had then.
//
// Coordinates are the page's: the layer's pixels from its top left, never scrolled or zoomed. The
// page keeps each element's place relative to its anchor (customData.anc) and lays it out.
(function () {
  'use strict';
  const CHANGED_MS = 700;
  const X = window.ExcalidrawLib, R = window.React;
  let api = null, key = '', dark = false, drawing = false, color = '#c2410c', quiet = 0, timer = 0, gen = 0;
  const root = window.ReactDOM.createRoot(document.getElementById('ink'));
  const post = m => window.parent.postMessage(m, '*');

  function render() {
    root.render(R.createElement(X.Excalidraw, {
      excalidrawAPI: a => { if (!api) { api = a; post({type: 'ready'}); } },
      initialData: {appState: {viewBackgroundColor: 'transparent', currentItemStrokeColor: color,
        currentItemRoughness: 1, zenModeEnabled: true}},
      theme: dark ? 'dark' : 'light', viewModeEnabled: !drawing, zenModeEnabled: !drawing,
      gridModeEnabled: false, detectScroll: false, handleKeyboardGlobally: false,
      UIOptions: {canvasActions: {changeViewBackgroundColor: false, clearCanvas: false, export: false,
        loadScene: false, saveAsImage: false, saveToActiveFile: false, toggleTheme: false}, tools: {image: false}},
      onChange: () => { if (!quiet) changed(); },
    }));
  }

  // Tells the page the layer changed (its elements, and a picture), at most every CHANGED_MS.
  function changed() {
    if (!api || !key) return;
    clearTimeout(timer);
    const k = key;
    timer = setTimeout(async () => {
      if (k !== key) return;
      const elements = api.getSceneElements().filter(e => !e.isDeleted), g = gen;
      let png = '';
      if (elements.length) {
        try {
          const blob = await X.exportToBlob({elements, files: null, mimeType: 'image/png', exportPadding: 12,
            appState: {exportBackground: true, viewBackgroundColor: dark ? '#202326' : '#ffffff', exportWithDarkMode: false}});
          png = await new Promise(res => { const r = new FileReader(); r.onload = () => res(String(r.result || '')); r.onerror = () => res(''); r.readAsDataURL(blob); });
        } catch (e) { png = ''; }
      }
      post({type: 'changed', key: k, elements: JSON.parse(JSON.stringify(elements)), png, gen: g});
    }, CHANGED_MS);
  }

  // Updates the scene without telling the page (it already has what changed).
  function hush(update) {
    quiet++;
    try { api.updateScene(update); } finally { setTimeout(() => { quiet = Math.max(0, quiet - 1); }, 50); }
  }
  const view = {scrollX: 0, scrollY: 0, zoom: {value: 1}};

  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
    const m = e.data;
    if (m.type === 'theme') {
      dark = !!m.dark;
      for (const [k, v] of Object.entries(m.vars || {})) if (/^--hk-[a-z-]+$/.test(k) && /^[#\w(),.%\s-]{1,60}$/.test(String(v))) document.documentElement.style.setProperty(k, v);
      render(); return;
    }
    if (!api) return;
    if (m.type === 'scene') { key = String(m.key || ''); gen = Number(m.gen) || gen; hush({elements: Array.isArray(m.elements) ? m.elements : [], appState: view}); return; }
    if (m.type === 'place' && m.key === key && Array.isArray(m.elements)) {
      gen = Number(m.gen) || gen;
      const by = new Map(m.elements.filter(x => x && typeof x.id === 'string').map(x => [x.id, x]));
      hush({elements: api.getSceneElements().map(el => by.get(el.id) || el)});
      return;
    }
    if (m.type === 'mode') {
      drawing = !!m.draw; if (m.color) color = String(m.color);
      document.body.classList.toggle('drawing', drawing);
      render();
      if (drawing) api.updateScene({appState: {currentItemStrokeColor: color, activeTool: {type: 'freedraw', customType: null, lastActiveTool: null, locked: false}}});
      else api.updateScene({appState: view});
      return;
    }
    if (m.type === 'add' && m.key === key && Array.isArray(m.skeletons)) {
      let made = [];
      const anc = m.anc && typeof m.anc === 'object' ? m.anc : {}, member = String(m.member || '');
      try { made = X.convertToExcalidrawElements(m.skeletons, {regenerateIds: false}); } catch (err) { made = []; }
      for (const el of made) {
        const a = anc[el.id] || (el.containerId && anc[el.containerId] ? {bound: true, at: anc[el.containerId].at, aw: anc[el.containerId].aw, fs0: el.fontSize} : null);
        el.customData = a ? {member, anc: a} : {member};
      }
      api.updateScene({elements: [...api.getSceneElements(), ...made]});
      return;
    }
    if (m.type === 'clear' && m.key === key) {
      api.updateScene({elements: api.getSceneElements().filter(el => !(el.customData && el.customData.member === m.member))});
    }
  });
  render();
})();
