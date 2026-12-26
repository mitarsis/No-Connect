/* mc_hub.c - hub engine: one client, several MeshCore companion nodes.
 *
 * The client talks to 127.0.0.1:5098 and believes it is one node. Everything it sends goes
 * to the primary node verbatim and everything the primary sends goes back. Channel messages
 * that a secondary node receives are wrapped in a 0x21 frame (node index + the original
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
#define COM_FRAME_GAP_MS   4     /* serial frames closer than this get a short pause */

/* why a node is down: sent in the PKT_HUB_STAT tail so the client can say what happened
   instead of a bare "offline". 0 = up / unknown. */
#define HUB_WHY_NONE     0
#define HUB_WHY_TIMEOUT  1   /* TCP connect timed out: no answer from the host */
#define HUB_WHY_REFUSED  2   /* connect failed immediately: port closed or busy */
#define HUB_WHY_NO_SELF  3   /* connected, but no APP_START / SELF_INFO in time */
#define HUB_WHY_HELPER   4   /* noconnect-ble.exe missing, failed or exited */
#define HUB_WHY_PIN      5   /* BLE pairing failed / PIN needed */
#define HUB_WHY_COM      6   /* COM port could not be opened */
#define HUB_WHY_DNS      7   /* host name did not resolve */
#define HUB_WHY_OTHER    8   /* socket/other failure */

#define CMD_APP_START    0x01
#define CMD_SYNC_NEXT    0x0A
#define CMD_GET_CONTACTS 0x04
#define CMD_GET_STATS    0x38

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
    unsigned char self[176];/* the SELF_INFO it answered the handshake with */
    int     self_n;
    /* BLE node: the hub starts noconnect-ble.exe for it and talks TCP to that helper */
    int     is_ble;
    char    ble_target[64]; /* device name or address given after BLE: in hubnodes */
    HANDLE  ble_proc;
    HANDLE  ble_pipe;       /* helper stdout: status lines ("listening <port>") */
    int     ble_listening;
    int     ble_port;       /* local TCP port picked for the helper */
    char    ble_line[256];
    int     ble_line_n;
    char    ble_pin[16];    /* PIN for the BLE helper, "123456" by default */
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

