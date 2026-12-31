/* mc_hub.c - hub engine: one client, several MeshCore companion nodes.
 *
 * The client talks to 127.0.0.1:5098 and believes it is one node. Everything it sends goes
 * to the primary node verbatim and everything the primary sends goes back. Channel messages
 * that a secondary node receives are wrapped in a 0xA0 frame (node index + the original
 * frame) and injected into the same stream, deduplicated against the primary, so an older
 * client simply skips them and a hub-aware client can show "via Node_B".
 *
 * Single-threaded select loop on purpose: the traffic is a few frames a second, and one
 * thread means no locks around the client's stream.
 *
 * Compiled into the client (noconnect.c links this file); the client glue lives in
 * hub_client.c and hub_client.h.
 */
#define _CRT_SECURE_NO_WARNINGS
#define _WINSOCK_DEPRECATED_NO_WARNINGS
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <time.h>

#include "mc_proto.h"
#include "ble/ble_bridge.h"

#define MAX_NODES        8
#define RXBUF            (64 * 1024)
#define SEEN_MAX         1024
#define BACKLOG_MAX      20
#define POLL_MS          600
#define RETRY_MS         5000
#define CONNECT_MS       4000
#define NODE_HB_MS       5000   /* keep every live node awake and test the link */
#define NODE_DEAD_MS     15000  /* silent this long = zombie session, reopen it */
#define STATS_MS         60000
#define HUB_STATS_MS     10000
#define HANDSHAKE_RETRY_MS 1000  /* repeat APP_START while waiting for SELF_INFO */
#define HANDSHAKE_DEAD_MS  5000  /* give up on this connection after that */
#define HANDSHAKE_BOOT_MS  9000  /* after a reset pulse: a board needs several seconds to boot */
#define NODE_FRAME_GAP_MS  4     /* frames to any node closer than this get a short pause */
#define NODE_CLIENT_GAP_MS 40    /* wrapped client frames to one node are paced at least this far apart */
#define NODE_CLIENT_GAP_MAX 240  /* adaptive upper bound for a node that keeps dropping its link */
#define RAW_Q_MAX          8     /* hub-sent CMD_SEND_RAW_PACKET replies pending per node */
#define RAW_TX_MAX         8     /* client DMs / channel sends waiting for the raw node reply */
#define HUB_CHANS          64    /* channel slots the hub caches from CHANNEL_INFO for raw sends */

/* why a node is down: sent in the PKT_HUB_STAT tail so the client can say what happened
   instead of a bare "offline". 0 = up / unknown. */
#define HUB_WHY_NONE     0
#define HUB_WHY_TIMEOUT  1   /* TCP connect timed out: no answer from the host */
#define HUB_WHY_REFUSED  2   /* connect failed immediately: port closed or busy */
#define HUB_WHY_NO_SELF  3   /* connected, but no APP_START / SELF_INFO in time */
#define HUB_WHY_BLE      4   /* BLE bridge missing, failed or exited */
#define HUB_WHY_PIN      5   /* BLE pairing failed / PIN needed */
#define HUB_WHY_COM      6   /* COM port could not be opened */
#define HUB_WHY_DNS      7   /* host name did not resolve */
#define HUB_WHY_OTHER    8   /* socket/other failure */

#define CMD_APP_START       0x01
#define CMD_SYNC_NEXT       0x0A
#define CMD_GET_CONTACTS    0x04
#define CMD_GET_STATS       0x38
#define CMD_SEND_TXT_MSG    0x02
#define CMD_SEND_CHANNEL_TXT 0x03
#define CMD_SEND_RAW_PACKET 0x41
#define PKT_CHANNEL_INFO    0x12
#define PKT_DEVICE_INFO     0x0D
#define PKT_OK              0x00
#define PKT_ERR             0x01
#define PKT_MSG_SENT        0x06
#define PKT_ACK             0x82
#define ACK_REPLY_MS        3000
#define RAW_TX_ACK_MS       15000u  /* same as the synthetic MSG_SENT timeout given to the client */

#define PKT_SELF_INFO    0x05
#define PKT_CURR_TIME    0x09
#define PKT_NO_MORE      0x0A
#define PKT_CHAN_V1      0x08
#define PKT_CHAN_V3      0x11
#define PKT_LOG_RX       0x88
#define PKT_HUB_WRAP     0xA0
#define PKT_HUB_INFO     0xA1
#define PKT_HUB_SEND     0xA2
#define PKT_HUB_STAT     0xA3
#define PKT_HUB_ERROR    0xA4
#define PKT_HUB_SELF     0xA7   /* [0xA7][idx][SELF_INFO] of that node */
#define PKT_HUB_REFRESH  0xA5   /* [0xA5][idx|0xFF]: close and reopen secondary sessions */

/* ---------- outgoing bytes ----------
   The sockets are non-blocking, so send() may accept only a part of the frame and return.
   Writing the header and the body with two bare send() calls (the old code) could leave half
   a header on the wire when the peer was slow, and everything after it would be read as
   garbage. Every connection now has a queue; the select loop watches it for writability and
   the frame goes out in order, or the connection is closed instead of desynced. */
#define OUTQ_MAX (2 * 1024 * 1024)

typedef struct {
    SOCKET  s;
    unsigned char *buf;
    int     cap, len, off, failed;
} outq_t;

static void outq_reset(outq_t *q)
{
    q->s = INVALID_SOCKET;
    q->len = q->off = 0;
    q->failed = 0;
}

static void outq_free(outq_t *q)
{
    free(q->buf);
    q->buf = NULL;
    q->cap = 0;
    outq_reset(q);
}

static void outq_attach(outq_t *q, SOCKET s)
{
    q->s = s;
    q->len = q->off = 0;
    q->failed = 0;
}

static int outq_pending(const outq_t *q) { return q->len > q->off; }

/* append a whole frame in one step: either the header and body both fit, or neither is
   queued (a header without a body would stall the peer on a partial frame) */
static int outq_put_frame(outq_t *q, unsigned char hdr0, const unsigned char *body, int len)
{
    int total, nc;
    unsigned char *nb;
    if (q->failed || q->s == INVALID_SOCKET) return 0;
    if (len < 0 || len > RXBUF) return 0;
    total = 3 + len;
    if (q->off > 0) {                       /* reclaim what has already gone out */
        q->len -= q->off;
        memmove(q->buf, q->buf + q->off, (size_t)q->len);
        q->off = 0;
    }
    if (q->len + total > q->cap) {
        nc = q->cap ? q->cap : 4096;
        while (nc < q->len + total) {
            if (nc >= OUTQ_MAX / 2) { nc = OUTQ_MAX; break; }
            nc *= 2;
        }
        if (nc > OUTQ_MAX || nc < q->len + total) { q->failed = 1; return 0; }
        nb = (unsigned char *)realloc(q->buf, (size_t)nc);
        if (!nb) { q->failed = 1; return 0; }
        q->buf = nb;
        q->cap = nc;
    }
    q->buf[q->len] = hdr0;
    q->buf[q->len + 1] = (unsigned char)(len & 0xFF);
    q->buf[q->len + 2] = (unsigned char)((len >> 8) & 0xFF);
    if (len > 0) memcpy(q->buf + q->len + 3, body, (size_t)len);
    q->len += total;
    return 1;
}

static int outq_flush(outq_t *q)
{
    if (q->s == INVALID_SOCKET) return -1;
    while (q->off < q->len) {
        int n = send(q->s, (const char *)q->buf + q->off, q->len - q->off, 0);
        if (n > 0) { q->off += n; continue; }
        if (n == SOCKET_ERROR && WSAGetLastError() == WSAEWOULDBLOCK) return 0;
        q->failed = 1;
        return -1;
    }
    q->off = q->len = 0;
    return 1;
}

static int outq_frame(outq_t *q, unsigned char hdr0, const unsigned char *body, int len)
{
    if (!outq_put_frame(q, hdr0, body, len)) return 0;
    outq_flush(q);                          /* best effort: the select loop finishes the rest */
    return 1;
}

typedef struct {
    char    name[33];
    char    host[64];
    int     port;
    SOCKET  s;
    HANDLE  h;              /* serial handle when is_com */
    int     is_com;
    int     state;          /* 0 = down, 1 = connecting, 2 = up */
    DWORD   t_retry;        /* next connect attempt / connect deadline */
    DWORD   t_warn;         /* last "cannot reach it" line, one a minute */
    DWORD   down_t;         /* when this node was last seen going down (0 = never up) */
    DWORD   t_hs;           /* next APP_START retry (while hs_ok == 0) */
    DWORD   t_hs_dead;      /* deadline for the handshake of this connection */
    DWORD   t_rx;           /* last bytes from this node, for a stuck half frame */
    DWORD   t_hb;           /* next keepalive (GET_DEVICE_TIME) to this node */
    DWORD   t_seen;         /* last complete frame from this node, for a silent link */
    DWORD   t_tx;           /* last frame written to the serial port (burst pacing) */
    DWORD   t_grace;        /* ignore serial input until then (after a reset pulse) */
    int     hs_ok;          /* the node answered APP_START */
    unsigned char hs_fails; /* connections that ended without SELF_INFO */
    int     dump_pending;   /* its contact dump is in flight: wait for it before serving the union */
    DWORD   dump_deadline;  /* give up on the dump after this (each record pushes it out) */
    outq_t  out;            /* frames waiting for this node's socket */
    DWORD   t_poll;         /* next SYNC_NEXT */
    unsigned char *rx;
    int     rx_len;
    unsigned long msgs;     /* channel messages this node handed out */
    unsigned long frames;   /* radio-log frames this node reported */
    long    snr4_sum, rssi_sum;
    /* a command the client aimed at this node through 0xA2 (a setting, a lookup):
       the answer is not a channel message, and dropping it left the client without
       any way to read a secondary's autoadd mask back */
    /* replies the client asked for through 0xA2: several commands can be in flight to
       one node at once (device info + auto-add readback on connect), so keep a few */
    unsigned char ecode[64];
    DWORD   etime[64];
    int     en;
    unsigned char raw_kind[RAW_Q_MAX]; /* 0 = early ACK, 1 = DM sent through this node */
    unsigned char raw_ctx[RAW_Q_MAX];  /* g_raw_tx slot when kind == 1 */
    int     raw_n;                     /* pending CMD_SEND_RAW_PACKET replies */
    DWORD   raw_t;                     /* deadline of the oldest pending raw command */
    int     raw_unsupported;           /* firmware refused 0x41 as unsupported on this link */
    int     path_hash;                 /* path hash width in bytes (1..3) from DEVICE_INFO; 0 = unknown */
    unsigned char *hold;               /* client frames held while raw_n > 0: [0x3C][len][body]... */
    int     hold_len, hold_cap;
    unsigned char *cq;                 /* paced wrapped client frames: [0x3C][len][body]... */
    int     cq_len, cq_cap;
    DWORD   cq_t;                      /* when the last paced client frame went out */
    unsigned int client_gap;           /* ms between wrapped client frames; grows on link trouble */
    /* channel slots learned from this node's CHANNEL_INFO (0x12) frames, RAM only: the
       raw channel send builds GRP_TXT itself with the slot's PSK */
    unsigned char ch_ok[HUB_CHANS];
    unsigned char ch_sec[HUB_CHANS][MC_CHAN_SECRET];
    char    ch_name[HUB_CHANS][33];
    unsigned char self[176];/* the SELF_INFO it answered the handshake with */
    int     self_n;
    /* BLE node: the hub starts the bridge for it and talks TCP to 127.0.0.1:<port>.
       A dev-only test override (MESHCORE_BLE_CMD) runs a stand-in process instead. */
    int     is_ble;
    char    ble_target[64]; /* device name or address given after BLE: in hubnodes */
    void   *ble_bridge;     /* bridge handle, NULL when the test stand-in is used */
    HANDLE  ble_proc;
    HANDLE  ble_pipe;       /* test stand-in stdout: status lines ("listening <port>") */
    int     ble_listening;
    int     ble_port;       /* local TCP port picked for the bridge */
    char    ble_line[256];
    int     ble_line_n;
    char    ble_pin[16];    /* PIN for the BLE bridge, "123456" by default */
    unsigned char reason;   /* last failure reason (HUB_WHY_*) for the client row */
} node_t;

typedef struct {
    unsigned int chan;
    unsigned int ts;
    unsigned long long hash;
    unsigned short mask;    /* bit i = node i delivered this message */
} seen_t;

static node_t   g_node[MAX_NODES];
static int      g_nodes = 0;
static int      g_primary = 0;
static int      g_primary_home = 0;      /* the primary from config: failover returns here */
static DWORD    g_primary_home_t = 0;    /* since when the home primary has been up again */

/* "up" means the node answered APP_START with SELF_INFO, not merely that a TCP or
   BLE socket was accepted: a link that accepts the hub and dies a tick later must not
   reset the primary-down timer or show as online. */
static int node_up(const node_t *nd) { return nd && nd->state == 2 && nd->hs_ok; }
static DWORD now_ms(void);
/* drop expired "client asked this node" expectations before looking for room */
static void node_exp_prune(node_t *nd)
{
    DWORD now = now_ms();
    int e, k = 0;
    if (!nd) return;
    for (e = 0; e < nd->en; e++) {
        if ((long)(now - nd->etime[e]) < 0) {
            if (k != e) {
                nd->ecode[k] = nd->ecode[e];
                nd->etime[k] = nd->etime[e];
            }
            k++;
        }
    }
    nd->en = k;
}
static DWORD    g_primary_down_t = 0;    /* when the primary stopped being up */
static DWORD    g_last_primary_tx = 0;   /* last frame the hub itself sent to the primary */
static char     g_listen_host[64] = "127.0.0.1";
static int      g_listen_port = 5098;
static SOCKET   g_listen = INVALID_SOCKET;
static SOCKET   g_client = INVALID_SOCKET;
static outq_t   g_client_out;            /* frames waiting for the client socket */
static DWORD    g_client_rx_t = 0;       /* last bytes from the client */
static char    *g_client_buf = NULL;
static int      g_client_len = 0;
static FILE    *g_log = NULL;
static char     g_log_path[MAX_PATH] = "hub.log";
static char     g_cfg_path[MAX_PATH] = "hub.ini";
static ULONGLONG g_cfg_mtime = 0;        /* when hub.ini last changed, for a live reload */
static DWORD    g_cfg_check = 0;
static volatile LONG g_hub_stop = 0;     /* the client's Exit, or the console, asks the loop to end */
static HANDLE   g_hub_ready = NULL;      /* set once the listener is up (or gave up) */

/* the embedded hub in the client calls this to stop the loop; the console wrapper calls it
   from its Ctrl+C handler */
void hub_stop(void) { InterlockedExchange(&g_hub_stop, 1); }
static unsigned long g_log_bytes = 0;    /* rotate at LOG_MAX: the stats line never sleeps */
#define LOG_MAX (2 * 1024 * 1024)
static DWORD    g_contacts_ttl = 60000;  /* how long the stored contact union counts as fresh */

static seen_t   g_seen[SEEN_MAX];
static int      g_seen_n = 0;
static int      g_seen_head = 0;
static unsigned long g_only_primary = 0, g_only_other = 0, g_both = 0;

/* Optional identity layer (client ini hubid=1 / hub.ini identity=1), off by default:
   the primary node's private key is requested for passive direct-echo recovery and kept
   in RAM only. Nothing here is ever written to disk or to the log. */
static int      g_ident_cfg = 0;         /* the user's choice, survives a hub reset */
static int      g_ident_on = 0;          /* the running hub's copy */
static unsigned char g_main_scalar[32];  /* first 32 bytes of the exported key */
static unsigned char g_main_pub[32];     /* the primary's public key from SELF_INFO */
static int      g_main_key_ok = 0, g_main_pub_ok = 0;
static int      g_key_pending = 0, g_key_asked = 0;
static int      g_key_node = -1;         /* node the pending export request went to */
static int      g_main_node = -1;        /* node whose key is the hub's main identity */
static DWORD    g_key_t = 0;
/* hub layer counters since start, reported in PKT_HUB_STAT tail 3 */
static unsigned long g_cnt_echo = 0, g_cnt_ack = 0;
static unsigned long g_cnt_dmsent = 0, g_cnt_dmfb = 0;
static unsigned long g_cnt_chansent = 0, g_cnt_chanfb = 0;
#define ECHO_SEEN_MAX 128
typedef struct { unsigned int chan, ts; unsigned long long hash; } echo_seen_t;
static echo_seen_t g_echo_seen[ECHO_SEEN_MAX];
static int      g_echo_seen_n = 0, g_echo_seen_head = 0;

/* Optional early ACK (client ini huback=1, hub.ini ack=1); needs the identity layer.
   When a direct message is recovered from an echo ahead of its route, the hub answers
   with the 6-byte ACK the receiving node would have sent, through CMD_SEND_RAW_PACKET
   (0x41) on the primary node. Off by default: without explicit opt-in this block never
   transmits. */
static int          g_ack_cfg = 0;       /* user's choice, survives a hub reset */
static int          g_ack_on = 0;        /* running hub: cfg + identity layer on */
static int          g_send_cfg = 0;      /* hubs send=1 / hubs=1: raw DM send as main identity */
static int          g_send_on = 0;
static int          g_chanraw_cfg = 0;   /* noconnect.ini hubchan=1 / hub.ini chanraw=1 */
static int          g_chanraw_on = 0;    /* raw GRP_TXT channel send through a capable node */
static char         g_chanvia_cfg[33] = ""; /* noconnect.ini hubchanvia= / hub.ini chanvia= */
/* Current flood region key, snooped from the client's CMD_SET_FLOOD_SCOPE (0x36:
   [0x36][0][16-byte key], all zero = cleared). Raw flood packets (channel GRP_TXT,
   DM, early ACK) use it as MeshCore transport codes while it is non-zero. */
static unsigned char g_scope_key[16];
static int           g_scope_on = 0;
static unsigned int g_ack_rng = 0x9E3779B9u;

/* One client DM that the hub is sending itself: state 1 waits for the node's reply
   to CMD_SEND_RAW_PACKET, state 2 waits for the peer's ACK in the RX log. */
typedef struct {
    int           used;
    int           state;
    int           client_route;      /* -1 = primary stream, else wrapped node index */
    int           node_idx;
    unsigned int  tag;               /* synthetic tag reported to the client in MSG_SENT */
    unsigned int  ts;
    int           attempt;
    int           is_chan;           /* 1 = raw GRP_TXT channel message (no peer ACK wait) */
    int           chan_slot;         /* channel slot on the transmitting node */
    DWORD         t_sent;            /* when state 2 started, for the ACK round trip */
    unsigned char ack_expected[5];   /* 4-byte ACK hash + extended attempt byte */
    unsigned char priority;
    unsigned char pkt[170];
    int           pkt_len;
    unsigned char cmd[MC_TX_MAX];    /* original CMD_SEND_TXT_MSG for standard fallback */
    int           cmd_len;
    char          cname[33];
} raw_tx_t;

static raw_tx_t      g_raw_tx[RAW_TX_MAX];
static unsigned int  g_raw_tag = 0x80000000u;

void hub_set_identity(int on) { g_ident_cfg = on ? 1 : 0; }
void hub_set_ack(int on) { g_ack_cfg = on ? 1 : 0; }
void hub_set_send(int on) { g_send_cfg = on ? 1 : 0; }
void hub_set_chan(int on) { g_chanraw_cfg = on ? 1 : 0; }
void hub_set_chanvia(const char *name)
{
    int i = 0;
    if (!name) { g_chanvia_cfg[0] = 0; return; }
    while (name[i] && i < (int)sizeof(g_chanvia_cfg) - 1) { g_chanvia_cfg[i] = name[i]; i++; }
    g_chanvia_cfg[i] = 0;
}

static void logf_(const char *fmt, ...);

static void hub_scope_set(const unsigned char key[16])
{
    int i, any = 0, changed = 0;
    if (!key) return;
    for (i = 0; i < 16; i++) if (key[i]) any = 1;
    for (i = 0; i < 16; i++) if (g_scope_key[i] != key[i]) { changed = 1; break; }
    if (!changed && any == g_scope_on) return;
    memcpy(g_scope_key, key, 16);
    g_scope_on = any;
    logf_("scope: hub raw flood packets %s", any ? "scoped (region key cached)" : "unscoped");
}

/* The running hub reads the config globals after the config source has been
   loaded: the client's ini sets them before hub_run_inline; hub.ini sets them inside
   load_config, which runs after hub_reset_state. */
static void identity_apply(void)
{
    g_ident_on = g_ident_cfg;
    g_ack_on = (g_ident_cfg && g_ack_cfg) ? 1 : 0;
    g_send_on = (g_ident_cfg && g_send_cfg) ? 1 : 0;
    g_chanraw_on = g_chanraw_cfg ? 1 : 0;
}

static void sec_zero(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n--) *v++ = 0;
}

static unsigned char g_backlog[BACKLOG_MAX][RXBUF];
static int      g_backlog_len[BACKLOG_MAX];
static int      g_backlog_n = 0;

