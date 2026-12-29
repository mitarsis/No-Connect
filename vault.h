#ifndef NC_VAULT_H
#define NC_VAULT_H

/* Local secret vault for noconnect: identity key + ini secrets in one encrypted file.
   File: noconnect-vault.dat next to the exe. A random 32-byte DEK encrypts the payload
   (AES-256-CBC + HMAC-SHA256); the DEK is wrapped by a DPAPI slot (current Windows user)
   and optionally by a PBKDF2-HMAC-SHA256 master-password slot for moving the folder. */

int  vault_present(void);                 /* noconnect-vault.dat exists / was loaded */
int  vault_unlocked(void);                /* DEK and payload are in memory */
int  vault_load(void);                    /* read slots from the file; 1 if present, 0 absent */
int  vault_try_unlock_dpapi(void);        /* 1 unlocked, 0 failed */
int  vault_has_password_slot(void);
int  vault_has_dpapi_slot(void);
int  vault_unlock_password(const char *pw_utf8);   /* 1 ok, 0 wrong/failed */

int  vault_new(void);                     /* fresh DEK + empty payload, unlocked (not saved) */
int  vault_add_dpapi_slot(void);          /* wrap DEK with DPAPI current user */
int  vault_add_password_slot(const char *pw_utf8);
int  vault_remove_password_slot(void);
int  vault_remove_dpapi_slot(void);
int  vault_save(void);                    /* atomic write of header+slots+payload */
int  vault_delete_file(void);             /* remove vault + wipe memory */
void vault_wipe_memory(void);

int  vault_get_identity(unsigned char out[64]);
int  vault_set_identity(const unsigned char *key, int n);
int  vault_get_secret(const char *key, char *out, int cap);
int  vault_set_secret(const char *key, const char *val);

#endif
