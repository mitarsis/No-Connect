/* Stub for toolchains without C++/WinRT headers (mingw build): the built-in BLE
   bridge is off, but MESHCORE_BLE_EXE / TCP / COM still work. */
#include "ble_bridge.h"

int ble_bridge_supported(void) { return 0; }

ble_bridge_handle ble_bridge_start(const char *target_utf8, const char *pin_utf8,
                                   int port, ble_bridge_log_fn log_fn, void *log_ctx)
{
    (void)target_utf8; (void)pin_utf8; (void)port; (void)log_fn; (void)log_ctx;
    return 0;
}

void ble_bridge_stop(ble_bridge_handle h, unsigned int wait_ms)
{
    (void)h; (void)wait_ms;
}

int ble_bridge_port(ble_bridge_handle h) { (void)h; return 0; }

int ble_bridge_running(ble_bridge_handle h) { (void)h; return 0; }

int ble_bridge_read_line(ble_bridge_handle h, char *out, int cap)
{
    (void)h; (void)out; (void)cap;
    return 0;
}

int ble_bridge_scan(int seconds, ble_bridge_log_fn log_fn, void *log_ctx)
{
    (void)seconds; (void)log_fn; (void)log_ctx;
    return -1;
}