static void logf_(const char *fmt, ...)
{
    char line[1024];
    SYSTEMTIME st;
    va_list ap;
    int n;
    GetLocalTime(&st);
    n = sprintf(line, "%02d:%02d:%02d ", st.wHour, st.wMinute, st.wSecond);
    va_start(ap, fmt);
    vsnprintf(line + n, sizeof(line) - n - 2, fmt, ap);
    va_end(ap);
    strcat(line, "\n");
    fputs(line, stdout);
    if (g_log) {
        fputs(line, g_log);
        fflush(g_log);
        g_log_bytes += (unsigned long)strlen(line);
        if (g_log_bytes > LOG_MAX) {          /* one backup, like the client's history */
            char old[MAX_PATH];
            fclose(g_log);
            g_log = NULL;
            snprintf(old, sizeof(old), "%s.old", g_log_path);
            remove(old);
            rename(g_log_path, old);
            g_log = fopen(g_log_path, "a");
            g_log_bytes = 0;
            if (g_log) { fputs("--- log rotated ---\n", g_log); fflush(g_log); }
        }
    }
}

static DWORD now_ms(void) { return GetTickCount(); }

static void sock_nonblock(SOCKET s)
{
    u_long one = 1;
    ioctlsocket(s, FIONBIO, &one);
}

/* ---------- configuration ---------- */

static char *trim(char *s)
{
    char *e;
    while (*s == ' ' || *s == '\t') s++;
    e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r' || e[-1] == '\n')) e--;
    *e = 0;
    return s;
}

static int parse_hostport(const char *v, char *host, size_t hostsz, int *port)
{
    const char *c = strrchr(v, ':');
    size_t n;
    if (!c) return 0;
    n = (size_t)(c - v);
    if (n >= hostsz) n = hostsz - 1;
    memcpy(host, v, n);
    host[n] = 0;
    *port = atoi(c + 1);
    return *port > 0 && *port < 65536 && host[0] != 0;
}

/* node=Name@host:port ; the name is what the hub shows, the address is where it lives.
   An address that starts with "COM" is a serial companion port instead of a TCP host. */
