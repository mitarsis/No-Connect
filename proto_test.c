/*
 * proto_test.c - checks for mc_proto.c, no radio and no GUI involved.
 *
 * Build: dev\harness\build-proto-test.bat   (or cl proto_test.c mc_proto.c)
 * Run:   proto_test.exe  ->  "checks=N fails=0"
 *
 * Every check prints nothing on success; a failure prints the file, line and expression.
 * ASCII only.
 */
#include <stdio.h>
#include <string.h>

#include "mc_proto.h"

static int g_checks;
static int g_fails;

#define CHECK(cond) \
    do { \
        g_checks++; \
        if (!(cond)) { \
            g_fails++; \
            printf("FAIL %d: %s\n", __LINE__, #cond); \
        } \
    } while (0)

#define CHECK_EQ(a, b) \
    do { \
        long va_ = (long)(a), vb_ = (long)(b); \
        g_checks++; \
        if (va_ != vb_) { \
            g_fails++; \
            printf("FAIL %d: %s == %s (%ld vs %ld)\n", __LINE__, #a, #b, va_, vb_); \
        } \
    } while (0)

static void put32le(unsigned char *p, unsigned int v)
{
    p[0] = (unsigned char)(v & 0xFF);
    p[1] = (unsigned char)((v >> 8) & 0xFF);
    p[2] = (unsigned char)((v >> 16) & 0xFF);
    p[3] = (unsigned char)((v >> 24) & 0xFF);
}

static int hex2bin(const char *h, unsigned char *out, int cap)
{
    int n = 0, i;
    if (!h || !out) return 0;
    for (i = 0; h[i] && h[i + 1]; i += 2) {
        int a, b;
        char ca = h[i], cb = h[i + 1];
        if (ca >= '0' && ca <= '9') a = ca - '0';
        else if (ca >= 'a' && ca <= 'f') a = ca - 'a' + 10;
        else if (ca >= 'A' && ca <= 'F') a = ca - 'A' + 10;
        else return 0;
        if (cb >= '0' && cb <= '9') b = cb - '0';
        else if (cb >= 'a' && cb <= 'f') b = cb - 'a' + 10;
        else if (cb >= 'A' && cb <= 'F') b = cb - 'A' + 10;
        else return 0;
        if (n >= cap) return 0;
        out[n++] = (unsigned char)((a << 4) | b);
    }
    return h[i] ? 0 : n;
}

/* a contact-list record, 144 bytes: the layout the firmware sends for 0x03 */
static int build_contact(unsigned char *p, int n, const char *name, int type,
                         unsigned int adv, int lat, int lon, int path_len)
{
    int i;
    memset(p, 0, (size_t)n);
    p[0] = 0x03;
    for (i = 0; i < MC_PUBKEY_LEN; i++) p[1 + i] = (unsigned char)(0xA0 + i);
    p[33] = (unsigned char)type;
    p[35] = (unsigned char)path_len;
    for (i = 0; i < MC_PATH_MAX; i++) p[36 + i] = (unsigned char)(0x40 + (i % 16));
    for (i = 0; name[i] && i < MC_NAME_LEN; i++) p[100 + i] = (unsigned char)name[i];
    if (n >= 136) put32le(p + 132, adv);
    if (n >= 144) {
        put32le(p + 136, (unsigned int)lat);
        put32le(p + 140, (unsigned int)lon);
    }
    return n;
}

int main(void)
{
    unsigned char buf[512], out[512];
    mc_contact_t c;
    mc_channel_t ch;
    int i, h, b;

    /* ---------------- framing ---------------- */
    buf[0] = 0x01;
    CHECK_EQ(mc_frame_wrap(buf, 0, out, sizeof(out)), 3);
    CHECK_EQ(out[0], MC_TX_MARKER);
    CHECK_EQ(out[1], 0);
    CHECK_EQ(out[2], 0);

    CHECK_EQ(mc_frame_wrap(buf, 1, out, sizeof(out)), 4);
    CHECK_EQ(out[3], 0x01);

    memset(buf, 0x5A, sizeof(buf));
    CHECK_EQ(mc_frame_wrap(buf, MC_TX_MAX, out, sizeof(out)), MC_TX_MAX + 3);
    CHECK_EQ(out[1], (unsigned char)(MC_TX_MAX & 0xFF));
    CHECK_EQ(out[2], 0);
    CHECK_EQ(out[MC_TX_MAX + 2], 0x5A);

    CHECK_EQ(mc_frame_wrap(buf, MC_TX_MAX + 1, out, sizeof(out)), -1);
    CHECK_EQ(mc_frame_wrap(buf, -1, out, sizeof(out)), -1);
    CHECK_EQ(mc_frame_wrap(buf, 10, out, 12), -2);
    CHECK_EQ(mc_frame_wrap(buf, 10, out, 13), 13);
    CHECK_EQ(mc_frame_wrap(NULL, 0, out, sizeof(out)), 3);

    CHECK_EQ(mc_frame_check(MC_RX_MARKER, 0), 1);
    CHECK_EQ(mc_frame_check(MC_RX_MARKER, MC_RX_MAX), 1);
    CHECK_EQ(mc_frame_check(MC_RX_MARKER, MC_RX_MAX + 1), 0);
    CHECK_EQ(mc_frame_check(MC_TX_MARKER, 10), 0);
    CHECK_EQ(mc_frame_check(MC_RX_MARKER, -1), 0);

    /* ---------------- the path_length byte ---------------- */
    CHECK_EQ(mc_path_hops(0), 0);
    CHECK_EQ(mc_path_hops(3), 3);
    CHECK_EQ(mc_path_hops(0x43), 3);
    CHECK_EQ(mc_path_hops(0x83), 3);
    CHECK_EQ(mc_path_hops(0xFF), -1);
    CHECK_EQ(mc_path_hops(-1), -1);

    CHECK_EQ(mc_path_bytes(0), 0);
    CHECK_EQ(mc_path_bytes(3), 3);
    CHECK_EQ(mc_path_bytes(0x43), 6);
    CHECK_EQ(mc_path_bytes(0x83), 9);
    CHECK_EQ(mc_path_bytes(0xC3), 12);
    CHECK_EQ(mc_path_bytes(0xFF), 0);
    CHECK_EQ(mc_path_bytes(-5), 0);

    for (h = 0; h <= 0x3F; h++) {
        for (b = 1; b <= 4; b++) {
            int pl = mc_path_pack(h, b);
            if (h == 0x3F && b == 4) {
                CHECK_EQ(pl, -1);           /* would collide with the 0xFF sentinel */
                continue;
            }
            CHECK(pl >= 0);
            CHECK_EQ(mc_path_hops(pl), h);
            CHECK_EQ(mc_path_bytes(pl), h * b);
        }
    }
    CHECK_EQ(mc_path_pack(-1, 1), -1);
    CHECK_EQ(mc_path_pack(64, 1), -1);
    CHECK_EQ(mc_path_pack(3, 0), -1);
    CHECK_EQ(mc_path_pack(3, 5), -1);

    /* ---------------- UTF-8 fitting ---------------- */
    CHECK_EQ(mc_text_fit("", 10), 0);
    CHECK_EQ(mc_text_fit("abc", 10), 3);
    CHECK_EQ(mc_text_fit("abc", 2), 2);
    CHECK_EQ(mc_text_fit("abc", 0), 0);
    /* two-byte characters: 4 bytes fit, the third character would need 6 */
    CHECK_EQ(mc_text_fit("\xD0\xBF\xD1\x80\xD0\xB8", 5), 4);
    CHECK_EQ(mc_text_fit("\xD0\xBF\xD1\x80\xD0\xB8", 6), 6);
    CHECK_EQ(mc_text_fit("a\xD0\xBF", 2), 1);
    /* a four-byte character never half-fits */
    CHECK_EQ(mc_text_fit("\xF0\x9F\x98\x80", 3), 0);
    CHECK_EQ(mc_text_fit("\xF0\x9F\x98\x80", 4), 4);
    /* a broken sequence at the end of the string stops the count */
    CHECK_EQ(mc_text_fit("abc\xD0", 10), 3);

    /* ---------------- contact records ---------------- */
    build_contact(buf, 144, "TestNode", 3, 0x11223344u, 55672625, 37617300, 0x43);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK_EQ(c.pub[0], 0xA0);
    CHECK_EQ(c.pub[31], 0xBF);
    CHECK_EQ(c.type, 3);
    CHECK(strcmp(c.name, "TestNode") == 0);
    CHECK_EQ(c.has_adv, 1);
    CHECK_EQ(c.adv, 0x11223344u);
    CHECK_EQ(c.has_pos, 1);
    CHECK_EQ(c.lat, 55672625);
    CHECK_EQ(c.lon, 37617300);
    CHECK_EQ(c.path_len, 0x43);
    CHECK_EQ(c.path_bytes, 6);
    CHECK_EQ(c.path[0], 0x40);
    CHECK_EQ(c.path[5], 0x45);

    /* shorter than the name: refuse instead of reading whatever follows */
    CHECK_EQ(mc_contact_parse(buf, 131, 1, &c), 0);
    CHECK_EQ(mc_contact_parse(buf, 0, 1, &c), 0);

    /* 132: name is there, no timestamp, no position */
    build_contact(buf, 132, "Short", 1, 0x11223344u, 1, 2, 3);
    CHECK_EQ(mc_contact_parse(buf, 132, 1, &c), 1);
    CHECK(strcmp(c.name, "Short") == 0);
    CHECK_EQ(c.has_adv, 0);
    CHECK_EQ(c.has_pos, 0);

    /* 136: timestamp but still no position */
    build_contact(buf, 136, "NoPos", 2, 0x0A0B0C0Du, 1, 2, 0);
    CHECK_EQ(mc_contact_parse(buf, 136, 1, &c), 1);
    CHECK_EQ(c.has_adv, 1);
    CHECK_EQ(c.adv, 0x0A0B0C0Du);
    CHECK_EQ(c.has_pos, 0);

    /* 140: half a position is still no position */
    CHECK_EQ(mc_contact_parse(buf, 140, 1, &c), 1);
    CHECK_EQ(c.has_pos, 0);

    /* the advert push is a different layout: the tail is never trusted */
    build_contact(buf, 144, "Push", 1, 0x11223344u, 55672625, 37617300, 3);
    CHECK_EQ(mc_contact_parse(buf, 144, 0, &c), 1);
    CHECK_EQ(c.has_adv, 0);
    CHECK_EQ(c.has_pos, 0);
    CHECK_EQ(c.path_bytes, 3);

    /* negative coordinates survive the cast */
    build_contact(buf, 144, "South", 1, 1u, -55672625, -37617300, 0);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK_EQ(c.lat, -55672625);
    CHECK_EQ(c.lon, -37617300);

    /* a truncated frame is refused whole: the name field alone needs 132 bytes */
    build_contact(buf, 40, "Trunc", 1, 0x11223344u, 0, 0, 0x83);
    CHECK_EQ(mc_contact_parse(buf, 40, 1, &c), 0);

    /* a path that would need more than 64 bytes is capped, not rejected: dropping a whole
       contact because a fork took a longer route would lose a working node */
    build_contact(buf, 144, "Long", 1, 0, 0, 0, 0xBF);        /* 63 hops x 3 bytes = 189 */
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK_EQ(c.path_len, 0xBF);
    CHECK_EQ(c.path_bytes, MC_PATH_MAX);
    CHECK_EQ(c.path[MC_PATH_MAX - 1], 0x40 + ((MC_PATH_MAX - 1) % 16));

    /* a name that fills the field is terminated at 32 */
    build_contact(buf, 144, "0123456789012345678901234567890123456789", 1, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK_EQ((int)strlen(c.name), MC_NAME_LEN);

    /* structural validation: only clear garbage from a different layout is refused */
    build_contact(buf, 144, "BadType", 0, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_BAD_TYPE);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 0);
    build_contact(buf, 144, "BadType", 16, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_BAD_TYPE);
    build_contact(buf, 144, "FutureType", 5, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    build_contact(buf, 144, "FutureType", 15, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    build_contact(buf, 144, "BadMarker", 1, 0, 0, 0, 0);
    buf[0] = 0x7F;
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_BAD_MARK);
    build_contact(buf, 144, "ZeroKey", 1, 0, 0, 0, 0);
    memset(buf + 1, 0, MC_PUBKEY_LEN);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_BAD_PUB);
    /* a weird name is not a reason to drop the node: the client sanitizes it for display */
    build_contact(buf, 144, "Bad\x01Name", 1, 0, 0, 0, 0);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    build_contact(buf, 144, "BadUtf", 1, 0, 0, 0, 0);
    buf[100] = 0xC3; buf[101] = 0x28; buf[102] = 0;
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    build_contact(buf, 144, "Utf8", 1, 0, 0, 0, 0);
    memcpy(buf + 100, "\xD0\x9F\xD1\x80\xD0\xB8\xD0\xB2\xD0\xB5\xD1\x82", 12);
    CHECK_EQ(mc_contact_check(buf, 144, 1), MC_CONTACT_OK);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK(strcmp(c.name, "\xD0\x9F\xD1\x80\xD0\xB8\xD0\xB2\xD0\xB5\xD1\x82") == 0);
    CHECK(strcmp(mc_contact_reason(MC_CONTACT_BAD_TYPE), "bad type") == 0);
    CHECK(strcmp(mc_contact_reason(MC_CONTACT_BAD_MARK), "bad marker") == 0);
    CHECK_EQ(mc_contact_check(buf, 131, 1), MC_CONTACT_SHORT);
    CHECK_EQ(mc_contact_check(NULL, 144, 1), MC_CONTACT_BAD_MARK);

    /* ---------------- channels ---------------- */
    memset(buf, 0, sizeof(buf));
    buf[0] = 0x12;
    buf[1] = 7;
    memcpy(buf + 2, "general", 7);
    for (i = 0; i < MC_CHAN_SECRET; i++) buf[34 + i] = (unsigned char)(i + 1);
    CHECK_EQ(mc_channel_parse(buf, 50, &ch), 1);
    CHECK_EQ(ch.index, 7);
    CHECK(strcmp(ch.name, "general") == 0);
    CHECK_EQ(ch.secret[0], 1);
    CHECK_EQ(ch.secret[15], 16);

    CHECK_EQ(mc_channel_parse(buf, 49, &ch), 0);

    memset(buf + 2, 0, 32);
    CHECK_EQ(mc_channel_parse(buf, 50, &ch), 1);
    CHECK_EQ((int)strlen(ch.name), 0);

    memset(buf + 2, 'x', 32);
    CHECK_EQ(mc_channel_parse(buf, 50, &ch), 1);
    CHECK_EQ((int)strlen(ch.name), MC_NAME_LEN);
    CHECK_EQ(mc_channel_check(buf, 50), MC_CHAN_OK);

    /* channel validation: only the packet byte and the length are hard gates; a weird name
       is sanitized for display instead of dropping the channel */
    buf[0] = 0x11;
    CHECK_EQ(mc_channel_check(buf, 50), MC_CHAN_BAD_MARK);
    CHECK_EQ(mc_channel_parse(buf, 50, &ch), 0);
    buf[0] = 0x12;
    memset(buf + 2, 0, 32);
    buf[2] = 0x01;
    CHECK_EQ(mc_channel_check(buf, 50), MC_CHAN_OK);
    CHECK_EQ(mc_channel_parse(buf, 50, &ch), 1);
    memset(buf + 2, 0, 32);
    buf[2] = 0xC3; buf[3] = 0x28; buf[4] = 0;
    CHECK_EQ(mc_channel_check(buf, 50), MC_CHAN_OK);
    CHECK_EQ(mc_channel_check(buf, 49), MC_CHAN_SHORT);
    CHECK_EQ(mc_channel_check(NULL, 50), MC_CHAN_BAD_MARK);
    CHECK(strcmp(mc_channel_reason(MC_CHAN_BAD_MARK), "bad marker") == 0);
    CHECK(strcmp(mc_channel_reason(MC_CHAN_SHORT), "too short") == 0);

    /* ---------------- 0x09 update: one flag changed, the record kept ---------------- */
    memset(buf, 0, sizeof(buf));
    build_contact(buf, 144, "fav node", 2, 0x11223344u, -123456, 654321, 0x42);
    CHECK_EQ(mc_contact_parse(buf, 144, 1, &c), 1);
    CHECK_EQ(mc_contact_update_frame(out, sizeof(out), &c, 1), 144);
    CHECK_EQ(out[0], MC_CMD_ADD_UPDATE_CONTACT);
    CHECK_EQ(out[34], 1);                       /* the favourite bit */
    CHECK_EQ(out[35], 0x42);                    /* the same route */
    CHECK_EQ(memcmp(out + 1, c.pub, 32), 0);
    CHECK_EQ(memcmp(out + 36, c.path, c.path_bytes), 0);
    CHECK_EQ(memcmp(out + 100, "fav node", 8), 0);
    CHECK_EQ(out[132], 0x44);                   /* advert time, little-endian */
    CHECK_EQ(out[135], 0x11);
    CHECK_EQ(memcmp(out + 136, buf + 136, 8), 0);   /* the position survives */

    c.has_pos = 0;
    CHECK_EQ(mc_contact_update_frame(out, sizeof(out), &c, 0), 136);
    CHECK_EQ(out[34], 0);                       /* clearing works too */
    c.path_len = -1;
    c.path_bytes = 0;
    CHECK_EQ(mc_contact_update_frame(out, sizeof(out), &c, 1), 136);
    CHECK_EQ(out[35], 255);                     /* unknown route stays unknown */
    CHECK_EQ(mc_contact_update_frame(out, 135, &c, 1), -1);

    /* ---------------- crypto for the optional hub identity layer ---------------- */
    {
        unsigned char d[64], key[16], a[64], bhex[64];
        const unsigned char abc[3] = { 'a', 'b', 'c' };
        mc_sha256(abc, 3, d);
        CHECK_EQ(hex2bin("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", a, 32), 32);
        CHECK_EQ(memcmp(d, a, 32), 0);
        mc_hmac_sha256((const unsigned char *)"key", 3,
                       (const unsigned char *)"The quick brown fox jumps over the lazy dog", 43, d);
        CHECK_EQ(hex2bin("f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8", a, 32), 32);
        CHECK_EQ(memcmp(d, a, 32), 0);
        /* FIPS-197 AES-128 ECB vector */
        CHECK_EQ(hex2bin("000102030405060708090a0b0c0d0e0f", key, 16), 16);
        CHECK_EQ(hex2bin("00112233445566778899aabbccddeeff", a, 16), 16);
        mc_aes128_ecb(key, a, bhex, 16, 1);
        CHECK_EQ(hex2bin("69c4e0d86a7b0430d8cdb78070b4c55a", d, 16), 16);
        CHECK_EQ(memcmp(bhex, d, 16), 0);
        mc_aes128_ecb(key, bhex, a, 16, 0);
        CHECK_EQ(hex2bin("00112233445566778899aabbccddeeff", d, 16), 16);
        CHECK_EQ(memcmp(a, d, 16), 0);
        /* MeshCore direct echo vector generated from the same seed pair with Python */
        {   unsigned char prv[64], pub[32], mont[32], sec[32], plain[16], sealed[32], got[64];
            int n, k;
            CHECK_EQ(hex2bin("48e55717df9d36014ab4ebec4e364a7c5cd368afe33ded23c9ee4dab99dd926f"
                             "581a1b9131ecde9e18225f5cc81a1f68d5e74185819949dbfdcc2e636c94a726", prv, 64), 64);
            CHECK_EQ(hex2bin("3f36fb47df138cb2cb76172311a34a325b3f935092ba7e82fd747988f72ea5fa", pub, 32), 32);
            CHECK_EQ(hex2bin("aab858c8f2f65a8df78ed4e6b7c316e9277fc7797bacf88a4910f3d67fea9a4f", mont, 32), 32);
            CHECK_EQ(hex2bin("785634120068656c6c6f206563686f00", plain, 16), 16);
            CHECK_EQ(hex2bin("e7cbc9d867f403d5e630bbdd3dc03eda273f", sealed, 18), 18);
            CHECK_EQ(mc_dm_key_valid(prv), 1);
            {   unsigned char bad[64];
                for (k = 0; k < 64; k++) bad[k] = (unsigned char)k;
                CHECK_EQ(mc_dm_key_valid(bad), 0);
            }
            CHECK_EQ(mc_dm_shared(prv, pub, sec), 1);
            CHECK_EQ(memcmp(sec, mont, 32), 0);
            CHECK_EQ(mc_dm_open(sec, sealed, 18, got, 64), 16);
            CHECK_EQ(memcmp(got, plain, 16), 0);
            n = mc_dm_seal(sec, plain, 16, got, 64);
            CHECK_EQ(n, 18);
            CHECK_EQ(memcmp(got, sealed, 18), 0);
            got[0] ^= 1;
            CHECK_EQ(mc_dm_open(sec, got, 18, got, 64), 0);
        }
        /* early ACK bytes: SHA-256 over timestamp/flags/text + sender pub, 4 bytes,
           then the extended attempt byte (0 when the block has none) and a random byte */
        {   unsigned char plain[16], pub[32], ack[6], pkt[80], exp[80];
            int n2;
            for (n2 = 0; n2 < 32; n2++) pub[n2] = 0x22;
            CHECK_EQ(hex2bin("785634120068656c6c6f206563686f00", plain, 16), 16);
            CHECK_EQ(mc_dm_ack_hash(plain, 16, 10, pub, 0x5A, ack), 6);
            CHECK_EQ(hex2bin("9de46a14005a", exp, 6), 6);
            CHECK_EQ(memcmp(ack, exp, 6), 0);
            CHECK_EQ(hex2bin("7856341200686900ab00000000000000", plain, 16), 16);
            CHECK_EQ(mc_dm_ack_hash(plain, 16, 2, pub, 0xC3, ack), 6);
            CHECK_EQ(hex2bin("a9136678abc3", exp, 6), 6);
            CHECK_EQ(memcmp(ack, exp, 6), 0);
            CHECK_EQ(mc_dm_ack_hash(plain, 5, 2, pub, 0, ack), 0);       /* too short */
            CHECK_EQ(mc_dm_ack_hash(NULL, 16, 2, pub, 0, ack), 0);
            /* packet builders: flood (2-byte path hashes, path byte 0x40), direct 0 hops,
               direct 2 hops with 2-byte hashes */
            CHECK_EQ(hex2bin("010203040506", ack, 6), 6);
            n2 = mc_ack_packet(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL);
            CHECK_EQ(n2, 8);
            CHECK_EQ(hex2bin("0d40010203040506", exp, 8), 8);
            CHECK_EQ(memcmp(pkt, exp, 8), 0);
            n2 = mc_ack_packet(pkt, (int)sizeof(pkt), ack, 0, 0, 1, NULL);
            CHECK_EQ(n2, 8);
            CHECK_EQ(hex2bin("0e00010203040506", exp, 8), 8);
            CHECK_EQ(memcmp(pkt, exp, 8), 0);
            CHECK_EQ(hex2bin("c1c2c3c4", exp, 4), 4);
            n2 = mc_ack_packet(pkt, (int)sizeof(pkt), ack, 0, 2, 2, exp);
            CHECK_EQ(n2, 12);
            CHECK_EQ(hex2bin("0e42c1c2c3c4010203040506", exp, 12), 12);
            CHECK_EQ(memcmp(pkt, exp, 12), 0);
            CHECK_EQ(mc_ack_packet(pkt, 7, ack, 1, 0, 1, NULL), -1);
            CHECK_EQ(mc_ack_packet(pkt, (int)sizeof(pkt), ack, 0, 64, 1, exp), -1);
            CHECK_EQ(mc_ack_packet(pkt, (int)sizeof(pkt), ack, 0, 2, 1, NULL), -1);
            CHECK_EQ(mc_ack_packet(pkt, (int)sizeof(pkt), ack, 0, 0, 5, NULL), -1);
        }
        /* channel GRP_TXT packet: vector is the real #connections Ping of 27.12.2026
           (psk = sha256("#connections")[:16], ts 1798403806, text "Node_B: Ping") */
        {   unsigned char sec[16], pkt[80], exp[80];
            unsigned int ots = 0;
            int n3, ott = -1;
            char otext[64];
            CHECK_EQ(hex2bin("ca178cb1014cba4a542bf1ec834fd404", sec, 16), 16);
            n3 = mc_chan_packet(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                (const unsigned char *)"Node_B: Ping", 12);
            CHECK_EQ(n3, 37);
            CHECK_EQ(hex2bin("15401f07fbd90c655384f6efcaa1eb892275d16f50cd5868e836f58ddfcedf81fbdade84c0", exp, 37), 37);
            CHECK_EQ(memcmp(pkt, exp, 37), 0);
            CHECK_EQ(mc_chan_packet(pkt, 20, sec, 1u, (const unsigned char *)"x", 1), -1);
            CHECK_EQ(mc_chan_packet(pkt, (int)sizeof(pkt), sec, 1u, (const unsigned char *)"x", 0), -1);
            CHECK_EQ(mc_chan_packet(NULL, 80, sec, 1u, (const unsigned char *)"x", 1), -1);
            /* opening the raw GRP_TXT payload (after the header and path length byte):
               chash, MAC2 and AES-ECB give back ts, type and text; a wrong key, a flipped
               MAC bit or a short payload must be refused */
            memset(otext, 0, sizeof(otext));
            CHECK_EQ(mc_chan_open(sec, exp + 2, 35, &ots, &ott, otext, (int)sizeof(otext)), 12);
            CHECK_EQ(ots, 1798403806u);
            CHECK_EQ(ott, 0);
            CHECK(strcmp(otext, "Node_B: Ping") == 0);
            {   unsigned char bad[16], copy[37];
                memcpy(bad, sec, 16); bad[0] ^= 0x01;
                CHECK_EQ(mc_chan_open(bad, exp + 2, 35, &ots, &ott, otext, (int)sizeof(otext)), 0);
                memcpy(copy, exp + 2, 35); copy[4] ^= 0x80;
                CHECK_EQ(mc_chan_open(sec, copy, 35, &ots, &ott, otext, (int)sizeof(otext)), 0);
                CHECK_EQ(mc_chan_open(sec, exp + 2, 18, &ots, &ott, otext, (int)sizeof(otext)), 0);
                CHECK_EQ(mc_chan_open(sec, exp + 2, 36, &ots, &ott, otext, (int)sizeof(otext)), 0);
                CHECK_EQ(mc_chan_open(sec, NULL, 35, &ots, &ott, otext, (int)sizeof(otext)), 0);
            }
        }
        /* scoped flood (region "mow", key = sha256("#mow")[:16]):
           transport code = HMAC-SHA256(key, payload type || payload)[0:2] LE, never 0/FFFF;
           packet = [0x14][code LE16][0000][0x40][payload] */
        {   unsigned char sec[16], scope[16], zero[16], pkt[96], exp[96], ack[6];
            int n4;
            CHECK_EQ(hex2bin("ca178cb1014cba4a542bf1ec834fd404", sec, 16), 16);
            CHECK_EQ(hex2bin("f8392e7a4eac7804d2f1a73df53cf5c6", scope, 16), 16);
            memset(zero, 0, sizeof(zero));
            CHECK_EQ(hex2bin("1f07fbd90c655384f6efcaa1eb892275d16f50cd5868e836f58ddfcedf81fbdade84c0", exp + 16, 35), 35);
            CHECK_EQ(mc_transport_code(scope, 0x05, exp + 16, 35), 0x3df5);
            n4 = mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                       (const unsigned char *)"Node_B: Ping", 12, scope, 2);
            CHECK_EQ(n4, 41);
            CHECK_EQ(hex2bin("14f53d0000401f07fbd90c655384f6efcaa1eb892275d16f50cd5868e836f58ddfcedf81fbdade84c0", exp, 41), 41);
            CHECK_EQ(memcmp(pkt, exp, 41), 0);
            n4 = mc_chan_packet_scoped(pkt, 40, sec, 1798403806u,
                                       (const unsigned char *)"Node_B: Ping", 12, scope, 2);
            CHECK_EQ(n4, -1);
            n4 = mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                       (const unsigned char *)"Node_B: Ping", 12, zero, 2);
            CHECK_EQ(n4, 37);
            /* path hash width comes from the transmitter's DEVICE_INFO: 1 byte = 0x00,
               3 bytes = 0x80 instead of the old hardcoded 0x40 */
            CHECK_EQ(mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                           (const unsigned char *)"Node_B: Ping", 12, zero, 1), 37);
            CHECK_EQ(pkt[0], 0x15);
            CHECK_EQ(pkt[1], 0x00);
            CHECK_EQ(mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                           (const unsigned char *)"Node_B: Ping", 12, zero, 3), 37);
            CHECK_EQ(pkt[0], 0x15);
            CHECK_EQ(pkt[1], 0x80);
            CHECK_EQ(mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                           (const unsigned char *)"Node_B: Ping", 12, scope, 1), 41);
            CHECK_EQ(pkt[0], 0x14);
            CHECK_EQ(pkt[5], 0x00);
            CHECK_EQ(mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                           (const unsigned char *)"Node_B: Ping", 12, scope, 0), -1);
            CHECK_EQ(mc_chan_packet_scoped(pkt, (int)sizeof(pkt), sec, 1798403806u,
                                           (const unsigned char *)"Node_B: Ping", 12, zero, 4), -1);
            CHECK_EQ(hex2bin("010203040506", ack, 6), 6);
            CHECK_EQ(mc_transport_code(scope, 0x03, ack, 6), 0x02b9);
            n4 = mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL, scope, 2);
            CHECK_EQ(n4, 12);
            CHECK_EQ(hex2bin("0cb902000040010203040506", exp, 12), 12);
            CHECK_EQ(memcmp(pkt, exp, 12), 0);
            CHECK_EQ(mc_ack_packet_scope(pkt, 11, ack, 1, 0, 1, NULL, scope, 2), -1);
            CHECK_EQ(mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL, zero, 2), 8);
            CHECK_EQ(mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL, zero, 1), 8);
            CHECK_EQ(pkt[1], 0x00);
            CHECK_EQ(mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL, zero, 3), 8);
            CHECK_EQ(pkt[1], 0x80);
            CHECK_EQ(mc_ack_packet_scope(pkt, (int)sizeof(pkt), ack, 1, 0, 1, NULL, zero, 0), -1);
            CHECK_EQ(mc_transport_code(NULL, 0x03, ack, 6), 0);
        }
    }

    printf("checks=%d fails=%d\n", g_checks, g_fails);
    return g_fails ? 1 : 0;
}
