'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
async function hostFixture(launch=async()=> 'http://127.0.0.1:8765/#setup=private'){
 const windows=[],handlers=new Map(),launches=[],messages=[];let menu;
 class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler(){},setPermissionCheckHandler(){},webRequest:{onBeforeRequest(){}},on(){}};this.webContents.send=(channel,value)=>messages.push({channel,...value});this.webContents.setWindowOpenHandler=()=>{};windows.push(this);}isDestroyed(){return false;}loadURL(url){this.url=url;return Promise.resolve();}show(){}focus(){}close(){this.emit('closed');}}
 const app=new EventEmitter();Object.assign(app,{isPackaged:false,getPath:()=>'/tmp/haskap-policy-test',requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){}});
 const electron={app,BrowserWindow:Window,Menu:{buildFromTemplate:x=>x,setApplicationMenu:value=>{menu=value;}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async()=>{throw Error('No external link should open');}}};
 const runtime={backendFor:()=> 'docker',prepareRoot:()=>'/packaged/source',launch:async(root,action,options)=>{launches.push({root,action});return launch(root,action,options);}};
 const main=path.join(__dirname,'../main.cjs');const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?runtime:name==='./policy.cjs'?require('../policy.cjs'):require(name),__dirname:path.dirname(main),process,URL,Response,console};vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});await Promise.resolve();await Promise.resolve();
 return{windows,handlers,launches,messages,get menu(){return menu;},start:()=>handlers.get('haskap:start')({sender:windows[0].webContents,senderFrame:windows[0].webContents.mainFrame})};
}
test('opening app creates startup only; explicit trusted Start creates isolated workspace',async()=>{
 const host=await hostFixture(),{windows,launches,handlers}=host;
 assert.equal(windows.length,1);assert.equal(launches.length,0);assert.equal(windows[0].url,'haskap://startup/index.html');assert(windows[0].options.webPreferences.preload.endsWith('preload.cjs'));
 const start=handlers.get('haskap:start');assert.throws(()=>start({sender:windows[0].webContents,senderFrame:{url:'https://evil.example'}}));assert.equal(launches.length,0);
 await host.start();assert.equal(launches.length,1);assert.equal(windows.length,2);const prefs=windows[1].options.webPreferences;assert.equal(prefs.nodeIntegration,false);assert.equal(prefs.sandbox,true);assert.equal(prefs.contextIsolation,true);assert(!Object.hasOwn(prefs,'preload'));assert.equal(windows[1].url,'http://127.0.0.1:8765/#setup=private');
});
test('failed startup retains the failure, retry availability and redacted log after page load',async()=>{
 const host=await hostFixture(async()=>{throw Error('Python is missing. Grant http://127.0.0.1:8765/#setup=secret');});await host.start();
 const failure=host.messages.at(-1);assert.match(failure.message,/could not start/);assert.equal(failure.busy,false);assert.match(failure.log,/Python is missing/);assert(!failure.log.includes('secret'));assert.equal(host.windows.length,1);
 // A delayed startup-page load must replay the failure, not replace it with Ready.
 host.windows[0].webContents.emit('did-finish-load');const replay=host.messages.at(-1);assert.equal(replay.message,failure.message);assert.equal(replay.busy,false);assert.match(replay.log,/Python is missing/);assert(!replay.log.includes('secret'));
});
test('retry success replaces an old failure with a ready result',async()=>{
 let attempts=0;const host=await hostFixture(async()=>{if(++attempts===1)throw Error('Temporarily unavailable');return 'http://127.0.0.1:8765/';});await host.start();await host.start();assert.equal(host.launches.length,2);assert.equal(host.windows.length,2);assert.match(host.messages.at(-1).message,/workspace is ready/);assert.equal(host.messages.at(-1).busy,false);
});
test('completed diagnostic keeps its result rather than the generic startup message',async()=>{
 const host=await hostFixture(async(_root,action,{onOutput})=>{assert.equal(action,'doctor');onOutput('Sandbox checks passed.');return 'Sandbox checks passed.';});host.menu[0].submenu.find(item=>item.label==='Check backend sandbox').click();await new Promise(resolve=>setImmediate(resolve));assert.equal(host.messages.at(-1).message,'Backend action completed.');assert.equal(host.messages.at(-1).busy,false);assert.equal(host.windows.length,1);assert.equal(host.messages.filter(item=>item.log==='Sandbox checks passed.').length,1);
});