static void add_node(const char *v)
{
    const char *at;
    char addr[96];
    if (g_nodes >= MAX_NODES) { logf_("config: more than %d nodes, ignored", MAX_NODES); return; }
    /* a fresh slot every time: the node editor can restart the hub in the same process,
       and a stale retry timer or message counter would otherwise follow the new node */
    memset(&g_node[g_nodes], 0, sizeof(g_node[0]));
    /* "Name@addr" is the full form, a bare "addr" is fine too: the name then defaults to
       the address, so the settings editor can add a node from one typed field */
    at = strchr(v, '@');
    if (at) {
        size_t n = (size_t)(at - v);
        if (n > 32) n = 32;
        memcpy(g_node[g_nodes].name, v, n);
        g_node[g_nodes].name[n] = 0;
        strncpy(addr, at + 1, sizeof(addr) - 1);
    } else {
        strncpy(addr, v, sizeof(addr) - 1);
    }
    addr[sizeof(addr) - 1] = 0;
    if (!_strnicmp(addr, "BLE:", 4)) {
        char *t = addr + 4, *e, *pin = NULL;
        while (*t == ' ' || *t == '\t') t++;
        e = t + strlen(t);
        while (e > t && (e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
        pin = strstr(t, "?pin=");
        if (pin) {
            char *p = pin + 5, *q;
            *pin = 0;
            while (*p == ' ' || *p == '\t') p++;
            q = p + strlen(p);
            while (q > p && (q[-1] == ' ' || q[-1] == '\t')) *--q = 0;
            strncpy(g_node[g_nodes].ble_pin, p, sizeof(g_node[g_nodes].ble_pin) - 1);
            g_node[g_nodes].ble_pin[sizeof(g_node[g_nodes].ble_pin) - 1] = 0;
        }
        if (!*t) {
            logf_("config: '%s' needs a BLE device name or address after BLE:", v);
            return;
        }
        if (!g_node[g_nodes].ble_pin[0] || !strcmp(g_node[g_nodes].ble_pin, "0"))
            strcpy(g_node[g_nodes].ble_pin, "123456");
        g_node[g_nodes].is_ble = 1;
        strncpy(g_node[g_nodes].ble_target, t, sizeof(g_node[g_nodes].ble_target) - 1);
        g_node[g_nodes].host[0] = 0;
        g_node[g_nodes].port = 0;
    } else if (!_strnicmp(addr, "COM", 3)) {
        g_node[g_nodes].is_com = 1;
        strncpy(g_node[g_nodes].host, addr, sizeof(g_node[g_nodes].host) - 1);
        g_node[g_nodes].port = 0;
    } else {
        /* no ":port" means the node's usual TCP port: typing an address is enough */
        if (!strchr(addr, ':') && strlen(addr) + 6 < sizeof(addr))
            strcat(addr, ":5000");
        if (!parse_hostport(addr, g_node[g_nodes].host, sizeof(g_node[g_nodes].host),
                            &g_node[g_nodes].port)) {
            logf_("config: '%s' is not an address (host:port, host or COMx)", v);
            return;
        }
    }
    if (!g_node[g_nodes].name[0])
        strncpy(g_node[g_nodes].name,
                g_node[g_nodes].is_ble ? g_node[g_nodes].ble_target : g_node[g_nodes].host,
                sizeof(g_node[g_nodes].name) - 1);
    g_node[g_nodes].s = INVALID_SOCKET;
    g_node[g_nodes].h = INVALID_HANDLE_VALUE;
    g_node[g_nodes].state = 0;
    g_node[g_nodes].rx = (unsigned char *)malloc(RXBUF);
    if (!g_node[g_nodes].rx) { logf_("hub: out of memory"); exit(1); }
    g_node[g_nodes].rx_len = 0;
    g_nodes++;
}

static int load_config(const char *path)
{
    FILE *f = fopen(path, "r");
    char line[512], primary[33] = "";
    if (!f) { logf_("config: cannot open %s", path); return 0; }
    while (fgets(line, sizeof(line), f)) {
        char *s = trim(line);
        if (!s[0] || s[0] == ';' || s[0] == '#') continue;
        if (!strncmp(s, "listen=", 7)) {
            if (!parse_hostport(trim(s + 7), g_listen_host, sizeof(g_listen_host), &g_listen_port))
                g_listen_port = -1;
        } else if (!strncmp(s, "primary=", 8)) {
            strncpy(primary, trim(s + 8), sizeof(primary) - 1);
        } else if (!strncmp(s, "node=", 5)) {
            add_node(trim(s + 5));
        } else if (!strncmp(s, "log=", 4)) {
            strncpy(g_log_path, trim(s + 4), sizeof(g_log_path) - 1);
        } else if (!strncmp(s, "contacts_ttl=", 13)) {
            int sec = atoi(trim(s + 13));
            if (sec < 1) sec = 1;
            g_contacts_ttl = (DWORD)sec * 1000;
        } else if (!strncmp(s, "identity=", 9)) {
            g_ident_cfg = atoi(trim(s + 9)) > 0 ? 1 : 0;
        } else if (!strncmp(s, "ack=", 4)) {
            g_ack_cfg = atoi(trim(s + 4)) > 0 ? 1 : 0;
        } else if (!strncmp(s, "send=", 5)) {
            g_send_cfg = atoi(trim(s + 5)) > 0 ? 1 : 0;
        } else if (!strncmp(s, "chanraw=", 8)) {
            g_chanraw_cfg = atoi(trim(s + 8)) > 0 ? 1 : 0;
        } else if (!strncmp(s, "chanvia=", 8)) {
            hub_set_chanvia(trim(s + 8));
        }
    }
    fclose(f);
    if (primary[0]) {
        int i;
        for (i = 0; i < g_nodes; i++)
            if (!_stricmp(g_node[i].name, primary)) { g_primary = i; break; }
    }
    if (g_nodes == 0) { logf_("config: no nodes"); return 0; }
    g_primary_home = g_primary;
    g_primary_home_t = 0;
    logf_("config: %d node(s), primary '%s', listen %s:%d",
          g_nodes, g_node[g_primary].name, g_listen_host, g_listen_port);
    return 1;
}

/* ---------- wire ---------- */

/* one frame to a node, over TCP (queued) or over the serial port (blocking write) */
static int send_frame(node_t *nd, const unsigned char *body, int len)
{
    unsigned char pkt[3 + 512];
    DWORD written = 0;
    int ok;
    if (nd == &g_node[g_primary]) g_last_primary_tx = now_ms();
    /* Small pause between back-to-back frames to ANY node. A bare-metal firmware with a tiny
       UART RX FIFO (ommesh-fw D356 drops 200 bytes in one burst: 31 of 40 replies, then deaf
       until reset) loses sync when frames arrive with no gap; a WiFi/TCP companion also drops
       frames under an unpaced burst (ZephCore 1.19.1: 38-39 of 40 over TCP, 13-17 of 40 over
       BLE). 4 ms per frame is invisible at the protocol level (measured 26-27.12.2026). */
    if (nd->t_tx) {
        DWORD gap = now_ms() - nd->t_tx;
        if (gap < (DWORD)NODE_FRAME_GAP_MS) Sleep((DWORD)NODE_FRAME_GAP_MS - gap);
    }
    if (!nd->is_com) {
        ok = outq_frame(&nd->out, 0x3C, body, len);
        if (ok) nd->t_tx = now_ms();
        return ok;
    }
    if (nd->h == INVALID_HANDLE_VALUE || len < 0 || len > 512) {
        static int said = 0;
        if (!said) {
            said = 1;
            logf_("node '%s': frame of %d bytes on the serial port (max %d) dropped", nd->name,
                  len, 512);
        }
        return 0;
    }
    pkt[0] = 0x3C;
    pkt[1] = (unsigned char)(len & 0xFF);
    pkt[2] = (unsigned char)((len >> 8) & 0xFF);
    memcpy(pkt + 3, body, (size_t)len);
    ok = WriteFile(nd->h, pkt, (DWORD)len + 3, &written, NULL) && written == (DWORD)len + 3;
    if (ok) nd->t_tx = now_ms();
    return ok;
}

static void send_app_start(node_t *nd)
{
    unsigned char start[13];
    memset(start, 0, sizeof(start));
    start[0] = CMD_APP_START;
    start[1] = 0x03;
    memcpy(start + 8, "mchub", 5);
    send_frame(nd, start, 13);
}

static void node_handshake(int i)
{
    /* APP_START only: GET_CONTACTS goes out when SELF_INFO arrives (node_frame), so a
       node that ignores APP_START is not flooded with full contact dumps on every retry */
    send_app_start(&g_node[i]);
}

static unsigned long long fnv1a(const unsigned char *p, int n)
{
    unsigned long long h = 1469598103934665603ULL;
    int i;
    for (i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ULL; }
    return h;
}

static int frame_msg_key(const unsigned char *b, int n,
                         unsigned int *chan, unsigned int *ts, unsigned long long *hash)
{
    if (n > 11 && b[0] == PKT_CHAN_V3) {
        *chan = b[4];
        *ts = (unsigned int)b[7] | ((unsigned int)b[8] << 8) |
              ((unsigned int)b[9] << 16) | ((unsigned int)b[10] << 24);
        *hash = fnv1a(b + 11, n - 11);
        return 1;
    }
    if (n > 8 && b[0] == PKT_CHAN_V1) {
        *chan = b[1];
        *ts = (unsigned int)b[4] | ((unsigned int)b[5] << 8) |
              ((unsigned int)b[6] << 16) | ((unsigned int)b[7] << 24);
        *hash = fnv1a(b + 8, n - 8);
        return 1;
    }
    if (n > 13 && (b[0] == 0x10 || b[0] == 0x07)) {   /* direct message, V3 (0x10) or legacy (0x07) */
        int so = (b[0] == 0x10) ? 4 : 1;
        int tso = (b[0] == 0x10) ? 12 : 9;
        int txt = (b[0] == 0x10) ? 16 : 13;
        int ttype = b[(b[0] == 0x10) ? 11 : 8];
        unsigned long long h = 1469598103934665603ULL;
        int k;
        if (ttype == 2) txt += 4;
        if (txt > n) return 0;
        if (b[0] == 0x10 && n <= 16) return 0;
        /* keep the DM namespace separate from channel slots; all 6 sender bytes, the
           timestamp and the text identify one message (3 prefix bytes alone collide too often) */
        *chan = 0x800000u | ((unsigned int)b[so] << 16) | ((unsigned int)b[so + 1] << 8) |
                (unsigned int)b[so + 2];
        *ts = (unsigned int)b[tso] | ((unsigned int)b[tso + 1] << 8) |
              ((unsigned int)b[tso + 2] << 16) | ((unsigned int)b[tso + 3] << 24);
        for (k = 0; k < 6; k++) { h ^= b[so + k]; h *= 1099511628211ULL; }
        for (k = txt; k < n; k++) { h ^= b[k]; h *= 1099511628211ULL; }
        *hash = h;
        return 1;
    }
    return 0;
}

static int mask_class(unsigned short m)
{
    int bits = 0, i;
    for (i = 0; i < g_nodes; i++) if (m & (1u << i)) bits++;
    if (bits == 0) return 0;
    if (bits > 1) return 2;                       /* both */
    return (m & (1u << g_primary)) ? 1 : 3;       /* 1 = only primary, 3 = only another */
}

/* returns 1 when this node is the first to deliver the message */
static int seen_mark(int node, unsigned int chan, unsigned int ts, unsigned long long hash)
{
    int i, slot = -1;
    unsigned short bit = (unsigned short)(1u << node);
    for (i = 0; i < g_seen_n; i++)
        if (g_seen[i].chan == chan && g_seen[i].ts == ts && g_seen[i].hash == hash) {
            slot = i;
            break;
        }
    if (slot < 0) {
        if (g_seen_n < SEEN_MAX) slot = g_seen_n++;
        else {
            int oldc;
            slot = g_seen_head;
            g_seen_head = (g_seen_head + 1) % SEEN_MAX;
            oldc = mask_class(g_seen[slot].mask);
            if (oldc == 1) g_only_primary--;
            else if (oldc == 3) g_only_other--;
            else if (oldc == 2) g_both--;
        }
        g_seen[slot].chan = chan;
        g_seen[slot].ts = ts;
        g_seen[slot].hash = hash;
        g_seen[slot].mask = 0;
    }
    {
        int before = mask_class(g_seen[slot].mask);
        int after;
        g_seen[slot].mask |= bit;
        after = mask_class(g_seen[slot].mask);
        if (before != after) {
            /* move the message from one bucket to another */
            if (before == 1) g_only_primary--;
            else if (before == 3) g_only_other--;
            else if (before == 2) g_both--;
            if (after == 1) g_only_primary++;
            else if (after == 3) g_only_other++;
            else g_both++;
        }
    }
    return g_seen[slot].mask == bit;
}

/* forward: the contacts block serves the client before the stream helpers are defined */
static int client_write_frame(const unsigned char *body, int len);
static void hub_stats(void);

/* ---------- contacts: the union of what every node knows ---------- */

#define MAX_CONTACTS      1024
#define CONTACT_MAX_BODY  176
#define CONTACT_PUB_OFF   1
#define CONTACT_TYPE_OFF  33
#define CONTACT_NAME_OFF  100
#define CONTACT_ADV_OFF   132
#define CONTACT_MIN       132

typedef struct {
    unsigned char body[CONTACT_MAX_BODY];
    int len;
    unsigned int adv;
    unsigned short mask;             /* bit i = node i knows this contact */
} contact_t;

static contact_t g_contacts[MAX_CONTACTS];
static int g_contacts_n = 0;
static unsigned int g_contacts_last = 0;
static int g_contacts_ready = 0;     /* at least one full dump was collected */
static int g_contacts_served = 0;    /* the client already received a union answer this session */
static DWORD g_contacts_built = 0;   /* when the last full dump ended */
static int g_refresh_done = 0;       /* the primary's END of the current refresh */
static DWORD g_refresh_t = 0;        /* when the current refresh was requested */
static unsigned short g_saved_mask[MAX_CONTACTS];  /* masks before the refresh cleared them */
static unsigned short g_ask_mask = 0;              /* nodes asked in the current refresh */
static unsigned short g_dump_done_mask = 0;        /* those whose dump already ended */
static DWORD g_refresh_deadline = 0;
static int g_contacts_n_before = 0;                /* the union size before the refresh */
static int g_dump_to_client = 0;     /* a fallback dump is on its way to the client */
static int g_wait_parked = 0;        /* a client contact request waits for the union */
static unsigned int g_wait_since = 0;
static DWORD g_wait_deadline = 0;

static unsigned int le32(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

/* A contact dump is still running on some live node: the union is not complete yet,
   serving it now would leave the client with a partial contact list. Stale dumps are
   dropped here so a silent node cannot block the client forever. */
static int contacts_dumps_pending(void)
{
    int i, n = 0;
    DWORD now = now_ms();
    for (i = 0; i < g_nodes; i++) {
        node_t *nd = &g_node[i];
        if (!nd->dump_pending) continue;
        if (nd->state != 2 || !nd->hs_ok ||
            (nd->dump_deadline && (int)(now - nd->dump_deadline) >= 0)) {
            nd->dump_pending = 0;
            continue;
        }
        n++;
    }
    return n;
}

/* merge one contact record; the freshest advert wins, the key is the identity.
   Returns 1 when the union changed (a new contact or a fresher record). */
static int contact_ingest(int node, const unsigned char *b, int n)
{
    unsigned int adv;
    int i;
    DWORD nw;
    if (n < CONTACT_MIN || b[0] != 0x03) return 0;
    /* A BLE dump of ~350 contacts takes ~25 s (measured live on Node_A), far longer
       than the 8 s TCP deadline. Every record is progress: push the fallback and
       refresh deadlines out while records keep arriving, or the hub gives up in the
       middle of the dump and forwards only the tail to the client. */
    nw = now_ms();
    if (g_ask_mask) g_refresh_deadline = nw + 5000;
    if (g_wait_parked) g_wait_deadline = nw + 5000;
    if (node >= 0 && node < g_nodes && g_node[node].dump_pending)
        g_node[node].dump_deadline = nw + 5000;
    /* the adv field ends at byte 135; a shorter record (an older firmware) still gets
       ingested, with adv 0 it just never wins over a fresher copy */
    adv = (n >= CONTACT_ADV_OFF + 4) ? le32(b + CONTACT_ADV_OFF) : 0;
    for (i = 0; i < g_contacts_n; i++) {
        if (memcmp(g_contacts[i].body + CONTACT_PUB_OFF, b + CONTACT_PUB_OFF, 32) != 0) continue;
        g_contacts[i].mask |= (unsigned short)(1u << node);
        if (adv >= g_contacts[i].adv && n <= CONTACT_MAX_BODY) {
            int changed = (adv > g_contacts[i].adv || n != g_contacts[i].len ||
                           memcmp(g_contacts[i].body, b, (size_t)n) != 0);
            memcpy(g_contacts[i].body, b, (size_t)n);
            g_contacts[i].len = n;
            g_contacts[i].adv = adv;
            if (adv > g_contacts_last) g_contacts_last = adv;
            return changed;
        }
        return 0;
    }
    if (g_contacts_n >= MAX_CONTACTS || n > CONTACT_MAX_BODY) return 0;
    memcpy(g_contacts[g_contacts_n].body, b, (size_t)n);
    g_contacts[g_contacts_n].len = n;
    g_contacts[g_contacts_n].adv = adv;
    g_contacts[g_contacts_n].mask = (unsigned short)(1u << node);
    if (adv > g_contacts_last) g_contacts_last = adv;
    g_contacts_n++;
    return 1;
}

/* answer a CMD_GET_CONTACTS from the merged table */
static void contacts_serve(unsigned int since)
{
    unsigned char start = 0x02;
    unsigned char end[5];
    int i, sent = 0;
    client_write_frame(&start, 1);
    for (i = 0; i < g_contacts_n; i++) {
        if (since && g_contacts[i].adv <= since) continue;
        client_write_frame(g_contacts[i].body, g_contacts[i].len);
        sent++;
    }
    end[0] = 0x04;
    end[1] = (unsigned char)(g_contacts_last & 0xFF);
    end[2] = (unsigned char)((g_contacts_last >> 8) & 0xFF);
    end[3] = (unsigned char)((g_contacts_last >> 16) & 0xFF);
    end[4] = (unsigned char)((g_contacts_last >> 24) & 0xFF);
    client_write_frame(end, 5);
    g_contacts_served = 1;
    logf_("contacts: served %d of %d (since=%u, last=%u)", sent, g_contacts_n, since,
          g_contacts_last);
}

/* ask every live node for its whole contact table; the union absorbs the records */
static void request_dumps(void)
{
    unsigned char req = CMD_GET_CONTACTS;
    int i, asked = 0;
    g_ask_mask = 0;
    g_dump_done_mask = 0;
    g_contacts_n_before = g_contacts_n;
    for (i = 0; i < g_nodes; i++)
        if (g_node[i].state == 2) g_ask_mask |= (unsigned short)(1u << i);
    /* forget who knew what only for the nodes that are about to tell us again: a node that
       is down keeps its bits, so its contacts are not removed behind its back */
    for (i = 0; i < g_contacts_n && i < MAX_CONTACTS; i++) {
        g_saved_mask[i] = g_contacts[i].mask;
        g_contacts[i].mask &= (unsigned short)~g_ask_mask;
    }
    for (i = 0; i < g_nodes; i++) {
        if (!(g_ask_mask & (1u << i))) continue;
        g_node[i].dump_pending = 1;
        g_node[i].dump_deadline = now_ms() + 8000;
        send_frame(&g_node[i], &req, 1);
        asked++;
    }
    g_refresh_done = 0;
    g_refresh_t = now_ms();
    g_refresh_deadline = now_ms() + 8000;
    logf_("contacts: refreshing the union from %d node(s)", asked);
}

/* every asked node has dumped: a contact no node lists any more is gone from the mesh */
static void prune_union(void)
{
    int i, out = 0, gone = 0;
    for (i = 0; i < g_contacts_n; i++) {
        if (g_contacts[i].mask == 0) { gone++; continue; }
        if (out != i) g_contacts[out] = g_contacts[i];
        out++;
    }
    g_contacts_n = out;
    if (gone)
        logf_("contacts: %d contact(s) unknown to every node, removed from the union", gone);
    /* the client merges by key and would keep the removed rows: a full dump is the only
       way to say "this is the whole list" (its END makes the client hide what is missing) */
    if (g_client != INVALID_SOCKET && (gone || out != g_contacts_n_before)) {
        if (g_wait_parked) g_wait_since = 0;   /* the waiting request becomes a full dump */
        else contacts_serve(0);
    }
}

/* ---------- client stream ---------- */

static int client_write_frame(const unsigned char *body, int len)
{
    if (g_client == INVALID_SOCKET) return 0;
    return outq_frame(&g_client_out, 0x3E, body, len);
}

static void backlog_add(const unsigned char *body, int len)
{
    int i;
    if (len > RXBUF) return;
    if (g_backlog_n < BACKLOG_MAX) i = g_backlog_n++;
    else {
        memmove(g_backlog[0], g_backlog[1], (size_t)(BACKLOG_MAX - 1) * RXBUF);
        memmove(g_backlog_len, g_backlog_len + 1, (size_t)(BACKLOG_MAX - 1) * sizeof(int));
        i = BACKLOG_MAX - 1;
    }
    memcpy(g_backlog[i], body, (size_t)len);
    g_backlog_len[i] = len;
}

static void backlog_flush(void)
{
    int i;
    if (!g_backlog_n) return;
    logf_("hub: flushing %d backlog frame(s)", g_backlog_n);
    for (i = 0; i < g_backlog_n; i++) client_write_frame(g_backlog[i], g_backlog_len[i]);
    g_backlog_n = 0;
}

static int inject(int node, const unsigned char *body, int len)
{
    unsigned char *wrap;
    int ok;
    if (len + 2 > RXBUF) return 0;
    wrap = (unsigned char *)malloc((size_t)len + 2);
    if (!wrap) return 0;
    wrap[0] = PKT_HUB_WRAP;
    wrap[1] = (unsigned char)node;
    memcpy(wrap + 2, body, (size_t)len);
    if (g_client != INVALID_SOCKET) {
        ok = client_write_frame(wrap, len + 2);
    } else {
        backlog_add(wrap, len + 2);
        ok = 0;
    }
    free(wrap);
    return ok;
}

static void send_node_self(int i);   /* defined with the client side */

/* ---------- optional identity layer: RAM key + passive echo recovery ----------
   Nothing in this block transmits. It asks the primary node for its private key once per
   connection (CMD_EXPORT_PRIVATE_KEY 0x17), keeps the X25519 scalar in RAM, and watches
   the PKT_LOG_RX bytes of every hub node for direct TXT_MSG packets addressed to the
   primary that still have hops ahead (the firmware drops them; the hub decrypts them and
   hands the client the frame the node would have produced at the end of the route). The
   ordinary receive path is untouched; if the firmware refuses or ignores the export the
   feature simply stays off for that session. */

static void echo_clear_key(const char *why)
{
    int had = g_main_key_ok;
    if (g_main_key_ok) {
        sec_zero(g_main_scalar, sizeof(g_main_scalar));
        g_main_key_ok = 0;
    }
    memset(g_main_pub, 0, sizeof(g_main_pub));
    g_main_pub_ok = 0;
    g_key_pending = 0;
    g_key_asked = 0;
    g_key_node = -1;
    g_main_node = -1;
    g_key_t = 0;
    if (why && had && g_ident_on)
        logf_("identity: main key wiped from RAM (%s)", why);
}

static int echo_set_pub(const unsigned char *self, int n)
{
    if (!self || n < 36) return 0;
    memcpy(g_main_pub, self + 4, 32);
    g_main_pub_ok = (g_main_pub[0] != 0 && g_main_pub[0] != 0xff);
    return g_main_pub_ok;
}

static void echo_request_key(int i)
{
    unsigned char cmd = 0x17;
    if (!g_ident_on || !g_main_pub_ok || g_main_key_ok || g_key_pending ||
        g_key_asked || i < 0 || i >= g_nodes || !node_up(&g_node[i]))
        return;
    send_frame(&g_node[i], &cmd, 1);
    g_key_pending = 1;
    g_key_asked = 1;
    g_key_node = i;
    g_key_t = now_ms() + 5000;
    logf_("identity: asking '%s' for its private key (RAM only, passive echo recovery)",
          g_node[i].name);
}

static void echo_tick(DWORD now)
{
    if (!g_ident_on || !g_key_pending) return;
    if ((int)(now - g_key_t) >= 0) {
        g_key_pending = 0;
        g_key_t = 0;
        logf_("identity: no private key answer from '%s' (export unsupported?); echo recovery stays off",
              (g_key_node >= 0 && g_key_node < g_nodes) ? g_node[g_key_node].name : g_node[g_primary].name);
    }
}

static int echo_handle_reply(int i, const unsigned char *b, int n)
{
    if (!g_ident_on || (i != g_primary && i != g_key_node)) return 0;
    if (b[0] == 0x0E) {
        if (!g_key_pending) return 0;       /* a client-requested export passes through */
        g_key_pending = 0;
        g_key_t = 0;
        if (n >= 65 && mc_dm_key_valid(b + 1)) {
            memcpy(g_main_scalar, b + 1, 32);
            g_main_key_ok = 1;
            g_main_node = i;
            logf_("identity: '%s' exported its key; echo recovery active (key in RAM only)",
                  g_node[i].name);
        } else {
            logf_("identity: '%s' exported a malformed key, ignored", g_node[i].name);
        }
        return 1;
    }
    if (b[0] == 0x0F) {
        if (!g_key_pending) return 0;
        g_key_pending = 0;
        g_key_t = 0;
        logf_("identity: '%s' refused private key export (disabled in firmware); echo recovery off",
              g_node[i].name);
        return 1;
    }
    return 0;
}

static int echo_seen_has(unsigned int chan, unsigned int ts, unsigned long long hash)
{
    int i;
    for (i = 0; i < g_echo_seen_n; i++)
        if (g_echo_seen[i].chan == chan && g_echo_seen[i].ts == ts &&
            g_echo_seen[i].hash == hash)
            return 1;
    return 0;
}

static void echo_seen_add(unsigned int chan, unsigned int ts, unsigned long long hash)
{
    int slot;
    if (g_echo_seen_n < ECHO_SEEN_MAX) slot = g_echo_seen_n++;
    else { slot = g_echo_seen_head; g_echo_seen_head = (g_echo_seen_head + 1) % ECHO_SEEN_MAX; }
    g_echo_seen[slot].chan = chan;
    g_echo_seen[slot].ts = ts;
    g_echo_seen[slot].hash = hash;
}

static int seen_known(unsigned int chan, unsigned int ts, unsigned long long hash)
{
    int i;
    for (i = 0; i < g_seen_n; i++)
        if (g_seen[i].chan == chan && g_seen[i].ts == ts &&
            g_seen[i].hash == hash && g_seen[i].mask != 0)
            return 1;
    return 0;
}

/* printable copy of the contact name, safe to put into a log line */
static void contact_display_name(const unsigned char *rec, int len, char *out, int cap)
{
    int lim = len - CONTACT_NAME_OFF, k, n = 0;
    if (lim > cap - 1) lim = cap - 1;
    if (lim < 0) lim = 0;
    for (k = 0; k < lim; k++) {
        unsigned char ch = rec[CONTACT_NAME_OFF + k];
        if (!ch) break;
        out[n++] = (ch >= 32 && ch < 127) ? (char)ch : '?';
    }
    if (n == 0) out[n++] = '?';
    out[n] = 0;
}

/* ---------- optional early ACK (huback=1, needs the identity layer) ---------- */

static unsigned char ack_rand_byte(void)
{
    unsigned int x = g_ack_rng;
    if (!x) x = 0x9E3779B9u;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    g_ack_rng = x;
    return (unsigned char)(x & 0xFF);
}

/* Client frames aimed at a node while the hub has a CMD_SEND_RAW_PACKET reply pending
   are held here and released once the raw FIFO drains. Without this an ordinary client
   command's PKT_OK/PKT_ERR reply could be eaten by raw_handle_reply (or the other way
   round) because the companion protocol carries no request id on 0x00/0x01. */
#define NODE_HOLD_MAX (64 * 1024)

static void node_hold_free(node_t *nd)
{
    free(nd->hold);
    nd->hold = NULL;
    nd->hold_len = 0;
    nd->hold_cap = 0;
}

static void node_hold_clear(node_t *nd)
{
    nd->hold_len = 0;
}

static int node_hold_client_frame(node_t *nd, const unsigned char *body, int len)
{
    int need, nc;
    unsigned char *nb;
    if (!nd || !body || len < 0 || len > RXBUF - 3) return 0;
    need = 3 + len;
    if (nd->hold_len + need > NODE_HOLD_MAX) {
        logf_("hub: '%s' client frame backlog full, dropping 0x%02x",
              nd->name, body[0]);
        return 0;
    }
    if (nd->hold_len + need > nd->hold_cap) {
        nc = nd->hold_cap ? nd->hold_cap : 4096;
        while (nc < nd->hold_len + need) {
            if (nc >= NODE_HOLD_MAX / 2) { nc = NODE_HOLD_MAX; break; }
            nc *= 2;
        }
        if (nc > NODE_HOLD_MAX) nc = NODE_HOLD_MAX;
        nb = (unsigned char *)realloc(nd->hold, (size_t)nc);
        if (!nb) return 0;
        nd->hold = nb;
        nd->hold_cap = nc;
    }
    nd->hold[nd->hold_len] = 0x3C;
    nd->hold[nd->hold_len + 1] = (unsigned char)(len & 0xFF);
    nd->hold[nd->hold_len + 2] = (unsigned char)((len >> 8) & 0xFF);
    memcpy(nd->hold + nd->hold_len + 3, body, (size_t)len);
    nd->hold_len += need;
    return 1;
}

static void node_flush_hold(node_t *nd)
{
    if (!nd || nd->raw_n > 0) return;
    while (nd->hold_len >= 3) {
        int len;
        if (nd->hold[0] != 0x3C) {
            memmove(nd->hold, nd->hold + 1, (size_t)(--nd->hold_len));
            continue;
        }
        len = (int)nd->hold[1] | ((int)nd->hold[2] << 8);
        if (len > RXBUF - 3 || nd->hold_len < 3 + len) break;
        send_frame(nd, nd->hold + 3, len);
        memmove(nd->hold, nd->hold + 3 + len, (size_t)(nd->hold_len - 3 - len));
        nd->hold_len -= 3 + len;
    }
}

static int node_send_client_frame(node_t *nd, const unsigned char *body, int len)
{
    if (!nd) return 0;
    if (nd->raw_n > 0) return node_hold_client_frame(nd, body, len);
    return send_frame(nd, body, len) == 0;
}

/* Wrapped client frames (settings, channel queries, clock, device info) aimed at a
   node through the hub are paced: a burst of 40 GET_CHANNEL frames at 4 ms wedged
   Offband 1.7.1 into a 15 s silent link + reset loop (measured 29.12.2026). The queue
   lives on the hub thread and sends one frame per NODE_CLIENT_GAP_MS, so node reads
   keep running between frames and a slow firmware is not flooded. */
static void node_cq_free(node_t *nd)
{
    free(nd->cq);
    nd->cq = NULL;
    nd->cq_len = 0;
    nd->cq_cap = 0;
}

static void node_cq_clear(node_t *nd)
{
    nd->cq_len = 0;
}

static int node_cq_push(node_t *nd, const unsigned char *body, int len)
{
    int need, nc;
    unsigned char *nb;
    if (!nd || !body || len < 0 || len > RXBUF - 3) return 0;
    need = 3 + len;
    if (nd->cq_len + need > NODE_HOLD_MAX) {
        logf_("hub: '%s' paced client backlog full, dropping 0x%02x", nd->name, body[0]);
        return 0;
    }
    if (nd->cq_len + need > nd->cq_cap) {
        nc = nd->cq_cap ? nd->cq_cap : 4096;
        while (nc < nd->cq_len + need) {
            if (nc >= NODE_HOLD_MAX / 2) { nc = NODE_HOLD_MAX; break; }
            nc *= 2;
        }
        if (nc > NODE_HOLD_MAX) nc = NODE_HOLD_MAX;
        nb = (unsigned char *)realloc(nd->cq, (size_t)nc);
        if (!nb) return 0;
        nd->cq = nb;
        nd->cq_cap = nc;
    }
    nd->cq[nd->cq_len] = 0x3C;
    nd->cq[nd->cq_len + 1] = (unsigned char)(len & 0xFF);
    nd->cq[nd->cq_len + 2] = (unsigned char)((len >> 8) & 0xFF);
    memcpy(nd->cq + nd->cq_len + 3, body, (size_t)len);
    nd->cq_len += need;
    return 1;
}

static DWORD node_client_gap(const node_t *nd)
{
    return (DWORD)(nd->client_gap ? nd->client_gap : NODE_CLIENT_GAP_MS);
}

/* A node that went silent or lost half a frame is a slow/weak firmware: double the
   pause between wrapped client frames for the rest of this hub session. */
static void node_pace_slow(node_t *nd)
{
    unsigned int g;
    if (!nd) return;
    g = nd->client_gap ? nd->client_gap : NODE_CLIENT_GAP_MS;
    if (g >= NODE_CLIENT_GAP_MAX) return;
    g *= 2;
    if (g > NODE_CLIENT_GAP_MAX) g = NODE_CLIENT_GAP_MAX;
    nd->client_gap = g;
    logf_("node '%s': client frame gap raised to %u ms", nd->name, g);
}

static int node_queue_client_frame(node_t *nd, const unsigned char *body, int len)
{
    DWORD now;
    if (!nd) return 0;
    if (nd->raw_n > 0) return node_hold_client_frame(nd, body, len);
    now = now_ms();
    if (nd->cq_len == 0 && (!nd->cq_t || (DWORD)(now - nd->cq_t) >= node_client_gap(nd))) {
        int ok = send_frame(nd, body, len) == 0;
        if (ok) nd->cq_t = now_ms();
        return ok;
    }
    return node_cq_push(nd, body, len);
}

static void node_cq_flush(node_t *nd, DWORD now)
{
    int len;
    if (!nd || nd->state != 2 || nd->raw_n > 0 || nd->hold_len > 0 || nd->cq_len < 3) return;
    if (nd->cq_t && (DWORD)(now - nd->cq_t) < node_client_gap(nd)) return;
    if (nd->cq[0] != 0x3C) { node_cq_clear(nd); return; }
    len = (int)nd->cq[1] | ((int)nd->cq[2] << 8);
    if (len > RXBUF - 3 || nd->cq_len < 3 + len) { node_cq_clear(nd); return; }
    if (send_frame(nd, nd->cq + 3, len) == 0) nd->cq_t = now_ms();
    memmove(nd->cq, nd->cq + 3 + len, (size_t)(nd->cq_len - 3 - len));
    nd->cq_len -= 3 + len;
}

/* ---------- raw command queue: early ACKs and raw DMs share one reply FIFO ---------- */

static int raw_q_push(node_t *nd, int kind, int ctx)
{
    if (!nd || nd->raw_n < 0 || nd->raw_n >= RAW_Q_MAX) return 0;
    if (nd->raw_n == 0) nd->raw_t = now_ms() + ACK_REPLY_MS;
    nd->raw_kind[nd->raw_n] = (unsigned char)kind;
    nd->raw_ctx[nd->raw_n] = (unsigned char)ctx;
    nd->raw_n++;
    return 1;
}

static void raw_q_pop(node_t *nd, int *kind, int *ctx)
{
    int k;
    if (kind) *kind = nd->raw_kind[0];
    if (ctx) *ctx = nd->raw_ctx[0];
    for (k = 0; k + 1 < nd->raw_n; k++) {
        nd->raw_kind[k] = nd->raw_kind[k + 1];
        nd->raw_ctx[k] = nd->raw_ctx[k + 1];
    }
    if (nd->raw_n > 0) nd->raw_n--;
    if (nd->raw_n == 0) nd->raw_t = 0;
}

static void raw_client_send(int route, const unsigned char *body, int len)
{
    if (route >= 0) inject(route, body, len);
    else client_write_frame(body, len);
}

static int pick_tx_node(int prefer_idx);   /* the one radio-choice rule, defined below */
static int node_hash_bytes(int idx);

/* Build the ACK for a recovered echo and hand it to a capable node (primary first)
   as [0x41][priority 0][raw packet]. The ACK is signed by the main identity in RAM,
   not by the transmitting node, so it also works while the original primary is down;
   route is the contact's stored direct path when known, otherwise a plain flood. */
static void ack_send_echo(int ci, const unsigned char *plain, int plain_len,
                          int text_len, const unsigned char *pub)
{
    const unsigned char *rec;
    unsigned char ack[6], pkt[96], frame[100];
    char cname[33];
    int pl, hops = 0, width = 1, direct = 0, n, ni;

    if (!g_ack_on || !plain || !pub || ci < 0 || ci >= g_contacts_n) return;
    ni = pick_tx_node(-1);
    if (ni < 0) return;
    rec = g_contacts[ci].body;
    if (g_contacts[ci].len < CONTACT_MIN) return;
    if (mc_dm_ack_hash(plain, plain_len, text_len, pub, ack_rand_byte(), ack) != 6) return;
    pl = rec[MC_CONTACT_PATHLEN_OFF];
    if (pl != 0xFF) {
        int h = pl & 0x3F, w = ((pl >> 6) & 0x03) + 1, pb = h * w;
        if (w >= 1 && w <= 4 && h <= 63 && pb <= MC_PATH_MAX &&
            MC_CONTACT_PATH_OFF + pb <= CONTACT_NAME_OFF &&
            g_contacts[ci].len >= MC_CONTACT_PATH_OFF + pb) {
            direct = 1;
            hops = h;
            width = w;
        }
    }
    n = mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, direct ? 0 : 1, hops, width,
                            direct ? (rec + MC_CONTACT_PATH_OFF) : NULL,
                            g_scope_on ? g_scope_key : NULL, node_hash_bytes(ni));
    if (n <= 0 || n + 2 > (int)sizeof(frame)) return;
    if (!raw_q_push(&g_node[ni], 0, 0)) return;
    frame[0] = CMD_SEND_RAW_PACKET;
    frame[1] = 0x00;                        /* priority 0, as the node sends ACKs */
    memcpy(frame + 2, pkt, (size_t)n);
    send_frame(&g_node[ni], frame, n + 2);
    g_cnt_ack++;
    contact_display_name(rec, g_contacts[ci].len, cname, (int)sizeof(cname));
    if (direct) {
        if (hops > 0)
            logf_("ack: early ACK for '%s' sent via '%s' (direct, %d hop(s), width %d)",
                  cname, g_node[ni].name, hops, width);
        else
            logf_("ack: early ACK for '%s' sent via '%s' (direct, 0 hops)",
                  cname, g_node[ni].name);
    } else {
        logf_("ack: early ACK for '%s' sent via '%s' (flood, route unknown)",
              cname, g_node[ni].name);
    }
}

/* ---------- one rule for every packet the hub puts on the air itself ---------- */

/* Average SNR (dB) of the radio-log frames a node heard, or -1e9 with fewer than 10
   frames (not enough history to judge a radio by). This is RX SNR of the node's own
   radio: it says how well that node hears the mesh, not how the mesh hears it. */
static double raw_node_snr_db(const node_t *nd)
{
    if (!nd || nd->frames < 10) return -1e9;
    return (double)nd->snr4_sum / (double)nd->frames / 4.0;
}

/* Choice of transmitter for raw ACK, raw DM and raw channel alike: an up node that
   supports CMD_SEND_RAW_PACKET, with the primary as the default. Another node wins
   only when it has at least 10 RX frames and its average SNR is better than the
   primary's by 1.5 dB (hysteresis); while the primary has fewer than 10 frames a node
   with history wins. prefer_idx is a hard override (chanvia) while it is usable.
   The old split (only raw channels looked at SNR, DM/ACK always went primary first)
   is gone: every hub-built packet follows this one rule. */
static int pick_tx_node(int prefer_idx)
{
    int i, first = -1, best = -1, primary_ok;
    double bs = -1e9;
    if (prefer_idx >= 0 && prefer_idx < g_nodes && node_up(&g_node[prefer_idx]) &&
        !g_node[prefer_idx].raw_unsupported)
        return prefer_idx;
    for (i = 0; i < g_nodes; i++) {
        double s;
        if (!node_up(&g_node[i]) || g_node[i].raw_unsupported) continue;
        if (first < 0) first = i;
        s = raw_node_snr_db(&g_node[i]);
        if (s > -1e8 && s > bs) { bs = s; best = i; }
    }
    if (first < 0) return -1;
    primary_ok = (g_primary >= 0 && g_primary < g_nodes && node_up(&g_node[g_primary]) &&
                  !g_node[g_primary].raw_unsupported);
    if (best < 0) return primary_ok ? g_primary : first;   /* nobody has history */
    if (!primary_ok || best == g_primary) return best;
    {   double ps = raw_node_snr_db(&g_node[g_primary]);
        if (ps > -1e8 && bs - ps < 1.5) return g_primary;  /* hysteresis: primary stays */
    }
    return best;
}

/* Path hash width in bytes (1..3) to use for a flood packet transmitted by node idx:
   its own DEVICE_INFO value, else the primary's, else any known node's, else the old
   2-byte default (firmware that does not report the field). */
static int node_hash_bytes(int idx)
{
    int i;
    if (idx >= 0 && idx < g_nodes && g_node[idx].path_hash >= 1 && g_node[idx].path_hash <= 3)
        return g_node[idx].path_hash;
    if (g_primary >= 0 && g_primary < g_nodes && g_node[g_primary].path_hash >= 1 &&
        g_node[g_primary].path_hash <= 3)
        return g_node[g_primary].path_hash;
    for (i = 0; i < g_nodes; i++)
        if (g_node[i].path_hash >= 1 && g_node[i].path_hash <= 3) return g_node[i].path_hash;
    return 2;
}

/* ---------- optional raw DM send as the main identity (hubsend=1 / hub.ini send=1) ---------- */

static int raw_offer_to_node(int ctx_idx, int node_idx)
{
    raw_tx_t *t = &g_raw_tx[ctx_idx];
    unsigned char frame[MC_TX_MAX + 4];
    if (!t->used || node_idx < 0 || node_idx >= g_nodes || !node_up(&g_node[node_idx])) return 0;
    if (g_node[node_idx].raw_unsupported) return 0;
    if (t->pkt_len <= 0 || t->pkt_len + 2 > (int)sizeof(frame)) return 0;
    if (!raw_q_push(&g_node[node_idx], 1, ctx_idx)) return 0;
    t->state = 1;
    t->node_idx = node_idx;
    frame[0] = CMD_SEND_RAW_PACKET;
    frame[1] = t->priority;
    memcpy(frame + 2, t->pkt, (size_t)t->pkt_len);
    send_frame(&g_node[node_idx], frame, t->pkt_len + 2);
    if (t->is_chan)
        logf_("rawchan: channel '%s' offered to '%s' (flood, slot %d)", t->cname,
              g_node[node_idx].name, t->chan_slot);
    else
        logf_("rawsend: DM for '%s' offered to '%s' (%s)", t->cname, g_node[node_idx].name,
              t->priority ? "flood" : "direct");
    return 1;
}

/* Standard companion send, keeping the route the client expects: wrapped sends
   keep their 0xA2 destination node, unwrapped ones go to the primary. */
static void raw_tx_fallback(int ctx_idx)
{
    raw_tx_t *t = &g_raw_tx[ctx_idx];
    if (!t->used) return;
    if (t->is_chan) g_cnt_chanfb++; else g_cnt_dmfb++;
    if (t->client_route >= 0) {
        if (t->client_route < g_nodes && node_up(&g_node[t->client_route])) {
            logf_(t->is_chan ? "rawchan: channel '%s' falls back to standard send via '%s'"
                             : "rawsend: DM for '%s' falls back to standard send via '%s'",
                  t->cname, g_node[t->client_route].name);
            node_send_client_frame(&g_node[t->client_route], t->cmd, t->cmd_len);
        } else {
            unsigned char err[4];
            err[0] = PKT_HUB_ERROR; err[1] = (unsigned char)t->client_route;
            err[2] = 1; err[3] = (unsigned char)(t->is_chan ? CMD_SEND_CHANNEL_TXT : CMD_SEND_TXT_MSG);
            client_write_frame(err, 4);
            logf_(t->is_chan ? "rawchan: channel '%s' dropped (route node is down)"
                             : "rawsend: DM for '%s' dropped (route node is down)", t->cname);
        }
    } else if (g_primary >= 0 && g_primary < g_nodes && node_up(&g_node[g_primary])) {
        logf_(t->is_chan ? "rawchan: channel '%s' falls back to standard send via '%s'"
                         : "rawsend: DM for '%s' falls back to standard send via '%s'",
              t->cname, g_node[g_primary].name);
        node_send_client_frame(&g_node[g_primary], t->cmd, t->cmd_len);
    } else {
        unsigned char err[4];
        err[0] = PKT_HUB_ERROR; err[1] = (unsigned char)(g_primary < 0 ? 0xFF : g_primary);
        err[2] = 1; err[3] = (unsigned char)(t->is_chan ? CMD_SEND_CHANNEL_TXT : CMD_SEND_TXT_MSG);
        client_write_frame(err, 4);
        logf_(t->is_chan ? "rawchan: channel '%s' dropped (primary is down)"
                         : "rawsend: DM for '%s' dropped (primary is down)", t->cname);
    }
    t->used = 0;
}

/* Raw send failed before anything was accepted: why 1 = unsupported command (try
   the next capable node), 0 = other ERR, 2 = node reply timeout, 3 = node closed. */
static void raw_tx_fail(int ctx_idx, int why, int code)
{
    raw_tx_t *t;
    int ni;
    if (ctx_idx < 0 || ctx_idx >= RAW_TX_MAX) return;
    t = &g_raw_tx[ctx_idx];
    if (!t->used || t->state != 1) return;
    if (why == 1) {
        ni = pick_tx_node(-1);
        if (ni >= 0) {
            logf_("rawsend: '%s' does not support CMD_SEND_RAW_PACKET (ERR code %d); retrying via '%s'",
                  g_node[t->node_idx].name, code, g_node[ni].name);
            if (raw_offer_to_node(ctx_idx, ni)) return;
        }
    }
    if (why == 0) {
        if (t->is_chan)
            logf_("rawchan: '%s' refused raw channel '%s' (ERR code %d)",
                  g_node[t->node_idx].name, t->cname, code);
        else
            logf_("rawsend: '%s' refused raw DM for '%s' (ERR code %d)", g_node[t->node_idx].name, t->cname, code);
    } else if (why == 2) {
        if (t->is_chan)
            logf_("rawchan: no answer to CMD_SEND_RAW_PACKET from '%s' for channel '%s'",
                  g_node[t->node_idx].name, t->cname);
        else
            logf_("rawsend: no answer to CMD_SEND_RAW_PACKET from '%s' for '%s'",
                  g_node[t->node_idx].name, t->cname);
    } else if (why == 3) {
        if (t->is_chan)
            logf_("rawchan: link '%s' closed while channel '%s' was in flight",
                  g_node[t->node_idx].name, t->cname);
        else
            logf_("rawsend: link '%s' closed while DM for '%s' was in flight",
                  g_node[t->node_idx].name, t->cname);
    }
    raw_tx_fallback(ctx_idx);
}

static void raw_tx_accepted(int ctx_idx)
{
    raw_tx_t *t = &g_raw_tx[ctx_idx];
    unsigned char msg[10];
    unsigned int tag, tmo = 15000u;
    if (!t->used || t->state != 1) return;
    tag = ++g_raw_tag;
    if (!tag) tag = ++g_raw_tag;
    t->tag = tag;
    t->state = 2;
    t->t_sent = GetTickCount();
    msg[0] = PKT_MSG_SENT;
    msg[1] = 0;
    msg[2] = (unsigned char)(tag & 0xFF);
    msg[3] = (unsigned char)((tag >> 8) & 0xFF);
    msg[4] = (unsigned char)((tag >> 16) & 0xFF);
    msg[5] = (unsigned char)((tag >> 24) & 0xFF);
    if (t->is_chan) {
        unsigned char okf[1];
        tmo = 0;                       /* channel messages report no delivery timeout */
        msg[6] = msg[7] = msg[8] = msg[9] = 0;
        raw_client_send(t->client_route, msg, 10);
        okf[0] = PKT_OK;               /* the node's usual answer to CMD_SEND_CHANNEL_TXT */
        raw_client_send(t->client_route, okf, 1);
        g_cnt_chansent++;
        logf_("rawchan: channel '%s' accepted by '%s' (tag=%08x, flood, slot %d)",
              t->cname, g_node[t->node_idx].name, tag, t->chan_slot);
        return;
    }
    msg[6] = (unsigned char)(tmo & 0xFF);
    msg[7] = (unsigned char)((tmo >> 8) & 0xFF);
    msg[8] = (unsigned char)((tmo >> 16) & 0xFF);
    msg[9] = (unsigned char)((tmo >> 24) & 0xFF);
    raw_client_send(t->client_route, msg, 10);
    g_cnt_dmsent++;
    logf_("rawsend: DM for '%s' accepted by '%s' (tag=%08x, %s, attempt %d)",
          t->cname, g_node[t->node_idx].name, tag,
          t->priority ? "flood" : "direct", t->attempt);
}

/* 0x00 OK / 0x01 ERR [code] reply to a hub-sent CMD_SEND_RAW_PACKET. The queue is
   FIFO because the firmware answers commands in order. */
static int raw_handle_reply(int i, const unsigned char *b, int n)
{
    node_t *nd;
    int kind = 0, ctx = 0, ok, code;
    if (!g_ack_on && !g_send_on && !g_chanraw_on) return 0;
    if (i < 0 || i >= g_nodes) return 0;
    nd = &g_node[i];
    if (nd->raw_n <= 0) return 0;
    if (b[0] != PKT_OK && b[0] != PKT_ERR) return 0;
    ok = (b[0] == PKT_OK);
    code = ok ? 0 : ((n >= 2) ? (int)b[1] : -1);
    if (ok) {
        raw_q_pop(nd, &kind, &ctx);
        if (kind == 0)
            logf_("ack: '%s' accepted early ACK packet (%d reply(ies) still pending)",
                  nd->name, nd->raw_n);
        else
            raw_tx_accepted(ctx);
        node_flush_hold(nd);
        return 1;
    }
    if (code == 1 || code < 0) {
        unsigned char kinds[RAW_Q_MAX], ctxs[RAW_Q_MAX];
        int cnt = nd->raw_n, k;
        for (k = 0; k < cnt; k++) { kinds[k] = nd->raw_kind[k]; ctxs[k] = nd->raw_ctx[k]; }
        nd->raw_n = 0;
        nd->raw_t = 0;
        nd->raw_unsupported = 1;
        logf_("rawsend: '%s' does not support CMD_SEND_RAW_PACKET (ERR code %d); raw commands off for this link",
              nd->name, code);
        for (k = 0; k < cnt; k++) {
            if (kinds[k] == 0)
                logf_("ack: pending early ACK via '%s' dropped (raw unsupported)", nd->name);
            else
                raw_tx_fail(ctxs[k], 1, code);
        }
        node_flush_hold(nd);
        return 1;
    }
    raw_q_pop(nd, &kind, &ctx);
    if (kind == 0) {
        if (code == 3) logf_("ack: early ACK via '%s' refused: packet table full", nd->name);
        else logf_("ack: early ACK via '%s' refused (ERR code %d)", nd->name, code);
    } else {
        raw_tx_fail(ctx, 0, code);
    }
    node_flush_hold(nd);
    return 1;
}

/* A raw DM waiting for the peer's ACK is dropped after the same 15 s the client
   was told to wait: by then the client has timed out and retries with a new attempt
   (a new flags byte and a new ACK hash); a late ACK for the old attempt is useless. */
static void raw_tx_prune(void)
{
    DWORD now = GetTickCount();
    int k;
    for (k = 0; k < RAW_TX_MAX; k++) {
        raw_tx_t *t = &g_raw_tx[k];
        if (t->used && t->state == 2 && (DWORD)(now - t->t_sent) >= RAW_TX_ACK_MS)
            t->used = 0;
    }
}

static void raw_tick(DWORD now)
{
    int i;
    if (!g_ack_on && !g_send_on && !g_chanraw_on) return;
    raw_tx_prune();
    for (i = 0; i < g_nodes; i++) {
        node_t *nd = &g_node[i];
        if (nd->raw_n > 0 && nd->raw_t && (int)(now - nd->raw_t) >= 0) {
            unsigned char kinds[RAW_Q_MAX], ctxs[RAW_Q_MAX];
            int cnt = nd->raw_n, k;
            for (k = 0; k < cnt; k++) { kinds[k] = nd->raw_kind[k]; ctxs[k] = nd->raw_ctx[k]; }
            nd->raw_n = 0;
            nd->raw_t = 0;
            for (k = 0; k < cnt; k++) {
                if (kinds[k] == 0)
                    logf_("ack: no answer to CMD_SEND_RAW_PACKET from '%s' (early ACK skipped)", nd->name);
                else
                    raw_tx_fail(ctxs[k], 2, 0);
            }
            node_flush_hold(nd);
        }
    }
}

static int raw_contact_by_prefix(const unsigned char *pfx)
{
    int i, hit = -1, cnt = 0;
    for (i = 0; i < g_contacts_n; i++) {
        const unsigned char *rec = g_contacts[i].body;
        if (g_contacts[i].len < CONTACT_MIN) continue;
        if (memcmp(rec + CONTACT_PUB_OFF, pfx, 6) == 0) { hit = i; cnt++; }
    }
    return cnt == 1 ? hit : -1;
}

/* Turn a client's plain TEXT CMD_SEND_TXT_MSG into the raw TXT_MSG packet as the
   main identity: [ts][flags][text] encrypted for the peer, route from the contact
   record (direct when known, else plain flood). Returns 0 when the hub must leave
   the command to the ordinary companion path (not a plain DM, unknown contact,
   bad size, key not ready, layer off). */
static int raw_build_dm(const unsigned char *cmd, int clen, int hash_node, raw_tx_t *t)
{
    const unsigned char *rec, *pub;
    unsigned char plain[256], secret[32], sealed[512], ack[6];
    int ci, type, attempt, text_len, pl, hops = 0, width = 1, direct = 0, path_bytes = 0;
    int blocks, packet_len, off, n, flood_pl;
    unsigned int ts;

    if (!g_send_on || !g_ident_on || !g_main_key_ok || !g_main_pub_ok) return 0;
    if (!cmd || clen < 14 || cmd[0] != CMD_SEND_TXT_MSG) return 0;
    type = cmd[1];
    attempt = cmd[2];
    if (type != 0) return 0;                    /* only plain DMs; CLI/room commands stay standard */
    ts = (unsigned int)cmd[3] | ((unsigned int)cmd[4] << 8) |
         ((unsigned int)cmd[5] << 16) | ((unsigned int)cmd[6] << 24);
    text_len = clen - 13;
    if (text_len <= 0 || text_len > MC_TEXT_MAX) return 0;
    if (memchr(cmd + 13, 0, (size_t)text_len)) return 0;
    ci = raw_contact_by_prefix(cmd + 7);
    if (ci < 0) return 0;
    rec = g_contacts[ci].body;
    pub = rec + CONTACT_PUB_OFF;
    pl = rec[MC_CONTACT_PATHLEN_OFF];
    if (pl != 0xFF) {
        int h = pl & 0x3F, w = ((pl >> 6) & 0x03) + 1, pb = h * w;
        if (w >= 1 && w <= 4 && h <= 63 && pb <= MC_PATH_MAX &&
            MC_CONTACT_PATH_OFF + pb <= CONTACT_NAME_OFF &&
            g_contacts[ci].len >= MC_CONTACT_PATH_OFF + pb) {
            direct = 1;
            hops = h;
            width = w;
            path_bytes = pb;
        }
    }
    flood_pl = (unsigned char)((node_hash_bytes(hash_node) - 1) << 6);
    blocks = (5 + text_len + 15) / 16;
    packet_len = 1 + 1 + path_bytes + 1 + 1 + 2 + blocks * 16;
    if (packet_len + 2 > MC_TX_MAX) return 0;   /* cannot fit the companion raw command */
    memset(plain, 0, sizeof(plain));
    plain[0] = (unsigned char)(ts & 0xFF);
    plain[1] = (unsigned char)((ts >> 8) & 0xFF);
    plain[2] = (unsigned char)((ts >> 16) & 0xFF);
    plain[3] = (unsigned char)((ts >> 24) & 0xFF);
    plain[4] = (unsigned char)((type << 2) | (attempt & 0x03));
    memcpy(plain + 5, cmd + 13, (size_t)text_len);
    if (!mc_dm_shared(g_main_scalar, pub, secret)) {
        sec_zero(plain, sizeof(plain));
        return 0;
    }
    n = mc_dm_seal(secret, plain, 5 + text_len, sealed, (int)sizeof(sealed));
    sec_zero(secret, sizeof(secret));
    if (n != 2 + blocks * 16) {
        sec_zero(plain, sizeof(plain));
        sec_zero(sealed, sizeof(sealed));
        return 0;
    }
    if (mc_dm_ack_hash(plain, 5 + text_len, text_len, g_main_pub, 0, ack) != 6) {
        sec_zero(plain, sizeof(plain));
        sec_zero(sealed, sizeof(sealed));
        return 0;
    }
    off = 0;
    if (direct) {
        t->pkt[off++] = (unsigned char)((0x02 << 2) | 0x02);
        t->pkt[off++] = (unsigned char)(((width - 1) << 6) | (hops & 0x3F));
        if (path_bytes > 0) {
            memcpy(t->pkt + off, rec + MC_CONTACT_PATH_OFF, (size_t)path_bytes);
            off += path_bytes;
        }
        t->pkt[off++] = pub[0];
        t->pkt[off++] = g_main_pub[0];
        memcpy(t->pkt + off, sealed, (size_t)n);
        off += n;
    } else {
        unsigned char pbuf[MC_TX_MAX + 8];
        int plen = 2 + n;
        if (plen > (int)sizeof(pbuf)) {
            sec_zero(plain, sizeof(plain));
            sec_zero(sealed, sizeof(sealed));
            return 0;
        }
        pbuf[0] = pub[0];
        pbuf[1] = g_main_pub[0];
        memcpy(pbuf + 2, sealed, (size_t)n);
        if (g_scope_on) {
            int code = mc_transport_code(g_scope_key, 0x02, pbuf, plen);
            if (6 + plen + 2 > MC_TX_MAX || 6 + plen > (int)sizeof(t->pkt)) {
                sec_zero(plain, sizeof(plain));
                sec_zero(sealed, sizeof(sealed));
                return 0;
            }
            t->pkt[0] = (unsigned char)((0x02 << 2) | 0x00);   /* TXT_MSG transport flood */
            t->pkt[1] = (unsigned char)(code & 0xFF);
            t->pkt[2] = (unsigned char)((code >> 8) & 0xFF);
            t->pkt[3] = 0;
            t->pkt[4] = 0;
            t->pkt[5] = (unsigned char)flood_pl;
            memcpy(t->pkt + 6, pbuf, (size_t)plen);
            off = 6 + plen;
        } else {
            if (2 + plen + 2 > MC_TX_MAX || 2 + plen > (int)sizeof(t->pkt)) {
                sec_zero(plain, sizeof(plain));
                sec_zero(sealed, sizeof(sealed));
                return 0;
            }
            t->pkt[0] = (unsigned char)((0x02 << 2) | 0x01);
            t->pkt[1] = (unsigned char)flood_pl;   /* flood, transmitter's hash width, 0 hops */
            memcpy(t->pkt + 2, pbuf, (size_t)plen);
            off = 2 + plen;
        }
    }
    t->pkt_len = off;
    t->priority = direct ? 0x00 : 0x01;
    t->ts = ts;
    t->attempt = attempt;
    memcpy(t->ack_expected, ack, 4);
    t->ack_expected[4] = ack[4];
    contact_display_name(rec, g_contacts[ci].len, t->cname, (int)sizeof(t->cname));
    sec_zero(plain, sizeof(plain));
    sec_zero(sealed, sizeof(sealed));
    return 1;
}

/* Returns 1 when the hub took this CMD_SEND_TXT_MSG over (raw send started, or a
   standard fallback was sent instead); 0 lets client_read route it the old way. */
static int raw_send_intercept(int client_route, const unsigned char *cmd, int clen)
{
    int i, ctx = -1, ni;
    raw_tx_t *t;
    if (!g_send_on || client_route >= g_nodes) return 0;
    for (i = 0; i < RAW_TX_MAX; i++)
        if (!g_raw_tx[i].used) { ctx = i; break; }
    if (ctx < 0) {
        raw_tx_prune();
        for (i = 0; i < RAW_TX_MAX; i++)
            if (!g_raw_tx[i].used) { ctx = i; break; }
    }
    if (ctx < 0) return 0;
    t = &g_raw_tx[ctx];
    if (clen <= 0 || clen > (int)sizeof(t->cmd)) return 0;
    memset(t, 0, sizeof(*t));
    t->client_route = client_route;
    t->cmd_len = clen;
    memcpy(t->cmd, cmd, (size_t)clen);
    ni = pick_tx_node(-1);
    if (ni < 0) return 0;
    if (!raw_build_dm(cmd, clen, ni, t)) return 0;
    t->used = 1;
    if (!raw_offer_to_node(ctx, ni)) { t->used = 0; return 0; }
    return 1;
}

/* ---------- optional raw channel send (hubchan=1 / hub.ini chanraw=1) ----------
   The hub caches, in RAM only, the channel slots each node reports in CHANNEL_INFO
   (0x12): name and 16-byte PSK. A client CMD_SEND_CHANNEL_TXT for a cached slot is
   built here as a GRP_TXT flood packet with 2-byte path hashes and sent through the
   addressed node (wrapped target) or a capable node (primary stream) via
   CMD_SEND_RAW_PACKET. Unknown slots, oversized texts and refusals fall back to the
   ordinary companion send. */

static void raw_chan_learn(int i, const unsigned char *b, int n)
{
    mc_channel_t ch;
    node_t *nd;
    int changed, z, any = 0;
    if (i < 0 || i >= g_nodes) return;
    if (!mc_channel_parse(b, n, &ch)) return;
    if (ch.index < 0 || ch.index >= HUB_CHANS) return;
    nd = &g_node[i];
    for (z = 0; z < MC_CHAN_SECRET; z++)
        if (ch.secret[z]) any = 1;
    if (!ch.name[0] || !any) {
        nd->ch_ok[ch.index] = 0;
        nd->ch_name[ch.index][0] = 0;
        return;
    }
    changed = !nd->ch_ok[ch.index] ||
              memcmp(nd->ch_sec[ch.index], ch.secret, MC_CHAN_SECRET) != 0 ||
              strncmp(nd->ch_name[ch.index], ch.name, 32) != 0;
    nd->ch_ok[ch.index] = 1;
    memcpy(nd->ch_sec[ch.index], ch.secret, MC_CHAN_SECRET);
    strncpy(nd->ch_name[ch.index], ch.name, 32);
    nd->ch_name[ch.index][32] = 0;
    if (changed && g_chanraw_on)
        logf_("rawchan: channel '%s' (slot %d) learned from '%s'",
              nd->ch_name[ch.index], ch.index, nd->name);
}

static int raw_build_chan(const unsigned char *cmd, int clen, int node_idx, int hash_bytes, raw_tx_t *t)
{
    node_t *nd;
    int slot, text_len, n, tl;
    unsigned int ts;
    char text[256];
    if (!g_chanraw_on || !cmd || clen < 8 || cmd[0] != CMD_SEND_CHANNEL_TXT) return 0;
    if (node_idx < 0 || node_idx >= g_nodes) return 0;
    nd = &g_node[node_idx];
    slot = cmd[2];
    if (slot < 0 || slot >= HUB_CHANS || !nd->ch_ok[slot]) return 0;
    ts = (unsigned int)cmd[3] | ((unsigned int)cmd[4] << 8) |
         ((unsigned int)cmd[5] << 16) | ((unsigned int)cmd[6] << 24);
    text_len = clen - 7;
    if (text_len <= 0 || text_len > MC_TEXT_MAX) return 0;
    if (memchr(cmd + 7, 0, (size_t)text_len)) return 0;
    tl = snprintf(text, sizeof(text), "%s: %.*s", nd->name[0] ? nd->name : "node",
                  text_len, (const char *)(cmd + 7));
    if (tl <= 0 || tl >= (int)sizeof(text)) return 0;
    n = mc_chan_packet_scoped(t->pkt, MC_TX_MAX - 2, nd->ch_sec[slot], ts,
                              (const unsigned char *)text, tl,
                              g_scope_on ? g_scope_key : NULL, hash_bytes);
    if (n <= 0) return 0;
    t->pkt_len = n;
    t->priority = 0x01;
    t->ts = ts;
    t->is_chan = 1;
    t->chan_slot = slot;
    strncpy(t->cname, nd->ch_name[slot][0] ? nd->ch_name[slot] : "channel",
            sizeof(t->cname) - 1);
    t->cname[sizeof(t->cname) - 1] = 0;
    return 1;
}

/* Returns 1 when the hub took this CMD_SEND_CHANNEL_TXT over; 0 lets client_read
   route it the ordinary way (feature off, unknown slot, too big, node not capable).
   Primary-stream sends take the channel (and the sender name) from the primary node's
   cache and may transmit through the best capable radio; wrapped sends stay on the
   addressed secondary and use its own slot and name. */
static int raw_chan_intercept(int client_route, const unsigned char *cmd, int clen)
{
    int i, ctx = -1, ni, sec;
    raw_tx_t *t;
    if (!g_chanraw_on || client_route >= g_nodes) return 0;
    for (i = 0; i < RAW_TX_MAX; i++)
        if (!g_raw_tx[i].used) { ctx = i; break; }
    if (ctx < 0) {
        raw_tx_prune();
        for (i = 0; i < RAW_TX_MAX; i++)
            if (!g_raw_tx[i].used) { ctx = i; break; }
    }
    if (ctx < 0) return 0;
    if (client_route >= 0) {
        if (!node_up(&g_node[client_route]) || g_node[client_route].raw_unsupported) return 0;
        sec = client_route;
        ni = client_route;
    } else {
        if (g_primary < 0 || g_primary >= g_nodes || !node_up(&g_node[g_primary])) return 0;
        ni = -1;
        if (g_chanvia_cfg[0]) {
            for (i = 0; i < g_nodes; i++)
                if (!_stricmp(g_node[i].name, g_chanvia_cfg) && node_up(&g_node[i]) &&
                    !g_node[i].raw_unsupported) { ni = i; break; }
            if (ni < 0)
                logf_("rawchan: chosen node '%s' is not available or cannot send raw, using auto choice",
                      g_chanvia_cfg);
        }
        if (ni < 0) ni = pick_tx_node(-1);
        if (ni < 0) return 0;
        sec = g_primary;
    }
    t = &g_raw_tx[ctx];
    if (clen <= 0 || clen > (int)sizeof(t->cmd)) return 0;
    memset(t, 0, sizeof(*t));
    t->client_route = client_route;
    t->cmd_len = clen;
    memcpy(t->cmd, cmd, (size_t)clen);
    if (!raw_build_chan(cmd, clen, sec, node_hash_bytes(ni), t)) return 0;
    t->used = 1;
    if (!raw_offer_to_node(ctx, ni)) { t->used = 0; return 0; }
    return 1;
}

/* Release in-flight raw DMs on a node that is closing; ACK-waiting ones stay
   because the peer's ACK can still be heard by another hub node. */
static void raw_tx_node_down(int node_idx)
{
    int k;
    for (k = 0; k < RAW_TX_MAX; k++) {
        raw_tx_t *t = &g_raw_tx[k];
        if (!t->used || t->state != 1 || t->node_idx != node_idx) continue;
        if (g_client != INVALID_SOCKET && !g_hub_stop) raw_tx_fail(k, 3, 0);
        else t->used = 0;
    }
}

/* Peer ACK seen in any node's RX log: payload type ACK, path skipped, payload is
   [4-byte hash][extended attempt][random]. Matching a pending raw DM synthetic
   MSG_SENT tag gets the ACK the client expects, on the same route it sent on. */
static int raw_ack_handle_rx(int node_idx, const unsigned char *b, int n)
{
    const unsigned char *payload;
    int off, route_type, payload_type, width, hops, path_len, plen, k;
    if (!g_send_on || !b || n < 8 || b[0] != PKT_LOG_RX) return 0;
    route_type = b[3] & 0x03;
    payload_type = (b[3] >> 2) & 0x0F;
    if (payload_type != 0x03) return 0;             /* payloadTypeACK */
    off = 4;
    if (route_type == 0x00 || route_type == 0x03) {
        if (n < off + 4) return 0;
        off += 4;
    }
    if (n <= off + 1) return 0;
    width = ((b[off] >> 6) & 0x03) + 1;
    hops = b[off] & 0x3F;
    off++;
    path_len = hops * width;
    if (n < off + path_len + 4) return 0;
    off += path_len;
    payload = b + off;
    plen = n - off;
    for (k = 0; k < RAW_TX_MAX; k++) {
        raw_tx_t *t = &g_raw_tx[k];
        if (!t->used || t->state != 2 || t->is_chan) continue;
        if (memcmp(payload, t->ack_expected, 4) != 0) continue;
        if (plen >= 5 && payload[4] != t->ack_expected[4]) continue;
        {   unsigned char msg[9];
            DWORD rtt = (DWORD)(GetTickCount() - t->t_sent);
            msg[0] = PKT_ACK;
            msg[1] = (unsigned char)(t->tag & 0xFF);
            msg[2] = (unsigned char)((t->tag >> 8) & 0xFF);
            msg[3] = (unsigned char)((t->tag >> 16) & 0xFF);
            msg[4] = (unsigned char)((t->tag >> 24) & 0xFF);
            msg[5] = (unsigned char)(rtt & 0xFF);
            msg[6] = (unsigned char)((rtt >> 8) & 0xFF);
            msg[7] = (unsigned char)((rtt >> 16) & 0xFF);
            msg[8] = (unsigned char)((rtt >> 24) & 0xFF);
            raw_client_send(t->client_route, msg, 9);
            logf_("rawsend: ACK for '%s' matched tag=%08x via '%s' (rtt=%lu ms)",
                  t->cname, t->tag, g_node[node_idx].name, (unsigned long)rtt);
        }
        t->used = 0;
        return 1;
    }
    return 0;
}

static void echo_handle_rx(int node_idx, const unsigned char *b, int n)
{
    const unsigned char *payload;
    unsigned char syn[MC_RX_MAX], plain[512], secret[32];
    char cname[33];
    int off, route_type, payload_type, width, hops, path_len, plen, ci;
    int text_len, dec_len, total;
    unsigned int ts;

    if (!g_ident_on || !g_main_key_ok || !g_main_pub_ok) return;
    if (!b || n < 8 || b[0] != PKT_LOG_RX) return;
    route_type = b[3] & 0x03;
    payload_type = (b[3] >> 2) & 0x0F;
    if ((route_type != 0x02 && route_type != 0x03) || payload_type != 0x02) return;
    off = 4;
    if (route_type == 0x03) {
        if (n < off + 4) return;
        off += 4;
    }
    if (n <= off + 1) return;
    width = ((b[off] >> 6) & 0x03) + 1;
    hops = b[off] & 0x3F;
    off++;
    path_len = hops * width;
    if (hops <= 0 || n < off + path_len + 5) return;   /* need a header, MAC and block */
    off += path_len;
    payload = b + off;
    plen = n - off;
    if (payload[0] != g_main_pub[0]) return;            /* not addressed to the main node */

    memset(plain, 0, sizeof(plain));
    memset(secret, 0, sizeof(secret));
    memset(syn, 0, sizeof(syn));
    for (ci = 0; ci < g_contacts_n; ci++) {
        const unsigned char *rec = g_contacts[ci].body;
        const unsigned char *pub = rec + CONTACT_PUB_OFF;
        if (g_contacts[ci].len < CONTACT_MIN) continue;
        if (pub[0] != payload[1]) continue;             /* source hash is the first pub byte */
        if (!mc_dm_shared(g_main_scalar, pub, secret)) continue;
        dec_len = mc_dm_open(secret, payload + 2, plen - 2, plain, (int)sizeof(plain));
        sec_zero(secret, sizeof(secret));
        if (dec_len < 6) continue;                      /* MAC mismatch: try another contact */
        if ((plain[4] >> 2) != 0) goto done;            /* only plain TXT_MSG is recovered */
        text_len = 0;
        while (5 + text_len < dec_len && plain[5 + text_len] != 0) text_len++;
        if (text_len <= 0 || text_len > MC_TEXT_MAX || 16 + text_len > MC_RX_MAX) goto done;
        ts = (unsigned int)plain[0] | ((unsigned int)plain[1] << 8) |
             ((unsigned int)plain[2] << 16) | ((unsigned int)plain[3] << 24);
        syn[0] = 0x10;                                   /* CONTACT_MSG_RECV_V3 */
        syn[1] = b[1];                                   /* SNR in 1/4 dB, as the node logs it */
        memcpy(syn + 4, pub, 6);                         /* sender public key prefix */
        syn[10] = 0xFF;                                  /* direct path sentinel */
        syn[11] = (unsigned char)(plain[4] >> 2);        /* text type (flags >> 2) */
        syn[12] = (unsigned char)(ts & 0xFF);
        syn[13] = (unsigned char)((ts >> 8) & 0xFF);
        syn[14] = (unsigned char)((ts >> 16) & 0xFF);
        syn[15] = (unsigned char)((ts >> 24) & 0xFF);
        memcpy(syn + 16, plain + 5, (size_t)text_len);
        total = 16 + text_len;
        {   unsigned int chan = 0, ets = 0;
            unsigned long long hash = 0;
            int have_key = frame_msg_key(syn, total, &chan, &ets, &hash);
            if (have_key && (echo_seen_has(chan, ets, hash) || seen_known(chan, ets, hash)))
                goto done;                               /* already shown; nothing new to deliver */
            if (g_client != INVALID_SOCKET) client_write_frame(syn, total);
            else backlog_add(syn, total);
            if (have_key) echo_seen_add(chan, ets, hash);
        }
        contact_display_name(rec, g_contacts[ci].len, cname, (int)sizeof(cname));
        g_cnt_echo++;
        logf_("echo: direct message from '%s' recovered via '%s' (%d hop(s) still ahead, snr4=%d)",
              cname, g_node[node_idx].name, hops,
              (b[1] > 127) ? (int)b[1] - 256 : (int)b[1]);
        if (g_ack_on) ack_send_echo(ci, plain, dec_len, text_len, pub);
        goto done;
    }
done:
    sec_zero(secret, sizeof(secret));
    memset(plain, 0, sizeof(plain));
    memset(syn, 0, sizeof(syn));
}

/* A frame from a node. The primary's frames go to the client unchanged; a secondary's
   channel messages are wrapped and injected; radio-log frames feed the counters. */
static void node_frame(int i, const unsigned char *b, int n)
{
    if (n <= 0) return;
    g_node[i].t_seen = now_ms();
    node_exp_prune(&g_node[i]);
    if (b[0] == PKT_SELF_INFO && n > 58) {
        char name[34];
        int l = n - 58;
        int first_hs = !g_node[i].hs_ok;
        if (l > 32) l = 32;
        memcpy(name, b + 58, (size_t)l);
        name[l] = 0;
        g_node[i].hs_ok = 1;
        g_node[i].reason = HUB_WHY_NONE;
        g_node[i].hs_fails = 0;
        if (first_hs) {
            unsigned char req = CMD_GET_CONTACTS;   /* full dump, only after the handshake */
            g_node[i].dump_pending = 1;
            g_node[i].dump_deadline = now_ms() + 8000;
            send_frame(&g_node[i], &req, 1);
        }
        if (n <= (int)sizeof(g_node[i].self)) {
            memcpy(g_node[i].self, b, (size_t)n);
            g_node[i].self_n = n;
            send_node_self(i);
        }
        if (g_node[i].is_ble)
            logf_("node '%s' (BLE %s) says its name is '%s'", g_node[i].name,
                  g_node[i].ble_target, name);
        else
            logf_("node '%s' (%s:%d) says its name is '%s'", g_node[i].name,
                  g_node[i].host, g_node[i].port, name);
        if (g_ident_on && i == g_primary && !g_main_key_ok) {
            /* ask for the main key only while none is held: once exported, the key
               stays in RAM across primary loss and a returning primary does not
               replace the identity */
            if (first_hs) {
                g_key_asked = 0;
                g_key_pending = 0;
                g_key_node = -1;
                g_key_t = 0;
            }
            if (!g_main_pub_ok && !echo_set_pub(b, n)) { /* no valid pub yet */ }
            else echo_request_key(i);
        }
    }
    if (b[0] == PKT_CHANNEL_INFO) raw_chan_learn(i, b, n);
    if (b[0] == PKT_DEVICE_INFO && n >= 82 && b[1] >= 3) {
        unsigned char hb = (b[81] <= 2) ? (unsigned char)(b[81] + 1) : 2;
        if (g_node[i].path_hash != hb) {
            g_node[i].path_hash = hb;
            logf_("node '%s': path hash width %d byte(s) (DEVICE_INFO)", g_node[i].name, (int)hb);
        }
    }
    if (echo_handle_reply(i, b, n)) return;
    if (raw_handle_reply(i, b, n)) return;
    if (b[0] == PKT_LOG_RX && n >= 4) {
        g_node[i].frames++;
        g_node[i].snr4_sum += (b[1] > 127) ? (int)b[1] - 256 : (int)b[1];
        g_node[i].rssi_sum += (b[2] > 127) ? (int)b[2] - 256 : (int)b[2];
        if (g_ident_on) echo_handle_rx(i, b, n);
        if (g_send_on) raw_ack_handle_rx(i, b, n);
    }
    /* contacts are collected from every node and served to the client as one list */
    if (b[0] == 0x03) {
        int changed = contact_ingest(i, b, n);
        if (i == g_primary && g_dump_to_client) client_write_frame(b, n);
        if (i != g_primary) {
            int e, hit = -1;
            for (e = 0; e < g_node[i].en; e++) {
                if (g_node[i].ecode[e] == 0x03 && (long)(now_ms() - g_node[i].etime[e]) < 0) {
                    hit = e; break;
                }
            }
            if (hit >= 0) {
                int q;
                for (q = hit; q < g_node[i].en - 1; q++) {
                    g_node[i].ecode[q] = g_node[i].ecode[q + 1];
                    g_node[i].etime[q] = g_node[i].etime[q + 1];
                }
                g_node[i].en--;
                if (inject(i, b, n))
                    logf_("hub: contact record from '%s' forwarded to the client", g_node[i].name);
            } else if (changed && g_client != INVALID_SOCKET && g_contacts_served && !g_wait_parked) {
                /* A late record from a secondary (a dump that outlived the client's answer,
                   or a live advert) still reaches the client, so a partial union heals by itself. */
                if (inject(i, b, n))
                    logf_("hub: late contact record from '%s' forwarded to client", g_node[i].name);
            }
        }
        return;
    }
    if (b[0] == 0x02) {                     /* CONTACT_START */
        if (i == g_primary && g_dump_to_client) client_write_frame(b, n);
        return;
    }
    if (b[0] == 0x04) {                     /* CONTACT_END */
        g_node[i].dump_pending = 0;
        if (g_ask_mask) g_dump_done_mask |= (unsigned short)(1u << i);
        if (i == g_primary) {
            g_contacts_ready = 1;
            g_refresh_done = 1;
            g_contacts_built = now_ms();
            if (g_dump_to_client) { g_dump_to_client = 0; client_write_frame(b, n); }
            logf_("contacts: dump from '%s' ended, %d in the union", g_node[i].name,
                  g_contacts_n);
        }
        return;
    }
    if (i != g_primary) {
        unsigned int chan, ts;
        unsigned long long hash;
        /* the answer to a command the client aimed at this node (0xA2): settings and
           lookups are not channel traffic, but the client needs the reply to verify */
        {   int e, hit = -1;
            for (e = 0; e < g_node[i].en; e++) {
                if ((long)(now_ms() - g_node[i].etime[e]) < 0 &&
                    (b[0] == g_node[i].ecode[e] || b[0] == 0x01)) { hit = e; break; }
            }
            if (hit >= 0) {
                unsigned char code = b[0];
                int q;
                for (q = hit; q < g_node[i].en - 1; q++) {
                    g_node[i].ecode[q] = g_node[i].ecode[q + 1];
                    g_node[i].etime[q] = g_node[i].etime[q + 1];
                }
                g_node[i].en--;
                if (inject(i, b, n))
                    logf_("hub: reply 0x%02x from '%s' forwarded", code, g_node[i].name);
                return;
            }
        }
        /* A DM sent through this secondary produces MSG_SENT (the radio's tag) and
           later an ACK for the peer. Both belong to the client that issued the command
           and must reach it wrapped with this node's index: without the wrapper the
           client cannot tell two nodes' identical tags apart (audit finding 6). */
        if (b[0] == 0x06 || b[0] == 0x82) {
            const char *ev = (b[0] == 0x06) ? "MSG_SENT" : "ACK";
            if (g_client != INVALID_SOCKET && inject(i, b, n))
                logf_("hub: %s from '%s' forwarded to the client", ev, g_node[i].name);
            else
                logf_("hub: %s from '%s' dropped (no client)", ev, g_node[i].name);
            return;
        }
        /* contact-table events from a secondary are not channel traffic: log them here
           (the union refresh picks the result up), never as if the primary said it */
        if (b[0] == 0x8F)
            logf_("hub: '%s' evicted a contact; the union will catch up on the next sync",
                  g_node[i].name);
        else if (b[0] == 0x90)
            logf_("hub: '%s' contact table is full, its new adverts are lost", g_node[i].name);
        if (frame_msg_key(b, n, &chan, &ts, &hash)) {
            int first;
            g_node[i].msgs++;
            first = seen_mark(i, chan, ts, hash);
            if (first) {
                if (inject(i, b, n)) {
                    if (chan & 0x800000u)
                        logf_("hub: dm from '%s' (from the secondary)", g_node[i].name);
                    else
                        logf_("hub: chan #%u from '%s' (%lu so far)", chan,
                              g_node[i].name, g_node[i].msgs);
                } else if (chan & 0x800000u) {
                    logf_("hub: dm from '%s' queued (no client)", g_node[i].name);
                } else {
                    logf_("hub: chan #%u from '%s' queued (no client)", chan, g_node[i].name);
                }
            }
        }
        if (b[0] == PKT_LOG_RX)
            inject(i, b, n);        /* passive signal/trace/channel readings for the client */
        return;                     /* the rest of a secondary's frames stay internal */
    }
    {   /* primary: forward, and remember the message so the secondaries' copies are dropped */
        unsigned int chan, ts;
        unsigned long long hash;
        client_write_frame(b, n);
        if (frame_msg_key(b, n, &chan, &ts, &hash)) seen_mark(i, chan, ts, hash);
    }
}

/* ---------- node sockets ---------- */

/* a node the hub cannot reach: one line a minute per node, not one per 5-second retry */
static void node_note_down(int i, const char *why, unsigned char code)
{
    node_t *nd = &g_node[i];
    DWORD now = now_ms();
    if (code) nd->reason = code;
    if (nd->t_warn && (DWORD)(now - nd->t_warn) < 60000) return;
    nd->t_warn = now;
    {
        int rs = RETRY_MS / 1000;
        if (nd->t_retry > now) {
            rs = (int)((nd->t_retry - now) / 1000);
            if (rs < 1) rs = 1;
        }
        if (nd->is_com)
            logf_("node '%s': %s (%s), retrying every %d s", nd->name, why, nd->host, rs);
        else if (nd->is_ble)
            logf_("node '%s': %s (BLE %s), retrying in %d s", nd->name, why, nd->ble_target, rs);
        else
            logf_("node '%s': %s (%s:%d), retrying every %d s", nd->name, why, nd->host, nd->port, rs);
    }
}

static void node_close(int i);

/* ---------- BLE nodes: the bridge (or a test stand-in via MESHCORE_BLE_CMD) ----------
   The bridge connects a MeshCore BLE companion to 127.0.0.1:<port> with the same 0x3C/0x3E
   framing as a TCP companion, so the socket code works unchanged once it prints "listening
   <port>". MESHCORE_BLE_CMD is a dev-only test override (a value with arguments is
   allowed, e.g. "python.exe fake_ble_link.py"). */
static int g_hub_dev_env = 0;   /* set by the client only when --allow-multi is on */

void hub_set_dev_env(int on) { g_hub_dev_env = on ? 1 : 0; }

static int hub_ble_prefix(WCHAR *out, int cap)
{
    WCHAR env[1024];
    DWORD n;
    if (!g_hub_dev_env) return 0;
    n = GetEnvironmentVariableW(L"MESHCORE_BLE_CMD", env, 1024);
    if (n > 0 && n < 1024) {
        wcsncpy(out, env, (size_t)cap - 1);
        out[cap - 1] = 0;
        return 1;
    }
    return 0;
}

static int hub_free_port(void)
{
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    struct sockaddr_in sa;
    int len = sizeof(sa), port = 0;
    if (s == INVALID_SOCKET) return 0;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    sa.sin_port = 0;
    if (bind(s, (struct sockaddr *)&sa, sizeof(sa)) == 0 &&
        getsockname(s, (struct sockaddr *)&sa, &len) == 0)
        port = (int)ntohs(sa.sin_port);
    closesocket(s);
    return port;
}

static int hub_ble_spawn(int i)
{
    node_t *nd = &g_node[i];
    WCHAR prefix[1024], wtarget[128], cmd[1400], wpin[32];
    SECURITY_ATTRIBUTES sa;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    HANDLE rd = INVALID_HANDLE_VALUE, wr = INVALID_HANDLE_VALUE;
    int port = 0;
    if (!hub_ble_prefix(prefix, 1024)) {
        if (!ble_bridge_supported()) {
            logf_("node '%s': Bluetooth LE needs Windows 10/11", nd->name);
            return 0;
        }
        /* port 0: the bridge binds an OS-assigned port itself (no free-port race); the
           real number comes back through ble_bridge_port() when it logs listening. */
        nd->ble_bridge = ble_bridge_start(nd->ble_target,
            nd->ble_pin[0] ? nd->ble_pin : "123456", 0, NULL, NULL);
        if (!nd->ble_bridge) {
            logf_("node '%s': cannot start the Bluetooth LE bridge", nd->name);
            return 0;
        }
        nd->ble_listening = 0;
        nd->ble_line_n = 0;
        nd->ble_port = 0;
        strcpy(nd->host, "127.0.0.1");
        nd->port = 0;
        logf_("node '%s': starting Bluetooth LE for '%s' (local port auto)",
              nd->name, nd->ble_target);
        return 1;
    }
    port = hub_free_port();
    if (port <= 0) return 0;
    MultiByteToWideChar(CP_UTF8, 0, nd->ble_target, -1, wtarget, 128);
    MultiByteToWideChar(CP_ACP, 0, nd->ble_pin[0] ? nd->ble_pin : "123456", -1, wpin, 32);
    swprintf(cmd, 1400, L"%s --connect \"%s\" --pin \"%s\" --port %d", prefix, wtarget, wpin, port);
    memset(&sa, 0, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    if (!CreatePipe(&rd, &wr, &sa, 0)) return 0;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    memset(&si, 0, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdOutput = wr;
    si.hStdError = wr;
    memset(&pi, 0, sizeof(pi));
    if (!CreateProcessW(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) {
        logf_("node '%s': cannot start the BLE link (err=%u)", nd->name, (unsigned)GetLastError());
        CloseHandle(rd);
        CloseHandle(wr);
        return 0;
    }
    CloseHandle(wr);
    CloseHandle(pi.hThread);
    nd->ble_proc = pi.hProcess;
    nd->ble_pipe = rd;
    nd->ble_listening = 0;
    nd->ble_line_n = 0;
    nd->ble_port = port;
    strcpy(nd->host, "127.0.0.1");
    nd->port = port;
    logf_("node '%s': starting the BLE link for '%s' (local port %d)", nd->name, nd->ble_target, port);
    return 1;
}

static void hub_ble_line(node_t *nd, char *line)
{
    int l;
    if (!line || !line[0]) return;
    l = (int)strlen(line);
    while (l > 0 && line[l - 1] == '\r') line[--l] = 0;
    if (!line[0]) return;
    if (strncmp(line, "listening", 9) == 0) {
        nd->ble_listening = 1;
        if (nd->ble_bridge) {
            int bp = ble_bridge_port(nd->ble_bridge);
            if (bp > 0) {
                nd->ble_port = bp;
                nd->port = bp;
                strcpy(nd->host, "127.0.0.1");
            }
        }
        nd->t_retry = now_ms() + CONNECT_MS;
        nd->reason = HUB_WHY_NONE;
    } else if (strstr(line, "pairing failed") || strstr(line, "check the PIN") ||
               strstr(line, "no PIN given")) {
        nd->reason = HUB_WHY_PIN;
    } else if (strstr(line, "ble error:") && nd->reason == HUB_WHY_NONE) {
        nd->reason = HUB_WHY_BLE;
    }
    logf_("node '%s' ble: %s", nd->name, line);
}

static void hub_ble_poll(int i)
{
    node_t *nd = &g_node[i];
    DWORD avail = 0, got = 0;
    char tmp[256];
    if (nd->ble_bridge) {
        while (ble_bridge_read_line(nd->ble_bridge, tmp, (int)sizeof(tmp)))
            hub_ble_line(nd, tmp);
        if (nd->state != 2 && !ble_bridge_running(nd->ble_bridge)) {
            logf_("node '%s': Bluetooth LE bridge exited", nd->name);
            if (nd->reason != HUB_WHY_PIN) nd->reason = HUB_WHY_BLE;
            node_close(i);
        }
        return;
    }
    if (!nd->ble_pipe) return;
    if (nd->state != 2 && nd->ble_proc &&
        WaitForSingleObject(nd->ble_proc, 0) == WAIT_OBJECT_0) {
        DWORD code = 0;
        GetExitCodeProcess(nd->ble_proc, &code);
        logf_("node '%s': BLE link exited (code %lu)", nd->name, (unsigned long)code);
        if (nd->reason != HUB_WHY_PIN) nd->reason = HUB_WHY_BLE;
        node_close(i);
        return;
    }
    if (!PeekNamedPipe(nd->ble_pipe, NULL, 0, NULL, &avail, NULL)) return;
    if (avail == 0) return;
    if (avail > sizeof(tmp) - 1) avail = sizeof(tmp) - 1;
    if (!ReadFile(nd->ble_pipe, tmp, avail, &got, NULL) || got == 0) return;
    {   DWORD k;
        for (k = 0; k < got; k++) {
            char ch = tmp[k];
            if (ch == '\n') {
                nd->ble_line[nd->ble_line_n] = 0;
                hub_ble_line(nd, nd->ble_line);
                nd->ble_line_n = 0;
            } else if (nd->ble_line_n < (int)sizeof(nd->ble_line) - 1) {
                nd->ble_line[nd->ble_line_n++] = ch;
            }
        }
    }
}

static void node_close(int i)
{
    int was = g_node[i].state;
    /* the main key is NOT wiped when the primary closes: it stays in RAM so the
       identity survives on the remaining hub nodes; hub_reset_state wipes it when
       the hub stops or restarts */
    if (i == g_primary && g_ident_on && g_main_key_ok && !g_hub_stop)
        logf_("identity: primary '%s' closed; main key kept in RAM for the other nodes",
              g_node[i].name);
    g_node[i].en = 0;
    g_node[i].raw_n = 0;
    g_node[i].raw_t = 0;
    g_node[i].raw_unsupported = 0;
    memset(g_node[i].ch_ok, 0, sizeof(g_node[i].ch_ok));
    memset(g_node[i].ch_sec, 0, sizeof(g_node[i].ch_sec));
    /* stop the BLE link before closing the socket: otherwise it may see the EOF, reconnect
       the radio link or finish its exit log while the hub is already on its way out */
    if (g_node[i].is_ble) {
        if (g_node[i].ble_bridge) {
            ble_bridge_stop(g_node[i].ble_bridge, 500);
            g_node[i].ble_bridge = NULL;
        }
        if (g_node[i].ble_proc) {
            TerminateProcess(g_node[i].ble_proc, 0);
            WaitForSingleObject(g_node[i].ble_proc, 500);
            CloseHandle(g_node[i].ble_proc);
            g_node[i].ble_proc = NULL;
        }
        if (g_node[i].ble_pipe) { CloseHandle(g_node[i].ble_pipe); g_node[i].ble_pipe = NULL; }
        g_node[i].ble_listening = 0;
        g_node[i].ble_line_n = 0;
    }
    if (g_node[i].s != INVALID_SOCKET) closesocket(g_node[i].s);
    if (g_node[i].h != INVALID_HANDLE_VALUE) CloseHandle(g_node[i].h);
    outq_reset(&g_node[i].out);
    g_node[i].s = INVALID_SOCKET;
    g_node[i].h = INVALID_HANDLE_VALUE;
    g_node[i].state = 0;
    g_node[i].rx_len = 0;
    g_node[i].raw_n = 0;
    g_node[i].raw_t = 0;
    node_hold_clear(&g_node[i]);
    node_cq_clear(&g_node[i]);
    g_node[i].dump_pending = 0;
    g_node[i].dump_deadline = 0;
    g_node[i].hs_ok = 0;
    g_node[i].t_hb = 0;
    g_node[i].t_seen = 0;
    g_node[i].t_tx = 0;
    g_node[i].t_grace = 0;
    raw_tx_node_down(i);
    if (was == 2) g_node[i].down_t = now_ms() ? now_ms() : 1;
    g_node[i].t_retry = now_ms() + RETRY_MS;
    /* a lost link is reported by the caller (it knows why); a failed attempt used to be
       silent, so a dead node looked like a dead hub in the log */
    if (was != 2) {
        unsigned char keep = g_node[i].reason;
        const char *why = was == 1 ? "connect timed out" : "connect failed";
        DWORD wait = RETRY_MS;
        if (was == 1) {
            if (keep == HUB_WHY_BLE) { why = "BLE link exited"; wait = 2000; }
            else if (keep == HUB_WHY_PIN) { why = "BLE pairing failed (check the PIN)"; }
            else if (keep != HUB_WHY_PIN) g_node[i].reason = HUB_WHY_TIMEOUT;
        } else if (keep != HUB_WHY_BLE && keep != HUB_WHY_PIN &&
                   keep != HUB_WHY_COM && keep != HUB_WHY_DNS && keep != HUB_WHY_OTHER) {
            g_node[i].reason = HUB_WHY_REFUSED;
        }
        g_node[i].t_retry = now_ms() + wait;
        node_note_down(i, why, 0);
    }
}

/* a serial companion: the same framed protocol, no sockets involved */
static int com_open(node_t *nd)
{
    char path[64];
    DCB dcb;
    COMMTIMEOUTS to;
    snprintf(path, sizeof(path), "\\\\.\\%s", nd->host);
    nd->h = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
    if (nd->h == INVALID_HANDLE_VALUE) return 0;
    memset(&dcb, 0, sizeof(dcb));
    dcb.DCBlength = sizeof(dcb);
    if (!GetCommState(nd->h, &dcb)) { CloseHandle(nd->h); nd->h = INVALID_HANDLE_VALUE; return 0; }
    dcb.BaudRate = CBR_115200;
    dcb.ByteSize = 8;
    dcb.Parity = NOPARITY;
    dcb.StopBits = ONESTOPBIT;
    dcb.fBinary = TRUE;
    dcb.fDtrControl = DTR_CONTROL_DISABLE;   /* DTR/RTS are wired to EN/BOOT on these boards */
    dcb.fRtsControl = RTS_CONTROL_DISABLE;
    if (!SetCommState(nd->h, &dcb)) { CloseHandle(nd->h); nd->h = INVALID_HANDLE_VALUE; return 0; }
    to.ReadIntervalTimeout = 20;
    to.ReadTotalTimeoutMultiplier = 0;
    to.ReadTotalTimeoutConstant = 20;
    to.WriteTotalTimeoutMultiplier = 0;
    to.WriteTotalTimeoutConstant = 300;
    SetCommTimeouts(nd->h, &to);
    PurgeComm(nd->h, PURGE_RXCLEAR | PURGE_TXCLEAR);
    return 1;
}

/* A USB serial companion that connects but never answers APP_START is usually a wedged
   firmware (measured on ommesh-fw D356: it still dumped contacts but ignored APP_START
   and heartbeats until a hardware reset). ESP32 boards wire RTS to EN: pulse it once
   after a failed handshake and let the board boot; com_read drops the boot log bytes
   for t_grace ms so they cannot be mistaken for a frame. A healthy node never gets here. */
static void com_reset_pulse(node_t *nd)
{
    if (nd->h == INVALID_HANDLE_VALUE) return;
    EscapeCommFunction(nd->h, CLRDTR);
    EscapeCommFunction(nd->h, SETRTS);
    Sleep(120);
    EscapeCommFunction(nd->h, CLRRTS);
    nd->t_grace = now_ms() + 1300;
    logf_("node '%s' (%s): reset pulse after a failed handshake", nd->name, nd->host);
    node_pace_slow(nd);
}

static void com_read(int i)
{
    node_t *nd = &g_node[i];
    DWORD got = 0;
    if (!ReadFile(nd->h, nd->rx + nd->rx_len, (DWORD)(RXBUF - nd->rx_len), &got, NULL)) {
        logf_("node '%s' (%s) read failed", nd->name, nd->host);
        node_close(i);
        return;
    }
    if (!got) return;
    if (nd->t_grace && (int)(now_ms() - nd->t_grace) < 0) return;   /* boot log noise */
    nd->t_rx = now_ms();
    nd->rx_len += (int)got;
    for (;;) {
        int i0 = 0, len;
        while (i0 < nd->rx_len && nd->rx[i0] != 0x3E) i0++;
        if (i0 >= nd->rx_len) { nd->rx_len = 0; break; }
        if (nd->rx_len - i0 < 3) break;
        len = nd->rx[i0 + 1] | (nd->rx[i0 + 2] << 8);
        if (len > RXBUF - 3) {
            logf_("node '%s': frame length %d cannot be real, reopening", nd->name, len);
            node_close(i);
            return;
        }
        if (nd->rx_len - i0 - 3 < len) break;
        node_frame(i, nd->rx + i0 + 3, len);
        memmove(nd->rx, nd->rx + i0 + 3 + len, (size_t)(nd->rx_len - i0 - 3 - len));
        nd->rx_len -= i0 + 3 + len;
    }
}

static void node_try_connect(int i)
{
    struct sockaddr_in sa;
    node_t *nd = &g_node[i];
    if (nd->is_ble) {
        if (!nd->ble_bridge && !nd->ble_proc) {
            if (!hub_ble_spawn(i)) {
                node_note_down(i, "cannot start the BLE bridge", HUB_WHY_BLE);
                nd->t_retry = now_ms() + RETRY_MS;
                return;
            }
            nd->state = 1;
            nd->reason = HUB_WHY_BLE;      /* no bridge/link yet; cleared on listening */
            nd->t_retry = now_ms() + 12000;   /* the BLE scan can take a few seconds */
            return;
        }
        if (!nd->ble_listening) { nd->state = 1; return; }
        if (nd->port <= 0) {
            int bp = nd->ble_bridge ? ble_bridge_port(nd->ble_bridge) : 0;
            if (bp <= 0) { nd->state = 1; nd->t_retry = now_ms() + CONNECT_MS; return; }
            nd->ble_port = bp;
            nd->port = bp;
            strcpy(nd->host, "127.0.0.1");
        }
    }
    if (nd->is_com) {
        if (com_open(nd)) {
            nd->state = 2;
            nd->hs_ok = 0;
            nd->t_hs = now_ms() + HANDSHAKE_RETRY_MS;
            nd->t_hs_dead = now_ms() + (nd->hs_fails ? HANDSHAKE_BOOT_MS : HANDSHAKE_DEAD_MS);
            nd->t_hb = now_ms() + NODE_HB_MS;
            nd->t_seen = now_ms() ? now_ms() : 1;
            nd->t_tx = 0;
            nd->t_grace = 0;
            nd->frames = 0; nd->snr4_sum = 0; nd->rssi_sum = 0;   /* quality since this link */
            nd->down_t = 0;
            nd->reason = HUB_WHY_NONE;
            outq_reset(&nd->out);
            logf_("node '%s' opened (%s)", nd->name, nd->host);
            if (nd->hs_fails) com_reset_pulse(nd);
            node_handshake(i);
        } else {
            node_note_down(i, "cannot open the port", HUB_WHY_COM);
            nd->t_retry = now_ms() + RETRY_MS;
        }
        return;
    }
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((unsigned short)nd->port);
    if (inet_pton(AF_INET, nd->host, &sa.sin_addr) != 1) {
        struct hostent *he = gethostbyname(nd->host);
        if (!he) { node_note_down(i, "cannot resolve the host", HUB_WHY_DNS); nd->t_retry = now_ms() + RETRY_MS; return; }
        memcpy(&sa.sin_addr, he->h_addr_list[0], 4);
    }
    nd->s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (nd->s == INVALID_SOCKET) { node_note_down(i, "cannot create a socket", HUB_WHY_OTHER); nd->t_retry = now_ms() + RETRY_MS; return; }
    sock_nonblock(nd->s);
    if (connect(nd->s, (struct sockaddr *)&sa, sizeof(sa)) == 0) {
        nd->state = 2;
        nd->t_warn = 0;
        nd->hs_ok = 0;
        nd->t_hs = now_ms() + HANDSHAKE_RETRY_MS;
        nd->t_hs_dead = now_ms() + HANDSHAKE_DEAD_MS;
        nd->t_hb = now_ms() + NODE_HB_MS;
        nd->t_seen = now_ms() ? now_ms() : 1;
        nd->frames = 0; nd->snr4_sum = 0; nd->rssi_sum = 0;
        nd->down_t = 0;
        nd->reason = HUB_WHY_NONE;
        outq_attach(&nd->out, nd->s);
        if (nd->is_ble)
            logf_("node '%s' connected (BLE %s via %s:%d)", nd->name, nd->ble_target, nd->host, nd->port);
        else
            logf_("node '%s' connected (%s:%d)", nd->name, nd->host, nd->port);
        node_handshake(i);
    } else if (WSAGetLastError() == WSAEWOULDBLOCK) {
        nd->state = 1;
        nd->t_retry = now_ms() + CONNECT_MS;
    } else {
        node_close(i);
    }
}

static void node_check_connect(int i)
{
    if (g_node[i].state != 1) return;
    {
        fd_set wf, ef;
        struct timeval tv;
        FD_ZERO(&wf); FD_SET(g_node[i].s, &wf);
        FD_ZERO(&ef); FD_SET(g_node[i].s, &ef);
        tv.tv_sec = 0; tv.tv_usec = 0;
        if (select(0, NULL, &wf, &ef, &tv) > 0) {
            int err = 0, len = sizeof(err);
            getsockopt(g_node[i].s, SOL_SOCKET, SO_ERROR, (char *)&err, &len);
            if (err == 0 && FD_ISSET(g_node[i].s, &wf)) {
                g_node[i].state = 2;
                g_node[i].t_warn = 0;
                g_node[i].hs_ok = 0;
                g_node[i].t_hs = now_ms() + HANDSHAKE_RETRY_MS;
                g_node[i].t_hs_dead = now_ms() + HANDSHAKE_DEAD_MS;
                g_node[i].t_hb = now_ms() + NODE_HB_MS;
                g_node[i].t_seen = now_ms() ? now_ms() : 1;
                g_node[i].frames = 0; g_node[i].snr4_sum = 0; g_node[i].rssi_sum = 0;
                g_node[i].down_t = 0;
                g_node[i].reason = HUB_WHY_NONE;
                outq_attach(&g_node[i].out, g_node[i].s);
                if (g_node[i].is_ble)
                    logf_("node '%s' connected (BLE %s via %s:%d)", g_node[i].name,
                          g_node[i].ble_target, g_node[i].host, g_node[i].port);
                else
                    logf_("node '%s' connected (%s:%d)", g_node[i].name,
                          g_node[i].host, g_node[i].port);
                node_handshake(i);
            } else {
                node_close(i);
            }
        } else if ((int)(now_ms() - g_node[i].t_retry) >= 0) {
            node_close(i);
        }
    }
}

static void node_read(int i)
{
    node_t *nd = &g_node[i];
    int n = recv(nd->s, (char *)nd->rx + nd->rx_len, RXBUF - nd->rx_len, 0);
    if (n <= 0) {
        logf_("node '%s' closed the link", nd->name);
        node_close(i);
        return;
    }
    nd->t_rx = now_ms();
    nd->rx_len += n;
    for (;;) {
        int i0 = 0, len;
        while (i0 < nd->rx_len && nd->rx[i0] != 0x3E) i0++;
        if (i0 >= nd->rx_len) { nd->rx_len = 0; break; }
        if (nd->rx_len - i0 < 3) break;
        len = nd->rx[i0 + 1] | (nd->rx[i0 + 2] << 8);
        if (len > RXBUF - 3) {
            logf_("node '%s': frame length %d cannot be real, closing", nd->name, len);
            node_close(i);
            return;
        }
        if (nd->rx_len - i0 - 3 < len) break;
        node_frame(i, nd->rx + i0 + 3, len);
        memmove(nd->rx, nd->rx + i0 + 3 + len, (size_t)(nd->rx_len - i0 - 3 - len));
        nd->rx_len -= i0 + 3 + len;
    }
}

/* the client needs each node's own radio/policy bytes: SELF_INFO is only sent at the
   handshake, so the hub keeps a copy and hands it over as 0xA7 frames */
static void send_node_self(int i)
{
    unsigned char buf[180];
    if (g_client == INVALID_SOCKET || i < 0 || i >= g_nodes || g_node[i].self_n <= 0) return;
    buf[0] = PKT_HUB_SELF;
    buf[1] = (unsigned char)i;
    memcpy(buf + 2, g_node[i].self, (size_t)g_node[i].self_n);
    client_write_frame(buf, 2 + g_node[i].self_n);
}

static void hub_info(void)
{
    unsigned char buf[1024];
    int i, p = 0;
    buf[p++] = PKT_HUB_INFO;
    buf[p++] = (unsigned char)g_nodes;
    for (i = 0; i < g_nodes; i++) {
        int l = (int)strlen(g_node[i].name);
        if (p + l + 2 >= (int)sizeof(buf)) break;
        buf[p++] = (unsigned char)i;
        memcpy(buf + p, g_node[i].name, (size_t)l + 1);
        p += l + 1;
    }
    /* tail (1.7.27+): per node [transport][address\0], then the build stamp. A client that
       predates it stops after the names and never reads these bytes. */
    for (i = 0; i < g_nodes; i++) {
        char addr[96];
        int l, tr;
        if (g_node[i].is_com) {
            tr = 1;
            snprintf(addr, sizeof(addr), "%s", g_node[i].host);
        } else if (g_node[i].is_ble) {
            tr = 2;
            snprintf(addr, sizeof(addr), "BLE:%s", g_node[i].ble_target);
        } else {
            tr = (strcmp(g_node[i].host, "127.0.0.1") == 0 && g_node[i].port == 5099) ? 2 : 0;
            snprintf(addr, sizeof(addr), "%s:%d", g_node[i].host, g_node[i].port);
        }
        l = (int)strlen(addr);
        if (p + l + 2 >= (int)sizeof(buf)) break;
        buf[p++] = (unsigned char)tr;
        memcpy(buf + p, addr, (size_t)l + 1);
        p += l + 1;
    }
    {   const char *b = __DATE__ " " __TIME__;
        int l = (int)strlen(b);
        if (p + l + 1 < (int)sizeof(buf)) {
            memcpy(buf + p, b, (size_t)l + 1);
            p += l + 1;
        }
    }
    client_write_frame(buf, p);
}

/* ---------- client ---------- */

static void client_close(void)
{
    int k;
    if (g_client != INVALID_SOCKET) closesocket(g_client);
    g_client = INVALID_SOCKET;
    g_client_len = 0;
    outq_reset(&g_client_out);
    /* raw sends belong to the client that asked for them; its session is gone */
    for (k = 0; k < RAW_TX_MAX; k++) g_raw_tx[k].used = 0;
    for (k = 0; k < g_nodes; k++) {
        g_node[k].raw_n = 0;
        g_node[k].raw_t = 0;
        node_hold_clear(&g_node[k]);
        node_cq_clear(&g_node[k]);
    }
    /* the region key came from that client's session; do not keep using it for the next one */
    if (g_scope_on) logf_("scope: cleared on client disconnect");
    sec_zero(g_scope_key, sizeof(g_scope_key));
    g_scope_on = 0;
}

static void client_accept(void)
{
    struct sockaddr_in sa;
    int len = sizeof(sa);
    SOCKET c = accept(g_listen, (struct sockaddr *)&sa, &len);
    if (c == INVALID_SOCKET) return;
    sock_nonblock(c);
    g_client = c;
    outq_attach(&g_client_out, c);
    g_client_len = 0;
    logf_("client connected");
    {   int i;
        /* names first (so STAT can name the primary), then the live node states, and only
           then the cached SELF_INFO: a secondary already known to be down must not make
           the client fire its 40-slot channel query */
        hub_info();
        hub_stats();
        for (i = 0; i < g_nodes; i++) send_node_self(i);
    }
    backlog_flush();
}

static void client_read(void)
{
    int n = recv(g_client, g_client_buf + g_client_len, RXBUF - g_client_len, 0);
    if (n <= 0) { logf_("client disconnected"); client_close(); return; }
    g_client_rx_t = now_ms();
    g_client_len += n;
    for (;;) {
        int i0 = 0, len;
        const unsigned char *body;
        while (i0 < g_client_len && (unsigned char)g_client_buf[i0] != 0x3C) i0++;
        if (i0 >= g_client_len) { g_client_len = 0; break; }
        if (g_client_len - i0 < 3) break;
        len = (unsigned char)g_client_buf[i0 + 1] |
              ((unsigned char)g_client_buf[i0 + 2] << 8);
        if (len > RXBUF - 3) {
            logf_("client: frame length %d cannot be real, closing the session", len);
            client_close();
            return;
        }
        if (g_client_len - i0 - 3 < len) break;
        body = (const unsigned char *)g_client_buf + i0 + 3;
        /* CMD_SET_FLOOD_SCOPE: [0x36][0][16-byte key] to the primary or wrapped to a
           secondary; remember the region key for the hub's own raw flood packets */
        if (len >= 18 && body[0] == 0x36) hub_scope_set(body + 2);
        if (len >= 3 && body[0] == PKT_HUB_SEND) {
            int idx = body[1];
            if (idx >= 0 && idx < g_nodes && node_up(&g_node[idx])) {
                const unsigned char *inner = body + 2;
                int ilen = len - 2;
                if (ilen >= 18 && inner[0] == 0x36) hub_scope_set(inner + 2);
                if (ilen >= 1 && inner[0] == CMD_SEND_TXT_MSG &&
                    raw_send_intercept(idx, inner, ilen)) {
                    /* the hub sends this DM itself as the main identity */
                } else if (ilen >= 1 && inner[0] == CMD_SEND_CHANNEL_TXT &&
                           raw_chan_intercept(idx, inner, ilen)) {
                    /* the hub builds the channel GRP_TXT itself and sends it via this node */
                } else {
                    node_queue_client_frame(&g_node[idx], inner, ilen);
                    /* a setting or a lookup aimed at a secondary: hold the answer for it, or
                       the client would never learn what the node actually kept */
                    if (ilen >= 1) {
                        unsigned char want = 0;
                        if (inner[0] == 0x3A || inner[0] == 0x09) want = 0x00;
                        else if (inner[0] == 0x3B) want = 0x19;
                        else if (inner[0] == 0x1E) want = 0x03;
                        else if (inner[0] == 0x16) want = 0x0D;   /* DEVICE_QUERY -> DEVICE_INFO */
                        else if (inner[0] == 0x1F) want = 0x12;   /* GET_CHANNEL -> CHANNEL_INFO */
                        else if (inner[0] == 0x05) want = 0x09;   /* GET_DEVICE_TIME -> CURR_TIME (per-node clock sync) */
                        if (want) {
                            int e, put = -1;
                            node_exp_prune(&g_node[idx]);
                            /* channel and contact lookups come in bursts with the same reply
                               code: every request needs its own slot, or only the first answer
                               is forwarded */
                            if (want != 0x12 && want != 0x03)
                                for (e = 0; e < g_node[idx].en; e++)
                                    if (g_node[idx].ecode[e] == want) { put = e; break; }
                            if (put < 0 && g_node[idx].en < 64) put = g_node[idx].en++;
                            if (put >= 0) {
                                g_node[idx].ecode[put] = want;
                                g_node[idx].etime[put] = now_ms() + 5000;
                            }
                        }
                    }
                    logf_("hub: client send routed to '%s'", g_node[idx].name);
                }
            } else {
                /* never silently send from another node's identity: a DM answered through
                   the wrong key is worse than a DM that is not sent at all */
                unsigned char err[4];
                err[0] = PKT_HUB_ERROR;
                err[1] = (unsigned char)(idx < 0 ? 0xFF : idx);
                err[2] = 0;
                err[3] = (len > 2) ? body[2] : 0;   /* the inner command: only chat
                                                       messages deserve a chat line */
                client_write_frame(err, len > 2 ? 4 : 3);
                logf_("hub: client send for node %d dropped (down), the client is told", idx);
            }
        } else if (len >= 2 && body[0] == PKT_HUB_REFRESH) {
            /* the client wants a fresh SELF_INFO from the secondaries: close the link and
               let the retry loop reconnect - the node answers the handshake again. The
               primary is never touched: its session carries the client. */
            int idx = body[1], i;
            for (i = 0; i < g_nodes; i++) {
                if (idx != 0xFF && i != idx) continue;
                if (i == g_primary) continue;
                logf_("hub: re-reading '%s' (client asked, session reopened)", g_node[i].name);
                node_close(i);
            }
        } else if (len >= 1 && body[0] == CMD_GET_CONTACTS) {
            unsigned int since = (len >= 5) ? le32(body + 1) : 0;
            DWORD tnow = now_ms();
            /* the union is a snapshot of the nodes' tables: serve it while it is fresh,
               otherwise ask every node again and hold the client for a few seconds */
            if (g_contacts_ready && (DWORD)(tnow - g_contacts_built) < g_contacts_ttl &&
                !contacts_dumps_pending()) {
                contacts_serve(since);
            } else if (g_wait_parked) {
                logf_("contacts: request ignored, another one is already waiting");
            } else {
                g_wait_parked = 1;
                g_wait_since = since;
                g_wait_deadline = tnow + 8000;
                if (!g_contacts_ready || (DWORD)(tnow - g_contacts_built) >= g_contacts_ttl)
                    request_dumps();
                else
                    logf_("contacts: waiting for %d node dump(s) before serving the union",
                          contacts_dumps_pending());
            }
        } else if (len >= 1 && body[0] == CMD_SEND_TXT_MSG &&
                   raw_send_intercept(-1, body, len)) {
            /* the hub sends this DM itself as the main identity */
        } else if (len >= 1 && body[0] == CMD_SEND_CHANNEL_TXT &&
                   raw_chan_intercept(-1, body, len)) {
            /* the hub builds the channel GRP_TXT itself and sends it via a capable node */
        } else if (!node_up(&g_node[g_primary])) {
            /* the primary is down: tell the client about a message it just sent (0xA4), but
               do not kill the session over it - it would reconnect, dump the whole table
               again and do the same. A heartbeat is answered here with the hub PC's time:
               dropping it made the client reconnect every 45 s while the node was down. */
            static DWORD said = 0;
            int hb_answered = 0;
            if (len >= 1 && (body[0] == 0x02 || body[0] == 0x03)) {
                unsigned char err[4];
                err[0] = PKT_HUB_ERROR;
                err[1] = (unsigned char)g_primary;
                err[2] = 1;                       /* 1 = the node is down */
                err[3] = body[0];                 /* the refused command */
                client_write_frame(err, 4);
            } else if (len >= 1 && body[0] == 0x05) {   /* CMD_GET_DEVICE_TIME heartbeat */
                unsigned char ct[5];
                unsigned int t = (unsigned int)time(NULL);
                ct[0] = PKT_CURR_TIME;
                ct[1] = (unsigned char)(t & 0xFF);
                ct[2] = (unsigned char)((t >> 8) & 0xFF);
                ct[3] = (unsigned char)((t >> 16) & 0xFF);
                ct[4] = (unsigned char)((t >> 24) & 0xFF);
                client_write_frame(ct, 5);
                hb_answered = 1;
            }
            if (!hb_answered && (!said || (DWORD)(now_ms() - said) > 10000)) {
                said = now_ms();
                logf_("hub: primary is down, frame 0x%02x dropped", body[0]);
            }
        } else {
            node_send_client_frame(&g_node[g_primary], body, len);
        }
        memmove(g_client_buf, g_client_buf + i0 + 3 + len,
                (size_t)(g_client_len - i0 - 3 - len));
        g_client_len -= i0 + 3 + len;
    }
}

/* ---------- primary failover ---------- */

/* The primary changed (failover or failback): keep an already exported main key in
   RAM so the identity survives, or ask the new primary for its key if none was loaded. */
static void primary_identity_note(int idx)
{
    if (g_ident_on && g_main_key_ok) {
        const char *mn = (g_main_node >= 0 && g_main_node < g_nodes && g_node[g_main_node].name[0])
                         ? g_node[g_main_node].name : "?";
        logf_("identity: primary switched to '%s'; main key of '%s' kept in RAM (identity survives failover)",
              g_node[idx].name, mn);
    } else if (g_ident_on && echo_set_pub(g_node[idx].self, g_node[idx].self_n)) {
        /* no key was loaded yet: fall back to asking the new primary for its key */
        g_key_asked = 0;
        g_key_pending = 0;
        g_key_node = -1;
        echo_request_key(idx);
    }
}

static void pick_primary(void)
{
    int i;
    DWORD now = now_ms();
    if (g_primary_home < 0 || g_primary_home >= g_nodes) g_primary_home = g_primary;
    if (node_up(&g_node[g_primary])) {
        g_primary_down_t = 0;
        /* failback: after a failover return to the configured primary once it has
           stayed up for 15 s, so a flapping link does not move the client again */
        if (g_primary != g_primary_home && node_up(&g_node[g_primary_home])) {
            if (!g_primary_home_t) { g_primary_home_t = now ? now : 1; return; }
            if ((DWORD)(now - g_primary_home_t) >= 15000) {
                int old = g_primary;
                g_primary = g_primary_home;
                g_primary_down_t = 0;
                g_primary_home_t = 0;
                logf_("hub: primary '%s' is back for 15 s, returning from '%s' to '%s'",
                      g_node[g_primary].name, g_node[old].name, g_node[g_primary].name);
                primary_identity_note(g_primary);
                client_close();            /* the client reconnects and gets the home SELF_INFO */
            }
        } else {
            g_primary_home_t = 0;
        }
        return;
    }
    g_primary_home_t = 0;
    if (!g_primary_down_t) { g_primary_down_t = now ? now : 1; return; }
    if ((DWORD)(now - g_primary_down_t) < 10000) return;   /* give it ten seconds */
    /* deterministic order: the next live node after the current primary in config order */
    for (i = 1; i < g_nodes; i++) {
        int k = (g_primary + i) % g_nodes;
        if (k == g_primary || !node_up(&g_node[k])) continue;
        logf_("hub: primary '%s' has been down for %d s, switching to '%s'",
              g_node[g_primary].name, (int)((now - g_primary_down_t) / 1000),
              g_node[k].name);
        g_primary = k;
        g_primary_down_t = 0;
        g_primary_home_t = 0;
        primary_identity_note(k);
        client_close();                /* the client reconnects and gets the new SELF_INFO */
        return;
    }
}

/* ---------- statistics ---------- */

/* what the client shows in its Hub block: per-node counters and the union */
static void put32(unsigned char *p, unsigned int v)
{
    p[0] = (unsigned char)(v & 0xFF);
    p[1] = (unsigned char)((v >> 8) & 0xFF);
    p[2] = (unsigned char)((v >> 16) & 0xFF);
    p[3] = (unsigned char)((v >> 24) & 0xFF);
}

static void hub_stats(void)
{
    unsigned char b[256];
    int i, p = 0;
    if (g_client == INVALID_SOCKET) return;
    b[p++] = PKT_HUB_STAT;
    b[p++] = (unsigned char)g_nodes;
    for (i = 0; i < g_nodes; i++) {
        long snr = g_node[i].frames ? g_node[i].snr4_sum / (long)g_node[i].frames : 0;
        long rssi = g_node[i].frames ? g_node[i].rssi_sum / (long)g_node[i].frames : 0;
        b[p++] = (unsigned char)i;
        b[p++] = (unsigned char)((node_up(&g_node[i]) ? 1 : 0) | (i == g_primary ? 2 : 0));
        put32(b + p, (unsigned)g_node[i].msgs); p += 4;
        put32(b + p, (unsigned)g_node[i].frames); p += 4;
        b[p++] = (unsigned char)(signed char)(snr < -128 ? -128 : (snr > 127 ? 127 : snr));
        b[p++] = (unsigned char)(signed char)(rssi < -128 ? -128 : (rssi > 127 ? 127 : rssi));
    }
    put32(b + p, g_only_primary); p += 4;
    put32(b + p, g_only_other); p += 4;
    put32(b + p, g_both); p += 4;
    /* optional tail: how long each node has been down, in seconds. A client that does not
       know this field simply stops reading before it. */
    for (i = 0; i < g_nodes; i++) {
        unsigned long sec = 0;
        if (!node_up(&g_node[i]) && g_node[i].down_t) {
            sec = (now_ms() - g_node[i].down_t) / 1000;
            if (sec > 65535) sec = 65535;
        }
        b[p++] = (unsigned char)(sec & 0xFF);
        b[p++] = (unsigned char)((sec >> 8) & 0xFF);
    }
    /* optional tail 2: one reason byte per node (HUB_WHY_*). Older clients stop before it. */
    for (i = 0; i < g_nodes; i++)
        b[p++] = (unsigned char)g_node[i].reason;
    /* optional tail 3: hub layer counters since start */
    put32(b + p, (unsigned)g_cnt_echo); p += 4;
    put32(b + p, (unsigned)g_cnt_ack); p += 4;
    put32(b + p, (unsigned)g_cnt_dmsent); p += 4;
    put32(b + p, (unsigned)g_cnt_dmfb); p += 4;
    put32(b + p, (unsigned)g_cnt_chansent); p += 4;
    put32(b + p, (unsigned)g_cnt_chanfb); p += 4;
    client_write_frame(b, p);
}

static void stats_line(void)
{
    int i;
    char parts[512];
    int p = 0;
    parts[0] = 0;
    for (i = 0; i < g_nodes; i++) {
        double snr = g_node[i].frames ? (double)g_node[i].snr4_sum / g_node[i].frames / 4.0 : 0.0;
        double rssi = g_node[i].frames ? (double)g_node[i].rssi_sum / g_node[i].frames : 0.0;
        /* snprintf returns the length it WOULD have written, so a full line pushes p past
           the buffer and the next sizeof-p is a huge size_t. Bound both. */
        if (p >= (int)sizeof(parts) - 1) break;
        {
            int room = (int)sizeof(parts) - p;
            int wrote = snprintf(parts + p, (size_t)room,
                                 "%s%s: msgs=%lu rx=%lu snr=%+.1f rssi=%.0f%s",
                                 i ? " | " : "", g_node[i].name, g_node[i].msgs, g_node[i].frames,
                                 snr, rssi, (i == g_primary) ? " (primary)" : "");
            if (wrote < 0) break;
            if (wrote >= room) { p = (int)sizeof(parts) - 1; break; }
            p += wrote;
        }
    }
    logf_("stats: %s | union: only_primary=%lu only_other=%lu both=%lu",
          parts, g_only_primary, g_only_other, g_both);
}

/* ---------- main loop ---------- */

/* a closed console window must not look like a crash: say so and let the links close */
/* ---------- config reload ---------- */

static ULONGLONG file_mtime(const char *path)
{
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fa)) return 0;
    return ((ULONGLONG)fa.ftLastWriteTime.dwHighDateTime << 32) |
           fa.ftLastWriteTime.dwLowDateTime;
}

/* hub.ini changed on disk: drop the nodes, read the file again, reconnect. The client is
   closed on purpose - it reconnects by itself and takes the new SELF_INFO. */
static void reload_config(void)
{
    char old_log[MAX_PATH];
    char old_host[64];
    int old_port = g_listen_port;
    int i;
    strncpy(old_log, g_log_path, sizeof(old_log) - 1);
    old_log[sizeof(old_log) - 1] = 0;
    strncpy(old_host, g_listen_host, sizeof(old_host) - 1);
    old_host[sizeof(old_host) - 1] = 0;

    client_close();
    for (i = 0; i < g_nodes; i++) {
        node_close(i);
        if (g_node[i].rx) {
            sec_zero(g_node[i].rx, RXBUF);
            free(g_node[i].rx);
            g_node[i].rx = NULL;
        }
        outq_free(&g_node[i].out);
        node_hold_free(&g_node[i]);
        node_cq_free(&g_node[i]);
    }
    g_nodes = 0;
    g_primary = 0;
    /* Node bitmasks and counters refer to the old list: after a reorder or a shorter list
       they would decrement another node's bucket. Start the union state from scratch. */
    g_seen_n = 0;
    g_seen_head = 0;
    g_only_primary = 0;
    g_only_other = 0;
    g_both = 0;
    g_backlog_n = 0;
    g_contacts_n = 0;
    g_contacts_last = 0;
    g_contacts_ready = 0;
    g_contacts_served = 0;
    g_contacts_built = 0;
    g_refresh_done = 0;
    g_refresh_t = 0;
    g_ask_mask = 0;
    g_dump_done_mask = 0;
    g_refresh_deadline = 0;
    g_contacts_n_before = 0;
    g_dump_to_client = 0;
    if (!load_config(g_cfg_path)) return;
    identity_apply();
    if (g_ack_cfg && !g_ident_cfg)
        logf_("ack: ack=1 ignored because the identity layer is off");
    if (g_send_cfg && !g_ident_cfg)
        logf_("rawsend: send=1 ignored because the identity layer is off");
    for (i = 0; i < g_nodes; i++) node_try_connect(i);
    if (strcmp(old_host, g_listen_host) != 0 || old_port != g_listen_port) {
        /* the socket is still bound to the old address: keep the values honest */
        logf_("config: listen is now %s:%d - restart the hub for that to take effect",
              g_listen_host, g_listen_port);
        strncpy(g_listen_host, old_host, sizeof(g_listen_host) - 1);
        g_listen_host[sizeof(g_listen_host) - 1] = 0;
        g_listen_port = old_port;
    }
    if (strcmp(old_log, g_log_path) != 0) {
        if (g_log) fclose(g_log);
        g_log = fopen(g_log_path, "a");
        g_log_bytes = 0;
        logf_("config: log moved to %s", g_log_path);
    }
}

/* the node list from the client's ini: "Name@addr,Name@addr" */
static int hub_parse_nodes(const char *list)
{
    char buf[1024];
    char *p;
    strncpy(buf, list, sizeof(buf) - 1);
    buf[sizeof(buf) - 1] = 0;
    p = buf;
    while (*p) {
        char *comma = strpbrk(p, ",;");
        if (comma) *comma = 0;
        while (*p == ' ' || *p == '\t') p++;
        if (*p) add_node(p);
        if (!comma) break;
        p = comma + 1;
    }
    if (g_nodes <= 0) {
        logf_("config: the client's node list has no usable entry");
        return 0;
    }
    g_primary_home = g_primary;
    g_primary_home_t = 0;
    logf_("config: %d node(s) from the client's ini, primary '%s'",
          g_nodes, g_node[g_primary].name);
    return 1;
}

/* the startup, the loop and the cleanup, with the config already in the globals */
static int hub_common(HANDLE ready)
{
    WSADATA wsa;
    DWORD t_stats, t_hub_stats;
    int i;

    g_hub_ready = ready;

    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        logf_("hub: WSAStartup failed");
        if (ready) SetEvent(ready);
        return 1;
    }
    g_log = fopen(g_log_path, "a");
    if (g_log) {
        /* seek on a stream opened in append mode is not portable: size it from a second,
           read-only stream (ftell can come back 0 otherwise and rotation never fires) */
        FILE *rf = fopen(g_log_path, "rb");
        if (rf) {
            if (fseek(rf, 0, SEEK_END) == 0) {
                long sz = ftell(rf);
                if (sz > 0) g_log_bytes = (unsigned long)sz;
            }
            fclose(rf);
        }
    }
    logf_("hub: built %s %s", __DATE__, __TIME__);
    logf_("hub: log %s, rotates at %d KB", g_log_path, LOG_MAX / 1024);
    if (g_ack_cfg && !g_ident_cfg)
        logf_("ack: huback=1 ignored because the identity layer is off");
    if (g_send_cfg && !g_ident_cfg)
        logf_("rawsend: send=1 ignored because the identity layer is off");
    if (_stricmp(g_listen_host, "localhost") == 0) {
        strncpy(g_listen_host, "127.0.0.1", sizeof(g_listen_host) - 1);
        g_listen_host[sizeof(g_listen_host) - 1] = 0;
    }
    if (g_listen_port <= 0 || g_listen_port >= 65536) {
        logf_("hub: invalid listen address or port in config, not starting");
        if (ready) SetEvent(ready);
        return 1;
    }
    if (strcmp(g_listen_host, "127.0.0.1") != 0)
        logf_("hub: WARNING: listening on %s - anyone on that network can key the radio, "
              "there is no password", g_listen_host);
    g_client_buf = (char *)malloc(RXBUF);
    if (!g_client_buf) { if (ready) SetEvent(ready); return 1; }

    g_listen = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (g_listen != INVALID_SOCKET) {
        BOOL one = TRUE;
        struct sockaddr_in sa;
        /* exclusive, not REUSEADDR: on Windows REUSEADDR lets a second instance bind the
           same port and the two silently split the clients */
        setsockopt(g_listen, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (const char *)&one, sizeof(one));
        memset(&sa, 0, sizeof(sa));
        sa.sin_family = AF_INET;
        sa.sin_port = htons((unsigned short)g_listen_port);
        if (inet_pton(AF_INET, g_listen_host, &sa.sin_addr) != 1) {
            logf_("hub: invalid listen address '%s', not starting", g_listen_host);
            closesocket(g_listen);
            g_listen = INVALID_SOCKET;
            if (ready) SetEvent(ready);
            return 1;
        }
        if (bind(g_listen, (struct sockaddr *)&sa, sizeof(sa)) != 0 ||
            listen(g_listen, 1) != 0) {
            logf_("hub: cannot listen on %s:%d (error %d)", g_listen_host, g_listen_port,
                  WSAGetLastError());
            if (ready) SetEvent(ready);
            return 1;
        }
        sock_nonblock(g_listen);
    }
    logf_("hub: listening on %s:%d, %d node(s)", g_listen_host, g_listen_port, g_nodes);
    if (ready) SetEvent(ready);
    t_hub_stats = now_ms() + HUB_STATS_MS;

    for (i = 0; i < g_nodes; i++) node_try_connect(i);
    t_stats = now_ms() + STATS_MS;

    for (;;) {
        fd_set rf, wf;
        struct timeval tv;
        DWORD now = now_ms();
        int maxfd = 0, n;

        if (g_hub_stop) break;

        FD_ZERO(&rf);
        FD_ZERO(&wf);
        if (g_client == INVALID_SOCKET && g_listen != INVALID_SOCKET) {
            FD_SET(g_listen, &rf);
            if ((int)g_listen > maxfd) maxfd = (int)g_listen;
        }
        if (g_client != INVALID_SOCKET) {
            FD_SET(g_client, &rf);
            if (outq_pending(&g_client_out)) FD_SET(g_client, &wf);
            if ((int)g_client > maxfd) maxfd = (int)g_client;
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->s == INVALID_SOCKET) continue;
            if (nd->state == 1) FD_SET(nd->s, &wf);
            else if (nd->state == 2) {
                FD_SET(nd->s, &rf);
                if (outq_pending(&nd->out)) FD_SET(nd->s, &wf);
            }
            if ((int)nd->s > maxfd) maxfd = (int)nd->s;
        }
        tv.tv_sec = 0;
        {   int paced = 0;
            for (i = 0; i < g_nodes; i++)
                if (g_node[i].cq_len > 0) { paced = 1; break; }
            tv.tv_usec = paced ? 5 * 1000 : 100 * 1000;
        }
        n = select(maxfd + 1, &rf, &wf, NULL, &tv);
        if (n > 0) {
            if (g_listen != INVALID_SOCKET && g_client == INVALID_SOCKET &&
                FD_ISSET(g_listen, &rf)) client_accept();
            if (g_client != INVALID_SOCKET && FD_ISSET(g_client, &rf)) client_read();
            if (g_client != INVALID_SOCKET && FD_ISSET(g_client, &wf)) {
                if (outq_flush(&g_client_out) < 0) {
                    logf_("client: send failed, closing the session");
                    client_close();
                }
            }
            for (i = 0; i < g_nodes; i++) {
                node_t *nd = &g_node[i];
                if (nd->s == INVALID_SOCKET) continue;
                if (nd->state == 1 && FD_ISSET(nd->s, &wf)) node_check_connect(i);
                else if (nd->state == 2) {
                    if (FD_ISSET(nd->s, &rf)) node_read(i);
                    if (nd->s != INVALID_SOCKET && FD_ISSET(nd->s, &wf) &&
                        outq_flush(&nd->out) < 0) {
                        logf_("node '%s': send failed", nd->name);
                        node_close(i);
                    }
                }
            }
        }
        /* An outq that failed to grow (2 MB cap / OOM) or hit a hard send error marks
           the peer failed; close it instead of silently dropping every later frame. */
        if (g_client != INVALID_SOCKET && g_client_out.failed) {
            logf_("client: send queue failed, closing the session");
            client_close();
        }
        for (i = 0; i < g_nodes; i++) {
            if (g_node[i].state == 2 && g_node[i].out.failed) {
                logf_("node '%s': send queue failed, closing the link", g_node[i].name);
                node_close(i);
            }
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->is_com && nd->state == 2) com_read(i);   /* no socket: poll the port */
        }
        now = now_ms();
        for (i = 0; i < g_nodes; i++)
            if (g_node[i].state == 2) node_cq_flush(&g_node[i], now);
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->is_ble) hub_ble_poll(i);                  /* BLE status lines */
        }
        for (i = 0; i < g_nodes; i++) {                       /* BLE link is listening: TCP to it */
            node_t *nd = &g_node[i];
            if (nd->is_ble && nd->state == 1 && nd->s == INVALID_SOCKET &&
                (nd->ble_proc || nd->ble_bridge) && nd->ble_listening)
                node_try_connect(i);
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->state == 0 && (int)(now - nd->t_retry) >= 0) node_try_connect(i);
            else if (nd->state == 1 && (int)(now - nd->t_retry) >= 0) node_close(i);
        }
        /* A TCP peer can stay open and never answer again (WiFi zombie, pulled cable,
           NAT timeout). A write still succeeds into the local buffer, so only reading
           proves the node is alive: ask every up node for its clock at a steady pace
           and reopen a link that produced no complete frame for NODE_DEAD_MS. Without
           this the hub kept a dead primary "up" forever and never failed over. */
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->state != 2 || !nd->hs_ok) continue;
            if (nd->t_seen && (int)(now - nd->t_seen) >= NODE_DEAD_MS) {
                logf_("node '%s': silent for %d s, reopening the link",
                      nd->name, NODE_DEAD_MS / 1000);
                nd->reason = HUB_WHY_TIMEOUT;
                /* a healthy node answers the 5 s heartbeat, so this is a zombie or a
                   wedged firmware: a COM node gets a reset pulse when the link reopens */
                nd->hs_fails++;
                node_pace_slow(nd);
                node_close(i);
                continue;
            }
            if ((int)(now - nd->t_hb) >= 0) {
                unsigned char hb = 0x05;            /* CMD_GET_DEVICE_TIME, no radio TX */
                send_frame(nd, &hb, 1);
                nd->t_hb = now + NODE_HB_MS;
            }
        }
        pick_primary();
        if (g_ident_on) echo_tick(now);
        if (g_ack_on || g_send_on || g_chanraw_on) raw_tick(now);
        if (g_wait_parked) {
            if (g_refresh_done && g_contacts_ready && !g_ask_mask && !contacts_dumps_pending()) {
                g_wait_parked = 0;
                contacts_serve(g_wait_since);
            } else if ((int)(now - g_wait_deadline) >= 0) {
                g_wait_parked = 0;
                if (g_contacts_ready) {
                    /* a refresh that did not finish still leaves a usable list: serve it */
                    logf_("contacts: refresh did not finish in time, serving the stored union");
                    contacts_serve(g_wait_since);
                } else {
                    unsigned char req[5];
                    int len = g_wait_since ? 5 : 1;
                    req[0] = CMD_GET_CONTACTS;
                    req[1] = (unsigned char)(g_wait_since & 0xFF);
                    req[2] = (unsigned char)((g_wait_since >> 8) & 0xFF);
                    req[3] = (unsigned char)((g_wait_since >> 16) & 0xFF);
                    req[4] = (unsigned char)((g_wait_since >> 24) & 0xFF);
                    g_dump_to_client = 1;
                    logf_("contacts: union not ready in time, forwarding the request");
                    if (g_node[g_primary].state == 2)
                        send_frame(&g_node[g_primary], req, len);
                }
            }
        }
        /* a half frame that never finishes means the peer stopped mid-write: resync instead
           of holding it forever (the old code waited until the buffer was full) */
        if (g_client != INVALID_SOCKET && g_client_len > 0 &&
            (DWORD)(now_ms() - g_client_rx_t) > 5000) {
            logf_("client: half a frame for 5 s, dropping it");
            g_client_len = 0;
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->state == 2 && nd->rx_len > 0 &&
                (DWORD)(now_ms() - nd->t_rx) > 5000) {
                logf_("node '%s': half a frame for 5 s, reopening", nd->name);
                node_pace_slow(nd);
                node_close(i);
            }
        }
        /* a refresh is finished when every asked node has dumped: then a contact nobody
           lists any more is removed; if a dump did not finish, keep what the silent nodes
           knew and remove nothing this time */
        if (g_ask_mask) {
            if ((g_dump_done_mask & g_ask_mask) == g_ask_mask) {
                prune_union();
                g_ask_mask = 0;
            } else if ((int)(now - g_refresh_deadline) >= 0) {
                int k;
                for (k = 0; k < g_contacts_n; k++)
                    g_contacts[k].mask |= (unsigned short)(g_saved_mask[k] & g_ask_mask);
                for (k = 0; k < g_nodes; k++)
                    if (g_ask_mask & (1u << k)) g_node[k].dump_pending = 0;
                logf_("contacts: refresh incomplete, nothing removed");
                g_ask_mask = 0;
            }
        }
        /* a node that connects but never answers APP_START is not "up": repeat
           APP_START once a second up to the deadline (a board that was just reset
           needs about two seconds to boot), and only then drop the link. A COM node
           gets a reset pulse on the next connect after such a failure. */
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->state == 2 && !nd->hs_ok && (int)(now - nd->t_hs) >= 0) {
                if ((int)(now - nd->t_hs_dead) < 0) {
                    send_app_start(nd);
                    nd->t_hs = now + HANDSHAKE_RETRY_MS;
                } else {
                    logf_("node '%s': no SELF_INFO within %d s, retrying", nd->name,
                          HANDSHAKE_DEAD_MS / 1000);
                    nd->reason = HUB_WHY_NO_SELF;
                    nd->hs_fails++;
                    node_close(i);
                }
            }
        }
        /* the firmware drops a client silent for 90 s; with no client attached the hub must
           keep the primary awake by itself, or a TCP primary sees a session flap every 90 s */
        if (g_node[g_primary].state == 2 && g_client == INVALID_SOCKET &&
            (DWORD)(now - g_last_primary_tx) >= 10000) {
            unsigned char hb = 0x05;            /* CMD_GET_DEVICE_TIME */
            send_frame(&g_node[g_primary], &hb, 1);
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (g_client == INVALID_SOCKET) continue;   /* keep messages on the node until a client is here */
            if (i == g_primary || nd->state != 2) continue;
            if ((int)(now - nd->t_poll) >= 0) {
                unsigned char c = CMD_SYNC_NEXT;
                send_frame(nd, &c, 1);
                nd->t_poll = now + POLL_MS;
            }
        }
        if ((int)(now - t_stats) >= 0) { stats_line(); t_stats = now + STATS_MS; }
        if ((int)(now - t_hub_stats) >= 0) { hub_stats(); t_hub_stats = now + HUB_STATS_MS; }
        if ((int)(now - g_cfg_check) >= 0) {
            ULONGLONG mt = file_mtime(g_cfg_path);
            g_cfg_check = now + 5000;
            if (mt && mt != g_cfg_mtime) {
                g_cfg_mtime = mt;
                logf_("config: %s changed, reloading", g_cfg_path);
                reload_config();
            }
        }
    }
    logf_("hub: stopped");
    client_close();
    for (i = 0; i < g_nodes; i++) {
        node_close(i);
        if (g_node[i].rx) {
            sec_zero(g_node[i].rx, RXBUF);
            free(g_node[i].rx);
            g_node[i].rx = NULL;
        }
        outq_free(&g_node[i].out);
        node_hold_free(&g_node[i]);
        node_cq_free(&g_node[i]);
    }
    outq_free(&g_client_out);
    echo_clear_key("hub stop");
    if (g_listen != INVALID_SOCKET) { closesocket(g_listen); g_listen = INVALID_SOCKET; }
    if (g_log) { fclose(g_log); g_log = NULL; }
    free(g_client_buf);
    g_client_buf = NULL;
    if (g_hub_ready) { SetEvent(g_hub_ready); g_hub_ready = NULL; }
    return 0;
}

