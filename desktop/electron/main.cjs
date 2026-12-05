'use strict';
const {app,BrowserWindow,Menu,dialog,ipcMain,protocol,shell,clipboard,Notification,Tray}=require('electron');
const path=require('node:path'),fs=require('node:fs');
// Keep existing profiles, sessions and backend data when the OS display name changes.
const profile=app.getPath('userData');
if(path.basename(profile)==='Haskap OSS')app.setPath('userData',path.join(path.dirname(profile),'Haskap'));
const policy=require('./policy.cjs'),runtime=require('./runtime.cjs'),signin=require('./signin.cjs'),removal=require('./removal.cjs'),legacy=require('./legacy.cjs'),setupFlow=require('./setup_flow.cjs');
protocol.registerSchemesAsPrivileged([{scheme:'haskap',privileges:{standard:true,secure:true,supportFetchAPI:true}}]);
let startup=null,workspace=null,busy=false,allowedOrigin=null,logTail='',currentStatus='Ready to start Haskap.';
// Notifications (haskap://app/notify and /tray, policy.appAction): the tray choice the page last gave (Settings > Notifications, off by default),
// the tray icon while the window is hidden to it, whether the app is quitting, and the notifications still shown.
let keepInTray=false,tray=null,quitting=false;const shownNotes=new Set();
const docs={python:'https://www.python.org/downloads/',support:'https://github.com/haskap-oss/Haskap'};
const source=app.isPackaged?path.join(process.resourcesPath,'Haskap'):path.join(__dirname,'staged','Haskap');
let nativeRoot=null,backendStarted=false;
const backend=runtime.backendFor(process.platform,process.env.HASKAP_DESKTOP_BACKEND||'');
// Mac and the opt-in native-windows backend run one managed local API process (no VM).
const localApi=['native-macos','native-windows'].includes(backend);
const dataHome=path.join(app.getPath('userData'),'backend-data');
const requirements={
  darwin:{platform:'macOS',items:[['Operating system','macOS 13 or later.'],['Runtime','Python 3.12 is bundled. No separate Python, Homebrew or virtual machine is required.'],['Agent isolation','Agent commands require all native isolation checks to pass at startup. If a check fails, agent commands are disabled; chat remains available.']]},
  win32:{platform:'Windows',items:[['Architecture','x86-64 or ARM64. Install the matching Haskap package.'],['Python','Included with Haskap. Nothing to install.'],['Container engine','Docker Desktop for Windows (docs.docker.com/desktop/setup/install/windows-install), using Linux containers. If it is installed but not running, Start Haskap starts it for you.'],['Agent isolation','The engine must support Landlock ABI 6 or later, seccomp user notification and bubblewrap. Kernel capabilities are checked at startup; WSL alone does not establish compatibility.'],['Resource limits','CPU and memory limits are configured in Docker or WSL settings. Haskap does not change them.']]},
  linux:{platform:'Linux',items:[['Architecture','x86-64 or ARM64. Install the matching Haskap package; architecture emulation is not supported.'],['Agent isolation','Landlock ABI 6 or later, seccomp user notification and bubblewrap.'],['System packages','Required system packages must be installed before startup. The desktop app cannot request sudo authorization.']]}
}[process.platform];
// The Linux desktop's first start (setup_flow.cjs): setupState is where this computer is
// ({mode: first | resume | installed, size, installed}; null on other backends), installSize
// the size installing now (or whose install stopped), installFailed whether it stopped,
// lastProgress the rows the startup window shows, more whether Install more… asked for the sizes.
let setupState=null,installSize=null,installFailed=false,lastProgress=null,progressWatch=null,progressPending=false,installTray=false,more=false,offerCache=null;
function setupInfo(){if(backend!=='native'||!setupState)return{mode:'plain'};return{mode:more?'more':setupState.mode,size:installSize||setupState.size,installed:setupState.installed,installing:Boolean(installSize),failed:installFailed};}
function payload(log){return{message:currentStatus,busy,log,requirements,setup:setupInfo(),progress:installSize?lastProgress:null};}
function status(message,{log='',isBusy=busy}={}){currentStatus=policy.redact(message);if(log)logTail=(logTail+policy.redact(log)).slice(-100000);if(startup&&!startup.isDestroyed())startup.webContents.send('haskap:status',{...payload(policy.redact(log)),busy:isBusy});}
function offer(){if(!offerCache)offerCache=setupFlow.readSizes(nativeRoot||source);return offerCache;}
// Reads the progress setup last wrote (never a timer of its own: setup's output and the state
// folder's changes are what make it read again).
function refreshProgress(){if(!installSize)return;try{lastProgress=setupFlow.progressView(offer(),installSize,setupFlow.readProgress(dataHome));}catch(_){lastProgress=null;}}
function watchProgress(){if(progressWatch||!installSize)return;const folder=path.dirname(setupFlow.progressFile(dataHome));if(!fs.existsSync(folder))return;
  try{progressWatch=fs.watch(folder,()=>{if(progressPending)return;progressPending=true;setTimeout(()=>{progressPending=false;refreshProgress();status(currentStatus);},250);});}catch(_){progressWatch=null;}}
