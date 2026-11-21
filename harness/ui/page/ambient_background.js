// harness/ui/page/ambient_background.js
// Purpose: The page's background: none (the default), one of the animations (Aurora, Silk,
//   Tide, Dot grid, Fireflies, Gradient mesh, Constellation, Rain on glass, Contours, Bokeh) or a
//   picture of the person's own, dimmed and blurred to taste.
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
  const EFFECTS=['off','aurora','silk','tide','grid','fireflies','mesh','constellation','rain','contours','bokeh','image'];
  // How strongly each animation shows at a given intensity (the lighter ones need more).
  const GAIN={aurora:1,silk:1,tide:1.3,grid:1.6,fireflies:1.8,mesh:1.1,constellation:1.9,rain:1.7,contours:1.8,bokeh:1.4};
  const defaults = () => ({version:1,effect:'off',colors:['#6F8F82','#72709C','#8296B5'],intensity:0.25,speed:24,paused:false,image:'',dim:30,blur:0});
  const copy = value => JSON.parse(JSON.stringify(value));
  function validate(raw) {
    const out=defaults(); if(!raw || raw.version!==1)return out;
    if(EFFECTS.includes(raw.effect))out.effect=raw.effect;
    if(Array.isArray(raw.colors))out.colors=out.colors.map((c,i)=>typeof raw.colors[i]==='string'&&/^#[0-9a-f]{6}$/i.test(raw.colors[i])?raw.colors[i].toUpperCase():c);
    for(const [key,min,max] of [['intensity',0,.6],['speed',8,60],['dim',0,80],['blur',0,24]])if(typeof raw[key]==='number'&&Number.isFinite(raw[key]))out[key]=Math.min(max,Math.max(min,raw[key]));
    if(typeof raw.paused==='boolean')out.paused=raw.paused;
    if(typeof raw.image==='string'&&/^img-[a-z0-9-]{1,64}$/.test(raw.image))out.image=raw.image;
    // A picture background names the picture it shows.
    if(out.effect==='image'&&!out.image)out.effect='off';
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
.haskap-backdrop[data-renderer=aurora]>[data-only~=aurora],.haskap-backdrop[data-renderer=silk]>[data-only~=silk],.haskap-backdrop[data-renderer=tide]>[data-only~=tide],.haskap-backdrop[data-renderer=grid]>[data-only~=grid],.haskap-backdrop[data-renderer=fireflies]>[data-only~=fireflies],.haskap-backdrop[data-renderer=image]>[data-only~=image],.haskap-backdrop[data-renderer=mesh]>[data-only~=mesh],.haskap-backdrop[data-renderer=constellation]>[data-only~=constellation],.haskap-backdrop[data-renderer=rain]>[data-only~=rain],.haskap-backdrop[data-renderer=contours]>[data-only~=contours],.haskap-backdrop[data-renderer=bokeh]>[data-only~=bokeh]{display:block}
.haskap-backdrop-lights{position:absolute;inset:-24%;pointer-events:none}
.haskap-backdrop-light{position:absolute;inset:0;background:radial-gradient(ellipse at 30% 35%,var(--ab-a),transparent 57%);opacity:.7;transform:translate3d(-6%,2%,0) rotate(-12deg) scale(1.1)}
.haskap-backdrop-light:nth-child(2){background:radial-gradient(ellipse at 70% 62%,var(--ab-b),transparent 55%);transform:translate3d(6%,-3%,0) rotate(15deg) scale(1.08)}
.haskap-backdrop-light:nth-child(3){background:radial-gradient(ellipse at 58% 20%,var(--ab-c),transparent 53%);transform:translate3d(2%,5%,0) rotate(-5deg) scale(1.14)}
.haskap-backdrop-tide{position:absolute;left:0;right:0;bottom:0;height:62%}
.haskap-backdrop-wave{position:absolute;left:0;bottom:0;width:200%;height:100%;color:var(--ab-a);will-change:transform}
.haskap-backdrop-wave svg{display:block;width:100%;height:100%}
.haskap-backdrop-wave:nth-child(2){height:78%;color:var(--ab-b);opacity:.8}.haskap-backdrop-wave:nth-child(3){height:52%;color:var(--ab-c);opacity:.7}
.haskap-backdrop-grid{position:absolute;inset:0;-webkit-mask:radial-gradient(ellipse at 50% 42%,#000 18%,transparent 78%);mask:radial-gradient(ellipse at 50% 42%,#000 18%,transparent 78%)}
.haskap-backdrop-dots{position:absolute;inset:-64px;background-image:radial-gradient(circle,var(--ab-a) 1.3px,transparent 1.8px);background-size:32px 32px;will-change:transform}
.haskap-backdrop-dots:nth-child(2){inset:-128px;background-image:radial-gradient(circle,var(--ab-b) 2px,transparent 2.6px);background-size:64px 64px;opacity:.7}
.haskap-backdrop-flies{position:absolute;inset:0}
.haskap-backdrop-fly{position:absolute;width:var(--s);height:var(--s);background:radial-gradient(circle,var(--c) 0,transparent 70%);opacity:.85;will-change:transform,opacity}
.haskap-backdrop-mesh{position:absolute;inset:-35%;will-change:transform}
.haskap-backdrop-cell{position:absolute;width:62%;height:62%;border-radius:50%;background:radial-gradient(closest-side,var(--c),transparent);opacity:.85;will-change:transform}
.haskap-backdrop-sky,.haskap-backdrop-topo{position:absolute;inset:-4%;width:108%;height:108%;will-change:transform}
.haskap-backdrop-sky line{stroke:var(--ab-a);stroke-width:1;stroke-opacity:.55}.haskap-backdrop-sky circle{fill:var(--ab-b)}
.haskap-backdrop-topo path{fill:none;stroke-width:1.3}
.haskap-backdrop-glass,.haskap-backdrop-constellation-box,.haskap-backdrop-contours-box{position:absolute;inset:0}
.haskap-backdrop-streak{position:absolute;top:0;width:2px;height:var(--h);border-radius:2px;background:linear-gradient(transparent,var(--ab-a));opacity:.7;will-change:transform}
.haskap-backdrop-bead{position:absolute;width:var(--s);height:var(--s);border-radius:50%;background:radial-gradient(circle at 35% 30%,rgba(255,255,255,.85) 0 18%,var(--ab-b) 45%,transparent 72%);opacity:.6}
.haskap-backdrop-bokeh{position:absolute;inset:0}
.haskap-backdrop-orb{position:absolute;width:var(--s);height:var(--s);border-radius:50%;background:radial-gradient(circle,var(--c) 0 52%,transparent 70%);box-shadow:inset 0 0 0 1px var(--c);opacity:.55;will-change:transform,opacity}
.haskap-backdrop-picture{position:absolute;inset:0}
.haskap-backdrop-picture canvas{transform:scale(var(--ab-zoom,1))}
.haskap-backdrop-dim{position:absolute;inset:0;background:var(--bg);opacity:var(--ab-dim,0)}
.haskap-backdrop[data-animate=false] *{animation-play-state:paused!important}
@media(prefers-reduced-motion:no-preference){
.haskap-backdrop-light{animation:ab-drift-a var(--ab-speed,24s) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.27)}.haskap-backdrop-light:nth-child(2){animation:ab-drift-b calc(var(--ab-speed,24s) * 1.31) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.63)}.haskap-backdrop-light:nth-child(3){animation:ab-drift-c calc(var(--ab-speed,24s) * 1.73) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.91)}
.haskap-backdrop-wave{animation:ab-tide calc(var(--ab-speed,24s) * 1.2) linear infinite}.haskap-backdrop-wave:nth-child(2){animation-duration:calc(var(--ab-speed,24s) * .9);animation-direction:reverse}.haskap-backdrop-wave:nth-child(3){animation-duration:calc(var(--ab-speed,24s) * .65)}
.haskap-backdrop-dots{animation:ab-grid calc(var(--ab-speed,24s) * .5) linear infinite}.haskap-backdrop-dots:nth-child(2){animation:ab-grid-wide var(--ab-speed,24s) linear infinite reverse}
.haskap-backdrop-mesh{animation:ab-mesh calc(var(--ab-speed,24s) * 4) linear infinite}.haskap-backdrop-cell{animation:ab-mesh-cell calc(var(--ab-speed,24s) * var(--k)) ease-in-out infinite}
.haskap-backdrop-sky{animation:ab-sky calc(var(--ab-speed,24s) * 1.5) ease-in-out infinite alternate}.haskap-backdrop-sky g:nth-of-type(2){animation:ab-twinkle calc(var(--ab-speed,24s) * .3) ease-in-out infinite}.haskap-backdrop-sky g:nth-of-type(3){animation:ab-twinkle calc(var(--ab-speed,24s) * .45) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.2)}
.haskap-backdrop-streak{animation:ab-rain calc(var(--ab-speed,24s) * var(--k) * .12) linear infinite;animation-delay:calc(var(--ab-speed,24s) * var(--k) * -.1)}.haskap-backdrop-bead{animation:ab-bead calc(var(--ab-speed,24s) * var(--k) * .4) ease-in-out infinite}
.haskap-backdrop-topo{animation:ab-contours calc(var(--ab-speed,24s) * 2) ease-in-out infinite}
.haskap-backdrop-orb{animation:ab-bokeh calc(var(--ab-speed,24s) * var(--k)) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * var(--k) * -.4)}
.haskap-backdrop-fly{animation:ab-fly calc(var(--ab-speed,24s) * var(--k)) ease-in-out infinite alternate,ab-glow calc(var(--ab-speed,24s) * var(--k) * .23) ease-in-out infinite alternate;animation-delay:calc(var(--ab-speed,24s) * var(--k) * -.5),calc(var(--ab-speed,24s) * -.1 * var(--k))}}
@keyframes ab-drift-a{50%{transform:translate3d(9%,-7%,0) rotate(12deg) scale(1.22)}}
@keyframes ab-drift-b{50%{transform:translate3d(-8%,8%,0) rotate(-9deg) scale(1.2)}}
@keyframes ab-drift-c{50%{transform:translate3d(-5%,-9%,0) rotate(11deg) scale(1.04)}}
@keyframes ab-tide{to{transform:translate3d(-50%,0,0)}}
@keyframes ab-grid{to{transform:translate3d(32px,32px,0)}}@keyframes ab-grid-wide{to{transform:translate3d(64px,-64px,0)}}
@keyframes ab-fly{to{transform:translate3d(var(--dx),var(--dy),0)}}@keyframes ab-glow{from{opacity:.25}to{opacity:.95}}
@keyframes ab-mesh{to{transform:rotate(360deg)}}@keyframes ab-mesh-cell{50%{transform:translate3d(var(--mx),var(--my),0) scale(1.18)}}
@keyframes ab-sky{0%{transform:translate3d(-1.5%,1%,0) rotate(-1.5deg)}100%{transform:translate3d(1.5%,-1%,0) rotate(1.5deg)}}@keyframes ab-twinkle{0%,100%{opacity:1}50%{opacity:.25}}
@keyframes ab-rain{from{transform:translate3d(0,-30vh,0)}to{transform:translate3d(0,130vh,0)}}@keyframes ab-bead{0%,100%{opacity:.35}50%{opacity:.9}}
@keyframes ab-contours{0%{transform:rotate(0) scale(1)}50%{transform:rotate(4deg) scale(1.06)}100%{transform:rotate(0) scale(1)}}
@keyframes ab-bokeh{50%{transform:translate3d(var(--dx),var(--dy),0) scale(1.12);opacity:.95}}
@media(prefers-reduced-motion:reduce){.haskap-backdrop *{animation:none!important}}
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
  // The fireflies' places, sizes, colors and paths: fixed, so every visit draws the same scene.
  const FLIES=[[8,22,7,0,1.1,40,-30],[18,70,5,1,1.4,-30,-40],[27,38,9,2,.9,50,30],[35,84,6,0,1.6,30,-50],[44,15,5,1,1.2,-40,40],[52,58,8,2,1.0,40,-20],[61,30,6,0,1.5,-50,-30],[69,76,9,1,.8,20,40],[77,48,5,2,1.3,-30,30],[85,18,7,0,1.1,30,50],[91,64,6,1,1.7,-40,-40],[14,48,4,2,1.9,20,-30],[39,62,4,0,1.8,-20,30],[58,88,5,1,1.2,30,-40],[73,10,4,2,1.6,-30,20],[96,40,5,0,1.0,-20,-30]];
  // The constellation's stars (x, y in a 1600 x 1000 sky); lines join the near ones.
  const STARS=[[90,120],[260,210],[410,90],[520,300],[700,180],[860,90],[980,260],[1150,140],[1320,230],[1500,110],[160,420],[340,520],[560,470],[760,560],[930,430],[1110,520],[1290,440],[1470,560],[120,760],[300,860],[520,780],[690,900],[880,800],[1060,880],[1240,760],[1430,860]];
  // Rain: [left %, length px, pace]; beads on the glass: [left %, top %, size px, pace].
  const STREAKS=[[4,90,1.0],[11,60,1.3],[17,110,.8],[24,70,1.1],[31,95,.9],[37,55,1.4],[44,120,.75],[50,80,1.05],[57,65,1.25],[63,105,.85],[70,75,1.15],[76,90,.95],[83,60,1.35],[89,115,.8],[95,70,1.2]];
  const BEADS=[[8,18,9,1.1],[22,64,6,1.6],[35,32,11,.9],[48,78,7,1.3],[61,22,8,1.2],[73,55,12,.8],[86,36,6,1.5],[92,80,9,1.0],[15,88,7,1.4],[55,46,5,1.7]];
  // Bokeh: [left %, top %, size px, colour, pace, drift x, drift y].
  const ORBS=[[10,20,120,0,1.2,30,-20],[28,70,80,1,1.5,-25,20],[45,30,160,2,1.0,20,25],[62,75,100,0,1.3,-30,-15],[78,25,140,1,1.1,25,20],[90,60,70,2,1.6,-20,-25],[20,45,60,2,1.4,15,-30],[70,48,90,0,1.25,-15,25]];
  // Contour lines: closed, gently wobbling loops around two summits (x, y, rings, phase).
  function contour(cx,cy,r,ph){let d='';for(let i=0;i<=48;i++){const a=i/48*Math.PI*2,w=r*(1+.12*Math.sin(3*a+ph)+.07*Math.sin(5*a+ph*1.7));d+=(i?'L':'M')+(cx+Math.cos(a)*w*1.35).toFixed(1)+' '+(cy+Math.sin(a)*w).toFixed(1);}return d+'Z';}
  const NS='http://www.w3.org/2000/svg';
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
    const grid=part('haskap-backdrop-grid','grid');for(let i=0;i<2;i++){const dots=document.createElement('div');dots.className='haskap-backdrop-dots';grid.append(dots);}
    const flies=part('haskap-backdrop-flies','fireflies');
    for(const [x,y,s,c,k,dx,dy] of FLIES){const fly=document.createElement('div');fly.className='haskap-backdrop-fly';
      for(const [name,value] of [['left',x+'%'],['top',y+'%']])fly.style[name]=value;
      for(const [name,value] of [['--s',s+'px'],['--c','var(--ab-'+'abc'[c]+')'],['--k',String(k)],['--dx',dx+'px'],['--dy',dy+'px']])fly.style.setProperty(name,value);
      flies.append(fly);}
    // Gradient mesh: four soft colour fields turning slowly about the middle.
    const meshBox=part('haskap-backdrop-mesh','mesh');
    for(const [x,y,c,k,mx,my] of [[0,0,'a',1.0,'6%','4%'],[38,0,'b',1.3,'-5%','6%'],[0,38,'c',1.6,'5%','-6%'],[38,38,'a',1.15,'-6%','-4%']]){const cell=document.createElement('div');cell.className='haskap-backdrop-cell';
      for(const [name,value] of [['left',x+'%'],['top',y+'%']])cell.style[name]=value;for(const [name,value] of [['--c','var(--ab-'+c+')'],['--k',String(k)],['--mx',mx],['--my',my]])cell.style.setProperty(name,value);meshBox.append(cell);}
    const svgPart=(cls,only)=>{const box=part('haskap-backdrop-'+only+'-box',only);let svg=null;
      if(document.createElementNS){svg=document.createElementNS(NS,'svg');svg.setAttribute('class',cls);svg.setAttribute('viewBox','0 0 1600 1000');svg.setAttribute('preserveAspectRatio','xMidYMid slice');box.append(svg);}return {box,svg};};
    // Constellation: stars and the lines between near ones, drifting; two sets of stars twinkle.
    const sky=svgPart('haskap-backdrop-sky','constellation');
    if(sky.svg){const lines=document.createElementNS(NS,'g');
      STARS.forEach(([x,y],i)=>STARS.slice(i+1).forEach(([u,v])=>{if(Math.hypot(u-x,v-y)<250){const l=document.createElementNS(NS,'line');for(const [k,val] of [['x1',x],['y1',y],['x2',u],['y2',v]])l.setAttribute(k,val);lines.append(l);}}));
      sky.svg.append(lines);for(let g=0;g<3;g++){const set=document.createElementNS(NS,'g');STARS.forEach(([x,y],i)=>{if(i%3!==g)return;const c=document.createElementNS(NS,'circle');c.setAttribute('cx',x);c.setAttribute('cy',y);c.setAttribute('r',g===0?3:2.2);set.append(c);});sky.svg.append(set);}}
    // Rain on glass: streaks running down and beads that catch the light.
    const glass=part('haskap-backdrop-glass','rain');
    for(const [x,h,k] of STREAKS){const st=document.createElement('div');st.className='haskap-backdrop-streak';st.style.left=x+'%';st.style.setProperty('--h',h+'px');st.style.setProperty('--k',String(k));glass.append(st);}
    for(const [x,y,sz,k] of BEADS){const b=document.createElement('div');b.className='haskap-backdrop-bead';b.style.left=x+'%';b.style.top=y+'%';b.style.setProperty('--s',sz+'px');b.style.setProperty('--k',String(k));glass.append(b);}
    // Topographic contours: rings around two summits, breathing and turning a little.
    const topo=svgPart('haskap-backdrop-topo','contours');
    if(topo.svg){for(const [cx,cy,rings,ph] of [[520,420,9,0],[1180,640,7,1.3]])for(let i=1;i<=rings;i++){const path=document.createElementNS(NS,'path');path.setAttribute('d',contour(cx,cy,i*42,ph+i*.35));path.style.stroke='var(--ab-'+'abc'[i%3]+')';path.style.strokeOpacity=String(.75-i*.04);topo.svg.append(path);}}
    // Bokeh: large soft discs of out-of-focus light, drifting and brightening.
    const bokeh=part('haskap-backdrop-bokeh','bokeh');
    for(const [x,y,sz,c,k,dx,dy] of ORBS){const o=document.createElement('div');o.className='haskap-backdrop-orb';o.style.left=x+'%';o.style.top=y+'%';
      for(const [name,value] of [['--s',sz+'px'],['--c','var(--ab-'+'abc'[c]+')'],['--k',String(k)],['--dx',dx+'px'],['--dy',dy+'px']])o.style.setProperty(name,value);bokeh.append(o);}
    const picture=part('haskap-backdrop-picture','image');const photo=document.createElement('canvas');photo.setAttribute('aria-hidden','true');picture.append(photo);
    const dim=part('haskap-backdrop-dim','image');
    layer.append(tide,grid,flies,meshBox,sky.box,glass,topo.box,bokeh,picture,dim);
    return {canvas,photo};
  }
  function mount(container=document.body){
    if(instance)instance.destroy();
    if(!document.getElementById('haskap-backdrop-css')){const style=document.createElement('style');style.id='haskap-backdrop-css';style.textContent=css;document.head.append(style);}
    const layer=document.createElement('div');layer.className='haskap-backdrop';layer.setAttribute('aria-hidden','true');layer.setAttribute('inert','');
    const {canvas,photo}=scene(layer);container.prepend(layer);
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
  window.HaskapBackdrop=Object.freeze({get:()=>copy(prefs),apply,reset,validate,rendererState,mount,subscribe,images:Object.freeze(images),prepareImage,effects:()=>[...EFFECTS],
    state:()=>instance?instance.state():null,limits:Object.freeze({side:LIMIT_SIDE,bytes:LIMIT_BYTES,types:[...TYPES]})});
  // The module is assembled after the body. Mount once at startup so a saved background
  // appears on Home without opening Settings; None (the default) draws nothing.
  if(document.body)mount(document.body);
})();
