// harness/ui/stage_frame/ink.js
// Purpose: The ink layer's frame: Excalidraw on a transparent canvas, showing the ink of what the stage shows, adding the shapes the page laid out for Haskap's anchors, letting the person draw, and telling the page what changed (with a picture of it).
// Used by: harness/ui/stage_frame/ink.html; harness/ui/page/voice_call.js talks to it by messages.
//
// Messages from the page (only its own window is listened to):
//   {type: 'theme', dark, vars}           Excalidraw's light or dark look and the theme's colours
//   {type: 'scene', key, elements, zoom}  show ink layer key (its elements; [] for none), scaled
//   {type: 'zoom', key, zoom}             what it is on is shown at another size: scale with it
//   {type: 'add', key, skeletons, member} add shapes (Excalidraw element skeletons) to layer key
//   {type: 'clear', key, member}          remove member's ink from layer key
//   {type: 'mode', draw, color}           the person draws (Excalidraw's tools shown) or not
// Messages to the page: {type: 'ready'}; {type: 'changed', key, elements, png} after a change
// (at most every CHANGED_MS), png a picture of the layer (data: address, PNG), zoom its scale.
(function () {
  'use strict';
  const CHANGED_MS = 700;
  const X = window.ExcalidrawLib, R = window.React;
  let api = null, key = '', dark = false, drawing = false, color = '#c2410c', quiet = false, timer = 0;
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
      const elements = api.getSceneElements().filter(e => !e.isDeleted);
      let png = '';
      if (elements.length) {
        try {
          const blob = await X.exportToBlob({elements, files: null, mimeType: 'image/png', exportPadding: 12,
            appState: {exportBackground: true, viewBackgroundColor: dark ? '#202326' : '#ffffff', exportWithDarkMode: false}});
          png = await new Promise(res => { const r = new FileReader(); r.onload = () => res(String(r.result || '')); r.onerror = () => res(''); r.readAsDataURL(blob); });
        } catch (e) { png = ''; }
      }
      post({type: 'changed', key: k, elements: JSON.parse(JSON.stringify(elements)), png, zoom});
    }, CHANGED_MS);
  }

  let zoom = 1;
  // Shows elements without telling the page (it already has them), scaled by zoom (what they
  // are on is shown at that size of the size it had when they were drawn).
  function show(elements) {
    quiet = true;
    api.updateScene({elements: elements || [], appState: {scrollX: 0, scrollY: 0, zoom: {value: zoom}}});
    setTimeout(() => { quiet = false; }, 50);
  }

  window.addEventListener('message', e => {
    if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
    const m = e.data;
    if (m.type === 'theme') {
      dark = !!m.dark;
      for (const [k, v] of Object.entries(m.vars || {})) if (/^--hk-[a-z-]+$/.test(k) && /^[#\w(),.%\s-]{1,60}$/.test(String(v))) document.documentElement.style.setProperty(k, v);
      render(); return;
    }
    if (!api) return;
    if (m.type === 'scene') { key = String(m.key || ''); zoom = Number(m.zoom) || 1; show(Array.isArray(m.elements) ? m.elements : []); return; }
    if (m.type === 'zoom' && m.key === key) { zoom = Number(m.zoom) || 1; api.updateScene({appState: {scrollX: 0, scrollY: 0, zoom: {value: zoom}}}); return; }
    if (m.type === 'mode') {
      drawing = !!m.draw; if (m.color) color = String(m.color);
      document.body.classList.toggle('drawing', drawing);
      render();
      if (drawing) api.updateScene({appState: {currentItemStrokeColor: color, activeTool: {type: 'freedraw', customType: null, lastActiveTool: null, locked: false}}});
      else api.updateScene({appState: {scrollX: 0, scrollY: 0, zoom: {value: zoom}}});
      return;
    }
    if (m.type === 'add' && m.key === key && Array.isArray(m.skeletons)) {
      let made = [];
      try { made = X.convertToExcalidrawElements(m.skeletons, {regenerateIds: true}); } catch (err) { made = []; }
      for (const el of made) el.customData = {member: String(m.member || '')};
      api.updateScene({elements: [...api.getSceneElements(), ...made]});
      return;
    }
    if (m.type === 'clear' && m.key === key) {
      api.updateScene({elements: api.getSceneElements().filter(el => !(el.customData && el.customData.member === m.member))});
    }
  });
  render();
})();
