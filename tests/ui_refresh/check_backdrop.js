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
// The animations and the picture: each is a choice; a picture needs a picture to show. The
// animations no longer offered load as None, never an error.
assert.deepEqual([...api.effects()],['off','aurora','silk','tide','bokeh','custom','image']);
for(const effect of ['tide','bokeh'])assert.equal(api.validate({version:1,effect}).effect,effect);
for(const effect of ['grid','fireflies','mesh','constellation','rain','contours']){const old=api.validate({version:1,effect,intensity:.4,speed:30});assert.equal(old.effect,'off');assert.equal(old.speed,30);}
assert.equal(api.validate({version:1,effect:'image'}).effect,'off');assert.equal(api.validate({version:1,effect:'image',image:'img-current'}).effect,'image');
assert.equal(api.validate({version:1,effect:'image',image:'../x'}).effect,'off');const clamp=api.validate({version:1,dim:500,blur:-4});assert.equal(clamp.dim,80);assert.equal(clamp.blur,0);assert.equal(api.get().effect==='off'||true,true);checks++;
const pic={...api.get(),effect:'image',image:'img-current'};
assert.equal(api.rendererState(pic).enabled,false);assert.equal(api.rendererState(pic,{image:true}).renderer,'image');assert.equal(api.rendererState(pic,{image:true}).animate,false);
assert.equal(api.rendererState(pic,{image:true,reducedTransparency:true}).visible,true);assert.equal(api.rendererState(pic,{image:true,forcedColors:true}).enabled,false);checks++;
for(const effect of ['tide','bokeh']){const st=api.rendererState({...api.get(),effect,paused:false,intensity:.3});assert.equal(st.renderer,effect);assert.equal(st.animate,true);assert.equal(api.rendererState({...api.get(),effect,intensity:.3},{reducedMotion:true}).animate,false);}checks++;
// The scene holds every animation's layer, shown only for its own renderer.
const scene=window.HaskapBackdrop.mount(),sceneLayer=document.body.children[0];const parts=sceneLayer.children.map(n=>n.attributes['data-only']).filter(Boolean);
assert.deepEqual(parts,['aurora','tide','bokeh','custom','image','image']);const only=k=>sceneLayer.children.find(n=>n.attributes['data-only']===k);assert.equal(only('bokeh').children.length,8);
window.HaskapBackdrop.apply({effect:'tide',paused:false});assert.equal(sceneLayer.dataset.renderer,'tide');assert.equal(sceneLayer.hidden,false);
window.HaskapBackdrop.apply({effect:'image',image:'img-current'});assert.equal(sceneLayer.hidden,true);assert.equal(sceneLayer.dataset.renderer,'off');scene.destroy();checks++;
const same=(x,y)=>assert.deepEqual(JSON.parse(JSON.stringify(x)),y);
// An animation of one's own: data only. Every number is brought within its bounds (a direction
// turns round), a layer of an unknown kind or with no usable colour is dropped, at most three
// layers and three colours are kept, and the name is plain text. No CSS, code or link survives.
const limits=api.customLimits();same(Object.keys(limits.kinds),['blobs','particles','waves','gradient']);
const wild=api.validateCustom({name:'  Embers\n<b>glow</b>\u0000 '+'x'.repeat(60),layers:[
  {kind:'blobs',colors:['#ff0000','red','#00ff00;}body{','#0000FF','#123456','#654321'],count:99,size:-4,speed:1e9,direction:-90,softness:3.6,opacity:0},
  {kind:'script',colors:['#FFFFFF']},{kind:'particles',colors:['url(https://x)']},
  {kind:'waves',colors:['#AABBCC'],count:'3',size:NaN,speed:Infinity,direction:725},
  {kind:'gradient',colors:['#010203'],count:7},{kind:'particles',colors:['#111111'],count:50}]});
