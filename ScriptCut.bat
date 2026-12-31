@echo off
rem ScriptCut launcher: sets up the private Python runtime on first run, then starts the app.
rem Extra arguments are passed to the app, e.g.  ScriptCut.bat --no-browser
setlocal
title ScriptCut
set "SC_ROOT=%~dp0."
if defined SCRIPTCUT_RUNTIME_DIR (set "SC_RUNTIME=%SCRIPTCUT_RUNTIME_DIR%") else (set "SC_RUNTIME=%LOCALAPPDATA%\ScriptCut\runtime")

powershell -NoProfile -ExecutionPolicy Bypass -File "%SC_ROOT%\scriptcut\bootstrap.ps1"
if errorlevel 1 (
  echo.
  pause
  exit /b 1
)

rem The embeddable Python ignores the current folder and PYTHONPATH, so add the app folder explicitly.
rem -s keeps packages of other Python installs on this PC out.
"%SC_RUNTIME%\python.exe" -s -c "import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('scriptcut', run_name='__main__', alter_sys=True)" "%SC_ROOT%" %*
if errorlevel 1 pause
exit /b %errorlevel%