/* ---------- a second run in the same process ---------- */

/* The node editor restarts the embedded hub without restarting the client, so every
   global the loop fills in has to go back to its zero before the new run: otherwise the
   second start appends its nodes to the first one's and serves the stale contact union.
   The sockets and buffers are already closed by the tail of hub_common(). */
static void hub_reset_state(void)
{
    int i;
    identity_apply();
    g_ack_rng = (unsigned int)GetTickCount() | 1u;
    if (!g_ack_rng) g_ack_rng = 0x9E3779B9u;
    memset(g_raw_tx, 0, sizeof(g_raw_tx));
    g_raw_tag = 0x80000000u;
    sec_zero(g_main_scalar, sizeof(g_main_scalar));
    memset(g_main_pub, 0, sizeof(g_main_pub));
    g_main_key_ok = 0;
    g_main_pub_ok = 0;
    g_key_pending = 0;
    g_key_asked = 0;
    g_key_node = -1;
    g_main_node = -1;
    g_key_t = 0;
    memset(g_scope_key, 0, sizeof(g_scope_key));
    g_scope_on = 0;
    g_cnt_echo = g_cnt_ack = 0;
    g_cnt_dmsent = g_cnt_dmfb = 0;
    g_cnt_chansent = g_cnt_chanfb = 0;
    g_echo_seen_n = 0;
    g_echo_seen_head = 0;
    for (i = 0; i < g_nodes; i++) {
        if (g_node[i].rx) { sec_zero(g_node[i].rx, RXBUF); free(g_node[i].rx); g_node[i].rx = NULL; }
        outq_free(&g_node[i].out);
        node_hold_free(&g_node[i]);
        node_cq_free(&g_node[i]);
    }
    memset(g_node, 0, sizeof(g_node));
    g_nodes = 0;
    g_primary = 0;
    g_primary_home = 0;
    g_primary_home_t = 0;
    g_primary_down_t = 0;
    g_last_primary_tx = 0;
    g_hub_stop = 0;
    g_hub_ready = NULL;
    g_listen = INVALID_SOCKET;
    g_client = INVALID_SOCKET;
    outq_free(&g_client_out);
    g_client_rx_t = 0;
    g_client_len = 0;
    free(g_client_buf);
    g_client_buf = NULL;
    g_seen_n = 0;
    g_seen_head = 0;
    g_only_primary = 0;
    g_only_other = 0;
    g_both = 0;
    g_backlog_n = 0;
    g_contacts_n = 0;
    g_contacts_last = 0;
    g_contacts_ready = 0;
    g_contacts_served = 0;
    g_contacts_built = 0;
    g_refresh_done = 0;
    g_refresh_t = 0;
    g_ask_mask = 0;
    g_dump_done_mask = 0;
    g_refresh_deadline = 0;
    g_contacts_n_before = 0;
    g_dump_to_client = 0;
    g_wait_parked = 0;
    g_wait_since = 0;
    g_wait_deadline = 0;
}

