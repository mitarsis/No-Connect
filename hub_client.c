/* hub_client.c - client-side glue for the embedded MeshCore hub.
 *
 * This file is included by noconnect.c as the last part of that translation unit:
 * it needs the client's static state (settings, sockets, logging, UI), but keeping it
 * here separates the hub client logic from the UI and from the shared hub engine in
 * mc_hub.c. Do not compile this file on its own.
 */
/* ---- hub_state ---- */
/* hub: a frame wrapped by the hub names the node that caught it */
char     g_hub_name[MAX_HUB_NODES][33];
char     g_hub_addr[MAX_HUB_NODES][48];   /* "192.168.1.10:5000" or "COM8" */
unsigned char g_hub_trans[MAX_HUB_NODES]; /* 0 TCP, 1 COM, 2 BLE */
char     g_hub_build[40];      /* the hub's build stamp, "Dec  1 2026 23:10:00" */
int      g_hub_nodes = 0;
int      g_hub_src = -1;       /* node index while a wrapped frame is handled */
unsigned long g_hub_msgs[MAX_HUB_NODES], g_hub_rx[MAX_HUB_NODES];
signed char   g_hub_snr[MAX_HUB_NODES], g_hub_rssi[MAX_HUB_NODES];
unsigned char g_hub_flags[MAX_HUB_NODES];   /* bit 0 = up, bit 1 = primary */
int           g_hub_stat_seen = 0;          /* the hub has reported its node states */
unsigned long g_hub_cnt_echo = 0, g_hub_cnt_ack = 0;
unsigned long g_hub_cnt_dm = 0, g_hub_cnt_dmfb = 0;
unsigned long g_hub_cnt_chan = 0, g_hub_cnt_chanfb = 0;
unsigned int  g_hub_down[MAX_HUB_NODES];    /* seconds since the node went down, 0 = up */
unsigned char g_hub_reason[MAX_HUB_NODES];  /* HUB_WHY_* from the PKT_HUB_STAT tail */
int           g_hub_primary = -1;           /* the node the hub calls primary */
unsigned char g_hub_hash[MAX_HUB_NODES], g_hub_repeat[MAX_HUB_NODES];
unsigned char g_hub_dev_known[MAX_HUB_NODES];
int           g_hub_fw[MAX_HUB_NODES];
/* the radio/policy bytes each node reported in its own SELF_INFO at the handshake */
unsigned char g_hub_self_known[MAX_HUB_NODES];
/* the public key each hub node reported in its own SELF_INFO ([4..35] of the frame):
   the exact identity of the radio behind an address, so one node reached over COM and
   over TCP is recognised as the same node (the links are kept, the list only warns) */
unsigned char g_hub_pub[MAX_HUB_NODES][32];
unsigned char g_hub_pub_known[MAX_HUB_NODES];
static unsigned char g_hub_dup_said[MAX_HUB_NODES][MAX_HUB_NODES];
int           g_hub_tx[MAX_HUB_NODES], g_hub_sf[MAX_HUB_NODES], g_hub_cr[MAX_HUB_NODES];
double        g_hub_freq[MAX_HUB_NODES], g_hub_bw[MAX_HUB_NODES];
int           g_hub_acks[MAX_HUB_NODES], g_hub_loc[MAX_HUB_NODES];
int           g_hub_telem[MAX_HUB_NODES], g_hub_manual[MAX_HUB_NODES];
char          g_hub_self_hhmm[MAX_HUB_NODES][6];   /* when that snapshot arrived */
/* channel names as each node reports them: a slot can hold different channels on two nodes */
char          g_hub_ch_name[MAX_HUB_NODES][MAX_CHANS][33];
unsigned char g_hub_ch_known[MAX_HUB_NODES][MAX_CHANS];
/* the 16-byte key each node reported for that slot: the identity of the channel even when
   two nodes use the same slot number for different channels */
unsigned char g_hub_ch_secret[MAX_HUB_NODES][MAX_CHANS][16];
/* a node answers only the slots it actually has and may drop the rest: count on a timer,
   not on "the last index arrived" */
hub_chans_report_t g_chans_report[MAX_HUB_NODES];
unsigned char g_hub_aa_known[MAX_HUB_NODES], g_hub_aa_mask[MAX_HUB_NODES];
int           g_hub_aa_hops[MAX_HUB_NODES];
/* the auto-add policy the user last applied through the hub: a node that was down then
   gets the same mask when it comes back, instead of silently keeping its old policy */
unsigned char g_aa_want_valid = 0;
unsigned char g_aa_want_mask = 0;
int           g_aa_want_hops = 0;
unsigned char g_aa_wait[MAX_HUB_NODES];     /* a reply is expected from this node */
unsigned char g_aa_later[MAX_HUB_NODES];    /* it was down: send the policy on return */
/* A frame aimed at one hub node: the hub routes 0xA2 to that node, and its reply comes
   back wrapped so the log can name the node. -1 or a single-node hub means the primary. */
static int send_via_node(int node, const unsigned char *b, int n)
{
    unsigned char w[2 + MAX_FRAME];
    if (node >= 0 && g_hub_nodes > 1 && node < g_hub_nodes && n <= MAX_FRAME) {
        w[0] = PKT_HUB_SEND;
        w[1] = (unsigned char)node;
        memcpy(w + 2, b, (size_t)n);
        return send_frame(w, n + 2);
    }
    return send_frame(b, n);
}
/* ask one node for every channel slot; the answers come back wrapped and are stored per
   node, so a message caught by a secondary is labelled with that node's channel */
static void query_node_channels(int node)
{
    unsigned char b[2];
    int i;
    if (node < 0 || node >= g_hub_nodes) return;
    b[0] = 0x1F;                      /* CMD_GET_CHANNEL */
    for (i = 0; i < MAX_CHANS; i++) {
        b[1] = (unsigned char)i;
        send_via_node(node, b, 2);
    }
    g_chans_report[node].pending = 1;
    g_chans_report[node].due = GetTickCount() + 3000;
    log_msg("channels: asking '%s' for its %d slots",
            g_hub_name[node][0] ? g_hub_name[node] : "hub node", MAX_CHANS);
}

static int hub_node_chan_count(int i);   /* defined next to the channel table below */

/* the timer side of query_node_channels: whatever came back by now is the node's table.
   A node that became primary while the ask was in flight answers through the ordinary
   path (g_chans), so ask the same helper the panel uses instead of g_hub_ch_name alone. */
static void chans_report_due(void)
{
    int i;
    for (i = 0; i < MAX_HUB_NODES; i++) {
        int n;
        if (!g_chans_report[i].pending) continue;
        if ((long)(GetTickCount() - g_chans_report[i].due) < 0) continue;
        g_chans_report[i].pending = 0;
        n = hub_node_chan_count(i);
        log_msg("channels: '%s' has %d named channel(s)",
                g_hub_name[i][0] ? g_hub_name[i] : "hub node", n);
    }
}

/* the node the hub currently calls primary (bit 1 of its stat flags) */
static int hub_primary_index(void)
{
    int i;
    for (i = 0; i < MAX_HUB_NODES; i++)
        if (g_hub_flags[i] & 2) return i;
    return g_hub_primary;
}

/* "HH:MM" of the local clock, for "snapshot at" labels */
static void self_stamp(char out[6])
{
    time_t t = time(NULL);
    struct tm *lt = localtime(&t);
    if (lt) strftime(out, 6, "%H:%M", lt);
    else { out[0] = '?'; out[1] = '?'; out[2] = 0; }
}

/* the human name of the node a wrapped frame came from, for the log */
static const char *hub_src_name(void)
{
    if (g_hub_src >= 0 && g_hub_src < MAX_HUB_NODES && g_hub_name[g_hub_src][0])
        return g_hub_name[g_hub_src];
    return NULL;
}

/* send one command to every hub node (0xA2), or to the primary when the hub is not in
   use. Settings that describe the radio/mesh are per-node; the log says which node took
   it, so "applied" never means "sent to one and assumed for the rest". */
static int send_to_hub_nodes(const unsigned char *b, int n, const char *what)
{
    int i, sent = 0;
    if (g_hub_nodes > 1) {
        for (i = 0; i < g_hub_nodes; i++) {
            const char *nm = g_hub_name[i][0] ? g_hub_name[i] : "hub node";
            if (send_via_node(i, b, n) == 0) {
                sent++;
                log_msg("%s: sent to '%s'", what, nm);
            } else {
                log_msg("%s: '%s' did not take it (no link)", what, nm);
            }
        }
    } else if (send_frame(b, n) == 0) {
        sent = 1;
    }
    return sent;
}
/* the probe threads read the hub's node list while the reader thread rewrites it: copy the
   list under one lock instead of reading half a name */
CRITICAL_SECTION g_hub_cs;

static void hub_snapshot(hub_snap_t *d)
{
    int i;
    EnterCriticalSection(&g_hub_cs);
    d->n = g_hub_nodes;
    if (d->n < 0) d->n = 0;
    if (d->n > MAX_HUB_NODES) d->n = MAX_HUB_NODES;
    for (i = 0; i < d->n; i++) {
        memcpy(d->name[i], g_hub_name[i], sizeof(d->name[i]));
        memcpy(d->addr[i], g_hub_addr[i], sizeof(d->addr[i]));
        d->trans[i] = g_hub_trans[i];
        d->flags[i] = g_hub_flags[i];
    }
    LeaveCriticalSection(&g_hub_cs);
}
unsigned long g_hub_only_p, g_hub_only_o, g_hub_both;
int      g_hub_status_dirty = 0;   /* the status bar says "Hub" instead of the address */

