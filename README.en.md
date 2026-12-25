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
  English · <a href="README.md">Русский</a> · <a href="https://mitarsis.github.io/No-Connect/">Website (RU)</a>
</p>

<p align="center">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-orange">
  <img alt="Version 0.1.6-alpha" src="https://img.shields.io/badge/version-0.1.6--alpha-blue">
  <img alt="Windows 7 SP1 and later" src="https://img.shields.io/badge/Windows-7%20SP1%2B-0078D6">
  <img alt="MIT License" src="https://img.shields.io/badge/license-MIT-green">
</p>

**No Connect** is a lightweight desktop client for the MeshCore network on Windows, written
in pure C against the Win32 API. One `noconnect.exe`, no Electron, Qt or external runtime:
unpack and run. It works on **Windows 7 SP1 and later (x86/x64)** — Windows 7, 8/8.1, 10 and 11 — over Wi-Fi
(TCP) and USB/COM; Bluetooth LE is supported on Windows 10/11 only.

Inside is everything for everyday mesh use: channels and direct messages, rooms, contacts,
an offline network map, pictures right in the chat, and node management. If you have several
nodes, the **built-in hub** turns them into one.

- **Pure C and Win32, no ballast.** Static CRT, one exe, only Windows system libraries — no
  installer, frameworks or background services.
- **Retro interface.** Classic early-2000s skin: olive contact tree, soft gradients, 2 px
  bevels; icons, portraits, markers and the app mark are drawn in GDI code.
- **Several nodes, one radio picture.** The built-in hub merges what nodes in different
  places hear into one view: shared contacts, channels and messages without duplicates, a
  “via Node_B” label, automatic failover when the primary node goes down.
- **Callout: who hears me.** One zero-hop packet asks the repeaters in direct range who
  hears your node and at what SNR; answers are collected in a 10-second table, an unknown
  repeater can be added to contacts with one button, and responders get a ring on the map.
- **Pictures right in the chat.** Send from a file or clipboard and see incoming pictures
  inline in the conversation.
- **Channels from MeshCoreTel (MeshKartel) at once.** In Settings → Channels pick a city or
  region and the client pulls the MeshCoreTel channel catalogue with ready keys; tick the
  ones you need and add them to the node slots. The node's own channel list syncs
  automatically too.
- **Map with no downloads and no internet.** A lightweight world vector basemap (~10 MB) is
  embedded in the exe: no tiles, API keys or network requests — the map draws offline at once.
- **All your mesh in one window.** Channels, DMs, rooms, the map with neighbours, the node
  passport and settings; Russian and English UI, tray and notifications.

## Download

