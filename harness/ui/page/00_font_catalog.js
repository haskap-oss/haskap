// harness/ui/page/00_font_catalog.js
// Purpose: Define the local font choices for appearance controls.
// Used by: Appearance Studio and bundled font validation.
// harness/ui/page/00_font_catalog.js
// Optional interface fonts, bundled locally with family licenses. The browser
// only downloads a face when selected; no external font service is contacted.
// This module sorts before Appearance Studio and keeps its original IDs stable.
(() => {
  'use strict';
  // The page's T (index.html) when it is there; a check may load this file on its own.
  const T = typeof window.T === 'function' ? window.T : text => text;
  const catalog = [
  {
    "id": "geist",
    "label": "Geist",
    "family": "Geist,system-ui,sans-serif",
    "style": "normal"
  },
  {
    "id": "serif",
    "label": "Instrument Serif Italic",
    "family": "\"Instrument Serif\",Georgia,serif",
    "style": "italic"
  },
  {
    "id": "system",
    "label": T("System sans"),
    "family": "system-ui,-apple-system,\"Segoe UI\",sans-serif",
    "style": "normal"
  },
  {
    "id": "mono",
    "label": T("System mono"),
    "family": "ui-monospace,\"SF Mono\",Menlo,Consolas,monospace",
    "style": "normal"
  },
  {
    "id": "inter",
    "label": "Inter",
    "family": "\"Inter\",sans-serif",
    "style": "normal"
  },
  {
    "id": "dmsans",
    "label": "DM Sans",
    "family": "\"DM Sans\",sans-serif",
    "style": "normal"
  },
  {
    "id": "outfit",
    "label": "Outfit",
    "family": "\"Outfit\",sans-serif",
    "style": "normal"
  },
  {
    "id": "spacegrotesk",
    "label": "Space Grotesk",
    "family": "\"Space Grotesk\",sans-serif",
    "style": "normal"
  },
  {
    "id": "jakarta",
    "label": "Plus Jakarta Sans",
    "family": "\"Plus Jakarta Sans\",sans-serif",
    "style": "normal"
  },
  {
    "id": "newsreader",
    "label": "Newsreader",
    "family": "\"Newsreader\",serif",
    "style": "normal"
  },
  {
    "id": "sourceserif",
    "label": "Source Serif 4",
    "family": "\"Source Serif 4\",serif",
    "style": "normal"
  },
  {
    "id": "ibmplexmono",
    "label": "IBM Plex Mono",
    "family": "\"IBM Plex Mono\",monospace",
    "style": "normal"
  },
  {
    "id": "jetbrainsmono",
    "label": "JetBrains Mono",
    "family": "\"JetBrains Mono\",monospace",
    "style": "normal"
  },
  {
    "id": "manrope",
    "label": "Manrope",
    "family": "Manrope,system-ui,sans-serif",
    "style": "normal"
  }
];
  window.HaskapFontCatalog = Object.freeze(catalog.map(font => Object.freeze(font)));
  if (document.getElementById('haskap-font-catalog')) return;
  const style = document.createElement('style');
  style.id = 'haskap-font-catalog';
  style.textContent = `
@font-face{font-family:"Inter";src:url("/assets/fonts/Inter-Variable.woff2") format("woff2");font-weight:100 900;font-style:normal;font-display:swap}
@font-face{font-family:"DM Sans";src:url("/assets/fonts/DMSans-Variable.woff2") format("woff2");font-weight:100 1000;font-style:normal;font-display:swap}
@font-face{font-family:"Outfit";src:url("/assets/fonts/Outfit-Variable.woff2") format("woff2");font-weight:100 900;font-style:normal;font-display:swap}
@font-face{font-family:"Space Grotesk";src:url("/assets/fonts/SpaceGrotesk-Variable.woff2") format("woff2");font-weight:300 700;font-style:normal;font-display:swap}
@font-face{font-family:"Plus Jakarta Sans";src:url("/assets/fonts/PlusJakartaSans-Variable.woff2") format("woff2");font-weight:200 800;font-style:normal;font-display:swap}
@font-face{font-family:"Newsreader";src:url("/assets/fonts/Newsreader-Variable.woff2") format("woff2");font-weight:200 800;font-style:normal;font-display:swap}
@font-face{font-family:"Source Serif 4";src:url("/assets/fonts/SourceSerif4-Variable.woff2") format("woff2");font-weight:200 900;font-style:normal;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-700.woff2") format("woff2");font-weight:700;font-style:normal;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-500.woff2") format("woff2");font-weight:500;font-style:normal;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-400.woff2") format("woff2");font-weight:400;font-style:normal;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-600.woff2") format("woff2");font-weight:600;font-style:normal;font-display:swap}
@font-face{font-family:"JetBrains Mono";src:url("/assets/fonts/JetBrainsMono-Variable.woff2") format("woff2");font-weight:100 800;font-style:normal;font-display:swap}
@font-face{font-family:Manrope;src:url("/assets/fonts/Manrope-Variable.woff2") format("woff2");font-weight:200 800;font-style:normal;font-display:swap}
`;
  document.head.append(style);
})();
