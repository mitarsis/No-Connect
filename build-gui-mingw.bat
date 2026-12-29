@echo off
rem ---- GUI-клиент, mingw-w64 i686 (Windows 7 SP1 32-bit) ----
setlocal
cd /d "%~dp0"

where i686-w64-mingw32-gcc >nul 2>nul
if errorlevel 1 (
  echo [!] i686-w64-mingw32-gcc not found in PATH.
  exit /b 1
)

i686-w64-mingw32-gcc -O2 -Wall -mwindows -static -static-libgcc -o noconnect.exe noconnect.c mc_proto.c mc_hub.c vault.c ble\ble_bridge_stub.c -lws2_32 -luser32 -lgdi32 -lcomctl32 -lwinmm -lbcrypt -lcrypt32
if errorlevel 1 ( echo [!] build failed & exit /b 1 )

echo [ok] noconnect.exe built for Windows 7 x86
dir /b noconnect.exe
