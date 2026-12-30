// Bluetooth LE bridge for the MeshCore Windows client.
//
// The node exposes the Nordic UART Service (NUS):
//   6E400001-B5A3-F393-E0A9-E50E24DCCA9E  service
//   6E400002-...                          RX, the host writes one frame here
//   6E400003-...                          TX, the node notifies one frame per packet
//
// Over BLE a GATT write/notify carries exactly one protocol frame - there is no 0x3C
// length header, unlike USB and TCP. This bridge speaks the 0x3C framing on a local
// TCP port, so the C client keeps its existing socket transport untouched.
//
// The bridge runs inside noconnect.exe. Windows Runtime is loaded lazily (the two
// Ro* imports go through combase.dll at runtime), so the exe has no WinRT imports
// and still starts on Windows 7; ble_bridge_supported() is 0 there.

#include "ble_bridge.h"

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
#include <cwchar>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <cwctype>
#include <deque>
#include <exception>
#include <memory>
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

/* One MeshCore frame is at most 176 bytes; the client never sends more. The local TCP
   side is trusted, but a stuck peer must not make the bridge buffer grow without bound. */
static const size_t MAX_TCP_FRAME = 176;
static const size_t MAX_TCP_BUF = 4096;
static const size_t INBOX_CAP = 256;

/* ---------- Windows Runtime: lazy imports (Windows 7 safe) ----------
   C++/WinRT names these two imports through alternatename; our definitions resolve
   them from combase.dll on first use. On Windows 7 combase has no Ro* exports, but
   the bridge is never called there (ble_bridge_supported() is 0). */

static INIT_ONCE g_combase_once = INIT_ONCE_STATIC_INIT;
static HMODULE g_combase = NULL;

static BOOL CALLBACK combase_once(PINIT_ONCE, PVOID, PVOID *)
{
    g_combase = LoadLibraryW(L"combase.dll");
    return TRUE;
}

static void *combase_proc(const char *name)
{
    InitOnceExecuteOnce(&g_combase_once, combase_once, NULL, NULL);
    if (!g_combase) return NULL;
    return (void *)GetProcAddress(g_combase, name);
}

extern "C" int32_t __stdcall RoGetActivationFactory(void *classId, winrt::guid const &iid, void **factory) noexcept
{
    typedef int32_t(__stdcall *fn_t)(void *, winrt::guid const &, void **);
    fn_t fn = (fn_t)combase_proc("RoGetActivationFactory");
    if (!fn) {
        if (factory) *factory = NULL;
        return (int32_t)0x80004005L;   /* E_FAIL */
    }
    return fn(classId, iid, factory);
}

extern "C" int32_t __stdcall RoOriginateLanguageException(int32_t error, void *message, void *exception) noexcept
{
    typedef int32_t(__stdcall *fn_t)(int32_t, void *, void *);
    fn_t fn = (fn_t)combase_proc("RoOriginateLanguageException");
    if (!fn) return error;
    return fn(error, message, exception);
}

/* ---------- status lines ---------- */

struct log_sink
{
    std::mutex m;
    std::mutex cb_m;
    ble_bridge_log_fn fn = nullptr;
    void *ctx = nullptr;
    std::deque<std::string> queue;
};

#define LOG_QUEUE_MAX 512
static void log_line(log_sink *sink, const char *fmt, ...) noexcept
{
    char line[1024];
    va_list ap;
    if (!sink) return;
    try {
        va_start(ap, fmt);
        vsnprintf(line, sizeof(line), fmt, ap);
        va_end(ap);
        line[sizeof(line) - 1] = 0;
        if (sink->fn) {
            std::lock_guard<std::mutex> cb(sink->cb_m);
            sink->fn(line, sink->ctx);
            return;
        }
        {
            std::lock_guard<std::mutex> lock(sink->m);
            while (sink->queue.size() >= LOG_QUEUE_MAX) sink->queue.pop_front();
            sink->queue.push_back(std::string(line));
        }
    } catch (...) {
        /* logging must never unwind into WinRT callbacks or the C ABI */
    }
}

struct bridge
{
    log_sink sink;
    std::wstring target;
    std::wstring pin;
    int port = 5099;
    std::atomic<int> bound_port{0};
    std::atomic<bool> running{false};
    std::atomic<bool> stopping{false};
    HANDLE stop_ev = NULL;
    std::atomic<SOCKET> srv{INVALID_SOCKET};
    std::atomic<SOCKET> peer{INVALID_SOCKET};
    std::thread worker;

