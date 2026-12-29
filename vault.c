/* vault.c - encrypted local storage for identity + ini secrets (Win7-safe, CNG + DPAPI). */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wincrypt.h>
#include <bcrypt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vault.h"

#ifdef _MSC_VER
#pragma comment(lib, "bcrypt.lib")
#pragma comment(lib, "crypt32.lib")
#endif

#define VAULT_MAX_SLOTS   4
#define VAULT_MAX_SECRETS 256
#define VAULT_KEY_MAX     96
#define VAULT_VAL_MAX     1280
#define VAULT_FILE_MAX    (1024 * 1024)
#define VAULT_SLOT_DPAPI  1
#define VAULT_SLOT_PW     2
#define VAULT_PW_ITER     200000u
#define VAULT_PW_SLOT_LEN (4 + 16 + 16 + 48 + 32)

typedef struct {
    char key[VAULT_KEY_MAX];
    char val[VAULT_VAL_MAX];
    int  used;
} vsec_t;

typedef struct {
    unsigned int type;
    unsigned int iter;
    unsigned char salt[16];
    unsigned char iv[16];
    unsigned char ct[48];
    unsigned char tag[32];
    unsigned char *dpapi;
    unsigned int dpapi_len;
} vslot_t;

static vslot_t g_slots[VAULT_MAX_SLOTS];
static int g_nslots = 0;
static int g_present = 0;
static int g_corrupt = 0;
static int g_unlocked = 0;
static unsigned char g_dek[32];
static unsigned char g_payload[VAULT_FILE_MAX];
static unsigned int g_payload_len = 0;
static unsigned char g_ident[64];
static int g_ident_len = 0;
static vsec_t g_sec[VAULT_MAX_SECRETS];

static const unsigned char VAULT_ENTROPY[] = "NoConnectVaultV1";

static void put32(unsigned char *p, unsigned int v)
{
    p[0] = (unsigned char)(v & 0xFF);
    p[1] = (unsigned char)((v >> 8) & 0xFF);
    p[2] = (unsigned char)((v >> 16) & 0xFF);
    p[3] = (unsigned char)((v >> 24) & 0xFF);
}

static unsigned int rd32(const unsigned char *p)
{
    return (unsigned int)p[0] | ((unsigned int)p[1] << 8) |
           ((unsigned int)p[2] << 16) | ((unsigned int)p[3] << 24);
}

static void vault_path(WCHAR *out, int cap)
{
    WCHAR exe[MAX_PATH];
    DWORD n = GetModuleFileNameW(NULL, exe, MAX_PATH);
    WCHAR *sl;
    if (n == 0 || n >= MAX_PATH) exe[0] = 0;
    exe[MAX_PATH - 1] = 0;
    sl = wcsrchr(exe, L'\\');
    if (sl) sl[1] = 0; else exe[0] = 0;
    swprintf(out, (size_t)cap, L"%snoconnect-vault.dat", exe);
    out[cap - 1] = 0;
}

static int ct_equal(const unsigned char *a, const unsigned char *b, int n)
{
    unsigned char d = 0;
    int i;
    for (i = 0; i < n; i++) d |= (unsigned char)(a[i] ^ b[i]);
    return d == 0;
}

