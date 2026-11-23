#!/usr/bin/env node
'use strict';
// Idle CPU/memory footprint of the Haskap Electron host, on macOS, Windows and Linux.
//
//   node dev/tools/idle_footprint/run.cjs --backend-url http://127.0.0.1:8773/ [--mailbox-url URL]
//   node dev/tools/idle_footprint/run.cjs --static-page page.html      (no backend: static UI capture)
//
// Needs `npm ci` in desktop/electron first. Launches the unpackaged host (the
// same Electron binary, main.cjs, flags and window settings the package
// ships) through probe_main.cjs, which measures with app.getAppMetrics().
// Options: --out FILE, --startup S, --settle S, --visible S, --hidden S,
//          --chromium-args='--switch-a --switch-b' (A/B a candidate switch set),
//          on Linux each phase also reports PSS/USS per process type (smaps_rollup),
//          --email / --password (demo owner by default; used with --mailbox-url),
//          --session TOKEN (an existing signed-in session instead of --mailbox-url).
// Prints one JSON document; appends a table to $GITHUB_STEP_SUMMARY when set.
const path=require('node:path'),fs=require('node:fs'),os=require('node:os'),http=require('node:http'),{spawn,spawnSync}=require('node:child_process');
// --host DIR measures a modified copy of desktop/electron (A/B of a host change).
const ROOT=path.resolve(__dirname,'..','..','..');
function parse(argv){const options={};for(let i=0;i<argv.length;i++){const key=argv[i];if(!key)continue;if(!key.startsWith('--'))throw Error('Unexpected argument '+key);const equals=key.indexOf('=');if(equals>0){options[key.slice(2,equals)]=key.slice(equals+1);continue;}options[key.slice(2)]=argv[i+1]&&!argv[i+1].startsWith('--')?argv[++i]:'1';}return options;}
const options=parse(process.argv.slice(2));
const HOST=options.host?path.resolve(options.host):path.join(ROOT,'desktop','electron');
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));