Ready-to-run builds are in **[Releases](https://github.com/mitarsis/No-Connect/releases/latest)**:

- **`NoConnect-0.1.6-alpha-win32.zip`** — everything you need: the client, the Bluetooth LE
  helper, sample settings and documentation;
- if you only need the client — `noconnect.exe`; for Bluetooth LE on Windows 10/11 put
  `noconnect-ble.exe` next to it.

No installation required: unpack the archive into any folder and run `noconnect.exe`.

![No Connect main window demo](docs/demo-main.gif)

## Features

### Connectivity and nodes

- **TCP (Wi-Fi), USB/COM and Bluetooth LE.** BLE uses the `noconnect-ble.exe` helper
  (Windows 10/11 and a BLE 4.2+ adapter); TCP and COM work on all supported Windows versions,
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
- **First-run assistant:** on a clean profile a setup card finds nodes on the local network,
  connects one or several through the hub and explains the next steps.
- **Bluetooth LE without surprises:** without `noconnect-ble.exe` next to the client the BLE
  transport cannot be selected and says why; `useble=1` in the ini is ignored.

### Contacts and messaging

![No Connect channels demo](docs/demo-channels.gif)

- **Contact tree** with folders and groups: Favourites, Known nodes (auto), contacts,
  repeaters, room servers, sensors; filter by name or key prefix.
- **Contact card:** portrait, name and type, key, last heard, path and hop count.
- **Channels:** the channel list syncs from the node automatically, and in hub mode the
  channels of all nodes are merged into one list. **MeshCoreTel (MeshKartel) catalogue:**
  Settings → Channels → “MeshCoreTel channels…” — pick a city, tick the channels with ready
  keys (hashtag channels and Public) and add them to the node. Send and receive messages,
  hashtag channels (`#name`), unread counter, pinning and silent mode.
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
- **Pictures right in the chat:** a picture from a file or clipboard is uploaded to
  `meshpic.org` or `basepic.com` (the host switches automatically on failure) and sent as a
  link; incoming links to those hosts are fetched automatically and shown as a picture right
  in the conversation, opening in the picture viewer on click. Arbitrary hosts from the air
  are never fetched.
- **Search with `Ctrl+F`** in the channel and across all chats.

### Map and neighbours

![No Connect network map demo](docs/demo-map.gif)

- **Map with no downloads and no internet:** the vector basemap (Natural Earth 10m:
  coastlines, rivers, roads, railways, city labels) is embedded in `noconnect.exe` —
  about 10 MB for the whole world; no online tiles, API keys or external files, just fast
  GDI rendering.
- **Network map** opens as a tab or a separate floating window.
- **Three themes** — Grey, Blue and Matrix; grid and cells.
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
- **Update check:** at startup the client quietly asks GitHub whether a newer version is
  out (can be turned off in Settings → Interface) and offers to open the download page;
  manually — Help → Check for updates. Nothing is downloaded or installed automatically.
- **Tray and notifications:** closing the window hides the client to the tray; sound or
  visual-only notifications, sound depends on the hop count.
- **Data and diagnostics:** contact and channel backups, restore, history export/import,
  bug report, frame dump, log folder.
- **Node passport in Info:** key, firmware, protocol version, connection, radio, contacts,
  channels, privacy, queue and hub statistics; the long card scrolls with wheel/keys.
- **Seven settings tabs:** Interface, Link, Node, Hub, Policies, Actions, Channels; known
  nodes are remembered for one-click switching, and the same node on two interfaces gets a
  warning while both links keep working.

## Quick start

1. Run `noconnect.exe`.
2. Set the node address in `noconnect.ini` (`host=`, `port=`) or in **Settings →
   Link**. The address is shown on the node or via `/cli get wifi.ip` in the console
   client.
3. Press **Connect**. For several nodes add them in **Settings → Hub** — as soon as the list
   has two nodes, the client switches to the built-in hub automatically. The “Connect via
   hub” checkbox at the bottom of the tab returns to a single direct node.

A node serves **one TCP client at a time**: a new connection replaces the previous one. For
reliable room operation USB/COM is recommended (`usecom=1`, `com=COM8`): on some firmware
builds the TCP server stops accepting connections after a session drop.

Bluetooth LE: `useble=1`, `bledev=MeshCore-XXXX`, `blepin=123456`. The client starts
`noconnect-ble.exe` and talks through it; see [`docs/BLE.md`](docs/BLE.md) (Russian).

## Built-in hub: several nodes as one

A node has one TCP client and one antenna: it hears only what is near it. No Connect removes
that limit: the client starts a built-in hub on `127.0.0.1:5098`, connects several nodes to
it and presents them as **one**. The nodes can sit at home, at a dacha, in a car or by a
window on another floor — their radio traffic adds up to one shared picture.

```text
    Node_B ─┐
    Node_A ─┼── built-in hub ── 127.0.0.1:5098 ── client
    Node_C ─┘
```

- **One network instead of switching between nodes.** Everything any node hears lands in
  one window and one feed.
- **Everything any node hears, without duplicates:** a message caught by a secondary node
  arrives once with a “via Node_B” label.
- **Shared contacts and channels:** the hub merges contact and channel lists even when nodes
  have different sets; a channel present on at least one node appears in the shared list.
- **Picks a live node by itself:** if the primary node goes down, the hub fails over to a
  spare and the client reconnects by itself; when the node returns, it is back in service.
- **Transports can be mixed:** TCP (Wi-Fi), USB/COM and Bluetooth LE in one hub.
- **Everything inside the client:** no separate process, service or server setup.
- **Hub statistics in Info:** how many messages went through the hub and how many were heard
  only by other nodes.

Configure it in **Settings → Hub**: address (`COM8`, `192.168.1.10` or
`192.168.1.10:5000`), name, primary node. The list is stored in `noconnect.ini`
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

- Windows 7 SP1 and later (x86/x64): Windows 7, 8/8.1, 10 and 11; TCP and USB/COM work on all
  supported systems. Bluetooth LE is Windows 10/11 only and needs a BLE 4.2+ adapter and the
  `noconnect-ble.exe` helper.
- **Node firmware:** requires MeshCore companion firmware (the `companion_radio` example),
  protocol code 3 or newer (firmware 1.12+); tested on 1.18.x. Stock repeater / room server /
  sensor firmware is not supported as the main node — those are reachable only through the
  console over USB/COM. Model, firmware version and protocol code are shown in About, on the
  Info tab and in diagnostics; on an incompatible firmware the client warns, keeps a status-bar
  mark and disables unsupported commands (custom variables, keys, radio, path hash size,
  auto-add, callout) instead of failing with silent timeouts. Bug report: Help → Report a
  problem saves `noconnect-diagnostics.txt`, copies it to the clipboard and opens the GitHub
  new-issue page.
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