/* ---- hub_down_text ---- */
/* "no link 3 min" style: how long a hub node has been down (0 = up, or the hub is older
   than the 0xA3 tail that carries this) */
static const WCHAR *hub_down_text(unsigned int sec, unsigned char why, WCHAR *buf, int cap)
{
    const WCHAR *rx = NULL;
    switch (why) {
    case 1: rx = tr(L"\u043d\u0435\u0442 \u043e\u0442\u0432\u0435\u0442\u0430 \u043f\u043e \u0441\u0435\u0442\u0438"); break;
    case 2: rx = tr(L"\u043f\u043e\u0440\u0442 \u0437\u0430\u043a\u0440\u044b\u0442 \u0438\u043b\u0438 \u0437\u0430\u043d\u044f\u0442"); break;
    case 3: rx = tr(L"\u043d\u0435 \u043f\u0440\u043e\u0448\u043b\u043e \u0440\u0443\u043a\u043e\u043f\u043e\u0436\u0430\u0442\u0438\u0435"); break;
    case 4: rx = tr(L"BLE-\u043f\u043e\u043c\u043e\u0449\u043d\u0438\u043a \u043d\u0435 \u0437\u0430\u043f\u0443\u0441\u0442\u0438\u043b\u0441\u044f"); break;
    case 5: rx = tr(L"\u043d\u0443\u0436\u0435\u043d PIN BLE-\u0443\u0437\u043b\u0430"); break;
    case 6: rx = tr(L"COM-\u043f\u043e\u0440\u0442 \u043d\u0435 \u043e\u0442\u043a\u0440\u044b\u043b\u0441\u044f"); break;
    case 7: rx = tr(L"\u0430\u0434\u0440\u0435\u0441 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d"); break;
    default: break;
    }
    if (rx) { wcsncpy(buf, rx, (size_t)cap - 1); buf[cap - 1] = 0; return buf; }
    if (!sec) {
        wcsncpy(buf, tr(L"\u043d\u0435 \u0432 \u0441\u0435\u0442\u0438"), (size_t)cap - 1);
        buf[cap - 1] = 0;
        return buf;
    }
    if (sec < 60)
        swprintf(buf, (size_t)cap, tr(L"\u043d\u0435\u0442 \u0441\u0432\u044f\u0437\u0438 %u \u0441"), sec);
    else
        swprintf(buf, (size_t)cap, tr(L"\u043d\u0435\u0442 \u0441\u0432\u044f\u0437\u0438 %u \u043c\u0438\u043d"), (sec + 30) / 60);
    buf[cap - 1] = 0;
    return buf;
}

/* ---- hub_chans ---- */
/* the channel table said this secondary's slot differs: give it its own view */
static void hub_vchan_sync_slot(int slot)
{
    int n;
    if (slot < 0 || slot >= MAX_CHANS || !g_chans[slot].known || !g_chans[slot].name[0]) return;
    for (n = 0; n < g_hub_nodes; n++) {
        if (!g_hub_ch_known[n][slot] || !g_hub_ch_name[n][slot][0]) continue;
        if (memcmp(g_hub_ch_secret[n][slot], g_chans[slot].secret, 16) == 0) continue;
        vchan_get(g_hub_ch_secret[n][slot], n, slot, g_hub_ch_name[n][slot]);
    }
}

/* the primary now names a channel with the same key a virtual view was made for: the view is
   the primary's channel; fold its badge into the primary's slot and drop the copy */
static void hub_vchan_merge_primary(void)
{
    int v, s;
    for (v = MAX_CHANS; v < MAX_VCHANS; v++) {
        if (!g_chans[v].known) continue;
        for (s = 0; s < MAX_CHANS; s++) {
            if (!g_chans[s].known || memcmp(g_chans[s].secret, g_chans[v].secret, 16) != 0) continue;
            g_chans[s].unread += g_chans[v].unread;
            if (g_cur_chan == v) g_cur_chan = s;
            g_chans[v].known = 0;
            g_chans[v].name[0] = 0;
            memset(g_chans[v].secret, 0, sizeof(g_chans[v].secret));
            log_msg("chan: view #%d folded into the primary's slot %d", v, s);
            break;
        }
    }
}

/* the node changed / the link dropped: keep the badges and flags of virtual channels in
   memory (and the ini) and forget the views themselves */
static void vchan_reset_all(void)
{
    int v;
    vchan_stash_all();
    if (g_cur_chan >= MAX_CHANS && g_cur_chan < MAX_VCHANS) {
        int sl = g_chans[g_cur_chan].slot;
        g_cur_chan = (sl >= 0 && sl < MAX_CHANS) ? sl : 0;
    }
    for (v = MAX_CHANS; v < MAX_VCHANS; v++) memset(&g_chans[v], 0, sizeof(g_chans[v]));
}

/* say it when a secondary has a different channel in the same slot as the primary */
static void hub_channel_diff_log(int slot)
{
    int i;
    if (slot < 0 || slot >= MAX_CHANS) return;
    if (!g_chans[slot].known || !g_chans[slot].name[0]) return;
    for (i = 0; i < g_hub_nodes; i++) {
        if (!g_hub_ch_known[i][slot] || !g_hub_ch_name[i][slot][0]) continue;
        if (strcmp(g_hub_ch_name[i][slot], g_chans[slot].name) != 0)
            log_msg("channels: slot %d is '%s' on '%s' but '%s' on the primary",
                    slot, g_hub_ch_name[i][slot],
                    g_hub_name[i][0] ? g_hub_name[i] : "hub node", g_chans[slot].name);
    }
}

/* how many named channels this hub node reports: the primary's table is g_chans, a
   secondary's came wrapped and lives in g_hub_ch_name */
static int hub_node_chan_count(int i)
{
    int j, n = 0;
    if (i < 0 || i >= g_hub_nodes) return 0;
    if (i == hub_primary_index()) {
        for (j = 0; j < MAX_CHANS; j++)
            if (g_chans[j].known && g_chans[j].name[0]) n++;
        return n;
    }
    for (j = 0; j < MAX_CHANS; j++)
        if (g_hub_ch_known[i][j] && g_hub_ch_name[i][j][0]) n++;
    return n;
}

/* the same slot holds a different channel on this node and on the primary */
static int hub_channels_differ(int i)
{
    int j;
    if (i < 0 || i >= g_hub_nodes) return 0;
    for (j = 0; j < MAX_CHANS; j++) {
        if (!g_chans[j].known || !g_chans[j].name[0]) continue;
        if (!g_hub_ch_known[i][j] || !g_hub_ch_name[i][j][0]) continue;
        if (strcmp(g_hub_ch_name[i][j], g_chans[j].name) != 0) return 1;
    }
    return 0;
}

/* the 16-byte identity of the channel a frame arrived on: NULL when it is the primary's
   channel of that slot (or nothing proves otherwise), else the source node's own key.
   A secondary may hold a different channel in the same slot (live: #28 test07 vs SOSEDI),
   and its messages must not be filed under the primary channel's secret. */
static const unsigned char *hub_chan_ident(int src, int slot)
{
    static unsigned char id[16];
    if (slot < 0 || slot >= MAX_CHANS) return NULL;
    if (src < 0 || src >= MAX_HUB_NODES) return NULL;
    if (!g_hub_ch_known[src][slot] || !g_hub_ch_name[src][slot][0]) return NULL;
    /* before the primary's table has arrived its key is unknown: the secondary's own key
       is still the right one (the same channel carries the same key on both nodes) */
    if (g_chans[slot].known &&
        memcmp(g_hub_ch_secret[src][slot], g_chans[slot].secret, 16) == 0) return NULL;
    memcpy(id, g_hub_ch_secret[src][slot], 16);
    return id;
}

/* ---- hub_runtime ---- */
/* ---------- the hub, inside this process (1.7.28) ----------
   The desktop story is one program: when the client is pointed at its own loopback hub and
   nothing listens there, it runs the hub loop in a thread. A hub already answering on the
   port wins: the probe sees it and the client just connects. */
extern int  hub_run(const char *cfg, HANDLE ready);
extern int  hub_run_inline(const char *nodes, const char *log_path, int port, HANDLE ready);
extern void hub_set_identity(int on);
extern void hub_set_ack(int on);
extern void hub_set_send(int on);
extern void hub_set_chan(int on);
extern void hub_set_chanvia(const char *name);
extern void hub_stop(void);

HANDLE g_hub_thread = NULL;
char   g_hub_cfg[MAX_PATH];

static int hub_config_path(char *out, int cap)
{
    static const char *rels[] = { "hub.ini" };
    char dir[MAX_PATH];
    int i;
    GetModuleFileNameA(NULL, dir, sizeof(dir));
    {   char *slash = strrchr(dir, '\\');
        if (slash) *slash = 0; else dir[0] = 0;
    }
    for (i = 0; i < (int)(sizeof(rels) / sizeof(rels[0])); i++) {
        _snprintf(out, (size_t)cap, "%s\\%s", dir, rels[i]);
        out[cap - 1] = 0;
        if (GetFileAttributesA(out) != INVALID_FILE_ATTRIBUTES) return 1;
    }
    for (i = 0; i < (int)(sizeof(rels) / sizeof(rels[0])); i++) {
        if (GetFileAttributesA(rels[i]) != INVALID_FILE_ATTRIBUTES) {
            _snprintf(out, (size_t)cap, "%s", rels[i]);
            out[cap - 1] = 0;
            return 1;
        }
    }
    return 0;
}

static DWORD WINAPI hub_thread_main(LPVOID p)
{
    hub_run((const char *)p, NULL);
    return 0;
}

char g_hub_log_path[MAX_PATH];

