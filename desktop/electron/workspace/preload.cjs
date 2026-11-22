'use strict';
// The workspace page's only bridge to the desktop host: its notifications (shown by the main
// process with Electron's own Notification, never the web 'notifications' permission), the
// tray choice (Settings > Notifications), and the click on a notification. Each call is checked
// in main.cjs (the sender is the workspace's main frame on the backend's exact origin; the
// payload is validated by policy.notificationPayload). Nothing else is exposed: no Node, no file,
// no command.
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('haskapDesktop',Object.freeze({
  notify:payload=>ipcRenderer.invoke('haskap:notify',payload),
  setTray:on=>ipcRenderer.invoke('haskap:tray',on===true),
  onNotificationClick:callback=>{if(typeof callback!=='function')return()=>{};const listener=(_event,id)=>callback(String(id||''));ipcRenderer.on('haskap:notification-click',listener);return()=>ipcRenderer.removeListener('haskap:notification-click',listener);}
}));
