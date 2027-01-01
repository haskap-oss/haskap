'use strict';
const {app,BrowserWindow,Menu,dialog,ipcMain,protocol,shell,clipboard,Notification,Tray,net}=require('electron');
const path=require('node:path'),fs=require('node:fs');
// Keep existing profiles, sessions and backend data when the OS display name changes.
const profile=app.getPath('userData');
if(path.basename(profile)==='Haskap OSS')app.setPath('userData',path.join(path.dirname(profile),'Haskap'));
const policy=require('./policy.cjs'),runtime=require('./runtime.cjs'),signin=require('./signin.cjs'),removal=require('./removal.cjs'),legacy=require('./legacy.cjs'),setupFlow=require('./setup_flow.cjs'),updater=require('./updater.cjs'),loginStart=require('./login_start.cjs');
// The app's own words in the person's language (words.cjs): the one Haskap's server last named, remembered in the profile;
// before it ever answered, the system's preferred language. t(English, values) is the text shown.
// (Whether this start wrote the backend's language: the person may change it again before Start.)
let languageWritten=false;
const wordsModule=require('./words.cjs'),words=wordsModule.create({profile:app.getPath('userData'),system:()=>typeof app.getPreferredSystemLanguages==='function'?app.getPreferredSystemLanguages():[]});
const t=(key,values)=>words.t(key,values);
// An error's message in the person's language when it is one of the app's known texts (else as it is), redacted.
const said=error=>policy.redact(t(String(error&&error.message||error)));
protocol.registerSchemesAsPrivileged([{scheme:'haskap',privileges:{standard:true,secure:true,supportFetchAPI:true}}]);
// The startup window's status: currentStatus is its English (the startup page reads it), statusKey and statusValues
// what it is made of, so it is shown in the language in force (payload's said) and again when that changes.
let startup=null,workspace=null,busy=false,allowedOrigin=null,logTail='',currentStatus='Ready to start Haskap.',statusKey=currentStatus,statusValues=null;
// Notifications (haskap://app/notify and /tray, policy.appAction): the tray choice the page last gave (Settings > Notifications, off by default),
// the tray icon while the window is hidden to it, whether the app is quitting, and the notifications still shown.
let keepInTray=false,tray=null,quitting=false;const shownNotes=new Set();
// Start Haskap when I log in (login_start.cjs): login is what the system has of it; quietStart is true while a start
// at login has opened no window. The person opening Haskap meanwhile ends it: the start goes on in its window.
const login=loginStart.create({app,userData:app.getPath('userData'),platform:process.platform,env:process.env,execPath:process.execPath});let quietStart=false,quietSince=0;
const docs={support:'https://github.com/haskap-oss/Haskap'};
const source=app.isPackaged?path.join(process.resourcesPath,'Haskap'):path.join(__dirname,'staged','Haskap');
let nativeRoot=null,backendStarted=false;
const backend=runtime.backendFor(process.platform,process.env.HASKAP_DESKTOP_BACKEND||'');
// Mac and Windows (native-windows, its default) run one managed local API process (no VM).
const localApi=['native-macos','native-windows'].includes(backend);
const dataHome=path.join(app.getPath('userData'),'backend-data');
const requirements={
  darwin:{platform:'macOS',items:[['Operating system','macOS 13 or later.'],['Runtime','Python 3.12 is bundled. No separate Python, Homebrew or virtual machine is required.'],['Agent isolation','Agent commands require all native isolation checks to pass at startup. If a check fails, agent commands are disabled; chat remains available.']]},
  // Windows: the native backend (agents in Windows' AppContainer sandbox, on the installer's own
  // Python), or Docker's Linux engine when HASKAP_DESKTOP_BACKEND=docker asked for it.
  win32:{platform:'Windows',items:backend==='docker'?[['Architecture','x86-64 or ARM64. Install the matching Haskap package.'],['Python','Included with Haskap. Nothing to install.'],['Container engine','Docker Desktop for Windows (docs.docker.com/desktop/setup/install/windows-install), using Linux containers. If it is installed but not running, Start Haskap starts it for you.'],['Agent isolation','The engine must support Landlock ABI 6 or later, seccomp user notification and bubblewrap. Kernel capabilities are checked at startup; WSL alone does not establish compatibility.'],['Resource limits','CPU and memory limits are configured in Docker or WSL settings. Haskap does not change them.']]:[['Operating system','Windows 10 (version 1809) or later, or Windows 11. No administrator rights are needed.'],['Architecture','x86-64, or ARM64 with Windows 11. Install the matching Haskap package.'],['Python','Included with Haskap. Nothing to install.'],['Git','A recent Git for Windows when this PC has one; otherwise Haskap downloads its own Git at its first start. Every run works in a git copy of your project.'],['Agent isolation','Agents run in Windows’ own sandbox (an AppContainer in a job object), with no Docker, WSL or virtual machine. The sandbox is checked at every start; if a check fails, agent commands are disabled and chat remains available.']]},
  linux:{platform:'Linux',items:[['Architecture','x86-64 or ARM64. Install the matching Haskap package; architecture emulation is not supported.'],['Agent isolation','Landlock ABI 6 or later, seccomp user notification and bubblewrap.'],['System packages','Required system packages must be installed before startup. The desktop app cannot request sudo authorization.']]}
}[process.platform];
// The Linux desktop's first start (setup_flow.cjs): setupState is where this computer is
// ({mode: first | resume | installed, size, installed}; null on other backends), installSize
// the size installing now (or whose install stopped), installFailed whether it stopped,
// lastProgress the rows the startup window shows, more whether Install more… asked for the sizes.
let setupState=null,installSize=null,installFailed=false,lastProgress=null,progressWatch=null,progressPending=false,installTray=false,more=false,offerCache=null;
function setupInfo(){if(backend!=='native'||!setupState)return{mode:'plain'};return{mode:more?'more':setupState.mode,size:installSize||setupState.size,installed:setupState.installed,installing:Boolean(installSize),failed:installFailed};}
// The requirements in the language in force (the platform's name stays: the startup page reads it).
function requirementsView(){return requirements&&{platform:requirements.platform,items:requirements.items.map(([label,text])=>[t(label),t(text)])};}
function payload(log){return{message:currentStatus,said:policy.redact(t(statusKey,statusValues)),busy,log,requirements:requirementsView(),setup:setupInfo(),progress:installSize?lastProgress:null};}
// Shows message (English, with {placeholders} from values) as the startup window's status, adding log to its log.
const logPiece=policy.redactor(shown=>addLog(shown,busy));
function addLog(shown,isBusy){logTail=(logTail+shown).slice(-100000);if(startup&&!startup.isDestroyed())startup.webContents.send('haskap:status',{...payload(shown),busy:isBusy});}
function status(message,{log='',isBusy=busy,values=null}={}){statusKey=message;statusValues=values;currentStatus=policy.redact(wordsModule.fill(message,values));addLog((log?logPiece(log):'')+(isBusy?'':logPiece.end()),isBusy);}
function offer(){if(!offerCache)offerCache=setupFlow.readSizes(nativeRoot||source);return offerCache;}
// Reads the progress setup last wrote (never a timer of its own: setup's output and the state
// folder's changes are what make it read again).
function refreshProgress(){if(!installSize)return;try{lastProgress=setupFlow.progressView(offer(),installSize,setupFlow.readProgress(dataHome));}catch(_){lastProgress=null;}}
function watchProgress(){if(progressWatch||!installSize)return;const folder=path.dirname(setupFlow.progressFile(dataHome));if(!fs.existsSync(folder))return;
  try{progressWatch=fs.watch(folder,()=>{if(progressPending)return;progressPending=true;setTimeout(()=>{progressPending=false;refreshProgress();status(statusKey,{values:statusValues});},250);});}catch(_){progressWatch=null;}}
