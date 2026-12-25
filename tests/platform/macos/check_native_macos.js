// Execute the real native conversation module. No browser, account or model calls.
'use strict';
require('../../ui_refresh/page_t');  // (the page's T in every vm context: tests/ui_refresh/page_t.js)
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=process.argv[2]||path.resolve(__dirname,'../..');
const source=fs.readFileSync(path.join(root,'harness/ui/page/native_macos.js'),'utf8');
const html=fs.readFileSync(path.join(root,'harness/ui/index.html'),'utf8');
const accounts=[{id:'claude-code',name:'Claude subscription',connected:true,chatAvailable:true,reason:'Connected for native conversation with tools disabled.'},
  {id:'chatgpt',name:'ChatGPT subscription',connected:true,chatAvailable:false,reason:'Signed in; native chat unavailable.'}];
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return{promise,resolve,reject};}
function fixture(rows=accounts){
 const timers=[],calls=[],opens=[],bubbles=[];let made=0,sequence=0;const document={activeElement:null};
 class Element{
  constructor(tag,cls='',text=''){this.tagName=tag.toUpperCase();this.className=cls||'';this.textContent=text||'';this.children=[];this.attributes={};this.dataset={};this.disabled=false;this.readOnly=false;this.value='';this.isConnected=true;made++;}
  append(...children){for(const child of children){this.children.push(child);if(child&&typeof child==='object')child.parentElement=this;}}
  replaceChildren(...children){this.children=[];this.append(...children);}
  setAttribute(name,value){this.attributes[name]=String(value);}
  getAttribute(name){return this.attributes[name];}
  remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(child=>child!==this);this.isConnected=false;}
  focus(){document.activeElement=this;}
  requestSubmit(){return this.onsubmit?.({preventDefault(){}});}
  set innerHTML(_){throw Error('Native conversation must render text, never untrusted HTML.');}
 }
 const context=vm.createContext({window:{},console,document,renderSeq:1,
  // (index.html's loading animation, as its words here.)
  uiSay:(node,words)=>{node.textContent=String(words||'');},uiAreaLoader:()=>new Element('div','ui-logo-loader','Loading'),
  el:(tag,cls,text)=>new Element(tag,cls,text),open:(...parts)=>opens.push(parts),requestId:()=>`request-${++sequence}`,
  bubble:message=>{bubbles.push({...message});return new Element('div','bubble',message.text);},
  setTimeout:callback=>{timers.push(callback);return timers.length;},
  api:async url=>{calls.push({method:'GET',url});if(url==='/api/native-macos/accounts')return{accounts:rows};throw Error('Unexpected GET '+url);},
  post:async(url,body)=>{calls.push({method:'POST',url,body:JSON.parse(JSON.stringify(body))});throw Error('Unexpected POST '+url);},
 });
 vm.runInContext(source,context,{filename:'native_macos.js'});
 const page=new Element('main');
 const find=(predicate,node=page)=>[...(predicate(node)?[node]:[]),...node.children.flatMap(child=>typeof child==='object'?find(predicate,child):[])];
 const byId=id=>find(node=>node.id===id)[0];
 const status=()=>find(node=>node.getAttribute('role')==='status').map(node=>node.textContent).join('\n');
 return{context,page,find,byId,status,calls,timers,opens,bubbles,document,Element,get made(){return made;},
  async chat(){await context.window.HaskapNativeMac.providers(page,1,'native-chat');return this;},
  type(text){const input=byId('native-chat-input');input.value=text;input.oninput();},
  submit(){return find(node=>node.tagName==='FORM')[0].requestSubmit();},
 };
}

