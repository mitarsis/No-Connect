/*
 * mc_proto.h - the MeshCore companion wire format, with no Win32 and no UI.
 *
 * Extracted from noconnect.c so the encoding and the field offsets can be tested on
 * their own (proto_test.exe). The numbers below are the contract with the firmware and
 * with the upstream clients (zjs81/meshcore-open, lib/connector/meshcore_protocol.dart):
 * a frame body is at most 172 bytes, the node may answer with up to 176, the text of one
 * message is at most 160 bytes, a name 32, a path hash 1..4 bytes and a path at most 64.
 *
 * ASCII only, like the client.
 */
#ifndef MC_PROTO_H
#define MC_PROTO_H

#define MC_TX_MARKER        0x3C    /* host -> node */
#define MC_RX_MARKER        0x3E    /* node -> host */
#define MC_FRAME_HDR        3
#define MC_TX_MAX           172     /* body bytes; the firmware's MAX_FRAME_SIZE is 176 with header */
#define MC_RX_MAX           176
#define MC_PROTO_VER        4

#define MC_PUBKEY_LEN       32
#define MC_SIG_LEN          64
#define MC_NAME_LEN         32
#define MC_PATH_MAX         64
#define MC_PATH_HASH_MAX    3       /* the byte is 2 bits: hash size - 1 */
#define MC_TEXT_MAX         160
#define MC_CHAN_SECRET      16

/* contact record, right after the packet byte */
#define MC_CONTACT_PUB_OFF      1
#define MC_CONTACT_TYPE_OFF     33
#define MC_CONTACT_NAME_OFF     100
#define MC_CONTACT_PATHLEN_OFF  35
#define MC_CONTACT_PATH_OFF     36
#define MC_CONTACT_ADV_OFF      132
#define MC_CONTACT_LAT_OFF      136
#define MC_CONTACT_LON_OFF      140
#define MC_CONTACT_MIN          132     /* name ends at 131: shorter is a broken frame */
#define MC_CHANNEL_MIN          50      /* index + 32 name + 16 secret */
#define MC_CMD_ADD_UPDATE_CONTACT 0x09

/* pack a frame: marker + length (LE) + body. Returns the bytes written, -1 if the body is
   over the limit, -2 if the output buffer is too small. */
int mc_frame_wrap(const unsigned char *body, int len, unsigned char *out, int cap);

/* is this a plausible header from the node? */
int mc_frame_check(unsigned char marker, int len);

/* The path_length byte is not a byte count: bits 0..5 are the hop count, bits 6..7 are the
   hash size - 1. 0xFF means "direct" in a frame, "route unknown" in a contact. */
int mc_path_hops(int path_len);
int mc_path_bytes(int path_len);
int mc_path_pack(int hops, int hash_bytes);

/* how many bytes of s fit in max_bytes without cutting a UTF-8 character */
int mc_text_fit(const char *s, int max_bytes);

typedef struct {
    unsigned char pub[MC_PUBKEY_LEN];
    int           type;
    char          name[MC_NAME_LEN + 1];
    unsigned int  adv;
    int           lat, lon;
    int           path_len;
    int           path_bytes;
    unsigned char path[MC_PATH_MAX];
    int           has_adv;      /* the frame carried the timestamp (contact list only) */
    int           has_pos;      /* the frame carried lat/lon */
} mc_contact_t;

/* Why a record was refused. Kept as numbers so the caller can log a reason and count it. */
#define MC_CONTACT_OK          0
#define MC_CONTACT_SHORT       1    /* shorter than MC_CONTACT_MIN */
#define MC_CONTACT_BAD_MARK    2    /* not a 0x03 list record / 0x8A advert */
#define MC_CONTACT_BAD_TYPE    3    /* type outside 1..4 (chat, repeater, room, sensor) */
#define MC_CONTACT_BAD_PUB     4    /* all-zero public key */
#define MC_CONTACT_BAD_NAME    5    /* control bytes or invalid UTF-8 in the name */
#define MC_CONTACT_BAD_PATH    6    /* route needs more than MC_PATH_MAX bytes */

/* Structural check: 0 when the record matches the wire layout, else one of MC_CONTACT_*. */
int mc_contact_check(const unsigned char *p, int n, int from_list);
const char *mc_contact_reason(int why);

/* Parse a CONTACT / NEW_ADVERT record. from_list = the packet is the contact-list record
   (0x03), which is the only one whose tail is trusted. Returns 1 parsed, 0 too short or
   structurally implausible (mc_contact_check names the reason). */
int mc_contact_parse(const unsigned char *p, int n, int from_list, mc_contact_t *out);

/* build the 0x09 frame that rewrites a record with one flag changed (see mc_proto.c) */
int mc_contact_update_frame(unsigned char *out, int cap, const mc_contact_t *rec, int flags);

typedef struct {
    int           index;
    char          name[MC_NAME_LEN + 1];
    unsigned char secret[MC_CHAN_SECRET];
} mc_channel_t;

#define MC_CHAN_OK             0
#define MC_CHAN_SHORT          1    /* shorter than MC_CHANNEL_MIN */
#define MC_CHAN_BAD_MARK       2    /* not a 0x12 channel record */
#define MC_CHAN_BAD_NAME       3    /* control bytes or invalid UTF-8 in the name */

int mc_channel_check(const unsigned char *p, int n);
const char *mc_channel_reason(int why);
int mc_channel_parse(const unsigned char *p, int n, mc_channel_t *out);

#endif /* MC_PROTO_H */