function stopWatching(){if(progressWatch){try{progressWatch.close();}catch(_){}progressWatch=null;}}
function showMain(){quietStart=false;if(workspace&&!workspace.isDestroyed())return showWorkspace();if(startup&&!startup.isDestroyed()){startup.show();startup.focus();}else createStartup();}
// "Close the window" while installing: the window hides and installing carries on (a tray icon
// brings it back where the desktop has one; opening Haskap again does everywhere).
function hideWhileInstalling(){if(!startup||startup.isDestroyed())return;startup.hide();if(Tray&&!tray){ensureTray();installTray=true;}}
// The system notification when installing finishes while the startup window is hidden or not
// focused. Returns whether it was shown.
function notifyInstalled(){if(!Notification||typeof Notification.isSupported!=='function'||!Notification.isSupported())return false;
  const note=new Notification({title:t('Haskap is installed'),body:t('Haskap is ready to start.'),icon:path.join(__dirname,'build','icon.png')});shownNotes.add(note);
  note.on('click',()=>{shownNotes.delete(note);showMain();});note.on('close',()=>shownNotes.delete(note));note.show();return true;}
// Installs ``size`` (the first start's choice, a resumed one, or Install more…): recorded first,
// so a closed or restarted app resumes it; it only adds to what is installed.
async function startInstall(size,experiments=false){
  if(busy||backend!=='native')return;const userData=app.getPath('userData');
  setupFlow.writeChoice(userData,{size,state:'installing',installed:setupState&&setupState.installed,experiments});setupState=setupFlow.mode(userData,dataHome);
  try{nativeRoot=runtime.prepareRoot(source,userData,{backend});}catch(_){/* startBackend reports it */}
  more=false;installSize=size;installFailed=false;refreshProgress();return startBackend('run',{size,experiments});
}
function verifySender(event){if(!startup||event.sender!==startup.webContents||!event.senderFrame||event.senderFrame!==startup.webContents.mainFrame||!(event.senderFrame.url===policy.STARTUP||event.senderFrame.url===policy.REMOVE))throw Error('This action is available only from the bundled startup views.');}
async function openExternal(raw){const url=policy.externalURL(raw);if(!url)return;const owner=workspace&&!workspace.isDestroyed()?workspace:startup;const choice=await dialog.showMessageBox(owner,{type:'question',buttons:[t('Cancel'),t('Open link')],defaultId:0,cancelId:0,message:t('Open this external link?'),detail:url.href});if(choice.response===1)await shell.openExternal(url.href);}
function guardWindow(window,session,origin=null){
  const allowed=raw=>origin?policy.backendNavigation(raw,origin):policy.startupURL(raw);
  window.webContents.on('will-navigate',(event,url)=>{if(!allowed(event.url||url)){event.preventDefault();void openExternal(event.url||url);}});
  window.webContents.on('will-frame-navigate',(event,details)=>{const url=typeof details==='string'?details:(details?.url||event.url);const main=details&&typeof details==='object'&&'isMainFrame' in details?details.isMainFrame:event.isMainFrame;if(!allowed(url)&&!(main===false&&policy.sitePage(url,origin)))event.preventDefault();});
  window.webContents.on('will-redirect',(event,url)=>{if(!allowed(event.url||url))event.preventDefault();});
  window.webContents.setWindowOpenHandler(details=>{const {url}=details;const action=policy.appAction(url);if(action){void runAppAction(action,{window,referrer:details.referrer&&details.referrer.url});return{action:'deny'};}if(origin&&policy.backendNavigation(url,origin)){void window.loadURL(url);}else if(policy.sitePage(url,origin))void shell.openExternal(url);else void openExternal(url);return{action:'deny'};});
  window.webContents.on('will-attach-webview',event=>event.preventDefault());
  session.setPermissionRequestHandler((contents,permission,callback,details)=>callback(policy.workspacePermission(permission,(details&&details.requestingUrl)||contents.getURL(),origin,details&&details.mediaTypes)));
  session.setPermissionCheckHandler((contents,permission,requestingOrigin,details)=>policy.workspacePermission(permission,requestingOrigin+'/',origin,details&&details.mediaType));
  session.webRequest.onBeforeRequest((details,callback)=>{const permitted=origin?policy.backendResource(details.url,origin)||policy.sitePage(details.url,origin):policy.startupURL(details.url);callback({cancel:!permitted});});
  // The app's own words and the spellchecker follow Haskap's language in force (Settings, System, Language), which each JSON
  // answer of the backend names (X-Haskap-Language-In-Force). On macOS the system's spellchecker picks the language itself.
  if(origin)session.webRequest.onHeadersReceived((details,callback)=>{
    try{if(policy.backendResource(details.url,origin)){const h=details.responseHeaders||{};const k=Object.keys(h).find(x=>x.toLowerCase()==='x-haskap-language-in-force');const code=k?String([].concat(h[k])[0]||''):'';
      if(code&&code!==session._haskapLanguage){session._haskapLanguage=code;if(words.use(code))languageChanged();
        if(process.platform!=='darwin'){const langs=policy.spellLanguages(code,session.availableSpellCheckerLanguages);if(langs.length)session.setSpellCheckerLanguages(langs);}}}}catch(e){/* the words and the spellchecker stay as they were */}
    callback({});});
  if(session._haskapDownloadHandler)session.removeListener('will-download',session._haskapDownloadHandler);
  session._haskapDownloadHandler=(event,item)=>{if(!origin||!policy.backendResource(item.getURL(),origin)){event.preventDefault();return;}item.setSaveDialogOptions({title:t('Save Haskap download'),defaultPath:path.basename(item.getFilename())});};session.on('will-download',session._haskapDownloadHandler);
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
// Turns the start at login on or off (null: neither) and says on the page what the system has now.
function setLogin(on){let failed=null;if(on!==null){try{login.set(on);}catch(error){failed=error;}}pushLoginState();if(failed)throw failed;return login.state().on;}
function pushLoginState(){if(login.state().can&&workspace&&!workspace.isDestroyed()&&allowedOrigin&&policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin))workspace.webContents.executeJavaScript(loginStart.pageScript(login.state()),false).catch(()=>{});}
// Says on the page whether a screen reader is in use (policy.readerScript).
function pushReader(){if(!workspace||workspace.isDestroyed()||!allowedOrigin||!policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin))return;let features=null;try{features=app.getAccessibilitySupportFeatures();}catch(_){/* as if one were in use */}workspace.webContents.executeJavaScript(policy.readerScript(app.accessibilitySupportEnabled,features),false).catch(()=>{});}
// A start at login: the backend starts and no window opens. With the tray on, Haskap waits in it, its page
// loaded so that notifications come. Without: on Linux the backend goes on by itself, so the app ends here;
// on a Mac and Windows the backend ends with the app, so its window waits minimised. What goes wrong is
// said in the startup window, as at any start.
async function startAtLogin(){
  quietStart=true;quietSince=Date.now();if(loginStart.trayKept(dataHome)){keepInTray=true;ensureTray();}
  await startBackend();
  if(!quietStart||backendStarted)return;
  quietStart=false;createStartup();
}
// The tray icon's menu (Open, Quit) in the language in force.
function trayMenu(){return Menu.buildFromTemplate([{label:t('Open Haskap'),click:()=>showMain()},{type:'separator'},{label:t('Quit Haskap'),click:()=>{quitting=true;app.quit();}}]);}
function ensureTray(){if(tray||!Tray)return;tray=new Tray(path.join(__dirname,'build','icon.png'));tray.setToolTip('Haskap OSS');tray.setContextMenu(trayMenu());tray.on('click',()=>showMain());}
function workspaceAvailable(){return Boolean(workspace&&!workspace.isDestroyed()&&!busy&&policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin));}
async function runWorkspaceCommand(command){
  const script=policy.workspaceCommandScript(command);if(!script||!workspaceAvailable())return false;
  try{const changed=await workspace.webContents.executeJavaScript(script,false);if(changed===true){workspace.show();workspace.focus();return true;}}catch(_){}
  return false;
}
// Opens the person's own terminal on Claude Code's sign-in (signin.cjs: fixed command, verified binary; nothing from a page).
// The native local API runs from the packaged source itself, so its sign-in needs no started backend.
// The menu action returns once the terminal is open; a sign-in that ends without success is reported afterwards, separately.
async function claudeSignInInTerminal(){try{const opened=await signin.openTerminal({backend,dataHome,root:nativeRoot||(localApi?source:null)});void opened.exited.then(({code})=>{if(code)void dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'warning',message:t('Claude sign-in did not complete'),detail:t('The sign-in terminal closed with exit code {code}. Choose {command} again to retry.',{code,command:t('Sign in to Claude in Terminal…').replace(/…$/,'')}),buttons:[t('OK')]}).catch(()=>{});});}catch(error){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'error',message:t('Could not open the Claude sign-in terminal'),detail:said(error),buttons:[t('OK')]});}}
// The workspace's own loopback origin is trusted (policy.backendURL already refuses
// anything but 127.0.0.1), so it opens in the system browser without the external-link
// confirmation. The browser keeps its own session and signs in as the owner.
async function openWorkspaceInBrowser(){
  if(!allowedOrigin){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:t('Start Haskap first'),detail:t('The workspace address exists once the backend has started.'),buttons:[t('OK')]});return;}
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
    if(action.name==='login')return setLogin(action.on);
    if(action.name==='update')return await installUpdate();
    if(action.name==='update-check')return await checkForUpdates({manual:true});
    if(action.name==='remove')return void await beginRemoval(action.mode);
    if(action.name==='claude-signin')return signin.available(process.platform,backend)?void await claudeSignInInTerminal():false;
  }catch(error){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'error',message:t('Haskap could not perform this action'),detail:said(error),buttons:[t('OK')]});}
}
// The app's updates (updater.cjs): looked for a little after start and every 6 hours while the app
// runs (one request to GitHub; nothing is downloaded until the person chooses Update), shown on
// the workspace page (window.HaskapUpdates.set, a fixed script with a JSON literal) and installed
// only after its signature, checksum and size hold. updateState is what the page shows; updateOffer
// the verified offer Update installs; nothing the page sends chooses what is installed.
// The page reads 'none' as "up to date". Until a check succeeds there is no answer to replay.
let updateState={},updateOffer=null,updateTimer=null,updateChecking=false,updateInstalling=false,lastManualCheck=0;
const updateKind=updater.installKind({isPackaged:app.isPackaged});
function updatesOn(){return updater.enabled({isPackaged:app.isPackaged});}
function setUpdateState(next){updateState=next;pushUpdateState();updateApplicationMenu();}
function pushUpdateState(){if(updateState.state&&workspace&&!workspace.isDestroyed()&&allowedOrigin&&policy.backendNavigation(workspace.webContents.getURL(),allowedOrigin))workspace.webContents.executeJavaScript(updater.pageScript(updateState),false).catch(()=>{});}
function scheduleUpdateCheck(delay){if(!updatesOn())return;if(updateTimer)clearTimeout(updateTimer);updateTimer=setTimeout(()=>{updateTimer=null;void checkForUpdates().finally(()=>scheduleUpdateCheck(updater.CHECK_EVERY_MS));},delay);if(typeof updateTimer.unref==='function')updateTimer.unref();}
// Looks for an update. manual: the person asked (the page's Check for updates, the menu), so the
// answer is said even when there is none, at most one look every 30 seconds.
async function checkForUpdates({manual=false}={}){
  if(updateChecking||updateInstalling)return false;
  // A check the person (or the page) asks for: at most one every 30 seconds, dialogs included.
  if(manual&&Date.now()-lastManualCheck<updater.MANUAL_GAP_MS){pushUpdateState();return false;}if(manual)lastManualCheck=Date.now();
  if(!updatesOn()){if(manual)await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:t('Updates are not checked in this copy of Haskap'),detail:t('This copy runs from source or has update checks turned off (HASKAP_UPDATE_CHECK=0). Run git pull and ./setup.sh to update a checkout.'),buttons:[t('OK')]});return false;}
  updateChecking=true;
  try{const found=await updater.check({fetch:(url,options)=>net.fetch(url,options),current:app.getVersion(),kind:updateKind});
    updateOffer=found.state==='available'?found.offer:null;
    setUpdateState(found.state==='available'?{state:'available',version:found.version,current:found.current,notes:found.notes}:found.state==='manual'?{state:'manual',version:found.version,current:found.current,notes:found.notes,message:t(found.message)}:{state:'none',current:found.current});
    if(manual&&found.state==='none')await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:t('Haskap is up to date'),detail:t('You have version {version}, the newest release.',{version:app.getVersion()}),buttons:[t('OK')]});
    return true;}
  catch(error){
    // A retry or reload can still show a verified offer, but cannot repeat an earlier "up to date".
    if(updateState.state==='none')updateState={};
    if(manual)await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'warning',message:t('Could not check for updates'),detail:said(error),buttons:[t('OK')]});
    return false;}
  finally{updateChecking=false;}
}
// Update: asks once, downloads and verifies the offer, stops the backend, puts the new version in
// place and starts it. A .deb is handed to the system's installer (installing it needs root).
async function installUpdate(){
  if(updateInstalling)return;
  if(!updateOffer){if(updateState.state==='manual'&&updateState.notes)return void openExternal(updateState.notes);return void checkForUpdates({manual:true});}
  if(busy){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:t('Haskap is busy'),detail:t('Finish the current backend action, then choose Update again.'),buttons:[t('OK')]});return;}
  const offer=updateOffer,version=offer.manifest.version,owner=workspace&&!workspace.isDestroyed()?workspace:startup;
  // One question at a time: a page asking again while it is open is ignored.
  updateInstalling=true;let answer;
  try{answer=await dialog.showMessageBox(owner,{type:'question',message:t('Update Haskap to {version}?',{version}),detail:offer.kind==='deb'?t('Haskap downloads the update and checks its signature, then opens it in your software installer, which asks for your password.'):t('Haskap downloads the update, checks its signature, then restarts. Running agents stop; your data is kept.'),buttons:[t('Cancel'),t('Update')],defaultId:0,cancelId:0});}catch(error){updateInstalling=false;throw error;}
  if(answer.response!==1){updateInstalling=false;return;}
  const base={version,current:app.getVersion(),notes:updateState.notes};
  try{
    setUpdateState({...base,state:'downloading',progress:0});
    let lastSent=-1;const file=await updater.download(offer,{fetch:(url,options)=>net.fetch(url,options),userData:app.getPath('userData'),onProgress:p=>{const step=Math.floor(p*100);if(step!==lastSent){lastSent=step;updateState={...base,state:'downloading',progress:p};pushUpdateState();}}});
    setUpdateState({...base,state:'verifying'});
    await updater.confirmFile(file,offer.asset);
    if(offer.kind==='deb'){const result=await updater.apply(offer,file);setUpdateState({...base,state:'manual',message:t('The update is downloaded and verified. Install it in your software installer, or run the command below.'),command:result.manual.command});const opened=await shell.openPath(result.manual.file);if(opened)shell.showItemInFolder(result.manual.file);return;}
    setUpdateState({...base,state:'installing'});
    // The backend stops first, as removal does: the new version starts its own.
    busy=true;updateApplicationMenu();
    try{if(localApi)await runtime.stopLocal();else if(backendStarted&&nativeRoot&&(backend!=='native'||fs.existsSync(path.join(nativeRoot,'.venv','bin','python'))))await runtime.launch(nativeRoot,'stop',{backend,dataHome});}catch(_){/* the new version stops or reuses it */}
    let result;try{result=await updater.apply(offer,file);}catch(error){busy=false;updateApplicationMenu();if(backendStarted||localApi)void startBackend();throw error;}
    quitting=true;
    if(result.relaunch){app.relaunch(result.relaunch.execPath?{execPath:result.relaunch.execPath,args:process.argv.slice(1).filter(a=>a!==loginStart.FLAG)}:{args:process.argv.slice(1).filter(a=>a!==loginStart.FLAG)});app.exit(0);return;}
    app.quit();
  }catch(error){setUpdateState({...base,state:'failed',message:said(error)});}
  finally{updateInstalling=false;}
}
function copyWorkspaceAddress(){if(allowedOrigin&&clipboard)clipboard.writeText(allowedOrigin);}
// Removal, fully inside the app (macOS and Linux packages): the bundled helper runs
// detached after this app's own typed confirmation; no download, no terminal.
async function beginRemoval(mode){
  if(busy){await dialog.showMessageBox(workspace&&!workspace.isDestroyed()?workspace:startup,{type:'info',message:t('Haskap is busy'),detail:t('Finish the current backend action before removing Haskap.'),buttons:[t('OK')]});return;}
  if(!startup||startup.isDestroyed())createStartup();
  await startup.loadURL(policy.REMOVE);
  startup.webContents.send('haskap:remove-request',{mode});
}
async function performRemoval(mode){
  if(busy)throw Error(t('Finish the current Haskap action before removing the app.'));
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
    try{login.remove();}catch(_){/* the desktop passes over an entry whose app is gone */}
    status('Removing Haskap. This window closes now; the receipt appears in your home folder afterwards.');
    setTimeout(()=>app.quit(),1500);
  }catch(error){busy=false;updateApplicationMenu();status('Removal could not start: {error}',{values:{error:said(error)}});
    // The backend may already be stopped: bring it back as Start / reconnect does (it reports its own result).
    if(stopped)void startBackend();
    throw error;}
}
// The application menu in the language in force. Electron's own items (roles) keep Electron's English words in English;
// in another language each gets its label in it (the role keeps its accelerator and action).
function updateApplicationMenu(){
  const mac=process.platform==='darwin',translated=words.code()!=='en',appName='Haskap OSS',separator={type:'separator'};
  const role=(name,key,values)=>translated?{role:name,label:t(key,values)}:{role:name};
  const updateItem={id:'check-updates',label:t(updateOffer?'Update to {version}…':'Check for updates…',{version:updateState.version||''}),enabled:!updateInstalling,click:()=>void(updateOffer?installUpdate():checkForUpdates({manual:true}))};
  const quit=()=>role('quit',mac?'Quit {app}':process.platform==='win32'?'Exit':'Quit',{app:appName});
  const workspaceItem=(id,label,command,accelerator)=>({id,label:t(label),enabled:workspaceAvailable(),...(accelerator?{accelerator}:{}),click:()=>runWorkspaceCommand(command)});
  const settings=()=>workspaceItem('workspace-settings','Settings…','settings','CmdOrCtrl+,');
  const file={label:t('File'),submenu:[workspaceItem('workspace-new','New conversation','newConversation','CmdOrCtrl+N'),workspaceItem('workspace-home','Home','home'),...(mac?[]:[separator,settings()]),separator,role('close',mac?'Close Window':'Close'),...(mac?[]:[quit()])]};
  const backendMenu={label:t('Backend'),submenu:[...(mac?[]:[updateItem,separator]),{label:t('Start / reconnect'),click:()=>void startBackend()},{label:t('Open workspace in browser'),enabled:Boolean(allowedOrigin)&&!busy,click:()=>void openWorkspaceInBrowser().catch(()=>{})},{label:t('Copy workspace address'),enabled:Boolean(allowedOrigin),click:()=>copyWorkspaceAddress()},{label:t('Owner recovery'),click:()=>void startBackend('recover-owner')},{label:t('Startup and requirements'),click:()=>createStartup()},...(backend==='native'?[{id:'install-more',label:t('Install more…'),enabled:!busy&&Boolean(setupState&&setupState.mode==='installed'),click:()=>openInstallMore()}]:[]),separator,{label:t('Check backend sandbox'),click:()=>void startBackend('doctor')},{label:t('Stop backend…'),click:()=>void confirmedStop()},{label:t('Remove Haskap…'),enabled:!busy,click:()=>void beginRemoval('app')},...(backend==='native'||localApi?[]:[{label:t('Rebuild backend…'),click:()=>void confirmedRebuild()}])]};
    const macApp={label:appName,submenu:[role('about','About {app}',{app:appName}),updateItem,separator,settings(),separator,role('services','Services'),separator,role('hide','Hide {app}',{app:appName}),role('hideOthers','Hide Others'),role('unhide','Show All'),separator,quit()]};
  const edit=translated?{role:'editMenu',label:t('Edit'),submenu:[role('undo','Undo'),role('redo','Redo'),separator,role('cut','Cut'),role('copy','Copy'),role('paste','Paste'),...(mac?[role('pasteAndMatchStyle','Paste and Match Style'),role('delete','Delete'),role('selectAll','Select All'),separator,{label:t('Speech'),submenu:[role('startSpeaking','Start Speaking'),role('stopSpeaking','Stop Speaking')]}]:[role('delete','Delete'),separator,role('selectAll','Select All')])]}:{role:'editMenu'};
  const view={label:t('View'),submenu:[role('resetZoom','Actual Size'),role('zoomIn','Zoom In'),role('zoomOut','Zoom Out'),separator,role('togglefullscreen','Toggle Full Screen')]};
  const windowMenu=translated?{role:'windowMenu',label:t('Window'),submenu:[role('minimize','Minimize'),role('zoom','Zoom'),...(mac?[separator,role('front','Bring All to Front')]:[role('close','Close')])]}:{role:'windowMenu'};
  const account={label:t('Account'),submenu:[{id:'claude-signin-terminal',label:t('Sign in to Claude in Terminal…'),click:()=>void claudeSignInInTerminal()}]};
  Menu.setApplicationMenu(Menu.buildFromTemplate([...(mac?[macApp]:[]),file,edit,view,...(signin.available(process.platform,backend)?[account]:[]),backendMenu,windowMenu]));
}
// The language in force changed (words.use): the menus, the tray's menu and the startup window follow it.
function languageChanged(){
  updateApplicationMenu();if(tray)tray.setContextMenu(trayMenu());
  if(startup&&!startup.isDestroyed()){startup.webContents.send('haskap:words',words.bundle());status(statusKey,{values:statusValues});}
}
function createStartup(){if(startup&&!startup.isDestroyed()){startup.show();return;}startup=new BrowserWindow({title:'Haskap OSS',width:980,height:760,minWidth:620,minHeight:520,backgroundColor:'#f3f4f3',icon:path.join(__dirname,'build','icon.png'),webPreferences:{...policy.WORKSPACE_PREFERENCES,spellcheck:false,preload:path.join(__dirname,'startup','preload.cjs')}});guardWindow(startup,startup.webContents.session);startup.webContents.on('did-finish-load',()=>startup.webContents.send('haskap:status',payload(logTail)));void startup.loadURL(policy.STARTUP);
  // While a size installs, closing the window hides it: installing carries on.
  startup.on('close',event=>{if(installSize&&busy&&!quitting){event.preventDefault();hideWhileInstalling();}});
  startup.on('closed',()=>{startup=null;more=false;updateApplicationMenu();});}
