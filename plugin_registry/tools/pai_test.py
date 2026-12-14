#!/usr/bin/env python3
"""
Invoke a pai plugin .so directly through the native plugin C ABI v2 (typed JSON in and out, blobs beside the JSON).

Mirrors what the hosts do (`pai_device.plugins.NativePluginAdapter`, the Linux runner), so it is the fastest way to
exercise capability paths, including error paths, without booting the whole agent. Standalone: imports nothing from
pai or pai_device. Prints {"rc", "error", "result", "blobs": [{"name", "mime_type", "size", "sha256"}]}; with
--blob-dir the blob bytes are also written there as <name>.bin.
"""
import argparse
import ctypes
import hashlib
import json
import sys
from pathlib import Path

PAI_PLUGIN_ABI_VERSION = 2


class PaiBlob(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("mime_type", ctypes.c_char_p),
                ("data", ctypes.POINTER(ctypes.c_ubyte)), ("length", ctypes.c_size_t)]


class PaiResult(ctypes.Structure):
    _fields_ = [("json", ctypes.c_char_p), ("blobs", ctypes.POINTER(PaiBlob)), ("blob_count", ctypes.c_size_t)]


class PaiPluginModule(ctypes.Structure):
    pass


PaiPluginModule._fields_ = [
    ("abi_version", ctypes.c_int),
    ("name", ctypes.CFUNCTYPE(ctypes.c_char_p)),
    ("capabilities", ctypes.CFUNCTYPE(ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t))),
    ("permissions", ctypes.CFUNCTYPE(ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t))),
    ("invoke", ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PaiResult))),
    ("request_permissions", ctypes.CFUNCTYPE(
        ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t, ctypes.POINTER(PaiResult))),
    ("free_result", ctypes.CFUNCTYPE(None, ctypes.POINTER(PaiResult))),
]


def load_plugin(so_path: Path):
    """Load a library, refusing anything that is not ABI 2 (code abi_unsupported) before create is called."""
    lib = ctypes.CDLL(str(so_path))
    try:
        version = lib.pai_plugin_abi_version
    except AttributeError:
        raise RuntimeError(f"abi_unsupported: {so_path} has no pai_plugin_abi_version (an ABI 1 library)") from None
    version.restype = ctypes.c_int
    version.argtypes = []
    if version() != PAI_PLUGIN_ABI_VERSION:
        raise RuntimeError(f"abi_unsupported: {so_path} reports ABI {version()}, the host runs {PAI_PLUGIN_ABI_VERSION}")
    lib.pai_plugin_module_create.restype = ctypes.POINTER(PaiPluginModule)
    lib.pai_plugin_module_create.argtypes = []
    lib.pai_plugin_module_destroy.argtypes = [ctypes.POINTER(PaiPluginModule)]
    module = lib.pai_plugin_module_create()
    if not module:
        raise RuntimeError(f"pai_plugin_module_create returned NULL for {so_path}")
    if module.contents.abi_version != PAI_PLUGIN_ABI_VERSION:
        raise RuntimeError(f"abi_unsupported: module reports ABI {module.contents.abi_version}")
    return lib, module


def describe(lib, module) -> dict:
    n = ctypes.c_size_t()
    caps_ptr = module.contents.capabilities(ctypes.byref(n))
    caps = [caps_ptr[i].decode() for i in range(n.value)] if caps_ptr else []
    n2 = ctypes.c_size_t()
    perms_ptr = module.contents.permissions(ctypes.byref(n2))
    perms = [perms_ptr[i].decode() for i in range(n2.value)] if perms_ptr else []
    return {"name": module.contents.name().decode(), "abi_version": module.contents.abi_version,
            "capabilities": caps, "permissions": perms}


def invoke(lib, module, capability: str, params: dict, blob_dir: Path | None = None) -> dict:
    out = PaiResult()
    rc = module.contents.invoke(capability.encode(), json.dumps(params).encode(), ctypes.byref(out))
    blobs = []
    try:
        raw = out.json or b""
        for i in range(out.blob_count if out.blobs else 0):
            b = out.blobs[i]
            data = ctypes.string_at(b.data, b.length) if b.length else b""
            name = (b.name or b"").decode()
            blobs.append({"name": name, "mime_type": (b.mime_type or b"").decode(), "size": len(data),
                          "sha256": hashlib.sha256(data).hexdigest()})
            if blob_dir is not None:
                blob_dir.mkdir(parents=True, exist_ok=True)
                (blob_dir / f"{name}.bin").write_bytes(data)
    finally:
        module.contents.free_result(ctypes.byref(out))   # copy first, then free: the plugin owns the memory
    result = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
    return {"rc": rc, "error": result.get("error") if isinstance(result, dict) else None,
            "result": result, "blobs": blobs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("so", help="path to libpai_*.so")
    ap.add_argument("--describe", action="store_true", help="print name/caps/perms and exit")
    ap.add_argument("--capability", help="e.g. shell.exec")
    ap.add_argument("--params", default="{}", help="JSON object of params, e.g. '{\"command\":\"pwd\"}'")
    ap.add_argument("--blob-dir", help="write each returned blob here as <name>.bin")
    args = ap.parse_args()

    so_path = Path(args.so).resolve()
    if not so_path.exists():
        print(f"not found: {so_path}", file=sys.stderr)
        sys.exit(2)

    try:
        lib, module = load_plugin(so_path)
    except RuntimeError as err:
        print(json.dumps({"rc": 1, "error": "abi_unsupported", "result": {"ok": False, "error": "abi_unsupported",
                                                                          "message": str(err)}, "blobs": []}))
        sys.exit(1)
    try:
        if args.describe:
            print(json.dumps(describe(lib, module), indent=2))
            return
        if not args.capability:
            print("--capability is required (or use --describe)", file=sys.stderr)
            sys.exit(2)
        try:
            params = json.loads(args.params)
        except json.JSONDecodeError as e:
            print(f"bad --params JSON: {e}", file=sys.stderr)
            sys.exit(2)
        result = invoke(lib, module, args.capability, params, Path(args.blob_dir) if args.blob_dir else None)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        lib.pai_plugin_module_destroy(module)


if __name__ == "__main__":
    main()