static int rand_bytes(unsigned char *buf, int n)
{
    return BCryptGenRandom(NULL, buf, (ULONG)n, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0;
}

typedef struct {
    BCRYPT_ALG_HANDLE alg;
    BCRYPT_HASH_HANDLE h;
    int ok;
} hmac_ctx;

static int hmac_begin(hmac_ctx *c, const unsigned char *key, int keylen)
{
    c->alg = NULL;
    c->h = NULL;
    c->ok = 0;
    if (BCryptOpenAlgorithmProvider(&c->alg, BCRYPT_SHA256_ALGORITHM, NULL,
                                   BCRYPT_ALG_HANDLE_HMAC_FLAG) != 0) return 0;
    if (BCryptCreateHash(c->alg, &c->h, NULL, 0, (PUCHAR)key, (ULONG)keylen, 0) != 0) {
        BCryptCloseAlgorithmProvider(c->alg, 0);
        c->alg = NULL;
        return 0;
    }
    c->ok = 1;
    return 1;
}

static void hmac_data(hmac_ctx *c, const unsigned char *data, int len)
{
    if (c->ok && data && len > 0)
        if (BCryptHashData(c->h, (PUCHAR)data, (ULONG)len, 0) != 0) c->ok = 0;
}

/* finish and release the hash handle */
static int hmac_finish(hmac_ctx *c, unsigned char out[32])
{
    int ok = c->ok;
    if (c->ok) {
        if (BCryptFinishHash(c->h, out, 32, 0) != 0) ok = 0;
    }
    if (c->h) BCryptDestroyHash(c->h);
    if (c->alg) BCryptCloseAlgorithmProvider(c->alg, 0);
    c->h = NULL;
    c->alg = NULL;
    c->ok = 0;
    return ok ? 1 : 0;
}

static int hmac_one(const unsigned char *key, int keylen,
                    const unsigned char *d1, int l1, unsigned char out[32])
{
    hmac_ctx c;
    if (!hmac_begin(&c, key, keylen)) return 0;
    hmac_data(&c, d1, l1);
    return hmac_finish(&c, out);
}

static int aes_crypt(int encrypt, const unsigned char key[32], const unsigned char iv_in[16],
                     const unsigned char *in, int inlen, unsigned char *out, int outcap)
{
    BCRYPT_ALG_HANDLE alg = NULL;
    BCRYPT_KEY_HANDLE kh = NULL;
    unsigned char *obj = NULL;
    unsigned char iv[16];
    DWORD objlen = 0, res = 0, got = 0;
    int ok = 0;
    if (inlen <= 0 || !in || !out || outcap < inlen + 16) return -1;
    if (BCryptOpenAlgorithmProvider(&alg, BCRYPT_AES_ALGORITHM, NULL, 0) != 0) goto done;
    if (BCryptSetProperty(alg, BCRYPT_CHAINING_MODE, (PUCHAR)BCRYPT_CHAIN_MODE_CBC,
                          (ULONG)sizeof(BCRYPT_CHAIN_MODE_CBC), 0) != 0) goto done;
    if (BCryptGetProperty(alg, BCRYPT_OBJECT_LENGTH, (PUCHAR)&objlen,
                          (ULONG)sizeof(objlen), &res, 0) != 0 || objlen == 0) goto done;
    obj = (unsigned char *)malloc(objlen);
    if (!obj) goto done;
    if (BCryptGenerateSymmetricKey(alg, &kh, obj, objlen, (PUCHAR)key, 32, 0) != 0) goto done;
    memcpy(iv, iv_in, 16);
    if (encrypt) {
        if (BCryptEncrypt(kh, (PUCHAR)in, (ULONG)inlen, NULL, iv, 16,
                          out, (ULONG)outcap, &got, BCRYPT_BLOCK_PADDING) == 0)
            ok = (int)got;
    } else {
        if (BCryptDecrypt(kh, (PUCHAR)in, (ULONG)inlen, NULL, iv, 16,
                          out, (ULONG)outcap, &got, BCRYPT_BLOCK_PADDING) == 0)
            ok = (int)got;
    }
done:
    if (kh) BCryptDestroyKey(kh);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    SecureZeroMemory(iv, sizeof(iv));
    free(obj);
    return ok > 0 ? ok : -1;
}

static int payload_keys(const unsigned char dek[32], unsigned char enc[32], unsigned char mac[32])
{
    static const unsigned char l1[] = "ncv1-enc";
    static const unsigned char l2[] = "ncv1-mac";
    return hmac_one(dek, 32, l1, (int)(sizeof(l1) - 1), enc) &&
           hmac_one(dek, 32, l2, (int)(sizeof(l2) - 1), mac);
}

static int payload_mac(const unsigned char mac_key[32], unsigned int version,
                       const unsigned char *iv, const unsigned char *ct, int ctlen,
                       unsigned char out[32])
{
    unsigned char hdr[8];
    hmac_ctx c;
    memcpy(hdr, "NCV1", 4);
    put32(hdr + 4, version);
    if (!hmac_begin(&c, mac_key, 32)) return 0;
    hmac_data(&c, hdr, 8);
    hmac_data(&c, iv, 16);
    hmac_data(&c, ct, ctlen);
    return hmac_finish(&c, out);
}

static int decrypt_payload(const unsigned char dek[32], const unsigned char *payload,
                           unsigned int plen)
{
    unsigned char enc[32], mac[32], tag[32], calc[32];
    unsigned char *pt = NULL;
    int ctlen, ptlen, ok = 0;
    unsigned int idlen, cnt, i, pos;
    const unsigned char *iv, *ct;

    if (!payload || plen < 16 + 16 + 32) return 0;
    ctlen = (int)(plen - 16 - 32);
    if (ctlen <= 0 || (ctlen & 15) != 0) return 0;
    iv = payload;
    ct = payload + 16;
    memcpy(tag, ct + ctlen, 32);
    if (!payload_keys(dek, enc, mac)) return 0;
    if (!payload_mac(mac, 1, iv, ct, ctlen, calc)) return 0;
    if (!ct_equal(calc, tag, 32)) return 0;
    pt = (unsigned char *)malloc((size_t)ctlen + 16);
    if (!pt) return 0;
    ptlen = aes_crypt(0, enc, iv, ct, ctlen, pt, ctlen + 16);
    if (ptlen < 12) goto done;
    pos = 0;
    idlen = rd32(pt + pos); pos += 4;
    if (idlen > 64 || pos + idlen + 4 > (unsigned int)ptlen) goto done;
    memset(g_ident, 0, sizeof(g_ident));
    g_ident_len = (int)idlen;
    if (idlen) memcpy(g_ident, pt + pos, idlen);
    pos += idlen;
    cnt = rd32(pt + pos); pos += 4;
    if (cnt > VAULT_MAX_SECRETS) goto done;
    memset(g_sec, 0, sizeof(g_sec));
    for (i = 0; i < cnt; i++) {
        unsigned int kl, vl;
        if (pos + 8 > (unsigned int)ptlen) goto done;
        kl = rd32(pt + pos); pos += 4;
        if (kl == 0 || kl >= VAULT_KEY_MAX || pos + kl + 4 > (unsigned int)ptlen) goto done;
        memcpy(g_sec[i].key, pt + pos, kl);
        g_sec[i].key[kl] = 0;
        pos += kl;
        vl = rd32(pt + pos); pos += 4;
        if (vl >= VAULT_VAL_MAX || pos + vl > (unsigned int)ptlen) goto done;
        memcpy(g_sec[i].val, pt + pos, vl);
        g_sec[i].val[vl] = 0;
        g_sec[i].used = 1;
        pos += vl;
    }
    ok = 1;
done:
    if (pt) {
        if (ptlen > 0) SecureZeroMemory(pt, (size_t)ptlen);
        free(pt);
    }
    SecureZeroMemory(enc, sizeof(enc));
    SecureZeroMemory(mac, sizeof(mac));
    return ok;
}

static int try_dek(const unsigned char dek[32])
{
    if (!g_payload_len) return 0;
    if (!decrypt_payload(dek, g_payload, g_payload_len)) return 0;
    memcpy(g_dek, dek, 32);
    g_unlocked = 1;
    return 1;
}

static int slot_pw_mac(const unsigned char mac_key[32], const vslot_t *s, unsigned char out[32])
{
    unsigned char head[20];
    hmac_ctx c;
    put32(head, s->iter);
    memcpy(head + 4, s->salt, 16);
    if (!hmac_begin(&c, mac_key, 32)) return 0;
    hmac_data(&c, head, 20);
    hmac_data(&c, s->iv, 16);
    hmac_data(&c, s->ct, 48);
    return hmac_finish(&c, out);
}

static int pw_derive(const char *pw, const unsigned char salt[16], unsigned int iter,
                     unsigned char out[64])
{
    BCRYPT_ALG_HANDLE alg = NULL;
    NTSTATUS st;
    if (!pw || !pw[0]) return 0;
    st = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL,
                                     BCRYPT_ALG_HANDLE_HMAC_FLAG);
    if (st != 0) return 0;
    st = BCryptDeriveKeyPBKDF2(alg, (PUCHAR)pw, (ULONG)strlen(pw),
                               (PUCHAR)salt, 16, (ULONGLONG)iter, out, 64, 0);
    BCryptCloseAlgorithmProvider(alg, 0);
    return st == 0;
}

