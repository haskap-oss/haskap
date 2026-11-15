// harness/ui/model3d_frame/viewer.js
// Purpose: The 3D viewer frame's script: takes a glTF model's bytes from the run page, draws it with
//   three.js (GLTFLoader, OrbitControls), framed to fit, and answers what it drew.
// Used by: harness/ui/model3d_frame/index.html; the run page's Results tab (page/results.js) posts
//   to it.
//
// The frame is sandboxed (an opaque origin, no network: its policy allows requests only to data:
// and blob: addresses). It holds no session and asks the server for nothing. Only a message from
// the page that embeds it is taken: {type: "load", name, bytes (ArrayBuffer)}; it answers
// {type: "hello"} when ready, then {type: "ready", meshes, triangles, size} or {type: "error",
// error}. A model that names files outside itself (external buffers or images) has them refused:
// only what is inside the model is drawn.
import * as THREE from "three";
import { GLTFLoader } from "./three-0.184.0/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "./three-0.184.0/addons/controls/OrbitControls.js";

const view = document.getElementById("view"), note = document.getElementById("note");
const say = m => parent.postMessage(m, "*");
let renderer = null, camera = null, controls = null, scene = null;

// Draws one frame.
const draw = () => { if (renderer) renderer.render(scene, camera); };

// Sizes the drawing to the frame.
function fit() {
  if (!renderer) return;
  const w = Math.max(100, view.clientWidth), h = Math.max(100, view.clientHeight);
  renderer.setSize(w, h, false);
  camera.aspect = w / h; camera.updateProjectionMatrix(); draw();
}

// Starts the renderer, camera, lights and controls (once).
function start() {
  renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(2, devicePixelRatio || 1));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  view.append(renderer.domElement);
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0xf4f4f2);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 2.2));
  const sun = new THREE.DirectionalLight(0xffffff, 2.0); sun.position.set(3, 5, 4); scene.add(sun);
  camera = new THREE.PerspectiveCamera(45, 1, 0.01, 1000);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.addEventListener("change", draw);
  new ResizeObserver(fit).observe(view);
}

// Loads the model in bytes (a .glb's ArrayBuffer, or a .gltf's text) and frames it.
function load(bytes) {
  const refused = [];
  const manager = new THREE.LoadingManager();
  // Only what is inside the model: anything it names elsewhere is refused (and the policy
  // would refuse it too).
  manager.setURLModifier(url => {
    if (/^(data|blob):/.test(url)) return url;
    refused.push(String(url).slice(0, 120));
    return "data:application/octet-stream;base64,";
  });
  const loader = new GLTFLoader(manager);
  loader.parse(bytes, "", gltf => {
    start();
    const root = gltf.scene || (gltf.scenes || [])[0];
    if (!root) { say({ type: "error", error: "The model has no scene to show." }); return; }
    scene.add(root);
    const box = new THREE.Box3().setFromObject(root);
    let meshes = 0, triangles = 0;
    root.traverse(o => { if (o.isMesh && o.geometry) { meshes += 1;
      const g = o.geometry; triangles += Math.floor((g.index ? g.index.count : (g.attributes.position || { count: 0 }).count) / 3); } });
    const size = box.isEmpty() ? new THREE.Vector3(1, 1, 1) : box.getSize(new THREE.Vector3());
    const centre = box.isEmpty() ? new THREE.Vector3() : box.getCenter(new THREE.Vector3());
    const radius = Math.max(size.x, size.y, size.z, 1e-6);
    camera.near = radius / 1000; camera.far = radius * 100; camera.updateProjectionMatrix();
    camera.position.copy(centre).add(new THREE.Vector3(radius * 1.2, radius * 0.9, radius * 1.5));
    controls.target.copy(centre); controls.update();
    fit();
    note.textContent = "Drag to turn, scroll or pinch to zoom." + (refused.length ? " Files it names outside itself were not loaded." : "");
    say({ type: "ready", meshes, triangles, size: [size.x, size.y, size.z], refused });
  }, err => {
    const why = String((err && err.message) || err);
    note.textContent = "";
    say({ type: "error", error: /DRACO|KTX2|meshopt/i.test(why)
      ? "This model is compressed in a way this viewer does not read: download it." : why.slice(0, 300) });
  });
}

addEventListener("message", e => {
  if (e.source !== parent) return;
  const m = e.data || {};
  if (m.type !== "load" || renderer) return;
  try {
    load(m.bytes);
  } catch (err) {
    say({ type: "error", error: String((err && err.message) || err).slice(0, 300) });
  }
});
say({ type: "hello" });
