// harness/ui/stage_frame/ink-pre.js
// Purpose: Tells the pinned Excalidraw build where its fonts and code chunks are: on this server, beside it (never its default address on a public CDN).
// Used by: harness/ui/stage_frame/ink.html, before the Excalidraw build loads.
window.EXCALIDRAW_ASSET_PATH = '/stage-frame/lib/excalidraw/dist/';
