<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/no-connect-logo-dark.png">
    <img src="docs/no-connect-logo.png" alt="No Connect" width="220">
  </picture>
</p>

<h1 align="center">No Connect</h1>

<p align="center">
  <b>A desktop client for the MeshCore network on Windows.</b><br>
  Channels, direct messages, rooms, the map and node management in one window.
</p>

<p align="center">
  English · <a href="README.md">Русский</a> · <a href="https://mitarsis.github.io/No-Connect/en/">Website</a>
</p>

<p align="center">
  <img alt="Status: beta" src="https://img.shields.io/badge/status-beta-yellow">
  <img alt="Version 0.2.4-beta" src="https://img.shields.io/badge/version-0.2.4--beta-blue">
  <img alt="Windows 7 SP1 and later" src="https://img.shields.io/badge/Windows-7%20SP1%2B-0078D6">
  <img alt="MIT License" src="https://img.shields.io/badge/license-MIT-green">
</p>

**No Connect** is a MeshCore client written in pure C against Win32. One `noconnect.exe` with no
installer, Electron, Qt or external runtime (static CRT). Runs on **Windows 7 SP1 and later (x86/x64)**
over Wi-Fi (TCP) and USB/COM; Bluetooth LE is Windows 10/11 only.

## How it works

A computer has no LoRa radio, so the client never transmits on its own. It connects to a
**companion node** — a MeshCore board running companion firmware — over USB/COM, Wi-Fi (TCP) or
Bluetooth LE. That node is your gateway to the air.

Everything else goes through its radio: **channels and direct messages** are sent into the mesh
through the companion node, while **rooms**, **repeaters**, sensors and other companion nodes are
separate boards in the MeshCore network. A room is not plugged into the PC: you log into it over the
air through the companion node's radio. Repeaters and rooms are managed remotely with commands over
the air (some room operations need the USB console of the room board itself).

```text
computer ── USB/COM · TCP · BLE ── companion node ── radio ── repeaters, rooms, other nodes
```

## Features

- **Hub: several nodes as one.** The built-in hub (**Settings → Hub**, `hubnodes=` in the ini)
  is a go-between inside the client: it connects to several companion nodes at once while the
  client sees them as one. Useful when one node is far away or drops out and together they hear
  more. The hub merges them into one:
  - shared contacts, channels and messages without duplicates; message headers show "via <node>";
  - TCP, COM and BLE in one list, automatic switch to another node when the primary goes down
    (failover), hub stats in Info;
  - the **Hub node channels** window: copy, move, delete and manually write channel slots on
    any node (overwrite asks for confirmation, duplicates are blocked);
  - optional hub features (off by default; enabled ones transmit on air): "Act as the main
    node (key in memory)", "ACK incoming DMs right away", "Send DMs via a suitable node",
    "Send channels via a node" — explained in plain words in `docs/HUB.md`.
  Details and limits are in [`docs/HUB.md`](docs/HUB.md).
- **Messaging.** Contact tree with folders and types; channels synced from the node plus the
  **MeshCoreTel (MeshKartel)** catalogue; hashtag channels, pinning, unread counters. DMs (direct
  messages) in separate windows or as **Chat beside** tabs; delivery acknowledgements (ACK) with
  up to five attempts, then a queue. Quotes and replies, `@` mentions, `Ctrl+F` search, input
  history, drafts.
- **Live path trace.** The route pictogram in the chat window and in Chat beside mode (and
  the Trace item in the contact menu) shows the packet's path as repeaters answer: each relay
  (hop) with its signal quality (relay SNR) and local SNR/RSSI; if the answer breaks, the hops
  already seen stay visible. SNR is reception quality, RSSI is signal strength. When the
  contact's route is unknown, the chat shows a hint to request it first. The trace only
  receives and parses radio RX-log frames (`0x88`); nothing is transmitted on air.