    ~bridge()
    {
        if (stop_ev) CloseHandle(stop_ev);
    }
};

static void close_sock(std::atomic<SOCKET> &slot)
{
    SOCKET s = slot.exchange(INVALID_SOCKET);
    if (s != INVALID_SOCKET) {
        shutdown(s, SD_BOTH);
        closesocket(s);
    }
}

static bool wait_stop(bridge *b, DWORD ms)
{
    if (!b) return false;
    if (b->stopping.load()) return true;
    return WaitForSingleObject(b->stop_ev, ms) == WAIT_OBJECT_0;
}

/* ---------- OS gate ---------- */

extern "C" int ble_bridge_supported(void)
{
    typedef struct { unsigned long size, major, minor, build, platform; wchar_t csd[128]; } os_version;
    typedef LONG (WINAPI *rtl_get_version_fn)(os_version *);
    HMODULE nt = GetModuleHandleW(L"ntdll.dll");
    rtl_get_version_fn rtl = nt ? (rtl_get_version_fn)(void *)GetProcAddress(nt, "RtlGetVersion") : NULL;
    if (!rtl) return 0;
    {
        os_version vi;
        memset(&vi, 0, sizeof(vi));
        vi.size = sizeof(vi);
        if (rtl(&vi) == 0 && vi.major >= 10) return 1;
    }
    return 0;
}

/* ---------- WinRT helpers ---------- */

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

static std::wstring utf8_to_w(const char *s)
{
    int n;
    UINT cp = CP_UTF8;
    if (!s || !*s) return std::wstring();
    n = MultiByteToWideChar(cp, 0, s, -1, NULL, 0);
    if (n <= 0) {
        cp = CP_ACP;
        n = MultiByteToWideChar(cp, 0, s, -1, NULL, 0);
    }
    if (n <= 0) return std::wstring();
    {
        std::wstring out((size_t)(n - 1), L'\0');
        if (n > 1) MultiByteToWideChar(cp, 0, s, -1, &out[0], n);
        return out;
    }
}

static uint64_t parse_address(const std::wstring &s)
{
    /* only a real 12-hex-digit address is an address: a device name such as
       "Offband-MC-23B24C96" also contains hex letters and used to be misread as one */
    std::string hex;
    for (wchar_t c : s) {
        if (c == L':' || c == L'-' || c == L' ') continue;
        if (!iswxdigit(c)) return 0;
        hex.push_back((char)c);
    }
    if (hex.size() != 12) return 0;
    return strtoull(hex.c_str(), nullptr, 16);
}

/* ---------- scan ---------- */

struct found_device
{
    uint64_t address = 0;
    std::wstring name;
    int rssi = 0;
};

struct scan_state
{
    std::mutex m;
    log_sink *sink = nullptr;
    std::vector<found_device> found;
};

/* Companion nodes from different firmware families advertise under their own
   prefixes: MeshCore (official/CAIRN/MESHINFO), Offband-MC-..., ZephCore, ... */
static bool companion_name(const std::wstring &name)
{
    static const wchar_t *prefixes[] = { L"MeshCore", L"Offband", L"ZephCore", L"CAIRN", L"MESHINFO" };
    for (size_t i = 0; i < sizeof(prefixes) / sizeof(prefixes[0]); i++) {
        size_t n = wcslen(prefixes[i]);
        if (name.size() >= n && _wcsnicmp(name.c_str(), prefixes[i], n) == 0) return true;
    }
    return false;
}