static DWORD WINAPI hub_thread_inline(LPVOID p)
{
    (void)p;
    hub_run_inline(g_hub_nodes_cfg, g_hub_log_path, g_port, NULL);
    return 0;
}

/* the listen= port of the hub config: the embedded hub only makes sense when the client is
   pointed at exactly that address, otherwise it would sit on the nodes unused */
static int hub_config_listen(const char *path, int *port)
{
    FILE *f = fopen(path, "r");
    char line[256];
    if (!f) return 0;
    while (fgets(line, sizeof(line), f)) {
        if (!strncmp(line, "listen=", 7)) {
            const char *c = strrchr(line, ':');
            if (c) {
                *port = atoi(c + 1);
                fclose(f);
                return *port > 0;
            }
        }
    }
    fclose(f);
    return 0;
}

/* 1 = answers, 0 = no answer (timeout), -1 = refused, -2 = cannot try (not a dotted IP) */
static int probe_tcp_ms(const char *host, int port, int ms)
{
    struct sockaddr_in sa;
    SOCKET s;
    u_long nb = 1;
    fd_set wf, ef;
    struct timeval tv;
    int r, err = 0, elen = (int)sizeof(err);
    if (!host || !host[0] || port <= 0 || port >= 65536) return -2;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((unsigned short)port);
    sa.sin_addr.s_addr = inet_addr(host);
    if (sa.sin_addr.s_addr == INADDR_NONE) return -2;
    s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return -2;
    ioctlsocket(s, FIONBIO, &nb);
    r = connect(s, (struct sockaddr *)&sa, sizeof(sa));
    if (r == 0) { closesocket(s); return 1; }
    if (WSAGetLastError() != WSAEWOULDBLOCK) { closesocket(s); return -1; }
    FD_ZERO(&wf); FD_SET(s, &wf);
    FD_ZERO(&ef); FD_SET(s, &ef);
    tv.tv_sec = ms / 1000;
    tv.tv_usec = (ms % 1000) * 1000;
    r = select(0, NULL, &wf, &ef, &tv);
    if (r <= 0) { closesocket(s); return 0; }
    if (FD_ISSET(s, &ef)) { closesocket(s); return -1; }
    if (getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&err, &elen) != 0 || err != 0) {
        closesocket(s);
        return -1;
    }
    closesocket(s);
    return 1;
}


/* the hub's own subnet scan: found companions with the name each one gives at the handshake */
/* an endpoint already in use by the client/hub: reuse its name and do NOT probe it,
   because a node serves one TCP client and the probe would steal the live slot */
static void hub_scan_done(HWND owner, hub_scan_res_t *r);

volatile LONG g_probe_busy = 0;   /* one check/scan at a time */

static const WCHAR *probe_verdict(int r)
{
    if (r == 1)  return tr(L"\u043e\u0442\u0432\u0435\u0447\u0430\u0435\u0442");
    if (r == 0)  return tr(L"\u0442\u0430\u0439\u043c\u0430\u0443\u0442: \u0430\u0434\u0440\u0435\u0441\u0430 \u043d\u0435\u0442 \u0432 \u044d\u0442\u043e\u0439 \u0441\u0435\u0442\u0438");
    if (r == -1) return tr(L"\u043e\u0442\u043a\u0430\u0437\u0430\u043d\u043e: \u043f\u043e\u0440\u0442 \u0437\u0430\u043a\u0440\u044b\u0442 \u0438\u043b\u0438 \u0437\u0430\u043d\u044f\u0442");
    return tr(L"\u043d\u0435 \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c: \u043d\u0443\u0436\u0435\u043d IP-\u0430\u0434\u0440\u0435\u0441");
}

/* the hub's own nodes: only the TCP ones that are DOWN are probed - a live node already has the
   hub on its only TCP slot, and a probe would steal or disturb it */
static DWORD WINAPI hub_check_thread(LPVOID p)
{
    probe_res_t *r = (probe_res_t *)calloc(1, sizeof(*r));
    int i;
    hub_snap_t snap;
    (void)p;
    if (!r) { InterlockedExchange(&g_probe_busy, 0); return 0; }
    hub_snapshot(&snap);
    for (i = 0; i < snap.n; i++) {
        WCHAR wline[400], wn[40], wa[64], wv[96];
        char host[64];
        int port = 0, res;
        if (!(snap.flags[i] & 1)) {
            if (snap.trans[i] != 0) {
                utf8_to_w(snap.name[i], wn, 40);
                utf8_to_w(snap.addr[i], wa, 64);
                swprintf(wline, 400, L"%s  %s  \u00b7 %s\r\n", wn, wa,
                         (snap.trans[i] == 2)
                             ? tr(L"BLE: \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043d\u0435\u0432\u043e\u0437\u043c\u043e\u0436\u043d\u0430")
                             : tr(L"\u043f\u043e\u0441\u043b\u0435\u0434\u043e\u0432\u0430\u0442\u0435\u043b\u044c\u043d\u044b\u0439 \u043f\u043e\u0440\u0442: \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u043d\u0435\u0432\u043e\u0437\u043c\u043e\u0436\u043d\u0430, \u043f\u043e\u0440\u0442 \u0437\u0430\u043d\u044f\u0442 \u0445\u0430\u0431\u043e\u043c"));
                wcsncat(r->text, wline, 2399 - wcslen(r->text));
                continue;
            }
            /* "192.168.1.10:5000" */
            {   const char *a = snap.addr[i];
                const char *c = strrchr(a, ':');
                int j = 0;
                host[0] = 0;
                if (c && c > a) {
                    port = atoi(c + 1);
                    while (a < c && j < 63) host[j++] = *a++;
                    host[j] = 0;
                }
            }
            res = probe_tcp_ms(host, port, 900);
            utf8_to_w(snap.name[i], wn, 40);
            utf8_to_w(snap.addr[i], wa, 64);
            wcsncpy(wv, probe_verdict(res), 95);
            wv[95] = 0;
            swprintf(wline, 400, L"%s  %s  \u00b7 %s\r\n", wn, wa, wv);
            wcsncat(r->text, wline, 2399 - wcslen(r->text));
        } else {
            utf8_to_w(snap.name[i], wn, 40);
            utf8_to_w(snap.addr[i], wa, 64);
            swprintf(wline, 400, L"%s  %s  \u00b7 %s\r\n", wn, wa, tr(L"\u0445\u0430\u0431 \u0432\u0438\u0434\u0438\u0442 \u0443\u0437\u0435\u043b \u043d\u0430 \u0441\u0432\u044f\u0437\u0438"));
            wcsncat(r->text, wline, 2399 - wcslen(r->text));
        }
    }
    if (!r->text[0]) wcscpy(r->text, tr(L"\u0445\u0430\u0431 \u043d\u0435 \u0437\u043d\u0430\u0435\u0442 \u0441\u0432\u043e\u0438\u0445 \u0443\u0437\u043b\u043e\u0432"));
    if (!PostMessageW(g_hwndMain, WM_APP + 63, 0, (LPARAM)r)) {
        InterlockedExchange(&g_probe_busy, 0);
        free(r);
    }
    return 0;
}

/* look for anything listening on the companion port in our own /24 */
/* one /24: non-blocking connects to port 5000, WSAPoll finishes them.
   Returns the new count of found addresses. */
static int scan_one_subnet(unsigned long base, unsigned long own,
                           const int *skip, int nskip,
                           WCHAR wfound[][64], int found, int cap, int port)
{
    SOCKET socks[254];
    WSAPOLLFD pfd[254];
    struct sockaddr_in sa;
    int n = 0, i, k;
    DWORD t0;
    char prefix[24];
    sprintf(prefix, "%lu.%lu.%lu.", (base >> 24) & 0xFF, (base >> 16) & 0xFF, (base >> 8) & 0xFF);
    for (i = 1; i < 255; i++) {
        SOCKET s2;
        struct in_addr want;
        char hb[32];
        u_long nb = 1;
        int ski = 0;
        if (base + (unsigned)i == own) continue;
        sprintf(hb, "%s%d", prefix, i);
        want.s_addr = inet_addr(hb);
        for (k = 0; k < nskip; k++) if ((int)want.s_addr == skip[k]) ski = 1;
        if (ski) continue;
        s2 = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (s2 == INVALID_SOCKET) continue;
        ioctlsocket(s2, FIONBIO, &nb);
        memset(&sa, 0, sizeof(sa));
        sa.sin_family = AF_INET;
        sa.sin_port = htons((u_short)port);
        sa.sin_addr.s_addr = want.s_addr;
        if (connect(s2, (struct sockaddr *)&sa, sizeof(sa)) == 0) {
            if (found < cap) { swprintf(wfound[found], 64, L"%hs:%d", hb, port); found++; }
            closesocket(s2);
            continue;
        }
        if (WSAGetLastError() == WSAEWOULDBLOCK) socks[n++] = s2;
        else closesocket(s2);
    }
    /* WSAPoll, not select: a Winsock fd_set holds 64 sockets and this sweep makes 250 */
    for (k = 0; k < n; k++) {
        pfd[k].fd = socks[k];
        pfd[k].events = POLLWRNORM;
        pfd[k].revents = 0;
    }
    t0 = GetTickCount();
    while (n > 0 && GetTickCount() - t0 < 1600) {
        int rsel = WSAPoll(pfd, n, 150);
        int left = 0;
        if (rsel < 0) break;
        if (rsel == 0) continue;
        for (k = 0; k < n; k++) {
            if (pfd[k].revents & POLLWRNORM) {
                int err = 0, elen = (int)sizeof(err);
                if (!(pfd[k].revents & (POLLERR | POLLHUP | POLLNVAL)) &&
                    getsockopt(socks[k], SOL_SOCKET, SO_ERROR, (char *)&err, &elen) == 0 &&
                    err == 0) {
                    struct sockaddr_in peer;
                    int pl = sizeof(peer);
                    if (getpeername(socks[k], (struct sockaddr *)&peer, &pl) == 0 && found < cap) {
                        unsigned long pi = ntohl(peer.sin_addr.s_addr);
                        swprintf(wfound[found], 64, L"%lu.%lu.%lu.%lu:%d",
                                 (pi >> 24) & 0xFF, (pi >> 16) & 0xFF, (pi >> 8) & 0xFF, pi & 0xFF, port);
                        found++;
                    }
                }
                closesocket(socks[k]);
            } else if (pfd[k].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                closesocket(socks[k]);
            } else {
                socks[left] = socks[k];
                pfd[left] = pfd[k];
                left++;
            }
        }
        n = left;
    }
    for (k = 0; k < n; k++) closesocket(socks[k]);
    return found;
}

