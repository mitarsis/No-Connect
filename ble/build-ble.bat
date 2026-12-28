@echo off
rem DEV-ONLY standalone Bluetooth LE diagnostic helper (--list / --probe).
rem The client itself now has the built-in bridge (ble\ble_bridge.cpp compiled into
rem noconnect.exe); this exe is not shipped and is only for fw_checklist.py --ble.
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