static void clear_slots(void)
{
    int i;
    for (i = 0; i < g_nslots; i++) {
        if (g_slots[i].dpapi) {
            SecureZeroMemory(g_slots[i].dpapi, g_slots[i].dpapi_len);
            free(g_slots[i].dpapi);
            g_slots[i].dpapi = NULL;
        }
    }
    memset(g_slots, 0, sizeof(g_slots));
    g_nslots = 0;
}

static int parse_slots(const unsigned char *buf, unsigned int len, unsigned int *payload_off,
                       unsigned int *payload_len)
{
    unsigned int n, i, off = 24;
    if (len < 24 || len > VAULT_FILE_MAX) return 0;
    if (memcmp(buf, "NCV1", 4) != 0) return 0;
    if (rd32(buf + 4) != 1) return 0;
    n = rd32(buf + 12);
    if (n > VAULT_MAX_SLOTS) return 0;
    *payload_len = rd32(buf + 16);
    if (*payload_len == 0 || *payload_len > VAULT_FILE_MAX) return 0;
    clear_slots();
    for (i = 0; i < n; i++) {
        unsigned int type, sl;
        if (off + 8 > len) { clear_slots(); return 0; }
        type = rd32(buf + off);
        sl = rd32(buf + off + 4);
        off += 8;
        if (sl > len - off) { clear_slots(); return 0; }
        if (type == VAULT_SLOT_DPAPI && sl > 0) {
            if (g_nslots < VAULT_MAX_SLOTS) {
                vslot_t *s = &g_slots[g_nslots];
                memset(s, 0, sizeof(*s));
                s->type = type;
                s->dpapi = (unsigned char *)malloc(sl);
                if (!s->dpapi) { clear_slots(); return 0; }
                memcpy(s->dpapi, buf + off, sl);
                s->dpapi_len = sl;
                g_nslots++;
            }
        } else if (type == VAULT_SLOT_PW && sl == VAULT_PW_SLOT_LEN) {
            if (g_nslots < VAULT_MAX_SLOTS) {
                vslot_t *s = &g_slots[g_nslots];
                const unsigned char *p = buf + off;
                memset(s, 0, sizeof(*s));
                s->type = type;
                s->iter = rd32(p);
                memcpy(s->salt, p + 4, 16);
                memcpy(s->iv, p + 20, 16);
                memcpy(s->ct, p + 36, 48);
                memcpy(s->tag, p + 84, 32);
                g_nslots++;
            }
        }
        off += sl;
    }
    if (off > len || (len - off) != *payload_len) { clear_slots(); return 0; }
    *payload_off = off;
    return 1;
}

