@echo off
rem ---- сборка для Windows 7 SP1 32-bit через mingw-w64 i686 ----
rem Требуется i686-w64-mingw32-gcc в PATH (WinLibs i686, TDM-GCC 32-bit или mingw-w64).
setlocal
cd /d "%~dp0"

where i686-w64-mingw32-gcc >nul 2>nul
if errorlevel 1 (
  echo [!] i686-w64-mingw32-gcc not found in PATH.
  echo     Install a 32-bit mingw-w64 toolchain, or build on another machine and copy the exe.
  exit /b 1
)

i686-w64-mingw32-gcc -O2 -Wall -static -static-libgcc -o noconnect-console.exe noconnect-console.c -lws2_32
if errorlevel 1 ( echo [!] build failed & exit /b 1 )

echo [ok] noconnect-console.exe built for Windows 7 x86
dir /b noconnect-console.exe