function stopWatching(){if(progressWatch){try{progressWatch.close();}catch(_){}progressWatch=null;}}
function showMain(){if(workspace&&!workspace.isDestroyed())return showWorkspace();if(startup&&!startup.isDestroyed()){startup.show();startup.focus();}else createStartup();}
// "Close the window" while installing: the window hides and installing carries on (a tray icon
// brings it back where the desktop has one; opening Haskap again does everywhere).
function hideWhileInstalling(){if(!startup||startup.isDestroyed())return;startup.hide();if(Tray&&!tray){ensureTray();installTray=true;}}
// The system notification when installing finishes while the startup window is hidden or not
// focused. Returns whether it was shown.
function notifyInstalled(){if(!Notification||typeof Notification.isSupported!=='function'||!Notification.isSupported())return false;
  const note=new Notification({title:'Haskap is installed',body:'Set up the owner to start using Haskap.',icon:path.join(__dirname,'build','icon.png')});shownNotes.add(note);
  note.on('click',()=>{shownNotes.delete(note);showMain();});note.on('close',()=>shownNotes.delete(note));note.show();return true;}
// Installs ``size`` (the first start's choice, a resumed one, or Install more…): recorded first,
// so a closed or restarted app resumes it; it only adds to what is installed.
async function startInstall(size){
  if(busy||backend!=='native')return;const userData=app.getPath('userData');
  setupFlow.writeChoice(userData,{size,state:'installing',installed:setupState&&setupState.installed});setupState=setupFlow.mode(userData,dataHome);
  try{nativeRoot=runtime.prepareRoot(source,userData,{backend});}catch(_){/* startBackend reports it */}
  more=false;installSize=size;installFailed=false;refreshProgress();return startBackend('run',{size});
}
function verifySender(event){if(!startup||event.sender!==startup.webContents||!event.senderFrame||event.senderFrame!==startup.webContents.mainFrame||!(event.senderFrame.url===policy.STARTUP||event.senderFrame.url===policy.REMOVE))throw Error('This action is available only from the bundled startup views.');}
async function openExternal(raw){const url=policy.externalURL(raw);if(!url)return;const owner=workspace&&!workspace.isDestroyed()?workspace:startup;const choice=await dialog.showMessageBox(owner,{type:'question',buttons:['Cancel','Open link'],defaultId:0,cancelId:0,message:'Open this external link?',detail:url.href});if(choice.response===1)await shell.openExternal(url.href);}
function guardWindow(window,session,origin=null){
  const allowed=raw=>origin?policy.backendNavigation(raw,origin):policy.startupURL(raw);
  window.webContents.on('will-navigate',(event,url)=>{if(!allowed(event.url||url)){event.preventDefault();void openExternal(event.url||url);}});
  window.webContents.on('will-frame-navigate',(event,details)=>{const url=typeof details==='string'?details:(details?.url||event.url);if(!allowed(url))event.preventDefault();});
  window.webContents.on('will-redirect',(event,url)=>{if(!allowed(event.url||url))event.preventDefault();});
  window.webContents.setWindowOpenHandler(details=>{const {url}=details;const action=policy.appAction(url);if(action){void runAppAction(action,{window,referrer:details.referrer&&details.referrer.url});return{action:'deny'};}if(origin&&policy.backendNavigation(url,origin)){void window.loadURL(url);}else void openExternal(url);return{action:'deny'};});
  window.webContents.on('will-attach-webview',event=>event.preventDefault());
  session.setPermissionRequestHandler((contents,permission,callback,details)=>callback(policy.workspacePermission(permission,(details&&details.requestingUrl)||contents.getURL(),origin,details&&details.mediaTypes)));
  session.setPermissionCheckHandler((contents,permission,requestingOrigin,details)=>policy.workspacePermission(permission,requestingOrigin+'/',origin,details&&details.mediaType));
  session.webRequest.onBeforeRequest((details,callback)=>{const permitted=origin?policy.backendResource(details.url,origin):policy.startupURL(details.url);callback({cancel:!permitted});});
  // The spellchecker follows Haskap's language in force (Settings, System, Language), which each JSON answer of the backend
  // names (X-Haskap-Language-In-Force). On macOS the system's spellchecker picks the language itself.
  if(origin&&process.platform!=='darwin')session.webRequest.onHeadersReceived((details,callback)=>{
    try{if(policy.backendResource(details.url,origin)){const h=details.responseHeaders||{};const k=Object.keys(h).find(x=>x.toLowerCase()==='x-haskap-language-in-force');const code=k?String([].concat(h[k])[0]||''):'';
      if(code&&code!==session._haskapSpell){session._haskapSpell=code;const langs=policy.spellLanguages(code,session.availableSpellCheckerLanguages);if(langs.length)session.setSpellCheckerLanguages(langs);}}}catch(e){/* the spellchecker stays as it was */}
    callback({});});
  if(session._haskapDownloadHandler)session.removeListener('will-download',session._haskapDownloadHandler);
  session._haskapDownloadHandler=(event,item)=>{if(!origin||!policy.backendResource(item.getURL(),origin)){event.preventDefault();return;}item.setSaveDialogOptions({title:'Save Haskap download',defaultPath:path.basename(item.getFilename())});};session.on('will-download',session._haskapDownloadHandler);
}
// Whether a notification action came from the workspace window, its page on the backend's exact origin (and, when the
// request names one, from a page on that origin): never the startup views, never another origin.
function fromWorkspace(from){const w=from&&from.window;if(!workspace||workspace.isDestroyed()||w!==workspace||!allowedOrigin)return false;
  if(!policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin))return false;return !from.referrer||policy.backendNavigation(from.referrer,allowedOrigin);}
