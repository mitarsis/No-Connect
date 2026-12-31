/*
 * mc_proto.c - the pure half of the MeshCore companion protocol. No Win32, no globals,
 * no logging: everything here can be called from a console test (proto_test.c).
 */
#include <string.h>

#include "mc_proto.h"

static unsigned int rd32le(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

int mc_frame_wrap(const unsigned char *body, int len, unsigned char *out, int cap)
{
    if (len < 0 || len > MC_TX_MAX) return -1;
    if (!out || cap < len + MC_FRAME_HDR) return -2;
    out[0] = MC_TX_MARKER;
    out[1] = (unsigned char)(len & 0xFF);
    out[2] = (unsigned char)((len >> 8) & 0xFF);
    if (len > 0) {
        if (!body) return -2;
        memcpy(out + MC_FRAME_HDR, body, (size_t)len);
    }
    return len + MC_FRAME_HDR;
}

int mc_frame_check(unsigned char marker, int len)
{
    if (marker != MC_RX_MARKER) return 0;
    if (len < 0 || len > MC_RX_MAX) return 0;
    return 1;
}

int mc_path_hops(int path_len)
{
    if (path_len < 0 || path_len == 0xFF) return -1;
    return path_len & 0x3F;
}

int mc_path_bytes(int path_len)
{
    int hops;
    if (path_len < 0 || path_len == 0xFF) return 0;
    hops = path_len & 0x3F;
    return hops * (((path_len >> 6) & 0x03) + 1);
}

int mc_path_pack(int hops, int hash_bytes)
{
    int v;
    if (hops < 0 || hops > 0x3F) return -1;
    if (hash_bytes < 1 || hash_bytes > MC_PATH_HASH_MAX + 1) return -1;
    v = (hops & 0x3F) | ((hash_bytes - 1) << 6);
    /* 63 hops on 4-byte hashes packs to 0xFF, which is the "direct / unknown" sentinel:
       the firmware cannot express that route, so do not pretend it can */
    if (v == 0xFF) return -1;
    return v;
}

int mc_text_fit(const char *s, int max_bytes)
{
    int i = 0, done = 0;
    if (!s || max_bytes <= 0) return 0;
    while (s[i]) {
        unsigned char c = (unsigned char)s[i];
        int l = 1, k;
        if ((c & 0xE0) == 0xC0) l = 2;
        else if ((c & 0xF0) == 0xE0) l = 3;
        else if ((c & 0xF8) == 0xF0) l = 4;
        if (i + l > max_bytes) break;
        for (k = 1; k < l; k++)
            if (!s[i + k]) return done;      /* a truncated sequence at the end of the string */
        i += l;
        done = i;
    }
    return done;
}

/* Only clear garbage from a different layout is refused. A weird name or a longer route is
   NOT a reason to lose a working node: the client sanitizes the name for display and clamps
   the route to MC_PATH_MAX (the old tolerant behaviour). A future contact type 5..15 is
   accepted as well. */
int mc_contact_check(const unsigned char *p, int n, int from_list)
{
    int i;
    (void)from_list;
    if (!p) return MC_CONTACT_BAD_MARK;
    if (n < MC_CONTACT_MIN) return MC_CONTACT_SHORT;
    if (p[0] != 0x03 && p[0] != 0x8A) return MC_CONTACT_BAD_MARK;
    if (p[MC_CONTACT_TYPE_OFF] < 1 || p[MC_CONTACT_TYPE_OFF] > 15) return MC_CONTACT_BAD_TYPE;
    for (i = 0; i < MC_PUBKEY_LEN; i++)
        if (p[MC_CONTACT_PUB_OFF + i]) break;
    if (i == MC_PUBKEY_LEN) return MC_CONTACT_BAD_PUB;
    return MC_CONTACT_OK;
}

const char *mc_contact_reason(int why)
{
    switch (why) {
    case MC_CONTACT_SHORT: return "too short";
    case MC_CONTACT_BAD_MARK: return "bad marker";
    case MC_CONTACT_BAD_TYPE: return "bad type";
    case MC_CONTACT_BAD_PUB: return "zero public key";
    case MC_CONTACT_BAD_NAME: return "bad name";
    case MC_CONTACT_BAD_PATH: return "bad path";
    default: return "ok";
    }
}

int mc_contact_parse(const unsigned char *p, int n, int from_list, mc_contact_t *out)
{
    int nb, i;
    if (!p || !out) return 0;
    memset(out, 0, sizeof(*out));
    if (mc_contact_check(p, n, from_list) != MC_CONTACT_OK) return 0;

    memcpy(out->pub, p + MC_CONTACT_PUB_OFF, MC_PUBKEY_LEN);
    out->type = (int)p[MC_CONTACT_TYPE_OFF];

    for (i = 0; i < MC_NAME_LEN && p[MC_CONTACT_NAME_OFF + i]; i++)
        out->name[i] = (char)p[MC_CONTACT_NAME_OFF + i];
    out->name[i] = 0;

    /* the contact-list record has the timestamp and the position; the advert push is a
       different, shorter layout, so its tail is not read at all */
    if (from_list && n >= MC_CONTACT_ADV_OFF + 4) {
        out->adv = rd32le(p + MC_CONTACT_ADV_OFF);
        out->has_adv = 1;
    }
    if (from_list && n >= MC_CONTACT_LON_OFF + 4) {
        out->lat = (int)rd32le(p + MC_CONTACT_LAT_OFF);
        out->lon = (int)rd32le(p + MC_CONTACT_LON_OFF);
        out->has_pos = 1;
    }

    out->path_len = (n > MC_CONTACT_PATHLEN_OFF) ? (int)p[MC_CONTACT_PATHLEN_OFF] : -1;
    nb = mc_path_bytes(out->path_len);
    if (nb > MC_PATH_MAX) nb = MC_PATH_MAX;
    if (nb > 0) {
        int have = n - MC_CONTACT_PATH_OFF;
        if (have > nb) have = nb;
        if (have > 0) memcpy(out->path, p + MC_CONTACT_PATH_OFF, (size_t)have);
        out->path_bytes = (have > 0) ? have : 0;
    }
    return 1;
}

/* Build the [0x09] "add or update contact" frame from a parsed record. The firmware
   rewrites the whole record from this frame (type, flags, path, name, advert time,
   position), so it is the only safe way to change one byte - the favourite flag - without
   inventing a contact or wiping its route. Returns the frame length (136, or 144 with a
   position), -1 when it does not fit. */
int mc_contact_update_frame(unsigned char *out, int cap, const mc_contact_t *rec, int flags)
{
    int n, i;
    unsigned int la, lo;
    if (!out || !rec) return -1;
    n = rec->has_pos ? 144 : 136;
    if (cap < n) return -1;
    memset(out, 0, (size_t)n);
    out[0] = MC_CMD_ADD_UPDATE_CONTACT;
    memcpy(out + MC_CONTACT_PUB_OFF, rec->pub, MC_PUBKEY_LEN);
    out[33] = (unsigned char)((rec->type >= 1 && rec->type <= 4) ? rec->type : 1);
    out[34] = (unsigned char)(flags & 1);
    out[35] = (unsigned char)(rec->path_len < 0 ? 255 : rec->path_len);
    if (rec->path_bytes > 0 && rec->path_bytes <= MC_PATH_MAX)
        memcpy(out + MC_CONTACT_PATH_OFF, rec->path, (size_t)rec->path_bytes);
    for (i = 0; i < MC_NAME_LEN && rec->name[i]; i++)
        out[MC_CONTACT_NAME_OFF + i] = (unsigned char)rec->name[i];
    out[132] = (unsigned char)(rec->adv & 0xFF);
    out[133] = (unsigned char)((rec->adv >> 8) & 0xFF);
    out[134] = (unsigned char)((rec->adv >> 16) & 0xFF);
    out[135] = (unsigned char)((rec->adv >> 24) & 0xFF);
    if (rec->has_pos) {
        la = (unsigned int)rec->lat;
        lo = (unsigned int)rec->lon;
        out[136] = (unsigned char)(la & 0xFF);
        out[137] = (unsigned char)((la >> 8) & 0xFF);
        out[138] = (unsigned char)((la >> 16) & 0xFF);
        out[139] = (unsigned char)((la >> 24) & 0xFF);
        out[140] = (unsigned char)(lo & 0xFF);
        out[141] = (unsigned char)((lo >> 8) & 0xFF);
        out[142] = (unsigned char)((lo >> 16) & 0xFF);
        out[143] = (unsigned char)((lo >> 24) & 0xFF);
    }
    return n;
}

int mc_channel_check(const unsigned char *p, int n)
{
    if (!p) return MC_CHAN_BAD_MARK;
    if (n < MC_CHANNEL_MIN) return MC_CHAN_SHORT;
    if (p[0] != 0x12) return MC_CHAN_BAD_MARK;
    /* the name is sanitized by the caller; a weird name is not a broken channel record */
    return MC_CHAN_OK;
}

const char *mc_channel_reason(int why)
{
    switch (why) {
    case MC_CHAN_SHORT: return "too short";
    case MC_CHAN_BAD_MARK: return "bad marker";
    case MC_CHAN_BAD_NAME: return "bad name";
    default: return "ok";
    }
}

int mc_channel_parse(const unsigned char *p, int n, mc_channel_t *out)
{
    int i;
    if (!p || !out) return 0;
    memset(out, 0, sizeof(*out));
    if (mc_channel_check(p, n) != MC_CHAN_OK) return 0;
    out->index = (int)p[1];
    for (i = 0; i < MC_NAME_LEN && p[2 + i]; i++)
        out->name[i] = (char)p[2 + i];
    out->name[i] = 0;
    memcpy(out->secret, p + 34, MC_CHAN_SECRET);
    return 1;
}

/* ================= crypto for the optional hub identity layer ================= */

/* ---------- SHA-256 ---------- */

typedef struct {
    unsigned int h[8];
    unsigned char buf[64];
    int n;
    unsigned long long len;
} mc_sha_ctx;

static const unsigned int mc_sha_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u,
    0x923f82a4u, 0xab1c5ed5u, 0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
    0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u, 0xe49b69c1u, 0xefbe4786u,
    0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u,
    0x06ca6351u, 0x14292967u, 0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
    0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u, 0xa2bfe8a1u, 0xa81a664bu,
    0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au,
    0x5b9cca4fu, 0x682e6ff3u, 0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
    0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static unsigned int mc_rotr32(unsigned int x, int n) { return (x >> n) | (x << (32 - n)); }

static void mc_sha_block(mc_sha_ctx *c, const unsigned char *p)
{
    unsigned int w[64], hh[8], t1, t2;
    int i;
    for (i = 0; i < 16; i++)
        w[i] = ((unsigned int)p[i * 4] << 24) | ((unsigned int)p[i * 4 + 1] << 16) |
               ((unsigned int)p[i * 4 + 2] << 8) | (unsigned int)p[i * 4 + 3];
    for (i = 16; i < 64; i++) {
        unsigned int s0 = mc_rotr32(w[i - 15], 7) ^ mc_rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        unsigned int s1 = mc_rotr32(w[i - 2], 17) ^ mc_rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    for (i = 0; i < 8; i++) hh[i] = c->h[i];
    for (i = 0; i < 64; i++) {
        unsigned int S1 = mc_rotr32(hh[4], 6) ^ mc_rotr32(hh[4], 11) ^ mc_rotr32(hh[4], 25);
        unsigned int ch = (hh[4] & hh[5]) ^ (~hh[4] & hh[6]);
        unsigned int S0 = mc_rotr32(hh[0], 2) ^ mc_rotr32(hh[0], 13) ^ mc_rotr32(hh[0], 22);
        unsigned int maj = (hh[0] & hh[1]) ^ (hh[0] & hh[2]) ^ (hh[1] & hh[2]);
        t1 = hh[7] + S1 + ch + mc_sha_k[i] + w[i];
        t2 = S0 + maj;
        hh[7] = hh[6]; hh[6] = hh[5]; hh[5] = hh[4];
        hh[4] = hh[3] + t1;
        hh[3] = hh[2]; hh[2] = hh[1]; hh[1] = hh[0];
        hh[0] = t1 + t2;
    }
    for (i = 0; i < 8; i++) c->h[i] += hh[i];
}

static void mc_sha_init(mc_sha_ctx *c)
{
    c->h[0] = 0x6a09e667u; c->h[1] = 0xbb67ae85u; c->h[2] = 0x3c6ef372u; c->h[3] = 0xa54ff53au;
    c->h[4] = 0x510e527fu; c->h[5] = 0x9b05688cu; c->h[6] = 0x1f83d9abu; c->h[7] = 0x5be0cd19u;
    c->n = 0; c->len = 0;
}

static void mc_sha_update(mc_sha_ctx *c, const unsigned char *p, int l)
{
    int i;
    for (i = 0; i < l; i++) {
        c->buf[c->n++] = p[i];
        if (c->n == 64) { mc_sha_block(c, c->buf); c->len += 512; c->n = 0; }
    }
}

static void mc_sha_final(mc_sha_ctx *c, unsigned char out[32])
{
    unsigned long long bits;
    int n, i;
    unsigned char pad[72];
    c->len += (unsigned long long)c->n * 8u;
    bits = c->len;
    n = c->n;
    pad[0] = 0x80;
    for (i = 1; i < 72; i++) pad[i] = 0;
    {   int padlen = (n < 56) ? (56 - n) : (120 - n);
        for (i = 0; i < 8; i++) pad[padlen + i] = (unsigned char)(bits >> (56 - i * 8));
        mc_sha_update(c, pad, padlen + 8);
    }
    for (i = 0; i < 8; i++) {
        out[i * 4] = (unsigned char)(c->h[i] >> 24);
        out[i * 4 + 1] = (unsigned char)(c->h[i] >> 16);
        out[i * 4 + 2] = (unsigned char)(c->h[i] >> 8);
        out[i * 4 + 3] = (unsigned char)(c->h[i]);
    }
}

void mc_sha256(const unsigned char *data, int len, unsigned char out[32])
{
    mc_sha_ctx c;
    mc_sha_init(&c);
    mc_sha_update(&c, data, len);
    mc_sha_final(&c, out);
}

void mc_hmac_sha256(const unsigned char *key, int keylen,
                    const unsigned char *msg, int mlen, unsigned char out[32])
{
    unsigned char k[64], ipad[64], opad[64], inner[32];
    mc_sha_ctx c;
    int i;
    memset(k, 0, sizeof(k));
    if (keylen > 64) mc_sha256(key, keylen, k);
    else if (keylen > 0) memcpy(k, key, (size_t)keylen);
    for (i = 0; i < 64; i++) { ipad[i] = (unsigned char)(k[i] ^ 0x36); opad[i] = (unsigned char)(k[i] ^ 0x5c); }
    mc_sha_init(&c);
    mc_sha_update(&c, ipad, 64);
    if (mlen > 0) mc_sha_update(&c, msg, mlen);
    mc_sha_final(&c, inner);
    mc_sha_init(&c);
    mc_sha_update(&c, opad, 64);
    mc_sha_update(&c, inner, 32);
    mc_sha_final(&c, out);
}

/* ---------- AES-128 ECB (S-box computed once, no 512-byte tables to typo) ---------- */

static unsigned char mc_aes_xtime(unsigned char x)
{
    return (unsigned char)((x << 1) ^ ((x & 0x80) ? 0x1b : 0));
}

static unsigned char mc_gf_mul(unsigned char a, unsigned char b)
{
    unsigned char r = 0;
    int i;
    for (i = 0; i < 8; i++) {
        if (b & 1) r ^= a;
        a = mc_aes_xtime(a);
        b >>= 1;
    }
    return r;
}

static void mc_aes_sbox(unsigned char *sb, unsigned char *rsb)
{
    int i;
    for (i = 0; i < 256; i++) {
        unsigned char inv, s;
        if (i == 0) inv = 0;
        else {
            unsigned char r = 1, a = (unsigned char)i;
            int e = 254;
            while (e) {
                if (e & 1) r = mc_gf_mul(r, a);
                a = mc_gf_mul(a, a);
                e >>= 1;
            }
            inv = r;
        }
        s = (unsigned char)(inv ^ ((inv << 1) | (inv >> 7)) ^ ((inv << 2) | (inv >> 6)) ^
                            ((inv << 3) | (inv >> 5)) ^ ((inv << 4) | (inv >> 4)) ^ 0x63);
        sb[i] = s;
        rsb[s] = (unsigned char)i;
    }
}

static void mc_aes_expand(const unsigned char key[16], unsigned char rk[176],
                          const unsigned char *sb)
{
    int i;
    unsigned char rcon = 1;
    memcpy(rk, key, 16);
    for (i = 16; i < 176; i += 4) {
        unsigned char t0 = rk[i - 4], t1 = rk[i - 3], t2 = rk[i - 2], t3 = rk[i - 1];
        if (i % 16 == 0) {
            unsigned char x = t0;
            t0 = (unsigned char)(sb[t1] ^ rcon);
            t1 = sb[t2]; t2 = sb[t3]; t3 = sb[x];
            rcon = mc_aes_xtime(rcon);
        }
        rk[i] = (unsigned char)(rk[i - 16] ^ t0);
        rk[i + 1] = (unsigned char)(rk[i - 15] ^ t1);
        rk[i + 2] = (unsigned char)(rk[i - 14] ^ t2);
        rk[i + 3] = (unsigned char)(rk[i - 13] ^ t3);
    }
}

static void mc_aes_shift(unsigned char s[16], int inv)
{
    unsigned char t;
    if (!inv) {
        t = s[1]; s[1] = s[5]; s[5] = s[9]; s[9] = s[13]; s[13] = t;
        t = s[2]; s[2] = s[10]; s[10] = t;
        t = s[6]; s[6] = s[14]; s[14] = t;
        t = s[15]; s[15] = s[11]; s[11] = s[7]; s[7] = s[3]; s[3] = t;
    } else {
        t = s[13]; s[13] = s[9]; s[9] = s[5]; s[5] = s[1]; s[1] = t;
        t = s[2]; s[2] = s[10]; s[10] = t;
        t = s[6]; s[6] = s[14]; s[14] = t;
        t = s[3]; s[3] = s[7]; s[7] = s[11]; s[11] = s[15]; s[15] = t;
    }
}

static void mc_aes_mix(unsigned char s[16], int inv)
{
    int i;
    for (i = 0; i < 16; i += 4) {
        unsigned char a0 = s[i], a1 = s[i + 1], a2 = s[i + 2], a3 = s[i + 3];
        if (!inv) {
            unsigned char t = (unsigned char)(a0 ^ a1 ^ a2 ^ a3);
            s[i] = (unsigned char)(a0 ^ t ^ mc_aes_xtime((unsigned char)(a0 ^ a1)));
            s[i + 1] = (unsigned char)(a1 ^ t ^ mc_aes_xtime((unsigned char)(a1 ^ a2)));
            s[i + 2] = (unsigned char)(a2 ^ t ^ mc_aes_xtime((unsigned char)(a2 ^ a3)));
            s[i + 3] = (unsigned char)(a3 ^ t ^ mc_aes_xtime((unsigned char)(a3 ^ a0)));
        } else {
            s[i] = (unsigned char)(mc_gf_mul(a0, 14) ^ mc_gf_mul(a1, 11) ^
                                   mc_gf_mul(a2, 13) ^ mc_gf_mul(a3, 9));
            s[i + 1] = (unsigned char)(mc_gf_mul(a0, 9) ^ mc_gf_mul(a1, 14) ^
                                       mc_gf_mul(a2, 11) ^ mc_gf_mul(a3, 13));
            s[i + 2] = (unsigned char)(mc_gf_mul(a0, 13) ^ mc_gf_mul(a1, 9) ^
                                       mc_gf_mul(a2, 14) ^ mc_gf_mul(a3, 11));
            s[i + 3] = (unsigned char)(mc_gf_mul(a0, 11) ^ mc_gf_mul(a1, 13) ^
                                       mc_gf_mul(a2, 9) ^ mc_gf_mul(a3, 14));
        }
    }
}

void mc_aes128_ecb(const unsigned char key[16], const unsigned char *in,
                   unsigned char *out, int len, int encrypt)
{
    unsigned char sb[256], rsb[256], rk[176], s[16];
    int off, i, r;
    if (!key || !in || !out || len <= 0) return;
    mc_aes_sbox(sb, rsb);
    mc_aes_expand(key, rk, sb);
    for (off = 0; off < len; off += 16) {
        memcpy(s, in + off, 16);
        if (encrypt) {
            for (i = 0; i < 16; i++) s[i] ^= rk[i];
            for (r = 1; r <= 10; r++) {
                for (i = 0; i < 16; i++) s[i] = sb[s[i]];
                mc_aes_shift(s, 0);
                if (r != 10) mc_aes_mix(s, 0);
                for (i = 0; i < 16; i++) s[i] ^= rk[r * 16 + i];
            }
        } else {
            for (i = 0; i < 16; i++) s[i] ^= rk[160 + i];
            for (r = 9; r >= 0; r--) {
                mc_aes_shift(s, 1);
                for (i = 0; i < 16; i++) s[i] = rsb[s[i]];
                for (i = 0; i < 16; i++) s[i] ^= rk[r * 16 + i];
                if (r != 0) mc_aes_mix(s, 1);
            }
        }
        memcpy(out + off, s, 16);
    }
}

/* ---------- X25519 (TweetNaCl field arithmetic, public domain) ---------- */

typedef long long mc_gf[16];

static const mc_gf mc_c121665 = { 0xDB41, 1 };

static void mc_car(mc_gf o)
{
    int i;
    long long c;
    for (i = 0; i < 16; i++) {
        o[i] += (1LL << 16);
        c = o[i] >> 16;
        o[(i + 1) * (i < 15)] += c - 1 + 37 * (c - 1) * (i == 15);
        o[i] -= c << 16;
    }
}

static void mc_sel(mc_gf p, mc_gf q, int b)
{
    long long t, i, c = ~(long long)(b - 1);
    for (i = 0; i < 16; i++) {
        t = c & (p[i] ^ q[i]);
        p[i] ^= t;
        q[i] ^= t;
    }
}

static void mc_pack(unsigned char *o, const mc_gf n)
{
    mc_gf m, t;
    int i, j, b;
    for (i = 0; i < 16; i++) t[i] = n[i];
    mc_car(t); mc_car(t); mc_car(t);
    for (j = 0; j < 2; j++) {
        m[0] = t[0] - 0xffed;
        for (i = 1; i < 15; i++) {
            m[i] = t[i] - 0xffff - ((m[i - 1] >> 16) & 1);
            m[i - 1] &= 0xffff;
        }
        m[15] = t[15] - 0x7fff - ((m[14] >> 16) & 1);
        b = (int)((m[15] >> 16) & 1);
        m[14] &= 0xffff;
        mc_sel(t, m, 1 - b);
    }
    for (i = 0; i < 16; i++) {
        o[2 * i] = (unsigned char)(t[i] & 0xff);
        o[2 * i + 1] = (unsigned char)((t[i] >> 8) & 0xff);
    }
}

static int mc_neq(const mc_gf a, const mc_gf b)
{
    unsigned char c[32], d[32];
    mc_pack(c, a);
    mc_pack(d, b);
    return memcmp(c, d, 32);
}

static void mc_unpack(mc_gf o, const unsigned char *n)
{
    int i;
    for (i = 0; i < 16; i++) o[i] = (long long)n[2 * i] + (((long long)n[2 * i + 1]) << 8);
    o[15] &= 0x7fff;
}

static void mc_mul(mc_gf o, const mc_gf a, const mc_gf b)
{
    long long i, j, t[31];
    for (i = 0; i < 31; i++) t[i] = 0;
    for (i = 0; i < 16; i++)
        for (j = 0; j < 16; j++) t[i + j] += a[i] * b[j];
    for (i = 0; i < 15; i++) t[i] += 38 * t[i + 16];
    for (i = 0; i < 16; i++) o[i] = t[i];
    mc_car(o); mc_car(o);
}

static void mc_sqr(mc_gf o, const mc_gf a) { mc_mul(o, a, a); }

static void mc_inv(mc_gf o, const mc_gf i)
{
    mc_gf c;
    int a;
    for (a = 0; a < 16; a++) c[a] = i[a];
    for (a = 253; a >= 0; a--) {
        mc_sqr(c, c);
        if (a != 2 && a != 4) mc_mul(c, c, i);
    }
    for (a = 0; a < 16; a++) o[a] = c[a];
}

static void mc_scalarmult(unsigned char q[32], const unsigned char n[32],
                          const unsigned char p[32])
{
    unsigned char z[32];
    mc_gf x, a, b, c, d, e, f;
    int i, k, r;
    memcpy(z, n, 32);
    z[0] &= 248;
    z[31] = (unsigned char)((z[31] & 127) | 64);
    mc_unpack(x, p);
    for (i = 0; i < 16; i++) { b[i] = x[i]; d[i] = a[i] = c[i] = 0; }
    a[0] = d[0] = 1;
    for (i = 254; i >= 0; i--) {
        r = (z[i >> 3] >> (i & 7)) & 1;
        mc_sel(a, b, r); mc_sel(c, d, r);
        for (k = 0; k < 16; k++) { e[k] = a[k] + c[k]; a[k] -= c[k]; }
        for (k = 0; k < 16; k++) { c[k] = b[k] + d[k]; b[k] -= d[k]; }
        mc_sqr(d, e); mc_sqr(f, a);
        mc_mul(a, c, a); mc_mul(c, b, e);
        for (k = 0; k < 16; k++) { e[k] = a[k] + c[k]; a[k] -= c[k]; }
        mc_sqr(b, a);
        for (k = 0; k < 16; k++) { c[k] = d[k] - f[k]; }
        mc_mul(a, c, mc_c121665);
        for (k = 0; k < 16; k++) { a[k] = a[k] + d[k]; }
        mc_mul(c, c, a);
        mc_mul(a, d, f);
        mc_mul(d, b, x);
        mc_sqr(b, e);
        mc_sel(a, b, r); mc_sel(c, d, r);
    }
    mc_inv(c, c);
    mc_mul(a, a, c);
    mc_pack(q, a);
}

static int mc_ed_to_mont(const unsigned char ed[32], unsigned char out[32])
{
    unsigned char tmp[32];
    mc_gf y, one, num, den, inv, u, zero;
    int i;
    memcpy(tmp, ed, 32);
    tmp[31] &= 127;
    mc_unpack(y, tmp);
    for (i = 0; i < 16; i++) { one[i] = 0; zero[i] = 0; }
    one[0] = 1;
    for (i = 0; i < 16; i++) { num[i] = one[i] + y[i]; den[i] = one[i] - y[i]; }
    if (!mc_neq(den, zero)) return 0;
    mc_inv(inv, den);
    mc_mul(u, num, inv);
    mc_pack(out, u);
    return 1;
}

int mc_dm_key_valid(const unsigned char expanded_priv[64])
{
    if (!expanded_priv) return 0;
    if ((expanded_priv[0] & 7) != 0) return 0;
    if ((expanded_priv[31] & 0xc0) != 0x40) return 0;
    return 1;
}

int mc_dm_shared(const unsigned char scalar_in[32], const unsigned char peer_pub[32],
                 unsigned char out[32])
{
    unsigned char scalar[32], mont[32];
    if (!scalar_in || !peer_pub || !out) return 0;
    if (!mc_ed_to_mont(peer_pub, mont)) return 0;
    memcpy(scalar, scalar_in, 32);
    scalar[0] &= 248;
    scalar[31] = (unsigned char)((scalar[31] & 127) | 64);
    mc_scalarmult(out, scalar, mont);
    memset(scalar, 0, sizeof(scalar));
    return 1;
}

int mc_dm_seal(const unsigned char secret[32], const unsigned char *plain, int len,
               unsigned char *out, int cap)
{
    unsigned char padded[512], mac[32];
    int blocks, total;
    if (!secret || !plain || !out || len < 0) return -1;
    blocks = (len + 15) / 16;
    if (blocks < 1) blocks = 1;
    total = blocks * 16;
    if (total > (int)sizeof(padded) || cap < 2 + total) return -1;
    memset(padded, 0, (size_t)total);
    if (len > 0) memcpy(padded, plain, (size_t)len);
    mc_aes128_ecb(secret, padded, out + 2, total, 1);
    mc_hmac_sha256(secret, 32, out + 2, total, mac);
    out[0] = mac[0];
    out[1] = mac[1];
    memset(padded, 0, sizeof(padded));
    memset(mac, 0, sizeof(mac));
    return 2 + total;
}

int mc_dm_open(const unsigned char secret[32], const unsigned char *enc, int len,
               unsigned char *out, int cap)
{
    unsigned char mac[32];
    int ct;
    if (!secret || !enc || !out) return 0;
    if (len <= 2 || ((len - 2) % 16) != 0) return 0;
    ct = len - 2;
    if (ct > cap) return 0;
    mc_hmac_sha256(secret, 32, enc + 2, ct, mac);
    if (mac[0] != enc[0] || mac[1] != enc[1]) {
        memset(mac, 0, sizeof(mac));
        return 0;
    }
    mc_aes128_ecb(secret, enc + 2, out, ct, 0);
    memset(mac, 0, sizeof(mac));
    return ct;
}

/* ================= early ACK helpers for the optional identity layer ================= */

int mc_dm_ack_hash(const unsigned char *plain, int plain_len, int text_len,
                   const unsigned char sender_pub[MC_PUBKEY_LEN],
                   unsigned char random_byte, unsigned char out[6])
{
    unsigned char buf[5 + MC_TEXT_MAX + MC_PUBKEY_LEN], digest[32];
    int signed_len, ext;
    if (!plain || !sender_pub || !out) return 0;
    if (text_len < 0 || text_len > MC_TEXT_MAX) return 0;
    signed_len = 5 + text_len;
    if (plain_len < signed_len || signed_len + MC_PUBKEY_LEN > (int)sizeof(buf)) return 0;
    memcpy(buf, plain, (size_t)signed_len);
    memcpy(buf + signed_len, sender_pub, MC_PUBKEY_LEN);
    mc_sha256(buf, signed_len + MC_PUBKEY_LEN, digest);
    out[0] = digest[0];
    out[1] = digest[1];
    out[2] = digest[2];
    out[3] = digest[3];
    ext = signed_len + 1;                 /* byte right after the text's NUL */
    out[4] = (ext < plain_len) ? plain[ext] : 0;
    out[5] = random_byte;
    memset(buf, 0, sizeof(buf));
    memset(digest, 0, sizeof(digest));
    return 6;
}

/* Transport code for a scoped flood packet (MeshCore TransportKey::calcTransportCode):
   first 2 bytes (little-endian) of HMAC-SHA256(scope key 16 bytes, payload type byte ||
   payload bytes), never 0x0000 or 0xFFFF. Returns 0 on bad arguments. */
static int mc_scope_nonzero(const unsigned char scope_key[16])
{
    int i;
    if (!scope_key) return 0;
    for (i = 0; i < 16; i++) if (scope_key[i]) return 1;
    return 0;
}

int mc_transport_code(const unsigned char scope_key[16], int payload_type,
                      const unsigned char *payload, int payload_len)
{
    unsigned char msg[300], mac[32];
    unsigned int code;
    if (!scope_key || !payload || payload_len < 0 || payload_len > (int)sizeof(msg) - 1)
        return 0;
    msg[0] = (unsigned char)payload_type;
    memcpy(msg + 1, payload, (size_t)payload_len);
    mc_hmac_sha256(scope_key, 16, msg, payload_len + 1, mac);
    code = (unsigned int)mac[0] | ((unsigned int)mac[1] << 8);
    if (code == 0) code = 1;
    else if (code == 0xFFFF) code = 0xFFFE;
    return (int)code;
}

/* Channel (GRP_TXT) packet. Unscoped: [0x15][path_len][channel hash][2-byte MAC][AES ciphertext].
   With a non-zero scope key: transport flood [0x14][code LE16][0000][path_len][same payload],
   where the code is mc_transport_code(scope, 5, payload). path_len is 0 hops with the
   hash width chosen by hash_bytes (1..3): ((hash_bytes - 1) << 6), so 2 bytes = 0x40.
   secret is the 16-byte channel PSK from CHANNEL_INFO; text is the whole plaintext after
   the type byte (the firmware sends "<node name>: <text>"). Timestamp, type 0 and zero
   padding are added here. */
int mc_chan_packet_scoped(unsigned char *out, int cap, const unsigned char secret[MC_CHAN_SECRET],
                          unsigned int ts, const unsigned char *text, int text_len,
                          const unsigned char scope_key[16], int hash_bytes)
{
    unsigned char plain[256], payload[256], chash[32], mac[32], mac_key[32];
    int plen, ctlen, payload_len, scoped, total;
    unsigned char path_len;
    if (!out || !secret || !text || text_len <= 0) return -1;
    if (hash_bytes < 1 || hash_bytes > 3) return -1;
    path_len = (unsigned char)((hash_bytes - 1) << 6);
    plen = 5 + text_len;
    ctlen = (plen + 15) & ~15;
    if (ctlen > (int)sizeof(plain)) return -1;
    scoped = mc_scope_nonzero(scope_key);
    payload_len = 3 + ctlen;
    total = (scoped ? 6 : 2) + payload_len;
    if (cap < total) return -1;
    memset(plain, 0, (size_t)ctlen);
    plain[0] = (unsigned char)(ts & 0xFF);
    plain[1] = (unsigned char)((ts >> 8) & 0xFF);
    plain[2] = (unsigned char)((ts >> 16) & 0xFF);
    plain[3] = (unsigned char)((ts >> 24) & 0xFF);
    plain[4] = 0x00;
    memcpy(plain + 5, text, (size_t)text_len);
    mc_sha256(secret, MC_CHAN_SECRET, chash);
    payload[0] = chash[0];
    mc_aes128_ecb(secret, plain, payload + 3, ctlen, 1);
    memset(mac_key, 0, sizeof(mac_key));
    memcpy(mac_key, secret, MC_CHAN_SECRET);
    mc_hmac_sha256(mac_key, (int)sizeof(mac_key), payload + 3, ctlen, mac);
    payload[1] = mac[0];
    payload[2] = mac[1];
    if (scoped) {
        int code = mc_transport_code(scope_key, 0x05, payload, payload_len);
        out[0] = (unsigned char)((0x05 << 2) | 0x00);   /* GRP_TXT, transport flood */
        out[1] = (unsigned char)(code & 0xFF);
        out[2] = (unsigned char)((code >> 8) & 0xFF);
        out[3] = 0;
        out[4] = 0;
        out[5] = path_len;                              /* 0 hops, configured hash width */
        memcpy(out + 6, payload, (size_t)payload_len);
    } else {
        out[0] = (unsigned char)((0x05 << 2) | 0x01);   /* GRP_TXT, flood */
        out[1] = path_len;                              /* 0 hops, configured hash width */
        memcpy(out + 2, payload, (size_t)payload_len);
    }
    memset(plain, 0, sizeof(plain));
    return total;
}

int mc_chan_packet(unsigned char *out, int cap, const unsigned char secret[MC_CHAN_SECRET],
                   unsigned int ts, const unsigned char *text, int text_len)
{
    return mc_chan_packet_scoped(out, cap, secret, ts, text, text_len, NULL, 2);
}

int mc_chan_open(const unsigned char secret[MC_CHAN_SECRET], const unsigned char *payload,
                 int len, unsigned int *ts, int *txt_type, char *text, int cap)
{
    unsigned char plain[512], chash[32], mac[32], key[32];
    int ctlen, tlen, i;
    if (!secret || !payload || len < 3 + 16) return 0;
    ctlen = len - 3;
    if ((ctlen % 16) != 0 || ctlen > (int)sizeof(plain)) return 0;
    mc_sha256(secret, MC_CHAN_SECRET, chash);
    if (payload[0] != chash[0]) return 0;
    memset(key, 0, sizeof(key));
    memcpy(key, secret, MC_CHAN_SECRET);
    mc_hmac_sha256(key, (int)sizeof(key), payload + 3, ctlen, mac);
    if (payload[1] != mac[0] || payload[2] != mac[1]) return 0;
    mc_aes128_ecb(secret, payload + 3, plain, ctlen, 0);
    if (ts) *ts = (unsigned int)plain[0] | ((unsigned int)plain[1] << 8) |
                  ((unsigned int)plain[2] << 16) | ((unsigned int)plain[3] << 24);
    if (txt_type) *txt_type = (int)((plain[4] >> 2) & 0x0F);
    tlen = ctlen - 5;
    while (tlen > 0 && plain[5 + tlen - 1] == 0) tlen--;
    if (tlen <= 0) return 0;
    if (text && cap > 0) {
        int n = (tlen < cap - 1) ? tlen : cap - 1;
        for (i = 0; i < n; i++) text[i] = (char)plain[5 + i];
        text[n] = 0;
    }
    memset(plain, 0, sizeof(plain));
    return tlen;
}

int mc_ack_packet_scope(unsigned char *out, int cap, const unsigned char ack[6],
                        int flood, int hops, int width, const unsigned char *path,
                        const unsigned char scope_key[16], int hash_bytes)
{
    int pb;
    if (!out || !ack) return -1;
    if (flood) {
        unsigned char path_len;
        if (hash_bytes < 1 || hash_bytes > 3) return -1;
        path_len = (unsigned char)((hash_bytes - 1) << 6);   /* 0 hops, configured width */
        if (mc_scope_nonzero(scope_key)) {
            int code = mc_transport_code(scope_key, 0x03, ack, 6);
            if (cap < 12) return -1;
            out[0] = (unsigned char)((0x03 << 2) | 0x00);  /* payload ACK, transport flood */
            out[1] = (unsigned char)(code & 0xFF);
            out[2] = (unsigned char)((code >> 8) & 0xFF);
            out[3] = 0;
            out[4] = 0;
            out[5] = path_len;
            memcpy(out + 6, ack, 6);
            return 12;
        }
        if (cap < 8) return -1;
        out[0] = (unsigned char)((0x03 << 2) | 0x01);   /* payload ACK, flood */
        out[1] = path_len;
        memcpy(out + 2, ack, 6);
        return 8;
    }
    if (hops < 0 || hops > 63) return -1;
    if (width < 1 || width > 4) return -1;
    pb = hops * width;
    if (pb > MC_PATH_MAX) return -1;
    if (pb > 0 && !path) return -1;
    if (cap < 2 + pb + 6) return -1;
    out[0] = (unsigned char)((0x03 << 2) | 0x02);       /* payload ACK, direct */
    out[1] = (unsigned char)(((width - 1) << 6) | (hops & 0x3F));
    if (pb > 0) memcpy(out + 2, path, (size_t)pb);
    memcpy(out + 2 + pb, ack, 6);
    return 2 + pb + 6;
}

int mc_ack_packet(unsigned char *out, int cap, const unsigned char ack[6],
                  int flood, int hops, int width, const unsigned char *path)
{
    return mc_ack_packet_scope(out, cap, ack, flood, hops, width, path, NULL, 2);
}
