# Разработка No Connect

Сборка, устройство и проверки. Руководство пользователя — [USAGE.md](USAGE.md), обзор —
[README](../README.md).

## Архитектура

| Файл | Назначение |
|---|---|
| `noconnect.c` | клиент: интерфейс, настройки, каналы, чаты, карта, панели |
| `hub_client.c`, `hub_client.h` | клиентская обвязка встроенного хаба (состояние нод, конфиг, редактор); включается в `noconnect.c` |
| `mc_hub.c` | ядро хаба: несколько companion-нод как одна; собирается в клиент |
| `mc_proto.c`, `mc_proto.h` | протокол кадров MeshCore без Win32 |
| `noconnect-console.c` | консольный клиент-эталон для проверки протокола |
| `ble/ble_bridge.h`, `ble/ble_bridge.cpp` | мост Bluetooth LE (C++/WinRT, линкуется в `noconnect.exe`; WinRT грузится лениво, exe стартует на Win7) |
| `dev/harness/` | мок-нода, протокольные и UI-проверки |
| `dev/emoji/` | сборка атласа Twemoji (`noconnect-emoji.bin`) |

Хаб работает в отдельном потоке клиента и слушает `127.0.0.1:5098`; клиент общается с ним как с
одной нодой.

## Сборка

**Клиент (MSVC x86).** Из «x86 Native Tools Command Prompt for VS» или через
`dev\harness\build-gui.bat` (сам вызывает `vcvars32.bat`):

```bat
build-gui-msvc.bat
```

Скрипт собирает `noconnect.exe` с `/O2 /MT /GS /W4`, статическим CRT и подсистемой `5.01`
(Windows 7 SP1); подхватывает `noconnect-emoji.bin` (атлас эмодзи), `noconnect-app.ico` и при
наличии `noconnect-vector.mcv` (офлайн-карта). Проверенный путь — MSVC 2022 x86.

- mingw-w64 i686: `build-gui-mingw.bat` (нужен `i686-w64-mingw32-gcc` в `PATH`; BLE-мост в mingw-сборку не входит — линкуется `ble\ble_bridge_stub.c`, работают TCP/COM).
- BLE-мост собирается в `build-gui-msvc.bat` (`cl /c ... ble\ble_bridge.cpp`, линкуется с `ole32.lib oleaut32.lib`); WinRT-импортов и API-set'ов в PE нет, поэтому `noconnect.exe` по-прежнему стартует на Windows 7.
- Консольный эталон: `build-msvc.bat` или `build-mingw.bat` → `noconnect-console.exe`.

**Атлас эмодзи** (опционально; готовые `.bin` лежат в репозитории): `python dev\emoji\build_atlas.py`
(нужны `pillow` и `numpy`; качает Twemoji, emoji-test и CLDR в кэш temp). Подробности — в
[`dev/emoji/README.md`](../dev/emoji/README.md).

## Требования к исходникам

- `noconnect.c`, `hub_client.c`, `mc_hub.c`, `ble/ble_bridge.h`, `ble/ble_bridge.cpp` — только ASCII; русские строки в `\u`-эскейпах.
  Проверка: `python -c "b=open('noconnect.c','rb').read(); print(sum(1 for x in b if x>127))"`.
- MSVC `/W4` без предупреждений; статический CRT (`/MT`), подсистема `5.01`, только системные
  библиотеки Windows (`WS2_32`, `USER32`, `GDI32`, `COMCTL32`, `SHELL32`, `COMDLG32`, `ADVAPI32`,
  `WINMM`, `GDIPLUS`, `SHLWAPI`, `MSIMG32`, `WININET`, `WINHTTP`, `KERNEL32`).
- `.bat`-файлы — CP866.

## Проверки

В `dev/harness/` — проверки без выхода в эфир: мок-нода на `127.0.0.1:5099` или мёртвый адрес
`192.0.2.0/24`, копии клиента запускаются с `--allow-multi`. Основные:

```bat
python dev\harness\run_mock.py            :: протокол, UI, каналы (в т.ч. бюджет кадра)
python dev\harness\run_settings.py        :: окно настроек
python dev\harness\run_post.py            :: постинг из reader-потока под нагрузкой
python dev\harness\tr_audit.py            :: у каждой tr()-строки есть перевод
python dev\harness\lang_check.py          :: английский интерфейс и меню
python dev\harness\compat_probe.py        :: совместимость прошивок, возможности, мусорные кадры
python dev\harness\fw_checklist.py --port COM6 --reset --burst :: чек-лист реальной прошивки по COM (клиент закрыт)
python dev\harness\channel_budget_probe.py :: бюджет кадра канала и разрез UTF-8/эмодзи
python dev\harness\settings_ux_probe.py   :: сценарии настроек
python dev\harness\first_run_probe.py     :: первый запуск
python dev\harness\passive_signals_probe.py :: живая трасса, via в заголовках, окно отправленного
python dev\harness\hub_chans_probe.py     :: менеджер «Каналы узлов хаба»
python dev\harness\hub_aa_probe.py        :: режим хаба: узлы, время, синхронизация
python dev\harness\hub_chan_probe.py      :: raw-отправка каналов через хаб (mock)
python dev\harness\hub_send_probe.py      :: raw-отправка ЛС через хаб (mock)
python dev\harness\hub_ack_probe.py       :: подтверждение входящих ЛС (ACK, mock)
python dev\harness\hub_identity_probe.py  :: действие от имени главной ноды (hubid, mock)
python dev\harness\hub_resilience_probe.py :: устойчивость хаба: обрывы и failover
```

Протокольные тесты без GUI: `dev\harness\build-proto-test.bat` → `proto_test.exe` (1006 проверок).
`run_mock` иногда спотыкается на двух тайминговых проверках trace (`trace answer received`,
`trace shown in the chat`) — перед выводами о регрессии прогон повторяют.

## Релиз

Версия задаётся в `MC_APP_VERSION` (`noconnect.c`) и показывается в «О программе» и в проверке
обновлений. В релиз входят `noconnect.exe` (BLE-мост внутри), портативный
`NoConnect-<версия>-win32.zip` с README, `docs` и демо-картинками, и `SHA256SUMS.txt`.

## Лицензии

Код — MIT (`LICENSE`). Twemoji — CC-BY 4.0; подробности в [`THIRD-PARTY.md`](../THIRD-PARTY.md).
