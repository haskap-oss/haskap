'use strict';
// desktop/electron/login_start.cjs
// Purpose: "Start Haskap when I log in" (Settings, Notifications; off until the person turns it on), so
//   workflows with set times go on after the computer restarts. Linux: one file of the person's own in
//   the desktop's autostart folder ($XDG_CONFIG_HOME/autostart, else ~/.config/autostart), never admin
//   rights. Mac and Windows: Electron's own login item. The switch always shows what the system has.
// Used by: main.cjs (the page's haskap://app/login, policy.appAction; the start itself; removal),
//   test/login_start.test.cjs. A Haskap run from its source has harness/runtime/login_start.py.
//
// On Linux the text this app wrote is kept in its profile (login-start.json): only a file that still has
// that text is removed, or rewritten when the app has moved. One the person changed is theirs: off marks
// it Hidden (the desktops' own word for "do not start it") and on takes that away, the rest stays. TryExec
// names the app, so the desktop passes over the file while the app is not there.
const nodeFs=require('node:fs'),path=require('node:path'),os=require('node:os');
// What the login start is run with (main.cjs then opens no window).
const FLAG='--at-login';
const NAME='haskap-desktop.desktop',KEPT='login-start.json';

// Returns: text as a desktop entry's string value (its own escapes; no line break gets in).
function value(text){return String(text).replace(/\\/g,'\\\\').replace(/\n/g,'\\n').replace(/\r/g,'\\r').replace(/\t/g,'\\t');}
// Returns: text as one quoted argument of an Exec line.
function argument(text){return '"'+value(String(text).replace(/(["`$\\])/g,'\\$1').replace(/%/g,'%%'))+'"';}
// Returns: the autostart file that starts program (an absolute path) at login.
function entry(program){return ['[Desktop Entry]','Type=Application','Name=Haskap OSS','Icon=haskap-desktop','TryExec='+value(program),'Exec='+argument(program)+' '+FLAG,'Terminal=false',''].join('\n');}
// Returns: the value of key in text's [Desktop Entry] group, or null.
function field(text,key){
  let inside=false;
  for(const line of String(text).split('\n')){
    if(/^\s*\[/.test(line)){inside=line.trim()==='[Desktop Entry]';continue;}
    const at=line.indexOf('=');if(inside&&at>0&&line.slice(0,at).trim()===key)return line.slice(at+1).trim();
  }
  return null;
}
// Returns: a string value read back (value's reverse).
function plain(text){return String(text).replace(/\\(.)/g,(m,c)=>({s:' ',n:'\n',t:'\t',r:'\r'})[c]||c);}
// Returns: the program an autostart file's text starts: its TryExec, else Exec's first word; '' for none.
function program(text){
  const tried=field(text,'TryExec');if(tried)return plain(tried);
  const line=plain(field(text,'Exec')||''),quoted=/^"((?:[^"\\]|\\.)*)"/.exec(line);
  return (quoted?quoted[1].replace(/\\(.)/g,'$1'):line.split(/\s/)[0]).replace(/%%/g,'%');
}
// Returns: whether text says itself that it is not to start.
function turnedOff(text){return field(text,'Hidden')==='true'||field(text,'X-GNOME-Autostart-enabled')==='false';}
// Returns: text without the lines that turn it off.
function turnedOn(text){return text.split('\n').filter(l=>!/^\s*(Hidden|X-GNOME-Autostart-enabled)\s*=/.test(l)).join('\n');}

// Returns: this app's login start: {atLogin(argv) (whether this start is one), state() ({can: whether it
//   can be set in this copy, on}), set(on) (the state after it), repair() (an entry of this app's that names
//   a place it is not at any more names this one; returns whether it was rewritten), remove() (the app is
//   being removed: only what it added goes)}. app is Electron's; userData the app's profile.
function create({app,userData,platform=process.platform,env=process.env,execPath=process.execPath,home=os.homedir(),fs=nodeFs}){
  const linux=platform==='linux',here=(linux&&env.APPIMAGE)||execPath;
  const base=env.XDG_CONFIG_HOME&&path.isAbsolute(env.XDG_CONFIG_HOME)?env.XDG_CONFIG_HOME:path.join(home,'.config');
  const file=path.join(base,'autostart',NAME),kept=path.join(userData,KEPT);
  // Only an installed app: a copy run from its source has no program of its own to start.
  const can=app.isPackaged===true&&(linux||typeof app.setLoginItemSettings==='function');
  const read=f=>{try{return fs.readFileSync(f,'utf8');}catch{return null;}};
  // The text this app last wrote, or null.
  const mine=()=>{try{const raw=JSON.parse(read(kept));return raw&&typeof raw.entry==='string'?raw.entry:null;}catch{return null;}};
  // Writes a file whole or not at all.
  const write=(f,text,mode)=>{fs.mkdirSync(path.dirname(f),{recursive:true,mode:0o700});const t=f+'.'+process.pid;fs.writeFileSync(t,text,{mode});fs.renameSync(t,f);};
  const there=p=>{if(!path.isAbsolute(p))return Boolean(p);try{fs.accessSync(p,fs.constants.X_OK);return true;}catch{return false;}};
  const put=()=>{const text=entry(here);write(kept,JSON.stringify({version:1,entry:text})+'\n',0o600);write(file,text,0o644);};
  // The Mac's and Windows' login item (Windows: with the flag; a Mac says itself that it opened the app).
  const item={args:[FLAG]};
  function state(){
    if(!can)return{can:false,on:false};
    if(!linux){try{const s=app.getLoginItemSettings(item);return{can:true,on:platform==='win32'&&typeof s.executableWillLaunchAtLogin==='boolean'?s.executableWillLaunchAtLogin:s.openAtLogin===true};}catch{return{can:false,on:false};}}
    const text=read(file);return{can:true,on:text!==null&&!turnedOff(text)&&there(program(text))};
  }
  function set(on){
    if(!can)return state();
    if(!linux){app.setLoginItemSettings({openAtLogin:on===true,...item});return state();}
    const text=read(file),own=text!==null&&text===mine();
    if(on===true){
      if(text===null||own)put();
      else{let next=turnedOn(text);if(!there(program(next))){const w=entry(here);next=next.split('\n').filter(l=>!/^\s*(TryExec|Exec)\s*=/.test(l)).join('\n').replace(/^\s*\[Desktop Entry\].*$/m,m=>[m,...w.split('\n').filter(l=>/^(TryExec|Exec)=/.test(l))].join('\n'));}if(field(next,'Exec')===null)put();else if(next!==text)write(file,next,0o644);}
    }else if(own){fs.rmSync(file,{force:true});fs.rmSync(kept,{force:true});}
    else if(text!==null&&!turnedOff(text))write(file,turnedOn(text).replace(/^\s*\[Desktop Entry\].*$/m,m=>m+'\nHidden=true'),0o644);
    return state();
  }
  function repair(){
    if(!can||!linux)return false;
    const text=read(file);if(text===null||text!==mine()||text===entry(here))return false;
    // (Another copy of the app, still where it was, keeps its entry.)
    if(program(text)!==here&&there(program(text)))return false;
    put();return true;
  }
  function remove(){if(!can)return;if(!linux){app.setLoginItemSettings({openAtLogin:false,...item});return;}const text=read(file);if(text!==null&&text===mine())fs.rmSync(file,{force:true});}
  function atLogin(argv=process.argv){
    if(argv.includes(FLAG))return true;
    if(platform!=='darwin'||!can)return false;
    try{return app.getLoginItemSettings().wasOpenedAtLogin===true;}catch{return false;}
  }
  return{atLogin,state,set,repair,remove,file};
}
// Returns: whether the person keeps Haskap in the tray (Settings, Notifications), as the backend's settings in
//   dataHome have it: known before the page is there to say it.
function trayKept(dataHome,fs=nodeFs){try{return JSON.parse(fs.readFileSync(path.join(dataHome,'config','notification-settings.json'),'utf8')).tray===true;}catch{return false;}}
// The one script main runs in the workspace to say the state: a fixed call with a JSON literal of two switches.
function pageScript(state){return 'window.HaskapLogin&&window.HaskapLogin.set('+JSON.stringify({can:state.can===true,on:state.on===true})+')';}
module.exports={FLAG,NAME,KEPT,entry,field,program,turnedOff,create,trayKept,pageScript};
