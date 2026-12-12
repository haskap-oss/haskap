'use strict';
const STARTUP='haskap://startup/index.html';
const REMOVE='haskap://startup/remove.html';
function backendURL(raw){
  if(typeof raw!=='string'||!/^http:\/\/127\.0\.0\.1:\d+\//.test(raw))return null;
  try{const url=new URL(raw);if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||url.username||url.password||Number(url.port)<1024||Number(url.port)>65535)return null;return url;}catch{return null;}
}
const STARTUP_TYPES=Object.freeze({'/index.html':'text/html','/startup.css':'text/css','/startup.js':'text/javascript','/remove.html':'text/html','/remove.js':'text/javascript','/assets/haskap-oss.svg':'image/svg+xml','/assets/fonts/Geist-Variable.woff2':'font/woff2','/assets/fonts/InstrumentSerif-Italic.woff2':'font/woff2'});
function startupContentType(raw){try{const url=new URL(raw);return url.protocol==='haskap:'&&url.host==='startup'&&!url.username&&!url.password&&!url.search&&!url.hash&&Object.hasOwn(STARTUP_TYPES,url.pathname)?STARTUP_TYPES[url.pathname]:null;}catch{return null;}}
function startupURL(raw){return startupContentType(raw)!==null;}
function backendNavigation(raw,origin){const url=backendURL(raw);return Boolean(url&&url.origin===origin);}
function backendResource(raw,origin){if(backendNavigation(raw,origin))return true;if(typeof raw==='string'&&raw.startsWith('blob:'))return backendNavigation(raw.slice(5),origin);return typeof raw==='string'&&raw.startsWith('data:');}
function externalURL(raw){try{const url=new URL(raw);return url.protocol==='https:'&&!url.username&&!url.password?url:null;}catch{return null;}}
// Application actions the workspace page may request: exactly these URLs and nothing
// else (open-browser, and the removal request whose mode is one of two fixed words).
// The action runs in the host process, never the renderer; the page controls nothing
// but the fixed action name. Direct navigation to these addresses is refused by the
// haskap protocol handler, so only a deliberate window.open from the page reaches them.
function appAction(raw){
  try{
    const url=new URL(raw);
    if(url.protocol!=='haskap:'||url.hostname!=='app'||url.username||url.password||url.hash)return null;
    if(url.pathname==='/open-browser'&&!url.search)return{name:'open-browser'};
    // The app's own update (updater.cjs): install the update the host itself found, or look again now.
    // The page names no version, file or address: the host acts only on what it verified.
    if(url.pathname==='/update'&&!url.search)return{name:'update'};
    if(url.pathname==='/update-check'&&!url.search)return{name:'update-check'};
    // The Claude card's Sign in with Claude: the Account menu's terminal on Claude Code's own
    // sign-in (signin.cjs), whose script the host writes itself; the page sends nothing else.
    if(url.pathname==='/claude-signin'&&!url.search)return{name:'claude-signin'};
    // A notification for the desktop to show (validated by notificationPayload), and the tray choice.
    if(url.pathname==='/notify'){
      const params=[...url.searchParams],keys=params.map(p=>p[0]);
      if(new Set(keys).size!==keys.length||keys.some(k=>!['id','title','body','needs'].includes(k)))return null;
      const q=Object.fromEntries(params);const notification=notificationPayload({id:q.id,title:q.title,body:q.body||'',needs:q.needs==='1'});
      return notification?{name:'notify',notification}:null;
    }
    if(url.pathname==='/tray'){
      const params=[...url.searchParams];
      if(params.length===1&&params[0][0]==='on'&&(params[0][1]==='1'||params[0][1]==='0'))return{name:'tray',on:params[0][1]==='1'};
      return null;
    }
    if(url.pathname==='/remove'){
      const params=[...url.searchParams];
      if(params.length===1&&params[0][0]==='mode'&&(params[0][1]==='app'||params[0][1]==='all'))
        return{name:'remove',mode:params[0][1]};
    }
  }catch{}
  return null;
}
function redact(text){return String(text).replace(/(#(?:setup|token|grant)=)[^\s]+/gi,'$1[private]').replace(/([?&](?:token|access_token|code|password)=)[^\s&]+/gi,'$1[private]');}
function bootLink(text){const candidates=String(text).match(/http:\/\/127\.0\.0\.1:\d+(?:\/[^\s<>"']*)?/g)||[];for(const raw of candidates.reverse()){const value=/^http:\/\/127\.0\.0\.1:\d+$/.test(raw)?raw+'/':raw;const url=backendURL(value);if(url&&url.pathname==='/'&&!url.search)return url.href;}return null;}
// Fixed scripts use existing UI controls, never a renderer bridge or backend command.
function clickWorkspaceControl(selector){
  const app=document.querySelector('.app');
  if(!app||app.inert||app.hasAttribute('inert')||document.querySelector('.modal'))return false;
  const control=document.querySelector(selector);
  if(!control||control.disabled||control.getAttribute('aria-disabled')==='true'||control.closest('[inert]'))return false;
  control.click();return true;
}
const WORKSPACE_COMMAND_SCRIPTS=Object.freeze({
  newConversation:'('+clickWorkspaceControl.toString()+')('+JSON.stringify('#newchat')+')',
  settings:'('+clickWorkspaceControl.toString()+')('+JSON.stringify('#nav-settings')+')',
  home:'('+clickWorkspaceControl.toString()+')('+JSON.stringify('#brand-home')+')'
});
// A notification the workspace page asks the host to show (workspace/preload.cjs): an id of letters, digits, - and _,
// a title, a body and whether it needs the person; control characters removed and lengths capped. Anything else is refused.
function notificationPayload(raw){
  if(!raw||typeof raw!=='object'||Array.isArray(raw))return null;
  const text=(v,max)=>typeof v==='string'?v.replace(/[\u0000-\u001f\u007f]+/g,' ').replace(/\s+/g,' ').trim().slice(0,max):'';
  const id=typeof raw.id==='string'?raw.id:'';if(!/^[A-Za-z0-9_-]{1,80}$/.test(id))return null;
  const title=text(raw.title,120);if(!title)return null;
  return{id,title,body:text(raw.body,300),needs:raw.needs===true};
}
// The one script main runs in the workspace when a notification is clicked: a fixed call with the notification's id,
// which must be a token of letters, digits, - and _ (so the script is never built from other text); null otherwise.
function notificationClickScript(id){if(typeof id!=='string'||!/^[A-Za-z0-9_-]{1,80}$/.test(id))return null;return 'window.HaskapNotifications&&window.HaskapNotifications.open("'+id+'")';}
function workspaceCommandScript(command){return Object.hasOwn(WORKSPACE_COMMAND_SCRIPTS,command)?WORKSPACE_COMMAND_SCRIPTS[command]:null;}
// backgroundThrottling is Electron's default, stated so a hidden or minimised window keeps Chromium's timer throttling.
const WORKSPACE_PREFERENCES=Object.freeze({nodeIntegration:false,contextIsolation:true,sandbox:true,webSecurity:true,allowRunningInsecureContent:false,webviewTag:false,navigateOnDragDrop:false,backgroundThrottling:true});
// Whether the workspace page may use a permission: the clipboard write, and the microphone (the voice pages call
// getUserMedia({audio})) for audio only, never the camera or a screen. ``media`` is the request's details.mediaTypes
// (a list) or the check's details.mediaType (one word). The page must be on the backend's exact origin.
function workspacePermission(permission,pageURL,origin,media){
  if(!origin||!backendNavigation(pageURL,origin))return false;
  if(permission==='clipboard-sanitized-write')return true;
  if(permission!=='media')return false;
  if(Array.isArray(media))return media.length>0&&media.every(kind=>kind==='audio');
  return media==='audio';
}
// The spellchecker languages for Haskap's language in force ``code`` (a primary subtag such as "fr" or "pt", from the
// backend's X-Haskap-Language-In-Force), from ``available`` (session.availableSpellCheckerLanguages): its own dictionary
// ("fr"), else the first of its regional ones ("pt-BR"), then American English beside it for code, commands and names;
// [] when there is no dictionary for it (the spellchecker is left as it is).
const SPELL_ALIASES=Object.freeze({fil:'tl',no:'nb'});
function spellLanguages(code,available){
  const want=String(code||'').toLowerCase();if(!/^[a-z]{2,3}$/.test(want)||!Array.isArray(available))return [];
  const list=available.map(String),key=SPELL_ALIASES[want]||want;
  const own=list.find(a=>a.toLowerCase()===key)||(key==='en'&&list.find(a=>a==='en-US'))||list.find(a=>a.toLowerCase().startsWith(key+'-'));
  if(!own)return [];
  const english=list.find(a=>a==='en-US')||list.find(a=>a.toLowerCase().startsWith('en'));
  return english&&english!==own&&key!=='en'?[own,english]:[own];
}
module.exports={spellLanguages,workspacePermission,STARTUP,REMOVE,backendURL,startupURL,startupContentType,backendNavigation,backendResource,externalURL,appAction,redact,bootLink,WORKSPACE_PREFERENCES,workspaceCommandScript,notificationPayload,notificationClickScript};