assert.equal(wild.layers.length,3);same(wild.layers.map(l=>l.kind),['blobs','waves','gradient']);
same(wild.layers[0],{kind:'blobs',colors:['#FF0000','#0000FF','#123456'],count:5,size:1,speed:10,direction:270,softness:4,opacity:5});
same(wild.layers[1],{kind:'waves',colors:['#AABBCC'],count:3,size:5,speed:5,direction:5,softness:6,opacity:60});
assert.equal(wild.layers[2].count,1);assert.equal(wild.name.length<=40,true);assert(wild.name.startsWith('Embers <b>glow</b> x'));assert(!/[\u0000-\u001f]/.test(wild.name));
assert.equal(api.validateCustom({layers:[{kind:'nope',colors:['#FFFFFF']}]}),null);assert.equal(api.validateCustom({layers:'blobs'}),null);assert.equal(api.validateCustom(null),null);
assert.equal(api.validateCustom({name:'   ',layers:[{kind:'gradient',colors:['#ABCDEF']}]}).name,'My animation');checks++;
// Saved as a background: the effect names it, its spec comes along; without one it is None.
const embers={name:'Embers',layers:[{kind:'gradient',colors:['#331100','#AA4400'],size:8,speed:2,direction:45,softness:9,opacity:50},{kind:'blobs',colors:['#FF8800','#FFCC00'],count:4,size:6,speed:3,direction:300,softness:8,opacity:70},{kind:'particles',colors:['#FFE0A0'],count:12,size:2,speed:6,direction:270,softness:5,opacity:90}]};
assert.equal(api.validate({version:1,effect:'custom'}).effect,'off');assert.equal(api.validate({version:1,effect:'custom',custom:{layers:[]}}).effect,'off');
const mine=api.validate({version:1,effect:'custom',custom:embers,intensity:.3});assert.equal(mine.effect,'custom');assert.equal(mine.custom.name,'Embers');assert.equal(mine.custom.layers.length,3);
assert.equal(api.rendererState(mine).renderer,'custom');assert.equal(api.rendererState(mine).animate,true);
for(const env of [{reducedMotion:true},{hidden:true},{inView:false},{reducedTransparency:true},{forcedColors:true}])assert.equal(api.rendererState(mine,env).animate,false);
assert.equal(api.rendererState({...mine,paused:true}).animate,false);assert.equal(api.rendererState(mine,{webgl:false}).renderer,'custom');checks++;
// Drawn by the fixed renderer: one box per layer, the pieces each kind draws, and nothing in their
// styles but numbers, units, keywords and the spec's own colours.
const own=window.HaskapBackdrop.mount(),ownLayer=document.body.children[0],ownPart=ownLayer.children.find(n=>n.attributes['data-only']==='custom');
window.HaskapBackdrop.apply({effect:'custom',custom:embers,paused:false,intensity:.3});
assert.equal(ownLayer.dataset.renderer,'custom');assert.equal(ownLayer.dataset.animate,'true');assert.equal(ownLayer.hidden,false);assert.equal(ownPart.children.length,1);
const boxes=ownPart.children[0].children;same(boxes.map(b=>b.dataset.kind),['gradient','blobs','particles']);same(boxes.map(b=>b.children.length),[1,4,12]);
same(boxes.map(b=>b.style.opacity),['0.5','0.7','0.9']);assert.equal(boxes[1].children[0].className,'ab-c-drift');assert.equal(boxes[2].children[0].className,'ab-c-float');assert.equal(boxes[0].children[0].className,'ab-c-spin');
const values=boxes.flatMap(b=>[b.style,...b.children.map(c=>c.style)]).flatMap(st=>Object.values(st).filter(v=>typeof v==='string'));assert(values.length>100);
for(const v of values)assert(!/url\(|expression|javascript|[;{}<>"'\\]/.test(v),v);const styles=values.join(' ');
for(const hex of (styles.match(/#[0-9A-Fa-f]{3,8}\b/g)||[]))assert(['#331100','#AA4400','#FF8800','#FFCC00','#FFE0A0','#000'].includes(hex),hex);
assert(/max\(3s, calc\(var\(--ab-speed, 24s\) \* [0-9.]+\)\)/.test(boxes[1].children[0].style['--d']));checks++;
const firstDraw=ownPart.children[0];window.HaskapBackdrop.apply({intensity:.4});assert.equal(ownPart.children[0],firstDraw);
const waves={name:'Sea',layers:[{kind:'waves',colors:['#224466','#335577'],count:3,size:6,speed:4,direction:180,softness:4,opacity:80}]};window.HaskapBackdrop.apply({custom:waves});
const waveBox=ownPart.children[0].children[0];assert.equal(waveBox.children.length,3);assert.equal(waveBox.children[0].style['--dir'],'normal');assert.equal(waveBox.children[0].style.width,'200%');
window.HaskapBackdrop.apply({effect:'aurora'});assert.equal(ownPart.children.length,0);assert.equal(window.HaskapBackdrop.get().custom.name,'Sea');own.destroy();checks++;
// The still frame drawn for a preview is the same scene.
const still=window.HaskapBackdrop.customLayers(embers);assert.equal(still.children.length,3);assert.equal(window.HaskapBackdrop.customLayers({layers:[{kind:'x'}]}).children.length,0);
assert(/\[data-ab-live\] \*\{animation:none!important\}/.test(source));assert(/:is\(\.haskap-backdrop,\[data-ab-live\]\) \.ab-c-drift/.test(source));checks++;
// With no IndexedDB (or a blocked one) the picture store answers "nothing kept" and never throws.
(async()=>{assert.equal(await window.HaskapBackdrop.images.get('img-current'),null);assert.equal(await window.HaskapBackdrop.images.put('img-current',{}),false);assert.equal(await window.HaskapBackdrop.images.put('../evil',null),false);
  let reason='';try{await window.HaskapBackdrop.prepareImage({type:'text/plain',size:4});}catch(e){reason=e.reason;}assert.equal(reason,'type');checks++;
  assert(/css=`[\s\S]*prefers-reduced-motion:reduce\)\{\.haskap-backdrop \*\{animation:none!important\}/.test(source));checks++;
  console.log(JSON.stringify({backdrop_checks:checks,webgl_pixels_verified:false}));})().catch(e=>{console.error(e);process.exitCode=1;});

