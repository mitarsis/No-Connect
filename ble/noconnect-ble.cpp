// noconnect-ble: Bluetooth LE bridge for the MeshCore Windows client.
//
// The node exposes the Nordic UART Service (NUS):
//   6E400001-B5A3-F393-E0A9-E50E24DCCA9E  service
//   6E400002-...                          RX, the host writes one frame here
//   6E400003-...                          TX, the node notifies one frame per packet
//
// Over BLE a GATT write/notify carries exactly one protocol frame - there is no 0x3C
// length header, unlike USB and TCP. This helper speaks the 0x3C framing on a local
// TCP port, so the C client keeps its existing socket transport untouched.
//
// Usage:
//   noconnect-ble.exe --list
//   noconnect-ble.exe --connect <address|name> [--pin 123456] [--port 5099] [--probe]
//
// --probe connects, greets the node, prints the answer and exits: a hardware check
// without the GUI. The bridge mode prints one status line per event ("device ...",
// "listening <port>", "ble connected ... mtu=N"), which the GUI copies into its log.

#include <winsock2.h>
#include <windows.h>
#include <ws2tcpip.h>

#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Devices.Bluetooth.h>
#include <winrt/Windows.Devices.Bluetooth.Advertisement.h>
#include <winrt/Windows.Devices.Bluetooth.GenericAttributeProfile.h>
#include <winrt/Windows.Devices.Enumeration.h>
#include <winrt/Windows.Storage.Streams.h>

#include <atomic>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

using namespace winrt;
using namespace Windows::Devices::Bluetooth;
using namespace Windows::Devices::Bluetooth::Advertisement;
using namespace Windows::Devices::Bluetooth::GenericAttributeProfile;
using namespace Windows::Devices::Enumeration;
using namespace Windows::Storage::Streams;

static const wchar_t *SERVICE_UUID = L"6E400001-B5A3-F393-E0A9-E50E24DCCA9E";
static const wchar_t *RX_UUID = L"6E400002-B5A3-F393-E0A9-E50E24DCCA9E";
static const wchar_t *TX_UUID = L"6E400003-B5A3-F393-E0A9-E50E24DCCA9E";

static std::mutex g_out;
static bool g_verbose = false;
static bool g_all = false;      /* --all: print every advertiser, not just MeshCore */

/* One MeshCore frame is at most 176 bytes; the client never sends more. The local TCP
   side is trusted, but a stuck peer must not make the bridge buffer grow without bound. */
static const size_t MAX_TCP_FRAME = 176;
static const size_t MAX_TCP_BUF = 4096;
static const size_t INBOX_CAP = 256;

