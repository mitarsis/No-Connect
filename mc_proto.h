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

/* ---------- crypto for the optional hub identity layer ----------
   Everything here is plain C without Win32 so it can be checked in proto_test.exe.
   Used only when the hub is explicitly asked to hold a node key in RAM; the ordinary
   companion path never touches these functions. */

void mc_sha256(const unsigned char *data, int len, unsigned char out[32]);
void mc_hmac_sha256(const unsigned char *key, int keylen,
                    const unsigned char *msg, int mlen, unsigned char out[32]);
/* AES-128 ECB over whole blocks (len must be a multiple of 16); in and out may alias. */
void mc_aes128_ecb(const unsigned char key[16], const unsigned char *in,
                   unsigned char *out, int len, int encrypt);
/* The 64-byte expanded MeshCore identity key (clamped Ed25519 scalar + nonce prefix). */
int mc_dm_key_valid(const unsigned char expanded_priv[64]);
/* X25519 shared secret as MeshCore computes it: scalar is the first 32 bytes of the
   expanded key, peer is an Ed25519 public key (y -> Montgomery u). Returns 1 on success. */
int mc_dm_shared(const unsigned char scalar_in[32], const unsigned char peer_pub[32],
                 unsigned char out[32]);
/* MeshCore direct payload: [2-byte HMAC-SHA256 prefix][AES-128-ECB, zero padded].
   mc_dm_seal returns the sealed length (2 + padded blocks) or -1; mc_dm_open returns the
   padded plaintext length or 0 when the MAC or the layout is wrong. */
int mc_dm_seal(const unsigned char secret[32], const unsigned char *plain, int len,
               unsigned char *out, int cap);
int mc_dm_open(const unsigned char secret[32], const unsigned char *enc, int len,
               unsigned char *out, int cap);

/* Early ACK for a recovered direct message (optional hub layer, phase 2).
   mc_dm_ack_hash builds the 6 ACK bytes as BaseChatMesh::onPeerDataRecv does:
   first 4 bytes of SHA-256(plain[0..5+text_len] || sender_pub), the extended
   attempt byte that follows the text's NUL when the block has it, and one
   random byte so repeated ACKs hash differently. Returns 6 or 0 on bad args.
   mc_ack_packet wraps ACK bytes into a raw OTA packet: flood (route type 0x01,
   path byte = 0 hops with hash_bytes 1..3, 2 bytes = 0x40) or direct (route type 0x02,
   packed width/hops, route bytes);
   returns the packet length or -1 when the arguments do not fit. */
int mc_dm_ack_hash(const unsigned char *plain, int plain_len, int text_len,
                   const unsigned char sender_pub[MC_PUBKEY_LEN],
                   unsigned char random_byte, unsigned char out[6]);
int mc_ack_packet(unsigned char *out, int cap, const unsigned char ack[6],
                  int flood, int hops, int width, const unsigned char *path);

/* Optional hub channel send: wrap a channel text into a raw GRP_TXT flood packet with
   hash_bytes (1..3) path hashes (route type 0x01, path byte ((hash_bytes-1)<<6), 0 hops)
   and the channel PSK from CHANNEL_INFO: [ts LE][type 0][text] zero-padded,
   AES-128-ECB, 2-byte HMAC-SHA256 keyed by secret + 16 zero bytes, payload
   [sha256(secret)[0]][MAC][ciphertext]. */
int mc_chan_packet(unsigned char *out, int cap, const unsigned char secret[MC_CHAN_SECRET],
                   unsigned int ts, const unsigned char *text, int text_len);

/* Open a raw GRP_TXT payload as received in the RX log: [chash][MAC2][AES-128-ECB
   ciphertext]; plaintext is [ts LE32][type byte][text, zero padded]. Returns the text
   length or 0 when the key, channel hash, MAC or layout does not fit. */
int mc_chan_open(const unsigned char secret[MC_CHAN_SECRET], const unsigned char *payload,
                 int len, unsigned int *ts, int *txt_type, char *text, int cap);

/* Scoped flood (region transport codes, MeshCore TransportKey::calcTransportCode): first
   2 bytes (little-endian) of HMAC-SHA256(scope key 16 bytes, payload type byte || payload),
   never 0000/FFFF. A non-zero scope_key switches flood builders to route type 0x00
   (transport flood): [header][code LE16][0000][path byte][payload]. */
int mc_transport_code(const unsigned char scope_key[16], int payload_type,
                      const unsigned char *payload, int payload_len);
int mc_chan_packet_scoped(unsigned char *out, int cap, const unsigned char secret[MC_CHAN_SECRET],
                          unsigned int ts, const unsigned char *text, int text_len,
                          const unsigned char scope_key[16], int hash_bytes);
int mc_ack_packet_scope(unsigned char *out, int cap, const unsigned char ack[6],
                        int flood, int hops, int width, const unsigned char *path,
                        const unsigned char scope_key[16], int hash_bytes);

#endif /* MC_PROTO_H */
