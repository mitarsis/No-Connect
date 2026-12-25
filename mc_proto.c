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
