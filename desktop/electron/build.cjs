'use strict';
// Packaging is native to each target runner. It never starts Haskap's backend.
// On macOS and Windows the app also carries its own pinned Python and locked packages
// (staged/runtime, stage_runtime.py --runtime / --windows-runtime), checked against their
// manifest after packing (after_pack.cjs).
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');const {findPython}=require('./runtime.cjs');
const TARGETS=['stage','pack','macos','windows','linux'],ARCHES=['x64','arm64'];
// Windows/Linux packages are built per architecture (x64 or arm64; default: this machine's).
// The macOS package is built for the Mac building it and takes no architecture argument.
function options(argv=process.argv.slice(2),platform=process.platform,hostArch=process.arch){const target=argv[0]||({darwin:'macos',win32:'windows',linux:'linux'})[platform];if(!TARGETS.includes(target))throw Error('Use stage, pack, macos, windows or linux.');if(target==='macos'&&argv[1])throw Error('The macOS package is built for this Mac’s architecture; do not pass one.');const arch=argv[1]||(ARCHES.includes(hostArch)?hostArch:'x64');if(!ARCHES.includes(arch))throw Error('Use x64 or arm64 as the package architecture.');const expected={macos:'darwin',windows:'win32',linux:'linux'}[target];if(expected&&expected!==platform)throw Error('Build this installer on its target OS. Cross-OS builds are not validated by this project.');
  // The package carries native programs cargo builds for the computer building it (buildNative).
  if(target==='linux'&&ARCHES.includes(hostArch)&&arch!==hostArch)throw Error('This computer is '+hostArch+': build the '+arch+' Linux package on an '+arch+' computer. Its native programs are compiled for the computer that builds them.');
  return{target,arch};}
