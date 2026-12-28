/*
 * hub_client.h - client-side glue for the embedded MeshCore hub.
 *
 * The hub engine itself is mc_hub.c (compiled into the client); hub_client.c is the client
 * half: hub node state, snapshots, config parsing, restart and node-list helpers. The UI
 * stays in noconnect.c.
 */
#ifndef HUB_CLIENT_H
#define HUB_CLIENT_H

#ifndef MAX_HUB_NODES
#define MAX_HUB_NODES 8
#endif
#ifndef MAX_CHANS
#define MAX_CHANS 40
#endif

typedef struct {
    int n;
    char name[MAX_HUB_NODES][33];
    char addr[MAX_HUB_NODES][48];
    unsigned char trans[MAX_HUB_NODES];
    unsigned char flags[MAX_HUB_NODES];
} hub_snap_t;

typedef struct {
    WCHAR text[2400];
    char  first[64];
    char  found[20][64];
    char  names[20][40];
    int   nfound;
} probe_res_t;

typedef struct {
    int   n;
    int   noname;
    char  entry[20][96];
    WCHAR text[1600];
} hub_scan_res_t;

typedef struct {
    unsigned long ip;
    int           port;
    char          host[64];
    char          name[33];
    int           matched;
} hub_scan_known_t;

typedef struct {
    int pending;
    DWORD due;
} hub_chans_report_t;

/* state reported by the hub and read across the client */
extern char     g_hub_name[MAX_HUB_NODES][33];
extern char     g_hub_addr[MAX_HUB_NODES][48];
extern unsigned char g_hub_trans[MAX_HUB_NODES];
extern char     g_hub_build[40];
extern int      g_hub_nodes;
extern int      g_hub_src;
extern unsigned long g_hub_msgs[MAX_HUB_NODES], g_hub_rx[MAX_HUB_NODES];
extern signed char   g_hub_snr[MAX_HUB_NODES], g_hub_rssi[MAX_HUB_NODES];
extern unsigned char g_hub_flags[MAX_HUB_NODES];
extern int           g_hub_stat_seen;
extern unsigned long g_hub_cnt_echo, g_hub_cnt_ack;
extern unsigned long g_hub_cnt_dm, g_hub_cnt_dmfb;
extern unsigned long g_hub_cnt_chan, g_hub_cnt_chanfb;
extern unsigned int  g_hub_down[MAX_HUB_NODES];
extern unsigned char g_hub_reason[MAX_HUB_NODES];
extern int           g_hub_primary;
extern unsigned char g_hub_hash[MAX_HUB_NODES], g_hub_repeat[MAX_HUB_NODES];
extern unsigned char g_hub_dev_known[MAX_HUB_NODES];
extern int           g_hub_fw[MAX_HUB_NODES];
extern unsigned char g_hub_self_known[MAX_HUB_NODES];
extern unsigned char g_hub_pub[MAX_HUB_NODES][32];
extern unsigned char g_hub_pub_known[MAX_HUB_NODES];
extern int           g_hub_tx[MAX_HUB_NODES], g_hub_sf[MAX_HUB_NODES], g_hub_cr[MAX_HUB_NODES];
extern double        g_hub_freq[MAX_HUB_NODES], g_hub_bw[MAX_HUB_NODES];
extern int           g_hub_acks[MAX_HUB_NODES], g_hub_loc[MAX_HUB_NODES];
extern int           g_hub_telem[MAX_HUB_NODES], g_hub_manual[MAX_HUB_NODES];
extern char          g_hub_self_hhmm[MAX_HUB_NODES][6];
extern char          g_hub_ch_name[MAX_HUB_NODES][MAX_CHANS][33];
extern unsigned char g_hub_ch_known[MAX_HUB_NODES][MAX_CHANS];
extern unsigned char g_hub_ch_secret[MAX_HUB_NODES][MAX_CHANS][16];
extern hub_chans_report_t g_chans_report[MAX_HUB_NODES];
extern unsigned char g_hub_aa_known[MAX_HUB_NODES], g_hub_aa_mask[MAX_HUB_NODES];
extern int           g_hub_aa_hops[MAX_HUB_NODES];
extern unsigned char g_aa_want_valid;
extern unsigned char g_aa_want_mask;
extern int           g_aa_want_hops;
extern unsigned char g_aa_wait[MAX_HUB_NODES];
extern unsigned char g_aa_later[MAX_HUB_NODES];
extern CRITICAL_SECTION g_hub_cs;
extern unsigned long g_hub_only_p, g_hub_only_o, g_hub_both;
extern int      g_hub_status_dirty;
extern HANDLE   g_hub_thread;
extern char     g_hub_cfg[MAX_PATH];
extern char     g_hub_log_path[MAX_PATH];
extern volatile LONG g_probe_busy;
extern int      g_scan_port;
extern char     g_hub_scan_dev[200];
extern HWND     g_hub_scan_hwnd;

