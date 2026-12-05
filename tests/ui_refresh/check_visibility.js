// Exercise actual production polling against visible/hidden window transitions.
'use strict';
require('./page_t');  // (the page's T in every vm context: page_t.js)
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=process.argv[2]||path.resolve(__dirname,'../..'),html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
function actual(name){let start=html.indexOf('function '+name+'(');if(html.slice(start-6,start)==='async ')start-=6;return html.slice(start,html.indexOf('\n}',start)+2);}
const calls=[];const session={session_id:'sample',in_flight:true,turn:{id:'turn1'},turns:[],status:'discussing',progress:{},spend_usd:0};
const context=vm.createContext({document:{hidden:true,getElementById:()=>null,querySelector:()=>null},console,
  view:{kind:'session',id:'sample'},sessionData:new Map(),turnDrafts:new Map(),streaming:false,polling:false,offline:false,provPolled:0,sessionDrawn:'sample',
  loadSidebar:async()=>calls.push('sidebar'),renderRun:async()=>calls.push('run'),
  api:async url=>{calls.push(url);return url.includes('/stream?')?{seq:1,text:'partial',done:false}:session;},
  drawSession:()=>calls.push('draw'),paintDraft:()=>calls.push('draft'),planCardDue:()=>false,
});
vm.runInContext(actual('poll')+'\n'+actual('pollStream'),context);
(async()=>{
 let checks=0;
 await context.poll();await context.pollStream();assert.deepEqual(calls,[]);checks++;
 context.document.hidden=false;context.sessionData.set('sample',session);await context.poll();await context.pollStream();assert(calls.includes('sidebar'));assert(calls.includes('draft'));checks++;
 calls.length=0;let finish;context.api=url=>{calls.push(url);return new Promise(resolve=>finish=resolve);};
 const pending=context.pollStream();context.document.hidden=true;finish({seq:2,text:'new partial',done:false});await pending;assert(!calls.includes('draft'));assert.equal(context.turnDrafts.get('sample').seq,1);checks++;
 context.document.hidden=false;context.api=async()=>({seq:2,text:'new partial',done:false});await context.pollStream();assert(calls.includes('draft'));assert.equal(context.turnDrafts.get('sample').seq,2);checks++;
 calls.length=0;context.loadSidebar=()=>new Promise(resolve=>finish=resolve);const poll=context.poll();context.document.hidden=true;finish();await poll;assert.deepEqual(calls,[]);checks++;
 const listeners=[];Object.assign(context,{metaLoaded:true,loadMeta:()=>{calls.push('meta');return Promise.resolve();},loadGithub:()=>{calls.push('github');return Promise.resolve();},poll:()=>calls.push('poll'),pollStream:()=>calls.push('stream')});
 context.document.addEventListener=(name,fn)=>listeners.push(fn);const start=html.indexOf("document.addEventListener('visibilitychange', () => {");const end=html.indexOf('\n});',start)+4;vm.runInContext(html.slice(start,end),context);
 context.document.visibilityState='hidden';listeners[0]();assert.deepEqual(calls,[]);context.document.visibilityState='visible';listeners[0]();await Promise.resolve();assert.deepEqual(calls,['meta','github','poll','stream']);checks++;
 console.log(JSON.stringify({visibility_checks:checks,backend_work_changed:false}));
})().catch(error=>{console.error(error);process.exitCode=1;});
