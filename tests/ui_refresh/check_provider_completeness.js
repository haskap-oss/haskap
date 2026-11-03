'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
const actual=name=>{let start=html.indexOf('function '+name+'(');if(html.slice(start-6,start)==='async ')start-=6;return html.slice(start,html.indexOf('\n}',start)+2);};
class Element{constructor(tag,cls,text){this.tagName=tag;this.textContent=text||'';this.children=[];this.dataset={};this.classList={add(){}};}append(...items){this.children.push(...items);}setAttribute(){}}
const ids=['claude-code','anthropic','chatgpt','openai','kimi-code','kimi','glm-coding'];
const cards=[{id:'anthropic',name:'Anthropic',routes:ids.slice(0,2).map(id=>({id}))},
 {id:'openai',name:'OpenAI',routes:ids.slice(2,4).map(id=>({id}))},
 {id:'kimi',name:'Kimi',routes:ids.slice(4,6).map(id=>({id}))},
 {id:'glm',name:'GLM',routes:ids.slice(6).map(id=>({id}))}];
(async()=>{
 let checks=0;
 for(const native of [false,true]){
  let prefixed=0;const rendered=[];
  const context=vm.createContext({meta:native?{native_macos:{conversation_only:true}}:{},renderSeq:1,provSeen:{},provRunning:0,
   window:{HaskapNativeMac:{providers:async()=>{prefixed++;}}},
   el:(...args)=>new Element(...args),api:async url=>{assert.equal(url,'/api/providers');return{cards};},
   routeCard:route=>{rendered.push(route.id);return new Element('section');},document:{getElementById(){return null;}}});
  vm.runInContext(actual('drawProviders'),context);
  await context.drawProviders(new Element('main'),1,'');
  assert.deepEqual(rendered,ids);assert.equal(prefixed,native?1:0);checks++;
 }
 for(const native of [false,true]){
  const context=vm.createContext({meta:native?{native_macos:{conversation_only:true}}:{},el:(...args)=>new Element(...args),hostName:()=> 'example-host',tryAgain:()=>null,deskHost:()=>null});
  vm.runInContext(actual('routeWarnings'),context);
  const notes=context.routeWarnings({id:'chatgpt',runtime:{installed:false,install_hint:'./setup.sh install codex'}});
  const text=notes[0].children.map(x=>typeof x==='string'?x:x.textContent).join('');
  if(native){assert(!text.includes('setup.sh'));assert(!text.includes('example-host'));assert(text.includes('Mac app'));}
  else assert(text.includes('./setup.sh install codex'));
  checks++;
 }
 console.log(JSON.stringify({provider_completeness_checks:checks,connectors:ids.length}));
})().catch(error=>{console.error(error);process.exitCode=1;});
