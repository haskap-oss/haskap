'use strict';
const phrase='REMOVE HASKAP DATA';
const status=document.getElementById('status');
const buttons={app:document.getElementById('remove-app'),all:document.getElementById('remove-all')};
window.haskapDesktop.onRemoveRequest(mode=>{if(buttons[mode])buttons[mode].focus();});
for(const[mode,button]of Object.entries(buttons)){
  button.onclick=async()=>{
    if(mode==='all'&&document.getElementById('phrase').value.trim()!==phrase){
      status.textContent='Type REMOVE HASKAP DATA exactly to confirm erasing your local data.';return;
    }
    for(const other of Object.values(buttons))other.disabled=true;
    status.textContent='Stopping Haskap and removing it…';
    try{await window.haskapDesktop.remove(mode);}
    catch(error){status.textContent=String(error.message||error);for(const other of Object.values(buttons))other.disabled=false;}
  };
}
document.getElementById('cancel').onclick=()=>window.haskapDesktop.cancelRemove();