static void out(const char *fmt, ...)
{
    char line[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    std::lock_guard<std::mutex> lock(g_out);
    printf("%s\n", line);
    fflush(stdout);
}

static IBuffer buffer_from(const std::vector<uint8_t> &bytes)
{
    DataWriter w;
    w.WriteBytes(bytes);
    return w.DetachBuffer();
}

static guid make_guid(const wchar_t *s)
{
    GUID g{};
    wchar_t buf[64];
    /* CLSIDFromString wants the braced form; the UUIDs above are stored without it */
    swprintf(buf, 64, L"{%s}", s);
    CLSIDFromString(buf, &g);
    return *reinterpret_cast<guid *>(&g);
}

static std::string guid_text(const guid &g)
{
    wchar_t buf[64] = {0};
    StringFromGUID2(*reinterpret_cast<const GUID *>(&g), buf, 64);
    return to_string(std::wstring_view(buf));
}

struct found_device
{
    uint64_t address;
    std::wstring name;
    int rssi;
};

static std::vector<found_device> scan(int seconds)
{
    std::vector<found_device> found;
    std::mutex m;
    BluetoothLEAdvertisementWatcher watcher;
    watcher.ScanningMode(BluetoothLEScanningMode::Active);
    auto token = watcher.Received(
        [&](BluetoothLEAdvertisementWatcher const &, BluetoothLEAdvertisementReceivedEventArgs const &args) {
            std::wstring name = args.Advertisement().LocalName().c_str();
            if (g_all) {
                out("adv %012llX rssi=%d name='%s'",
                    (unsigned long long)args.BluetoothAddress(), (int)args.RawSignalStrengthInDBm(),
                    to_string(name).c_str());
            }
            if (name.empty()) return;
            if (!g_all && name.rfind(L"MeshCore", 0) != 0) return;
            std::lock_guard<std::mutex> lock(m);
            for (auto &d : found)
                if (d.address == args.BluetoothAddress()) return;
            found.push_back({args.BluetoothAddress(), name, (int)args.RawSignalStrengthInDBm()});
            out("device %s %012llX %d", to_string(name).c_str(),
                (unsigned long long)args.BluetoothAddress(), (int)args.RawSignalStrengthInDBm());
        });
    watcher.Start();
    Sleep((DWORD)seconds * 1000);
    watcher.Stop();
    if (g_all) out("watcher status=%d", (int)watcher.Status());
    (void)token;
    return found;
}

struct link
{
    BluetoothLEDevice device{nullptr};
    GattCharacteristic rx{nullptr}, tx{nullptr};
    GattSession session{nullptr};
    std::atomic<bool> alive{false};
    unsigned int ready_tick = 0;      /* events right after subscribing are our own connect */
    std::mutex m;
    std::condition_variable cv;
    std::deque<std::vector<uint8_t>> inbox;
    SOCKET peer = INVALID_SOCKET;
    std::mutex send_m;
    std::atomic<bool> peer_open{false};
};

// The NUS characteristics require an encrypted link with the node's static passkey, so the
// first connection needs a bond. Windows does that through custom pairing: the app supplies
// the PIN (the node shows it on its screen while nobody is connected).
static bool pair_with_pin(BluetoothLEDevice const &dev, const std::wstring &pin)
{
    try {
        auto pairing = dev.DeviceInformation().Pairing();
        if (pairing.IsPaired()) {
            out("pair: a bond already exists, dropping it to use the current PIN");
            try {
                pairing.UnpairAsync().get();
            } catch (hresult_error const &e) {
                out("pair: unpair failed 0x%08X", (unsigned)e.code());
            }
            Sleep(600);
        }
        auto custom = pairing.Custom();
        custom.PairingRequested(
            [pin](DeviceInformationCustomPairing const &, DevicePairingRequestedEventArgs const &args) {
                if (args.PairingKind() == DevicePairingKinds::ProvidePin)
                    args.Accept(pin);
                else
                    args.Accept();
            });
        auto res = custom.PairAsync(DevicePairingKinds::ProvidePin).get();
        out("pair: status=%d (0=paired, 1=already paired, 2=not paired, 3=failed, 4=denied)",
            (int)res.Status());
        return res.Status() == DevicePairingResultStatus::Paired ||
               res.Status() == DevicePairingResultStatus::AlreadyPaired;
    } catch (hresult_error const &e) {
        out("pair: failed 0x%08X", (unsigned)e.code());
        return false;
    }
}

static bool send_all(SOCKET s, const char *p, int n)
{
    while (n > 0) {
        int k = send(s, p, n, 0);
        if (k <= 0) return false;
        p += k;
        n -= k;
    }
    return true;
}

// One protocol frame from the node -> one framed packet on TCP: [0x3E][len lo][len hi].
static void push_to_client(link &ln, const std::vector<uint8_t> &frame)
{
    if (!ln.peer_open) return;
    if (frame.size() > MAX_TCP_FRAME) {
        out("ble: frame of %d bytes is over the %d-byte limit, dropped",
            (int)frame.size(), (int)MAX_TCP_FRAME);
        return;
    }
    unsigned char hdr[3];
    hdr[0] = 0x3E;
    hdr[1] = (unsigned char)(frame.size() & 0xFF);
    hdr[2] = (unsigned char)((frame.size() >> 8) & 0xFF);
    std::lock_guard<std::mutex> lock(ln.send_m);
    if (!send_all(ln.peer, (const char *)hdr, 3) ||
        (!frame.empty() && !send_all(ln.peer, (const char *)frame.data(), (int)frame.size())))
        ln.peer_open = false;
}

static bool open_link(link &ln, uint64_t address, const std::wstring &pin)
{
    ln.alive = false;
    ln.device = nullptr;
    ln.rx = nullptr;
    ln.tx = nullptr;

    GattDeviceServicesResult services{nullptr};
    GattDeviceService nus{nullptr};
    for (int attempt = 0; attempt < 4; attempt++) {
        ln.device = BluetoothLEDevice::FromBluetoothAddressAsync(address).get();
        if (!ln.device) {
            out("ble error: no device object for %012llX", (unsigned long long)address);
            return false;
        }
        nus = nullptr;
        try {
            /* no UUID filter: a filtered query on an uncached device is the call that
               returns "success" with an empty list on this stack */
            auto all = ln.device.GetGattServicesAsync(BluetoothCacheMode::Uncached).get();
            services = all;
            out("ble: services status=%d count=%d connection=%d",
                (int)all.Status(), (int)all.Services().Size(), (int)ln.device.ConnectionStatus());
            for (auto const &s : all.Services()) {
                if (g_verbose || s.Uuid() == make_guid(SERVICE_UUID))
                    out("  svc %s", guid_text(s.Uuid()).c_str());
                if (g_verbose)
                    out("     expect %s match=%d", guid_text(make_guid(SERVICE_UUID)).c_str(),
                        (int)(s.Uuid() == make_guid(SERVICE_UUID)));
                if (s.Uuid() == make_guid(SERVICE_UUID)) nus = s;
            }
        } catch (hresult_error const &e) {
            out("ble: service discovery threw 0x%08X", (unsigned)e.code());
            services = nullptr;
        }
        if (nus) break;

        /* One empty discovery can be a slow start; a bond that still works must not be
           thrown away because of it. Only the second miss leads to pairing. */
        if (attempt == 0) {
            out("ble: no services on the first look (status %d), checking again",
                services ? (int)services.Status() : -1);
            Sleep(900);
            ln.device = nullptr;
            continue;
        }

        /* An unpaired node answers with an empty list (or an error): the link has to be
           encrypted before the NUS shows up. */
        out("ble: NUS is not visible yet (status %d), pairing with the node's PIN",
            services ? (int)services.Status() : -1);
        if (pin.empty() || pin == L"0") {
            out("ble error: no PIN given; the node shows it as Pin:NNNNNN on its screen");
            return false;
        }
        if (!pair_with_pin(ln.device, pin)) {
            out("ble error: pairing failed; check the PIN on the node's screen");
            return false;
        }
        Sleep(1500);
        ln.device = nullptr;         /* a fresh object sees the new bond */
    }
    if (!nus) {
        out("ble error: NUS service not found (status %d); turn the node's Bluetooth on",
            services ? (int)services.Status() : -1);
        return false;
    }
    /* Some firmware exposes the NUS service before a bond exists, but its characteristics
       are encrypted/MITM: the first write then fails with ProtocolError (status 2). Pair
       with the PIN whenever Windows has no bond for this address, then re-read the
       services from a fresh device object. */
    try {
        auto pairing = ln.device.DeviceInformation().Pairing();
        if (!pairing.IsPaired()) {
            out("ble: no bond yet, pairing with the node's PIN");
            if (pin.empty() || pin == L"0") {
                out("ble error: no PIN given; the node shows it as Pin:NNNNNN on its screen");
                return false;
            }
            if (!pair_with_pin(ln.device, pin)) {
                out("ble error: pairing failed; check the PIN on the node's screen");
                return false;
            }
            Sleep(1500);
            ln.device = BluetoothLEDevice::FromBluetoothAddressAsync(address).get();
            if (!ln.device) {
                out("ble error: no device object after pairing");
                return false;
            }
            auto again = ln.device.GetGattServicesAsync(BluetoothCacheMode::Uncached).get();
            nus = nullptr;
            for (auto const &s : again.Services()) {
                if (s.Uuid() == make_guid(SERVICE_UUID)) nus = s;
            }
            if (!nus) {
                out("ble error: NUS service not found after pairing (status %d)",
                    (int)again.Status());
                return false;
            }
        }
    } catch (hresult_error const &e) {
        out("ble: pairing check failed 0x%08X", (unsigned)e.code());
    }
    auto service = nus;
    auto chars = service.GetCharacteristicsAsync(BluetoothCacheMode::Uncached).get();
    for (auto const &c : chars.Characteristics()) {
        if (c.Uuid() == make_guid(RX_UUID)) ln.rx = c;
        if (c.Uuid() == make_guid(TX_UUID)) ln.tx = c;
    }
    if (!ln.rx || !ln.tx) {
        out("ble error: RX/TX characteristics missing");
        return false;
    }

    try {
        ln.session = GattSession::FromDeviceIdAsync(ln.device.BluetoothDeviceId()).get();
        ln.session.MaintainConnection(true);
    } catch (...) {
    }

    auto status = ln.tx.WriteClientCharacteristicConfigurationDescriptorAsync(
                      GattClientCharacteristicConfigurationDescriptorValue::Notify).get();
    if (status != GattCommunicationStatus::Success) {
        out("ble error: cannot subscribe to TX (status %d)", (int)status);
        return false;
    }
    ln.tx.ValueChanged([&ln](GattCharacteristic const &, GattValueChangedEventArgs const &args) {
        auto reader = DataReader::FromBuffer(args.CharacteristicValue());
        std::vector<uint8_t> b(reader.UnconsumedBufferLength());
        if (!b.empty()) reader.ReadBytes(b);
        if (g_verbose) out("rx frame %d bytes", (int)b.size());
        {
            std::lock_guard<std::mutex> lock(ln.m);
            /* decide once while holding the link lock: either queue for the attach window,
               or send now; never both (the attach flush would duplicate it) */
            if (!ln.peer_open) {
                if (g_verbose) out("rx frame %d bytes (queued)", (int)b.size());
                if (ln.inbox.size() >= INBOX_CAP) {
                    ln.inbox.pop_front();
                    if (g_verbose) out("ble: inbox full, oldest frame dropped");
                }
                ln.inbox.push_back(b);
                ln.cv.notify_all();
                return;
            }
            push_to_client(ln, b);
        }
    });

    uint16_t mtu = 0;
    try {
        mtu = ln.session ? ln.session.MaxPduSize() : 0;
    } catch (...) {
    }
    /* A rebooted node loses the CCCD subscription while Windows may keep the BLE link:
       any later status change means the link has to be rebuilt and re-subscribed. */
    ln.ready_tick = GetTickCount();
    ln.device.ConnectionStatusChanged([&ln](BluetoothLEDevice const &, auto const &) {
        if (GetTickCount() - ln.ready_tick < 2500) return;   /* our own connect */
        out("ble: link status changed (connected=%d), relinking",
            (int)(ln.device.ConnectionStatus() == BluetoothConnectionStatus::Connected));
        ln.alive = false;
    });
    ln.alive = true;
    out("ble connected %s %012llX mtu=%u", to_string(ln.device.Name()).c_str(),
        (unsigned long long)address, (unsigned)mtu);
    (void)pin;
    return true;
}

// Write one protocol frame to the node (no length header over BLE).
static bool write_frame(link &ln, const std::vector<uint8_t> &frame)
{
    if (!ln.alive) return false;
    try {
        auto res = ln.rx.WriteValueWithResultAsync(
                       buffer_from(frame), GattWriteOption::WriteWithResponse).get();
        if (res.Status() != GattCommunicationStatus::Success) {
            out("ble error: write status %d", (int)res.Status());
            ln.alive = false;
            return false;
        }
        if (g_verbose) out("tx frame %d bytes", (int)frame.size());
        return true;
    } catch (hresult_error const &e) {
        out("ble error: write threw 0x%08X", (unsigned)e.code());
        ln.alive = false;
        return false;
    }
}

/* 1 = a frame was extracted, 0 = need more bytes, -1 = the stream cannot be trusted. */
static int tcp_frame(std::vector<uint8_t> &buf, std::vector<uint8_t> &frame)
{
    // [0x3C][len lo][len hi][payload]
    for (size_t i = 0; i + 3 <= buf.size(); i++) {
        if (buf[i] != 0x3C) continue;
        size_t len = buf[i + 1] | ((size_t)buf[i + 2] << 8);
        if (len > MAX_TCP_FRAME) return -1;
        if (i + 3 + len > buf.size()) return 0;
        frame.assign(buf.begin() + i + 3, buf.begin() + i + 3 + len);
        buf.erase(buf.begin(), buf.begin() + i + 3 + len);
        return 1;
    }
    return 0;
}

static void tcp_reader(link &ln, SOCKET s)
{
    std::vector<uint8_t> buf;
    char tmp[4096];
    for (;;) {
        int n = recv(s, tmp, sizeof(tmp), 0);
        if (n <= 0) break;
        buf.insert(buf.end(), tmp, tmp + n);
        if (buf.size() > MAX_TCP_BUF) {
            out("tcp: %d bytes without a complete frame, closing", (int)buf.size());
            break;
        }
        std::vector<uint8_t> frame;
        bool fatal = false;
        for (;;) {
            int got = tcp_frame(buf, frame);
            if (got == 0) break;
            if (got < 0) {
                out("tcp: frame length over %d bytes, closing", (int)MAX_TCP_FRAME);
                fatal = true;
                break;
            }
            if (!write_frame(ln, frame)) out("ble: frame dropped (%d bytes)", (int)frame.size());
        }
        if (fatal) break;
    }
    ln.peer_open = false;
    out("tcp: client disconnected");
}

static uint64_t parse_address(const std::wstring &s)
{
    std::string hex;
    for (wchar_t c : s)
        if (iswxdigit(c)) hex.push_back((char)c);
    if (hex.size() < 12) return 0;
    return strtoull(hex.c_str(), nullptr, 16);
}

int main(int argc, char **argv)
{
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
    init_apartment(apartment_type::multi_threaded);
    setvbuf(stdout, nullptr, _IONBF, 0);

    std::wstring target, pin = L"123456";
    int port = 5099;
    bool probe = false, list = false;

    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--list") list = true;
        else if (a == "--all") g_all = true;
        else if (a == "--probe") probe = true;
        else if (a == "--verbose") g_verbose = true;
        else if (a == "--connect" && i + 1 < argc) target = to_hstring(argv[++i]).c_str();
        else if (a == "--pin" && i + 1 < argc) pin = to_hstring(argv[++i]).c_str();
        else if (a == "--port" && i + 1 < argc) port = atoi(argv[++i]);
    }

    if (list || target.empty()) {
        auto devices = scan(7);
        out("scan done: %d MeshCore device(s)", (int)devices.size());
        return devices.empty() ? 2 : 0;
    }

    /* Bind only after the BLE link is up: otherwise the client sees a TCP "link" while
       the node is not there yet and reports a connection that does not exist. */
    uint64_t address = parse_address(target);
    if (address == 0) {
        for (auto &d : scan(9))
            if (d.name == target) { address = d.address; break; }
    }
    if (address == 0) {
        out("ble error: device '%s' not found; run --list", to_string(target).c_str());
        return 3;
    }

    link ln;

    if (probe) {
        if (!open_link(ln, address, pin)) return 4;
        std::vector<uint8_t> start = {0x01, 0x03, 0, 0, 0, 0, 0, 0, 'm', 'c', 'c', 'l', 'i'};
        write_frame(ln, start);
        write_frame(ln, {0x16, 0x04});
        for (int i = 0; i < 40; i++) {
            std::vector<uint8_t> f;
            {
                std::unique_lock<std::mutex> lock(ln.m);
                if (!ln.inbox.empty()) {
                    f = ln.inbox.front();
                    ln.inbox.pop_front();
                }
            }
            if (f.empty()) { Sleep(250); continue; }
            char line[512];
            size_t n = 0;
            n += snprintf(line + n, sizeof(line) - n, "frame[%d] %02X:", (int)f.size(), f[0]);
            for (size_t k = 0; k < f.size() && n + 4 < sizeof(line); k++)
                n += snprintf(line + n, sizeof(line) - n, " %02X", f[k]);
            out("%s", line);
        }
        return 0;
    }

    // ---- bridge mode: the radio link first, then the local port ----
    if (!open_link(ln, address, pin)) {
        out("ble: cannot connect; the client stays without a link");
        return 8;
    }

    SOCKET srv = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (srv == INVALID_SOCKET) { out("error: socket() failed"); return 5; }
    {
        int yes = 1;
        setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, (const char *)&yes, sizeof(yes));
        sockaddr_in sa{};
        sa.sin_family = AF_INET;
        sa.sin_port = htons((unsigned short)port);
        inet_pton(AF_INET, "127.0.0.1", &sa.sin_addr);
        if (bind(srv, (sockaddr *)&sa, sizeof(sa)) != 0) {
            out("error: cannot bind 127.0.0.1:%d (err=%d)", port, WSAGetLastError());
            return 6;
        }
        listen(srv, 1);
    }
    out("listening %d", port);

    SOCKET peer = accept(srv, nullptr, nullptr);
    if (peer == INVALID_SOCKET) { out("error: accept failed"); return 7; }
    out("tcp: client connected");
    {   /* attach and drain under the same link lock the notification handler uses: a frame
           queued just before the attach is sent once, and new frames go straight out */
        std::lock_guard<std::mutex> lock(ln.m);
        ln.peer = peer;
        ln.peer_open = true;
        while (!ln.inbox.empty()) {
            push_to_client(ln, ln.inbox.front());
            ln.inbox.pop_front();
        }
    }

    // notify handler pushes into the TCP socket directly; the inbox is only for --probe
    std::thread reader(tcp_reader, std::ref(ln), peer);

    for (;;) {
        if (!ln.peer_open) break;
        if (!ln.alive) {
            out("ble: link lost, reconnecting");
            Sleep(2000);
            if (!open_link(ln, address, pin)) { Sleep(2000); continue; }
        }
        Sleep(500);
    }

    ln.alive = false;
    ln.peer_open = false;
    shutdown(peer, SD_BOTH);
    closesocket(peer);
    closesocket(srv);
    if (reader.joinable()) reader.join();
    out("bye");
    return 0;
}
