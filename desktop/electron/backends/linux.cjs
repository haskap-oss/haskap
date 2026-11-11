'use strict';
// Linux native backend adapter: Haskap's existing installer and CLI (setup.sh)
// with POSIX paths, and the installed venv's preflight. The shared host delegates
// here; nothing about the installer, sandbox or its checks changes.
const path=require('node:path');
function nativeCommand(root,action){
  if(action==='build')throw Error('Native Linux uses its existing installer, not a container build.');
  if(action==='doctor')return{command:path.posix.join(root,'.venv','bin','harness'),args:['preflight']};
  return{command:'/bin/bash',args:[path.posix.join(root,'setup.sh'),action,...(action==='run'?['--no-browser']:[])]};
}
module.exports={nativeCommand};
