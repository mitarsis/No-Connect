<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/no-connect-logo-dark.png">
    <img src="docs/no-connect-logo.png" alt="No Connect" width="220">
  </picture>
</p>

<h1 align="center">No Connect</h1>

<p align="center">
  <b>A desktop client for the MeshCore network on Windows.</b><br>
  Channels, direct messages, rooms, contacts, map and node management in one window.
</p>

<p align="center">
  English · <a href="README.md">Русский</a>
</p>

<p align="center">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-orange">
  <img alt="Version 0.1.1-alpha" src="https://img.shields.io/badge/version-0.1.1--alpha-blue">
  <img alt="Windows 7 SP1 and later" src="https://img.shields.io/badge/Windows-7%20SP1%2B-0078D6">
  <img alt="MIT License" src="https://img.shields.io/badge/license-MIT-green">
</p>

**No Connect** is a desktop client for your MeshCore node: channel and direct messaging,
rooms, contacts and nodes, a network map with neighbours, and node settings. It works over
Wi-Fi (TCP), USB/COM and Bluetooth LE on Windows 7 SP1 x86 and Windows 10/11 x64.

If you have several nodes, the client brings their radio traffic together through its
**built-in hub** — shared contacts, channels and messages in one window, without switching
between connections.

- **All your mesh in one window** — channels, DMs, rooms, map and node panel.
- **Several nodes as one** — the built-in hub merges traffic from different locations.
- **Runs without installation** — unpack the archive and start it; Windows 7 SP1 x86 and
  Windows 10/11 x64, no external runtime dependencies.
- **Clear interface** — classic look, Russian and English UI, configurable notifications.

## Download