static std::vector<found_device> scan(int seconds, log_sink *sink, bridge *b, bool all)
{
    auto st = std::make_shared<scan_state>();
    BluetoothLEAdvertisementWatcher watcher{nullptr};
    st->sink = sink;
    try {
        watcher = BluetoothLEAdvertisementWatcher();
        watcher.ScanningMode(BluetoothLEScanningMode::Active);
        auto token = watcher.Received(
            [st, all](BluetoothLEAdvertisementWatcher const &, BluetoothLEAdvertisementReceivedEventArgs const &args) {
                try {
                    std::wstring name = args.Advertisement().LocalName().c_str();
                    std::string sname = to_string(name);
                    int rssi = (int)args.RawSignalStrengthInDBm();
                    if (all) {
                        std::lock_guard<std::mutex> lock(st->m);
                        if (st->sink)
                            log_line(st->sink, "adv %012llX rssi=%d name='%s'",
                                (unsigned long long)args.BluetoothAddress(), rssi, sname.c_str());
                    }
                    if (name.empty()) return;
                    if (!all && !companion_name(name)) return;
                    std::lock_guard<std::mutex> lock(st->m);
                    if (!st->sink) return;
                    for (auto &d : st->found)
                        if (d.address == args.BluetoothAddress()) return;
                    st->found.push_back({args.BluetoothAddress(), name, rssi});
                    log_line(st->sink, "device %s %012llX %d", sname.c_str(),
                        (unsigned long long)args.BluetoothAddress(), rssi);
                } catch (...) {
                }
            });
        watcher.Start();
        if (b) {
            for (int i = 0; i < seconds * 10 && !b->stopping.load(); i++)
                wait_stop(b, 100);
        } else {
            Sleep((DWORD)seconds * 1000);
        }
        watcher.Stop();
        watcher.Received(token);
    } catch (hresult_error const &e) {
        log_line(sink, "ble error: scan failed 0x%08X", (unsigned)e.code());
    } catch (...) {
        log_line(sink, "ble error: scan failed");
    }
    if (all) log_line(sink, "watcher status=%d", (int)watcher.Status());
    std::vector<found_device> out;
    {
        std::lock_guard<std::mutex> lock(st->m);
        st->sink = nullptr;      /* late callbacks may still hold st; they must not touch sink */
        out = st->found;
    }
    return out;
}

/* ---------- link ---------- */

struct link : std::enable_shared_from_this<link>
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
    std::mutex rx_m;
    std::atomic<bool> peer_open{false};
    winrt::event_token tx_tok{};
    winrt::event_token conn_tok{};
    bool tx_tok_ok = false, conn_tok_ok = false;
    log_sink *log = nullptr;
    bridge *owner = nullptr;
};

static void link_unsubscribe(link &ln)
{
    try { if (ln.tx_tok_ok && ln.tx) ln.tx.ValueChanged(ln.tx_tok); } catch (...) {}
    try { if (ln.conn_tok_ok && ln.device) ln.device.ConnectionStatusChanged(ln.conn_tok); } catch (...) {}
    ln.tx_tok_ok = false;
    ln.conn_tok_ok = false;
}

