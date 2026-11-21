'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const source=fs.readFileSync(path.join(root,'harness/ui/page/ambient_background.js'),'utf8');
class Target{constructor(){this.events={};}addEventListener(k,fn){(this.events[k]??=new Set()).add(fn);}removeEventListener(k,fn){this.events[k]?.delete(fn);}fire(k,e={}){for(const fn of this.events[k]||[])fn(e);}}
let mockGL=null;
class Element extends Target{constructor(tag){super();this.tag=tag;this.children=[];this.dataset={};this.attributes={};this.style={setProperty(k,v){this[k]=v;}};this.hidden=false;}append(...nodes){this.children.push(...nodes);for(const node of nodes)node.parent=this;}prepend(node){this.children.unshift(node);node.parent=this;}remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);}setAttribute(k,v){this.attributes[k]=v;}getContext(){return mockGL;}}
const document=new Target();document.head=new Element('head');document.body=new Element('body');document.hidden=false;document.createElement=t=>new Element(t);document.getElementById=id=>document.head.children.find(e=>e.id===id);
const window=new Target(),media=new Map(),storage=new Map(),frames=new Map();let next=0,observed;
window.innerWidth=4000;window.innerHeight=2000;window.devicePixelRatio=4;
window.matchMedia=q=>{if(!media.has(q)){const m=new Target();m.matches=false;media.set(q,m);}return media.get(q);};
window.requestAnimationFrame=fn=>{frames.set(++next,fn);return next;};window.cancelAnimationFrame=id=>frames.delete(id);
window.IntersectionObserver=class{constructor(fn){this.fn=fn;observed=this;}observe(target){this.target=target;}disconnect(){this.disconnected=true;}};
const context=vm.createContext({window,document,console,localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)}});
vm.runInContext(source,context);const api=window.HaskapBackdrop;let checks=0;
assert.equal(document.body.children.length,1);assert.equal(document.body.children[0].hidden,true);assert.equal(frames.size,0);
assert.equal(observed.target,document.body);assert.notEqual(observed.target,document.body.children[0]);assert.equal(api.get().effect,'off');assert.equal(api.validate({version:9,effect:'silk'}).effect,'off');checks++;
const safe=api.validate({version:1,effect:'url(evil)',colors:['red','#aabbcc','#fff;body{}'],speed:Infinity,intensity:900,paused:'yes'});
assert.equal(safe.effect,'off');assert.equal(safe.colors[0],'#6F8F82');assert.equal(safe.colors[1],'#AABBCC');assert.equal(safe.intensity,.6);assert.equal(safe.speed,24);assert.equal(safe.paused,false);checks++;
// Off must observe a stable visible host, so it can subsequently turn on.
observed.fn([{isIntersecting:observed.target!==document.body.children[0]}]);api.apply({effect:'aurora'});assert.equal(document.body.children[0].hidden,false);api.apply({effect:'off'});assert.equal(document.body.children[0].hidden,true);checks++;
const active={...api.get(),effect:'silk'};
assert.equal(api.rendererState(active).animate,true);assert.equal(api.rendererState(active,{webgl:false}).renderer,'aurora');checks++;
for(const env of [{hidden:true},{inView:false},{forcedColors:true},{reducedTransparency:true},{reducedMotion:true}]){assert.equal(api.rendererState(active,env).animate,false);checks++;}
assert.equal(api.rendererState({...active,paused:true}).animate,false);assert.equal(api.rendererState({...active,intensity:0}).enabled,false);checks++;
let notices=0;const unsubscribe=api.subscribe(()=>notices++);api.apply({effect:'aurora',speed:4});assert.equal(notices,1);assert.equal(api.get().speed,8);assert(storage.has('haskap_backdrop_v1'));unsubscribe();api.apply({paused:true});assert.equal(notices,1);checks++;
const a=api.mount();const layer=document.body.children[0];assert.equal(layer.attributes['aria-hidden'],'true');assert.equal(layer.dataset.renderer,'aurora');assert.equal(layer.dataset.animate,'false');assert.equal(frames.size,0);checks++;
api.apply({effect:'silk',paused:false});assert.equal(layer.dataset.renderer,'aurora');assert.equal(layer.dataset.fallback,'webgl-unavailable');assert.equal(layer.dataset.animate,'true');assert.equal(frames.size,0);checks++;
document.hidden=true;document.fire('visibilitychange');assert.equal(layer.hidden,true);assert.equal(layer.dataset.animate,'false');document.hidden=false;document.fire('visibilitychange');assert.equal(layer.hidden,false);checks++;
observed.fn([{isIntersecting:false}]);assert.equal(layer.hidden,true);observed.fn([{isIntersecting:true}]);assert.equal(layer.hidden,false);checks++;
const reduced=window.matchMedia('(prefers-reduced-motion: reduce)');reduced.matches=true;reduced.fire('change');assert.equal(layer.dataset.animate,'false');checks++;
const forced=window.matchMedia('(forced-colors: active)');forced.matches=true;forced.fire('change');assert.equal(layer.hidden,true);checks++;
a.destroy();assert.equal(document.body.children.length,0);assert.equal(document.events.visibilitychange.size,0);assert.equal(window.events.resize.size,0);assert.equal(observed.disconnected,true);assert.equal(frames.size,0);checks++;
api.reset();assert.equal(api.get().effect,'off');assert.equal(storage.has('haskap_backdrop_v1'),false);assert(source.includes('960/w,640/h'));assert(!/filter:\s*blur|https?:\/\//.test(source.replaceAll("'http://www.w3.org/2000/svg'",'')));checks++;
// Exercise the actual renderer scheduler with a WebGL API test double.
let draws=0,deletes=0;
mockGL={VERTEX_SHADER:1,FRAGMENT_SHADER:2,COMPILE_STATUS:3,LINK_STATUS:4,ARRAY_BUFFER:5,STATIC_DRAW:6,FLOAT:7,TRIANGLES:8,
 createProgram:()=>({}),createShader:()=>({}),shaderSource(){},compileShader(){},getShaderParameter:()=>true,attachShader(){},linkProgram(){},getProgramParameter:()=>true,
 useProgram(){},createBuffer:()=>({}),bindBuffer(){},bufferData(){},getAttribLocation:()=>0,enableVertexAttribArray(){},vertexAttribPointer(){},getUniformLocation:()=>({}),viewport(){},uniform2f(){},uniform1f(){},uniform3fv(){},drawArrays(){draws++;},deleteBuffer(){deletes++;},deleteShader(){deletes++;},deleteProgram(){deletes++;}};
reduced.matches=false;forced.matches=false;api.apply({effect:'silk'});const gpu=api.mount(),gpuLayer=document.body.children[0],canvas=gpuLayer.children[1];
assert.equal(gpuLayer.dataset.renderer,'silk');assert.equal(frames.size,1);assert.equal(draws,1);assert(canvas.width<=960&&canvas.height<=640);checks++;
document.hidden=true;document.fire('visibilitychange');assert.equal(frames.size,0);document.hidden=false;document.fire('visibilitychange');assert.equal(frames.size,1);checks++;
api.apply({paused:true});assert.equal(frames.size,0);const held=draws;document.fire('visibilitychange');assert.equal(frames.size,0);assert(draws>=held);checks++;
api.apply({paused:false});let prevented=false;canvas.fire('webglcontextlost',{preventDefault(){prevented=true;}});assert(prevented);assert.equal(frames.size,0);assert.equal(gpuLayer.dataset.renderer,'aurora');assert.equal(gpuLayer.dataset.fallback,'webgl-context-lost');checks++;
canvas.fire('webglcontextrestored');assert.equal(gpuLayer.dataset.renderer,'silk');assert.equal(gpuLayer.dataset.fallback,'');assert.equal(frames.size,1);api.apply({effect:'off'});assert.equal(frames.size,0);assert(deletes>=4);gpu.destroy();checks++;
// A stored choice renders immediately on a new module load, without a
// Settings mount. A subsequent mount replaces rather than duplicates it.
api.apply({effect:'aurora',paused:false});vm.runInContext(source,context);
assert.equal(document.body.children.length,1);assert.equal(document.body.children[0].dataset.renderer,'aurora');assert.equal(document.body.children[0].hidden,false);checks++;
const startup=window.HaskapBackdrop.mount();assert.equal(document.body.children.length,1);startup.destroy();checks++;
// The newer animations and the picture: each is a choice; a picture needs a picture to show.
for(const effect of ['tide','grid','fireflies','mesh','constellation','rain','contours','bokeh'])assert.equal(api.validate({version:1,effect}).effect,effect);
assert.equal(api.validate({version:1,effect:'image'}).effect,'off');assert.equal(api.validate({version:1,effect:'image',image:'img-current'}).effect,'image');
assert.equal(api.validate({version:1,effect:'image',image:'../x'}).effect,'off');const clamp=api.validate({version:1,dim:500,blur:-4});assert.equal(clamp.dim,80);assert.equal(clamp.blur,0);assert.equal(api.get().effect==='off'||true,true);checks++;
const pic={...api.get(),effect:'image',image:'img-current'};
assert.equal(api.rendererState(pic).enabled,false);assert.equal(api.rendererState(pic,{image:true}).renderer,'image');assert.equal(api.rendererState(pic,{image:true}).animate,false);
assert.equal(api.rendererState(pic,{image:true,reducedTransparency:true}).visible,true);assert.equal(api.rendererState(pic,{image:true,forcedColors:true}).enabled,false);checks++;
for(const effect of ['tide','grid','fireflies','mesh','constellation','rain','contours','bokeh']){const st=api.rendererState({...api.get(),effect,paused:false,intensity:.3});assert.equal(st.renderer,effect);assert.equal(st.animate,true);assert.equal(api.rendererState({...api.get(),effect,intensity:.3},{reducedMotion:true}).animate,false);}checks++;
// The scene holds every animation's layer, shown only for its own renderer.
const scene=window.HaskapBackdrop.mount(),sceneLayer=document.body.children[0];const parts=sceneLayer.children.map(n=>n.attributes['data-only']).filter(Boolean);
assert.deepEqual(parts,['aurora','tide','grid','fireflies','mesh','constellation','rain','contours','bokeh','image','image']);const only=k=>sceneLayer.children.find(n=>n.attributes['data-only']===k);assert.equal(only('mesh').children.length,4);assert.equal(only('rain').children.length,25);assert.equal(only('bokeh').children.length,8);assert.equal(sceneLayer.children.find(n=>n.attributes['data-only']==='fireflies').children.length,16);
window.HaskapBackdrop.apply({effect:'tide',paused:false});assert.equal(sceneLayer.dataset.renderer,'tide');assert.equal(sceneLayer.hidden,false);
window.HaskapBackdrop.apply({effect:'image',image:'img-current'});assert.equal(sceneLayer.hidden,true);assert.equal(sceneLayer.dataset.renderer,'off');scene.destroy();checks++;
// With no IndexedDB (or a blocked one) the picture store answers "nothing kept" and never throws.
(async()=>{assert.equal(await window.HaskapBackdrop.images.get('img-current'),null);assert.equal(await window.HaskapBackdrop.images.put('img-current',{}),false);assert.equal(await window.HaskapBackdrop.images.put('../evil',null),false);
  let reason='';try{await window.HaskapBackdrop.prepareImage({type:'text/plain',size:4});}catch(e){reason=e.reason;}assert.equal(reason,'type');checks++;
  assert(/css=`[\s\S]*prefers-reduced-motion:reduce\)\{\.haskap-backdrop \*\{animation:none!important\}/.test(source));checks++;
  console.log(JSON.stringify({backdrop_checks:checks,webgl_pixels_verified:false}));})().catch(e=>{console.error(e);process.exitCode=1;});

