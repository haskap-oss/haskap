'use strict';
// Electron entry used ONLY by dev/tools/idle_footprint/run.cjs. It is never
// packaged (desktop/electron/package.json "files" lists only the host's own
// files) and the shipped main.cjs contains no measuring hook. This file loads
// the real desktop/electron/main.cjs unchanged, replaces only the backend
// launcher with "the backend is already running at HASKAP_IDLE_FOOTPRINT_URL",
// presses the real Start button (preload -> IPC -> startBackend ->
// createWorkspace), then samples app.getAppMetrics() for every Electron
// process while the app idles.
const path=require('node:path'),fs=require('node:fs'),os=require('node:os');
const {app,BrowserWindow}=require('electron');
const env=process.env;
const url=env.HASKAP_IDLE_FOOTPRINT_URL,out=env.HASKAP_IDLE_FOOTPRINT_OUT;
if(!url||!out){console.error('probe_main.cjs is started by run.cjs only.');process.exit(2);}
const seconds=name=>Number(env['HASKAP_IDLE_FOOTPRINT_'+name]);
const plan={startupSettle:seconds('STARTUP_SETTLE')||5,startup:seconds('STARTUP')||20,settle:seconds('SETTLE')||15,visible:seconds('VISIBLE')||60,hidden:seconds('HIDDEN')||30};
const host=path.resolve(env.HASKAP_IDLE_FOOTPRINT_HOST||path.join(__dirname,'..','..','..','desktop','electron'));
// A throwaway profile: never the developer's real Haskap data or single-instance lock.
app.setPath('userData',fs.mkdtempSync(path.join(os.tmpdir(),'haskap-idle-footprint-')));
// The Linux first start offers install sizes before Start; the probe measures an installed app.
fs.writeFileSync(path.join(app.getPath('userData'),'install-choice.json'),JSON.stringify({size:'light',state:'installed',installed:'light'})+'\n');
const runtime=require(path.join(host,'runtime.cjs'));
runtime.prepareRoot=()=>host;
runtime.stopLocal=async()=>{};
runtime.launch=async(_root,action)=>{if(action!=='run')throw Error('idle probe only runs');return 'Ready: '+url+'\n';};
require(path.join(host,'main.cjs'));

