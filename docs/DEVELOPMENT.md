# Разработка No Connect

Технические подробности для сборки и сопровождения клиента. Руководство пользователя —
в [USAGE.md](USAGE.md), обзор продукта — в [README](../README.md).

## Архитектура

| Файл | Назначение |
|---|---|
| `noconnect.c` | оконный клиент: интерфейс, настройки, каналы, чаты, карта, панели |
| `hub_client.c`, `hub_client.h` | клиентская обвязка встроенного хаба: состояние нод, конфиг, перезапуск, редактор списка; включается в конец `noconnect.c` |
| `mc_hub.c` | ядро встроенного хаба: несколько companion-нод как одна, собирается в составе клиента |
| `mc_proto.c`, `mc_proto.h` | протокол кадров MeshCore без Win32 |
| `noconnect-console.c` | консольный клиент-эталон для проверки протокола |
| `ble/` | помощник Bluetooth LE (C++/WinRT, отдельный exe для Windows 10/11) |
| `dev/harness/` | мок-нода, протокольные тесты, UI-пробы и проверки |
| `dev/emoji/` | сборка атласа Twemoji (`noconnect-emoji.bin`) |

Хаб запускается внутри клиента в отдельном потоке и слушает `127.0.0.1:5098`. Клиент
общается с ним как с одной нодой.

## Сборка

### Клиент, MSVC x86

Из «x86 Native Tools Command Prompt for VS» (или после `vcvars32.bat`):

```bat
build-gui-msvc.bat
```

Скрипт подхватывает `noconnect-emoji.bin`, `noconnect-app.ico`/`noconnect-app.rc` (иконка
приложения), `noconnect-vector.mcv` (если файл лежит рядом) и собирает `noconnect.exe`
x86 со статическим CRT и подсистемой `5.01` (Windows 7 SP1). Проверенный путь — MSVC
2022 x86. Обёртка `dev/harness/build-gui.bat` сама вызывает `vcvars32.bat`.

Эквивалентная команда:

```bat
cl /nologo /O2 /MT /GS /W4 /D_WIN32_WINNT=0x0601 /DAPP_BUILD=\"<git hash>\" ^
   /Fe:noconnect.exe noconnect.c mc_proto.c mc_hub.c ^
   noconnect-emoji.res ^
   ws2_32.lib user32.lib gdi32.lib comctl32.lib shell32.lib comdlg32.lib ^
   advapi32.lib winmm.lib gdiplus.lib shlwapi.lib msimg32.lib wininet.lib winhttp.lib ^
   /link /SUBSYSTEM:WINDOWS,5.01
```

### mingw-w64 i686

```bat
build-gui-mingw.bat
```

Требует `i686-w64-mingw32-gcc` в `PATH`; основной проверенный путь — MSVC.

### Помощник Bluetooth LE

```bat
ble\build-ble.bat
```

Собирает `ble\noconnect-ble.exe` (C++/WinRT, x86, `/MT`) и кладёт копию рядом с
`noconnect.exe`. Без него работают TCP и USB/COM, а BLE-строка настроек сообщает, что
помощник не найден.

### Консольные сборки эталонного клиента

```bat
build-msvc.bat    ->  noconnect-console.exe   (cl, /SUBSYSTEM:CONSOLE,5.01)
build-mingw.bat   ->  noconnect-console.exe       (i686-w64-mingw32-gcc)
```

## Требования к исходникам

- `noconnect.c`, `hub_client.c` и `mc_hub.c` — **только ASCII**: русские строки
  интерфейса пишутся `\u`-эскейпами. Проверка:

  ```bat
  python -c "b=open('noconnect.c','rb').read(); print(sum(1 for x in b if x>127))"
  ```

- Сборка MSVC должна проходить с `/W4` без предупреждений.
- Внешних runtime-зависимостей нет: `WS2_32`, `USER32`, `GDI32`, `COMCTL32`, `SHELL32`,
  `COMDLG32`, `ADVAPI32`, `WINMM`, `GDIPLUS`, `SHLWAPI`, `MSIMG32`, `WININET`, `WINHTTP`,
  `KERNEL32`; CRT статический (`/MT`), подсистема `5.01`.
- `.bat`-файлы — CP866.

## Проверки

В `dev/harness/` лежат проверки без выхода в эфир: мок-нода на `127.0.0.1:5099` или
«мёртвый» адрес `192.0.2.0/24`, копии клиента запускаются с `--allow-multi`.

```bat
python dev\harness\run_post.py
python dev\harness\run_mock.py
python dev\harness\run_settings.py
python dev\harness\tr_audit.py
python dev\harness\lang_check.py
python dev\harness\settings_close_probe.py
python dev\harness\chat_close_probe.py
python dev\harness\first_run_probe.py
python dev\harness\settings_ux_probe.py
python dev\harness\settings_scroll_probe.py
python dev\harness\ble_settings_probe.py
python dev\harness\hub_dup_probe.py
python dev\harness\pane_tools_probe.py
python dev\harness\chan_hist_probe.py
python dev\harness\update_probe.py
```

Протокольные проверки (без GUI):

```bat
dev\harness\build-proto-test.bat
```

`run_mock` иногда спотыкается на двух тайминговых проверках trace
(`trace answer received`, `trace shown in the chat`); перед выводами о регрессии прогон
повторяют.

## Релиз

Версия задаётся в `MC_APP_VERSION` (`noconnect.c`) и попадает в окно «О программе».
Для релиза собираются `noconnect.exe`, `noconnect-ble.exe` и портативный zip с
документацией.

## Лицензии

Код — MIT (`LICENSE`). Twemoji — CC-BY 4.0, Noto Emoji — OFL; подробности в
[`THIRD-PARTY.md`](../THIRD-PARTY.md).