function showWorkspace(){if(!workspace||workspace.isDestroyed())return;if(workspace.isMinimized&&workspace.isMinimized())workspace.restore();workspace.show();workspace.focus();}
// A notification from the page, shown by Electron's own Notification: the system's notification centre (GNOME, KDE,
// Windows, macOS), which keeps Do Not Disturb. Silent: the page plays its own sound when the person chose one.
// Clicking it shows and focuses the window and opens the item; what needs the person also flashes the taskbar entry.
// No dock or launcher badge. Returns whether it was shown.
function notify(raw){const n=policy.notificationPayload(raw);if(!n||!Notification||typeof Notification.isSupported!=='function'||!Notification.isSupported())return false;
  const note=new Notification({title:n.title,body:n.body,silent:true,icon:path.join(__dirname,'build','icon.png')});shownNotes.add(note);if(shownNotes.size>20)shownNotes.delete(shownNotes.values().next().value);
  // The click opens the item through one fixed call (policy.notificationClickScript: the id is a checked token, never other text).
  note.on('click',()=>{shownNotes.delete(note);showWorkspace();const script=policy.notificationClickScript(n.id);if(script&&workspace&&!workspace.isDestroyed()&&policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin))workspace.webContents.executeJavaScript(script,true).catch(()=>{});});note.on('close',()=>shownNotes.delete(note));note.show();
  if(n.needs&&workspace&&!workspace.isDestroyed()&&!workspace.isFocused())workspace.flashFrame(true);return true;}
