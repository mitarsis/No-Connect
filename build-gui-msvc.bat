@echo off
rem ---- GUI: MSVC x86 (x86 Native Tools prompt) ----
setlocal
cd /d "%~dp0"

where cl >nul 2>nul
if errorlevel 1 (
  echo [!] cl.exe not found. Run from "x86 Native Tools Command Prompt for VS".
  exit /b 1
)

set APP_BUILD=dev

for /f "delims=" %%i in ('git rev-parse --short HEAD 2^>nul') do set APP_BUILD=%%i

rem The vector basemap is embedded as RCDATA when the file is here. Without it the client
rem still builds, it just has no land to draw (and says so in the log).
set MAPRES=
if exist noconnect-vector.mcv (
  rc /nologo /fo noconnect-map.res noconnect-map.rc
  if errorlevel 1 ( echo [!] rc failed & exit /b 1 )
  set MAPRES=noconnect-map.res
)

rem Colour emoji atlas (Twemoji, CC-BY 4.0): one PNG sprite sheet plus an index.
rem Embedded so the client stays one exe; shlwapi.lib gives SHCreateMemStream for the PNG.
set EMOJIRES=
if exist noconnect-emoji.bin (
  rc /nologo /fo noconnect-emoji.res noconnect-emoji.rc
  if errorlevel 1 ( echo [!] emoji rc failed & exit /b 1 )
  set EMOJIRES=noconnect-emoji.res
)

rem Application icon (black eye + red exclamation): the exe resource is what Explorer,
rem the taskbar button and every shortcut show; the window also sets the same HICON.
set APPRES=
if exist noconnect-app.ico (
  rc /nologo /fo noconnect-app.res noconnect-app.rc
  if errorlevel 1 ( echo [!] app icon rc failed & exit /b 1 )
  set APPRES=noconnect-app.res
)

rem Bluetooth LE bridge: C++17/static CRT, compiled separately. WinRT is loaded
rem lazily through combase.dll, so the linked exe keeps Windows 7 imports.
cl /nologo /c /std:c++17 /EHsc /O2 /MT /GS /W4 /DUNICODE /D_UNICODE /D_CRT_SECURE_NO_WARNINGS /D_WIN32_WINNT=0x0601 /D_SILENCE_EXPERIMENTAL_COROUTINE_DEPRECATION_WARNINGS /Fo:ble_bridge.obj ble\ble_bridge.cpp
if errorlevel 1 ( echo [!] BLE bridge build failed & exit /b 1 )

cl /nologo /O2 /MT /GS /W4 /D_WIN32_WINNT=0x0601 /DAPP_BUILD=\"%APP_BUILD%\" /Fe:noconnect.exe noconnect.c mc_proto.c mc_hub.c vault.c ble_bridge.obj %APPRES% %MAPRES% %EMOJIRES% ws2_32.lib user32.lib gdi32.lib comctl32.lib shell32.lib comdlg32.lib advapi32.lib winmm.lib gdiplus.lib shlwapi.lib msimg32.lib wininet.lib winhttp.lib ole32.lib oleaut32.lib bcrypt.lib crypt32.lib /link /SUBSYSTEM:WINDOWS,5.01
if errorlevel 1 ( echo [!] build failed & exit /b 1 )

echo [ok] noconnect.exe built (x86, subsystem 5.01, static CRT, build %APP_BUILD%)