// Static mode: the real page HTML (capture_ui.py output) and harness/ui/assets,
// served on loopback. /healthz answers; every /api/* answers 401 like a signed-out
// backend, so the page shows its sign-in view without a Python backend.
function serveStatic(pageFile){
  const page=fs.readFileSync(pageFile),assets=path.join(ROOT,'harness','ui','assets');
  const types={'.svg':'image/svg+xml','.png':'image/png','.ico':'image/x-icon','.woff2':'font/woff2','.webmanifest':'application/manifest+json','.txt':'text/plain'};
  let requests=0;
  const server=http.createServer((req,res)=>{requests++;const pathname=new URL(req.url,'http://127.0.0.1').pathname;
    if(pathname==='/'||pathname==='/index.html'){res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});return res.end(page);}
    if(pathname==='/healthz'){res.writeHead(200,{'Content-Type':'application/json'});return res.end('{"ok": true}');}
    const name=pathname==='/favicon.ico'?'favicon.ico':pathname.startsWith('/assets/')?pathname.slice(8):null;
    if(name&&!name.includes('..')){const file=path.join(assets,name);if(file.startsWith(assets+path.sep)&&fs.existsSync(file)&&fs.statSync(file).isFile()){res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream'});return res.end(fs.readFileSync(file));}}
    res.writeHead(pathname.startsWith('/api/')?401:404,{'Content-Type':'application/json'});res.end('{"error": "static idle capture"}');});
  return new Promise(resolve=>server.listen(0,'127.0.0.1',()=>resolve({server,url:'http://127.0.0.1:'+server.address().port+'/',requests:()=>requests})));
}
async function signIn(base,mailbox){
  const post=async(route,body)=>{const response=await fetch(new URL(route,base),{method:'POST',headers:{'content-type':'application/json',origin:new URL(base).origin},body:JSON.stringify(body)});return[response.status,await response.json().catch(()=>({}))];};
  const codesIn=async()=>[...(await (await fetch(mailbox)).text()).matchAll(/Your Haskap(?: OSS)?(?: sign-in)? code is (\d{6})/g)].map(match=>match[1]);
  const before=(await codesIn()).length;
  const [status,pending]=await post('/api/auth/sign-in',{email:options.email||'owner@example.org',password:options.password||'standin owner passphrase 42'});
  if(status!==200)throw Error('sign-in failed: HTTP '+status);
  // The simulated mailbox lists the newest message first.
  let code=null;for(let i=0;i<20&&!code;i++){await sleep(500);const codes=await codesIn();if(codes.length>before)code=codes[0];}
  if(!code)throw Error('no sign-in code in the mailbox');
  const [verified,result]=await post('/api/auth/verify',{pending:pending.pending,binding:pending.binding,code});
  const session=result.session||result.session_id||result.id;if(verified!==200||!session)throw Error('verify failed: HTTP '+verified);return session;
}
function electronCommand(){
  const binary=require(path.join(HOST,'node_modules','electron'));const args=[path.join(__dirname,'probe_main.cjs'),...(options['chromium-args']||'').split(' ').filter(Boolean)];
  if(process.platform==='linux'){
    // Root (containers) cannot use Chromium's sandbox; CI runners are not root.
    if(process.getuid&&process.getuid()===0||process.env.HASKAP_IDLE_FOOTPRINT_NO_SANDBOX==='1')args.push('--no-sandbox');
    if(!process.env.DISPLAY&&!process.env.WAYLAND_DISPLAY&&spawnSync('which',['xvfb-run']).status===0)return{command:'xvfb-run',args:['-a','-s','-screen 0 1600x1000x24',binary,...args]};
  }
  return{command:binary,args};
}
function table(result){
  const rows=result.phases.map(p=>`| ${p.phase} | ${p.cpu_pct_of_one_core} | ${p.working_set_mb_avg} | ${p.working_set_mb_max} | ${p.private_mb??'n/a'} | ${p.pss?.pss_mb??'n/a'} | ${p.processes} | ${p.idle_wakeups_per_s} | ${p.page_requests_per_min??'n/a'} |`);
  return [`### Haskap Electron idle footprint: ${result.platform}-${result.arch}, Electron ${result.electron}, mode ${result.mode}${result.signed_in?' (signed in)':''}`,'',
    '| phase | CPU % of one core | working set MB avg | working set MB max | private MB | PSS MB (Linux) | processes | idle wakeups/s | page requests/min |','|---|---|---|---|---|---|---|---|---|',...rows,'',
    `startup window destroyed after workspace shown: ${result.startup_window_destroyed}; windows after start: ${result.windows_after_start}; minimized visibilityState: ${result.hidden_visibility_state}`,''].join('\n');
}
(async()=>{
  let backend=options['backend-url'],stat=null,session=null,mode='live';
  if(options['static-page']){stat=await serveStatic(path.resolve(options['static-page']));backend=stat.url;mode='static-capture';}
  if(!backend)throw Error('Give --backend-url or --static-page.');
  if(!/^http:\/\/127\.0\.0\.1:\d+\/?$/.test(backend))throw Error('The host accepts only http://127.0.0.1:<port>/ backends.');
  backend=backend.replace(/\/?$/,'/');
  // --session reuses one signed-in session across repeated A/B runs (sign-in is rate limited).
  if(options.session)session=options.session;else if(options['mailbox-url'])session=await signIn(backend,options['mailbox-url']);
  const out=path.resolve(options.out||path.join(fs.mkdtempSync(path.join(os.tmpdir(),'haskap-idle-')),'footprint.json'));
  const env={...process.env,HASKAP_IDLE_FOOTPRINT_URL:backend,HASKAP_IDLE_FOOTPRINT_OUT:out,HASKAP_IDLE_FOOTPRINT_MODE:mode+(options['chromium-args']?' '+options['chromium-args']:''),HASKAP_IDLE_FOOTPRINT_HOST:HOST,
    HASKAP_IDLE_FOOTPRINT_STARTUP:options.startup||'',HASKAP_IDLE_FOOTPRINT_SETTLE:options.settle||'',HASKAP_IDLE_FOOTPRINT_VISIBLE:options.visible||'',HASKAP_IDLE_FOOTPRINT_HIDDEN:options.hidden||'',
    ...(session?{HASKAP_IDLE_FOOTPRINT_SESSION:session}:{}),ELECTRON_ENABLE_LOGGING:''};
  delete env.ELECTRON_RUN_AS_NODE;
  const {command,args}=electronCommand();
  const child=spawn(command,args,{env,stdio:['ignore','inherit','inherit'],windowsHide:true});
  const limit=setTimeout(()=>child.kill(),15*60*1000);
  const code=await new Promise(resolve=>child.on('close',resolve));clearTimeout(limit);if(stat)stat.server.close();
  const result=fs.existsSync(out)?JSON.parse(fs.readFileSync(out,'utf8')):{error:'Electron exited '+code+' without a result'};
  if(stat){result.static_server_requests=stat.requests();if(fs.existsSync(out))fs.writeFileSync(out,JSON.stringify(result,null,2));}
  console.log(JSON.stringify(result,null,2));
  if(result.error){process.exitCode=1;return;}
  if(process.env.GITHUB_STEP_SUMMARY)fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY,table(result)+'\n```json\n'+JSON.stringify(result)+'\n```\n');
})().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