// The tray choice: off removes the tray icon (closing the window quits again).
function setTray(on){keepInTray=on===true;if(!keepInTray&&tray){tray.destroy();tray=null;}return keepInTray;}
function ensureTray(){if(tray||!Tray)return;tray=new Tray(path.join(__dirname,'build','icon.png'));tray.setToolTip('Haskap OSS');tray.setContextMenu(Menu.buildFromTemplate([{label:'Open Haskap',click:()=>showMain()},{type:'separator'},{label:'Quit Haskap',click:()=>{quitting=true;app.quit();}}]));tray.on('click',()=>showMain());}
function workspaceAvailable(){return Boolean(workspace&&!workspace.isDestroyed()&&!busy&&policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin));}
async function runWorkspaceCommand(command){
  const script=policy.workspaceCommandScript(command);if(!script||!workspaceAvailable())return false;
  try{const changed=await workspace.webContents.executeJavaScript(script,false);if(changed===true){workspace.show();workspace.focus();return true;}}catch(_){}
  return false;
}
// Opens the person's own terminal on Claude Code's sign-in (signin.cjs: fixed command, verified binary; nothing from a page).
// The menu action returns once the terminal is open; a sign-in that ends without success is reported afterwards, separately.
async function claudeSignInInTerminal(){try{const opened=await signin.openTerminal({backend,dataHome,root:nativeRoot});void opened.exited.then(({code})=>{if(code)void dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'warning',message:'Claude sign-in did not complete',detail:'The sign-in terminal closed with exit code '+code+'. Choose Sign in to Claude in Terminal again to retry.',buttons:['OK']}).catch(()=>{});});}catch(error){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'error',message:'Could not open the Claude sign-in terminal',detail:policy.redact(String(error.message||error)),buttons:['OK']});}}
// The workspace's own loopback origin is trusted (policy.backendURL already refuses
// anything but 127.0.0.1), so it opens in the system browser without the external-link
// confirmation. The browser keeps its own session and signs in as the owner.
async function openWorkspaceInBrowser(){
  if(!allowedOrigin){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:'Start Haskap first',detail:'The workspace address exists once the backend has started.',buttons:['OK']});return;}
  await shell.openExternal(allowedOrigin);
}
// A fixed application action requested by the page through a policy-validated
// haskap://app address (never renderer data beyond the fixed action name, and for a
// notification its validated words). from: the window that asked and its referrer.
async function runAppAction(action,from){
  if(!fromWorkspace(from))return false;
  if(action.name==='notify'||action.name==='tray'){return action.name==='notify'?notify(action.notification):setTray(action.on);}
  try{
    if(action.name==='open-browser')return await openWorkspaceInBrowser();
    if(action.name==='remove')return void await beginRemoval(action.mode);
  }catch(error){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'error',message:'Haskap could not perform this action',detail:policy.redact(String(error.message||error)),buttons:['OK']});}
}
function copyWorkspaceAddress(){if(allowedOrigin&&clipboard)clipboard.writeText(allowedOrigin);}
// Removal, fully inside the app (macOS and Linux packages): the bundled helper runs
// detached after this app's own typed confirmation; no download, no terminal.
async function beginRemoval(mode){
  if(busy){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:'Haskap is busy',detail:'Finish the current backend action before removing Haskap.',buttons:['OK']});return;}
  if(!startup||startup.isDestroyed())createStartup();
  await startup.loadURL(policy.REMOVE);
  startup.webContents.send('haskap:remove-request',{mode});
}
async function performRemoval(mode){
  if(busy)throw Error('Finish the current Haskap action before removing the app.');
  busy=true;updateApplicationMenu();let stopped=false;
  status('Checking the removal request…');
  try{
    const root=nativeRoot||(backend==='native'?runtime.prepareRoot(source,app.getPath('userData'),{backend}):source);
    const spec=removal.request({mode,userData:app.getPath('userData'),source:root});
    const prepared=removal.prepare(spec,root);
    await removal.preflight(prepared);
    status('Stopping Haskap’s backend for removal…');stopped=true;
    if(localApi)await runtime.stopLocal();
    else if(backend!=='native'||fs.existsSync(path.join(root,'.venv','bin','python')))await runtime.launch(root,'stop',{backend,dataHome});
    await removal.launch(prepared);
    status('Removing Haskap. This window closes now; the receipt appears in your home folder afterwards.');
    setTimeout(()=>app.quit(),1500);
  }catch(error){busy=false;updateApplicationMenu();status('Removal could not start: '+String(error.message||error));
    // The backend may already be stopped: bring it back as Start / reconnect does (it reports its own result).
    if(stopped)void startBackend();
    throw error;}
}
function updateApplicationMenu(){
  const workspaceItem=(id,label,command,accelerator)=>({id,label,enabled:workspaceAvailable(),...(accelerator?{accelerator}:{}),click:()=>runWorkspaceCommand(command)});
  const settings=()=>workspaceItem('workspace-settings','Settings…','settings','CmdOrCtrl+,');
  const file={label:'File',submenu:[workspaceItem('workspace-new','New conversation','newConversation','CmdOrCtrl+N'),workspaceItem('workspace-home','Home','home'),...(process.platform==='darwin'?[]:[{type:'separator'},settings()]),{type:'separator'},{role:'close'},...(process.platform==='darwin'?[]:[{role:'quit'}])]};
  const backendMenu={label:'Backend',submenu:[{label:'Start / reconnect',click:()=>void startBackend()},{label:'Open workspace in browser',enabled:Boolean(allowedOrigin)&&!busy,click:()=>void openWorkspaceInBrowser().catch(()=>{})},{label:'Copy workspace address',enabled:Boolean(allowedOrigin),click:()=>copyWorkspaceAddress()},{label:'Owner recovery',click:()=>void startBackend('recover-owner')},{label:'Startup and requirements',click:()=>createStartup()},...(backend==='native'?[{id:'install-more',label:'Install more…',enabled:!busy&&Boolean(setupState&&setupState.mode==='installed'),click:()=>openInstallMore()}]:[]),{type:'separator'},{label:'Check backend sandbox',click:()=>void startBackend('doctor')},{label:'Stop backend…',click:()=>void confirmedStop()},{label:'Remove Haskap…',enabled:!busy,click:()=>void beginRemoval('app')},...(backend==='native'||localApi?[]:[{label:'Rebuild backend…',click:()=>void confirmedRebuild()}])]};
  const macApp={label:'Haskap OSS',submenu:[{role:'about'},{type:'separator'},settings(),{type:'separator'},{role:'services'},{type:'separator'},{role:'hide'},{role:'hideOthers'},{role:'unhide'},{type:'separator'},{role:'quit'}]};
  const view={label:'View',submenu:[{role:'resetZoom'},{role:'zoomIn'},{role:'zoomOut'},{type:'separator'},{role:'togglefullscreen'}]};
  const account={label:'Account',submenu:[{id:'claude-signin-terminal',label:'Sign in to Claude in Terminal…',click:()=>void claudeSignInInTerminal()}]};
  Menu.setApplicationMenu(Menu.buildFromTemplate([...(process.platform==='darwin'?[macApp]:[]),file,{role:'editMenu'},view,...(signin.available(process.platform,backend)?[account]:[]),backendMenu,{role:'windowMenu'}]));
}
function createStartup(){if(startup&&!startup.isDestroyed()){startup.show();return;}startup=new BrowserWindow({title:'Haskap OSS',width:980,height:760,minWidth:620,minHeight:520,backgroundColor:'#f3f4f3',icon:path.join(__dirname,'build','icon.png'),webPreferences:{...policy.WORKSPACE_PREFERENCES,spellcheck:false,preload:path.join(__dirname,'startup','preload.cjs')}});guardWindow(startup,startup.webContents.session);startup.webContents.on('did-finish-load',()=>startup.webContents.send('haskap:status',payload(logTail)));void startup.loadURL(policy.STARTUP);
  // While a size installs, closing the window hides it: installing carries on.
  startup.on('close',event=>{if(installSize&&busy&&!quitting){event.preventDefault();hideWhileInstalling();}});
  startup.on('closed',()=>{startup=null;more=false;updateApplicationMenu();});}