int g_scan_port = 5000;   /* the port the last scan looked for */
char g_hub_scan_dev[200]; /* dev flag --hub-scan=host:port[,host:port]: probe these instead */
HWND g_hub_scan_hwnd = NULL; /* where the scan result is posted (the Add node dialog) */

/* connect like the client does, say hello and read the companion's name from SELF_INFO */
static int probe_node_name(const char *host, int port, char *name, int cap)
{
    SOCKET s;
    struct sockaddr_in sa;
    u_long nb = 1;
    fd_set wf, rf;
    struct timeval tv;
    unsigned char hs[16], buf[1024];
    int n = 0, r, i, err = 0, elen = (int)sizeof(err);
    if (name && cap > 0) name[0] = 0;
    if (!host || !host[0] || port <= 0 || port >= 65536 || !name || cap < 2) return 0;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((unsigned short)port);
    sa.sin_addr.s_addr = inet_addr(host);
    if (sa.sin_addr.s_addr == INADDR_NONE) return 0;
    s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return 0;
    ioctlsocket(s, FIONBIO, &nb);
    r = connect(s, (struct sockaddr *)&sa, sizeof(sa));
    if (r != 0) {
        if (WSAGetLastError() != WSAEWOULDBLOCK) { closesocket(s); return 0; }
        FD_ZERO(&wf); FD_SET(s, &wf);
        tv.tv_sec = 1; tv.tv_usec = 500000;
        if (select(0, NULL, &wf, NULL, &tv) <= 0 || !FD_ISSET(s, &wf)) {
            closesocket(s);
            return 0;
        }
        if (getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&err, &elen) != 0 || err != 0) {
            closesocket(s);
            return 0;
        }
    }
    {   u_long block = 0;                 /* a failed/partial non-blocking send would lose the hello */
        ioctlsocket(s, FIONBIO, &block);
    }
    memset(hs, 0x20, sizeof(hs));
    hs[0] = 0x3C; hs[1] = 13; hs[2] = 0;
    hs[3] = CMD_APP_START; hs[4] = 0x03;
    memcpy(hs + 11, "mccli", 5);
    {   int sent = 0;
        while (sent < 16) {
            r = send(s, (const char *)hs + sent, 16 - sent, 0);
            if (r <= 0) break;
            sent += r;
        }
        if (sent != 16) { closesocket(s); return 0; }
    }
    {   DWORD t0 = GetTickCount();
        while (GetTickCount() - t0 < 2500 && n < (int)sizeof(buf)) {
            FD_ZERO(&rf); FD_SET(s, &rf);
            tv.tv_sec = 0; tv.tv_usec = 250000;
            r = select(0, &rf, NULL, NULL, &tv);
            if (r < 0) break;
            if (r == 0) continue;
            r = recv(s, (char *)buf + n, (int)sizeof(buf) - n, 0);
            if (r <= 0) break;
            n += r;
            for (i = 0; i + 3 <= n; ) {
                int len;
                if (buf[i] != 0x3E) { i++; continue; }
                len = buf[i + 1] | (buf[i + 2] << 8);
                if (len <= 0 || len > 900) { i++; continue; }
                if (i + 3 + len > n) break;
                if (buf[i + 3] == 0x05 && len > 58) {
                    int l = len - 58;
                    if (l > cap - 1) l = cap - 1;
                    memcpy(name, buf + i + 3 + 58, (size_t)l);
                    name[l] = 0;
                    while (l > 0 && (name[l - 1] == ' ' || name[l - 1] == '\r' || name[l - 1] == '\n'))
                        name[--l] = 0;
                    sanitize_name(name);
                    closesocket(s);
                    return name[0] ? 1 : 0;
                }
                i += 3 + len;
            }
        }
    }
    closesocket(s);
    return 0;
}

static DWORD WINAPI hub_scan_thread(LPVOID p)
{
    hub_scan_res_t *r = (hub_scan_res_t *)calloc(1, sizeof(hub_scan_res_t));
    unsigned long own[8];
    int naddr = 0, i, k, found = 0, skip[16], nskip = 0;
    WCHAR wfound[20][64];
    char hostname[128];
    struct hostent *he = NULL;
    hub_snap_t snap;
    hub_scan_known_t known[16];
    int nknown = 0;
    (void)p;
    if (!r) { InterlockedExchange(&g_probe_busy, 0); return 0; }
    memset(known, 0, sizeof(known));
    hub_snapshot(&snap);
    /* endpoints the hub already drives over TCP: show them in the scan list from the
       hub's own names, never open another TCP connection to them */
    for (i = 0; i < snap.n && nknown < 16; i++) {
        const char *c;
        char hb[64];
        int port = 5000, j = 0;
        unsigned long ipn;
        if (snap.trans[i] != 0 || !snap.addr[i][0]) continue;
        c = strrchr(snap.addr[i], ':');
        if (c) port = atoi(c + 1);
        while (j < (int)sizeof(hb) - 1 && j < (int)sizeof(snap.addr[0]) - 1 &&
               snap.addr[i][j] && (!c || &snap.addr[i][j] < c)) { hb[j] = snap.addr[i][j]; j++; }
        hb[j] = 0;
        ipn = inet_addr(hb);
        if (ipn == INADDR_NONE || port <= 0 || port >= 65536) continue;
        known[nknown].ip = ipn;
        known[nknown].port = port;
        snprintf(known[nknown].host, sizeof(known[nknown].host), "%s", hb);
        snprintf(known[nknown].name, sizeof(known[nknown].name), "%.32s", snap.name[i]);
        sanitize_name(known[nknown].name);
        utf8_name_cut(known[nknown].name, 32);
        nknown++;
    }
    /* the node this client is connected to directly (not through the hub) is also in use:
       include it by the name from its own handshake instead of fighting over its TCP slot */
    if (!g_use_com && !g_use_ble && g_running && g_hs_ok && g_hub_nodes <= 0 &&
        g_host && g_host[0] && g_port > 0 && g_port < 65536) {
        unsigned long ipn = inet_addr(g_host);
        if (ipn != INADDR_NONE && (g_hub_scan_dev[0] || (ntohl(ipn) >> 24) != 127) && nknown < 16) {
            int dup = 0;
            for (k = 0; k < nknown; k++)
                if (known[k].ip == ipn && known[k].port == g_port) dup = 1;
            if (!dup) {
                known[nknown].ip = ipn;
                known[nknown].port = g_port;
                snprintf(known[nknown].host, sizeof(known[nknown].host), "%s", g_host);
                snprintf(known[nknown].name, sizeof(known[nknown].name), "%.32s", g_node_name);
                sanitize_name(known[nknown].name);
                utf8_name_cut(known[nknown].name, 32);
                nknown++;
            }
        }
    }
    for (i = 0; i < nknown && nskip < 16; i++) {
        if (known[i].port == g_scan_port) skip[nskip++] = (int)known[i].ip;
    }
    if (nknown)
        log_msg("hub scan: %d known endpoint(s) reused without probing", nknown);
    if (g_hub_scan_dev[0]) {
        char list[200], *tok;
        strncpy(list, g_hub_scan_dev, sizeof(list) - 1);
        list[sizeof(list) - 1] = 0;
        tok = strtok(list, ",");
        while (tok && found < 20) {
            swprintf(wfound[found], 64, L"%hs", tok);
            found++;
            tok = strtok(NULL, ",");
        }
    } else {
        hostname[0] = 0;
        if (gethostname(hostname, sizeof(hostname) - 1) == 0) {
            hostname[sizeof(hostname) - 1] = 0;
            he = gethostbyname(hostname);
        }
        if (he && he->h_addrtype == AF_INET) {
            for (i = 0; he->h_addr_list[i] && naddr < 8; i++) {
                unsigned long a = ntohl(*(unsigned long *)he->h_addr_list[i]);
                if ((a >> 24) == 127) continue;
                own[naddr++] = a;
            }
        }
        if (naddr == 0) {
            SOCKET pr = socket(AF_INET, SOCK_DGRAM, 0);
            struct sockaddr_in sa, local;
            int alen = sizeof(local);
            if (pr != INVALID_SOCKET) {
                memset(&sa, 0, sizeof(sa));
                sa.sin_family = AF_INET;
                sa.sin_port = htons(53);
                sa.sin_addr.s_addr = inet_addr("8.8.8.8");
                connect(pr, (struct sockaddr *)&sa, sizeof(sa));
                if (getsockname(pr, (struct sockaddr *)&local, &alen) == 0 &&
                    local.sin_family == AF_INET && local.sin_addr.s_addr != 0)
                    own[naddr++] = ntohl(local.sin_addr.s_addr);
                closesocket(pr);
            }
        }
        for (i = 0; i < naddr && found < 20; i++) {
            unsigned long base = own[i] & 0xFFFFFF00u;
            int dup = 0;
            for (k = 0; k < i; k++) if ((own[k] & 0xFFFFFF00u) == base) dup = 1;
            if (dup) continue;
            found = scan_one_subnet(base, own[i], skip, nskip, wfound, found, 20, g_scan_port);
        }
    }
    if (found == 0 && nknown == 0) {
        if (g_hub_scan_dev[0])
            swprintf(r->text, 1600, L"%s", tr(L"\u043d\u0438\u043a\u0442\u043e \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b"));
        else
            swprintf(r->text, 1600, tr(L"\u043d\u0438\u043a\u0442\u043e \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b \u043d\u0430 \u043f\u043e\u0440\u0442\u0443 %d"), g_scan_port);
    } else {
        int named = 0, noname = 0;
        for (i = 0; i < found; i++) {
            char addr[64], host[64], nm[64];
            const char *c;
            int port = 5000, j = 0, ki = -1;
            unsigned long ipn;
            w_to_utf8(wfound[i], addr, sizeof(addr));
            c = strrchr(addr, ':');
            if (c) port = atoi(c + 1);
            while (addr[j] && &addr[j] < (c ? c : addr + strlen(addr)) && j < 63) { host[j] = addr[j]; j++; }
            host[j] = 0;
            ipn = inet_addr(host);
            for (k = 0; k < nknown; k++)
                if (known[k].ip == ipn && known[k].port == port) { ki = k; break; }
            if (ki >= 0) {
                known[ki].matched = 1;
                if (named < 20 && known[ki].name[0] && !strchr(known[ki].name, '@')) {
                    snprintf(r->entry[named], sizeof(r->entry[0]), "%s@%s", known[ki].name, addr);
                    named++;
                } else {
                    noname++;
                }
                continue;
            }
            if (probe_node_name(host, port, nm, sizeof(nm)) && named < 20) {
                char *q;
                while (*nm == ' ') memmove(nm, nm + 1, strlen(nm));
                q = nm + strlen(nm);
                while (q > nm && q[q - 1 - nm] == ' ') q--;
                nm[q - nm] = 0;
                if (nm[0]) utf8_name_cut(nm, 32);
                if (nm[0] && !strchr(nm, '@')) {
                    snprintf(r->entry[named], sizeof(r->entry[0]), "%s@%s", nm, addr);
                    named++;
                    continue;
                }
            }
            noname++;
        }
        /* known endpoints were skipped in the TCP sweep; add the ones the sweep did not
           report (the directly connected node and hub nodes on another port) */
        for (k = 0; k < nknown; k++) {
            char ad[64];
            if (known[k].matched) continue;
            if (known[k].name[0] && !strchr(known[k].name, '@') && named < 20) {
                snprintf(ad, sizeof(ad), "%s:%d", known[k].host, known[k].port);
                snprintf(r->entry[named], sizeof(r->entry[0]), "%s@%s", known[k].name, ad);
                named++;
            } else {
                noname++;
            }
        }
        r->n = named;
        r->noname = noname;
        /* the list box shows the named companions; this line only summarises the counts, so
           "found N" can never disagree with the rows and is not clipped by the 32 px field */
        swprintf(r->text, 1600, tr(L"\u043d\u0430\u0439\u0434\u0435\u043d\u043e \u0443\u0437\u043b\u043e\u0432: %d"), named);
        if (noname) {
            WCHAR wp[80];
            swprintf(wp, 80, tr(L"\u0431\u0435\u0437 \u0438\u043c\u0435\u043d\u0438: %d"), noname);
            wcsncat(r->text, L"; ", 1599 - wcslen(r->text));
            wcsncat(r->text, wp, 1599 - wcslen(r->text));
        }
    }
    {   HWND dst = (g_hub_scan_hwnd && IsWindow(g_hub_scan_hwnd)) ? g_hub_scan_hwnd : g_hwndMain;
        if (!PostMessageW(dst, WM_APP + 83, 0, (LPARAM)r)) {
            InterlockedExchange(&g_probe_busy, 0);
            free(r);
        }
    }
    return 0;
}

