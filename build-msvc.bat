@echo off
rem ---- сборка 32-битного exe компилятором MSVC (x86 Native Tools prompt) ----
setlocal
cd /d "%~dp0"

where cl >nul 2>nul
if errorlevel 1 (
  echo [!] cl.exe not found. Run this from "x86 Native Tools Command Prompt for VS".
  exit /b 1
)

cl /nologo /O2 /MT /GS- /D_WIN32_WINNT=0x0601 /Fe:noconnect-console.exe noconnect-console.c ws2_32.lib /link /SUBSYSTEM:CONSOLE,5.01
if errorlevel 1 ( echo [!] build failed & exit /b 1 )

echo [ok] noconnect-console.exe built (x86, subsystem 5.01, static CRT)