// Install more…: the startup window's sizes again, to add a larger one (nothing is removed).
function openInstallMore(){if(busy||backend!=='native'||!setupState||setupState.mode!=='installed')return;more=true;const open=Boolean(startup&&!startup.isDestroyed());createStartup();if(open){startup.focus();status(currentStatus);}}
function createWorkspace(url){const parsed=policy.backendURL(url);if(!parsed)throw Error('The managed backend returned an invalid workspace address.');allowedOrigin=parsed.origin;updateApplicationMenu();
  if(workspace&&!workspace.isDestroyed()){void workspace.loadURL(url);workspace.show();return;}
  workspace=new BrowserWindow({title:'Haskap OSS',width:1320,height:900,minWidth:720,minHeight:540,show:false,backgroundColor:'#f3f4f3',icon:path.join(__dirname,'build','icon.png'),webPreferences:{...policy.WORKSPACE_PREFERENCES,partition:'persist:haskap-workspace'}});
  // Kept in the tray when the person chose it: closing hides the window to its tray icon (Open, Quit) instead of quitting.
  workspace.on('close',event=>{if(keepInTray&&!quitting&&Tray){event.preventDefault();ensureTray();workspace.hide();}});workspace.on('focus',()=>{if(workspace&&!workspace.isDestroyed())workspace.flashFrame(false);});
  guardWindow(workspace,workspace.webContents.session,allowedOrigin);workspace.once('ready-to-show',()=>{workspace.show();if(startup&&!startup.isDestroyed())startup.close();});workspace.on('closed',()=>{workspace=null;updateApplicationMenu();});workspace.webContents.on('did-finish-load',updateApplicationMenu);workspace.webContents.on('did-fail-load',(_event,code,_description,_url,isMainFrame)=>{if(isMainFrame&&code!==-3){createStartup();status('Haskap OSS stopped responding. Use Start Haskap to reconnect; your saved data is preserved.');}});void workspace.loadURL(url);
}
async function startBackend(action='run',{size=null}={}){
  if(busy)return;
  // The Linux desktop's first start: nothing runs before a size is chosen in the startup
  // window; a chosen size that did not finish installs again; later starts keep the size.
  if(action==='run'&&!size&&backend==='native'&&setupState){if(setupState.mode==='first'){createStartup();return;}if(setupState.mode==='resume')return startInstall(setupState.size);if(setupState.installed)size=setupState.installed;}
  const installing=Boolean(size&&installSize===size);
  busy=true;updateApplicationMenu();createStartup();status(localApi?'Starting the local API. No VM is used.':installing?'Installing Haskap. You can close this window; installing carries on.':'Starting Haskap’s isolated backend. First setup can take several minutes.');
  let resultMessage='Backend action completed.',resultLog='';
  try{nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});const output=await runtime.launch(nativeRoot,action,{backend,dataHome,...(size?{size}:{}),onOutput:text=>{if(installing){refreshProgress();watchProgress();}status(localApi?'Starting the local API…':installing?'Installing Haskap…':'Starting Haskap’s isolated backend…',{log:text});}});if(action==='run'||action==='link'||action==='recover-owner'){const url=policy.bootLink(output);if(!url)throw Error('Haskap OSS started but gave no address to open. See Startup details.');backendStarted=true;
      const unseen=installing&&!(startup&&!startup.isDestroyed()&&startup.isVisible()&&startup.isFocused()),hadWorkspace=Boolean(workspace&&!workspace.isDestroyed());
      if(installing)finishInstall(size);
      createWorkspace(url);resultMessage='Haskap’s workspace is ready.';
      if(installing){if(unseen)notifyInstalled();if(hadWorkspace&&startup&&!startup.isDestroyed())startup.close();}}else{if(action==='stop')backendStarted=false;}}
  catch(error){if(installing){installFailed=true;refreshProgress();if(startup&&!startup.isDestroyed()&&!startup.isVisible())startup.show();}resultMessage=action==='run'||action==='link'||action==='recover-owner'?(installing?'Installing could not finish. It picks up where it left off when you try again; see Startup details.':'Haskap could not start. Check prerequisites and the startup log.'):'The backend action could not complete. Check the startup log; your saved data is preserved.';resultLog='\n'+String(error.message||error)+'\n';}
  finally{busy=false;updateApplicationMenu();status(resultMessage,{log:resultLog,isBusy:false});}
}
// A size finished installing: recorded (the largest finished size is kept), the watch on the
// progress ends and a tray icon shown only for the hidden window goes.
function finishInstall(size){const userData=app.getPath('userData');const before=setupState&&setupState.installed;
  setupFlow.writeChoice(userData,{size,state:'installed',installed:before?setupFlow.larger(size,before):size});setupState=setupFlow.mode(userData,dataHome);
  installSize=null;installFailed=false;lastProgress=null;stopWatching();if(installTray&&!keepInTray&&tray){tray.destroy();tray=null;}installTray=false;}