// The Mac runtime is staged for the Mac building it; the package is built for that architecture only.
function macRuntimeTag(platform=process.platform,arch=process.arch){if(platform!=='darwin')return null;const tag={arm64:'darwin-arm64',x64:'darwin-x64'}[arch];if(!tag)throw Error('No pinned Python runtime for this Mac architecture: '+arch);return tag;}
function builderFlags(target,platform=process.platform,arch=process.arch){const macArch=platform==='darwin'?['--'+arch]:[];if(target==='pack')return['--dir',...(platform==='darwin'?['--mac',...macArch]:[])];if(target==='macos')return['--mac',...macArch];if(target==='windows')return['--win','--'+arch];return['--linux','--'+arch];}
function run(command,args){const result=spawnSync(command,args,{cwd:__dirname,stdio:'inherit',shell:false});if(result.error)throw result.error;if(result.status!==0)process.exit(result.status||1);}
// Windows installer configuration is owned by desktop/windows/installer.json (the
// Windows folder keeps its packaging). The complete builder configuration is written
// to windows-builder.json here at build time and passed with --config: that file is
// the whole configuration, so no merge semantics between it and package.json are
// relied on. Icon paths resolve against desktop/windows.
function windowsBuildConfig(projectDir=__dirname){
  const base=JSON.parse(fs.readFileSync(path.join(projectDir,'package.json'),'utf8')).build;
  const installerDir=path.resolve(projectDir,'..','windows');
  const installer=JSON.parse(fs.readFileSync(path.join(installerDir,'installer.json'),'utf8'));
  const config={...base};
  for(const[section,values]of Object.entries(installer)){
    config[section]={...(base[section]||{})};
    for(const[key,value]of Object.entries(values))config[section][key]=key==='icon'?path.join(installerDir,value):value;
  }
  return config;
}
// Optional notarization for release builds: HASKAP_NOTARIZE=1 adds electron-builder's
// mac notarize flag; it takes effect only when the APPLE_* credentials are present,
// and local/CI builds without secrets stay exactly as they are.
function releaseFlags(target,env=process.env){
  return target==='macos'&&env.HASKAP_NOTARIZE==='1'?['--config.mac.notarize=true']:[];
}
// The Windows installer carries its own pinned Python and Haskap's locked packages
// (staged/runtime, packaged as resources/runtime), which the native Windows backend runs on, so
// nobody installs Python, Docker, WSL or a VM. Its interpreter is x64 for both architectures
// (stage_runtime.py WINDOWS_PINS), so it runs its checks on an x64 or an Arm build computer.
// A stage or pack on Windows stages it too, so a development build (npm start) runs on it.
function windowsRuntimeFlags(target,arch,platform=process.platform){
  if(target!=='windows'&&!(platform==='win32'&&['stage','pack'].includes(target)))return[];
  return['--windows-runtime','win32-'+arch];
}
// The desktop icons (build/icon.png, the Linux package and window icon; build/icon.icns;
// desktop/windows/icon.ico) and the startup page's logo (startup/assets/haskap-oss.svg) are
// made from the one logo art, harness/ui/assets/haskap-oss.svg, by Haskap's own code
// (python -m harness.desktop_icons desktop) in the checkout's .venv, which ./setup.sh makes; they
// are written before electron-builder runs and are not kept in the repository.
function brandPython(root=path.resolve(__dirname,'..','..'),platform=process.platform){
  const python=platform==='win32'?path.join(root,'.venv','Scripts','python.exe'):path.join(root,'.venv','bin','python');
  if(!fs.existsSync(python))throw Error('The desktop icons are made from harness/ui/assets/haskap-oss.svg by Haskap\'s Python environment, and '+python+' is missing. Run ./setup.sh in '+root+' first (it makes .venv with the logo renderer), then build again.');
  return python;
}
// Haskap's native programs: every Cargo project directly under native/ (a folder with its own
// Cargo.toml) is built in release mode (cargo build --release --locked) and its binaries are
// staged at staged/Haskap/native/bin/, where Haskap looks for them before a checkout's
// native/*/target/release (harness.runtime.execve_guard.binary). A project whose Cargo.toml
// names its systems ([package.metadata.haskap] platforms = ["linux", "macos", "windows"]) is
// built only on those: native/exec_guard, the exec check's supervisor, is Linux's alone (the
// Mac app refuses an entry that needs the exec check, Windows checks each program with its own
// launcher, harness/runtime/windows_exec_guard.py, and the opt-in Docker backend's image builds
// the Linux binaries itself: desktop/windows/backend/Dockerfile).
const PLATFORM_NAMES={linux:'linux',darwin:'macos',win32:'windows'};
// Returns: {name, platforms (null: every system), bins} read from a Cargo.toml's text.
function cargoProject(text,folder){
  let section='',name='',platforms=null;const bins=[];
  for(const raw of text.split(/\r?\n/)){
    const line=raw.replace(/#.*$/,'').trim();if(!line)continue;
    const head=/^\[\[?\s*([^\]]+?)\s*\]\]?$/.exec(line);
    if(head){section=head[1];if(line.startsWith('[[')&&section==='bin')bins.push(null);continue;}
    const pair=/^([A-Za-z0-9_-]+)\s*=\s*(.+)$/.exec(line);if(!pair)continue;
    const [,key,value]=pair;const str=/^"([^"]*)"$/.exec(value);
    if(section==='package'&&key==='name'&&str)name=str[1];
    if(section==='bin'&&key==='name'&&str&&bins.length)bins[bins.length-1]=str[1];
    if(section==='package.metadata.haskap'&&key==='platforms')platforms=[...value.matchAll(/"([^"]*)"/g)].map(m=>m[1]);
  }
  const named=bins.filter(Boolean);
  return{name:name||folder,platforms,bins:named.length?named:[name||folder]};
}
// Returns: The Cargo projects under ``native`` to build on ``platform`` ({folder, manifest, bins}).
function nativeProjects(native,platform=process.platform){
  if(!fs.existsSync(native))return[];
  const out=[];
  for(const folder of fs.readdirSync(native).sort()){
    const manifest=path.join(native,folder,'Cargo.toml');
    if(!fs.existsSync(manifest))continue;
    const project=cargoProject(fs.readFileSync(manifest,'utf8'),folder);
    if(project.platforms&&!project.platforms.includes(PLATFORM_NAMES[platform]))continue;
    out.push({folder,manifest,bins:project.bins});
  }
  return out;
}
// Builds every native project for this system and stages its binaries into ``staged``. Cargo runs
// in the project's own folder, so its .cargo/config.toml applies (native/helpers: a static binary,
// which the helpers need; one built elsewhere is dynamic and Haskap would not use it).
// Returns: the staged binaries' paths. Errors: a project that does not build (or no cargo).
function buildNative(staged,root=path.resolve(__dirname,'..','..'),platform=process.platform,runner=spawnSync){
  const bin=path.join(staged,'native','bin'),done=[];
  for(const project of nativeProjects(path.join(root,'native'),platform)){
    const result=runner('cargo',['build','--release','--locked','--manifest-path',project.manifest],{cwd:path.dirname(project.manifest),stdio:'inherit',shell:false});
    if(result.error)throw Error('native/'+project.folder+' is built with Rust\'s cargo, which did not run ('+result.error.message+'). Install Rust (rustup.rs), then build again.');
    if(result.status!==0)throw Error('cargo build failed for native/'+project.folder+' (above).');
    fs.mkdirSync(bin,{recursive:true});
    for(const name of project.bins){
      const file=name+(platform==='win32'?'.exe':''),from=path.join(root,'native',project.folder,'target','release',file),to=path.join(bin,file);
      fs.copyFileSync(from,to);fs.chmodSync(to,0o755);done.push(to);
    }
  }
  return done;
}
function brandIcons(){const root=path.resolve(__dirname,'..','..');const result=spawnSync(brandPython(root),['-m','harness.desktop_icons','desktop'],{cwd:root,stdio:'inherit',shell:false});if(result.error)throw result.error;if(result.status!==0)throw Error('Making the desktop icons from harness/ui/assets/haskap-oss.svg failed (above). Run ./setup.sh again, then build again.');}
function main(){
 if(process.argv[2]==='brand'){brandIcons();return;}
 const {target,arch}=options();
 brandIcons();
 const py=findPython();const staged=path.join(__dirname,'staged');if(fs.existsSync(staged))fs.rmSync(staged,{recursive:true,force:true});
 const tag=['stage','pack','macos'].includes(target)?macRuntimeTag():null;
 run(py.command,[...py.prefix,'-I',path.join(__dirname,'stage_runtime.py'),...(tag?['--runtime',tag]:[]),...windowsRuntimeFlags(target,arch)]);
 for(const binPath of buildNative(path.join(staged,'Haskap')))console.log('  native: '+path.relative(staged,binPath));
 if(target!=='stage'){const packageFile=require.resolve('electron-builder/package.json');const metadata=JSON.parse(fs.readFileSync(packageFile,'utf8'));const binary=path.resolve(path.dirname(packageFile),typeof metadata.bin==='string'?metadata.bin:metadata.bin['electron-builder']);const output=process.env.HASKAP_ELECTRON_OUTPUT?['--config.directories.output='+path.resolve(process.env.HASKAP_ELECTRON_OUTPUT)]:[];const config=[];if(target==='windows'){fs.writeFileSync(path.join(__dirname,'windows-builder.json'),JSON.stringify(windowsBuildConfig(),null,1)+'\n');config.push('--config','windows-builder.json');}config.push(...releaseFlags(target));run(process.execPath,[binary,...builderFlags(target,process.platform,arch),...config,...output,'--publish','never']);}
}
// A refusal (a foreign OS, a missing .venv for the icons) is said plainly, without a stack.
if(require.main===module){try{main();}catch(error){console.error(error.message);process.exit(1);}}
module.exports={brandPython,brandIcons,options,macRuntimeTag,builderFlags,windowsBuildConfig,releaseFlags,windowsRuntimeFlags,cargoProject,nativeProjects,buildNative};