Ready-to-run builds are in **[Releases](https://github.com/mitarsis/No-Connect/releases/latest)**:

- **`NoConnect-0.1.1-alpha-win32.zip`** — everything you need: the client, the Bluetooth LE
  helper, sample settings and documentation;
- if you only need the client — `meshcore-gui.exe`; for Bluetooth LE on Windows 10+ put
  `meshcore-ble.exe` next to it.

No installation required: unpack the archive into any folder and run `meshcore-gui.exe`.

![No Connect main window](docs/screenshot-main.png)

## Features

### Connectivity and nodes

- **TCP (Wi-Fi), USB/COM and Bluetooth LE.** BLE uses the `meshcore-ble.exe` helper
  (Windows 10+ and a BLE 4.2+ adapter); TCP and COM work on all supported Windows versions,
  including Windows 7.
- **Automatic reconnection** without freezing the UI and **single instance**: a second copy
  cannot occupy the node's only TCP slot.
- **Built-in hub for several nodes.** The client starts a local hub on `127.0.0.1:5098`
  and merges what different nodes hear into one picture: shared contacts, channels and
  messages, a “via Node_B” label, automatic failover when the primary node goes down, and
  hub statistics in Info.
- **All nodes in one place:** Settings → **Hub** — node list with live state, add, edit,
  delete, make primary, scan the network for nodes and **Add all**.
- **Clear errors:** when an action fails, the reason appears in a notification, dialog or
  log line; unsent text stays in the input field.

### Contacts and messaging

![No Connect channels screen](docs/screenshot-channels.png)

- **Contact tree** with folders and groups: Favourites, Known nodes (auto), contacts,
  repeaters, room servers, sensors; filter by name or key prefix.
- **Contact card:** portrait, name and type, key, last heard, path and hop count.
- **Channels:** pick a node slot, send and receive messages, hashtag channels (`#name`),
  unread counter, pinning and silent mode.
- **Readable message log:** date separators, coloured nicknames and system lines, time,
  SNR and hops, `@` mentions, quotes and replies with jump to the original message, links,
  pictures, colour emoji and stickers.
- **Two-line reply composer:** the quote sits above the input, the cursor is already in the
  reply line, `↑`/`↓` browse input history.
- **Direct messages:** separate windows or **Chat beside** mode as tabs in the main window;
  each conversation keeps its own draft and unread counter. Delivery is tracked by ACK, up
  to five attempts, then the message waits in the queue.
- **Rooms:** password login (remembered per room), posts and history, room card, owner panel
  and over-the-air CLI. See [`docs/ROOM.md`](docs/ROOM.md) (Russian).
- **Pictures and search:** send from a file or clipboard, preview in the log; only
  `meshpic.org` and `basepic.com` links are fetched automatically; `Ctrl+F` searches the
  channel or all chats.

### Map and neighbours

![No Connect network map](docs/screenshot-map.png)

- **Network map** opens as a tab or a separate floating window.
- **Vector basemap:** coastlines, rivers, roads, railways, city labels, grid and cells;
  three themes — Grey, Blue and Matrix.
- **Nodes and links:** markers by type, your own position, link lines, hover tooltips,
  node selection synced with the contact and card. Without your own coordinates the map is
  centred on the densest cluster of points.
- **Controls:** drag, zoom with wheel and buttons, fit, theme menu, legend, RX/TX rings, node
  clock arrow and receive overload badge.
- **Neighbours:** a separate tab showing who is heard, SNR, route and last receive time.

### Interface and service

- **Colour Twemoji** embedded into the exe: palette by category and frequent, insertion into
  the input, dark outline for readability.
- **Font sizes** separately for chats and channels: five steps from small to huge.
- **Classic skin:** olive contact tree, list and log gradients, 2 px bevels; icons, portraits,
  markers and the app mark are drawn in code. The map is a dark tactical screen.
- **Two UI languages:** Russian and English, switchable without restart.
- **Tray and notifications:** closing the window hides the client to the tray; sound or
  visual-only notifications, sound depends on the hop count.
- **Data and diagnostics:** contact and channel backups, restore, history export/import,
  bug report, frame dump, log folder.
- **Node passport in Info:** key, firmware, protocol version, connection, radio, contacts,
  channels, privacy, queue and hub statistics; the long card scrolls with wheel/keys.

## Quick start

1. Run `meshcore-gui.exe`.
2. Set the node address in `meshcore-gui.ini` (`host=`, `port=`) or in **Settings →
   Connection**. The address is shown on the node or via `/cli get wifi.ip` in the console
   client.
3. Press **Connect**. For several nodes add them in **Settings → Hub** — as soon as the list
   has two nodes, the client switches to the built-in hub automatically. The “Connect via
   hub” checkbox at the bottom of the tab returns to a single direct node.

A node serves **one TCP client at a time**: a new connection replaces the previous one. For
reliable room operation USB/COM is recommended (`usecom=1`, `com=COM8`): on some firmware
builds the TCP server stops accepting connections after a session drop.

Bluetooth LE: `useble=1`, `bledev=MeshCore-XXXX`, `blepin=123456`. The client starts
`meshcore-ble.exe` and talks through it; see [`docs/BLE.md`](docs/BLE.md) (Russian).

## Built-in hub: several nodes as one

A node has one TCP client and hears only its own antenna. The client keeps several nodes
itself: it connects to `127.0.0.1:5098`, where the built-in hub merges everything any node
hears and presents them as **one**.

```text
    Node_B ─┐
    Node_A ─┼── built-in hub ── 127.0.0.1:5098 ── client
    Node_C ─┘
```

- **One window** instead of switching between nodes.
- **Everything any node hears, without duplicates:** a message heard by a secondary node is
  marked “via Node_B” in the log and chat line.
- **Merged contacts and channels** even when nodes have different lists.
- **Resilience:** if the primary node goes down, the hub fails over and the client
  reconnects by itself.
- **Hub statistics in Info:** how many messages went through the hub and how many were heard
  only by other nodes.

Configure it in **Settings → Hub**: address (`COM8`, `192.168.1.10` or
`192.168.1.10:5000`), name, primary node. The list is stored in `meshcore-gui.ini`
(`hubnodes=`) and applied immediately without restarting the client. Transports can be
mixed: TCP, COM and BLE.

## Documentation

- [`docs/USAGE.md`](docs/USAGE.md) — detailed guide: interface, hotkeys, settings and data
  files (Russian).
- [`docs/ROOM.md`](docs/ROOM.md) — rooms: login, owner panel, permissions and console (Russian).
- [`docs/NODE.md`](docs/NODE.md) — repeater management: card, actions, radio, CLI (Russian).
- [`docs/BLE.md`](docs/BLE.md) — Bluetooth LE: requirements, setup and helper (Russian).
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) — building from source and checks (Russian).
- [`THIRD-PARTY.md`](THIRD-PARTY.md) — Twemoji and Noto Emoji licences.

## Compatibility and limitations

- Windows 7 SP1 x86 and Windows 10/11 x64; Bluetooth LE requires Windows 10+ and the
  `meshcore-ble.exe` helper.
- A node serves one TCP client at a time; USB/COM is recommended for reliable room work.
- Writing radio or other node settings can take the node off the mesh — change them
  deliberately and keep a backup.
- USB companion support depends on the board: on some boards the USB port is available only
  to the bootloader and console.
- Changing Wi-Fi settings requires a password and a node reboot.
- Pictures are fetched automatically only from `meshpic.org` and `basepic.com`; arbitrary
  hosts from the air are never requested.
- The technical log and diagnostics never contain message text; passwords and PINs are
  masked, the frame dump does not print secret payloads, and a channel invite is logged
  without its key.
- Live DM delivery and room login are verified through a mock node: full verification needs
  a second node.

## For developers

The client builds with MSVC x86 in one command from the x86 Native Tools Command Prompt
for VS:

```bat
build-gui-msvc.bat
```

BLE helper: `ble\build-ble.bat`; protocol checks: `dev\harness\build-proto-test.bat`.
Details, architecture and the full check list are in
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) (Russian).

## Support

If No Connect is useful to you, you can support the author with collectible tokens on EVM
networks:

`0xf410F934d25D4Ee7b6c29Bc0281824cdeb08ee72`

## License

MIT — see [`LICENSE`](LICENSE). Use it, fork it, build it; a link to this repository is
welcome but not required.

Colour Twemoji — CC-BY 4.0, Noto Emoji font — OFL; see [`THIRD-PARTY.md`](THIRD-PARTY.md).
