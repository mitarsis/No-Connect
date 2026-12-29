#ifndef BLE_BRIDGE_H
#define BLE_BRIDGE_H

/* Built-in Bluetooth LE bridge (C ABI for noconnect.c and mc_hub.c).
   The bridge runs in this process: C++/WinRT GATT NUS <-> 127.0.0.1:<port>
   with the usual 0x3C/0x3E framing. WinRT is loaded lazily, so the exe still
   starts on Windows 7; ble_bridge_supported() is 0 there. */

#ifdef __cplusplus
extern "C" {
#endif

typedef void *ble_bridge_handle;
typedef void (*ble_bridge_log_fn)(const char *line, void *ctx);

/* 1 on Windows 10/11 (the WinRT GATT client is there), 0 otherwise. */
int ble_bridge_supported(void);

/* Start a bridge to target (device name or 12-hex address) on local port.
   port 0 lets the OS pick a free port; ble_bridge_port() reports it once bound.
   log_fn receives one status line per event ("listening <port>", ...), or
   when log_fn is NULL the lines are queued for ble_bridge_read_line().
   Returns NULL on immediate failure. */
ble_bridge_handle ble_bridge_start(const char *target_utf8, const char *pin_utf8,
                                   int port, ble_bridge_log_fn log_fn, void *log_ctx);

/* Actual local TCP port after bind (0 while not listening yet or for a bad handle). */
int ble_bridge_port(ble_bridge_handle h);

/* Stop the bridge and release the handle. Waits up to wait_ms for the worker;
   if a WinRT call is still stuck, the worker keeps its own state and exits
   later (the listening socket is closed immediately either way). */
void ble_bridge_stop(ble_bridge_handle h, unsigned int wait_ms);

/* 1 while the worker thread is alive. */
int ble_bridge_running(ble_bridge_handle h);

/* Pop one queued status line (line without newline). 1 = got a line,
   0 = empty. Used when ble_bridge_start was called with log_fn == NULL. */
int ble_bridge_read_line(ble_bridge_handle h, char *out, int cap);

/* Scan advertisements for seconds; logs "device <name> <addr> <rssi>" lines
   through log_fn. Blocks the calling thread. Returns the number of MeshCore
   devices found, or -1 when the scan could not run. */
int ble_bridge_scan(int seconds, ble_bridge_log_fn log_fn, void *log_ctx);

#ifdef __cplusplus
}
#endif

#endif
