'use strict';
// The Linux desktop app's first-start setup, in the main process: which install size was
// chosen and whether it finished (install-choice.json in the app's own profile, so a closed or
// restarted app resumes the same size), the sizes on offer (the packaged source's
// config/install_sizes.json, written by scripts/install_sizes.py), the computer's checks
// (`setup.sh check --json`) and the progress setup writes (harness/setup_progress.py, in the
// backend data's state folder). Everything read here is checked and reduced to plain values
// before the startup window sees it; nothing here runs a command.
const fs=require('node:fs'),path=require('node:path');
const SIZES=Object.freeze(['light','medium','full']);
const CHECK_IDS=Object.freeze(['system','sandbox','packages','chrome','memory','disk','incus']);
const CHECK_STATES=Object.freeze(['ok','warn','fail']);
const PART_STATES=Object.freeze(['waiting','active','done','failed']);
const RUN_STATES=Object.freeze(['installing','done','stopped','failed']);
const CHOICE='install-choice.json',PROGRESS='setup-progress.json';
function size(value){return SIZES.includes(value)?value:null;}
function rank(value){return SIZES.indexOf(value);}
function larger(a,b){return rank(a)>=rank(b)?a:b;}
function text(value,max=400){return typeof value==='string'?value.replace(/[\u0000-\u001f\u007f]+/g,' ').trim().slice(0,max):'';}
function count(value){return typeof value==='number'&&Number.isFinite(value)&&value>=0?Math.floor(value):0;}
function readJSON(file){try{return JSON.parse(fs.readFileSync(file,'utf8'));}catch{return null;}}
// The choice: {size: the size being or last installed, state: 'installing' | 'installed',
// installed: the largest size that finished (null before one has), experiments: whether the
// Experiments (Crews, voice calls, custom entries) were chosen with it}, or null.
function readChoice(userData){
  const raw=readJSON(path.join(userData,CHOICE));if(!raw||typeof raw!=='object')return null;
  const state=raw.state==='installing'||raw.state==='installed'?raw.state:null;const chosen=size(raw.size);
  return state&&chosen?{size:chosen,state,installed:size(raw.installed),experiments:raw.experiments===true}:null;
}
function writeChoice(userData,value){
  const out={size:size(value.size),state:value.state==='installed'?'installed':'installing',installed:size(value.installed),experiments:value.experiments===true};
  if(!out.size)throw Error('Unknown install size.');
  fs.mkdirSync(userData,{recursive:true});const file=path.join(userData,CHOICE),temporary=file+'.'+process.pid;
  fs.writeFileSync(temporary,JSON.stringify(out)+'\n',{mode:0o600});fs.renameSync(temporary,file);return out;
}
// An installation made before sizes existed (the app ran setup.sh without --size): its data
// folder has the toolchains setup installs; later starts keep running it as before.
function legacyInstalled(dataHome){try{return fs.statSync(path.join(dataHome,'toolchains')).isDirectory();}catch{return false;}}
// Where this computer is in the first start: 'first' (nothing chosen yet), 'resume' (a size was
// chosen and did not finish), 'installed' (a size finished, or an earlier installation).
function mode(userData,dataHome){
  const choice=readChoice(userData);
  if(choice&&choice.state==='installing')return{mode:'resume',size:choice.size,installed:choice.installed,experiments:choice.experiments};
  if(choice)return{mode:'installed',size:choice.installed||choice.size,installed:choice.installed||choice.size};
  return legacyInstalled(dataHome)?{mode:'installed',size:null,installed:null}:{mode:'first',size:null,installed:null};
}
// The sizes on offer, from the packaged source's config/install_sizes.json, as plain values.
function readSizes(root){
  const raw=readJSON(path.join(root,'config','install_sizes.json'));if(!raw||typeof raw!=='object'||!raw.sizes)throw Error('This Haskap package has no install sizes (config/install_sizes.json).');
  const sizes={};
  for(const id of SIZES){
    const s=raw.sizes[id];if(!s||typeof s!=='object')throw Error('The install sizes are incomplete.');
    sizes[id]={id,name:text(s.name,40),default:s.default===true,bytes:count(s.bytes),needs_bytes:count(s.needs_bytes),unknown_entries:count(s.unknown_entries),
      parts:(Array.isArray(s.parts)?s.parts:[]).slice(0,20).map(p=>({id:text(p&&p.id,40),name:text(p&&p.name,120),bytes:count(p&&p.bytes)})),
      entries:(Array.isArray(s.entries)?s.entries:[]).slice(0,500).map(e=>({id:text(e&&e.id,80),name:text(e&&e.name,120),nonfree:Boolean(e&&e.area==='non-free')})),
      for_agents:(Array.isArray(s.for_agents)?s.for_agents:[]).slice(0,500).map(e=>text(e,80)),sources:(Array.isArray(s.sources)?s.sources:[]).slice(0,100).map(e=>text(e&&e.name,120))};
  }
  // The Experiments (Crews, voice calls, custom entries), offered beside any size.
  const x=raw.experiments&&typeof raw.experiments==='object'?raw.experiments:null;
  return{default:size(raw.default)||'medium',sizes,experiments:x?{name:text(x.name,120),call_bytes:count(x.call_bytes)}:null};
}
// `setup.sh check --json`'s output (its last line that is a JSON object), checked: only the
// known checks and states, words capped, numbers as numbers.
function parseCheck(output){
  const line=String(output).split('\n').map(value=>value.trim()).filter(value=>value.startsWith('{')).pop();
  let raw;try{raw=JSON.parse(line);}catch{throw Error('The computer check gave no result.');}
  if(!raw||!Array.isArray(raw.checks))throw Error('The computer check gave no result.');
  const checks=raw.checks.filter(c=>c&&CHECK_IDS.includes(c.id)&&CHECK_STATES.includes(c.state)).map(c=>({id:c.id,name:text(c.name,80),state:c.state,required:c.required===true,value:text(c.value,120),detail:text(c.detail,900)}));
  const ok=!checks.some(c=>c.required&&c.state==='fail');
  return{ok:raw.ok===true&&ok,checks,free_bytes:count(raw.free_bytes),memory_bytes:count(raw.memory_bytes),missing_packages:(Array.isArray(raw.missing_packages)?raw.missing_packages:[]).map(p=>text(p,60)).filter(p=>/^[a-z0-9][a-z0-9+.-]*$/.test(p)).slice(0,30)};
}
function progressFile(dataHome){return path.join(dataHome,'state',PROGRESS);}
// The progress file, checked; null when missing or unreadable.
function readProgress(dataHome){
  const raw=readJSON(progressFile(dataHome));if(!raw||typeof raw!=='object'||!size(raw.size))return null;
  return{size:raw.size,state:RUN_STATES.includes(raw.state)?raw.state:'installing',percent:Math.min(100,count(raw.percent)),
    parts:(Array.isArray(raw.parts)?raw.parts:[]).slice(0,20).map(p=>({id:text(p&&p.id,40),state:PART_STATES.includes(p&&p.state)?p.state:'waiting',bytes:count(p&&p.bytes),done_bytes:count(p&&p.done_bytes),failed:count(p&&p.failed),finishing:Boolean(p&&p.finishing===true)}))};
}
// What the startup window shows while ``chosen`` installs: one row per part of the size (its
// name and size from install_sizes.json), each with the state and bytes setup last wrote; the
// overall bytes and percent. A file for another size counts as nothing yet.
function progressView(offer,chosen,file){
  const parts=offer.sizes[chosen].parts;const mine=file&&file.size===chosen?file:null;
  const rows=parts.map(part=>{const got=mine&&mine.parts.find(p=>p.id===part.id);const bytes=got&&got.bytes?got.bytes:part.bytes;
    return{id:part.id,name:part.name,bytes,state:got?got.state:'waiting',done_bytes:got?Math.min(got.done_bytes,bytes):0,failed:got?got.failed:0,finishing:Boolean(got&&got.state==='active'&&got.finishing)};});
  const total=rows.reduce((sum,row)=>sum+row.bytes,0),done=rows.reduce((sum,row)=>sum+(row.state==='done'?row.bytes:row.done_bytes),0);
  const state=mine?mine.state:'installing';
  return{size:chosen,state,rows,done_bytes:done,total_bytes:total,percent:state==='done'?100:total?Math.min(99,Math.floor(done*100/total)):0};
}
module.exports={SIZES,CHECK_IDS,size,rank,larger,readChoice,writeChoice,legacyInstalled,mode,readSizes,parseCheck,progressFile,readProgress,progressView};
