// Real Chrome computed-style regression for the actual source CSS: buttons in every state and the
// agent-setting chips (Downloads, Communication, Interrupts; page/agent_settings.js), in every
// built-in theme's light and dark palette and three deliberately loud custom ones.
// Uses a temporary blank tab; no Haskap backend, credentials or model requests.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert = require('node:assert/strict'), fs = require('node:fs'), os = require('node:os'), path = require('node:path'), vm = require('node:vm');
const {spawn} = require('node:child_process');
const root = process.argv[2] || path.resolve(__dirname, '../..');
// The agent-setting declarations the server sends (harness.catalog.agent_settings.declarations()),
// written to a file by tests/ui_refresh/test_control_states.py.
const declarationsFile = process.argv[3];
if (!declarationsFile) { console.error('usage: check_control_states.js <root> <declarations.json>'); process.exit(2); }
const declarations = JSON.parse(fs.readFileSync(declarationsFile, 'utf8'));
const chromeCandidates = ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', ...['PROGRAMFILES','PROGRAMFILES(X86)','LOCALAPPDATA'].filter(key=>process.env[key]).map(key=>path.join(process.env[key],'Google','Chrome','Application','chrome.exe')), ...(process.env.PATH||'').split(path.delimiter).flatMap(dir=>['google-chrome','chromium','chromium-browser'].map(name=>path.join(dir,name)))];
const chrome = process.env.HASKAP_CONTROL_TEST_CHROME || chromeCandidates.find(p => fs.existsSync(p));
if (!chrome) { console.log(JSON.stringify({browser:false, skipped:'Chrome not installed'})); process.exit(0); }
const html = fs.readFileSync(path.join(root, 'harness/ui/index.html'), 'utf8');
const base = html.match(/<style>([\s\S]*?)<\/style>/)[1];
const styleSources = [];
// (The page's T, as index.html defines it with no catalogue: the English, its {placeholders} filled.)
const T = (s, v) => v ? s.replace(/\{(\w+)\}/g, (m, k) => Object.prototype.hasOwnProperty.call(v, k) ? String(v[k]) : m) : s;
const context = vm.createContext({T, addEventListener:()=>{},document:{createElement:()=>({}), head:{append:style=>styleSources.push(style.textContent)}}});
for (const name of ['control_states.js','agent_settings.js']) vm.runInContext(fs.readFileSync(path.join(root,'harness/ui/page',name),'utf8'),context);
const appearance = fs.readFileSync(path.join(root, 'harness/ui/page/appearance_studio.js'),'utf8');
const appearanceContext = vm.createContext({});
// Every built-in theme's palette, light and dark (page/appearance_studio.js BUILTIN).
vm.runInContext(['COLORS = ','MAP = ','STYLE_DEFAULT=','BASE=','pal=','V=','clone = '].map(name=>appearance.match(new RegExp('const '+name.replace(/[=]/,'\\s*=')+'[^\\n]+'))[0]).join('\n') + '\n' + appearance.match(/const BUILTIN = \[[\s\S]*?\n  \];/)[0] + '\n' + appearance.slice(appearance.indexOf('  function onAccent('),appearance.indexOf('  function regionNodes(')),appearanceContext);
// Every variant of every built-in theme (the dots under its tile), light and dark.
const palettes = vm.runInContext("BUILTIN.flatMap(t=>t.variants.flatMap(v=>['light','dark'].map(s=>[t.id+' '+v.id+' '+s,COLORS.map(k=>paletteOf(variantColors(t,v.id),s)[k])])))", appearanceContext);
palettes.push(['custom purple',['#481866','#FFFFFF','#7A3FB0','#582078','#F0E8FF','#997AAA']],['custom yellow',['#FAF5D9','#2F2F22','#FFFF00','#FFFEF5','#53533B','#AABBAA']],['custom magenta',['#080809','#FFFFFF','#FF00FF','#151515','#EEEEEE','#555555']]);
const profile = fs.mkdtempSync(path.join(os.tmpdir(),'haskap-control-css-'));
const proc = spawn(chrome,['--headless=new','--disable-gpu','--no-sandbox','--no-first-run','--no-default-browser-check','--disable-background-networking','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{stdio:'ignore'});
let ws, seq=0, checks=0;
const pending = new Map();
const pause = ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function send(method,params={}) { const id=++seq; return new Promise((resolve,reject)=>{const timeout=setTimeout(()=>{pending.delete(id);reject(Error('Chrome command timed out: '+method));},10000);pending.set(id,{resolve:value=>{clearTimeout(timeout);resolve(value);},reject:error=>{clearTimeout(timeout);reject(error);}});ws.send(JSON.stringify({id,method,params}));}); }
async function evaluate(expression) {const result=await send('Runtime.evaluate',{expression,returnByValue:true});if(result.exceptionDetails)throw Error(result.exceptionDetails.text+': '+JSON.stringify(result.exceptionDetails.exception));return result.result.value;}
(async()=>{
  const portFile=path.join(profile,'DevToolsActivePort');
  for(let n=0;n<150&&!fs.existsSync(portFile);n++)await pause(50);
  assert(fs.existsSync(portFile),'Chrome did not open its local debugging endpoint');
  const port=fs.readFileSync(portFile,'utf8').split('\n')[0];
  let target;
  for(let n=0;n<30&&!target;n++){const targets=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();target=targets.find(x=>x.type==='page');if(!target)await pause(50);}
  assert(target);ws=new WebSocket(target.webSocketDebuggerUrl);await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject;});
  ws.onmessage=event=>{const data=JSON.parse(event.data);if(!data.id)return;const call=pending.get(data.id);if(!call)return;pending.delete(data.id);data.error?call.reject(Error(JSON.stringify(data.error))):call.resolve(data.result);};
  await send('DOM.enable');await send('CSS.enable');
  const markup='<button id="plain">Action</button><button id="primary" class="primary">Action</button><button id="ghost" class="ghost">Action</button><button id="disabled" class="primary" disabled>Unavailable</button><a id="anchor" href="#" class="button primary">Action</a><div class="empty"><div class="step"><button id="connect" class="primary">Connect</button><button id="change" class="ghost">Change</button></div></div><button class="as-theme-tile"><span id="preview-art" style="background:#FF00AA;color:#007744">Theme</span></button><button class="as-font-option"><span id="font-sample" style="font-family:Georgia;color:#661188">Font sample</span></button><div id="tags"></div>';
  await evaluate('document.head.innerHTML='+JSON.stringify('<style>'+base+'\n'+styleSources.join('\n')+'\nbody{background-image:none}button,a.button{transition:none}</style>')+';document.body.innerHTML='+JSON.stringify(markup)+';');
  // Every agent-setting chip the page can show: each setting the page knows (AGENT_SETTING_KEYS) at
  // each value the server declares, as a workflow's agent shows it. Web search has no setting now (it
  // is on for every agent that can search), so it never gets a chip.
  const agentSettingsSource = fs.readFileSync(path.join(root,'harness/ui/page/agent_settings.js'),'utf8');
  const chips = await evaluate(`const T=${T.toString()};const el=(tag,cls,text)=>{const n=document.createElement(tag);n.className=cls||'';n.textContent=text||'';return n;};const setting_choices=${JSON.stringify(declarations)};${agentSettingsSource};const out=[];for(const key of AGENT_SETTING_KEYS){const d=setting_choices[key];if(!d)throw Error('No declaration for '+key);for(const c of d.choices){const subject={setting_choices,effective_settings:{[key]:{value:c.value,source:'profile'}},id:'fixture'};const entry=agentSettingEntries(subject).find(x=>x.key===key);if(!entry)throw Error('Missing chip '+key+' '+c.value);const chip=agentSettingChip(entry,{});chip.id='tag-'+key+'-'+c.value;document.getElementById('tags').append(chip);out.push({id:chip.id,key,value:c.value,label:d.label,choice:c.label});}}if(AGENT_SETTING_KEYS.includes('web_search'))throw Error('Web search has a setting again');if(agentSettingEntries({setting_choices,effective_settings:{web_search:{value:'on'}}}).length)throw Error('Web search has a chip');out`);
  assert(chips.length >= 11, 'every setting at every value: ' + chips.length);
  // Each value's edge, as agent_settings.js draws it, so the values differ by more than color.
  const EDGE = {auto:'dashed',handoffs:'dashed',notifies:'dashed',on:'double',blind:'double',asks:'double',board:'dotted',approval:'dotted'};
  const doc=await send('DOM.getDocument');
  const names=['plain','primary','ghost','connect','change','anchor','disabled'];
  const nodes={};for(const name of names)nodes[name]=(await send('DOM.querySelector',{nodeId:doc.root.nodeId,selector:'#'+name})).nodeId;
  for(const [name,colors]of palettes){
    appearanceContext.colors=colors;const vars=vm.runInContext('colorCSS(Object.fromEntries(COLORS.map((key,index)=>[key,colors[index]])))',appearanceContext);
    await evaluate('document.documentElement.style.cssText='+JSON.stringify(vars));
    for(const state of ['normal','hover','active','focus-visible']){
      for(const name of names)await send('CSS.forcePseudoState',{nodeId:nodes[name],forcedPseudoClasses:state==='normal'?[]:[state]});
      const result=await evaluate(`(()=>{const rgb=s=>{const a=s.match(/[\\d.]+/g).map(Number);return [a[0],a[1],a[2],a[3]??1];};const blend=(f,b)=>[0,1,2].map(i=>f[i]*f[3]+b[i]*(1-f[3])).concat(1);const background=n=>{const layers=[];for(let e=n;e;e=e.parentElement)layers.unshift(rgb(getComputedStyle(e).backgroundColor));return layers.reduce((b,f)=>blend(f,b),[255,255,255,1]);};const lum=c=>{const a=c.slice(0,3).map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;});return .2126*a[0]+.7152*a[1]+.0722*a[2];};const contrast=(a,b)=>{const l=[lum(a),lum(b)].sort((a,b)=>b-a);return (l[0]+.05)/(l[1]+.05);};return {controls:${JSON.stringify(names)}.map(id=>{const e=document.getElementById(id),s=getComputedStyle(e);return {id,ratio:contrast(rgb(s.color),background(e)),outline:s.outlineStyle,outlineWidth:s.outlineWidth,opacity:s.opacity,disabled:e.disabled||false};}),tags:${JSON.stringify(chips)}.map(c=>{const e=document.getElementById(c.id),s=getComputedStyle(e),k=getComputedStyle(e.querySelector('.as-k'));return {...c,aria:e.getAttribute('aria-label'),color:s.color,ratio:contrast(rgb(s.color),background(e)),keyRatio:contrast(rgb(k.color),background(e)),edge:s.borderTopStyle};}),body:getComputedStyle(document.body).color,art:getComputedStyle(document.getElementById('preview-art')).backgroundColor,font:getComputedStyle(document.getElementById('font-sample')).fontFamily,fontColor:getComputedStyle(document.getElementById('font-sample')).color};})()`);
      for(const control of result.controls){if(control.disabled){assert.equal(control.opacity,'0.45');continue;}assert(control.ratio>=4.5,name+' '+state+' '+control.id+' contrast '+control.ratio);if(state==='focus-visible'){assert.equal(control.outline,'solid');assert.equal(control.outlineWidth,'2px');}checks++;}
      for(const tag of result.tags){assert.equal(tag.color,result.body);assert(tag.ratio>=4.5,name+' '+state+' chip '+tag.id+' '+tag.ratio);assert(tag.keyRatio>=4.5,name+' '+state+' chip name '+tag.id+' '+tag.keyRatio);assert.equal(tag.aria,tag.label+' · '+tag.choice+'. From the agent profile. Show details.');assert.equal(tag.edge,EDGE[tag.value]||'solid',tag.id);checks++;}
      assert.equal(result.art,'rgb(255, 0, 170)');assert.equal(result.font,'Georgia');assert.equal(result.fontColor,'rgb(102, 17, 136)');
    }
  }
  console.log(JSON.stringify({browser:true,palettes:palettes.length,contrast_and_state_checks:checks,backend_started:false}));
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{ws?.close();if(proc.exitCode===null&&proc.signalCode===null){proc.kill('SIGTERM');await Promise.race([new Promise(resolve=>proc.once('exit',resolve)),pause(5000)]);if(proc.exitCode===null&&proc.signalCode===null)proc.kill('SIGKILL');}try{fs.rmSync(profile,{recursive:true,force:true});}catch(_){} });