int vault_load(void)
{
    WCHAR path[MAX_PATH];
    FILE *f;
    unsigned char *buf;
    long sz;
    unsigned int poff = 0, plen = 0;
    if (g_present || g_corrupt) return 1;
    vault_path(path, MAX_PATH);
    f = _wfopen(path, L"rb");
    if (!f) return 0;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); g_corrupt = 1; return 1; }
    sz = ftell(f);
    if (sz <= 0 || sz > VAULT_FILE_MAX) { fclose(f); g_corrupt = 1; return 1; }
    if (fseek(f, 0, SEEK_SET) != 0) { fclose(f); g_corrupt = 1; return 1; }
    buf = (unsigned char *)malloc((size_t)sz);
    if (!buf) { fclose(f); g_corrupt = 1; return 1; }
    if (fread(buf, 1, (size_t)sz, f) != (size_t)sz) {
        free(buf); fclose(f); g_corrupt = 1; return 1;
    }
    fclose(f);
    if (!parse_slots(buf, (unsigned int)sz, &poff, &plen)) {
        SecureZeroMemory(buf, (size_t)sz);
        free(buf);
        g_corrupt = 1;
        return 1;
    }
    memcpy(g_payload, buf + poff, plen);
    g_payload_len = plen;
    SecureZeroMemory(buf, (size_t)sz);
    free(buf);
    g_present = 1;
    return 1;
}

int vault_present(void) { return g_present || g_corrupt; }
int vault_unlocked(void) { return g_unlocked; }

int vault_has_password_slot(void)
{
    int i;
    for (i = 0; i < g_nslots; i++) if (g_slots[i].type == VAULT_SLOT_PW) return 1;
    return 0;
}

int vault_has_dpapi_slot(void)
{
    int i;
    for (i = 0; i < g_nslots; i++)
        if (g_slots[i].type == VAULT_SLOT_DPAPI && g_slots[i].dpapi) return 1;
    return 0;
}

