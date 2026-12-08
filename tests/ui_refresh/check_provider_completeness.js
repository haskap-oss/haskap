'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
const actual=name=>{let start=html.indexOf('function '+name+'(');if(html.slice(start-6,start)==='async ')start-=6;return html.slice(start,html.indexOf('\n}',start)+2);};
class Element{constructor(tag,cls,text){this.tagName=tag;this.className=cls||'';this.textContent=text||'';this.children=[];this.dataset={};this.hidden=false;this.classList={add(){}};}
 append(...items){this.children.push(...items);}after(...items){this.children.push(...items);}replaceChildren(...items){this.children=items;}setAttribute(){}
 querySelectorAll(){return[];}querySelector(sel){return sel==='.set-hd'?this:null;}}
// Every connector the server lists is drawn: the connected ones as their card, the rest as a
// row under Connect another (subscriptions first, then keys, then a local server).
const ids=['claude-code','anthropic','chatgpt','openai','kimi-code','kimi','glm-coding','local'];
const providers=ids.map(id=>({id,route:id==='local'?'local':['claude-code','chatgpt','kimi-code','glm-coding'].includes(id)?'subscription':'api_key',connected:id==='chatgpt'||id==='openai'}));
(async()=>{
 let checks=0;
 for(const native of [false,true]){
  let prefixed=0;const cards=[],rows=[];
  const context=vm.createContext({meta:native?{native_macos:{conversation_only:true}}:{},renderSeq:1,provSeen:{},provRunning:0,
   window:{HaskapNativeMac:{providers:async()=>{prefixed++;}}},
   el:(...args)=>new Element(...args),setCard:(title,sub,id)=>{const c=new Element('section','set-card',title);c.id=id;return c;},
   api:async url=>{assert.equal(url,'/api/providers');return{providers};},
   routeCard:route=>{cards.push(route.id);const c=new Element('section');c.id='route-'+route.id;return c;},
   connectRow:route=>{rows.push(route.id);return new Element('div');},
   document:{getElementById(){return null;}}});
  vm.runInContext(['const routeConnected = r => !!r.connected;',actual('providerLists'),actual('drawProviders')].join('\n'),context);
  const page=new Element('main');
  await context.drawProviders(page,1,'');
  assert.deepEqual(cards,['chatgpt','openai']);
  assert.deepEqual(rows,['claude-code','kimi-code','glm-coding','anthropic','kimi','local']);
  assert.deepEqual([...cards,...rows].sort(),[...ids].sort());
  assert.equal(prefixed,native?1:0);checks++;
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
