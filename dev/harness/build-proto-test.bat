@echo off
rem ---- build and run the protocol checks (console, no GUI, no radio) ----
setlocal
set VS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat
if not exist "%VS%" (
  echo [!] vcvars32.bat not found at "%VS%" - adjust this script.
  exit /b 1
)
call "%VS%" >nul
cd /d "%~dp0\..\.."

cl /nologo /O2 /MT /GS /W4 /Fe:proto_test.exe proto_test.c mc_proto.c
if errorlevel 1 ( echo [!] proto_test build failed & exit /b 1 )

proto_test.exe
if errorlevel 1 ( echo [!] proto_test failed & exit /b 1 )
echo [ok] proto_test passed