static void hub_scan_start(HWND target)
{
    if (InterlockedExchange(&g_probe_busy, 1) != 0) {
        log_msg("hub scan: one check is already running");
        user_toast(tr(L"\u0423\u0437\u0435\u043b"), tr(L"\u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 \u0443\u0436\u0435 \u0438\u0434\u0451\u0442"));
        return;
    }
    g_hub_scan_hwnd = target;
    g_scan_port = 5000;
    log_msg("hub scan: looking for companion nodes on port %d%s", g_scan_port,
            g_hub_scan_dev[0] ? " (dev endpoints)" : " in the local subnets");
    {   HANDLE th = CreateThread(NULL, 0, hub_scan_thread, NULL, 0, NULL);
        if (th) { CloseHandle(th); return; }
    }
    InterlockedExchange(&g_probe_busy, 0);
}

/* ---- hub_start ---- */
static int hub_maybe_start(void)
{
    struct sockaddr_in sa;
    SOCKET probe;
    u_long nb = 1;
    int busy = 0;
    int lp = 0;
    int inline_nodes = (g_hub_nodes_cfg[0] != 0);
    if (g_hub_thread) {
        /* the previous inline hub can exit on its own (port taken, bind failure):
           reap it so a retry can start it again instead of waiting forever */
        if (WaitForSingleObject(g_hub_thread, 0) != WAIT_OBJECT_0) return 1;
        CloseHandle(g_hub_thread);
        g_hub_thread = NULL;
        log_msg("hub: the embedded hub thread ended, starting it again");
    }
    if (strcmp(g_host, "127.0.0.1") != 0 && _stricmp(g_host, "localhost") != 0) return 0;
    if (!inline_nodes) {
        if (!hub_config_path(g_hub_cfg, sizeof(g_hub_cfg))) return 0;
        if (!hub_config_listen(g_hub_cfg, &lp) || lp != g_port) {
            log_msg("hub: %s listens on port %d, the client is on %d - not starting it here",
                    g_hub_cfg, lp, g_port);
            return 0;
        }
    }
    probe = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (probe == INVALID_SOCKET) return 0;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((unsigned short)g_port);
    sa.sin_addr.s_addr = inet_addr("127.0.0.1");
    ioctlsocket(probe, FIONBIO, &nb);
    if (connect(probe, (struct sockaddr *)&sa, sizeof(sa)) == 0) busy = 1;
    else {
        fd_set wf, ef;
        struct timeval tv;
        FD_ZERO(&wf); FD_SET(probe, &wf);
        FD_ZERO(&ef); FD_SET(probe, &ef);
        tv.tv_sec = 0; tv.tv_usec = 150000;
        if (select(0, NULL, &wf, &ef, &tv) > 0 && !FD_ISSET(probe, &ef)) busy = 1;
    }
    closesocket(probe);
    if (busy) {
        log_msg("hub: 127.0.0.1:%d already answers, using it", g_port);
        return 0;
    }
    if (inline_nodes) {
        char dir[MAX_PATH];
        GetModuleFileNameA(NULL, dir, sizeof(dir));
        {   char *slash = strrchr(dir, '\\');
            if (slash) *slash = 0; else dir[0] = 0;
        }
        _snprintf(g_hub_log_path, sizeof(g_hub_log_path), "%s\\hub.log", dir);
        g_hub_log_path[sizeof(g_hub_log_path) - 1] = 0;
        hub_set_identity(g_hub_identity);
        hub_set_ack(g_hub_ack);
        hub_set_send(g_hub_send);
        hub_set_chan(g_hub_chan);
        hub_set_chanvia(g_hub_chanvia);
        g_hub_thread = CreateThread(NULL, 0, hub_thread_inline, NULL, 0, NULL);
        if (!g_hub_thread) { log_msg("hub: could not start the embedded hub"); return 0; }
        {   char safe[1280];
            redact_pin_params(g_hub_nodes_cfg, safe, (int)sizeof(safe));
            log_msg("hub: starting the embedded hub from hubnodes= (%s), log %s",
                    safe, g_hub_log_path);
        }
    } else {
        g_hub_thread = CreateThread(NULL, 0, hub_thread_main, g_hub_cfg, 0, NULL);
        if (!g_hub_thread) { log_msg("hub: could not start the embedded hub"); return 0; }
        log_msg("hub: starting the embedded hub with %s", g_hub_cfg);
    }
    Sleep(250);                    /* it binds in a few ms; the connect below must see it */
    if (g_hub_thread && WaitForSingleObject(g_hub_thread, 0) == WAIT_OBJECT_0) {
        CloseHandle(g_hub_thread);
        g_hub_thread = NULL;
        log_msg("hub: the embedded hub did not start (see hub.log)");
        return 0;
    }
    {   /* the name goes into the ini as UTF-8, like every other name: a narrow literal would
           be written in the ANSI codepage and read back as garbage */
        WCHAR wh[16];
        char hb[32];
        wcscpy(wh, L"\u0425\u0430\u0431");
        w_to_utf8(wh, hb, sizeof(hb));
        node_save(hb, "127.0.0.1", g_port);      /* configured: keep it in the menu */
    }
    return 1;
}

/* ---- hub_ui_cfg ---- */
/* ---------- the hub's node list ----------
   The list is the configuration the embedded hub starts from: every button writes the
   ini and restarts the hub in place (a fraction of a second), so there is no client
   restart and nothing to hand-edit. The live state from the hub's 0xA1 is appended to a
   row on the fly and never stored. */