// Install more…: the startup window's sizes again, to add a larger one (nothing is removed).
function openInstallMore(){if(busy||backend!=='native'||!setupState||setupState.mode!=='installed')return;more=true;const open=Boolean(startup&&!startup.isDestroyed());createStartup();if(open){startup.focus();status(statusKey,{values:statusValues});}}
function createWorkspace(url){const parsed=policy.backendURL(url);if(!parsed)throw Error('The managed backend returned an invalid workspace address.');allowedOrigin=parsed.origin;updateApplicationMenu();
  if(workspace&&!workspace.isDestroyed()){void workspace.loadURL(url);workspace.show();return;}
  workspace=new BrowserWindow({title:'Haskap OSS',width:1320,height:900,minWidth:720,minHeight:540,show:false,backgroundColor:'#f3f4f3',icon:path.join(__dirname,'build','icon.png'),webPreferences:{...policy.WORKSPACE_PREFERENCES,partition:'persist:haskap-workspace'}});
  // Kept in the tray when the person chose it: closing hides the window to its tray icon (Open, Quit) instead of quitting.
  // (A start at login shows none: ready, it waits in the tray, or minimised where there is no tray.)
  workspace.on('close',event=>{if(keepInTray&&!quitting&&Tray){event.preventDefault();ensureTray();workspace.hide();}});workspace.on('focus',()=>{if(workspace&&!workspace.isDestroyed())workspace.flashFrame(false);});
  guardWindow(workspace,workspace.webContents.session,allowedOrigin);workspace.once('ready-to-show',()=>{if(quietStart){quietStart=false;if(!keepInTray)workspace.minimize();return;}workspace.show();if(startup&&!startup.isDestroyed())startup.close();});workspace.on('closed',()=>{workspace=null;updateApplicationMenu();});workspace.webContents.on('did-finish-load',()=>{updateApplicationMenu();pushUpdateState();pushLoginState();pushReader();});workspace.on('focus',pushLoginState);workspace.on('focus',pushReader);workspace.webContents.on('did-fail-load',(_event,code,_description,_url,isMainFrame)=>{if(isMainFrame&&code!==-3){createStartup();status('Haskap OSS stopped responding. Use Start Haskap to reconnect; your saved data is preserved.');}});void workspace.loadURL(url);
}
async function startBackend(action='run',{size=null,experiments=false}={}){
  if(busy)return;
  // The Linux desktop's first start: nothing runs before a size is chosen in the startup
  // window; a chosen size that did not finish installs again; later starts keep the size.
  if(action==='run'&&!size&&backend==='native'&&setupState){if(setupState.mode==='first'){createStartup();return;}if(setupState.mode==='resume')return startInstall(setupState.size,setupState.experiments===true);if(setupState.installed)size=setupState.installed;}
  const installing=Boolean(size&&installSize===size);
  busy=true;updateApplicationMenu();if(!quietStart)createStartup();status(localApi?'Starting the local API. No VM is used.':installing?'Installing Haskap. You can close this window; installing carries on.':'Starting Haskap’s isolated backend. First setup can take several minutes.');
  let resultMessage='Backend action completed.',resultLog='';
  try{nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});const output=await runtime.launch(nativeRoot,action,{backend,dataHome,...(size?{size,experiments}:{}),onOutput:text=>{if(installing){refreshProgress();watchProgress();}status(localApi?'Starting the local API…':installing?'Installing Haskap…':'Starting Haskap’s isolated backend…',{log:text});}});if(action==='run'||action==='link'||action==='recover-owner'){const url=policy.bootLink(output);if(!url)throw Error(t('Haskap OSS started but gave no address to open. See Startup details.'));backendStarted=true;if(backend==='native')void runtime.removeOldCopies(app.getPath('userData'),nativeRoot);
      const unseen=installing&&!(startup&&!startup.isDestroyed()&&startup.isVisible()&&startup.isFocused()),hadWorkspace=Boolean(workspace&&!workspace.isDestroyed());
      if(installing)finishInstall(size);
      if(quietStart&&!localApi&&!keepInTray){quitting=true;app.quit();return;}
      createWorkspace(url);resultMessage='Haskap’s workspace is ready.';
      if(installing){if(unseen)notifyInstalled();if(hadWorkspace&&startup&&!startup.isDestroyed())startup.close();}}else{if(action==='stop')backendStarted=false;}}
  // The startup log says an error the app itself throws (local_backend.cjs windowsPythonFor's refusal) in the
  // language through its catalogue (t), as the dialogs do (said); any other text is logged as it is.
  catch(error){if(installing){installFailed=true;refreshProgress();if(startup&&!startup.isDestroyed()&&!startup.isVisible())startup.show();}resultMessage=action==='run'||action==='link'||action==='recover-owner'?(installing?'Installing could not finish. It picks up where it left off when you try again; see Startup details.':'Haskap could not start. Check prerequisites and the startup log.'):'The backend action could not complete. Check the startup log; your saved data is preserved.';resultLog='\n'+t(String(error.message||error))+'\n';}
  finally{busy=false;updateApplicationMenu();status(resultMessage,{log:resultLog,isBusy:false});}
}
// A size finished installing: recorded (the largest finished size is kept), the watch on the
// progress ends and a tray icon shown only for the hidden window goes.
function finishInstall(size){const userData=app.getPath('userData');const before=setupState&&setupState.installed;
  setupFlow.writeChoice(userData,{size,state:'installed',installed:before?setupFlow.larger(size,before):size});setupState=setupFlow.mode(userData,dataHome);
  installSize=null;installFailed=false;lastProgress=null;stopWatching();if(installTray&&!keepInTray&&tray){tray.destroy();tray=null;}installTray=false;}