async function confirmedStop(){if(busy)return;const result=await dialog.showMessageBox(workspace||startup,{type:'warning',message:'Stop Haskap’s backend?',detail:'Finish active agent work first. This stops Haskap; its data is preserved. The Mac local runtime stops only the process this app started; retained VMs are untouched. On Windows a shared Docker/WSL VM belongs to Docker and may remain running.',buttons:['Cancel','Stop backend'],defaultId:0,cancelId:0});if(result.response===1)await startBackend('stop');}
async function confirmedRebuild(){
  if(busy||backend==='native'||localApi)return;
  const result=await dialog.showMessageBox(workspace||startup,{type:'warning',message:'Rebuild this app’s bundled backend?',detail:'Finish active runs first. Haskap will stop its existing backend, rebuild the image from this application’s source and restart it. The data volume is preserved. Nothing is stopped until you confirm.',buttons:['Cancel','Stop and rebuild'],defaultId:0,cancelId:0});
  if(result.response!==1)return;busy=true;createStartup();
  try{nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});for(const action of ['stop','build'])await runtime.launch(nativeRoot,action,{backend,dataHome,onOutput:text=>status('Rebuilding the bundled backend…',{log:text})});backendStarted=false;}
  catch(error){status('Rebuild stopped. Data is preserved; check the startup log.',{log:String(error.message||error),isBusy:false});busy=false;return;}
  busy=false;await startBackend();
}
if(!app.requestSingleInstanceLock())app.quit();else{
  app.on('second-instance',()=>{const window=workspace||startup;if(window){window.show();window.focus();}});
  app.whenReady().then(()=>{
    protocol.handle('haskap',request=>{const type=policy.startupContentType(request.url);if(!type)return new Response('Not found',{status:404});const filename=new URL(request.url).pathname.slice(1);const body=fs.readFileSync(path.join(__dirname,'startup',filename));return new Response(body,{headers:{'Content-Type':type}});});
    ipcMain.handle('haskap:start',event=>{verifySender(event);return startBackend();});
    // The first start's steps (native Linux only): the computer check with the sizes on offer,
    // installing one size (one of three fixed words), and hiding the window while it installs.
    ipcMain.handle('haskap:check',async event=>{verifySender(event);if(backend!=='native')throw Error('The computer check is part of the Linux app’s first start.');if(busy)throw Error('Haskap is busy.');
      nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});offerCache=null;const sizes=offer();
      const output=await runtime.launch(nativeRoot,'check',{backend,dataHome});return{check:setupFlow.parseCheck(output),sizes,installed:setupState?setupState.installed:null,more};});
    ipcMain.handle('haskap:install',(event,raw)=>{verifySender(event);const size=setupFlow.size(raw);if(!size)throw Error('Unknown install size.');if(backend!=='native')throw Error('Install sizes are part of the Linux app’s first start.');if(busy)throw Error('Haskap is busy.');return startInstall(size);});
    ipcMain.handle('haskap:close-window',event=>{verifySender(event);if(installSize&&busy)hideWhileInstalling();else if(startup&&!startup.isDestroyed())startup.close();});
    ipcMain.handle('haskap:documentation',(event,name)=>{verifySender(event);if(!Object.hasOwn(docs,name))throw Error('Unknown documentation link.');return openExternal(docs[name]);});
  ipcMain.handle('haskap:remove',(event,mode,phrase)=>{verifySender(event);if(event.senderFrame.url!==policy.REMOVE)throw Error('Removal requires the confirmation page.');if(mode!=='app'&&mode!=='all')throw Error('Unknown removal mode.');if(mode==='all'&&phrase!==removal.CONFIRM_ALL)throw Error('Type REMOVE HASKAP DATA to confirm.');return performRemoval(mode);});
   ipcMain.handle('haskap:remove-cancel',event=>{verifySender(event);if(busy)throw Error('Removal is already in progress.');void startup.loadURL(policy.STARTUP);});
    if(backend==='native')setupState=setupFlow.mode(app.getPath('userData'),dataHome);
    updateApplicationMenu();createStartup();
    // A size chosen before that did not finish (the app was closed or restarted) carries on.
    if(setupState&&setupState.mode==='resume')void startInstall(setupState.size);
    if(process.env.HASKAP_SKIP_LEGACY_CHECK!=='1')void legacy.offerRemoval({dialog,shell,owner:startup,profile:app.getPath('userData'),packaged:app.isPackaged}).catch(()=>{});
  });let localQuitPending=false;app.on('before-quit',()=>{quitting=true;});app.on('before-quit',event=>{if(localApi&&!localQuitPending){event.preventDefault();localQuitPending=true;runtime.stopLocal().finally(()=>app.quit());}});
