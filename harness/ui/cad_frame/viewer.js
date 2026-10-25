// harness/ui/cad_frame/viewer.js
// Purpose: One model viewer on three-cad-viewer: views, orbit, zoom, pan, framing, parts shown, a section plane, camera rays and pictures.
// Used by: harness/ui/cad_frame/index.html (the run page's Model view, inside its own frame) and
//   harness.specialists.cad_viewer_worker (the CAD Reviewer's headless viewer), which load it as
//   a module beside tcv/three-cad-viewer.esm.min.js.
//
// The person's viewer and the reviewer's tool drive this same code, so a view the reviewer
// captured is a view a person can make again. It draws what it is given (the CAD check's
// tessellation of the exported model) and changes only what is shown: never the model.
// Distances are not measured here: a picture's pixels are not the geometry. ray() gives the
// camera ray through a point of the picture, and the kernel finds what it meets.
import { Viewer, Display } from "./tcv/three-cad-viewer.esm.min.js";

const VIEWS = ["iso", "front", "rear", "left", "right", "top", "bottom"];

// Starts a viewer in el for shapes (three-cad-viewer Shapes, version 3) at width x height.
// Returns: the controller below. Errors: whatever three-cad-viewer throws for shapes it cannot draw.
export function start(el, shapes, width, height) {
  // The viewer's state is made from its own options: the size is given to it as well as to the display.
  const opts = {cadWidth: width, height, treeWidth: 0, theme: "light", pinning: false, glass: true,
    tools: false, measureTools: false, selectTool: false, explodeTool: false, zebraTool: false, studioTool: false};
  const display = new Display(el, opts);
  const viewer = new Viewer(display, {...opts, target: [0, 0, 0], up: "Z"}, () => {});
  viewer.render(shapes, {ambientIntensity: 1.0, directIntensity: 1.1, metalness: 0.3, roughness: 0.65,
    edgeColor: 0x404040, defaultOpacity: 0.5, normalLen: 0}, {up: "Z", zoom: 1.0, control: "orbit", ortho: true});
  const root = shapes.id || ("/" + (shapes.name || "model"));
  const parts = (shapes.parts || []).map(p => ({name: p.name, path: p.id || (root + "/" + p.name), bb: partBox(p)}));
  const scene = sceneBox(shapes, parts);
  let section = null, size = [width, height];
  viewer.presetCamera("iso");
  // A section's cut faces take their part's colour, so the parts stay told apart in a cut.
  viewer.setClipObjectColorCaps(true);

  const cam = () => viewer.rendered.camera.getCamera();
  const V3 = (x, y, z) => new (cam().position.constructor)(x, y, z);
  const shown = () => { const st = viewer.getStates(); const out = {};
    for (const p of parts) out[p.name] = !!(st[p.path] && st[p.path][0]); return out; };
  const known = names => { const bad = (names || []).filter(n => !parts.some(p => p.name === n));
    if (bad.length) throw new Error("no part " + bad.join(", ") + "; the parts are " + parts.map(p => p.name).join(", ")); };

  const api = {
    parts: () => parts.map(p => ({name: p.name, path: p.path, shown: shown()[p.name], bbox: p.bb})),
    views: VIEWS,
    // A standard view of the whole model, the whole model in view.
    view(name) { if (!VIEWS.includes(name)) throw new Error("no view " + name + "; the views are " + VIEWS.join(", "));
      viewer.presetCamera(name, 1.0); },
    // Turns the camera around its target: azimuth about the up axis (Z), elevation toward it, in degrees.
    orbit(az, el) { const p = viewer.getCameraPosition(), t = viewer.getCameraTarget();
      const o = [p[0] - t[0], p[1] - t[1], p[2] - t[2]], r = Math.hypot(...o) || 1;
      let a = Math.atan2(o[1], o[0]) + (az || 0) * Math.PI / 180;
      let e = Math.asin(Math.max(-1, Math.min(1, o[2] / r))) + (el || 0) * Math.PI / 180;
      e = Math.max(-89 * Math.PI / 180, Math.min(89 * Math.PI / 180, e));
      viewer.setCameraPosition([t[0] + r * Math.cos(e) * Math.cos(a), t[1] + r * Math.cos(e) * Math.sin(a), t[2] + r * Math.sin(e)]);
      viewer.setCameraTarget(t); },
    // Multiplies the zoom by f (2 shows things twice as large).
    zoom(f) { viewer.setCameraZoom(Math.max(0.05, Math.min(200, viewer.getCameraZoom() * f))); },
    // Moves the view by fractions of its width and height (positive: the model moves right and up).
    pan(dx, dy) { const c = cam(); c.updateMatrixWorld();
      // The view's width and height in model units, at the target's depth.
      const at = (x, y) => V3(x, y, 0).unproject(c);
      const w = at(1, 0).distanceTo(at(-1, 0)), h = at(0, 1).distanceTo(at(0, -1));
      const right = V3(1, 0, 0).applyQuaternion(c.quaternion), up = V3(0, 1, 0).applyQuaternion(c.quaternion);
      const move = right.multiplyScalar(-dx * w).add(up.multiplyScalar(-dy * h));
      // Moving the target moves the camera with it (three-cad-viewer keeps their offset).
      const t = viewer.getCameraTarget();
      viewer.setCameraTarget([t[0] + move.x, t[1] + move.y, t[2] + move.z]); },
    // Looks at point t (model coordinates), keeping the direction of view.
    target(t) { viewer.setCameraTarget(t); },
    // Fits the whole model (no name), or one part, in the view.
    frame(name) { if (name) known([name]);
      const bb = name ? parts.find(p => p.name === name).bb : scene;
      const c = bb.min.map((v, i) => (v + bb.max[i]) / 2);
      const d = Math.hypot(...bb.max.map((v, i) => v - bb.min[i])) || 1;
      const s = Math.hypot(...scene.max.map((v, i) => v - scene.min[i])) || 1;
      api.target(c); viewer.setCameraZoom(Math.max(0.05, Math.min(200, 0.9 * s / d))); },
    // Shows parts: "isolate" shows only these, "hide" hides them, "show" shows them, "all" shows every part.
    show(mode, names) { known(names);
      const now = shown(), st = {};
      for (const p of parts) { const n = p.name, on = mode === "all" ? true : mode === "isolate" ? names.includes(n)
        : mode === "hide" ? (names.includes(n) ? false : now[n]) : mode === "show" ? (names.includes(n) ? true : now[n]) : null;
        if (on === null) throw new Error("no mode " + mode + "; isolate, hide, show or all");
        st[p.path] = on ? [1, 1] : [0, 0]; }
      viewer.setStates(st); },
    // Cuts the view with the plane n·p = at (model coordinates, n of length 1), keeping n·p <= at;
    // null removes the cut.
    section(n, at) {
      if (!n) { section = null; viewer.setClipSlider(0, 1e6); viewer.setActiveTab && viewer.setActiveTab("tree"); return; }
      const l = Math.hypot(...n) || 1; n = n.map(v => v / l);
      const centre = viewer.bbox.center();
      // three-cad-viewer keeps m·p + k >= 0 for normal m and slider v = m·centre + k: m = -n, k = at.
      viewer.setActiveTab && viewer.setActiveTab("clip");
      viewer.setClipNormal(0, [-n[0], -n[1], -n[2]]);
      viewer.setClipSlider(0, at - (n[0] * centre[0] + n[1] * centre[1] + n[2] * centre[2]));
      for (const i of [1, 2]) viewer.setClipSlider(i, 1e6);
      section = {normal: n, at}; },
    // The camera ray through picture point (x, y) (pixels from the top left): {origin, direction}.
    ray(x, y) { const c = cam(); c.updateMatrixWorld();
      const nx = (x / size[0]) * 2 - 1, ny = 1 - (y / size[1]) * 2;
      const o = V3(nx, ny, -1).unproject(c), far = V3(nx, ny, 1).unproject(c);
      const d = far.sub(o).normalize();
      return {origin: [o.x, o.y, o.z], direction: [d.x, d.y, d.z]}; },
    // What is shown now: camera, parts shown and the section.
    state() { return {camera: {position: viewer.getCameraPosition(), target: viewer.getCameraTarget(),
      zoom: viewer.getCameraZoom()}, shown: shown(), section: section ? {...section} : null, size: [...size]}; },
    resize(w, h) { size = [w, h]; viewer.resizeCadView(w, 0, h, true); },
    // The picture as a PNG data URL.
    image() { return viewer.getImage("view").then(r => r.dataUrl); },
  };
  return api;
}

// Returns a part's bounding box from its vertices: {min, max}.
function partBox(p) {
  const v = (p.shape && p.shape.vertices) || [];
  const min = [Infinity, Infinity, Infinity], max = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < v.length; i += 3) for (let k = 0; k < 3; k++) {
    if (v[i + k] < min[k]) min[k] = v[i + k]; if (v[i + k] > max[k]) max[k] = v[i + k]; }
  return {min: min.map(x => isFinite(x) ? x : 0), max: max.map(x => isFinite(x) ? x : 0)};
}

// Returns the model's bounding box: the Shapes bb when given, else the parts' together.
function sceneBox(shapes, parts) {
  const b = shapes.bb;
  if (b && isFinite(b.xmin)) return {min: [b.xmin, b.ymin, b.zmin], max: [b.xmax, b.ymax, b.zmax]};
  return {min: [0, 1, 2].map(k => Math.min(...parts.map(p => p.bb.min[k]))),
          max: [0, 1, 2].map(k => Math.max(...parts.map(p => p.bb.max[k])))};
}