int vault_try_unlock_dpapi(void)
{
    int i;
    DATA_BLOB ent, in, out;
    unsigned char key[32];
    if (g_unlocked) return 1;
    if (!g_present && !g_payload_len) return 0;
    ent.pbData = (BYTE *)VAULT_ENTROPY;
    ent.cbData = (DWORD)(sizeof(VAULT_ENTROPY) - 1);
    for (i = 0; i < g_nslots; i++) {
        vslot_t *s = &g_slots[i];
        if (s->type != VAULT_SLOT_DPAPI || !s->dpapi || !s->dpapi_len) continue;
        in.pbData = s->dpapi;
        in.cbData = s->dpapi_len;
        out.pbData = NULL;
        out.cbData = 0;
        if (!CryptUnprotectData(&in, NULL, &ent, NULL, NULL,
                                CRYPTPROTECT_UI_FORBIDDEN, &out)) continue;
        if (out.cbData == 32) {
            memcpy(key, out.pbData, 32);
            if (try_dek(key)) {
                SecureZeroMemory(key, sizeof(key));
                if (out.pbData) { SecureZeroMemory(out.pbData, out.cbData); LocalFree(out.pbData); }
                return 1;
            }
            SecureZeroMemory(key, sizeof(key));
        }
        if (out.pbData) { SecureZeroMemory(out.pbData, out.cbData); LocalFree(out.pbData); }
    }
    return 0;
}

int vault_unlock_password(const char *pw_utf8)
{
    int i;
    unsigned char dk[64], tag[32], dek[32];
    if (g_unlocked) return 1;
    if (!pw_utf8 || !pw_utf8[0] || !g_payload_len) return 0;
    for (i = 0; i < g_nslots; i++) {
        vslot_t *s = &g_slots[i];
        int dl;
        if (s->type != VAULT_SLOT_PW) continue;
        if (!pw_derive(pw_utf8, s->salt, s->iter, dk)) continue;
        if (!slot_pw_mac(dk + 32, s, tag)) { SecureZeroMemory(dk, sizeof(dk)); continue; }
        if (!ct_equal(tag, s->tag, 32)) { SecureZeroMemory(dk, sizeof(dk)); continue; }
        dl = aes_crypt(0, dk, s->iv, s->ct, 48, dek, 64);
        if (dl == 32 && try_dek(dek)) {
            SecureZeroMemory(dk, sizeof(dk));
            SecureZeroMemory(dek, sizeof(dek));
            return 1;
        }
        SecureZeroMemory(dek, sizeof(dek));
        SecureZeroMemory(dk, sizeof(dk));
    }
    return 0;
}

int vault_new(void)
{
    if (g_present || g_corrupt) return 0;
    if (!rand_bytes(g_dek, 32)) return 0;
    memset(g_ident, 0, sizeof(g_ident));
    g_ident_len = 0;
    memset(g_sec, 0, sizeof(g_sec));
    clear_slots();
    g_payload_len = 0;
    g_unlocked = 1;
    return 1;
}

int vault_add_dpapi_slot(void)
{
    DATA_BLOB ent, in, out;
    unsigned char *copy;
    int i;
    if (!g_unlocked) return 0;
    ent.pbData = (BYTE *)VAULT_ENTROPY;
    ent.cbData = (DWORD)(sizeof(VAULT_ENTROPY) - 1);
    in.pbData = g_dek;
    in.cbData = 32;
    out.pbData = NULL;
    out.cbData = 0;
    if (!CryptProtectData(&in, L"NoConnect vault key", &ent, NULL, NULL,
                          CRYPTPROTECT_UI_FORBIDDEN, &out)) return 0;
    copy = (unsigned char *)malloc(out.cbData);
    if (!copy) {
        SecureZeroMemory(out.pbData, out.cbData);
        LocalFree(out.pbData);
        return 0;
    }
    memcpy(copy, out.pbData, out.cbData);
    SecureZeroMemory(out.pbData, out.cbData);
    LocalFree(out.pbData);
    for (i = 0; i < g_nslots; i++) {
        if (g_slots[i].type == VAULT_SLOT_DPAPI) {
            if (g_slots[i].dpapi) {
                SecureZeroMemory(g_slots[i].dpapi, g_slots[i].dpapi_len);
                free(g_slots[i].dpapi);
            }
            g_slots[i].dpapi = copy;
            g_slots[i].dpapi_len = out.cbData;
            return 1;
        }
    }
    if (g_nslots >= VAULT_MAX_SLOTS) { free(copy); return 0; }
    memset(&g_slots[g_nslots], 0, sizeof(g_slots[0]));
    g_slots[g_nslots].type = VAULT_SLOT_DPAPI;
    g_slots[g_nslots].dpapi = copy;
    g_slots[g_nslots].dpapi_len = out.cbData;
    g_nslots++;
    return 1;
}