/* "Name@addr,addr" -> rows. A missing name stays empty: the hub names the node after
   its address. */
static void hub_edit_from_cfg(void)
{
    char buf[1024], *p;
    g_hub_edit_n = 0;
    if (!g_hub_nodes_cfg[0]) {
        int i;
        /* no list in the ini but a hub is running (hub.ini): show what it runs, so the
           first edit takes the list over instead of starting from an empty box */
        for (i = 0; i < g_hub_nodes && i < HUB_EDIT_MAX; i++) {
            memset(&g_hub_edit[i], 0, sizeof(g_hub_edit[0]));
            strncpy(g_hub_edit[i].name, g_hub_name[i], sizeof(g_hub_edit[0].name) - 1);
            strncpy(g_hub_edit[i].addr, g_hub_addr[i], sizeof(g_hub_edit[0].addr) - 1);
            g_hub_edit_n = i + 1;
        }
        return;
    }
    strncpy(buf, g_hub_nodes_cfg, sizeof(buf) - 1);
    buf[sizeof(buf) - 1] = 0;
    p = buf;
    while (*p && g_hub_edit_n < HUB_EDIT_MAX) {
        char *sep = strpbrk(p, ",;");
        char *at, *s, *e;
        if (sep) *sep = 0;
        s = p;
        while (*s == ' ' || *s == '\t') s++;
        e = s + strlen(s);
        while (e > s && (e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
        if (*s) {
            memset(&g_hub_edit[g_hub_edit_n], 0, sizeof(g_hub_edit[0]));
            at = strchr(s, '@');
            if (at) {
                *at = 0;
                strncpy(g_hub_edit[g_hub_edit_n].name, s, sizeof(g_hub_edit[0].name) - 1);
                strncpy(g_hub_edit[g_hub_edit_n].addr, at + 1, sizeof(g_hub_edit[0].addr) - 1);
            } else {
                strncpy(g_hub_edit[g_hub_edit_n].addr, s, sizeof(g_hub_edit[0].addr) - 1);
            }
            {   char *pq = strstr(g_hub_edit[g_hub_edit_n].addr, "?pin=");
                if (pq) {
                    char *pv = pq + 5, *qe;
                    *pq = 0;
                    while (*pv == ' ' || *pv == '\t') pv++;
                    qe = pv + strlen(pv);
                    while (qe > pv && (qe[-1] == ' ' || qe[-1] == '\t')) *--qe = 0;
                    strncpy(g_hub_edit[g_hub_edit_n].pin, pv,
                            sizeof(g_hub_edit[0].pin) - 1);
                    g_hub_edit[g_hub_edit_n].pin[sizeof(g_hub_edit[0].pin) - 1] = 0;
                }
            }
            g_hub_edit_n++;
        }
        if (!sep) break;
        p = sep + 1;
    }
}

/* rows -> "Name@addr,..." in g_hub_nodes_cfg (the string the ini and the hub read) */
static void hub_edit_to_cfg(void)
{
    size_t off = 0;
    int i, n;
    g_hub_nodes_cfg[0] = 0;
    for (i = 0; i < g_hub_edit_n; i++) {
        const char *nm = g_hub_edit[i].name;
        char adbuf[96];
        if (!g_hub_edit[i].addr[0]) continue;
        _snprintf(adbuf, sizeof(adbuf), "%s", g_hub_edit[i].addr);
        adbuf[sizeof(adbuf) - 1] = 0;
        if (!_strnicmp(adbuf, "BLE:", 4) && g_hub_edit[i].pin[0] &&
            strcmp(g_hub_edit[i].pin, "123456") != 0 && !strstr(adbuf, "?pin=")) {
            size_t al = strlen(adbuf);
            _snprintf(adbuf + al, sizeof(adbuf) - al, "?pin=%s", g_hub_edit[i].pin);
            adbuf[sizeof(adbuf) - 1] = 0;
        }
        n = _snprintf(g_hub_nodes_cfg + off, sizeof(g_hub_nodes_cfg) - off, "%s%s%s%s",
                      off ? "," : "", nm[0] ? nm : "", nm[0] ? "@" : "", adbuf);
        if (n < 0) { g_hub_nodes_cfg[sizeof(g_hub_nodes_cfg) - 1] = 0; break; }
        off += (size_t)n;
        if (off >= sizeof(g_hub_nodes_cfg) - 1) break;
    }
}

static void hub_trim(char *s)
{
    char *e;
    while (*s == ' ' || *s == '\t') memmove(s, s + 1, strlen(s));
    e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
}

/* index of another hub node that reported the same public key as node i, else -1 */
static int hub_same_node(int i)
{
    int k;
    if (i < 0 || i >= g_hub_nodes || i >= MAX_HUB_NODES || !g_hub_pub_known[i]) return -1;
    for (k = 0; k < g_hub_nodes && k < MAX_HUB_NODES; k++) {
        if (k == i || !g_hub_pub_known[k]) continue;
        if (!memcmp(g_hub_pub[k], g_hub_pub[i], 32)) return k;
    }
    return -1;
}

/* number of pairs of hub nodes that answer with the same public key (0 = none) */
static int hub_dup_pairs(void)
{
    int i, j, n = 0;
    for (i = 0; i < g_hub_nodes && i < MAX_HUB_NODES; i++) {
        j = hub_same_node(i);
        if (j > i) n++;
    }
    return n;
}

/* remember the public key a hub node reported in its SELF_INFO ([0] = 0x05, key at
   +4) and say once when two hub nodes are the same radio reached through two
   interfaces; the links are never refused, the list and the Hub block only warn */
static void hub_note_pub(int idx, const unsigned char *self, int n)
{
    int had, chg, zb;
    if (idx < 0 || idx >= MAX_HUB_NODES || n < 36 || !self) return;
    had = g_hub_pub_known[idx];
    chg = !had || memcmp(g_hub_pub[idx], self + 4, 32) != 0;
    for (zb = 0; zb < 32; zb++) if (self[4 + zb]) break;
    if (zb == 32) {
        g_hub_pub_known[idx] = 0;        /* a test double or an old build sends an empty key */
    } else {
        memcpy(g_hub_pub[idx], self + 4, 32);
        g_hub_pub_known[idx] = 1;
    }
    if (!chg) return;
    {   int j = hub_same_node(idx);
        if (j >= 0 && !g_hub_dup_said[idx][j]) {
            g_hub_dup_said[idx][j] = 1;
            g_hub_dup_said[j][idx] = 1;
            log_msg("hub: nodes %d '%s' and %d '%s' are the same node (same public key); both links are kept",
                    idx, g_hub_name[idx][0] ? g_hub_name[idx] : "?",
                    j, g_hub_name[j][0] ? g_hub_name[j] : "?");
        }
    }
    if (g_hwndSettings && IsWindow(g_hwndSettings))
        PostMessageW(g_hwndMain, WM_APP + 21, 0, 0);     /* the node list shows the mark */
}

/* one row: the star means primary (the first node), then the name, the address the hub
   reports and its state. The address from the hub wins: it has the port filled in. */
static void hub_edit_row(int i, WCHAR *out, int cap)
{
    WCHAR wname[48], waddr[80], wst[64], txt[256];
    const char *addr = g_hub_edit[i].addr;
    int live = (i < g_hub_nodes);
    int primary = 0;
    out[0] = 0;
    if (live && g_hub_nodes > 0 && g_hub_stat_seen)
        primary = (i == hub_primary_index());
    else
        primary = (i == 0);              /* not asked yet: the first row is the startup primary */
    if (live && g_hub_addr[i][0]) addr = g_hub_addr[i];
    utf8_to_w(g_hub_edit[i].name, wname, 48);
    utf8_to_w(addr, waddr, 80);
    wst[0] = 0;
    if (live) {
        if (g_hub_flags[i] & 1) wcsncpy(wst, tr(L"\u043d\u0430 \u0441\u0432\u044f\u0437\u0438"), 63);
        else hub_down_text(g_hub_down[i], g_hub_reason[i], wst, 63);
    }
    txt[0] = 0;
    if (live) {
        /* a live row talks like a person: the name and what is wrong; the raw
           "BLE:MeshCore-XXXX" / "host:port" stays in the edit field below */
        if (wname[0]) wcscat(txt, wname);
        else if (waddr[0]) wcsncat(txt, waddr, 80);
        if (wst[0]) {
            if (txt[0]) wcscat(txt, L" \u00b7 ");
            wcsncat(txt, wst, 63);
        }
        {   /* the same radio behind another address: say it on the row, keep both links */
            int j = hub_same_node(i);
            if (j >= 0) {
                WCHAR woth[48], wdup[96];
                const char *on = (j < g_hub_nodes && g_hub_name[j][0]) ? g_hub_name[j] : "?";
                utf8_to_w(on, woth, 48);
                swprintf(wdup, 96, tr(L"\u0442\u043e\u0442 \u0436\u0435 \u0443\u0437\u0435\u043b, \u0447\u0442\u043e \u0438 \u00ab%s\u00bb"), woth);
                wcscat(txt, L" \u00b7 ");
                wcsncat(txt, wdup, 95);
            }
        }
    } else {
        if (wname[0]) wcscat(txt, wname);
        if (waddr[0] && wcscmp(waddr, wname) != 0) {
            if (txt[0]) wcscat(txt, L" \u00b7 ");
            wcsncat(txt, waddr, 80);
        }
    }
    if (!txt[0]) return;
    swprintf(out, (size_t)cap, L"%s %s", primary ? L"*" : L"-", txt);
    out[cap - 1] = 0;
}

/* the list box from the rows; the selection survives a refresh */
static void hub_edit_fill_list(void)
{
    HWND lb;
    int i, sel;
    WCHAR wrow[300];
    if (!g_hwndSettings || !IsWindow(g_hwndSettings)) return;
    lb = GetDlgItem(g_hwndSettings, ID_SET_HUB_LIST);
    if (!lb) return;
    sel = (int)SendMessageW(lb, LB_GETCURSEL, 0, 0);
    SendMessageW(lb, WM_SETREDRAW, FALSE, 0);
    SendMessageW(lb, LB_RESETCONTENT, 0, 0);
    for (i = 0; i < g_hub_edit_n; i++) {
        hub_edit_row(i, wrow, 300);
        SendMessageW(lb, LB_ADDSTRING, 0, (LPARAM)wrow);
    }
    if (g_hub_edit_n == 0) {
        /* an empty list must not look like a broken control: one greyed hint row that
           is not a node (the buttons stay disabled: nothing is selected) */
        WCHAR ph[160];
        wcsncpy(ph, tr(L"\u0423\u0437\u043b\u043e\u0432 \u043f\u043e\u043a\u0430 \u043d\u0435\u0442 \u2014 \u043d\u0430\u0436\u043c\u0438\u0442\u0435 \u00ab\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u0443\u0437\u0435\u043b\u2026\u00bb"), 159);
        ph[159] = 0;
        SendMessageW(lb, LB_ADDSTRING, 0, (LPARAM)ph);
    }
    if (sel >= g_hub_edit_n) sel = g_hub_edit_n - 1;
    SendMessageW(lb, LB_SETCURSEL, (WPARAM)sel, 0);
    SendMessageW(lb, WM_SETREDRAW, TRUE, 0);
    InvalidateRect(lb, NULL, TRUE);
}

static void hub_edit_load_row(int i)
{
    WCHAR wb[80];
    if (!g_hwndSettings || i < 0 || i >= g_hub_edit_n) return;
    utf8_to_w(g_hub_edit[i].name, wb, 80);
    SetDlgItemTextW(g_hwndSettings, ID_SET_HUB_NAME, wb);
    utf8_to_w(g_hub_edit[i].addr, wb, 80);
    SetDlgItemTextW(g_hwndSettings, ID_SET_HUB_ADDR, wb);
    if (!_strnicmp(g_hub_edit[i].addr, "BLE:", 4)) {
        utf8_to_w(g_hub_edit[i].pin[0] ? g_hub_edit[i].pin : "123456", wb, 80);
        SetDlgItemTextW(g_hwndSettings, ID_SET_HUB_PIN, wb);
    } else {
        SetDlgItemTextW(g_hwndSettings, ID_SET_HUB_PIN, L"");
    }
}

/* the three fields -> name, address and BLE PIN; 0 means "nothing to save", the complaint
   is in g_hub_err and shows up in the block */
static int hub_edit_take(char *name, char *addr, char *pin)
{
    WCHAR wb[200];
    char *at;
    pin[0] = 0;
    GetDlgItemTextW(g_hwndSettings, ID_SET_HUB_NAME, wb, 200);
    w_to_utf8(wb, name, 33);
    hub_trim(name);
    GetDlgItemTextW(g_hwndSettings, ID_SET_HUB_ADDR, wb, 200);
    w_to_utf8(wb, addr, 64);
    hub_trim(addr);
    GetDlgItemTextW(g_hwndSettings, ID_SET_HUB_PIN, wb, 80);
    w_to_utf8(wb, pin, 16);
    hub_trim(pin);
    if (!name[0]) {
        log_msg("hub: node not saved: empty name");
        wcsncpy(g_hub_err, tr(L"\u0432\u0432\u0435\u0434\u0438\u0442\u0435 \u0438\u043c\u044f \u0443\u0437\u043b\u0430: \u043f\u0443\u0441\u0442\u043e\u0435 \u0438\u043c\u044f \u043d\u0435 \u0441\u043e\u0445\u0440\u0430\u043d\u044f\u0435\u0442\u0441\u044f"), 159);
        return 0;
    }
    if (!addr[0]) {
        wcsncpy(g_hub_err, tr(L"\u0430\u0434\u0440\u0435\u0441 \u043f\u0443\u0441\u0442\u043e\u0439: COM8, 192.168.1.10 \u0438\u043b\u0438 192.168.1.10:5000"), 159);
        return 0;
    }
    if (strlen(name) > 32) utf8_name_cut(name, 32);
    if (strlen(addr) > 60) addr[60] = 0;
    at = strchr(name, '@');            /* '@' is the separator in the ini */
    if (at) *at = 0;
    if (_strnicmp(addr, "BLE:", 4) == 0) {
        int k;
        if (!pin[0]) strncpy(pin, "123456", 15);
        pin[15] = 0;
        {   int good = 1;
            for (k = 0; pin[k]; k++)
                if (pin[k] < '0' || pin[k] > '9') { good = 0; break; }
            if (!good || strlen(pin) != 6) k = 0;
        }
        if (strlen(pin) != 6) {
            log_msg("hub: node not saved: BLE PIN must be 6 digits");
            wcsncpy(g_hub_err, tr(L"PIN \u2014 6 \u0446\u0438\u0444\u0440 (\u043d\u0430\u043f\u0440\u0438\u043c\u0435\u0440 123456)"), 159);
            return 0;
        }
    } else {
        pin[0] = 0;
    }
    return 1;
}

/* stop the embedded hub and wait for it: the COM port has to be free before the client
   opens it itself */
static void hub_stop_for_switch(void)
{
    if (!g_hub_thread) return;
    hub_stop();
    if (WaitForSingleObject(g_hub_thread, 5000) == WAIT_OBJECT_0) {
        CloseHandle(g_hub_thread);
        g_hub_thread = NULL;
        log_msg("hub: stopped, the client takes the radio directly");
    } else {
        log_msg("hub: the embedded hub did not stop in 5 s (a COM port may stay busy)");
    }
}

static int hub_is_loopback(const char *host)
{
    return host && (!strcmp(host, "127.0.0.1") || !_stricmp(host, "localhost"));
}

static int hub_host_loopback(void)
{
    return hub_is_loopback(g_host);
}

static int hub_mode_on(void)
{
    return hub_host_loopback() && !g_use_com && !g_use_ble;
}

/* true once the link proved itself: a direct node answered APP_START with SELF_INFO,
   or a loopback hub sent its node list/state (all hub nodes may legitimately be down) */
static int link_settled(void)
{
    if (g_running && g_hs_ok) return 1;
    if (g_running && hub_mode_on() && (g_hub_nodes > 0 || g_hub_stat_seen)) return 1;
    return 0;
}

/* non-empty entries in "Name@addr,Name@addr" (used before the settings editor is filled) */
static int hub_cfg_count(const char *cfg)
{
    int n = 0;
    const char *p = cfg;
    while (p && *p) {
        const char *sep = strpbrk(p, ",;");
        const char *e = sep ? sep : p + strlen(p);
        while (p < e && (*p == ' ' || *p == '\t')) p++;
        if (p < e) n++;
        if (!sep) break;
        p = sep + 1;
    }
    return n;
}

/* remember the direct endpoint/transport before switching the client to its loopback hub */
static void hub_remember_direct(void)
{
    if (!hub_host_loopback() && g_host && g_host[0]) {
        strncpy(g_direct_host, g_host, sizeof(g_direct_host) - 1);
        g_direct_host[sizeof(g_direct_host) - 1] = 0;
        g_direct_port = g_port;
    }
    g_direct_usecom = g_use_com;
    g_direct_useble = g_use_ble;
    if (g_use_com) {
        strncpy(g_direct_com, g_com_name, sizeof(g_direct_com) - 1);
        g_direct_com[sizeof(g_direct_com) - 1] = 0;
    }
    if (g_use_ble) {
        strncpy(g_direct_ble_dev, g_ble_dev, sizeof(g_direct_ble_dev) - 1);
        g_direct_ble_dev[sizeof(g_direct_ble_dev) - 1] = 0;
        strncpy(g_direct_ble_pin, g_ble_pin, sizeof(g_direct_ble_pin) - 1);
        g_direct_ble_pin[sizeof(g_direct_ble_pin) - 1] = 0;
    }
}

/* switch this client to its own loopback hub without making the user tick the box */
static void hub_auto_enter(const char *why)
{
    int was_com = g_use_com;
    if (hub_mode_on()) return;
    hub_remember_direct();
    g_hub_off = 0;                     /* hub mode is explicitly on now */
    g_use_com = 0;
    g_use_ble = 0;
    strncpy(g_host_buf, "127.0.0.1", sizeof(g_host_buf) - 1);
    g_host_buf[sizeof(g_host_buf) - 1] = 0;
    g_host = g_host_buf;
    if (g_port <= 0 || g_port >= 65536) g_port = 5000;
    g_manual_off = 0;
    log_msg("hub: %s -> loopback hub 127.0.0.1:%d (direct was %s:%d)", why, g_port,
            g_direct_host[0] ? g_direct_host : "-", g_direct_port);
    if (g_running) link_stop_ex(was_com, 600);
    save_my_contacts();
}

static void hub_restart(void)
{
    DWORD t0 = GetTickCount();
    int stopped = 0;
    int started;
    if (g_use_com || g_use_ble) {
        log_msg("hub: the node list is saved, no embedded hub while the transport is COM/BLE");
        return;
    }
    if (g_hub_thread) {
        hub_stop();
        if (WaitForSingleObject(g_hub_thread, 5000) != WAIT_OBJECT_0) {
            log_msg("hub: the old hub did not stop in 5 s, the new list is not running");
            return;
        }
        CloseHandle(g_hub_thread);
        g_hub_thread = NULL;
        stopped = 1;
        log_msg("hub: stopped for the new node list (%lu ms)",
                (unsigned long)(GetTickCount() - t0));
    }
    started = hub_maybe_start();
    if (!stopped && !started) {
        if (hub_mode_on())
            log_msg("hub: node list saved; the hub that is already running keeps its own list");
        else
            log_msg("hub: node list saved; hub mode is off (not connected through 127.0.0.1)");
        return;
    }
    /* the client was talking to the listener we just replaced: drop that socket, or the
       reconnect waits out the 6 s backoff for nothing */
    if (g_running) link_stop(600);
    try_connect(g_hwndMain);
    log_msg("hub: node list live (%lu ms)", (unsigned long)(GetTickCount() - t0));
}

/* rows -> ini + restart, only when the list actually changed */
static void hub_cfg_commit(void)
{
    char old[sizeof(g_hub_nodes_cfg)];
    int switched = 0;
    strncpy(old, g_hub_nodes_cfg, sizeof(old) - 1);
    old[sizeof(old) - 1] = 0;
    hub_edit_to_cfg();
    {   char safe[1280];
        redact_pin_params(g_hub_nodes_cfg, safe, (int)sizeof(safe));
        log_msg("hub: node list = '%s'", safe);
    }
    /* a hub needs at least two nodes: as soon as the second one is in the list, switch
       this client to the loopback hub automatically (unless the user turned hub mode off) */
    if (g_hub_edit_n >= 2 && !g_hub_off && !hub_mode_on()) {
        hub_auto_enter("hub list has 2+ nodes");
        switched = 1;
    }
    save_my_contacts();                /* the ini is the only copy: write it now, not at exit */
    if (!strcmp(old, g_hub_nodes_cfg) && g_hub_thread) {
        log_msg("hub: node list unchanged, the hub keeps running");
        return;
    }
    hub_restart();
    if (switched && g_hwndSettings && IsWindow(g_hwndSettings)) settings_fill();
}

static int hub_addr_same(const char *a, const char *b)
{
    char aa[80], bb[80];
    char *q;
    size_t la, lb;
    if (!a || !b) return 0;
    strncpy(aa, a, sizeof(aa) - 1); aa[sizeof(aa) - 1] = 0;
    strncpy(bb, b, sizeof(bb) - 1); bb[sizeof(bb) - 1] = 0;
    q = strstr(aa, "?pin="); if (q) *q = 0;
    q = strstr(bb, "?pin="); if (q) *q = 0;
    a = aa; b = bb;
    if (!_stricmp(a, b)) return 1;
    la = strlen(a); lb = strlen(b);
    /* "192.168.1.10" and "192.168.1.10:5000" are the same endpoint */
    if (!strchr(a, ':') && lb > 5 && !strcmp(b + lb - 5, ":5000") && lb - 5 == la && !_strnicmp(a, b, la))
        return 1;
    if (!strchr(b, ':') && la > 5 && !strcmp(a + la - 5, ":5000") && la - 5 == lb && !_strnicmp(b, a, lb))
        return 1;
    return 0;
}

static int hub_edit_has_addr(const char *addr)
{
    int i;
    for (i = 0; i < g_hub_edit_n; i++)
        if (hub_addr_same(g_hub_edit[i].addr, addr)) return 1;
    return 0;
}

/* a node this client is already connected to directly is supplied to the hub list by
   itself: there is no point finding it and adding it a second time */
static void hub_edit_include_current(void)
{
    char addr[72], name[40];
    if (!g_running || !g_hs_ok) return;
    if (g_use_ble) return;                    /* the hub drives only TCP and COM */
    if (g_use_com) {
        if (!g_com_name[0]) return;
        snprintf(addr, sizeof(addr), "%s", g_com_name);
    } else {
        if (!g_host || !g_host[0] || g_port <= 0 || g_port >= 65536) return;
        if (hub_host_loopback() && (g_hub_thread || g_hub_nodes > 0 || g_port == 5098)) return;
        snprintf(addr, sizeof(addr), "%s:%d", g_host, g_port);
    }
    if (hub_edit_has_addr(addr) || g_hub_edit_n >= HUB_EDIT_MAX) return;
    snprintf(name, sizeof(name), "%s", g_node_name[0] ? g_node_name : addr);
    sanitize_name(name);
    {   char *at = strchr(name, '@');
        if (at) *at = '?';                    /* '@' separates name and address in the ini */
    }
    utf8_name_cut(name, 32);
    memset(&g_hub_edit[g_hub_edit_n], 0, sizeof(g_hub_edit[0]));
    strncpy(g_hub_edit[g_hub_edit_n].name, name, sizeof(g_hub_edit[0].name) - 1);
    strncpy(g_hub_edit[g_hub_edit_n].addr, addr, sizeof(g_hub_edit[0].addr) - 1);
    g_hub_edit_n++;
    g_hub_err[0] = 0;
    hub_edit_to_cfg();
    save_my_contacts();
    log_msg("hub: current node '%s' @ %s supplied to the list", name, addr);
}

/* the scan found companions with names: offer to append the new ones to the hub list */
static void hub_scan_done(HWND owner, hub_scan_res_t *r)
{
    int i, nadd = 0, added = 0, dup = 0, full = 0;
    char add[20][96];
    WCHAR wq[1200], wl[200];
    if (!r) return;
    for (i = 0; i < r->n; i++) {
        const char *at = strchr(r->entry[i], '@');
        char addr[80];
        int d, dupaddr = 0;
        if (!at || at == r->entry[i]) continue;
        strncpy(addr, at + 1, sizeof(addr) - 1);
        addr[sizeof(addr) - 1] = 0;
        for (d = 0; d < g_hub_edit_n; d++)
            if (hub_addr_same(g_hub_edit[d].addr, addr)) dupaddr = 1;
        if (dupaddr) { dup++; log_msg("hub scan: '%s' is already in the list", addr); continue; }
        if (g_hub_edit_n + nadd >= HUB_EDIT_MAX) { full++; continue; }
        strncpy(add[nadd], r->entry[i], sizeof(add[0]) - 1);
        add[nadd][sizeof(add[0]) - 1] = 0;
        nadd++;
    }
    log_msg("hub scan: %d named node(s), %d new, %d already listed, %d over the limit",
            r->n, nadd, dup, full);
    if (nadd <= 0) {
        if (r->n <= 0) {
            msg_box(owner, tr(L"\u041f\u043e\u0438\u0441\u043a \u0443\u0437\u043b\u043e\u0432 \u0445\u0430\u0431\u0430"),
                    r->text[0] ? r->text : tr(L"\u043d\u0438\u043a\u0442\u043e \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b"), MB_KIND_INFO, 1);
        } else {
            swprintf(wq, 1200, tr(L"\u041d\u0430\u0439\u0434\u0435\u043d\u043e \u0443\u0437\u043b\u043e\u0432: %d, \u043d\u043e \u0432\u0441\u0435 \u0443\u0436\u0435 \u0432 \u0441\u043f\u0438\u0441\u043a\u0435 \u0438\u043b\u0438 \u0441\u043f\u0438\u0441\u043e\u043a \u043f\u043e\u043b\u043e\u043d."), r->n);
            msg_box(owner, tr(L"\u041f\u043e\u0438\u0441\u043a \u0443\u0437\u043b\u043e\u0432 \u0445\u0430\u0431\u0430"), wq, MB_KIND_INFO, 1);
        }
        return;
    }
    swprintf(wq, 1200, tr(L"\u0414\u043e\u0431\u0430\u0432\u0438\u0442\u044c \u0432 \u0441\u043f\u0438\u0441\u043e\u043a \u0445\u0430\u0431\u0430 \u043d\u0430\u0439\u0434\u0435\u043d\u043d\u044b\u0435 \u0443\u0437\u043b\u044b (%d)?"), nadd);
    for (i = 0; i < nadd; i++) {
        utf8_to_w(add[i], wl, 200);
        if (wcslen(wq) + wcslen(wl) + 4 < 1190) {
            wcscat(wq, L"\r\n  ");
            wcscat(wq, wl);
        }
    }
    if (msg_box(owner, tr(L"\u041d\u0430\u0439\u0434\u0435\u043d\u043d\u044b\u0435 \u0443\u0437\u043b\u044b"), wq, MB_KIND_ASK, 2) != IDOK) {
        log_msg("hub scan: adding %d node(s) cancelled by user", nadd);
        return;
    }
    for (i = 0; i < nadd; i++) {
        const char *at = strchr(add[i], '@');
        int sel = g_hub_edit_n++;
        size_t nl = (size_t)(at - add[i]);
        memset(&g_hub_edit[sel], 0, sizeof(g_hub_edit[0]));
        if (nl > sizeof(g_hub_edit[0].name) - 1) nl = sizeof(g_hub_edit[0].name) - 1;
        memcpy(g_hub_edit[sel].name, add[i], nl);
        g_hub_edit[sel].name[nl] = 0;
        utf8_name_cut(g_hub_edit[sel].name, 32);
        strncpy(g_hub_edit[sel].addr, at + 1, sizeof(g_hub_edit[0].addr) - 1);
        log_msg("hub scan: added '%s' @ %s", g_hub_edit[sel].name, g_hub_edit[sel].addr);
        added++;
    }
    if (added) {
        g_hub_err[0] = 0;
        hub_cfg_commit();
        hub_edit_fill_list();
        settings_hub_fill();
        log_msg("hub scan: %d node(s) added to the hub list", added);
    }
}
