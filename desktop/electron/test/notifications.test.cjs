'use strict';
// Notifications in the desktop app: the workspace page asks the main process through its preload
// bridge (workspace/preload.cjs); main checks the sender and the payload, shows Electron's own
// Notification (never the web 'notifications' permission), opens the item on a click, flashes the
// taskbar for what needs the person, and keeps the window in the tray only when the person chose it.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),{EventEmitter}=require('node:events');
const policy=require('../policy.cjs');
async function fixture({supported=true}={}){
  const windows=[],handlers=new Map(),notes=[],trays=[];let quits=0;
  class Window extends EventEmitter{constructor(options){super();this.options=options;this.webContents=new EventEmitter();this.webContents.mainFrame={url:'haskap://startup/index.html'};this.webContents.session={setPermissionRequestHandler:fn=>{this.permission=fn;},setPermissionCheckHandler:fn=>{this.check=fn;},webRequest:{onBeforeRequest(){}},on(){},removeListener(){}};this.sent=[];this.webContents.send=(channel,value)=>this.sent.push([channel,value]);this.webContents.getURL=()=>this.url||'';this.webContents.setWindowOpenHandler=()=>{};this.flashes=[];this.hidden=false;this.focused=false;this.shown=0;windows.push(this);}
    isDestroyed(){return false;}loadURL(url){this.url=url;this.webContents.mainFrame={url};return Promise.resolve();}show(){this.hidden=false;this.shown++;}focus(){this.focused=true;}hide(){this.hidden=true;}close(){const e={defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};this.emit('close',e);if(!e.defaultPrevented)this.emit('closed');return e;}isFocused(){return this.focused;}flashFrame(on){this.flashes.push(on);}isMinimized(){return false;}}
  class Note extends EventEmitter{constructor(options){super();this.options=options;notes.push(this);}show(){this.visible=true;}static isSupported(){return supported;}}
  class TrayStub extends EventEmitter{constructor(icon){super();this.icon=icon;trays.push(this);}setToolTip(t){this.tip=t;}setContextMenu(m){this.menu=m;}destroy(){this.destroyed=true;}}
  const app=new EventEmitter();Object.assign(app,{isPackaged:false,setPath(){},getPath:()=>'/tmp/haskap-notify-test',requestSingleInstanceLock:()=>true,whenReady:()=>Promise.resolve(),quit(){quits++;}});
  const electron={app,BrowserWindow:Window,Notification:Note,Tray:TrayStub,Menu:{buildFromTemplate:x=>x,setApplicationMenu(){}},dialog:{showMessageBox:async()=>({response:0})},ipcMain:{handle:(name,fn)=>handlers.set(name,fn)},protocol:{registerSchemesAsPrivileged(){},handle(){}},shell:{openExternal:async()=>{}}};
  const runtime={backendFor:()=>'docker',stopLocal:async()=>{},prepareRoot:()=>'/packaged/source',launch:async()=>'http://127.0.0.1:8765/'};
  const main=path.join(__dirname,'../main.cjs');
  const context={require:name=>name==='electron'?electron:name==='./runtime.cjs'?runtime:name==='./policy.cjs'?policy:name==='./removal.cjs'?{}:name==='./legacy.cjs'?{offerRemoval:async()=>'skipped'}:name==='./signin.cjs'?{...require('../signin.cjs'),openTerminal:async()=>({})}:require(name),__dirname:path.dirname(main),process:{platform:'linux',env:{HASKAP_SKIP_LEGACY_CHECK:'1'},resourcesPath:'',execPath:process.execPath,pid:1},setTimeout,URL,Response,console};
  vm.runInNewContext(fs.readFileSync(main,'utf8'),context,{filename:'main.cjs'});await Promise.resolve();await Promise.resolve();
  await handlers.get('haskap:start')({sender:windows[0].webContents,senderFrame:windows[0].webContents.mainFrame});
  const ws=windows[1];const from=ws=>({sender:ws.webContents,senderFrame:ws.webContents.mainFrame});
  return{windows,ws,handlers,notes,trays,app,from,get quits(){return quits;}};
}
test('the workspace has the notification bridge and still no web notifications permission',async()=>{
  const h=await fixture();
  assert.equal(h.ws.options.webPreferences.preload,path.join(__dirname,'..','workspace','preload.cjs'));
  assert.equal(h.ws.options.webPreferences.sandbox,true);assert.equal(h.ws.options.webPreferences.nodeIntegration,false);assert.equal(h.ws.options.webPreferences.contextIsolation,true);
  let granted=null;h.ws.permission({getURL:()=>'http://127.0.0.1:8765/'},'notifications',v=>{granted=v;},{requestingUrl:'http://127.0.0.1:8765/'});assert.equal(granted,false);
  assert.equal(h.ws.check({},'notifications','http://127.0.0.1:8765'),false);
  const main=fs.readFileSync(path.join(__dirname,'../main.cjs'),'utf8');assert(main.includes("permission==='clipboard-sanitized-write'"));assert(!/setBadgeCount|dock\.setBadge|setOverlayIcon/.test(main));
  const preload=fs.readFileSync(path.join(__dirname,'../workspace/preload.cjs'),'utf8');assert.deepEqual([...preload.matchAll(/ipcRenderer\.(?:invoke|on)\('([^']+)'/g)].map(m=>m[1]),['haskap:notify','haskap:tray','haskap:notification-click']);assert(!preload.includes('require(\'fs\')')&&!preload.includes('child_process'));
  assert(require('../package.json').build.files.includes('workspace/preload.cjs'));
});
test('a notification is shown by the main process, opens its item and flashes for what needs you',async()=>{
  const h=await fixture();const notify=h.handlers.get('haskap:notify');
  assert.equal(await notify(h.from(h.ws),{id:'n-1a2b',title:'Approval needed',body:'Haskap wants to push 4 commits.',needs:true}),true);
  const [n]=h.notes;assert.equal(n.options.title,'Approval needed');assert.equal(n.options.body,'Haskap wants to push 4 commits.');assert.equal(n.options.silent,true);assert.equal(n.visible,true);
  assert.deepEqual(h.ws.flashes,[true]);
  h.ws.focused=false;n.emit('click');assert.equal(h.ws.focused,true);assert.deepEqual(h.ws.sent.at(-1),['haskap:notification-click','n-1a2b']);
  h.ws.emit('focus');assert.deepEqual(h.ws.flashes,[true,false]);
  await notify(h.from(h.ws),{id:'n-2',title:'Run finished',body:'',needs:false});assert.deepEqual(h.ws.flashes,[true,false]);
});
test('only the workspace main frame on the backend origin may ask, with a valid payload',async()=>{
  const h=await fixture();const notify=h.handlers.get('haskap:notify'),tray=h.handlers.get('haskap:tray');
  assert.throws(()=>notify(h.from(h.windows[0]),{id:'n-1',title:'x'}),/only from the Haskap workspace/);
  assert.throws(()=>notify({sender:h.ws.webContents,senderFrame:{url:'http://127.0.0.1:8765/'}},{id:'n-1',title:'x'}),/only from the Haskap workspace/);
  h.ws.webContents.mainFrame={url:'https://evil.example/'};assert.throws(()=>notify(h.from(h.ws),{id:'n-1',title:'x'}),/only from the Haskap workspace/);
  h.ws.webContents.mainFrame={url:'http://127.0.0.1:8765/'};
  for(const bad of [null,'x',[],{id:'../x',title:'t'},{id:'n-1',title:''},{id:'n-1',title:7},{id:'',title:'t'}])assert.equal(await notify(h.from(h.ws),bad),false);
  assert.equal(h.notes.length,0);
  assert.throws(()=>tray(h.from(h.ws),'yes'),/on or off/);
  assert.deepEqual(policy.notificationPayload({id:'n-1',title:'A\u0007 title\n',body:'x'.repeat(400),needs:'yes'}),{id:'n-1',title:'A title',body:'x'.repeat(300),needs:false});
});
test('no notification where the system has none',async()=>{
  const h=await fixture({supported:false});assert.equal(await h.handlers.get('haskap:notify')(h.from(h.ws),{id:'n-1',title:'x'}),false);assert.equal(h.notes.length,0);
});
test('closing the window quits unless the person chose the tray; the tray has Open and Quit',async()=>{
  let h=await fixture();let e=h.ws.close();assert.equal(e.defaultPrevented,false);assert.equal(h.trays.length,0);
  h=await fixture();assert.equal(await h.handlers.get('haskap:tray')(h.from(h.ws),true),true);
  e=h.ws.close();assert.equal(e.defaultPrevented,true);assert.equal(h.ws.hidden,true);assert.equal(h.trays.length,1);
  const menu=h.trays[0].menu;assert.equal(JSON.stringify(menu.filter(i=>i.label).map(i=>i.label)),JSON.stringify(['Open Haskap','Quit Haskap']));
  menu[0].click();assert.equal(h.ws.hidden,false);assert.equal(h.ws.focused,true);
  h.ws.close();assert.equal(h.trays.length,1,'one tray icon');
  menu.find(i=>i.label==='Quit Haskap').click();assert.equal(h.quits,1);e=h.ws.close();assert.equal(e.defaultPrevented,false,'quitting closes it');
  h=await fixture();await h.handlers.get('haskap:tray')(h.from(h.ws),true);h.ws.close();await h.handlers.get('haskap:tray')(h.from(h.ws),false);assert.equal(h.trays[0].destroyed,true);
  h.app.emit('before-quit',{preventDefault(){}});
});