// The NUS characteristics require an encrypted link with the node's static passkey, so the
// first connection needs a bond. Windows does that through custom pairing: the app supplies
// the PIN (the node shows it on its screen while nobody is connected).
static bool pair_with_pin(BluetoothLEDevice const &dev, const std::wstring &pin,
                          log_sink *log, bridge *b)
{
    try {
        auto pairing = dev.DeviceInformation().Pairing();
        if (pairing.IsPaired()) {
            log_line(log, "pair: a bond already exists, dropping it to use the current PIN");
            try {
                auto op = pairing.UnpairAsync();
                op.get();
            } catch (hresult_error const &e) {
                log_line(log, "pair: unpair failed 0x%08X", (unsigned)e.code());
            }
            if (wait_stop(b, 600)) return false;
        }
        auto custom = pairing.Custom();
        custom.PairingRequested(
            [pin](DeviceInformationCustomPairing const &, DevicePairingRequestedEventArgs const &args) {
                if (args.PairingKind() == DevicePairingKinds::ProvidePin)
                    args.Accept(pin);
                else
                    args.Accept();
            });
        auto op = custom.PairAsync(DevicePairingKinds::ProvidePin);
        auto res = op.get();
        log_line(log, "pair: status=%d (0=paired, 1=already paired, 2=not paired, 3=failed, 4=denied)",
            (int)res.Status());
        return res.Status() == DevicePairingResultStatus::Paired ||
               res.Status() == DevicePairingResultStatus::AlreadyPaired;
    } catch (hresult_error const &e) {
        log_line(log, "pair: failed 0x%08X", (unsigned)e.code());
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
    if (!ln.peer_open.load()) return;
    if (frame.size() > MAX_TCP_FRAME) {
        log_line(ln.log, "ble: frame of %d bytes is over the %d-byte limit, dropped",
            (int)frame.size(), (int)MAX_TCP_FRAME);
        return;
    }
    unsigned char hdr[3];
    hdr[0] = 0x3E;
    hdr[1] = (unsigned char)(frame.size() & 0xFF);
    hdr[2] = (unsigned char)((frame.size() >> 8) & 0xFF);
    std::lock_guard<std::mutex> lock(ln.send_m);
    if (!ln.peer_open.load()) return;
    if (!send_all(ln.peer, (const char *)hdr, 3) ||
        (!frame.empty() && !send_all(ln.peer, (const char *)frame.data(), (int)frame.size())))
        ln.peer_open.store(false);
}

static bool open_link(link &ln, uint64_t address, const std::wstring &pin, log_sink *log, bridge *b)
{
    link_unsubscribe(ln);
    ln.alive.store(false);
    ln.device = nullptr;
    {
        std::lock_guard<std::mutex> rxl(ln.rx_m);
        ln.rx = nullptr;
        ln.tx = nullptr;
    }
    ln.log = log;
    ln.owner = b;

    GattDeviceServicesResult services{nullptr};
    GattDeviceService nus{nullptr};
    for (int attempt = 0; attempt < 4; attempt++) {
        if (b->stopping.load()) return false;
        ln.device = BluetoothLEDevice::FromBluetoothAddressAsync(address).get();
        if (b->stopping.load()) { ln.device = nullptr; return false; }
        if (!ln.device) {
            log_line(log, "ble error: no device object for %012llX", (unsigned long long)address);
            return false;
        }
        nus = nullptr;
        try {
            /* no UUID filter: a filtered query on an uncached device is the call that
               returns "success" with an empty list on this stack */
            auto all = ln.device.GetGattServicesAsync(BluetoothCacheMode::Uncached).get();
            services = all;
            log_line(log, "ble: services status=%d count=%d connection=%d",
                (int)all.Status(), (int)all.Services().Size(), (int)ln.device.ConnectionStatus());
            for (auto const &s : all.Services()) {
                if (s.Uuid() == make_guid(SERVICE_UUID))
                    log_line(log, "  svc %s", guid_text(s.Uuid()).c_str());
                if (s.Uuid() == make_guid(SERVICE_UUID)) nus = s;
            }
        } catch (hresult_error const &e) {
            log_line(log, "ble: service discovery threw 0x%08X", (unsigned)e.code());
            services = nullptr;
        }
        if (b->stopping.load()) { ln.device = nullptr; return false; }
        if (nus) break;

        /* One empty discovery can be a slow start; a bond that still works must not be
           thrown away because of it. Only the second miss leads to pairing. */
        if (attempt == 0) {
            log_line(log, "ble: no services on the first look (status %d), checking again",
                services ? (int)services.Status() : -1);
            if (wait_stop(b, 900)) return false;
            ln.device = nullptr;
            continue;
        }

        /* An unpaired node answers with an empty list (or an error): the link has to be
           encrypted before the NUS shows up. */
        log_line(log, "ble: NUS is not visible yet (status %d), pairing with the node's PIN",
            services ? (int)services.Status() : -1);
        if (pin.empty() || pin == L"0") {
            log_line(log, "ble error: no PIN given; the node shows it as Pin:NNNNNN on its screen");
            return false;
        }
        if (!pair_with_pin(ln.device, pin, log, b)) {
            if (b->stopping.load()) return false;
            log_line(log, "ble error: pairing failed; check the PIN on the node's screen");
            return false;
        }
        if (wait_stop(b, 1500)) return false;
        ln.device = nullptr;         /* a fresh object sees the new bond */
    }
    if (!nus) {
        log_line(log, "ble error: NUS service not found (status %d); turn the node's Bluetooth on",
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
            log_line(log, "ble: no bond yet, pairing with the node's PIN");
            if (pin.empty() || pin == L"0") {
                log_line(log, "ble error: no PIN given; the node shows it as Pin:NNNNNN on its screen");
                return false;
            }
            if (!pair_with_pin(ln.device, pin, log, b)) {
                if (b->stopping.load()) return false;
                log_line(log, "ble error: pairing failed; check the PIN on the node's screen");
                return false;
            }
            if (wait_stop(b, 1500)) return false;
            ln.device = BluetoothLEDevice::FromBluetoothAddressAsync(address).get();
            if (!ln.device) {
                log_line(log, "ble error: no device object after pairing");
                return false;
            }
            auto again = ln.device.GetGattServicesAsync(BluetoothCacheMode::Uncached).get();
            nus = nullptr;
            for (auto const &s : again.Services()) {
                if (s.Uuid() == make_guid(SERVICE_UUID)) nus = s;
            }
            if (!nus) {
                log_line(log, "ble error: NUS service not found after pairing (status %d)",
                    (int)again.Status());
                return false;
            }
        }
    } catch (hresult_error const &e) {
        log_line(log, "ble: pairing check failed 0x%08X", (unsigned)e.code());
    }
    if (b->stopping.load()) return false;
    auto service = nus;
    auto chars = service.GetCharacteristicsAsync(BluetoothCacheMode::Uncached).get();
    {
        GattCharacteristic rx{nullptr}, tx{nullptr};
        for (auto const &c : chars.Characteristics()) {
            if (c.Uuid() == make_guid(RX_UUID)) rx = c;
            if (c.Uuid() == make_guid(TX_UUID)) tx = c;
        }
        if (!rx || !tx) {
            log_line(log, "ble error: RX/TX characteristics missing");
            return false;
        }
        std::lock_guard<std::mutex> rxl(ln.rx_m);
        ln.rx = rx;
        ln.tx = tx;
    }

    try {
        ln.session = GattSession::FromDeviceIdAsync(ln.device.BluetoothDeviceId()).get();
        ln.session.MaintainConnection(true);
    } catch (...) {
    }

    auto status = ln.tx.WriteClientCharacteristicConfigurationDescriptorAsync(
                      GattClientCharacteristicConfigurationDescriptorValue::Notify).get();
    if (status != GattCommunicationStatus::Success) {
        log_line(log, "ble error: cannot subscribe to TX (status %d)", (int)status);
        return false;
    }
    {
        std::weak_ptr<link> wl = ln.weak_from_this();
        winrt::event_token tok = ln.tx.ValueChanged(
            [wl](GattCharacteristic const &, GattValueChangedEventArgs const &args) {
                auto keep = wl.lock();
                if (!keep) return;
                link &ln = *keep;
                try {
                    auto reader = DataReader::FromBuffer(args.CharacteristicValue());
                    std::vector<uint8_t> b(reader.UnconsumedBufferLength());
                    if (!b.empty()) reader.ReadBytes(b);
                    std::lock_guard<std::mutex> lock(ln.m);
                    /* decide once while holding the link lock: either queue for the attach window,
                       or send now; never both (the attach flush would duplicate it) */
                    if (!ln.peer_open.load()) {
                        if (ln.inbox.size() >= INBOX_CAP) ln.inbox.pop_front();
                        ln.inbox.push_back(b);
                        ln.cv.notify_all();
                        return;
                    }
                    push_to_client(ln, b);
                } catch (...) {
                }
            });
        ln.tx_tok = tok;
        ln.tx_tok_ok = true;
    }

    uint16_t mtu = 0;
    try {
        mtu = ln.session ? ln.session.MaxPduSize() : 0;
    } catch (...) {
    }
    /* A rebooted node loses the CCCD subscription while Windows may keep the BLE link:
       any later status change means the link has to be rebuilt and re-subscribed. */
    ln.ready_tick = GetTickCount();
    {
        std::weak_ptr<link> wl = ln.weak_from_this();
        BluetoothLEDevice dev = ln.device;
        winrt::event_token tok = dev.ConnectionStatusChanged(
            [wl, dev](BluetoothLEDevice const &, auto const &) {
                auto keep = wl.lock();
                if (!keep) return;
                link &ln = *keep;
                if (GetTickCount() - ln.ready_tick < 2500) return;   /* our own connect */
                log_line(ln.log, "ble: link status changed (connected=%d), relinking",
                    (int)(dev.ConnectionStatus() == BluetoothConnectionStatus::Connected));
                ln.alive.store(false);
            });
        ln.conn_tok = tok;
        ln.conn_tok_ok = true;
    }
    if (b->stopping.load()) return false;
    ln.alive.store(true);
    log_line(log, "ble connected %s %012llX mtu=%u", to_string(ln.device.Name()).c_str(),
        (unsigned long long)address, (unsigned)mtu);
    return true;
}

// Write one protocol frame to the node (no length header over BLE).
static bool write_frame(link &ln, const std::vector<uint8_t> &frame)
{
    GattCharacteristic rx{nullptr};
    if (!ln.alive.load()) return false;
    {
        std::lock_guard<std::mutex> rxl(ln.rx_m);
        rx = ln.rx;
    }
    if (!rx) return false;
    try {
        auto res = rx.WriteValueWithResultAsync(
                       buffer_from(frame), GattWriteOption::WriteWithResponse).get();
        if (res.Status() != GattCommunicationStatus::Success) {
            log_line(ln.log, "ble error: write status %d", (int)res.Status());
            ln.alive.store(false);
            return false;
        }
        return true;
    } catch (hresult_error const &e) {
        log_line(ln.log, "ble error: write threw 0x%08X", (unsigned)e.code());
        ln.alive.store(false);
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

static void tcp_reader(link &ln, SOCKET s, bridge *b)
{
    std::vector<uint8_t> buf;
    char tmp[4096];
    for (;;) {
        fd_set rfds;
        timeval tv;
        int r;
        int n;
        if (b->stopping.load()) break;
        FD_ZERO(&rfds);
        FD_SET(s, &rfds);
        tv.tv_sec = 0;
        tv.tv_usec = 200000;
        r = select(0, &rfds, NULL, NULL, &tv);
        if (b->stopping.load()) break;
        if (r == 0) continue;
        if (r < 0) break;
        n = recv(s, tmp, sizeof(tmp), 0);
        if (n <= 0) break;
        buf.insert(buf.end(), tmp, tmp + n);
        if (buf.size() > MAX_TCP_BUF) {
            log_line(ln.log, "tcp: %d bytes without a complete frame, closing", (int)buf.size());
            break;
        }
        std::vector<uint8_t> frame;
        bool fatal = false;
        for (;;) {
            int got = tcp_frame(buf, frame);
            if (got == 0) break;
            if (got < 0) {
                log_line(ln.log, "tcp: frame length over %d bytes, closing", (int)MAX_TCP_FRAME);
                fatal = true;
                break;
            }
            if (!write_frame(ln, frame))
                log_line(ln.log, "ble: frame dropped (%d bytes)", (int)frame.size());
        }
        if (fatal) break;
    }
    ln.peer_open.store(false);
    log_line(ln.log, "tcp: client disconnected");
}

/* ---------- bridge worker ---------- */

static void bridge_run(bridge *b)
{
    uint64_t address;
    auto lnh = std::make_shared<link>();
    link &ln = *lnh;

    if (b->stopping.load()) return;
    ln.log = &b->sink;
    ln.owner = b;

    address = parse_address(b->target);
    if (address == 0) {
        auto devices = scan(9, &b->sink, b, false);
        if (b->stopping.load()) return;
        for (auto &d : devices)
            if (_wcsicmp(d.name.c_str(), b->target.c_str()) == 0) { address = d.address; break; }
    }
    if (address == 0) {
        log_line(&b->sink, "ble error: device '%s' not found; run --list", to_string(b->target).c_str());
        return;
    }

    /* Bind only after the BLE link is up: otherwise the client sees a TCP "link" while
       the node is not there yet and reports a connection that does not exist. */
    if (!open_link(ln, address, b->pin, &b->sink, b)) {
        log_line(&b->sink, "ble: cannot connect; the client stays without a link");
        return;
    }
    if (b->stopping.load()) return;

    {
        SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        SOCKET expect = INVALID_SOCKET;
        if (s == INVALID_SOCKET) {
            log_line(&b->sink, "error: socket() failed");
            return;
        }
        if (!b->srv.compare_exchange_strong(expect, s)) {
            closesocket(s);
            return;
        }
        if (b->stopping.load()) { close_sock(b->srv); return; }
        {
            int yes = 1;
            setsockopt(s, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char *>(&yes), sizeof(yes));
            {
                sockaddr_in sa;
                memset(&sa, 0, sizeof(sa));
                sa.sin_family = AF_INET;
                sa.sin_port = htons((unsigned short)b->port);
                inet_pton(AF_INET, "127.0.0.1", &sa.sin_addr);
                if (bind(s, (sockaddr *)&sa, sizeof(sa)) != 0) {
                    log_line(&b->sink, "error: cannot bind 127.0.0.1:%d (err=%d)", b->port,
                        WSAGetLastError());
                    close_sock(b->srv);
                    return;
                }
                {
                    sockaddr_in got;
                    int glen = (int)sizeof(got);
                    if (getsockname(s, (sockaddr *)&got, &glen) == 0 && got.sin_port != 0)
                        b->bound_port.store((int)ntohs(got.sin_port));
                    else
                        b->bound_port.store(b->port);
                }
                listen(s, 1);
            }
        }
    }
    log_line(&b->sink, "listening %d", b->bound_port.load());

    /* wait for one client (the GUI or the hub); select keeps stop responsive */
    for (;;) {
        SOCKET srv = b->srv.load();
        fd_set rfds;
        timeval tv;
        int r;
        if (b->stopping.load() || srv == INVALID_SOCKET) break;
        FD_ZERO(&rfds);
        FD_SET(srv, &rfds);
        tv.tv_sec = 0;
        tv.tv_usec = 200000;
        r = select(0, &rfds, NULL, NULL, &tv);
        if (b->stopping.load()) break;
        if (r == 0) continue;
        if (r < 0) {
            if (b->srv.load() == INVALID_SOCKET) break;
            continue;
        }
        {
            SOCKET p = accept(srv, nullptr, nullptr);
            SOCKET expect = INVALID_SOCKET;
            if (p == INVALID_SOCKET) {
                if (b->stopping.load() || b->srv.load() == INVALID_SOCKET) break;
                continue;
            }
            if (!b->peer.compare_exchange_strong(expect, p)) {
                closesocket(p);
                break;
            }
            break;
        }
    }
    if (b->stopping.load() || b->peer.load() == INVALID_SOCKET) {
        close_sock(b->peer);
        close_sock(b->srv);
        return;
    }

    ln.peer = b->peer.load();
    log_line(&b->sink, "tcp: client connected");
    {   /* attach and drain under the same link lock the notification handler uses: a frame
           queued just before the attach is sent once, and new frames go straight out */
        std::lock_guard<std::mutex> lock(ln.m);
        ln.peer_open.store(true);
        while (!ln.inbox.empty()) {
            push_to_client(ln, ln.inbox.front());
            ln.inbox.pop_front();
        }
    }

    SOCKET peer = ln.peer;
    std::thread reader([lnh, peer, b]() { tcp_reader(*lnh, peer, b); });

    for (;;) {
        if (b->stopping.load() || !ln.peer_open.load()) break;
        if (!ln.alive.load()) {
            log_line(&b->sink, "ble: link lost, reconnecting");
            if (wait_stop(b, 2000)) break;
            if (!open_link(ln, address, b->pin, &b->sink, b)) {
                if (wait_stop(b, 2000)) break;
                continue;
            }
        }
        wait_stop(b, 500);
    }

    ln.alive.store(false);
    { std::lock_guard<std::mutex> lock(ln.send_m); ln.peer_open.store(false); }
    close_sock(b->peer);
    if (reader.joinable()) reader.join();
    close_sock(b->srv);
    log_line(&b->sink, "bye");
}

static void bridge_worker(std::shared_ptr<bridge> b)
{
    try {
        init_apartment(apartment_type::multi_threaded);
    } catch (hresult_error const &e) {
        log_line(&b->sink, "ble error: Windows Runtime unavailable 0x%08X", (unsigned)e.code());
        b->running.store(false);
        return;
    } catch (...) {
        log_line(&b->sink, "ble error: Windows Runtime unavailable");
        b->running.store(false);
        return;
    }
    try {
        bridge_run(b.get());
    } catch (hresult_error const &e) {
        log_line(&b->sink, "ble error: 0x%08X", (unsigned)e.code());
    } catch (std::exception const &e) {
        log_line(&b->sink, "ble error: %s", e.what());
    } catch (...) {
        log_line(&b->sink, "ble error: unknown failure");
    }
    /* No uninit_apartment here: WinRT
       threadpool callbacks may still be in flight when the worker ends. */
    b->running.store(false);
}

/* ---------- C ABI ---------- */

extern "C" ble_bridge_handle ble_bridge_start(const char *target_utf8, const char *pin_utf8,
                                               int port, ble_bridge_log_fn log_fn, void *log_ctx)
{
    std::shared_ptr<bridge> b;
    std::shared_ptr<bridge> *hp;
    try {
        if (!ble_bridge_supported()) return NULL;
        b = std::make_shared<bridge>();
        b->sink.fn = log_fn;
        b->sink.ctx = log_ctx;
        b->target = utf8_to_w(target_utf8);
        b->pin = utf8_to_w(pin_utf8);
        b->port = port;
        b->stop_ev = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!b->stop_ev) return NULL;
        hp = new std::shared_ptr<bridge>(b);
        try {
            b->running.store(true);
            b->worker = std::thread(bridge_worker, b);
        } catch (...) {
            b->running.store(false);
            delete hp;
            return NULL;
        }
        return (ble_bridge_handle)hp;
    } catch (...) {
        if (b) b->running.store(false);
        return NULL;
    }
}

extern "C" void ble_bridge_stop(ble_bridge_handle h, unsigned int wait_ms)
{
    try {
        std::shared_ptr<bridge> *hp;
        std::shared_ptr<bridge> b;
        if (!h) return;
        hp = (std::shared_ptr<bridge> *)h;
        b = *hp;
        delete hp;
        b->stopping.store(true);
        if (b->stop_ev) SetEvent(b->stop_ev);
        /* wake the reader with shutdown; the worker closes the handle after joining it,
           so the SOCKET number is never closed under a blocking recv/select */
        {
            SOCKET p = b->peer.load();
            if (p != INVALID_SOCKET) shutdown(p, SD_BOTH);
        }
        close_sock(b->srv);
        if (b->worker.joinable()) {
            try {
                if (WaitForSingleObject(b->worker.native_handle(), wait_ms) == WAIT_OBJECT_0)
                    b->worker.join();
                else
                    b->worker.detach();   /* the worker keeps its shared_ptr and exits later */
            } catch (...) {
                try { b->worker.detach(); } catch (...) {}
            }
        }
    } catch (...) {
    }
}

extern "C" int ble_bridge_port(ble_bridge_handle h)
{
    try {
        std::shared_ptr<bridge> *hp;
        if (!h) return 0;
        hp = (std::shared_ptr<bridge> *)h;
        return (*hp)->bound_port.load();
    } catch (...) {
        return 0;
    }
}

extern "C" int ble_bridge_running(ble_bridge_handle h)
{
    try {
        std::shared_ptr<bridge> *hp;
        if (!h) return 0;
        hp = (std::shared_ptr<bridge> *)h;
        return (*hp)->running.load() ? 1 : 0;
    } catch (...) {
        return 0;
    }
}

extern "C" int ble_bridge_read_line(ble_bridge_handle h, char *out, int cap)
{
    try {
        std::shared_ptr<bridge> *hp;
        std::shared_ptr<bridge> b;
        if (!h || !out || cap <= 0) return 0;
        hp = (std::shared_ptr<bridge> *)h;
        b = *hp;
        std::lock_guard<std::mutex> lock(b->sink.m);
        if (b->sink.queue.empty()) return 0;
        {
            const std::string &s = b->sink.queue.front();
            size_t n = s.size();
            if (n > (size_t)(cap - 1)) n = (size_t)(cap - 1);
            memcpy(out, s.data(), n);
            out[n] = 0;
        }
        b->sink.queue.pop_front();
        return 1;
    } catch (...) {
        return 0;
    }
}

extern "C" int ble_bridge_scan(int seconds, ble_bridge_log_fn log_fn, void *log_ctx)
{
    try {
        log_sink sink;
        int count = -1;
        if (seconds < 1) seconds = 1;
        sink.fn = log_fn;
        sink.ctx = log_ctx;
        if (!ble_bridge_supported()) return -1;
        try {
            init_apartment(apartment_type::multi_threaded);
        } catch (hresult_error const &e) {
            log_line(&sink, "ble error: Windows Runtime unavailable 0x%08X", (unsigned)e.code());
            return -1;
        } catch (...) {
            log_line(&sink, "ble error: Windows Runtime unavailable");
            return -1;
        }
        try {
            auto devices = scan(seconds, &sink, NULL, false);
            count = (int)devices.size();
            log_line(&sink, "scan done: %d MeshCore device(s)", count);
        } catch (...) {
            log_line(&sink, "ble error: scan failed");
            count = -1;
        }
        return count;
    } catch (...) {
        return -1;
    }
}