// Asks before Stop backend…; the Windows app's own backend has no VM, so its sentence names only this PC.
async function confirmedStop(){if(busy)return;const detail=backend==='native-windows'?t('Finish active agent work first. This stops Haskap; its data is preserved. Only the Haskap process this app started on this PC stops.'):t('Finish active agent work first. This stops Haskap; its data is preserved. The Mac local runtime stops only the process this app started; retained VMs are untouched. On Windows a shared Docker/WSL VM belongs to Docker and may remain running.');const result=await dialog.showMessageBox(workspace||startup,{type:'warning',message:t('Stop Haskap’s backend?'),detail,buttons:[t('Cancel'),t('Stop backend')],defaultId:0,cancelId:0});if(result.response===1)await startBackend('stop');}
async function confirmedRebuild(){
  if(busy||backend==='native'||localApi)return;
  const result=await dialog.showMessageBox(workspace||startup,{type:'warning',message:t('Rebuild this app’s bundled backend?'),detail:t('Finish active runs first. Haskap will stop its existing backend, rebuild the image from this application’s source and restart it. The data volume is preserved. Nothing is stopped until you confirm.'),buttons:[t('Cancel'),t('Stop and rebuild')],defaultId:0,cancelId:0});
  if(result.response!==1)return;busy=true;createStartup();
  try{nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});for(const action of ['stop','build'])await runtime.launch(nativeRoot,action,{backend,dataHome,onOutput:text=>status('Rebuilding the bundled backend…',{log:text})});backendStarted=false;}
  catch(error){status('Rebuild stopped. Data is preserved; check the startup log.',{log:String(error.message||error),isBusy:false});busy=false;return;}
  busy=false;await startBackend();
}
if(!app.requestSingleInstanceLock())app.quit();else{
  // (A start at login while Haskap runs already opens nothing.)
  app.on('accessibility-support-changed',pushReader);
  app.on('second-instance',(_event,argv)=>{if([].concat(argv||[]).includes(loginStart.FLAG))return;const window=workspace||startup;if(window){quietStart=false;window.show();window.focus();}else showMain();});
  app.whenReady().then(()=>{
    protocol.handle('haskap',request=>{const type=policy.startupContentType(request.url);if(!type)return new Response('Not found',{status:404});const filename=new URL(request.url).pathname.slice(1);const body=fs.readFileSync(path.join(__dirname,'startup',filename));return new Response(body,{headers:{'Content-Type':type}});});
    ipcMain.handle('haskap:start',event=>{verifySender(event);return startBackend();});
    // The startup views' words in the language in force, asked once as their preload starts (startup/preload.cjs);
    // haskap:words sends them again when it changes. Only the startup window is answered.
    // The person's language at the first start (a code, or "auto"): the startup page, menus and
    // tray switch now, and the backend opens in it (words.backendLanguage).
    ipcMain.handle('haskap:language',(event,value)=>{verifySender(event);if(!words.choose(value))throw Error('Unknown language.');if(wordsModule.backendLanguage(dataHome,value,{replace:languageWritten}))languageWritten=true;languageChanged();return words.bundle();});
    ipcMain.on('haskap:words',event=>{event.returnValue=startup&&!startup.isDestroyed()&&event.sender===startup.webContents?words.bundle():{code:'en',words:{}};});
    // The first start's steps (native Linux only): the computer check with the sizes on offer,
    // installing one size (one of three fixed words), and hiding the window while it installs.
    ipcMain.handle('haskap:check',async event=>{verifySender(event);if(backend!=='native')throw Error('The computer check is part of the Linux app’s first start.');if(busy)throw Error(t('Haskap is busy.'));
      nativeRoot=runtime.prepareRoot(source,app.getPath('userData'),{backend});offerCache=null;const sizes=offer();
      const output=await runtime.launch(nativeRoot,'check',{backend,dataHome});return{check:setupFlow.parseCheck(output),sizes,installed:setupState?setupState.installed:null,more};});
    ipcMain.handle('haskap:install',(event,raw,experiments)=>{verifySender(event);const size=setupFlow.size(raw);if(!size)throw Error('Unknown install size.');if(backend!=='native')throw Error('Install sizes are part of the Linux app’s first start.');if(busy)throw Error(t('Haskap is busy.'));return startInstall(size,experiments===true);});
    ipcMain.handle('haskap:close-window',event=>{verifySender(event);if(installSize&&busy)hideWhileInstalling();else if(startup&&!startup.isDestroyed())startup.close();});
    ipcMain.handle('haskap:documentation',(event,name)=>{verifySender(event);if(!Object.hasOwn(docs,name))throw Error('Unknown documentation link.');return openExternal(docs[name]);});
  ipcMain.handle('haskap:remove',(event,mode,phrase)=>{verifySender(event);if(event.senderFrame.url!==policy.REMOVE)throw Error('Removal requires the confirmation page.');if(mode!=='app'&&mode!=='all')throw Error('Unknown removal mode.');if(mode==='all'&&phrase!==removal.CONFIRM_ALL)throw Error(t('Type {phrase} to confirm.',{phrase:removal.CONFIRM_ALL}));return performRemoval(mode);});
   ipcMain.handle('haskap:remove-cancel',event=>{verifySender(event);if(busy)throw Error(t('Removal is already in progress.'));void startup.loadURL(policy.STARTUP);});
    if(backend==='native')setupState=setupFlow.mode(app.getPath('userData'),dataHome);
    // A login start's entry that names a place the app is not at any more (it was moved or updated).
    try{login.repair();}catch(_){/* the switch shows what the system has */}
    // Started at login: quietly, once a size is installed; before that, the first start's window as usual.
    const quiet=login.atLogin(process.argv||[])&&!(backend==='native'&&(!setupState||setupState.mode!=='installed'));
    updateApplicationMenu();if(quiet)void startAtLogin();else createStartup();
    // Updates: what an earlier update left beside the Mac app goes; the first look is a little later.
    if(process.platform==='darwin'&&app.isPackaged)updater.cleanMacLeftovers();
    scheduleUpdateCheck(updater.FIRST_CHECK_MS);
    // A size chosen before that did not finish (the app was closed or restarted) carries on.
    if(setupState&&setupState.mode==='resume')void startInstall(setupState.size);
    if(!quiet&&process.env.HASKAP_SKIP_LEGACY_CHECK!=='1')void legacy.offerRemoval({dialog,shell,owner:startup,profile:app.getPath('userData'),packaged:app.isPackaged,t}).catch(()=>{});
  });let localQuitPending=false;app.on('before-quit',()=>{quitting=true;});app.on('before-quit',event=>{if(localApi&&!localQuitPending){event.preventDefault();localQuitPending=true;runtime.stopLocal().finally(()=>app.quit());}});
// A signal quits the normal way; if the app is still alive a few seconds later (a quit that waits on something that never answers, as when the screen is locked), the backend is stopped, bounded, and the app exits.
  let signalTimer=null;const onSignal=()=>{app.quit();armQuitWatchdog();};
  // Any quit (a signal through Node, or Chromium's own SIGTERM shutdown, which reaches only before-quit) arms the same bounded fallback.
  app.on('before-quit',()=>{if(localApi)armQuitWatchdog();});
  function armQuitWatchdog(){if(signalTimer)return;const force=()=>app.exit(0);signalTimer=setTimeout(()=>{if(!localApi){force();return;}let stop;try{stop=Promise.race([Promise.resolve(runtime.stopLocal()),new Promise(resolve=>setTimeout(resolve,3000))]);}catch{force();return;}stop.then(force,force);},Number(process.env.HASKAP_QUIT_GRACE_MS)||5000);if(typeof signalTimer.unref==='function')signalTimer.unref();}
  if(typeof process.on==='function')for(const sig of ['SIGTERM','SIGINT','SIGHUP'])process.on(sig,onSignal);
  // (macOS says activate as it opens an app at login too: that is not the person.)
  app.on('activate',()=>{if(quietStart&&Date.now()-quietSince<5000)return;if(!workspace&&!startup)showMain();else{quietStart=false;(workspace||startup).show();}});app.on('window-all-closed',()=>{if(process.platform!=='darwin')app.quit();});
}
