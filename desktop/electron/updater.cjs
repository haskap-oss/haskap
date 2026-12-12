'use strict';
// desktop/electron/updater.cjs
// Purpose: The desktop app's own updates: finds a newer Haskap on the repository's GitHub Releases,
//   downloads the package for this installation, proves it is the one Haskap's maintainers released
//   (an Ed25519 signature over a release manifest, checked against the keys pinned below, then the
//   package's SHA-256 and size from that manifest), and puts it in place without root or a helper.
// Used by: main.cjs (the workspace's Update button, haskap://app/update and /update-check, the menu's
//   Check for updates…); test/updater.test.cjs.
//
// What a release carries (sign_update.cjs writes the two files from the built packages):
//   haskap-update.json       {schema:1, product:"haskap-desktop", repo:"haskap-oss/Haskap", version,
//                             assets:[{name, kind, platform, arch, sha256, size}]}
//   haskap-update.json.sig   the base64 Ed25519 signature of haskap-update.json's exact bytes
// A release without both (or whose signature no pinned key made) is never installed from the app:
// the page offers its release page instead. Nothing a page, a release note or GitHub's answer says
// is trusted until the signature holds; the signed manifest names the version, so an older (or the
// same) version, or a manifest of another product or repository, is refused, and so is a version
// that differs from the release's tag.
//
// How each installation is updated (kind):
//   appimage  Linux AppImage: the verified file replaces $APPIMAGE (written beside it, then renamed).
//   deb       Linux .deb under /opt: installing needs root, which the app never asks for; the
//             verified package is handed to the system's software installer, with the apt command.
//   mac-zip   macOS: the verified zip is unpacked beside the app (ditto), checked (one .app, Haskap's
//             bundle id and the manifest's version, codesign --verify --deep --strict), and swapped in
//             with two renames as the signed-in user; no sudo, no privileged helper.
//   nsis      Windows: the verified per-user installer runs silently (/S --updated --force-run);
//             per-user installs need no administrator.
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),{spawn,spawnSync}=require('node:child_process');

const REPO='haskap-oss/Haskap';
const RELEASES_API='https://api.github.com/repos/haskap-oss/Haskap/releases?per_page=20';
const RELEASE_PAGE='https://github.com/haskap-oss/Haskap/releases/';
const MANIFEST='haskap-update.json',SIGNATURE='haskap-update.json.sig';
// The keys whose signature makes a release installable (SPKI PEM, Ed25519). A new key is added
// here one release before the old one is removed, so every installed app can follow.
const PUBLIC_KEYS=Object.freeze([
  '-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAeB70Trn6+SuxUfCMcs2A98KXcdi8N6v6XJlhAcablk4=\n-----END PUBLIC KEY-----\n'
]);
// The hosts an update is read from: GitHub's API, its release download address and the storage
// it redirects to. Anything else (or plain http) is refused before a byte is used.
const HOSTS=Object.freeze(['api.github.com','github.com','objects.githubusercontent.com','release-assets.githubusercontent.com']);
const LIMITS=Object.freeze({api:4*1024*1024,manifest:64*1024,signature:1024,asset:2*1024*1024*1024});
const KINDS=Object.freeze({appimage:{platform:'linux',ext:'.AppImage'},deb:{platform:'linux',ext:'.deb'},'mac-zip':{platform:'darwin',ext:'.zip'},nsis:{platform:'win32',ext:'.exe'}});
const ARCHES=Object.freeze(['x64','arm64']);
const BUNDLE_ID='org.haskap.desktop';
// How often the app looks (the first look a little after start, then every 6 hours), and the
// least time between two looks the person asks for.
// A small request (the list, the manifest, its signature) gets 30 seconds; a download may stall at most 60.
const REQUEST_TIMEOUT_MS=30*1000,STALL_TIMEOUT_MS=60*1000;
const FIRST_CHECK_MS=45*1000,CHECK_EVERY_MS=6*60*60*1000,MANUAL_GAP_MS=30*1000;