/* ---------- the two front doors ---------- */

/* a hub.ini on disk (the console exe, and the desktop client when it has no nodes=) */
int hub_run(const char *cfg_in, HANDLE ready)
{
    char cfg[MAX_PATH];
    hub_reset_state();
    strncpy(cfg, cfg_in, sizeof(cfg) - 1);
    cfg[sizeof(cfg) - 1] = 0;
    if (!load_config(cfg)) { if (ready) SetEvent(ready); return 1; }
    identity_apply();
    strncpy(g_cfg_path, cfg, sizeof(g_cfg_path) - 1);
    g_cfg_path[sizeof(g_cfg_path) - 1] = 0;
    g_cfg_mtime = file_mtime(g_cfg_path);
    g_cfg_check = now_ms() + 5000;
    return hub_common(ready);
}

/* the node list from the client's ini: no file, no reload, listen on the client's own port */
int hub_run_inline(const char *nodes, const char *log_path, int port, HANDLE ready)
{
    hub_reset_state();
    if (!hub_parse_nodes(nodes)) { if (ready) SetEvent(ready); return 1; }
    strncpy(g_listen_host, "127.0.0.1", sizeof(g_listen_host) - 1);
    g_listen_host[sizeof(g_listen_host) - 1] = 0;
    g_listen_port = port;
    if (log_path && log_path[0]) {
        strncpy(g_log_path, log_path, sizeof(g_log_path) - 1);
        g_log_path[sizeof(g_log_path) - 1] = 0;
    }
    g_cfg_path[0] = 0;                 /* nothing to watch */
    g_cfg_check = now_ms() + 5000;
    return hub_common(ready);
}
