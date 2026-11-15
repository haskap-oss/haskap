// harness/ui/pdf_frame/viewer.js
// Purpose: The PDF viewer frame's script: takes a PDF's bytes from the run page, draws its pages
//   with pdf.js on canvases (each when it scrolls near), and answers what it drew.
// Used by: harness/ui/pdf_frame/index.html; the run page's Results tab (page/results.js) posts to
//   it.
//
// The frame is sandboxed (an opaque origin; its policy allows no request anywhere and no worker).
// It holds no session and asks the server for nothing. pdf.js's parser is loaded first, so it runs
// on this frame's own thread instead of in a worker. Only pictures are drawn: no text layer, no
// annotation layer (a link in the PDF cannot be followed), no form scripts (pdf.js's scripting
// sandbox is not here), no XFA. Only a message from the page that embeds it is taken: {type:
// "load", name, bytes (ArrayBuffer)}; it answers {type: "hello"} when ready, then {type: "ready",
// pages, shown} once the first page is drawn, or {type: "error", error}; and {type: "refused",
// directive} for anything its policy refused.
import "./pdfjs-6.4.299/pdf.worker.min.mjs";
import * as pdfjs from "./pdfjs-6.4.299/pdf.min.mjs";

const list = document.getElementById("pages"), note = document.getElementById("note");
const say = m => parent.postMessage(m, "*");
// The most pages laid out (each is drawn only when it scrolls near).
const MAX_PAGES = 500;
// The most pixels one page's canvas holds.
const MAX_PIXELS = 16e6;
let loaded = false;

document.addEventListener("securitypolicyviolation", e => say({ type: "refused", directive: String(e.effectiveDirective || "") }));

// Returns: Why a PDF could not be opened, in words.
function why(err) {
  const name = (err && err.name) || "";
  if (name === "PasswordException") return "it is protected by a password.";
  if (name === "InvalidPDFException") return "it is not a readable PDF.";
  return String((err && err.message) || err || "it could not be read.").slice(0, 300);
}

// Draws page n of doc into its box (once).
async function draw(doc, n, box) {
  if (box.dataset.drawn) return;
  box.dataset.drawn = "pending";
  const page = await doc.getPage(n);
  const base = page.getViewport({ scale: 1 });
  const css = Math.max(200, Math.min(1100, list.clientWidth - 24));
  let scale = (css / base.width) * Math.min(2, devicePixelRatio || 1);
  if (base.width * base.height * scale * scale > MAX_PIXELS) scale = Math.sqrt(MAX_PIXELS / (base.width * base.height));
  const viewport = page.getViewport({ scale });
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width); canvas.height = Math.floor(viewport.height);
  canvas.setAttribute("aria-label", "Page " + n);
  box.style.aspectRatio = "";
  box.textContent = ""; box.append(canvas);
  await page.render({ canvas, canvasContext: canvas.getContext("2d"), viewport,
    annotationMode: pdfjs.AnnotationMode.ENABLE }).promise;
  box.dataset.drawn = "true";
  page.cleanup();
}

// Opens the PDF in bytes and lays out its pages, drawing each as it comes near.
async function load(bytes) {
  let doc;
  try {
    doc = await pdfjs.getDocument({ data: new Uint8Array(bytes), enableXfa: false,
      isOffscreenCanvasSupported: false, verbosity: 0 }).promise;
  } catch (err) {
    note.textContent = "It could not be shown: " + why(err);
    say({ type: "error", error: why(err) });
    return;
  }
  const total = doc.numPages, shown = Math.min(total, MAX_PAGES);
  const first = (await doc.getPage(1)).getViewport({ scale: 1 });
  const boxes = [];
  for (let n = 1; n <= shown; n++) {
    const box = document.createElement("div");
    box.className = "page"; box.dataset.page = String(n);
    box.style.aspectRatio = first.width + " / " + first.height;
    list.append(box); boxes.push(box);
  }
  const fail = err => { note.textContent = "A page could not be drawn: " + why(err); say({ type: "error", error: why(err) }); };
  const seen = new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) draw(doc, Number(e.target.dataset.page), e.target).catch(fail);
  }, { rootMargin: "600px 0px" });
  try { await draw(doc, 1, boxes[0]); } catch (err) { fail(err); return; }
  for (const b of boxes) seen.observe(b);
  note.textContent = total + (total === 1 ? " page" : " pages") + (shown < total ? ", the first " + shown + " laid out here." : ".");
  say({ type: "ready", pages: total, shown });
}

addEventListener("message", e => {
  if (e.source !== parent || loaded) return;
  const m = e.data || {};
  if (m.type !== "load" || !(m.bytes instanceof ArrayBuffer)) return;
  loaded = true;
  load(m.bytes).catch(err => { note.textContent = "It could not be shown: " + why(err); say({ type: "error", error: why(err) }); });
});
say({ type: "hello" });
