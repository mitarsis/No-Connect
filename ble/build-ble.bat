@echo off
rem Build the Bluetooth LE helper with the MSVC 2022 x86 toolchain.
rem It is a separate exe on purpose: it links Windows Runtime, which does not exist
rem on Windows 7, while noconnect.exe must keep starting there.
setlocal
set VS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat
if not exist "%VS%" (
  echo [!] vcvars32.bat not found at "%VS%" - adjust this script.
  exit /b 1
)
call "%VS%" >nul
cd /d "%~dp0"
cl /nologo /std:c++17 /EHsc /O2 /MT /DUNICODE /D_UNICODE /D_CRT_SECURE_NO_WARNINGS /W3 ^
   noconnect-ble.cpp /Fe:noconnect-ble.exe /link windowsapp.lib ole32.lib
if errorlevel 1 (
  echo [!] build failed
  exit /b 1
)
echo [ok] noconnect-ble.exe built
copy /y noconnect-ble.exe ..\noconnect-ble.exe >nul
