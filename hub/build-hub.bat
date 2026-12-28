@echo off
rem Build the MeshCore hub: one client, several companion nodes.
rem Same toolchain as the client (MSVC 2022 x86, static CRT, subsystem 5.01 = Windows 7).
setlocal
set VS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat
if not exist "%VS%" (
  echo [!] vcvars32.bat not found at "%VS%" - adjust this script.
  exit /b 1
)
call "%VS%" >nul
cd /d "%~dp0"
cl /nologo /c /std:c++17 /EHsc /O2 /MT /GS /W4 /DUNICODE /D_UNICODE /D_CRT_SECURE_NO_WARNINGS /D_WIN32_WINNT=0x0601 ^
   /Fo:noconnect-hub-ble.obj ..\ble\ble_bridge.cpp
if errorlevel 1 (
  echo [!] build failed
  exit /b 1
)
cl /nologo /W4 /GS- /O2 /MT /D_WIN32_WINNT=0x0601 ^
   ..\mc_hub.c ..\mc_proto.c noconnect-hub.c noconnect-hub-ble.obj ws2_32.lib ole32.lib oleaut32.lib /Fe:noconnect-hub.exe /link /SUBSYSTEM:CONSOLE,5.01
if errorlevel 1 (
  echo [!] build failed
  exit /b 1
)
echo [ok] noconnect-hub.exe built