/* the hub engine entry points (mc_hub.c) */
extern int  hub_run(const char *cfg, HANDLE ready);
extern int  hub_run_inline(const char *nodes, const char *log_path, int port, HANDLE ready);
extern void hub_stop(void);

/* hub protocol helpers */
static int send_via_node(int node, const unsigned char *b, int n);
static void query_node_channels(int node);
static void chans_report_due(void);
static int hub_primary_index(void);
static void self_stamp(char out[6]);
static const char *hub_src_name(void);
static int send_to_hub_nodes(const unsigned char *b, int n, const char *what);
static void hub_snapshot(hub_snap_t *d);
static void hub_vchan_sync_slot(int slot);
static void hub_vchan_merge_primary(void);
static void hub_channel_diff_log(int slot);
static int hub_node_chan_count(int i);
static int hub_channels_differ(int i);
static const unsigned char *hub_chan_ident(int src, int slot);
static const WCHAR *hub_down_text(unsigned int sec, unsigned char why, WCHAR *buf, int cap);

/* embedded hub lifecycle and node-list helpers */
static int hub_config_path(char *out, int cap);
static DWORD WINAPI hub_thread_main(LPVOID p);
static DWORD WINAPI hub_thread_inline(LPVOID p);
static int hub_config_listen(const char *path, int *port);
static int probe_tcp_ms(const char *host, int port, int ms);
static const WCHAR *probe_verdict(int r);
static DWORD WINAPI hub_check_thread(LPVOID p);
static int scan_one_subnet(unsigned long base, unsigned long own,
                           const int *skip, int nskip,
                           WCHAR wfound[][64], int found, int cap, int port);
static int probe_node_name(const char *host, int port, char *name, int cap);
static DWORD WINAPI hub_scan_thread(LPVOID p);
static void hub_scan_start(HWND target);
static int hub_maybe_start(void);
static void hub_edit_from_cfg(void);
static void hub_edit_to_cfg(void);
static void hub_trim(char *s);
static void hub_edit_row(int i, WCHAR *out, int cap);
static void hub_edit_fill_list(void);
static void hub_edit_load_row(int i);
static int hub_edit_take(char *name, char *addr, char *pin);
static void hub_stop_for_switch(void);
static int hub_is_loopback(const char *host);
static int hub_host_loopback(void);
static int hub_mode_on(void);
static int link_settled(void);
static int hub_cfg_count(const char *cfg);
static void hub_remember_direct(void);
static void hub_auto_enter(const char *why);
static void hub_restart(void);
static void hub_cfg_commit(void);
static int hub_addr_same(const char *a, const char *b);
static int hub_same_node(int i);
static int hub_dup_pairs(void);
static void hub_note_pub(int idx, const unsigned char *self, int n);
static int hub_edit_has_addr(const char *addr);
static void hub_edit_include_current(void);
static void hub_scan_done(HWND owner, hub_scan_res_t *r);

#endif /* HUB_CLIENT_H */
