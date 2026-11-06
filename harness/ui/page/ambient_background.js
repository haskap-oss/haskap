// harness/ui/page/ambient_background.js
// Purpose: Render optional local Aurora and Silk decorative effects.
// Used by: Appearance Studio and production page assembly.
// Optional local ambient backgrounds. No network, framework or execution access.
(() => {
  'use strict';
  const KEY = 'haskap_backdrop_v1', listeners = new Set();
  const defaults = () => ({version:1,effect:'off',colors:['#6F8F82','#72709C','#8296B5'],intensity:0.25,speed:24,paused:false});
  const copy = value => JSON.parse(JSON.stringify(value));
  function validate(raw) {
    const out=defaults(); if(!raw || raw.version!==1)return out;
    if(['off','aurora','silk'].includes(raw.effect))out.effect=raw.effect;
    if(Array.isArray(raw.colors))out.colors=out.colors.map((c,i)=>typeof raw.colors[i]==='string'&&/^#[0-9a-f]{6}$/i.test(raw.colors[i])?raw.colors[i].toUpperCase():c);
    for(const [key,min,max] of [['intensity',0,.6],['speed',8,60]])if(typeof raw[key]==='number'&&Number.isFinite(raw[key]))out[key]=Math.min(max,Math.max(min,raw[key]));
    if(typeof raw.paused==='boolean')out.paused=raw.paused;
    return out;
  }
  let prefs; try{prefs=validate(JSON.parse(localStorage.getItem(KEY)||'null'));}catch(_){prefs=defaults();}
  let instance=null;
  function publish(){if(instance)instance.refresh();for(const fn of listeners)fn(copy(prefs));
    if(typeof window.CustomEvent==='function')window.dispatchEvent(new CustomEvent('haskap-backdrop-change',{detail:copy(prefs)}));}
  function apply(partial={}){prefs=validate({...prefs,...partial,version:1});try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){}publish();return copy(prefs);}
  function reset(){prefs=defaults();try{localStorage.removeItem(KEY);}catch(_){}publish();return copy(prefs);}
  function subscribe(fn){listeners.add(fn);return()=>listeners.delete(fn);}
  // Pure policy shared by the actual renderer and state tests. No clock runs
  // when Off, hidden, offscreen, forced colors or reduced transparency is on.
  function rendererState(value,env={}){
    const p=validate(value),enabled=p.effect!=='off'&&p.intensity>0&&!env.forcedColors&&!env.reducedTransparency;
    const visible=enabled&&!env.hidden&&env.inView!==false;
    return {enabled,visible,renderer:!enabled?'off':p.effect==='silk'&&env.webgl!==false?'silk':'aurora',
      animate:visible&&!p.paused&&!env.reducedMotion};
  }
  const css=`
.haskap-backdrop{position:fixed;inset:0;z-index:0;overflow:hidden;pointer-events:none;isolation:isolate;contain:strict}
.haskap-backdrop[hidden]{display:none}.haskap-backdrop~.app,.haskap-backdrop~.demo-banner{position:relative;z-index:1}
.haskap-backdrop canvas{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.haskap-backdrop-lights{position:absolute;inset:-24%;pointer-events:none}
.haskap-backdrop-light{position:absolute;inset:0;background:radial-gradient(ellipse at 30% 35%,var(--ab-a),transparent 57%);opacity:.7;transform:translate3d(-6%,2%,0) rotate(-12deg) scale(1.1)}
.haskap-backdrop-light:nth-child(2){background:radial-gradient(ellipse at 70% 62%,var(--ab-b),transparent 55%);transform:translate3d(6%,-3%,0) rotate(15deg) scale(1.08)}
.haskap-backdrop-light:nth-child(3){background:radial-gradient(ellipse at 58% 20%,var(--ab-c),transparent 53%);transform:translate3d(2%,5%,0) rotate(-5deg) scale(1.14)}
.haskap-backdrop[data-renderer=silk] .haskap-backdrop-lights{display:none}.haskap-backdrop[data-animate=false] .haskap-backdrop-light{animation-play-state:paused!important}
@media(prefers-reduced-motion:no-preference){.haskap-backdrop-light{animation:ab-drift-a var(--ab-speed,24s) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.27)}.haskap-backdrop-light:nth-child(2){animation:ab-drift-b calc(var(--ab-speed,24s) * 1.31) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.63)}.haskap-backdrop-light:nth-child(3){animation:ab-drift-c calc(var(--ab-speed,24s) * 1.73) ease-in-out infinite;animation-delay:calc(var(--ab-speed,24s) * -.91)}}
@keyframes ab-drift-a{50%{transform:translate3d(9%,-7%,0) rotate(12deg) scale(1.22)}}
@keyframes ab-drift-b{50%{transform:translate3d(-8%,8%,0) rotate(-9deg) scale(1.2)}}
@keyframes ab-drift-c{50%{transform:translate3d(-5%,-9%,0) rotate(11deg) scale(1.04)}}
@media(prefers-reduced-motion:reduce){.haskap-backdrop-light{animation:none!important}}
@media(prefers-reduced-transparency:reduce),(forced-colors:active){.haskap-backdrop{display:none!important}}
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
  function mount(container=document.body){
    if(instance)instance.destroy();
    if(!document.getElementById('haskap-backdrop-css')){const style=document.createElement('style');style.id='haskap-backdrop-css';style.textContent=css;document.head.append(style);}
    const layer=document.createElement('div');layer.className='haskap-backdrop';layer.setAttribute('aria-hidden','true');layer.setAttribute('inert','');
    const lights=document.createElement('div');lights.className='haskap-backdrop-lights';
    for(let i=0;i<3;i++){const light=document.createElement('div');light.className='haskap-backdrop-light';lights.append(light);}
    const canvas=document.createElement('canvas');canvas.setAttribute('aria-hidden','true');layer.append(lights,canvas);container.prepend(layer);
    const media=query=>typeof window.matchMedia==='function'?window.matchMedia(query):{matches:false};
    const reduced=media('(prefers-reduced-motion: reduce)'),transparency=media('(prefers-reduced-transparency: reduce)'),forced=media('(forced-colors: active)');
    let renderer=null,failed=false,failureReason='',raf=0,wait=0,last=0,phase=0,lastDraw=-Infinity,inView=true,destroyed=false,observer=null,state;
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
    function refresh(){if(destroyed)return;stop();
      state=rendererState(prefs,{hidden:document.hidden,inView,reducedMotion:reduced.matches,reducedTransparency:transparency.matches,forcedColors:forced.matches,webgl:!failed});
      layer.hidden=!state.visible;layer.dataset.animate=String(state.animate);
      layer.style.opacity=String(prefs.intensity);layer.style.setProperty('--ab-speed',prefs.speed+'s');
      ['--ab-a','--ab-b','--ab-c'].forEach((key,i)=>layer.style.setProperty(key,prefs.colors[i]));
      if(state.renderer==='silk'&&state.visible&&!renderer){renderer=webgl(canvas);if(!renderer){failed=true;failureReason='webgl-unavailable';state=rendererState(prefs,{hidden:document.hidden,inView,reducedMotion:reduced.matches,webgl:false});}}
      layer.dataset.renderer=state.renderer;layer.dataset.fallback=prefs.effect==='silk'&&failed?failureReason:'';canvas.hidden=state.renderer!=='silk';
      if(!state.enabled||prefs.effect!=='silk')release();
      if(state.visible&&state.renderer==='silk'){size();draw();if(state.animate)raf=window.requestAnimationFrame(frame);}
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
    const api={refresh,destroy(){if(destroyed)return;destroyed=true;stop();release();bindings.forEach(fn=>fn());if(observer)observer.disconnect();canvas.removeEventListener('webglcontextlost',lost);canvas.removeEventListener('webglcontextrestored',restored);layer.remove();if(instance===api)instance=null;}};
    instance=api;refresh();return api;
  }
  window.HaskapBackdrop=Object.freeze({get:()=>copy(prefs),apply,reset,validate,rendererState,mount,subscribe});
  // The module is assembled after the body. Mount once at startup so a saved
  // background appears on Home without opening Appearance. Settings uses apply.
  if(document.body)mount(document.body);
})();