int vault_add_password_slot(const char *pw_utf8)
{
    unsigned char dk[64], iv[16], ct[64], tag[32];
    int cl, i, slot = -1;
    if (!g_unlocked || !pw_utf8 || strlen(pw_utf8) < 8) return 0;
    for (i = 0; i < g_nslots; i++) if (g_slots[i].type == VAULT_SLOT_PW) { slot = i; break; }
    if (slot < 0) {
        if (g_nslots >= VAULT_MAX_SLOTS) return 0;
        slot = g_nslots++;
    }
    memset(&g_slots[slot], 0, sizeof(g_slots[slot]));
    g_slots[slot].type = VAULT_SLOT_PW;
    g_slots[slot].iter = VAULT_PW_ITER;
    if (!rand_bytes(g_slots[slot].salt, 16) || !rand_bytes(iv, 16)) return 0;
    if (!pw_derive(pw_utf8, g_slots[slot].salt, g_slots[slot].iter, dk)) return 0;
    cl = aes_crypt(1, dk, iv, g_dek, 32, ct, 64);
    if (cl != 48) { SecureZeroMemory(dk, sizeof(dk)); SecureZeroMemory(ct, sizeof(ct)); return 0; }
    memcpy(g_slots[slot].iv, iv, 16);
    memcpy(g_slots[slot].ct, ct, 48);
    if (!slot_pw_mac(dk + 32, &g_slots[slot], tag)) {
        SecureZeroMemory(dk, sizeof(dk)); SecureZeroMemory(ct, sizeof(ct));
        return 0;
    }
    memcpy(g_slots[slot].tag, tag, 32);
    SecureZeroMemory(dk, sizeof(dk));
    SecureZeroMemory(ct, sizeof(ct));
    SecureZeroMemory(iv, sizeof(iv));
    return 1;
}

int vault_remove_password_slot(void)
{
    int i, j;
    for (i = 0; i < g_nslots; i++) {
        if (g_slots[i].type == VAULT_SLOT_PW) {
            for (j = i; j + 1 < g_nslots; j++) g_slots[j] = g_slots[j + 1];
            if (g_nslots > 0) {
                memset(&g_slots[g_nslots - 1], 0, sizeof(g_slots[0]));
                g_nslots--;
            }
            return 1;
        }
    }
    return 1;
}

int vault_remove_dpapi_slot(void)
{
    int i, j;
    for (i = 0; i < g_nslots; i++) {
        if (g_slots[i].type == VAULT_SLOT_DPAPI) {
            if (g_slots[i].dpapi) {
                SecureZeroMemory(g_slots[i].dpapi, g_slots[i].dpapi_len);
                free(g_slots[i].dpapi);
            }
            for (j = i; j + 1 < g_nslots; j++) g_slots[j] = g_slots[j + 1];
            if (g_nslots > 0) {
                memset(&g_slots[g_nslots - 1], 0, sizeof(g_slots[0]));
                g_nslots--;
            }
            return 1;
        }
    }
    return 1;
}

static int build_plain(unsigned char *out, int cap, int *outlen)
{
    int pos = 0, i, n = 0;
    if (pos + 4 + g_ident_len + 4 > cap) return 0;
    put32(out + pos, (unsigned int)g_ident_len); pos += 4;
    if (g_ident_len) { memcpy(out + pos, g_ident, (size_t)g_ident_len); pos += g_ident_len; }
    for (i = 0; i < VAULT_MAX_SECRETS; i++) if (g_sec[i].used) n++;
    put32(out + pos, (unsigned int)n); pos += 4;
    for (i = 0; i < VAULT_MAX_SECRETS; i++) {
        int kl, vl;
        if (!g_sec[i].used) continue;
        kl = (int)strlen(g_sec[i].key);
        vl = (int)strlen(g_sec[i].val);
        if (pos + 8 + kl + vl > cap) return 0;
        put32(out + pos, (unsigned int)kl); pos += 4;
        memcpy(out + pos, g_sec[i].key, (size_t)kl); pos += kl;
        put32(out + pos, (unsigned int)vl); pos += 4;
        if (vl) { memcpy(out + pos, g_sec[i].val, (size_t)vl); pos += vl; }
    }
    *outlen = pos;
    return 1;
}

