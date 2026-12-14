/*
 * PAI native plugin C ABI, version 2 (the only version; v1 string key/value lists are gone).
 *
 * One JSON object goes in, one JSON object comes out (real numbers, booleans, null, arrays, nested objects), plus
 * zero or more binary blobs that never travel inside the JSON. Contract: plugin_registry/interface/CONTRACT.md,
 * design: design_docs/02_plugin_system/native_abi_v2.md (PAI-PLG-016).
 *
 * Ownership: every pointer in a pai_result_t belongs to the PLUGIN. The host copies what it needs, then calls
 * module->free_result(&result) exactly once (also after a failure). The host never frees plugin memory itself.
 */
#ifndef PAI_PLUGIN_ABI_H
#define PAI_PLUGIN_ABI_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PAI_PLUGIN_ABI_VERSION 2

/* Limits every host enforces (a plugin must stay under them; a bigger result is refused as `blob_too_large`). */
#define PAI_MAX_BLOBS_PER_RESULT 4
#define PAI_MAX_BLOB_BYTES (8u * 1024u * 1024u)
#define PAI_MAX_RESULT_BLOB_BYTES (16u * 1024u * 1024u)
#define PAI_MAX_RESULT_JSON_BYTES (4u * 1024u * 1024u)

/* One binary payload. The result JSON names it: a field whose value is {"$blob": "<name>"}. */
typedef struct {
    const char* name;             /* unique within the result, [a-z0-9_]{1,32} */
    const char* mime_type;        /* e.g. "image/png" */
    const unsigned char* data;
    size_t length;
} pai_blob_t;

typedef struct {
    char* json;                   /* NUL-terminated UTF-8, one JSON object (never NULL after invoke returns) */
    pai_blob_t* blobs;            /* blob_count entries, or NULL */
    size_t blob_count;
} pai_result_t;

typedef struct pai_plugin_module {
    int abi_version;              /* PAI_PLUGIN_ABI_VERSION */

    const char* (*name)(void);
    const char* const* (*capabilities)(size_t* out_count);
    const char* const* (*permissions)(size_t* out_count);

    /* params_json: one JSON object ("{}" when empty). Returns 0 when ok:true, 1 when the result is a failure
     * ({"ok":false,"error":"snake_case_code","message":"...","hint":"..."}). `out` is filled in BOTH cases. */
    int (*invoke)(
        const char* capability,
        const char* params_json,
        pai_result_t* out);

    /* permissions: count names. Fills `out` the same way. */
    int (*request_permissions)(
        const char** permissions,
        size_t count,
        pai_result_t* out);

    /* Releases json, blobs and every blob's data/name/mime_type; leaves *r zeroed. */
    void (*free_result)(pai_result_t* r);
} pai_plugin_module_t;

typedef pai_plugin_module_t* (*pai_plugin_create_fn)(void);
typedef void                (*pai_plugin_destroy_fn)(pai_plugin_module_t*);
typedef int                 (*pai_plugin_abi_version_fn)(void);

/* Exported by every plugin library. A host looks up pai_plugin_abi_version FIRST and refuses a library that lacks it
 * or returns anything but PAI_PLUGIN_ABI_VERSION (error code `abi_unsupported`), before it calls create. */
int                  pai_plugin_abi_version(void);
pai_plugin_module_t* pai_plugin_module_create(void);
void                 pai_plugin_module_destroy(pai_plugin_module_t*);

#ifdef __cplusplus
}
#endif
#endif
