@echo off
rem adapters/promptfoo_adapter/shim/bin/modelaudit.cmd
rem Purpose: The `modelaudit` command promptfoo asks its version of through a shell on Windows, on
rem   the entry's pinned optional data set (HASKAP_MODELAUDIT), as the file beside it is elsewhere.
rem Used by: promptfoo's scan-model in the entry's jail on Windows (runner.py puts this folder
rem   first on PATH); a scan itself is started by shim/haskap_node_preload.mjs.
if "%HASKAP_MODELAUDIT%"=="" exit /b 127
set "PYTHONPATH=%HASKAP_MODELAUDIT%\site"
set PYTHONNOUSERSITE=1
set PYTHONSAFEPATH=1
"%HASKAP_MODELAUDIT%\python\python.exe" -c "import sys; sys.argv[0] = 'modelaudit'; from modelaudit.__main__ import _run; _run()" %*
