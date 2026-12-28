/*
 * noconnect-console.c — minimal MeshCore companion client over TCP (Win32, no dependencies)
 *
 * Target: Windows 7 SP1 32-bit (build: i686-w64-mingw32-gcc or MSVC x86)
 *
 * Takes: TCP port of a MeshCore companion that runs WiFi/TCP firmware (port 5000 by default).
 * Does:  public-channel chat, direct messages, contact list, node CLI, flood advert.
 * Notes: no cryptography in the client — the radio encrypts channels and DMs itself.
 *
 * Build (mingw-w64 i686):
 *     i686-w64-mingw32-gcc -O2 -Wall -o noconnect-console.exe noconnect-console.c -lws2_32
 * Build (MSVC x86, from a "x86 Native Tools" prompt):
 *     cl /O2 /W3 /D_CRT_SECURE_NO_WARNINGS noconnect-console.c ws2_32.lib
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

#ifdef _MSC_VER
#pragma comment(lib, "ws2_32.lib")
#endif

/* ---------- protocol constants ---------- */
#define CMD_APP_START          0x01
#define CMD_SEND_TXT_MSG       0x02
#define CMD_SEND_CHANNEL_TXT   0x03
#define CMD_GET_CONTACTS       0x04
#define CMD_SEND_SELF_ADVERT   0x07
#define CMD_SYNC_NEXT_MESSAGE  0x0A
#define CMD_RUN_CLI_COMMAND    0x42   /* 66 */

#define PKT_OK                  0x00
#define PKT_ERROR               0x01
#define PKT_CONTACT_START       0x02
#define PKT_CONTACT             0x03
#define PKT_CONTACT_END         0x04
#define PKT_SELF_INFO           0x05
#define PKT_MSG_SENT            0x06
#define PKT_CONTACT_MSG_RECV    0x07
#define PKT_CHANNEL_MSG_RECV    0x08
#define PKT_NO_MORE_MSGS        0x0A
#define PKT_CONTACT_MSG_V3      0x10
#define PKT_CHANNEL_MSG_V3      0x11
#define PKT_CLI_REPLY           0x1D   /* 29 */
#define PKT_ADVERTISEMENT       0x80
#define PKT_MESSAGES_WAITING    0x83
#define PKT_NEW_ADVERT          0x8A

#define MAX_FRAME 300
#define MAX_CONTACTS 400
#define TXT_PLAIN 0

typedef struct {
    char          name[33];
    unsigned char pub[32];
} contact_t;

static contact_t       g_contacts[MAX_CONTACTS];
static int             g_contacts_n = 0;
static CRITICAL_SECTION g_out;
static CRITICAL_SECTION g_tx;
static SOCKET          g_sock = INVALID_SOCKET;
static volatile LONG   g_running = 1;

/* ---------- console output: UTF-8 -> UTF-16 ---------- */
static void out_utf8(const char *s)
{
    HANDLE h = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD w = 0;
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, NULL, 0);
    if (n <= 0 || h == INVALID_HANDLE_VALUE) { fputs(s, stdout); return; }
    WCHAR *buf = (WCHAR *)malloc(sizeof(WCHAR) * n);
    if (!buf) { fputs(s, stdout); return; }
    MultiByteToWideChar(CP_UTF8, 0, s, -1, buf, n);
    EnterCriticalSection(&g_out);
    if (!WriteConsoleW(h, buf, n - 1, &w, NULL)) {
        /* redirected output / no console: fall back to raw bytes */
        fwrite(s, 1, strlen(s), stdout);
    }
    fflush(stdout);
    LeaveCriticalSection(&g_out);
    free(buf);
}

static void say(const char *fmt, ...)
{
    char buf[4096];
    va_list ap;
    va_start(ap, fmt);
    _vsnprintf(buf, sizeof(buf) - 2, fmt, ap);
    va_end(ap);
    strcat(buf, "\r\n");
    out_utf8(buf);
}

