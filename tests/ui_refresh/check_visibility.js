// Exercise actual production polling against visible/hidden window transitions.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=process.argv[2]||path.resolve(__dirname,'../..'),html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
function actual(name){let start=html.indexOf('function '+name+'(');if(html.slice(start-6,start)==='async ')start-=6;return html.slice(start,html.indexOf('\n}',start)+2);}
const calls=[];
const context=vm.createContext({document:{hidden:true,getElementById:()=>null,querySelector:()=>null},console,
  view:{kind:'planner',id:'planner-0123456789abcdef'},polling:false,offline:false,provPolled:0,
  loadSidebar:async()=>calls.push('sidebar'),plannerStale:()=>false,loadPlanner:async()=>calls.push('planner'),
});
vm.runInContext(actual('poll'),context);
(async()=>{
 let checks=0;
 await context.poll();assert.deepEqual(calls,[]);checks++;
 context.document.hidden=false;await context.poll();assert.deepEqual(calls,['sidebar']);checks++;
 calls.length=0;let finish;context.loadSidebar=()=>new Promise(resolve=>finish=resolve);const poll=context.poll();context.document.hidden=true;finish();await poll;assert.deepEqual(calls,[]);checks++;
 const listeners=[];Object.assign(context,{metaLoaded:true,loadMeta:()=>{calls.push('meta');return Promise.resolve();},loadGithub:()=>{calls.push('github');return Promise.resolve();},poll:()=>calls.push('poll')});
 context.document.addEventListener=(name,fn)=>listeners.push(fn);const start=html.indexOf("document.addEventListener('visibilitychange', () => {");const end=html.indexOf('\n});',start)+4;vm.runInContext(html.slice(start,end),context);
 context.document.visibilityState='hidden';listeners[0]();assert.deepEqual(calls,[]);context.document.visibilityState='visible';listeners[0]();await Promise.resolve();assert.deepEqual(calls,['meta','github','poll']);checks++;
 console.log(JSON.stringify({visibility_checks:checks,backend_work_changed:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
