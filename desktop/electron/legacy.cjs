'use strict';
// Upgrading from Haskap 0.2-0.4 on macOS: those builds were named "Haskap.app"; this one is
// "Haskap OSS.app" with the same bundle ID and the same data folder (main.cjs keeps it). The
// DMG install leaves both apps side by side, and running both at once fights over one profile.
// On a packaged Mac app, offer once to move an older copy to the Trash. Data is never touched;
// "Keep" is remembered so the question is not asked again.
// macOS bundles only (offerRemoval skips other platforms): POSIX paths wherever it is loaded.
const fs=require('node:fs'),path=require('node:path').posix,os=require('node:os');const words=require('./words.cjs');

const BUNDLE_ID='org.haskap.desktop';
const CHOICE='legacy-app-choice.json';
function candidates(home=os.homedir()){return ['/Applications/Haskap.app',path.join(home,'Applications','Haskap.app')];}
// The enclosing .app of a packaged executable, e.g. /Applications/Haskap OSS.app.
function ownBundle(exe=process.execPath){const marker='.app'+path.sep+'Contents'+path.sep;const at=exe.indexOf(marker);return at<0?null:exe.slice(0,at+4);}
function plistValue(text,key){const match=new RegExp('<key>'+key+'</key>\\s*<string>([^<]{0,200})</string>').exec(text);return match?match[1]:null;}
// Older Haskap app bundles: same bundle ID, a different bundle from this one.
function findLegacy({paths=candidates(),own=ownBundle(),read=file=>fs.readFileSync(file,'utf8')}={}){
  const found=[];
  for(const bundle of paths){
    if(own&&path.resolve(bundle)===path.resolve(own))continue;
    let info;try{info=read(path.join(bundle,'Contents','Info.plist'));}catch{continue;}
    if(plistValue(info,'CFBundleIdentifier')!==BUNDLE_ID)continue;
    found.push({path:bundle,version:plistValue(info,'CFBundleShortVersionString')||'an earlier version'});
  }
  return found;
}
function declined(profile){try{return JSON.parse(fs.readFileSync(path.join(profile,CHOICE),'utf8')).keep===true;}catch{return false;}}
function rememberKeep(profile){try{fs.mkdirSync(profile,{recursive:true});fs.writeFileSync(path.join(profile,CHOICE),JSON.stringify({keep:true})+'\n',{mode:0o600});}catch{}}
// t(English, values): the dialogs' words in the person's language (main.cjs gives words.cjs's; English as written by default).
async function offerRemoval({dialog,shell,owner,profile,platform=process.platform,packaged=true,find=findLegacy,t=(key,values)=>words.fill(words.shown(key),values)}){
  if(platform!=='darwin'||!packaged||declined(profile))return 'skipped';
  const legacy=find();if(!legacy.length)return 'none';
  const first=legacy[0];
  const {response}=await dialog.showMessageBox(owner,{type:'question',buttons:[t('Move to Trash'),t('Keep Both')],defaultId:0,cancelId:1,
    message:t('Remove the older Haskap app?'),
    detail:t('Haskap {version} is still installed at {path}. Haskap OSS replaces it and keeps your workspace, sign-ins and data. Quit the older app first if it is open.',{version:first.version==='an earlier version'?t('an earlier version'):first.version,path:first.path})});
  if(response!==0){rememberKeep(profile);return 'kept';}
  for(const item of legacy){try{await shell.trashItem(item.path);}catch(error){await dialog.showMessageBox(owner,{type:'warning',message:t('Could not move the older Haskap to the Trash'),detail:t('Drag {path} to the Trash yourself.',{path:item.path}),buttons:[t('OK')]});return 'failed';}}
  return 'trashed';
}
module.exports={BUNDLE_ID,candidates,ownBundle,plistValue,findLegacy,declined,offerRemoval};