int vault_save(void)
{
    WCHAR path[MAX_PATH], tmp[MAX_PATH];
    FILE *f;
    unsigned char *plain = NULL, *payload = NULL, *ct = NULL;
    unsigned char enc[32], mac[32], iv[16], tag[32];
    unsigned char hdr[24];
    int plainlen = 0, ctlen = 0, plen = 0, i, ok = 0;
    (void)ctlen;
    if (!g_unlocked) return 0;
    if (!vault_has_dpapi_slot() && !vault_has_password_slot()) return 0;
    {
        int cap = 64 + g_ident_len + VAULT_MAX_SECRETS * (8 + VAULT_KEY_MAX + VAULT_VAL_MAX);
        plain = (unsigned char *)malloc((size_t)cap);
        if (!plain) return 0;
        if (!build_plain(plain, cap, &plainlen)) goto done;
    }
    if (!payload_keys(g_dek, enc, mac)) goto done;
    if (!rand_bytes(iv, 16)) goto done;
    ct = (unsigned char *)malloc((size_t)plainlen + 32);
    if (!ct) goto done;
    ctlen = aes_crypt(1, enc, iv, plain, plainlen, ct, plainlen + 32);
    if (ctlen <= 0) goto done;
    plen = 16 + ctlen + 32;
    payload = (unsigned char *)malloc((size_t)plen);
    if (!payload) goto done;
    memcpy(payload, iv, 16);
    memcpy(payload + 16, ct, (size_t)ctlen);
    if (!payload_mac(mac, 1, iv, ct, ctlen, tag)) goto done;
    memcpy(payload + 16 + ctlen, tag, 32);
    vault_path(path, MAX_PATH);
    swprintf(tmp, MAX_PATH, L"%s.new", path);
    f = _wfopen(tmp, L"wb");
    if (!f) goto done;
    memset(hdr, 0, sizeof(hdr));
    memcpy(hdr, "NCV1", 4);
    put32(hdr + 4, 1);
    put32(hdr + 8, 0);
    put32(hdr + 12, (unsigned int)g_nslots);
    put32(hdr + 16, (unsigned int)plen);
    if (fwrite(hdr, 1, 24, f) != 24) { fclose(f); DeleteFileW(tmp); goto done; }
    for (i = 0; i < g_nslots; i++) {
        vslot_t *s = &g_slots[i];
        unsigned char sh[8];
        put32(sh, s->type);
        if (s->type == VAULT_SLOT_DPAPI) {
            put32(sh + 4, s->dpapi_len);
            if (fwrite(sh, 1, 8, f) != 8 ||
                fwrite(s->dpapi, 1, s->dpapi_len, f) != s->dpapi_len) {
                fclose(f); DeleteFileW(tmp); goto done;
            }
        } else if (s->type == VAULT_SLOT_PW) {
            unsigned char sp[VAULT_PW_SLOT_LEN];
            put32(sh + 4, VAULT_PW_SLOT_LEN);
            put32(sp, s->iter);
            memcpy(sp + 4, s->salt, 16);
            memcpy(sp + 20, s->iv, 16);
            memcpy(sp + 36, s->ct, 48);
            memcpy(sp + 84, s->tag, 32);
            if (fwrite(sh, 1, 8, f) != 8 || fwrite(sp, 1, VAULT_PW_SLOT_LEN, f) != VAULT_PW_SLOT_LEN) {
                fclose(f); DeleteFileW(tmp); goto done;
            }
        }
    }
    if (fwrite(payload, 1, (size_t)plen, f) != (size_t)plen) {
        fclose(f); DeleteFileW(tmp); goto done;
    }
    if (fclose(f) != 0) { DeleteFileW(tmp); goto done; }
    if (!MoveFileExW(tmp, path, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        DeleteFileW(tmp);
        goto done;
    }
    memcpy(g_payload, payload, (size_t)plen);
    g_payload_len = (unsigned int)plen;
    g_present = 1;
    g_corrupt = 0;
    ok = 1;
done:
    if (plain) { SecureZeroMemory(plain, (size_t)plainlen > 0 ? (size_t)plainlen : 1); free(plain); }
    if (ct) { SecureZeroMemory(ct, (size_t)(plainlen + 32)); free(ct); }
    if (payload) SecureZeroMemory(payload, (size_t)plen > 0 ? (size_t)plen : 1), free(payload);
    SecureZeroMemory(enc, sizeof(enc));
    SecureZeroMemory(mac, sizeof(mac));
    return ok;
}

int vault_delete_file(void)
{
    WCHAR path[MAX_PATH];
    vault_path(path, MAX_PATH);
    DeleteFileW(path);
    clear_slots();
    g_present = 0;
    g_corrupt = 0;
    g_unlocked = 0;
    g_payload_len = 0;
    SecureZeroMemory(g_payload, sizeof(g_payload));
    SecureZeroMemory(g_dek, sizeof(g_dek));
    SecureZeroMemory(g_ident, sizeof(g_ident));
    g_ident_len = 0;
    SecureZeroMemory(g_sec, sizeof(g_sec));
    return 1;
}

void vault_wipe_memory(void)
{
    clear_slots();
    g_present = 0;
    g_corrupt = 0;
    g_unlocked = 0;
    g_payload_len = 0;
    SecureZeroMemory(g_payload, sizeof(g_payload));
    SecureZeroMemory(g_dek, sizeof(g_dek));
    SecureZeroMemory(g_ident, sizeof(g_ident));
    g_ident_len = 0;
    SecureZeroMemory(g_sec, sizeof(g_sec));
}

int vault_get_identity(unsigned char out[64])
{
    if (!g_unlocked || g_ident_len <= 0) return 0;
    memcpy(out, g_ident, (size_t)g_ident_len);
    return 1;
}

int vault_set_identity(const unsigned char *key, int n)
{
    if (!g_unlocked || !key || n < 0 || n > 64) return 0;
    memset(g_ident, 0, sizeof(g_ident));
    if (n) memcpy(g_ident, key, (size_t)n);
    g_ident_len = n;
    return 1;
}

int vault_get_secret(const char *key, char *out, int cap)
{
    int i;
    if (!g_unlocked || !key || !out || cap <= 0) return 0;
    out[0] = 0;
    for (i = 0; i < VAULT_MAX_SECRETS; i++) {
        if (!g_sec[i].used) continue;
        if (strcmp(g_sec[i].key, key) == 0) {
            strncpy(out, g_sec[i].val, (size_t)cap - 1);
            out[cap - 1] = 0;
            return 1;
        }
    }
    return 0;
}

int vault_set_secret(const char *key, const char *val)
{
    int i, free_slot = -1;
    if (!g_unlocked || !key || !key[0] || !val) return 0;
    if (strlen(key) >= VAULT_KEY_MAX || strlen(val) >= VAULT_VAL_MAX) return 0;
    if (!val[0]) {
        for (i = 0; i < VAULT_MAX_SECRETS; i++) {
            if (g_sec[i].used && strcmp(g_sec[i].key, key) == 0) {
                SecureZeroMemory(&g_sec[i], sizeof(g_sec[i]));
                return 1;
            }
        }
        return 1;
    }
    for (i = 0; i < VAULT_MAX_SECRETS; i++) {
        if (g_sec[i].used && strcmp(g_sec[i].key, key) == 0) {
            strncpy(g_sec[i].val, val, VAULT_VAL_MAX - 1);
            g_sec[i].val[VAULT_VAL_MAX - 1] = 0;
            return 1;
        }
        if (!g_sec[i].used && free_slot < 0) free_slot = i;
    }
    if (free_slot < 0) return 0;
    memset(&g_sec[free_slot], 0, sizeof(g_sec[free_slot]));
    strncpy(g_sec[free_slot].key, key, VAULT_KEY_MAX - 1);
    strncpy(g_sec[free_slot].val, val, VAULT_VAL_MAX - 1);
    g_sec[free_slot].used = 1;
    return 1;
}