/* "up" means the node answered APP_START with SELF_INFO, not merely that a TCP or
   BLE-helper socket was accepted: a helper that dials the radio, accepts the hub and
   dies a tick later must not reset the primary-down timer or show as online. */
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
        }
    }
    fclose(f);
    if (primary[0]) {
        int i;
        for (i = 0; i < g_nodes; i++)
            if (!_stricmp(g_node[i].name, primary)) { g_primary = i; break; }
    }
    if (g_nodes == 0) { logf_("config: no nodes"); return 0; }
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
    if (!nd->is_com) return outq_frame(&nd->out, 0x3C, body, len);
    if (nd->h == INVALID_HANDLE_VALUE || len < 0 || len > 512) {
        static int said = 0;
        if (!said) {
            said = 1;
            logf_("node '%s': frame of %d bytes on the serial port (max %d) dropped", nd->name,
                  len, 512);
        }
        return 0;
    }
    /* Small pause between back-to-back writes to a serial companion. A bare-metal
       firmware with a tiny UART RX FIFO (ommesh-fw D356 drops 200 bytes in one burst:
       31 of 40 replies, then deaf until reset) loses sync when frames arrive with no
       gap; 4 ms per frame is invisible at the protocol level (measured 26.12.2026). */
    if (nd->t_tx) {
        DWORD gap = now_ms() - nd->t_tx;
        if (gap < (DWORD)COM_FRAME_GAP_MS) Sleep((DWORD)COM_FRAME_GAP_MS - gap);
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
        else { slot = g_seen_head; g_seen_head = (g_seen_head + 1) % SEEN_MAX; }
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

/* merge one contact record; the freshest advert wins, the key is the identity */
static void contact_ingest(int node, const unsigned char *b, int n)
{
    unsigned int adv;
    int i;
    DWORD nw;
    if (n < CONTACT_MIN || b[0] != 0x03) return;
    /* A BLE dump of ~350 contacts takes ~25 s (measured live on Node_A), far longer
       than the 8 s TCP deadline. Every record is progress: push the fallback and
       refresh deadlines out while records keep arriving, or the hub gives up in the
       middle of the dump and forwards only the tail to the client. */
    nw = now_ms();
    if (g_ask_mask) g_refresh_deadline = nw + 5000;
    if (g_wait_parked) g_wait_deadline = nw + 5000;
    /* the adv field ends at byte 135; a shorter record (an older firmware) still gets
       ingested, with adv 0 it just never wins over a fresher copy */
    adv = (n >= CONTACT_ADV_OFF + 4) ? le32(b + CONTACT_ADV_OFF) : 0;
    for (i = 0; i < g_contacts_n; i++) {
        if (memcmp(g_contacts[i].body + CONTACT_PUB_OFF, b + CONTACT_PUB_OFF, 32) != 0) continue;
        g_contacts[i].mask |= (unsigned short)(1u << node);
        if (adv >= g_contacts[i].adv && n <= CONTACT_MAX_BODY) {
            memcpy(g_contacts[i].body, b, (size_t)n);
            g_contacts[i].len = n;
            g_contacts[i].adv = adv;
            if (adv > g_contacts_last) g_contacts_last = adv;
        }
        return;
    }
    if (g_contacts_n >= MAX_CONTACTS || n > CONTACT_MAX_BODY) return;
    memcpy(g_contacts[g_contacts_n].body, b, (size_t)n);
    g_contacts[g_contacts_n].len = n;
    g_contacts[g_contacts_n].adv = adv;
    g_contacts[g_contacts_n].mask = (unsigned short)(1u << node);
    if (adv > g_contacts_last) g_contacts_last = adv;
    g_contacts_n++;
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
    }
    if (b[0] == PKT_LOG_RX && n >= 4) {
        g_node[i].frames++;
        g_node[i].snr4_sum += (b[1] > 127) ? (int)b[1] - 256 : (int)b[1];
        g_node[i].rssi_sum += (b[2] > 127) ? (int)b[2] - 256 : (int)b[2];
    }
    /* contacts are collected from every node and served to the client as one list */
    if (b[0] == 0x03) {
        contact_ingest(i, b, n);
        if (i == g_primary && g_dump_to_client) client_write_frame(b, n);
        if (i != g_primary) {
        int e;
        for (e = 0; e < g_node[i].en; e++) {
            if (g_node[i].ecode[e] == 0x03 && (long)(now_ms() - g_node[i].etime[e]) < 0) {
                int q;
                for (q = e; q < g_node[i].en - 1; q++) {
                    g_node[i].ecode[q] = g_node[i].ecode[q + 1];
                    g_node[i].etime[q] = g_node[i].etime[q + 1];
                }
                g_node[i].en--;
                if (inject(i, b, n))
                    logf_("hub: contact record from '%s' forwarded to the client", g_node[i].name);
                break;
            }
        }
    }
        return;
    }
    if (b[0] == 0x02) {                     /* CONTACT_START */
        if (i == g_primary && g_dump_to_client) client_write_frame(b, n);
        return;
    }
    if (b[0] == 0x04) {                     /* CONTACT_END */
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
    if (nd->is_com)
        logf_("node '%s': %s (%s), retrying every %d s", nd->name, why, nd->host, RETRY_MS / 1000);
    else if (nd->is_ble)
        logf_("node '%s': %s (BLE %s), retrying every %d s", nd->name, why, nd->ble_target,
              RETRY_MS / 1000);
    else
        logf_("node '%s': %s (%s:%d), retrying every %d s", nd->name, why, nd->host, nd->port,
              RETRY_MS / 1000);
}

static void node_close(int i);

/* ---------- BLE nodes: one noconnect-ble.exe helper per node ----------
   The helper bridges a MeshCore BLE companion to 127.0.0.1:<port> with the same 0x3C/0x3E
   framing as a TCP companion, so the socket code works unchanged once the helper prints
   "listening <port>". The helper command may be overridden with MESHCORE_BLE_EXE (used by
   the tests; a value with arguments is allowed, e.g. "python.exe fake_helper.py"). */
static int hub_ble_prefix(WCHAR *out, int cap)
{
    WCHAR env[1024], path[MAX_PATH], alt[MAX_PATH];
    WCHAR *slash;
    DWORD n;
    n = GetEnvironmentVariableW(L"MESHCORE_BLE_EXE", env, 1024);
    if (n > 0 && n < 1024) {
        wcsncpy(out, env, (size_t)cap - 1);
        out[cap - 1] = 0;
        return 1;
    }
    n = GetModuleFileNameW(NULL, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return 0;
    slash = wcsrchr(path, L'\\');
    if (!slash) return 0;
    slash[1] = 0;
    swprintf(alt, MAX_PATH, L"%snoconnect-ble.exe", path);
    if (GetFileAttributesW(alt) == INVALID_FILE_ATTRIBUTES)
        swprintf(alt, MAX_PATH, L"%s..\\noconnect-ble.exe", path);   /* dev build layout */
    if (GetFileAttributesW(alt) == INVALID_FILE_ATTRIBUTES) return 0;
    swprintf(out, (size_t)cap, L"\"%s\"", alt);
    return 1;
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
    int port = hub_free_port();
    if (port <= 0) return 0;
    if (!hub_ble_prefix(prefix, 1024)) {
        logf_("node '%s': noconnect-ble.exe not found next to the hub (or set MESHCORE_BLE_EXE)", nd->name);
        return 0;
    }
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
        logf_("node '%s': cannot start noconnect-ble.exe (err=%u)", nd->name, (unsigned)GetLastError());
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
    logf_("node '%s': starting noconnect-ble.exe for '%s' (local port %d)", nd->name, nd->ble_target, port);
    return 1;
}

static void hub_ble_poll(int i)
{
    node_t *nd = &g_node[i];
    DWORD avail = 0, got = 0;
    char tmp[256];
    if (!nd->ble_pipe) return;
    if (nd->state != 2 && nd->ble_proc &&
        WaitForSingleObject(nd->ble_proc, 0) == WAIT_OBJECT_0) {
        DWORD code = 0;
        GetExitCodeProcess(nd->ble_proc, &code);
        logf_("node '%s': noconnect-ble.exe exited (code %lu)", nd->name, (unsigned long)code);
        if (nd->reason != HUB_WHY_PIN) nd->reason = HUB_WHY_HELPER;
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
                char *line = nd->ble_line;
                int l = nd->ble_line_n;
                line[l] = 0;
                while (l > 0 && line[l - 1] == '\r') line[--l] = 0;
                nd->ble_line_n = 0;
                if (!line[0]) continue;
                if (strncmp(line, "listening", 9) == 0) {
                    nd->ble_listening = 1;
                    nd->t_retry = now_ms() + CONNECT_MS;
                    nd->reason = HUB_WHY_NONE;
                } else if (strstr(line, "pairing failed") || strstr(line, "check the PIN") ||
                           strstr(line, "no PIN given")) {
                    nd->reason = HUB_WHY_PIN;
                } else if (strstr(line, "ble error:") && nd->reason == HUB_WHY_NONE) {
                    nd->reason = HUB_WHY_HELPER;
                }
                logf_("node '%s' ble-helper: %s", nd->name, line);
            } else if (nd->ble_line_n < (int)sizeof(nd->ble_line) - 1) {
                nd->ble_line[nd->ble_line_n++] = ch;
            }
        }
    }
}