const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const round=(value,digits=2)=>Number(value.toFixed(digits));
function snapshot(){return app.getAppMetrics().map(m=>({pid:m.pid,type:m.type,name:m.name||m.serviceName||'',cpu:typeof m.cpu.cumulativeCPUUsage==='number'?m.cpu.cumulativeCPUUsage:null,percent:m.cpu.percentUsage,wakeups:m.cpu.idleWakeupsPerSecond,ws:m.memory.workingSetSize,peak:m.memory.peakWorkingSetSize,priv:m.memory.privateBytes}));}
// Linux only: proportional set size (PSS) and unique set size (USS) per process type, from
// /proc/<pid>/smaps_rollup for the host and every descendant (zygotes and crashpad
// included, which app.getAppMetrics() omits). Working set double counts shared pages;
// PSS splits them, so the PSS total is what the app really costs.
function descendants(root){const children={};for(const entry of fs.readdirSync('/proc')){if(!/^\d+$/.test(entry))continue;try{const stat=fs.readFileSync('/proc/'+entry+'/stat','utf8');const ppid=Number(stat.slice(stat.lastIndexOf(')')+2).split(' ')[1]);(children[ppid]||(children[ppid]=[])).push(Number(entry));}catch{}}const out=[root];for(let i=0;i<out.length;i++)out.push(...(children[out[i]]||[]));return out;}
function pss(){
  if(process.platform!=='linux')return null;
  const types=Object.fromEntries(app.getAppMetrics().map(m=>[m.pid,m.type]));const byType={};let total=0,uss=0;
  for(const pid of descendants(process.pid)){
    let rollup,cmdline;try{rollup=fs.readFileSync('/proc/'+pid+'/smaps_rollup','utf8');cmdline=fs.readFileSync('/proc/'+pid+'/cmdline','utf8');}catch{continue;}
    const field=name=>Number((rollup.match(new RegExp('^'+name+':\\s+(\\d+)','m'))||[])[1]||0)/1024;
    const flag=(cmdline.match(/--type=([^\0\s]+)/)||[])[1];const type=types[pid]||(flag?(flag==='zygote'?'Zygote':flag):(/crashpad/.test(cmdline)?'crashpad':'other'));
    const entry=byType[type]||(byType[type]={count:0,pss_mb:0,uss_mb:0});const p=field('Pss'),u=field('Private_Clean')+field('Private_Dirty');
    entry.count++;entry.pss_mb=round(entry.pss_mb+p,1);entry.uss_mb=round(entry.uss_mb+u,1);total+=p;uss+=u;
  }
  return{pss_mb:round(total,1),uss_mb:round(uss,1),by_type:byType};
}
async function pageRequests(contents){try{return await contents.executeJavaScript('performance.setResourceTimingBufferSize(1e6),performance.getEntriesByType("resource").length',false);}catch{return null;}}
async function measure(label,duration,contents){
  const first=snapshot(),started=Date.now(),samples=[];const firstRequests=contents?await pageRequests(contents):null;
  while(Date.now()-started<duration*1000){await sleep(1000);samples.push(snapshot());}
  const elapsed=(Date.now()-started)/1000,last=samples.at(-1)||first;
  const byType={};let cpuSeconds=0,cumulative=true;
  for(const proc of last){
    const before=first.find(item=>item.pid===proc.pid);let used;
    if(proc.cpu!==null&&before&&before.cpu!==null)used=proc.cpu-before.cpu;
    else{cumulative=false;const series=samples.map(sample=>sample.find(item=>item.pid===proc.pid)).filter(Boolean);used=series.reduce((sum,item)=>sum+(item.percent||0),0)/100;}
    cpuSeconds+=used;const type=byType[proc.type]||(byType[proc.type]={count:0,cpu_pct:0,working_set_mb:0});
    type.count++;type.cpu_pct+=100*used/elapsed;type.working_set_mb+=proc.ws/1024;
  }
  for(const type of Object.values(byType)){type.cpu_pct=round(type.cpu_pct);type.working_set_mb=round(type.working_set_mb,1);}
  const totals=samples.map(sample=>sample.reduce((sum,item)=>sum+item.ws,0)/1024);
  const privates=last.filter(item=>typeof item.priv==='number');
  const lastRequests=contents?await pageRequests(contents):null;
  const proportional=pss();
  return{phase:label,seconds:round(elapsed,1),processes:last.length,cpu_pct_of_one_core:round(100*cpuSeconds/elapsed),cpu_source:cumulative?'cumulativeCPUUsage':'percentUsage average',
    working_set_mb_avg:round(totals.reduce((a,b)=>a+b,0)/Math.max(1,totals.length),1),working_set_mb_max:round(Math.max(...totals),1),
    ...(privates.length?{private_mb:round(privates.reduce((sum,item)=>sum+item.priv,0)/1024,1)}:{}),
    idle_wakeups_per_s:round(last.reduce((sum,item)=>sum+(item.wakeups||0),0),1),
    ...(firstRequests!==null&&lastRequests!==null?{page_requests_per_min:round((lastRequests-firstRequests)*60/elapsed,1)}:{}),by_type:byType,...(proportional?{pss:proportional}:{})};
}
function until(check,timeout,what){return new Promise((resolve,reject)=>{const started=Date.now();const tick=()=>{const value=check();if(value)return resolve(value);if(Date.now()-started>timeout)return reject(Error('Timed out waiting for '+what));setTimeout(tick,200);};tick();});}
async function run(){
  await app.whenReady();
  const result={tool:'idle_footprint',platform:process.platform,arch:process.arch,electron:process.versions.electron,chrome:process.versions.chrome,packaged:app.isPackaged,cpus:os.cpus().length,backend_url_origin:new URL(url).origin,mode:env.HASKAP_IDLE_FOOTPRINT_MODE||'live',signed_in:false,phases:[]};
  const startup=await until(()=>BrowserWindow.getAllWindows().find(w=>w.webContents.getURL().startsWith('haskap://startup/')&&!w.webContents.isLoading()),30000,'startup window');
  await sleep(plan.startupSettle*1000);
  result.phases.push(await measure('startup_window_idle',plan.startup,null));
  await startup.webContents.executeJavaScript('document.getElementById("start").click()',true);
  const origin=new URL(url).origin;
  const workspace=await until(()=>BrowserWindow.getAllWindows().find(w=>w.webContents.getURL().startsWith(origin)&&w.isVisible()),60000,'workspace window');
  await until(()=>startup.isDestroyed(),30000,'startup window to close').catch(()=>null);
  result.startup_window_destroyed=startup.isDestroyed();
  if(env.HASKAP_IDLE_FOOTPRINT_SESSION){
    await workspace.webContents.executeJavaScript('localStorage.setItem("haskap_session",'+JSON.stringify(env.HASKAP_IDLE_FOOTPRINT_SESSION)+')',false);
    workspace.webContents.reload();await sleep(500);await until(()=>!workspace.webContents.isLoading(),30000,'signed-in reload');
    result.signed_in=await workspace.webContents.executeJavaScript('!document.querySelector(".app")?.inert&&!document.querySelector(".app")?.hasAttribute("inert")',false).catch(()=>false);
  }
  result.windows_after_start=BrowserWindow.getAllWindows().length;
  await sleep(plan.settle*1000);
  result.phases.push(await measure('workspace_visible_idle',plan.visible,workspace.webContents));
  workspace.minimize();await sleep(3000);
  result.hidden_visibility_state=await workspace.webContents.executeJavaScript('document.visibilityState',false).catch(()=>'unknown');
  result.phases.push(await measure('workspace_minimized_idle',plan.hidden,workspace.webContents));
  // Without a window manager (xvfb) minimize() is a no-op and the page stays visible;
  // hide() still makes it hidden, so the hidden-window behaviour is measured anyway.
  if(result.hidden_visibility_state==='visible'){
    workspace.hide();await sleep(3000);
    result.hide_visibility_state=await workspace.webContents.executeJavaScript('document.visibilityState',false).catch(()=>'unknown');
    result.phases.push(await measure('workspace_hidden_idle',plan.hidden,workspace.webContents));
  }
  fs.writeFileSync(out,JSON.stringify(result,null,2));
}
run().then(()=>app.exit(0),error=>{try{fs.writeFileSync(out,JSON.stringify({tool:'idle_footprint',error:String(error.stack||error)}));}catch{}app.exit(1);});
