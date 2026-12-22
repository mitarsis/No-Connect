@echo off
rem ---- build the GUI with the right MSVC environment, from any shell ----
rem Wraps the toolchain setup + build-gui-msvc.bat. Fails loudly instead of silently
rem building nothing. Kill a running meshcore-gui.exe first, otherwise LNK1104.
setlocal
set VS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat
if not exist "%VS%" (
  echo [!] vcvars32.bat not found at "%VS%" - adjust this script.
  exit /b 1
)
call "%VS%" >nul
cd /d "%~dp0\..\.."
call build-gui-msvc.bat
exit /b %errorlevel%