- **Via which node.** Every channel message header — incoming or your own — shows
  "via <node>": which hub node received or sent it (the own node's name in direct mode).
  The Sent to the channel window shows time, node, text and whether it went on air / came
  back as an echo, without debug numbers. Actions → View has a checkbox "Hide hops and
  "via" in channels" for those who do not want them.
- **Rooms.** A room is a separate server board with posts and password login (remembered per room);
  owner panel, access rights (ACL), over-the-air text commands (CLI). See [`docs/ROOM.md`](docs/ROOM.md).
- **Map and neighbours.** Offline Natural Earth 10m basemap (~10 MB) embedded in the exe: no tiles,
  API keys or network; three themes; markers, links, tooltips, RX/TX rings; a Neighbours tab (SNR,
  route, last heard). The map opens as a tab or a floating window.
- **Pictures in chat.** From a file or clipboard, uploaded to `meshpic.org` / `basepic.com` and sent
  as a link; incoming links to those hosts render inline. Arbitrary hosts from the air are never
  fetched.
- **Emoji and UI.** Colour Twemoji (3,838 sequences) with category and frequent palettes; font size
  per interface section (chat windows, channel log, cards, contacts list, channels list, left icon
  panel), five steps each; Russian and English switchable without restart; retro skin, tray and
  notifications.
- **Service.** First-run node discovery, auto-reconnect, a single program instance, contact/channel
  backups, history export/import, diagnostics and bug report, update check via GitHub Releases
  (no auto-install), seven settings tabs.

![No Connect main window demo](docs/demo-main.gif)

![No Connect channels demo](docs/demo-channels.gif)

![No Connect network map demo](docs/demo-map.gif)

## Download

Ready-to-run builds are in **[Releases](https://github.com/mitarsis/No-Connect/releases/latest)**:

- **`NoConnect-0.2.4-beta-win32.zip`** — the client, sample settings, README and `docs`;
- client only — `noconnect.exe`: Bluetooth LE is available on Windows 10/11.

No installation: unpack into any folder and run `noconnect.exe` (settings and data stay beside it).

## Quick start

1. Run `noconnect.exe`; on a clean profile the setup card finds nodes on the local network.
2. Set the node address in `noconnect.ini` (`host=`, `port=`) or **Settings → Link**; press
   **Connect**. For several nodes add them in **Settings → Hub** — with two nodes the client switches
   to the built-in hub automatically (the “Connect via hub” checkbox returns to a direct node).
3. BLE: `useble=1`, `bledev=MeshCore-XXXX`, `blepin=123456` — see [`docs/BLE.md`](docs/BLE.md).

- **One TCP client per node.** A new TCP connection replaces the old one: a phone and a PC will not
  hold Wi-Fi links to the same node at once.
- **For rooms, connect the companion node over USB/COM** (`usecom=1`, `com=COM8`): on some companion
  firmware builds the TCP server stops accepting connections after a session drop until reboot.

## Documentation

- [`docs/USAGE.md`](docs/USAGE.md) — glossary, UI, settings, hotkeys, data files.
- [`docs/HUB.md`](docs/HUB.md) — built-in hub: several nodes, failover, hub options (acting as the main node and raw modes), "Hub node channels", protocol and limits.
- [`docs/ROOM.md`](docs/ROOM.md) — rooms: login, owner panel, permissions, CLI.
- [`docs/REPEATER.md`](docs/REPEATER.md) — repeaters: card, actions, settings, radio, CLI.
- [`docs/BLE.md`](docs/BLE.md) — Bluetooth LE: requirements, setup, diagnostics.
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) — build and checks.
- [`THIRD-PARTY.md`](THIRD-PARTY.md) — Twemoji licence.

All docs except this README are in Russian; unfamiliar words (node, channel, hop, SNR, ACK,
raw, etc.) are explained in the glossary at the top of `docs/USAGE.md`.

## Compatibility and limitations

- **OS:** Windows 7 SP1, 8/8.1, 10, 11 (x86/x64). TCP and USB/COM everywhere; BLE only on Windows
  10/11 with a BLE 4.2+ adapter.
- **Companion node firmware:** MeshCore **companion** (e.g. `companion_radio`) — a board that works
  as the gateway to the air; firmware with protocol code 3 or newer (MeshCore 1.12+, tested on
  1.18.x). Stock repeater / room server / sensor are not supported as the main gateway — they are
  reachable only through the console over USB/COM. Model, firmware and protocol code are shown in
  About, Info and diagnostics; unsupported commands are marked and disabled.
- Writing radio or other node settings can take the node off the mesh — change deliberately and keep a
  backup. Changing Wi-Fi needs a password and a node reboot. On some boards the USB port is exposed
  only to the bootloader and console, so a companion node cannot be connected that way.
- Pictures are fetched automatically only from `meshpic.org` and `basepic.com`.
- Logs and diagnostics contain no message text; passwords and PINs are masked, the frame dump does
  not print secrets, a channel invite is logged without its key.
- Optionally the identity key and ini secrets (PINs, room passwords, channel keys) can be moved into
  an encrypted `noconnect-vault.dat`: **Help → Secret protection…** (DPAPI of the current Windows
  user plus an optional master password for moving the folder). Message history and old backups are
  not encrypted by it.
- Live DM delivery and room login were verified through a mock node (a virtual stand-in node); full
  verification needs a second real node. Early beta (0.2.x): UI and local file formats may change.
- Bug report: **Help → Report a problem** saves `noconnect-diagnostics.txt`, copies it to the clipboard
  and opens the GitHub new-issue page. After a crash a text `noconnect-crash-*.txt` is written next to
  the exe; the full minidump (it may contain message text and keys) is off by default and must be
  enabled with `crashdump=1` in the ini.

## Building

MSVC x86 build in one command from the “x86 Native Tools Command Prompt for VS” (or
`dev\harness\build-gui.bat`):

```bat
build-gui-msvc.bat
```

Bluetooth LE lives in the client (`ble/ble_bridge.cpp`). Protocol tests — `dev\harness\build-proto-test.bat`. Architecture,
source rules and the check list are in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) (Russian).

## Support

Collectible tokens on EVM networks: `0xf410F934d25D4Ee7b6c29Bc0281824cdeb08ee72`.

## License

MIT — see [`LICENSE`](LICENSE). Colour Twemoji — CC-BY 4.0, see [`THIRD-PARTY.md`](THIRD-PARTY.md).