// A signal quits the normal way; if the app is still alive a few seconds later (a quit that waits on something that never answers, as when the screen is locked), the backend is stopped, bounded, and the app exits.
  let signalTimer=null;const onSignal=()=>{app.quit();armQuitWatchdog();};
  // Any quit (a signal through Node, or Chromium's own SIGTERM shutdown, which reaches only before-quit) arms the same bounded fallback.
  app.on('before-quit',()=>{if(localApi)armQuitWatchdog();});
  function armQuitWatchdog(){if(signalTimer)return;const force=()=>app.exit(0);signalTimer=setTimeout(()=>{if(!localApi){force();return;}let stop;try{stop=Promise.race([Promise.resolve(runtime.stopLocal()),new Promise(resolve=>setTimeout(resolve,3000))]);}catch{force();return;}stop.then(force,force);},Number(process.env.HASKAP_QUIT_GRACE_MS)||5000);if(typeof signalTimer.unref==='function')signalTimer.unref();}
  if(typeof process.on==='function')for(const sig of ['SIGTERM','SIGINT','SIGHUP'])process.on(sig,onSignal);
  app.on('activate',()=>{if(!workspace&&!startup)createStartup();else(workspace||startup).show();});app.on('window-all-closed',()=>{if(process.platform!=='darwin')app.quit();});
}
