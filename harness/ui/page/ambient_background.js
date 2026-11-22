// harness/ui/page/ambient_background.js
// Purpose: The page's background: none (the default), one of the animations (Aurora, Silk,
//   Tide, Bokeh), an animation of the person's own ("Make your own", or one a described theme
//   brought) or a picture of the person's own, dimmed and blurred to taste.
//   An animation of one's own is data only (CUSTOM below): one to three layers, each a kind from
//   a fixed list with up to three hex colours and whole numbers within bounds, drawn by the
//   fixed renderer here (customLayers). No code, CSS or link from a person or a model is ever
//   run or inserted: only checked numbers, kinds and #RRGGBB colours reach the page.
//   Every animation moves only by transform and opacity (Silk by one small WebGL pass), shows a
//   still frame when the system asks for reduced motion, and stops while the tab is hidden.
//   A picture is kept in this browser's IndexedDB (scaled to at most 2560 px and 3 MB); when
//   that storage is unavailable the page simply has no picture.
// Used by: Appearance (page/appearance_studio.js, page/theme_wizard.js) and production page
//   assembly.
// No network, framework or execution access.
(() => {
  'use strict';
  const KEY = 'haskap_backdrop_v1', listeners = new Set();
  // A choice no longer offered (Dot grid, Fireflies, Gradient mesh, Constellation, Rain on glass,
  // Contours) loads as None, like any other name not in this list.
  const EFFECTS=['off','aurora','silk','tide','bokeh','custom','image'];
  // How strongly each animation shows at a given intensity (the lighter ones need more).
  const GAIN={aurora:1,silk:1,tide:1.3,bokeh:1.4,custom:2};
  // An animation of one's own: the kinds (with the most of each one layer draws), the bounds of
  // every number, their defaults, and how many layers, colours and name characters. Kept as
  // JSON so harness/ui/theme_maker.py (CUSTOM_*) can be checked against it.
  const CUSTOM={"kinds":{"blobs":5,"particles":20,"waves":3,"gradient":1},"bounds":{"count":[1,20],"size":[1,10],"speed":[1,10],"direction":[0,359],"softness":[0,10],"opacity":[5,100]},"defaults":{"count":3,"size":5,"speed":5,"direction":0,"softness":6,"opacity":60},"layers":3,"colors":3,"name":40};
  const HEX=/^#[0-9a-f]{6}$/i;
  // Returns: raw as an animation of one's own ({name, layers}), every number a whole number
  //   within its bounds (a direction turned round), every colour #RRGGBB; a layer of an unknown
  //   kind or with no colour is dropped; null when no layer is left.
  function validateCustom(raw){
    if(!raw||typeof raw!=='object'||!Array.isArray(raw.layers))return null;
    const layers=[];
    for(const layer of raw.layers.slice(0,12)){
      if(layers.length>=CUSTOM.layers)break;
      if(!layer||typeof layer!=='object'||!Object.hasOwn(CUSTOM.kinds,layer.kind))continue;
      const colors=(Array.isArray(layer.colors)?layer.colors:[]).filter(c=>typeof c==='string'&&HEX.test(c)).slice(0,CUSTOM.colors).map(c=>c.toUpperCase());
      if(!colors.length)continue;
      const out={kind:layer.kind,colors};
      for(const [key,[min,max]] of Object.entries(CUSTOM.bounds)){
        const top=key==='count'?CUSTOM.kinds[layer.kind]:max,v=layer[key];
        const n=typeof v==='number'&&Number.isFinite(v)?Math.round(v):Math.min(CUSTOM.defaults[key],top);
        out[key]=key==='direction'?((n%360)+360)%360:Math.min(top,Math.max(min,n));
      }
      layers.push(out);
    }
    if(!layers.length)return null;
    const name=typeof raw.name==='string'?raw.name.replace(/[\u0000-\u001f\u007f]/g,' ').split(/\s+/).filter(Boolean).join(' ').slice(0,CUSTOM.name).trim():'';
    return {name:name||'My animation',layers};
  }
  const defaults = () => ({version:1,effect:'off',colors:['#6F8F82','#72709C','#8296B5'],intensity:0.25,speed:24,paused:false,image:'',dim:30,blur:0});
  const copy = value => JSON.parse(JSON.stringify(value));
  function validate(raw) {
    const out=defaults(); if(!raw || raw.version!==1)return out;
    if(EFFECTS.includes(raw.effect))out.effect=raw.effect;
    if(Array.isArray(raw.colors))out.colors=out.colors.map((c,i)=>typeof raw.colors[i]==='string'&&/^#[0-9a-f]{6}$/i.test(raw.colors[i])?raw.colors[i].toUpperCase():c);
    for(const [key,min,max] of [['intensity',0,.6],['speed',8,60],['dim',0,80],['blur',0,24]])if(typeof raw[key]==='number'&&Number.isFinite(raw[key]))out[key]=Math.min(max,Math.max(min,raw[key]));
    if(typeof raw.paused==='boolean')out.paused=raw.paused;
    if(typeof raw.image==='string'&&/^img-[a-z0-9-]{1,64}$/.test(raw.image))out.image=raw.image;
    const custom=validateCustom(raw.custom);if(custom)out.custom=custom;
    // A picture background names the picture it shows; an animation of one's own, its layers.
    if(out.effect==='image'&&!out.image)out.effect='off';
    if(out.effect==='custom'&&!out.custom)out.effect='off';
    return out;
  }
  let prefs; try{prefs=validate(JSON.parse(localStorage.getItem(KEY)||'null'));}catch(_){prefs=defaults();}
  let instance=null;
  function publish(){if(instance)instance.refresh();for(const fn of listeners)fn(copy(prefs));
    if(typeof window.CustomEvent==='function')window.dispatchEvent(new CustomEvent('haskap-backdrop-change',{detail:copy(prefs)}));}
  function apply(partial={}){prefs=validate({...prefs,...partial,version:1});try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){}publish();return copy(prefs);}
  function reset(){prefs=defaults();try{localStorage.removeItem(KEY);}catch(_){}publish();return copy(prefs);}
  function subscribe(fn){listeners.add(fn);return()=>listeners.delete(fn);}
  // Pure policy shared by the actual renderer and state tests. No clock runs when Off, hidden,
  // offscreen, in forced colors, or (for an animation) with reduced transparency. A picture
  // shows once it has loaded (env.image true) and never animates.
  function rendererState(value,env={}){
    const p=validate(value);
    const enabled=p.effect!=='off'&&!env.forcedColors&&(p.effect==='image'?env.image===true:p.intensity>0&&!env.reducedTransparency);
    const visible=enabled&&!env.hidden&&env.inView!==false;
    const renderer=!enabled?'off':p.effect==='silk'?(env.webgl!==false?'silk':'aurora'):p.effect;
    return {enabled,visible,renderer,animate:visible&&renderer!=='image'&&!p.paused&&!env.reducedMotion};
  }
  // ---- Pictures, kept in IndexedDB. Every call is guarded: blocked storage gives null/false.
  const DB='haskap-appearance',STORE='images';
  function openDB(){return new Promise(resolve=>{try{if(typeof indexedDB==='undefined'||!indexedDB){resolve(null);return;}const req=indexedDB.open(DB,1);
    req.onupgradeneeded=()=>{try{req.result.createObjectStore(STORE);}catch(_){}};req.onsuccess=()=>resolve(req.result);req.onerror=()=>resolve(null);req.onblocked=()=>resolve(null);}catch(_){resolve(null);}});}
  async function inStore(mode,fn){const db=await openDB();if(!db)return undefined;
    return new Promise(resolve=>{let out;try{const t=db.transaction(STORE,mode);const req=fn(t.objectStore(STORE));req.onsuccess=()=>{out=req.result;};
      t.oncomplete=()=>{try{db.close();}catch(_){}resolve(out===undefined?null:out);};t.onerror=t.onabort=()=>{try{db.close();}catch(_){}resolve(undefined);};}catch(_){try{db.close();}catch(__){}resolve(undefined);}});}
  const images={
    // Returns: true when blob was kept under key.
    async put(key,blob){if(!/^img-[a-z0-9-]{1,64}$/.test(key)||typeof Blob==='undefined'||!(blob instanceof Blob))return false;const r=await inStore('readwrite',s=>s.put(blob,key));if(r!==undefined)forget(key);return r!==undefined;},
    // Returns: the picture kept under key, or null.
    async get(key){if(!/^img-[a-z0-9-]{1,64}$/.test(key))return null;const r=await inStore('readonly',s=>s.get(key));return typeof Blob!=='undefined'&&r instanceof Blob?r:null;},
    async remove(key){if(!/^img-[a-z0-9-]{1,64}$/.test(key))return false;forget(key);return (await inStore('readwrite',s=>s.delete(key)))!==undefined;},
    async copy(from,to){const blob=await images.get(from);return blob?images.put(to,blob):false;}
  };
  const cache=new Map();
  // A picture changed or removed under key: decoded again when next shown.
  function forget(key){cache.delete(key);if(instance)instance.forget(key);}
  const LIMIT_SIDE=2560,LIMIT_BYTES=3*1024*1024,TYPES=['image/jpeg','image/png','image/webp'];
  // Turns a chosen file into a picture fit to keep: JPEG, PNG or WebP only; at most 2560 px on
  // its long side and 3 MB, scaled and re-encoded when larger.
  // Returns: a Blob. Errors: Error with .reason 'type', 'unreadable' or 'large'.
  async function prepareImage(file){
    const fail=reason=>{const e=new Error(reason);e.reason=reason;return e;};
    if(!file||!TYPES.includes(file.type))throw fail('type');
    if(file.size>60*1024*1024)throw fail('large');
    let bitmap;try{bitmap=await decode(file);}catch(_){throw fail('unreadable');}
    const w=bitmap.width,h=bitmap.height;if(!w||!h)throw fail('unreadable');
    if(Math.max(w,h)<=LIMIT_SIDE&&file.size<=LIMIT_BYTES){bitmap.close?.();return file;}
    let scale=Math.min(1,LIMIT_SIDE/Math.max(w,h));
    for(let attempt=0;attempt<6;attempt++){
      const canvas=document.createElement('canvas');canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
      const ctx=canvas.getContext('2d');ctx.fillStyle='#FFFFFF';ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
      for(const quality of [.86,.72]){
        let blob=await new Promise(r=>canvas.toBlob(r,'image/webp',quality));
        if(!blob||blob.type!=='image/webp')blob=await new Promise(r=>canvas.toBlob(r,'image/jpeg',quality));
        if(blob&&blob.size<=LIMIT_BYTES){bitmap.close?.();return blob;}
      }
      scale*=.8;
    }
    bitmap.close?.();throw fail('large');
  }
  async function decode(blob){
    if(typeof createImageBitmap==='function')return createImageBitmap(blob);
    const url=URL.createObjectURL(blob);
    try{const img=new Image();img.src=url;await img.decode();return img;}finally{URL.revokeObjectURL(url);}
  }
  const css=`
.haskap-backdrop{position:fixed;inset:0;z-index:0;overflow:hidden;pointer-events:none;isolation:isolate;contain:strict}
.haskap-backdrop[hidden]{display:none}.haskap-backdrop~.app,.haskap-backdrop~.demo-banner{position:relative;z-index:1}
.haskap-backdrop canvas{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.haskap-backdrop>[data-only]{display:none}
.haskap-backdrop[data-renderer=aurora]>[data-only~=aurora],.haskap-backdrop[data-renderer=silk]>[data-only~=silk],.haskap-backdrop[data-renderer=tide]>[data-only~=tide],.haskap-backdrop[data-renderer=image]>[data-only~=image],.haskap-backdrop[data-renderer=bokeh]>[data-only~=bokeh],.haskap-backdrop[data-renderer=custom]>[data-only~=custom]{display:block}
.haskap-backdrop-lights{position:absolute;inset:-24%;pointer-events:none}
.haskap-backdrop-light{position:absolute;inset:0;background:radial-gradient(ellipse at 30% 35%,var(--ab-a),transparent 57%);opacity:.7;transform:translate3d(-6%,2%,0) rotate(-12deg) scale(1.1)}
.haskap-backdrop-light:nth-child(2){background:radial-gradient(ellipse at 70% 62%,var(--ab-b),transparent 55%);transform:translate3d(6%,-3%,0) rotate(15deg) scale(1.08)}
.haskap-backdrop-light:nth-child(3){background:radial-gradient(ellipse at 58% 20%,var(--ab-c),transparent 53%);transform:translate3d(2%,5%,0) rotate(-5deg) scale(1.14)}
.haskap-backdrop-tide{position:absolute;left:0;right:0;bottom:0;height:62%}
.haskap-backdrop-wave{position:absolute;left:0;bottom:0;width:200%;height:100%;color:var(--ab-a);will-change:transform}
.haskap-backdrop-wave svg{display:block;width:100%;height:100%}
.haskap-backdrop-wave:nth-child(2){height:78%;color:var(--ab-b);opacity:.8}.haskap-backdrop-wave:nth-child(3){height:52%;color:var(--ab-c);opacity:.7}
.haskap-backdrop-bokeh{position:absolute;inset:0}
.haskap-backdrop-orb{position:absolute;width:var(--s);height:var(--s);border-radius:50%;background:radial-gradient(circle,var(--c) 0 52%,transparent 70%);box-shadow:inset 0 0 0 1px var(--c);opacity:.55;will-change:transform,opacity}
.haskap-backdrop-custom,.ab-custom{position:absolute;inset:0;overflow:hidden}
.haskap-backdrop-picture{position:absolute;inset:0}
.haskap-backdrop-picture canvas{transform:scale(var(--ab-zoom,1))}
.haskap-backdrop-dim{position:absolute;inset:0;background:var(--bg);opacity:var(--ab-dim,0)}
.haskap-backdrop[data-animate=false] *{animation-play-state:paused!important}
@media(prefers-reduced-motion:no-preference){
.haskap-backdrop-light{animation:ab-drift-a var(--ab-speed,24s) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.27)}.haskap-backdrop-light:nth-child(2){animation:ab-drift-b calc(var(--ab-speed,24s) * 1.31) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.63)}.haskap-backdrop-light:nth-child(3){animation:ab-drift-c calc(var(--ab-speed,24s) * 1.73) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.91)}
.haskap-backdrop-wave{animation:ab-tide calc(var(--ab-speed,24s) * 1.2) linear infinite}.haskap-backdrop-wave:nth-child(2){animation-duration:calc(var(--ab-speed,24s) * .9);animation-direction:reverse}.haskap-backdrop-wave:nth-child(3){animation-duration:calc(var(--ab-speed,24s) * .65)}
.haskap-backdrop-orb{animation:ab-bokeh calc(var(--ab-speed,24s) * var(--k)) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * var(--k) * -.4)}
:is(.haskap-backdrop,[data-ab-live]) .ab-c-drift{animation:ab-c-drift var(--d) ease-in-out infinite;animation-delay:calc(var(--d) * var(--k) * -1)}
:is(.haskap-backdrop,[data-ab-live]) .ab-c-float{animation:ab-c-float var(--d) ease-in-out infinite alternate,ab-c-glow var(--d2) ease-in-out infinite alternate;animation-delay:calc(var(--d) * var(--k) * -1),calc(var(--d2) * var(--k) * -1)}
:is(.haskap-backdrop,[data-ab-live]) .ab-c-flow{animation:ab-c-flow var(--d) linear infinite;animation-direction:var(--dir,normal)}
:is(.haskap-backdrop,[data-ab-live]) .ab-c-spin{animation:ab-c-spin var(--d) linear infinite}}
@keyframes ab-drift-a{50%{transform:translate3d(9%,-7%,0) rotate(12deg) scale(1.22)}}
@keyframes ab-drift-b{50%{transform:translate3d(-8%,8%,0) rotate(-9deg) scale(1.2)}}
@keyframes ab-drift-c{50%{transform:translate3d(-5%,-9%,0) rotate(11deg) scale(1.04)}}
@keyframes ab-tide{to{transform:translate3d(-50%,0,0)}}
@keyframes ab-bokeh{50%{transform:translate3d(var(--dx),var(--dy),0) scale(1.12);opacity:.95}}
@keyframes ab-c-drift{50%{transform:translate3d(var(--dx),var(--dy),0) scale(var(--sc))}}
@keyframes ab-c-float{to{transform:translate3d(var(--dx),var(--dy),0)}}@keyframes ab-c-glow{from{opacity:.3}to{opacity:1}}
@keyframes ab-c-flow{to{transform:translate3d(-50%,0,0)}}
@keyframes ab-c-spin{from{transform:translate(-50%,-50%) rotate(0deg)}to{transform:translate(-50%,-50%) rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.haskap-backdrop *{animation:none!important}[data-ab-live] *{animation:none!important}}
@media(forced-colors:active){.haskap-backdrop{display:none!important}}
@media(prefers-reduced-transparency:reduce){.haskap-backdrop:not([data-renderer=image]){display:none!important}}
`;
  const vertex=`attribute vec2 aPosition;void main(){gl_Position=vec4(aPosition,0.,1.);}`;
  // Analytic periodic domain warping: no textures, fbm loops or blur passes.
  // Transparent output leaves the user's actual page background intact.
  const fragment=`precision mediump float;uniform vec2 uResolution;uniform float uPhase;uniform vec3 uA;uniform vec3 uB;uniform vec3 uC;
void main(){vec2 uv=gl_FragCoord.xy/uResolution;vec2 p=(uv-.5)*vec2(uResolution.x/uResolution.y,1.);float warp=sin(p.y*3.6+sin(p.x*2.4+uPhase))*.45;
float ribbon=sin(p.x*3.7+warp+sin(uPhase)*.7);float fold=sin(p.y*4.1+cos(uPhase)*.65+ribbon*.8);float silk=pow(.5+.5*sin(ribbon*3.+fold*1.6),2.);
vec3 col=mix(uA,uB,smoothstep(-1.,1.,fold));col=mix(col,uC,smoothstep(.1,.95,silk)*.7);float alpha=(.1+silk*.4)*(1.-smoothstep(.1,1.3,length(p*.65)));gl_FragColor=vec4(col,alpha);}`;
  function webgl(canvas){
    let gl;try{gl=canvas.getContext('webgl',{alpha:true,premultipliedAlpha:false,antialias:false,depth:false,stencil:false,powerPreference:'low-power',preserveDrawingBuffer:false});}catch(_){return null;}
    if(!gl)return null;
    const shaders=[],program=gl.createProgram();let buffer=null;
    const dispose=()=>{if(buffer)gl.deleteBuffer(buffer);for(const shader of shaders)gl.deleteShader(shader);if(program)gl.deleteProgram(program);};
    try{
      for(const [kind,source] of [[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,fragment]]){
        const shader=gl.createShader(kind);shaders.push(shader);gl.shaderSource(shader,source);gl.compileShader(shader);
        if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS))throw Error('Shader unavailable');gl.attachShader(program,shader);
      }
      gl.linkProgram(program);if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error('Shader unavailable');
      gl.useProgram(program);buffer=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
      gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
      const position=gl.getAttribLocation(program,'aPosition');gl.enableVertexAttribArray(position);gl.vertexAttribPointer(position,2,gl.FLOAT,false,0,0);
      const loc=Object.fromEntries(['uResolution','uPhase','uA','uB','uC'].map(key=>[key,gl.getUniformLocation(program,key)]));
      return {draw(phase,colors){gl.viewport(0,0,canvas.width,canvas.height);gl.useProgram(program);gl.uniform2f(loc.uResolution,canvas.width,canvas.height);gl.uniform1f(loc.uPhase,phase);
        colors.forEach((hex,i)=>gl.uniform3fv(loc[['uA','uB','uC'][i]],hex.slice(1).match(/../g).map(n=>parseInt(n,16)/255)));gl.drawArrays(gl.TRIANGLES,0,3);},dispose};
    }catch(_){dispose();return null;}
  }
  // Bokeh: [left %, top %, size px, colour, pace, drift x, drift y].
  const ORBS=[[10,20,120,0,1.2,30,-20],[28,70,80,1,1.5,-25,20],[45,30,160,2,1.0,20,25],[62,75,100,0,1.3,-30,-15],[78,25,140,1,1.1,25,20],[90,60,70,2,1.6,-20,-25],[20,45,60,2,1.4,15,-30],[70,48,90,0,1.25,-15,25]];
  const NS='http://www.w3.org/2000/svg';
  // ---- An animation of one's own, drawn from its spec (validateCustom) and nothing else.
  // The same scene every visit: places and paces come from a small seeded generator.
  function seeded(seed){let a=seed>>>0;return()=>{a=(a+0x6D2B79F5)>>>0;let t=a;t=Math.imul(t^(t>>>15),t|1);t^=t+Math.imul(t^(t>>>7),t|61);return ((t^(t>>>14))>>>0)/4294967296;};}
  // Speed 1 to 10: the share of the background's cycle (One cycle takes) one movement takes.
  const PACE=[2.6,2.1,1.7,1.4,1.2,1,.85,.7,.58,.48];
  const styled=(node,values)=>{for(const [k,v] of Object.entries(values))node.style.setProperty(k,v);return node;};
  // Returns: a still scene of spec's layers (a div). Inside the page's background, or a node
  //   marked data-ab-live, it moves: transform and opacity only, never faster than one movement
  //   in 3 seconds. Only validated numbers and #RRGGBB colours are written into its styles.
  function customLayers(raw){
    const spec=validateCustom(raw),root=document.createElement('div');root.className='ab-custom';
    if(!spec)return root;
    spec.layers.forEach((L,li)=>{
      const box=styled(document.createElement('div'),{position:'absolute',inset:'0',overflow:'hidden',opacity:String(L.opacity/100)});
      box.className='ab-c-layer';box.dataset.kind=L.kind;
      const rand=seeded(li*7919+L.count*131+L.size*17+L.direction*3+L.colors.length);
      const rad=L.direction*Math.PI/180,ux=Math.cos(rad),uy=Math.sin(rad),soft=L.softness/10,color=i=>L.colors[i%L.colors.length];
      const time=k=>'max(3s, calc(var(--ab-speed, 24s) * '+(PACE[L.speed-1]*k).toFixed(3)+'))';
      const piece=(cls,values)=>{const n=styled(document.createElement('div'),{position:'absolute',...values});n.className=cls;box.append(n);return n;};
      if(L.kind==='blobs')for(let i=0;i<L.count;i++){
        // Drifting soft blobs: 15% to 60% of the width across, out along the direction and back.
        const w=10+L.size*5,far=20+rand()*25,side=(rand()-.5)*20;
        piece('ab-c-drift',{left:(rand()*100).toFixed(1)+'%',top:(rand()*100).toFixed(1)+'%',width:w+'%','aspect-ratio':'1','margin-left':(-w/2)+'%','margin-top':(-w/2)+'%','border-radius':'50%',
          background:'radial-gradient(circle closest-side, '+color(i)+' '+Math.round((1-soft)*90)+'%, transparent 100%)',
          '--dx':(ux*far-uy*side).toFixed(1)+'%','--dy':(uy*far+ux*side).toFixed(1)+'%','--sc':(1.05+rand()*.15).toFixed(2),'--d':time(1+rand()*.6),'--k':rand().toFixed(2)});
      }
      else if(L.kind==='particles')for(let i=0;i<L.count;i++){
        // Floating dots: 4 to 22 pixels, gliding along the direction and back, brightening.
        const d=2+L.size*2,far=40+L.size*6+rand()*60;
        piece('ab-c-float',{left:(rand()*100).toFixed(1)+'%',top:(rand()*100).toFixed(1)+'%',width:d+'px',height:d+'px','border-radius':'50%',
          background:'radial-gradient(circle closest-side, '+color(i)+' '+Math.round((1-soft)*80)+'%, transparent 100%)',
          '--dx':Math.round(ux*far)+'px','--dy':Math.round(uy*far)+'px','--d':time(.5+rand()*.5),'--d2':time(.2+rand()*.15),'--k':rand().toFixed(2)});
      }
      else if(L.kind==='waves')for(let i=0;i<L.count;i++){
        // Waves along the bottom: a row of soft crests twice the width, sliding one width and
        // starting over (seamless: one width holds a whole number of crests).
        const crests=Math.min(5,Math.max(2,5-Math.floor(L.size/3))),high=(15+L.size*4.5)*(1-i*.22);
        piece('ab-c-flow',{left:'0',bottom:'0',width:'200%',height:high.toFixed(1)+'%',opacity:String(1-i*.2),
          background:'radial-gradient(ellipse farthest-side at 50% 100%, '+color(i)+' '+Math.round((1-soft)*92)+'%, transparent 100%) '+(i*31)+'% 100% / '+(100/(2*crests)).toFixed(4)+'% 100% repeat-x',
          '--d':time(1.2+i*.35),'--dir':ux<0?'normal':'reverse'});
      }
      else{
        // A slowly turning gradient, starting at the direction's angle, faded at its edge.
        const outer=40+L.size*6,inner=Math.round(outer*(1-soft)),mask='radial-gradient(ellipse at 50% 50%, #000 '+inner+'%, transparent '+outer+'%)';
        styled(box,{'-webkit-mask':mask,mask});
        const stops=L.colors.length>1?[...L.colors,L.colors[0]]:[L.colors[0],'transparent',L.colors[0]];
        piece('ab-c-spin',{left:'50%',top:'50%',width:'max(150%, 150vh)','aspect-ratio':'1',transform:'translate(-50%, -50%)',
          background:'conic-gradient(from '+L.direction+'deg, '+stops.join(', ')+')','--d':time(4)});
      }
      root.append(box);
    });
    return root;
  }
  function scene(layer){
    const part=(cls,only)=>{const node=document.createElement('div');node.className=cls;node.setAttribute('data-only',only);return node;};
    const lights=part('haskap-backdrop-lights','aurora');
    for(let i=0;i<3;i++){const light=document.createElement('div');light.className='haskap-backdrop-light';lights.append(light);}
    const canvas=document.createElement('canvas');canvas.setAttribute('aria-hidden','true');
    layer.append(lights,canvas);
    const tide=part('haskap-backdrop-tide','tide');
    // One seamless wave 1440 units long, drawn twice side by side so a half-width slide loops.
    const wave='M0 160C240 100 480 100 720 160S1200 220 1440 160L1440 320L0 320Z';
    for(let i=0;i<3;i++){const box=document.createElement('div');box.className='haskap-backdrop-wave';
      if(document.createElementNS){const svg=document.createElementNS(NS,'svg');svg.setAttribute('viewBox','0 0 2880 320');svg.setAttribute('preserveAspectRatio','none');
        for(const dx of [0,1440]){const path=document.createElementNS(NS,'path');path.setAttribute('d',wave);path.setAttribute('transform','translate('+dx+' 0)');path.setAttribute('fill','currentColor');path.setAttribute('fill-opacity','.42');svg.append(path);}
        box.append(svg);}
      tide.append(box);}
    // Bokeh: large soft discs of out-of-focus light, drifting and brightening.
    const bokeh=part('haskap-backdrop-bokeh','bokeh');
    for(const [x,y,sz,c,k,dx,dy] of ORBS){const o=document.createElement('div');o.className='haskap-backdrop-orb';o.style.left=x+'%';o.style.top=y+'%';
      for(const [name,value] of [['--s',sz+'px'],['--c','var(--ab-'+'abc'[c]+')'],['--k',String(k)],['--dx',dx+'px'],['--dy',dy+'px']])o.style.setProperty(name,value);bokeh.append(o);}
    // An animation of one's own: drawn into this part when chosen (mount's refresh).
    const custom=part('haskap-backdrop-custom','custom');
    const picture=part('haskap-backdrop-picture','image');const photo=document.createElement('canvas');photo.setAttribute('aria-hidden','true');picture.append(photo);
    const dim=part('haskap-backdrop-dim','image');
    layer.append(tide,bokeh,custom,picture,dim);
    return {canvas,photo,custom};
  }
  function mount(container=document.body){
    if(instance)instance.destroy();
    ensureCSS();
    const layer=document.createElement('div');layer.className='haskap-backdrop';layer.setAttribute('aria-hidden','true');layer.setAttribute('inert','');
    const {canvas,photo,custom}=scene(layer);container.prepend(layer);
    // The animation of one's own drawn in the custom part, by its spec ('' when none is).
    let customDrawn='';
    const media=query=>typeof window.matchMedia==='function'?window.matchMedia(query):{matches:false};
    const reduced=media('(prefers-reduced-motion: reduce)'),transparency=media('(prefers-reduced-transparency: reduce)'),forced=media('(forced-colors: active)');
    let renderer=null,failed=false,failureReason='',raf=0,wait=0,last=0,phase=0,lastDraw=-Infinity,inView=true,destroyed=false,observer=null,state;
    // The picture in use: its key, the decoded image (or null while loading or missing).
    let picture={key:'',image:null,loading:false,done:false,drawn:''};
    const stop=()=>{if(raf)window.cancelAnimationFrame(raf);raf=0;if(wait)clearTimeout(wait);wait=0;last=0;};
    const release=()=>{if(renderer)renderer.dispose();renderer=null;};
    function size(){const w=Math.max(1,window.innerWidth||1),h=Math.max(1,window.innerHeight||1);
      const ratio=Math.min(window.devicePixelRatio||1,1.5,960/w,640/h);canvas.width=Math.max(1,Math.round(w*ratio));canvas.height=Math.max(1,Math.round(h*ratio));}
    function draw(){if(renderer)renderer.draw(phase,prefs.colors);}
    function frame(now){raf=0;if(destroyed||!state.animate||state.renderer!=='silk')return;
      if(last)phase=(phase+Math.min((now-last)/1000,.1)/prefs.speed*Math.PI*2)%(Math.PI*2);last=now;
      // ~30 fps: the next frame is asked for only ~31 ms after this draw (it lands on the following
      // vsync), so the compositor is not woken at the display's full rate (60-120 Hz) for frames
      // that would draw nothing. The wall clock decides, as some hosts pass a stale frame time.
      const real=performance.now();if(real-lastDraw>=30){draw();lastDraw=real;}
      wait=setTimeout(()=>{wait=0;if(!destroyed&&state.animate&&state.renderer==='silk')raf=window.requestAnimationFrame(frame);},Math.max(0,lastDraw+31-performance.now()));}
    // Loads the picture prefs name (once per key) and draws again when it is ready.
    function loadPicture(){
      const key=prefs.effect==='image'?prefs.image:'';
      if(key===picture.key&&(picture.loading||picture.done))return;
      picture={key,image:null,loading:!!key,done:!key,drawn:''};if(!key)return;
      (async()=>{let image=null;try{let blob=cache.get(key);if(!blob){blob=await images.get(key);if(blob)cache.set(key,blob);}if(blob)image=await decode(blob);}catch(_){image=null;}
        if(destroyed||picture.key!==key)return;picture.image=image;picture.loading=false;picture.done=true;refresh();})();
    }
    // Draws the picture to cover the window, blurred as asked (on the canvas, once per change).
    function paintPicture(){
      const image=picture.image;if(!image)return;
      const w=Math.max(1,window.innerWidth||1),h=Math.max(1,window.innerHeight||1),ratio=Math.min(window.devicePixelRatio||1,2);
      const signature=[picture.key,w,h,ratio,prefs.blur].join(':');if(picture.drawn===signature)return;picture.drawn=signature;
      photo.width=Math.round(w*ratio);photo.height=Math.round(h*ratio);
      const ctx=photo.getContext&&photo.getContext('2d');if(!ctx)return;
      const iw=image.width,ih=image.height,scale=Math.max(photo.width/iw,photo.height/ih),dw=iw*scale,dh=ih*scale,dx=(photo.width-dw)/2,dy=(photo.height-dh)/2;
      const blur=prefs.blur*ratio;
      if(blur&&'filter' in ctx){ctx.filter='blur('+blur+'px)';ctx.drawImage(image,dx,dy,dw,dh);ctx.filter='none';}
      else if(blur){// No canvas filter here (older WebKit): draw small, then smooth it back up.
        const f=Math.max(1,blur/2),tmp=document.createElement('canvas');tmp.width=Math.max(1,Math.round(photo.width/f));tmp.height=Math.max(1,Math.round(photo.height/f));
        const t=tmp.getContext('2d');t.imageSmoothingQuality='high';t.drawImage(image,dx/f,dy/f,dw/f,dh/f);ctx.imageSmoothingQuality='high';ctx.drawImage(tmp,0,0,photo.width,photo.height);}
      else ctx.drawImage(image,dx,dy,dw,dh);
      layer.style.setProperty('--ab-zoom',blur?String(1+Math.min(.08,prefs.blur/300)):'1');
    }
    function refresh(){if(destroyed)return;stop();
      loadPicture();
      const env=()=>({hidden:document.hidden,inView,reducedMotion:reduced.matches,reducedTransparency:transparency.matches,forcedColors:forced.matches,webgl:!failed,image:!!picture.image});
      state=rendererState(prefs,env());
      layer.hidden=!state.visible;layer.dataset.animate=String(state.animate);
      layer.style.opacity=String(state.renderer==='image'?1:Math.min(1,prefs.intensity*(GAIN[state.renderer]||1)));layer.style.setProperty('--ab-speed',prefs.speed+'s');
      layer.style.setProperty('--ab-dim',String(prefs.dim/100));
      ['--ab-a','--ab-b','--ab-c'].forEach((key,i)=>layer.style.setProperty(key,prefs.colors[i]));
      if(state.renderer==='silk'&&state.visible&&!renderer){renderer=webgl(canvas);if(!renderer){failed=true;failureReason='webgl-unavailable';state=rendererState(prefs,env());}}
      layer.dataset.renderer=state.renderer;layer.dataset.fallback=prefs.effect==='silk'&&failed?failureReason:'';canvas.hidden=state.renderer!=='silk';
      if(!state.enabled||prefs.effect!=='silk')release();
      if(state.visible&&state.renderer==='silk'){size();draw();if(state.animate)raf=window.requestAnimationFrame(frame);}
      if(state.visible&&state.renderer==='image')paintPicture();
      // Drawn again only when its spec changes; let go when another background is in use.
      const wanted=state.visible&&state.renderer==='custom'?JSON.stringify(prefs.custom):'';
      if(wanted!==customDrawn){if(custom.replaceChildren)custom.replaceChildren();else custom.children=[];if(wanted)custom.append(customLayers(prefs.custom));customDrawn=wanted;}
    }
    function lost(event){event.preventDefault();stop();release();failed=true;failureReason='webgl-context-lost';refresh();}
    function restored(){failed=false;failureReason='';refresh();}
    canvas.addEventListener('webglcontextlost',lost);canvas.addEventListener('webglcontextrestored',restored);
    const bindings=[];for(const [target,event] of [[document,'visibilitychange'],[window,'resize'],[reduced,'change'],[transparency,'change'],[forced,'change']]){
      if(target.addEventListener){target.addEventListener(event,refresh);bindings.push(()=>target.removeEventListener(event,refresh));}
      else if(target.addListener){target.addListener(refresh);bindings.push(()=>target.removeListener(refresh));}
    }
    if(typeof window.IntersectionObserver==='function'){
      observer=new window.IntersectionObserver(entries=>{inView=entries[0]?.isIntersecting!==false;refresh();});
      // Observe the stable workspace, never the layer we hide when Off.
      // Observing that layer traps it offscreen and prevents later activation.
      observer.observe(container);
    }
    const api={refresh,destroy(){if(destroyed)return;destroyed=true;stop();release();bindings.forEach(fn=>fn());if(observer)observer.disconnect();canvas.removeEventListener('webglcontextlost',lost);canvas.removeEventListener('webglcontextrestored',restored);layer.remove();if(instance===api)instance=null;},
      state:()=>({...state,picture:!!picture.image,loading:picture.loading}),
      forget(key){if(picture.key===key){picture={key:'',image:null,loading:false,done:false,drawn:''};refresh();}}};
    instance=api;refresh();return api;
  }
  // The styles the scene needs (also for a preview drawn outside the page's background).
  function ensureCSS(){if(!document.getElementById('haskap-backdrop-css')){const style=document.createElement('style');style.id='haskap-backdrop-css';style.textContent=css;document.head.append(style);}}
  window.HaskapBackdrop=Object.freeze({get:()=>copy(prefs),apply,reset,validate,rendererState,mount,subscribe,images:Object.freeze(images),prepareImage,effects:()=>[...EFFECTS],
    validateCustom,customLayers:spec=>{ensureCSS();return customLayers(spec);},customLimits:()=>copy(CUSTOM),gain:()=>({...GAIN}),
    state:()=>instance?instance.state():null,limits:Object.freeze({side:LIMIT_SIDE,bytes:LIMIT_BYTES,types:[...TYPES]})});
  // The module is assembled after the body. Mount once at startup so a saved background
  // appears on Home without opening Settings; None (the default) draws nothing.
  if(document.body)mount(document.body);
})();