/* ---------- console input: UTF-16 -> UTF-8 ---------- */
static int read_line_utf8(char *dst, int dstsz)
{
    HANDLE h = GetStdHandle(STD_INPUT_HANDLE);
    WCHAR wbuf[2048];
    DWORD n = 0;
    if (h != INVALID_HANDLE_VALUE && ReadConsoleW(h, wbuf, (DWORD)(sizeof(wbuf)/sizeof(WCHAR)) - 1, &n, NULL)) {
        if (n == 0) return 0;
        while (n > 0 && (wbuf[n-1] == L'\n' || wbuf[n-1] == L'\r')) n--;
        wbuf[n] = 0;
        if (WideCharToMultiByte(CP_UTF8, 0, wbuf, -1, dst, dstsz, NULL, NULL) <= 0) return 0;
        return 1;
    }
    /* fallback: byte input */
    if (!fgets(dst, dstsz, stdin)) return 0;
    { size_t l = strlen(dst); while (l && (dst[l-1]=='\n' || dst[l-1]=='\r')) dst[--l] = 0; }
    return 1;
}

/* ---------- socket helpers ---------- */
static int send_all(const char *buf, int len)
{
    int sent = 0;
    while (sent < len) {
        int r = send(g_sock, buf + sent, len - sent, 0);
        if (r <= 0) return -1;
        sent += r;
    }
    return 0;
}

static int send_frame(const unsigned char *payload, int len)
{
    unsigned char hdr[3];
    int rc;
    if (len < 0 || len > MAX_FRAME) return -1;
    /* host -> node marker is '<' (0x3C); the node answers with '>' (0x3E) */
    hdr[0] = 0x3C;
    hdr[1] = (unsigned char)(len & 0xFF);
    hdr[2] = (unsigned char)((len >> 8) & 0xFF);
    EnterCriticalSection(&g_tx);
    rc = send_all((const char *)hdr, 3);
    if (rc == 0) rc = send_all((const char *)payload, len);
    LeaveCriticalSection(&g_tx);
    return rc;
}

static int recv_all(char *buf, int len)
{
    int got = 0;
    while (got < len) {
        int r = recv(g_sock, buf + got, len - got, 0);
        if (r <= 0) return -1;
        got += r;
    }
    return 0;
}