static void node_close(int i)
{
    int was = g_node[i].state;
    g_node[i].en = 0;
    /* stop the helper before closing the socket: otherwise it may see the EOF, reconnect
       the radio link or finish its exit log while the hub is already on its way out */
    if (g_node[i].is_ble) {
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
    g_node[i].hs_ok = 0;
    g_node[i].t_hb = 0;
    g_node[i].t_seen = 0;
    g_node[i].t_tx = 0;
    g_node[i].t_grace = 0;
    if (was == 2) g_node[i].down_t = now_ms() ? now_ms() : 1;
    g_node[i].t_retry = now_ms() + RETRY_MS;
    /* a lost link is reported by the caller (it knows why); a failed attempt used to be
       silent, so a dead node looked like a dead hub in the log */
    if (was != 2) {
        unsigned char keep = g_node[i].reason;
        if (was == 1) {
            if (keep != HUB_WHY_HELPER && keep != HUB_WHY_PIN) g_node[i].reason = HUB_WHY_TIMEOUT;
        } else if (keep != HUB_WHY_HELPER && keep != HUB_WHY_PIN &&
                   keep != HUB_WHY_COM && keep != HUB_WHY_DNS && keep != HUB_WHY_OTHER) {
            g_node[i].reason = HUB_WHY_REFUSED;
        }
        node_note_down(i, was == 1 ? "connect timed out" : "connect failed", 0);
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
        if (!nd->ble_proc) {
            if (!hub_ble_spawn(i)) {
                node_note_down(i, "cannot start the BLE helper", HUB_WHY_HELPER);
                nd->t_retry = now_ms() + RETRY_MS;
                return;
            }
            nd->state = 1;
            nd->reason = HUB_WHY_HELPER;      /* no helper/link yet; cleared on listening */
            nd->t_retry = now_ms() + 12000;   /* the helper scan can take a few seconds */
            return;
        }
        if (!nd->ble_listening) { nd->state = 1; return; }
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
    if (g_client != INVALID_SOCKET) closesocket(g_client);
    g_client = INVALID_SOCKET;
    g_client_len = 0;
    outq_reset(&g_client_out);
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
        if (len >= 3 && body[0] == PKT_HUB_SEND) {
            int idx = body[1];
            if (idx >= 0 && idx < g_nodes && node_up(&g_node[idx])) {
                const unsigned char *inner = body + 2;
                int ilen = len - 2;
                send_frame(&g_node[idx], inner, ilen);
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
            if (g_contacts_ready && (DWORD)(tnow - g_contacts_built) < g_contacts_ttl) {
                contacts_serve(since);
            } else if (g_wait_parked) {
                logf_("contacts: request ignored, another one is already waiting");
            } else {
                g_wait_parked = 1;
                g_wait_since = since;
                g_wait_deadline = tnow + 8000;
                request_dumps();
            }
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
            send_frame(&g_node[g_primary], body, len);
        }
        memmove(g_client_buf, g_client_buf + i0 + 3 + len,
                (size_t)(g_client_len - i0 - 3 - len));
        g_client_len -= i0 + 3 + len;
    }
}

/* ---------- primary failover ---------- */

static void pick_primary(void)
{
    int i;
    if (node_up(&g_node[g_primary])) { g_primary_down_t = 0; return; }
    if (!g_primary_down_t) { g_primary_down_t = now_ms() ? now_ms() : 1; return; }
    if ((DWORD)(now_ms() - g_primary_down_t) < 10000) return;   /* give it ten seconds */
    for (i = 0; i < g_nodes; i++) {
        if (i == g_primary || !node_up(&g_node[i])) continue;
        logf_("hub: primary '%s' has been down for %d s, switching to '%s'",
              g_node[g_primary].name, (int)((now_ms() - g_primary_down_t) / 1000),
              g_node[i].name);
        g_primary = i;
        g_primary_down_t = 0;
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
        free(g_node[i].rx);
        g_node[i].rx = NULL;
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
    g_contacts_built = 0;
    g_refresh_done = 0;
    g_refresh_t = 0;
    g_ask_mask = 0;
    g_dump_done_mask = 0;
    g_refresh_deadline = 0;
    g_contacts_n_before = 0;
    g_dump_to_client = 0;
    if (!load_config(g_cfg_path)) return;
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
    char buf[512];
    char *p;
    strncpy(buf, list, sizeof(buf) - 1);
    buf[sizeof(buf) - 1] = 0;
    p = buf;
    while (*p) {
        char *comma = strchr(p, ',');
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
        tv.tv_usec = 100 * 1000;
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
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->is_com && nd->state == 2) com_read(i);   /* no socket: poll the port */
        }
        for (i = 0; i < g_nodes; i++) {
            node_t *nd = &g_node[i];
            if (nd->is_ble) hub_ble_poll(i);                  /* helper status lines */
        }
        for (i = 0; i < g_nodes; i++) {                       /* helper is listening: TCP to it */
            node_t *nd = &g_node[i];
            if (nd->is_ble && nd->state == 1 && nd->s == INVALID_SOCKET &&
                nd->ble_proc && nd->ble_listening)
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
        if (g_wait_parked) {
            if (g_refresh_done && g_contacts_ready && !g_ask_mask) {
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
        free(g_node[i].rx);
        g_node[i].rx = NULL;
    }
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
    for (i = 0; i < g_nodes; i++) { free(g_node[i].rx); g_node[i].rx = NULL; }
    memset(g_node, 0, sizeof(g_node));
    g_nodes = 0;
    g_primary = 0;
    g_primary_down_t = 0;
    g_last_primary_tx = 0;
    g_hub_stop = 0;
    g_hub_ready = NULL;
    g_listen = INVALID_SOCKET;
    g_client = INVALID_SOCKET;
    outq_reset(&g_client_out);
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