(async()=>{
 let checks=0;
 {
  const fx=fixture();const nodes={};
  for(const id of ['input','send','composer','box','done','modeopts','planner-change','planner-line','attach','file','hint','thread'])nodes['#'+id]=new fx.Element(id==='input'?'textarea':'div');
  const kept=new Map([['new',{text:'Keep my main-page draft',files:[]}]]);
  Object.assign(fx.context,{meta:{native_macos:{conversation_only:true,agent_execution:false}},view:{kind:'none'},composerFor:'',
    $:selector=>nodes[selector],drafts:{get:key=>kept.get(key),set:(key,value)=>kept.set(key,value)},
    draftFiles:key=>({files:kept.get(key)?.files||[]}),drawFiles(){},sendMode:mode=>{nodes['#send'].dataset.mode=mode;}});
  const native=fx.context.window.HaskapNativeMac;
  native.mainComposer();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(nodes['#input'].value,'Keep my main-page draft');assert(!nodes['#send'].disabled);
  assert(nodes['#planner-change'].hidden);assert.match(nodes['#planner-line'].textContent,/Claude conversation/);
  assert(!nodes['#hint'].textContent.includes('Haskap has no model'));
  let body;fx.context.post=async(_url,data)=>{body=data;return{status:'done',text:'Actual main-page response'};};
  await native.sendMain();assert.equal(body.text,'Keep my main-page draft');
  assert.equal(nodes['#input'].value,'');assert.equal(kept.get('new').text,'');
  assert.equal(nodes['#thread'].children.length,2);assert.equal(nodes['#thread'].children[1].textContent,'Actual main-page response');checks++;
  nodes['#input'].value='Keep attached files';native.mainInput('Keep attached files');kept.set('new',{text:'Keep attached files',files:['retained-file']});
  native.mainComposer();assert(nodes['#send'].disabled);assert(nodes['#attach'].disabled);assert(nodes['#file'].disabled);
  assert.match(nodes['#hint'].textContent,/Remove the attached files/);const before=fx.calls.length;
  await native.sendMain();assert.equal(fx.calls.length,before);assert.equal(kept.get('new').files[0],'retained-file');checks++;
  fx.context.meta={native_macos:{conversation_only:false,agent_execution:true}};
  const untouched=nodes['#input'].value, beforeReadyCalls=fx.calls.length;
  assert.equal(native.isMain(),false);assert.equal(native.mainComposer(),false);
  assert.equal(await native.sendMain(),false);
  assert.equal(nodes['#input'].value,untouched);assert.equal(fx.calls.length,beforeReadyCalls);checks++;
  fx.context.meta={};assert.equal(native.isMain(),false);assert.equal(native.mainComposer(),false);checks++;
 }
 {
  const fx=fixture();assert.equal(fx.calls.length,0);assert.equal(fx.page.children.length,0);
  assert.match(html,/await window\.HaskapNativeMac\.providers/);
  assert(!html.includes('window.HaskapNativeMac.welcome(e)'));
  const parent=new fx.Element('section');fx.context.window.HaskapNativeMac.welcome(parent);
  assert.equal(parent.children.length,0);assert.equal(fx.calls.length,0);checks++;
 }
 {
  const fx=fixture();await fx.context.window.HaskapNativeMac.providers(fx.page,1);
  assert.equal(fx.find(node=>node.textContent==='Start conversation').length,1,'ChatGPT must not claim native chat support');
  fx.context.post=async(url,body)=>{fx.calls.push({method:'POST',url,body});return{account:{connected:true}};};
  const button=fx.find(node=>node.textContent==='Check connection')[0];await button.onclick();
  assert.equal(fx.calls.at(-1).url,'/api/native-macos/connect/claude-code');assert(!button.disabled);assert.match(fx.status(),/Account connected/);checks++;
 }
 {
  const fx=await fixture().chat();const send=fx.byId('native-chat-send'),input=fx.byId('native-chat-input');
  assert(send.disabled);assert.equal(fx.document.activeElement,input);fx.type('   ');assert(send.disabled);fx.type('Hello from the actual composer');assert(!send.disabled);
  let prevented=0;input.onkeydown({key:'Enter',shiftKey:false,isComposing:true,preventDefault(){prevented++;}});
  input.onkeydown({key:'Enter',shiftKey:true,isComposing:false,preventDefault(){prevented++;}});assert.equal(prevented,0);
  const waiting=deferred();fx.context.post=async(url,body)=>{fx.calls.push({method:'POST',url,body:JSON.parse(JSON.stringify(body))});return waiting.promise;};
  const submitted=fx.submit();assert(send.disabled);assert(input.readOnly);await fx.submit();assert.equal(fx.calls.filter(call=>call.method==='POST').length,1,'busy suppresses duplicate submit');
  waiting.resolve({status:'running'});await submitted;assert.equal(fx.timers.length,1);
  fx.context.api=async url=>{fx.calls.push({method:'GET',url});return{status:'done',text:'Real reply <script>literal text</script>'};};
  await fx.timers.shift()();assert.equal(input.value,'');assert(send.disabled);assert(!input.readOnly);
  const transcript=fx.find(node=>node.getAttribute('aria-label')==='Conversation messages')[0];
  assert.equal(transcript.children.length,2);assert.equal(transcript.children[0].textContent,'Hello from the actual composer');assert.equal(transcript.children[1].textContent,'Real reply <script>literal text</script>');checks++;
 }
 {
  const fx=await fixture().chat();fx.type('Preserve this draft after transport loss');let attempted=0;const bodies=[];
  fx.context.post=async(_url,body)=>{bodies.push(JSON.parse(JSON.stringify(body)));if(++attempted===1)throw Error('offline');return{status:'done',text:'Recovered reply'};};
  await fx.submit();assert.equal(fx.byId('native-chat-input').value,'Preserve this draft after transport loss');assert(!fx.byId('native-chat-send').disabled);assert.match(fx.status(),/draft is kept; retry uses the same request/);
  await fx.submit();assert.equal(bodies[0].request_id,bodies[1].request_id);assert.equal(bodies[0].text,bodies[1].text);assert.equal(fx.byId('native-chat-input').value,'');checks++;
 }
 {
  const fx=await fixture().chat();fx.type('Keep the task when the provider refuses it');
  fx.context.post=async()=>({status:'error',error:'Provider usage limit reached.'});await fx.submit();
  assert.match(fx.status(),/Provider usage limit reached/);assert.equal(fx.byId('native-chat-input').value,'Keep the task when the provider refuses it');assert(!fx.byId('native-chat-send').disabled);assert(!fx.byId('native-chat-input').readOnly);checks++;
 }
 {
  const fx=await fixture(accounts.map(account=>({...account,chatAvailable:false}))).chat();fx.type('No enabled account');
  assert(fx.byId('native-chat-send').disabled);await fx.submit();assert.equal(fx.calls.filter(call=>call.method==='POST').length,0);checks++;
 }
 {
  const fx=fixture(),waiting=deferred();fx.context.api=()=>waiting.promise;
  const pending=fx.context.window.HaskapNativeMac.providers(fx.page,1,'native-chat');fx.page.isConnected=false;waiting.resolve({accounts});await pending;
  assert.equal(fx.find(node=>node.tagName==='FORM').length,0,'stale account read must not draw a removed page');checks++;
 }
 {
  const fx=await fixture().chat();fx.type('Wait for the running request');fx.context.post=async()=>({status:'running'});await fx.submit();
  fx.context.api=async()=>{throw Error('transport dropped');};await fx.timers.shift()();
  assert.match(fx.status(),/Connection lost/);assert.equal(fx.byId('native-chat-input').value,'Wait for the running request');assert(fx.byId('native-chat-send').disabled,'unresolved in-flight request must not be resubmitted');checks++;
 }
 {
  const fx=await fixture().chat(),postWaiting=deferred(),pollWaiting=deferred();let jobReads=0;const bodies=[];
  fx.context.post=async(_url,body)=>{bodies.push(JSON.parse(JSON.stringify(body)));return postWaiting.promise;};
  fx.context.api=async url=>{if(url==='/api/native-macos/accounts')return{accounts};jobReads++;return pollWaiting.promise;};
  fx.type('Keep one request across navigation');const sent=fx.submit();
  fx.page.isConnected=false;fx.context.renderSeq=2;const reopened=new fx.Element('main');
  await fx.context.window.HaskapNativeMac.providers(reopened,2,'native-chat');
  assert.equal(jobReads,0,'reopening while POST is unresolved must not poll a nonexistent job');
  postWaiting.resolve({status:'running'});await sent;assert.equal(fx.timers.length,1);
  const scheduled=fx.timers.shift(),firstPoll=scheduled(),duplicatePoll=scheduled();
  assert.equal(jobReads,1,'overlapping timer callbacks must not poll twice');
  reopened.isConnected=false;fx.context.renderSeq=3;const latest=new fx.Element('main');
  await fx.context.window.HaskapNativeMac.providers(latest,3,'native-chat');assert.equal(jobReads,1,'reopen must share the outstanding poll');
  pollWaiting.resolve({status:'done',request_id:bodies[0].request_id,text:'One actual response'});await firstPoll;await duplicatePoll;
  const transcript=fx.find(node=>node.getAttribute('aria-label')==='Conversation messages',latest)[0];
  assert.equal(transcript.children.length,2);assert.equal(transcript.children[1].textContent,'One actual response');
  await scheduled();assert.equal(jobReads,1,'late duplicate timer must not commit or request again');
  assert.equal(transcript.children.length,2);assert.equal(fx.find(node=>node.id==='native-chat-input',latest)[0].value,'');checks++;
 }
 {
  const fx=await fixture().chat(),waiting=deferred();fx.context.post=()=>waiting.promise;
  fx.type('Preserve the reopened draft');const sent=fx.submit();
  fx.page.isConnected=false;fx.context.renderSeq=2;const reopened=new fx.Element('main');
  await fx.context.window.HaskapNativeMac.providers(reopened,2,'native-chat');
  waiting.reject(Error('lost POST response'));await sent;
  const input=fx.find(node=>node.id==='native-chat-input',reopened)[0];
  const send=fx.find(node=>node.id==='native-chat-send',reopened)[0];
  const status=fx.find(node=>node.getAttribute('role')==='status',reopened).map(node=>node.textContent).join('\n');
  assert.equal(input.value,'Preserve the reopened draft');assert(!input.readOnly,'transport failure must unlock the currently visible composer');assert(!send.disabled);assert.match(status,/draft is kept/);checks++;
 }
 {
  const fx=await fixture().chat();let request,reads=0;
  fx.type('Correlate the response to the request');fx.context.post=async(_url,body)=>{request=body.request_id;return{status:'running'};};await fx.submit();
  fx.context.api=async()=>++reads===1?{status:'done',request_id:'another-request',text:'Wrong reply'}:{status:'done',request_id:request,text:'Matched reply'};
  await fx.timers.shift()();assert(fx.byId('native-chat-input').readOnly);assert.equal(fx.find(node=>node.getAttribute('aria-label')==='Conversation messages')[0].children.length,1);
  await fx.timers.shift()();const transcript=fx.find(node=>node.getAttribute('aria-label')==='Conversation messages')[0];
  assert.equal(transcript.children.length,2);assert.equal(transcript.children[1].textContent,'Matched reply');checks++;
 }
 console.log(JSON.stringify({native_macos_checks:checks,live_model_calls:0}));
})().catch(error=>{console.error(error);process.exitCode=1;});