// Versions: MAJOR.MINOR.PATCH with an optional pre-release (0.7.0-alpha.1), an optional leading v.
// Returns: {core:[n,n,n], pre:[identifiers]} or null.
function parseVersion(raw){
  const m=/^v?(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/.exec(typeof raw==='string'?raw:'');
  if(!m||(m[4]&&m[4].length>64))return null;
  return{core:[+m[1],+m[2],+m[3]],pre:m[4]?m[4].split('.'):[]};
}
// Semantic Versioning's order. Returns: <0, 0 or >0. Errors: either side not a version.
function compareVersions(a,b){
  const x=parseVersion(a),y=parseVersion(b);if(!x||!y)throw Error('Not a version.');
  for(let i=0;i<3;i++)if(x.core[i]!==y.core[i])return x.core[i]-y.core[i];
  if(!x.pre.length||!y.pre.length)return(y.pre.length?1:0)-(x.pre.length?1:0);
  for(let i=0;i<Math.max(x.pre.length,y.pre.length);i++){
    const p=x.pre[i],q=y.pre[i];if(p===undefined)return -1;if(q===undefined)return 1;
    const pn=/^\d+$/.test(p),qn=/^\d+$/.test(q);
    if(pn&&qn){if(+p!==+q)return +p-+q;continue;}
    if(pn!==qn)return pn?-1:1;
    if(p!==q)return p<q?-1:1;
  }
  return 0;
}
function bare(version){const v=parseVersion(version);return v&&String(version).replace(/^v/,'');}

// Whether this start checks for updates at all: never for an unpackaged app (a checkout runs
// ./setup.sh's own update path), nor when HASKAP_UPDATE_CHECK=0.
function enabled({isPackaged,env=process.env}){return Boolean(isPackaged)&&env.HASKAP_UPDATE_CHECK!=='0';}

// Which kind of installation this is (see the header), or null when the app cannot tell (an
// unpacked folder, a deb outside /opt): those are told where to download instead.
function installKind({platform=process.platform,env=process.env,execPath=process.execPath,isPackaged=true}={}){
  if(!isPackaged)return null;
  if(platform==='linux'){
    // $APPIMAGE is inherited by every child of any AppImage: it is this app's only when this
    // process runs from that AppImage's own mount ($APPDIR), else another program would be replaced.
    // (Linux paths, read as Linux reads them whatever system this code is checked on.)
    const P=path.posix;
    if(typeof env.APPIMAGE==='string'&&P.isAbsolute(env.APPIMAGE)&&/\.AppImage$/i.test(env.APPIMAGE)&&typeof env.APPDIR==='string'&&P.isAbsolute(env.APPDIR)&&execPath.startsWith(P.resolve(env.APPDIR)+'/'))return'appimage';
    return execPath.startsWith('/opt/')?'deb':null;
  }
  if(platform==='darwin')return macBundle(execPath)?'mac-zip':null;
  // Only an installed copy (its folder holds the installer's uninstaller), never an unpacked or portable one.
  if(platform==='win32'){try{return fs.readdirSync(path.win32.dirname(execPath)).some(n=>/^Uninstall .+\.exe$/i.test(n))?'nsis':null;}catch{return null;}}
  return null;
}
// The .app bundle that holds execPath (…/Name.app/Contents/MacOS/Name), or null.
function macBundle(execPath){const m=/^(\/.+?\.app)\/Contents\/MacOS\/[^/]+$/.exec(String(execPath||''));return m?m[1]:null;}

// Reads ``url`` with ``fetch`` (Electron's net.fetch: the system's proxy settings), refusing any
// address but https on HOSTS, before and after redirects, and any body over ``limit`` bytes.
// Returns: the response (headers checked, body unread). Errors: refused address, HTTP error.
async function open(fetch,url,{accept='application/octet-stream',signal=AbortSignal.timeout(REQUEST_TIMEOUT_MS)}={}){
  if(!allowedURL(url))throw Error('Update address refused: '+String(url).slice(0,200));
  const response=await fetch(url,{headers:{Accept:accept,'User-Agent':'Haskap-desktop-updater'},redirect:'follow',cache:'no-store',signal});
  if(response.url&&!allowedURL(response.url))throw Error('Update download was redirected to an address Haskap does not use.');
  if(!response.ok)throw Error('GitHub answered '+response.status+' for '+new URL(url).pathname.slice(0,160)+'.');
  return response;
}
function allowedURL(raw){try{const u=new URL(raw);return u.protocol==='https:'&&!u.username&&!u.password&&!u.port&&HOSTS.includes(u.hostname);}catch{return false;}}
// Returns: a Buffer of the whole body. Errors: more than ``limit`` bytes.
async function readLimited(response,limit){
  const header=response.headers&&response.headers.get&&response.headers.get('content-length'),length=header==null||header===''?NaN:Number(header);
  if(Number.isFinite(length)&&length>limit)throw Error('An update file is larger than Haskap accepts.');
  const chunks=[];let total=0;
  for await(const chunk of iterate(response.body)){total+=chunk.length;if(total>limit)throw Error('An update file is larger than Haskap accepts.');chunks.push(Buffer.from(chunk));}
  return Buffer.concat(chunks,total);
}
// The chunks of a web ReadableStream (or a Node stream / async iterable).
async function*iterate(body){
  if(!body)return;
  if(typeof body.getReader==='function'){const reader=body.getReader();try{for(;;){const{done,value}=await reader.read();if(done)return;yield value;}}finally{try{reader.releaseLock();}catch{}}}
  else for await(const chunk of body)yield chunk;
}

// Checks the manifest's signature with the pinned keys, then its contents. ``tag``: the release's
// version (its tag without v). Returns: the manifest. Errors: any check failing.
function verifyManifest(bytes,signatureText,{tag,current,keys=PUBLIC_KEYS}){
  const text=String(signatureText).trim();
  if(!/^[A-Za-z0-9+/]{86}==$/.test(text))throw Error('The update’s signature is malformed.');
  const signature=Buffer.from(text,'base64');
  const signed=keys.some(key=>{try{return crypto.verify(null,bytes,crypto.createPublicKey(key),signature);}catch{return false;}});
  if(!signed)throw Error('The update is not signed by Haskap’s release key.');
  let m;try{m=JSON.parse(bytes.toString('utf8'));}catch{throw Error('The update manifest is not valid JSON.');}
  if(!m||typeof m!=='object'||m.schema!==1||m.product!=='haskap-desktop'||m.repo!==REPO)throw Error('The update manifest is not Haskap’s.');
  if(!parseVersion(m.version)||m.version.startsWith('v'))throw Error('The update manifest has no valid version.');
  if(tag!==undefined&&m.version!==tag)throw Error('The update manifest’s version does not match its release.');
  if(current!==undefined&&compareVersions(m.version,current)<=0)throw Error('The update is not newer than this Haskap.');
  if(!Array.isArray(m.assets)||m.assets.length<1||m.assets.length>32)throw Error('The update manifest lists no packages.');
  const names=new Set();
  for(const a of m.assets){
    if(!a||typeof a!=='object'||typeof a.name!=='string'||!/^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$/.test(a.name)||names.has(a.name))throw Error('The update manifest names a package badly.');
    names.add(a.name);
    if(!Object.hasOwn(KINDS,a.kind)||KINDS[a.kind].platform!==a.platform||!ARCHES.includes(a.arch)||!a.name.endsWith(KINDS[a.kind].ext))throw Error('The update manifest describes a package badly.');
    if(typeof a.sha256!=='string'||!/^[a-f0-9]{64}$/.test(a.sha256)||!Number.isSafeInteger(a.size)||a.size<1||a.size>LIMITS.asset)throw Error('The update manifest gives a package’s hash or size badly.');
  }
  return m;
}
// The manifest's package for this installation. Returns: the asset or null.
function pickAsset(manifest,{kind,platform,arch}){return manifest.assets.find(a=>a.kind===kind&&a.platform===platform&&a.arch===arch)||null;}

// The releases newer than ``current`` (not drafts; pre-releases only while this Haskap is one),
// newest first. ``list``: GitHub's answer.
function newerReleases(list,current){
  if(!Array.isArray(list))return[];
  const pre=parseVersion(current).pre.length>0;
  return list.filter(r=>r&&!r.draft&&typeof r.tag_name==='string'&&parseVersion(r.tag_name)&&(pre||!r.prerelease&&!parseVersion(r.tag_name).pre.length)&&compareVersions(r.tag_name,current)>0)
    .sort((a,b)=>compareVersions(b.tag_name,a.tag_name));
}
// A release's own page: .../releases/tag/<tag> and nothing else (no ".." segment, query or fragment).
function isReleasePage(url){return typeof url==='string'&&/^https:\/\/github\.com\/haskap-oss\/[Hh]askap\/releases\/tag\/(?!\.+$)[A-Za-z0-9._+-]+$/.test(url);}
function releasePage(release){const url=isReleasePage(release.html_url)?release.html_url:RELEASE_PAGE+'tag/'+encodeURIComponent(release.tag_name);return url;}
function assetURL(release,name){const a=Array.isArray(release.assets)&&release.assets.find(x=>x&&x.name===name);return a&&typeof a.browser_download_url==='string'?a.browser_download_url:null;}

// Looks for an update. Returns one of:
//   {state:'none', current}
//   {state:'available', version, current, notes, offer:{manifest, asset, url}}   installable here
//   {state:'manual', version, current, notes, message}   newer and signed, but not installable from the app
// Errors: GitHub unreachable or answering badly. A release that is not signed is as if absent.
async function check({fetch,current,platform=process.platform,arch=process.arch,kind,keys=PUBLIC_KEYS}){
  if(!parseVersion(current))throw Error('This Haskap’s version is not a version: '+String(current).slice(0,40));
  const list=JSON.parse((await readLimited(await open(fetch,RELEASES_API,{accept:'application/vnd.github+json'}),LIMITS.api)).toString('utf8'));
  const newer=newerReleases(list,current);
  if(!newer.length)return{state:'none',current};
  // Only a release whose manifest is signed by a pinned key is announced: an unsigned or badly
  // signed one (a compromised account could publish it) is never shown, not even as a link. The
  // newest verified one wins; installable here when it has this installation's package.
  for(const release of newer){
    const manifestURL=assetURL(release,MANIFEST),signatureURL=assetURL(release,SIGNATURE);
    if(!manifestURL||!signatureURL)continue;
    let manifest;
    try{
      const bytes=await readLimited(await open(fetch,manifestURL),LIMITS.manifest);
      const sig=(await readLimited(await open(fetch,signatureURL),LIMITS.signature)).toString('utf8');
      manifest=verifyManifest(bytes,sig,{tag:bare(release.tag_name),current,keys});
    }catch{continue;}
    const notes=releasePage(release),asset=kind&&pickAsset(manifest,{kind,platform,arch}),url=asset&&assetURL(release,asset.name);
    if(asset&&url)return{state:'available',version:manifest.version,current,notes,offer:{manifest,asset,url,kind}};
    return{state:'manual',version:manifest.version,current,notes,message:'Download the new version from its release page.'};
  }
  return{state:'none',current};
}

// The folder updates are downloaded to (userData/updates, only this user's), with every earlier
// download and half-written file removed but ``keep``.
function updatesFolder(userData,keep){
  const folder=path.join(userData,'updates');fs.mkdirSync(folder,{recursive:true,mode:0o700});
  for(const name of fs.readdirSync(folder))if(name!==keep)try{fs.rmSync(path.join(folder,name),{recursive:true,force:true});}catch{}
  return folder;
}
// Downloads the offer's package into userData/updates/<version>/, hashing it as it is written;
// the file is kept only when its size and SHA-256 are the signed manifest's.
// onProgress(fraction). Returns: the downloaded file's path. Errors: any mismatch, network error.
async function download(offer,{fetch,userData,onProgress=()=>{},signal}){
  const {asset,manifest}=offer;
  const folder=path.join(updatesFolder(userData,manifest.version),manifest.version);fs.mkdirSync(folder,{recursive:true,mode:0o700});
  const file=path.join(folder,asset.name),partial=file+'.part';
  if(fs.existsSync(file)&&await sha256File(file)===asset.sha256&&fs.statSync(file).size===asset.size){onProgress(1);return file;}
  fs.rmSync(file,{force:true});fs.rmSync(partial,{force:true});
  // Aborted when no byte arrives for STALL_TIMEOUT_MS (or when ``signal`` aborts).
  const stall=new AbortController();let timer=null;const poke=()=>{clearTimeout(timer);timer=setTimeout(()=>stall.abort(Error('The update download stalled.')),STALL_TIMEOUT_MS);if(timer.unref)timer.unref();};
  if(signal)signal.addEventListener('abort',()=>stall.abort(signal.reason),{once:true});poke();
  try{return await downloadTo(offer,file,partial,{fetch,onProgress,signal:stall.signal,poke});}finally{clearTimeout(timer);}
}
async function downloadTo(offer,file,partial,{fetch,onProgress,signal,poke}){
  const {asset}=offer;
  const response=await open(fetch,offer.url,{signal});
  const header=response.headers&&response.headers.get&&response.headers.get('content-length'),length=header==null||header===''?NaN:Number(header);
  if(Number.isFinite(length)&&length!==asset.size)throw Error('The update download has the wrong size.');
  const hash=crypto.createHash('sha256'),handle=await fs.promises.open(partial,'wx',0o600);let total=0,last=0;
  try{
    for await(const chunk of iterate(response.body)){
      poke();if(signal.aborted)throw signal.reason||Error('The update download stopped.');
      total+=chunk.length;if(total>asset.size)throw Error('The update download is larger than its release says.');
      const buffer=Buffer.from(chunk);hash.update(buffer);await handle.write(buffer);
      const now=Date.now();if(now-last>250){last=now;onProgress(total/asset.size);}
    }
    await handle.sync();
  }catch(error){await handle.close().catch(()=>{});fs.rmSync(partial,{force:true});throw error;}
  await handle.close();
  if(total!==asset.size||hash.digest('hex')!==asset.sha256){fs.rmSync(partial,{force:true});throw Error('The update download does not match its signed checksum; it was deleted.');}
  fs.renameSync(partial,file);onProgress(1);return file;
}
function sha256File(file){return new Promise((resolve,reject)=>{const hash=crypto.createHash('sha256');fs.createReadStream(file).on('error',reject).on('data',d=>hash.update(d)).on('end',()=>resolve(hash.digest('hex')));});}
// Checks again, just before it is used, that the file is the signed one.
async function confirmFile(file,asset){if(fs.lstatSync(file).isSymbolicLink()||fs.statSync(file).size!==asset.size||await sha256File(file)!==asset.sha256)throw Error('The downloaded update changed after it was checked; it was not installed.');}

// Puts the verified package in place. Returns what main does next:
//   {relaunch:{execPath?}}   quit and start the new version
//   {quit:true}              quit (Windows: the installer starts the new version itself)
//   {manual:{file, command}} the person finishes it (a .deb), the file opened in the installer
// Errors: nothing changed (or what changed was put back), with the reason.
async function apply(offer,file,{platform=process.platform,env=process.env,execPath=process.execPath,run=spawnSync,start=spawn}={}){
  await confirmFile(file,offer.asset);
  if(offer.kind==='appimage')return applyAppImage(file,offer,env);
  if(offer.kind==='deb')return{manual:{file,command:'sudo apt install '+shellQuote(file)}};
  if(offer.kind==='mac-zip')return applyMac(file,offer,execPath,run);
  if(offer.kind==='nsis'){
    if(platform!=='win32')throw Error('This update is for Windows.');
    const child=start(file,['/S','--updated','--force-run'],{detached:true,stdio:'ignore',windowsHide:true,shell:false});child.unref();
    return{quit:true};
  }
  throw Error('This installation cannot be updated from the app.');
}
function shellQuote(text){return"'"+String(text).replace(/'/g,"'\\''")+"'";}
async function applyAppImage(file,offer,env){
  const target=fs.realpathSync(env.APPIMAGE),folder=path.dirname(target);
  try{fs.accessSync(folder,fs.constants.W_OK);fs.accessSync(target,fs.constants.W_OK);}catch{throw Error('Haskap cannot write to '+folder+'. Move the AppImage to a folder you own, or download the update from its release page.');}
  const temporary=path.join(folder,'.'+path.basename(target)+'.update-'+crypto.randomBytes(6).toString('hex'));
  try{fs.copyFileSync(file,temporary,fs.constants.COPYFILE_EXCL);fs.chmodSync(temporary,0o755);await confirmFile(temporary,offer.asset);fs.renameSync(temporary,target);}
  catch(error){fs.rmSync(temporary,{force:true});throw error;}
  return{relaunch:{execPath:target}};
}
// Removes the unpacked updates and replaced bundles an earlier update left beside the app (folders
// named .haskap-update-<random> next to the bundle). Best effort, at start.
function cleanMacLeftovers(execPath=process.execPath){
  const bundle=macBundle(execPath);if(!bundle)return;const parent=path.dirname(bundle);
  try{for(const name of fs.readdirSync(parent))if(/^\.haskap-update-[A-Za-z0-9]{6}$/.test(name))fs.rmSync(path.join(parent,name),{recursive:true,force:true});}catch{}
}
function applyMac(file,offer,execPath,run){
  const bundle=macBundle(execPath);if(!bundle)throw Error('Haskap cannot find its app bundle.');
  const parent=path.dirname(bundle);
  try{fs.accessSync(parent,fs.constants.W_OK);fs.accessSync(bundle,fs.constants.W_OK);}catch{throw Error('Haskap cannot replace itself in '+parent+' without an administrator. Download the update from its release page.');}
  const staging=fs.mkdtempSync(path.join(parent,'.haskap-update-'));
  const fail=message=>{fs.rmSync(staging,{recursive:true,force:true});return Error(message);};
  const tool=(command,args)=>run(command,args,{encoding:'utf8',timeout:10*60*1000,shell:false,maxBuffer:4*1024*1024});
  const unpacked=path.join(staging,'new');fs.mkdirSync(unpacked);
  let result=tool('/usr/bin/ditto',['-x','-k',file,unpacked]);
  if(result.status!==0)throw fail('The update could not be unpacked.');
  const apps=fs.readdirSync(unpacked).filter(n=>!n.startsWith('.'));
  if(apps.length!==1||!apps[0].endsWith('.app')||fs.lstatSync(path.join(unpacked,apps[0])).isSymbolicLink())throw fail('The update does not hold exactly one app.');
  const fresh=path.join(unpacked,apps[0]),plist=path.join(fresh,'Contents','Info.plist');
  const read=key=>{const r=tool('/usr/bin/plutil',['-extract',key,'raw','-o','-',plist]);return r.status===0?String(r.stdout).trim():'';};
  if(read('CFBundleIdentifier')!==BUNDLE_ID)throw fail('The update is not the Haskap app.');
  if(read('CFBundleShortVersionString')!==offer.manifest.version)throw fail('The update’s app is not the version its release names.');
  result=tool('/usr/bin/codesign',['--verify','--deep','--strict',fresh]);
  if(result.status!==0)throw fail('The update’s app signature does not verify.');
  // The swap: the running app moves aside (it keeps running from its open files), the new one
  // takes its name; if that second rename fails, the first is undone.
  const previous=path.join(staging,'previous.app');
  fs.renameSync(bundle,previous);
  try{fs.renameSync(fresh,bundle);}catch(error){fs.renameSync(previous,bundle);fs.rmSync(staging,{recursive:true,force:true});throw Error('The new app could not be put in place: '+error.message);}
  return{relaunch:{}};
}

// What the workspace page is told (window.HaskapUpdates.set): only these fields, as short text.
function pageState(s){
  const text=(v,max)=>typeof v==='string'?v.replace(/[\u0000-\u001f\u007f\u2028\u2029]+/g,' ').slice(0,max):'';
  const states=['none','available','downloading','verifying','installing','manual','failed'];
  const state=s&&states.includes(s.state)?s.state:'none';
  const notes=s&&isReleasePage(s.notes)?text(s.notes,300):'';
  const progress=s&&typeof s.progress==='number'&&Number.isFinite(s.progress)?Math.max(0,Math.min(1,s.progress)):null;
  return{state,version:s&&parseVersion(s.version)?s.version:'',current:s&&parseVersion(s.current)?s.current:'',notes,progress,message:text(s&&s.message,400),command:text(s&&s.command,600)};
}
// The fixed script that hands ``s`` to the page: a JSON literal, never other text.
function pageScript(s){return'window.HaskapUpdates&&window.HaskapUpdates.set('+JSON.stringify(pageState(s))+')';}

module.exports={isReleasePage,REQUEST_TIMEOUT_MS,STALL_TIMEOUT_MS,REPO,RELEASES_API,RELEASE_PAGE,MANIFEST,SIGNATURE,PUBLIC_KEYS,HOSTS,LIMITS,KINDS,BUNDLE_ID,FIRST_CHECK_MS,CHECK_EVERY_MS,MANUAL_GAP_MS,
  parseVersion,compareVersions,enabled,installKind,macBundle,allowedURL,readLimited,verifyManifest,pickAsset,newerReleases,check,updatesFolder,download,confirmFile,apply,cleanMacLeftovers,shellQuote,pageState,pageScript};