static unsigned int rd32(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

static void hex6(const unsigned char *p, char *out)   /* 12 chars + NUL */
{
    static const char *d = "0123456789abcdef";
    int i;
    for (i = 0; i < 6; i++) { out[i*2] = d[(p[i] >> 4) & 0xF]; out[i*2+1] = d[p[i] & 0xF]; }
    out[12] = 0;
}

static void stamp(unsigned int ts, char *out, int outsz)
{
    time_t t = (time_t)ts;
    struct tm *lt = localtime(&t);
    if (!lt) { _snprintf(out, outsz, "?"); return; }
    strftime(out, outsz, "%H:%M:%S", lt);
}

/* ---------- contacts ---------- */
static void contacts_clear(void) { g_contacts_n = 0; }

static void contact_add(const unsigned char *rec, int len)
{
    contact_t *c;
    char prefix[13];
    if (len < 32 + 1 + 1 + 1 + 64 + 32) return;
    if (g_contacts_n >= MAX_CONTACTS) return;
    c = &g_contacts[g_contacts_n];
    memcpy(c->pub, rec, 32);
    memcpy(c->name, rec + 99, 32);          /* 32+1+1+1+64 */
    c->name[32] = 0;
    {   /* trim at first NUL, already fine; ensure printable */
        int i; for (i = 0; i < 32 && c->name[i]; i++) if ((unsigned char)c->name[i] < 32) { c->name[i] = 0; break; }
    }
    g_contacts_n++;
    hex6(rec, prefix);
    say("[+] contact: %s  (%s)", c->name[0] ? c->name : "?", prefix);
}

static int find_prefix_by_name(const char *name, unsigned char *out6)
{
    int i;
    for (i = 0; i < g_contacts_n; i++) {
        if (g_contacts[i].name[0] && _stricmp(g_contacts[i].name, name) == 0) {
            memcpy(out6, g_contacts[i].pub, 6);
            return 1;
        }
    }
    for (i = 0; i < g_contacts_n; i++) {   /* substring match */
        if (g_contacts[i].name[0] && strstr(g_contacts[i].name, name)) {
            memcpy(out6, g_contacts[i].pub, 6);
            return 1;
        }
    }
    return 0;
}

static int parse_hex6(const char *s, unsigned char *out6)
{
    int i;
    if (strlen(s) < 12) return 0;
    for (i = 0; i < 6; i++) {
        int hi, lo;
        char a = s[i*2], b = s[i*2+1];
        hi = (a >= '0' && a <= '9') ? a - '0' : (a >= 'a' && a <= 'f') ? a - 'a' + 10 : (a >= 'A' && a <= 'F') ? a - 'A' + 10 : -1;
        lo = (b >= '0' && b <= '9') ? b - '0' : (b >= 'a' && b <= 'f') ? b - 'a' + 10 : (b >= 'A' && b <= 'F') ? b - 'A' + 10 : -1;
        if (hi < 0 || lo < 0) return 0;
        out6[i] = (unsigned char)((hi << 4) | lo);
    }
    return 1;
}

/* ---------- sending ---------- */
static void send_channel(int chan, const char *text)
{
    unsigned char buf[MAX_FRAME];
    unsigned int ts = (unsigned int)time(NULL);
    int n = (int)strlen(text);
    if (n > 150) n = 150;
    buf[0] = CMD_SEND_CHANNEL_TXT;
    buf[1] = TXT_PLAIN;
    buf[2] = (unsigned char)chan;
    buf[3] = (unsigned char)(ts & 0xFF); buf[4] = (unsigned char)((ts >> 8) & 0xFF);
    buf[5] = (unsigned char)((ts >> 16) & 0xFF); buf[6] = (unsigned char)((ts >> 24) & 0xFF);
    memcpy(buf + 7, text, n);
    if (send_frame(buf, 7 + n) < 0) say("! send failed");
    else say("> #%d: %s", chan, text);
}

static void send_dm(const unsigned char *prefix6, const char *text)
{
    unsigned char buf[MAX_FRAME];
    unsigned int ts = (unsigned int)time(NULL);
    int n = (int)strlen(text);
    char hex[13];
    if (n > 150) n = 150;
    buf[0] = CMD_SEND_TXT_MSG;
    buf[1] = TXT_PLAIN;
    buf[2] = 0;                     /* attempt */
    buf[3] = (unsigned char)(ts & 0xFF); buf[4] = (unsigned char)((ts >> 8) & 0xFF);
    buf[5] = (unsigned char)((ts >> 16) & 0xFF); buf[6] = (unsigned char)((ts >> 24) & 0xFF);
    memcpy(buf + 7, prefix6, 6);
    memcpy(buf + 13, text, n);
    hex6(prefix6, hex);
    if (send_frame(buf, 13 + n) < 0) say("! send failed");
    else say("> DM %s: %s", hex, text);
}

/* ---------- incoming packets ---------- */
static void handle_packet(const unsigned char *p, int n)
{
    char tmp[600];
    int i;

    if (n < 1) return;
    switch (p[0]) {

    case PKT_OK:
        say("OK");
        break;

    case PKT_ERROR:
        say("! ERROR (code %d)", n > 1 ? p[1] : -1);
        break;

    case PKT_SELF_INFO: {
        int off = 1 + 1 + 1 + 1 + 32 + 4 + 4 + 1 + 1 + 1 + 1 + 4 + 4 + 1 + 1;
        char name[64] = "";
        if (n > off) {
            int l = n - off; if (l > 60) l = 60;
            memcpy(name, p + off, l); name[l] = 0;
            for (i = 0; i < l && name[i]; i++) if ((unsigned char)name[i] < 32) name[i] = 0;
        }
        say("=== connected: node \"%s\" (companion self-info, %d bytes)", name, n);
        break;
    }

    case PKT_MESSAGES_WAITING: {
        unsigned char c = CMD_SYNC_NEXT_MESSAGE;
        send_frame(&c, 1);
        break;
    }

    case PKT_CHANNEL_MSG_RECV:
    case PKT_CONTACT_MSG_RECV:
    case PKT_CHANNEL_MSG_V3:
    case PKT_CONTACT_MSG_V3: {
        int v3 = (p[0] == PKT_CHANNEL_MSG_V3 || p[0] == PKT_CONTACT_MSG_V3);
        int is_ch = (p[0] == PKT_CHANNEL_MSG_RECV || p[0] == PKT_CHANNEL_MSG_V3);
        int off = v3 ? 4 : 1;
        unsigned int ts; char tstr[16];
        if (is_ch) {
            int chan, plen, ttype;
            if (n < off + 7) break;
            chan  = p[off];
            plen  = p[off + 1];
            ttype = p[off + 2];
            ts    = rd32(p + off + 3);
            (void)plen;
            i = off + 7 + (ttype == 2 ? 4 : 0);
            if (i >= n) break;
            { int l = n - i; if (l > (int)sizeof(tmp) - 1) l = sizeof(tmp) - 1;
              memcpy(tmp, p + i, l); tmp[l] = 0; }
            stamp(ts, tstr, sizeof(tstr));
            say("[%s] #%d %s", tstr, chan, tmp);
        } else {
            int plen, ttype; char hex[13];
            if (n < off + 12) break;
            hex6(p + off, hex);
            plen  = p[off + 6];
            ttype = p[off + 7];
            ts    = rd32(p + off + 8);
            (void)plen;
            i = off + 12 + (ttype == 2 ? 4 : 0);
            if (i >= n) break;
            { int l = n - i; if (l > (int)sizeof(tmp) - 1) l = sizeof(tmp) - 1;
              memcpy(tmp, p + i, l); tmp[l] = 0; }
            stamp(ts, tstr, sizeof(tstr));
            say("[%s] DM %s: %s", tstr, hex, tmp);
        }
        break;
    }

    case PKT_CONTACT_START:
        contacts_clear();
        say("=== contacts: %u", n >= 5 ? rd32(p + 1) : 0);
        break;

    case PKT_CONTACT_END:
        say("=== contacts done (%d cached)", g_contacts_n);
        break;

    case PKT_CONTACT:
    case PKT_NEW_ADVERT:
        contact_add(p + 1, n - 1);
        break;

    case PKT_ADVERTISEMENT: {
        char hex[13];
        if (n >= 7) { hex6(p + 1, hex); say("[advert] zero-hop from %s", hex); }
        break;
    }

    case PKT_CLI_REPLY: {
        int l = n - 1; if (l > (int)sizeof(tmp) - 1) l = sizeof(tmp) - 1;
        memcpy(tmp, p + 1, l); tmp[l] = 0;
        say("%s", tmp);
        break;
    }

    case PKT_MSG_SENT:
        break;          /* acknowledged; keep quiet unless debugging */

    case PKT_NO_MORE_MSGS:
        break;

    /* noisy or informational pushes: ignore silently */
    case 0x81:          /* PATH_UPDATE */
    case 0x82:          /* ACK */
    case 0x88:          /* LOG_DATA */
    case 0x8F:          /* CONTACT_DELETED */
    case 0x90:          /* CONTACTS_FULL */
        break;

    default:
        say("[pkt 0x%02X, %d bytes]", p[0], n);
        break;
    }
}

/* ---------- receiver thread ---------- */
static DWORD WINAPI rx_thread(LPVOID unused)
{
    char ch;
    unsigned char payload[MAX_FRAME + 1];
    (void)unused;
    while (g_running) {
        int len;
        /* resync on the start-of-frame marker: the node may emit junk between frames */
        do {
            if (recv_all(&ch, 1) < 0) goto done;
        } while ((unsigned char)ch != 0x3E);
        if (recv_all((char *)payload, 2) < 0) break;
        len = payload[0] | ((unsigned int)payload[1] << 8);
        if (len < 0 || len > MAX_FRAME) continue;
        if (len > 0 && recv_all((char *)payload, len) < 0) break;
        payload[len] = 0;
        handle_packet(payload, len);
    }
done:
    InterlockedExchange(&g_running, 0);
    say("=== connection closed");
    return 0;
}

/* ---------- help ---------- */
static void help(void)
{
    say("commands:");
    say("  <text>              send to public channel (#0)");
    say("  /c <n> <text>       send to channel n");
    say("  /dm <name|hex> <t>  direct message (name from contact list, or 12 hex chars)");
    say("  /list               show cached contacts");
    say("  /sync               re-request contact list");
    say("  /advert             send flood advert");
    say("  /cli <cmd>          run node CLI command (e.g. /cli ver)");
    say("  /h                  this help");
    say("  /q                  quit");
}

/* ---------- main ---------- */
int main(int argc, char **argv)
{
    WSADATA wsa;
    struct sockaddr_in sa;
    struct hostent *he;
    HANDLE th;
    char line[2048];
    const char *host = "127.0.0.1";
    int port = 5000;
    unsigned char start[8 + 32];

    if (argc > 1) host = argv[1];
    if (argc > 2) port = atoi(argv[2]);

    InitializeCriticalSection(&g_out);
    InitializeCriticalSection(&g_tx);

    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) { say("WSAStartup failed"); return 1; }

    g_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (g_sock == INVALID_SOCKET) { say("socket() failed"); return 1; }

    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((unsigned short)port);
    sa.sin_addr.s_addr = inet_addr(host);
    if (sa.sin_addr.s_addr == INADDR_NONE) {
        he = gethostbyname(host);
        if (!he) { say("cannot resolve %s", host); return 1; }
        memcpy(&sa.sin_addr, he->h_addr, 4);
    }

    say("connecting to %s:%d ...", host, port);
    if (connect(g_sock, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        say("connect failed (error %d)", WSAGetLastError());
        return 1;
    }

    /* APP_START: 0x01 | reserved(7) | app_name */
    memset(start, 0x20, sizeof(start));
    start[0] = CMD_APP_START;
    start[1] = 0x03;                                   /* protocol version */
    memcpy(start + 8, "mccli", 5);
    send_frame(start, 8 + 5);

    th = CreateThread(NULL, 0, rx_thread, NULL, 0, NULL);
    if (!th) { say("cannot start receive thread"); return 1; }

    help();
    while (g_running && read_line_utf8(line, sizeof(line))) {
        size_t l = strlen(line);
        while (l && (line[l-1] == ' ' || line[l-1] == '\t')) line[--l] = 0;
        if (!l) continue;

        if (line[0] != '/') { send_channel(0, line); continue; }

        if (!_strnicmp(line, "/q", 2)) break;
        else if (!_strnicmp(line, "/h", 2)) help();
        else if (!_strnicmp(line, "/list", 5)) {
            int i;
            say("contacts: %d", g_contacts_n);
            for (i = 0; i < g_contacts_n; i++) {
                char hex[13];
                hex6(g_contacts[i].pub, hex);
                say("   %-32s %s", g_contacts[i].name[0] ? g_contacts[i].name : "?", hex);
            }
        }
        else if (!_strnicmp(line, "/sync", 5)) {
            unsigned char c = CMD_GET_CONTACTS;
            send_frame(&c, 1);
        }
        else if (!_strnicmp(line, "/advert", 7)) {
            unsigned char c[2]; c[0] = CMD_SEND_SELF_ADVERT; c[1] = 1;
            send_frame(c, 2);
            say("> flood advert sent");
        }
        else if (!_strnicmp(line, "/cli ", 5)) {
            unsigned char buf[MAX_FRAME];
            const char *cmd = line + 5;
            int n = (int)strlen(cmd);
            if (n > MAX_FRAME - 1) n = MAX_FRAME - 1;
            buf[0] = CMD_RUN_CLI_COMMAND;
            memcpy(buf + 1, cmd, n);
            send_frame(buf, 1 + n);
        }
        else if (!_strnicmp(line, "/dm ", 4)) {
            char *rest = line + 4;
            char *sp = strchr(rest, ' ');
            if (!sp) { say("usage: /dm <name|hex> <text>"); continue; }
            *sp = 0;
            {
                unsigned char pfx[6];
                if (parse_hex6(rest, pfx) || find_prefix_by_name(rest, pfx))
                    send_dm(pfx, sp + 1);
                else
                    say("unknown contact: %s (use /list or /sync)", rest);
            }
        }
        else if (!_strnicmp(line, "/c ", 3) || !_strnicmp(line, "/ch ", 4)) {
            char *rest = (line[2] == ' ') ? line + 3 : line + 4;
            char *sp = strchr(rest, ' ');
            int chan = atoi(rest);
            if (!sp) { say("usage: /c <n> <text>"); continue; }
            send_channel(chan, sp + 1);
        }
        else {
            say("unknown command: %s  (/h for help)", line);
        }
    }

    InterlockedExchange(&g_running, 0);
    shutdown(g_sock, SD_BOTH);
    closesocket(g_sock);
    WSACleanup();
    say("bye");
    return 0;
}
