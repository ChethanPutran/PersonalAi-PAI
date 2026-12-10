"""files_server: read, write and manage files on a SERVER device, inside the folders its owner allows.

The same capabilities and result fields as the desktop (native) and Android Files plugins, written in Python because a
server device runs Python plugins. Two independent limits apply to every path:

* the allowed folders: ``PAI_FILES_ROOTS`` (";"-separated, set by the device agent from the owner's settings; the agent
  also checks the owner's allowed/denied folders and the read-only switch BEFORE calling this plugin), else a small
  default: ``/tmp/pai`` and ``/data/pai``;
* a hard deny list that no setting can lift: system folders and the usual secret folders (SSH, cloud and cluster
  credentials, key rings).

Paths are resolved with ``realpath`` first, so a symlink inside an allowed folder cannot lead outside it. Results follow
plugin_registry/interface/CONTRACT.md: ``{"ok": true, ...}`` or ``{"ok": false, "error": code, "message": ..., "hint"?}``.
"""
from __future__ import annotations

import asyncio
import base64
import errno
import fnmatch
import os
import shutil
import stat
import time
from typing import Any, Dict, List, Optional, Tuple

ROOTS_ENV = "PAI_FILES_ROOTS"
DEFAULT_ROOTS = ("/tmp/pai", "/data/pai")
# Never reachable, whatever the settings say (mirrors the device agent's watch folder rules).
HARD_DENY = ("/etc", "/proc", "/sys", "/root", "/boot", "/dev")
SECRET_DIRS = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.kube", "~/.docker", "~/.config/gcloud", "~/.password-store",
               "~/.local/share/keyrings")

DEFAULT_READ_BYTES = 1024 * 1024
MAX_READ_BYTES = 10 * 1024 * 1024
MAX_WRITE_BYTES = 50 * 1024 * 1024
DEFAULT_LIST = 500
MAX_LIST = 10000

CAPABILITIES = ("files.list", "files.read", "files.write", "files.stat", "files.delete", "files.copy", "files.move")


def _fail(code: str, message: str, hint: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


def _real(path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(path)))


def _within(path: str, root: str) -> bool:
    if root == os.sep:
        return True
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def allowed_roots() -> List[str]:
    raw = os.environ.get(ROOTS_ENV)
    items = [p for p in raw.split(";") if p.strip()] if raw else list(DEFAULT_ROOTS)
    return [_real(p) for p in items]


def _denied() -> List[str]:
    return [_real(p) for p in (*HARD_DENY, *SECRET_DIRS)]


class _Refused(Exception):
    def __init__(self, result: Dict[str, Any]) -> None:
        self.result = result


def check_path(raw: Any, key: str = "path") -> str:
    """The real path of ``raw`` if it may be used, else raises ``_Refused`` with the plain-words result."""
    if not isinstance(raw, str) or not raw.strip():
        raise _Refused(_fail("missing_required_param", f"Missing required parameter: {key}"))
    if "\x00" in raw:
        raise _Refused(_fail("bad_parameter", f"'{key}' is not a valid path."))
    real = _real(raw)
    if any(_within(real, d) for d in _denied()):
        raise _Refused(_fail("path_denied", f"'{raw}' is in a folder PAI never opens (system or secrets).",
                             "Pick a file in one of the allowed folders."))
    if not any(_within(real, r) for r in allowed_roots()):
        raise _Refused(_fail("path_outside_allowed_roots", f"'{raw}' is outside the folders PAI may use on this device.",
                             "Add its folder under Files settings for this device."))
    return real


def _kind(entry: "os.DirEntry[str]") -> str:
    return "dir" if entry.is_dir(follow_symlinks=False) else "file"


def _size(entry: "os.DirEntry[str]") -> int:
    try:
        return entry.stat(follow_symlinks=False).st_size if entry.is_file(follow_symlinks=False) else 0
    except OSError:
        return 0


SORT_KEYS = ("name", "size", "modified", "changed", "type", "extension")
_DESC_FIRST = ("size", "modified", "changed")          # the newest / biggest first unless the caller says otherwise
MAX_SCAN = 100000                                       # entries looked at when sorting or filtering


def _stamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _row(entry: "os.DirEntry[str]", label: str) -> Dict[str, Any]:
    try:
        st = entry.stat(follow_symlinks=False)
        size = st.st_size if entry.is_file(follow_symlinks=False) else 0
        mtime, ctime = st.st_mtime, st.st_ctime
    except OSError:
        size, mtime, ctime = 0, 0.0, 0.0
    return {"label": label, "name": entry.name, "kind": _kind(entry), "size": size, "mtime": mtime, "ctime": ctime}


def _sort_key(sort: str):
    if sort == "extension":
        return lambda r: (os.path.splitext(r["name"])[1].lower(), r["name"].lower())
    if sort == "type":
        return lambda r: (r["kind"], r["name"].lower())
    if sort == "size":
        return lambda r: (r["size"], r["name"].lower())
    if sort == "modified":
        return lambda r: (r["mtime"], r["name"].lower())
    if sort == "changed":
        return lambda r: (r["ctime"], r["name"].lower())
    return lambda r: r["name"].lower()


def _list(params: Dict[str, Any]) -> Dict[str, Any]:
    """Folder listing. ``sort`` (name|size|modified|changed|type|extension), ``order`` (asc|desc), ``pattern`` (a name
    glob such as ``*.log``, case-insensitive) and ``type`` (file|dir) let the device pick, so "the 3 largest logs" is
    ONE call (``sort: size, limit: 3``) instead of a plan that would have to read paths out of a listing."""
    real = check_path(params.get("path"))
    if not os.path.isdir(real):
        return _fail("not_a_directory", f"'{params.get('path')}' is not a folder.") if os.path.exists(real) \
            else _fail("file_not_found", f"'{params.get('path')}' does not exist.")
    recursive = params.get("recursive") in (True, "true")
    try:
        limit = max(1, min(int(params.get("limit", DEFAULT_LIST)), MAX_LIST))
    except (TypeError, ValueError):
        limit = DEFAULT_LIST
    sort = params.get("sort")
    if sort is not None and sort not in SORT_KEYS:
        return _fail("bad_parameter", f"'sort' must be one of {', '.join(SORT_KEYS)}.")
    order = params.get("order") or ("desc" if sort in _DESC_FIRST else "asc")
    if order not in ("asc", "desc"):
        return _fail("bad_parameter", "'order' must be asc or desc.")
    want = params.get("type")
    if want not in (None, "any", "file", "dir"):
        return _fail("bad_parameter", "'type' must be file, dir or any.")
    pattern = params.get("pattern")
    if pattern is not None and (not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 200):
        return _fail("bad_parameter", "'pattern' must be a short name pattern such as *.log.")
    pattern = pattern.lower() if pattern else None
    rows: List[Dict[str, Any]] = []
    truncated = False
    # Without a sort the first `limit` entries (by name) are enough; with one every entry has to be seen.
    keep_all = sort is not None
    cap = MAX_SCAN if keep_all else limit

    def take(entry: "os.DirEntry[str]", label: str) -> bool:
        """False once no more entries are wanted."""
        nonlocal truncated
        if pattern and not fnmatch.fnmatchcase(entry.name.lower(), pattern):
            return True
        if want in ("file", "dir") and _kind(entry) != want:
            return True
        if len(rows) >= cap:
            truncated = True
            return False
        rows.append(_row(entry, label))
        return True

    try:
        if recursive:
            stack = [real]
            while stack and not truncated:
                here = stack.pop()
                with os.scandir(here) as it:
                    for entry in sorted(it, key=lambda e: e.name):
                        if not take(entry, entry.path):
                            break
                        if entry.is_dir(follow_symlinks=False):         # a symlinked folder is listed, never entered
                            stack.append(entry.path)
        else:
            with os.scandir(real) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    if not take(entry, entry.name):
                        break
    except PermissionError:
        return _fail("permission_denied", f"PAI may not open '{params.get('path')}' (the device's own permissions).")
    except OSError as exc:
        return _fail("list_failed", f"Could not list the folder: {exc.strerror or exc}")
    if keep_all:
        rows.sort(key=_sort_key(sort), reverse=(order == "desc"))
        if len(rows) > limit:
            rows, truncated = rows[:limit], True
    lines = [f"{r['label']}\t{r['kind']}\t{r['size']}\t{_stamp(r['mtime'])}" for r in rows]
    return {"ok": True, "path": real, "count": len(lines), "truncated": truncated,
            "entries": "".join(line + "\n" for line in lines)}     # path\ttype\tsize\tmodified per line


def _read(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    raw_max = params.get("maxBytes", params.get("max_bytes", DEFAULT_READ_BYTES))
    try:
        max_bytes = max(1, min(int(raw_max), MAX_READ_BYTES))
    except (TypeError, ValueError):
        max_bytes = DEFAULT_READ_BYTES
    try:
        st = os.stat(real)
    except FileNotFoundError:
        return _fail("file_not_found", f"'{params.get('path')}' does not exist.")
    if not stat.S_ISREG(st.st_mode):
        return _fail("not_a_file", f"'{params.get('path')}' is not a regular file.")
    if st.st_size > max_bytes:
        return _fail("file_too_large", f"The file is {st.st_size} bytes; the limit for this read is {max_bytes}.",
                     "Ask for a larger maxBytes (at most 10 MB) or read part of it another way.",
                     size=st.st_size, max_bytes=max_bytes)
    try:
        with open(real, "rb") as f:
            data = f.read(max_bytes + 1)
    except PermissionError:
        return _fail("permission_denied", f"PAI may not read '{params.get('path')}' (the device's own permissions).")
    if len(data) > max_bytes:                                   # it grew while we read
        return _fail("file_too_large", "The file grew while it was being read.", size=len(data), max_bytes=max_bytes)
    if b"\x00" in data:
        if params.get("binary") not in (True, "true"):
            return _fail("binary_file", "This is a binary file.", "Set binary=true to receive base64-encoded content.",
                         path=real, size=len(data))
        return {"ok": True, "path": real, "size": len(data), "content": base64.b64encode(data).decode("ascii"),
                "encoding": "base64"}
    return {"ok": True, "path": real, "size": len(data), "content": data.decode("utf-8", "replace"), "encoding": "raw"}


def _write(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    content = params.get("content")
    if not isinstance(content, str):
        return _fail("missing_required_param", "Missing required parameter: content")
    data = content.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        return _fail("content_too_large", f"That is {len(data)} bytes; one write may be at most {MAX_WRITE_BYTES}.")
    if os.path.isdir(real):
        return _fail("is_a_directory", f"'{params.get('path')}' is a folder, not a file.")
    append = params.get("append") in (True, "true")
    try:
        os.makedirs(os.path.dirname(real), exist_ok=True)
        with open(real, "ab" if append else "wb") as f:
            f.write(data)
    except PermissionError:
        return _fail("permission_denied", f"PAI may not write '{params.get('path')}' (the device's own permissions).")
    except OSError as exc:
        return _fail("write_failed", f"Could not write the file: {exc.strerror or exc}")
    return {"ok": True, "path": real, "bytes_written": len(data)}


def _stat(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    try:
        st = os.stat(real)
    except FileNotFoundError:
        return {"ok": True, "exists": False, "path": real}
    except OSError as exc:
        return _fail("stat_failed", f"Could not look at the file: {exc.strerror or exc}")
    out: Dict[str, Any] = {"ok": True, "exists": True, "path": real, "is_dir": stat.S_ISDIR(st.st_mode),
                           "is_file": stat.S_ISREG(st.st_mode), "modified_epoch": int(st.st_mtime)}
    if stat.S_ISREG(st.st_mode):
        out["size"] = st.st_size
    return out


def _delete(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    if real in allowed_roots():
        return _fail("cannot_delete_root", "That is one of the folders PAI was given; it will not delete the folder itself.",
                     "Delete something inside it instead.")
    recursive = params.get("recursive") in (True, "true")
    try:
        if os.path.islink(real) or os.path.isfile(real):
            os.remove(real)
        elif os.path.isdir(real):
            shutil.rmtree(real) if recursive else os.rmdir(real)
        # a path that is already gone is already deleted
    except PermissionError:
        return _fail("permission_denied", f"PAI may not delete '{params.get('path')}' (the device's own permissions).")
    except OSError as exc:
        if exc.errno == errno.ENOTEMPTY:
            return _fail("delete_failed", "That folder is not empty.", "Use recursive=true to delete it and what is inside.")
        return _fail("delete_failed", f"Could not delete: {exc.strerror or exc}")
    return {"ok": True, "path": real}


def _two(params: Dict[str, Any]) -> Tuple[str, str]:
    return check_path(params.get("source"), "source"), check_path(params.get("destination"), "destination")


def _copy_tree(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def _copy(params: Dict[str, Any]) -> Dict[str, Any]:
    src, dst = _two(params)
    if not os.path.lexists(src):
        return _fail("file_not_found", f"'{params.get('source')}' does not exist.")
    if _within(dst, src) and os.path.isdir(src):
        return _fail("bad_parameter", "A folder cannot be copied into itself.")
    try:
        _copy_tree(src, dst)
    except PermissionError:
        return _fail("permission_denied", "PAI may not copy that (the device's own permissions).")
    except (OSError, shutil.Error) as exc:
        return _fail("copy_failed", f"Could not copy: {getattr(exc, 'strerror', None) or exc}")
    return {"ok": True, "source": src, "destination": dst}


def _move(params: Dict[str, Any]) -> Dict[str, Any]:
    src, dst = _two(params)
    if not os.path.lexists(src):
        return _fail("file_not_found", f"'{params.get('source')}' does not exist.")
    if src in allowed_roots():
        return _fail("cannot_delete_root", "That is one of the folders PAI was given; it will not move the folder itself.")
    if _within(dst, src) and os.path.isdir(src):
        return _fail("bad_parameter", "A folder cannot be moved into itself.")
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.rename(src, dst)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            _copy_tree(src, dst)                                  # another filesystem: copy, then remove the source
            try:
                shutil.rmtree(src) if os.path.isdir(src) and not os.path.islink(src) else os.remove(src)
            except OSError as cleanup:
                return _fail("move_partial", "Copied, but the original could not be removed.", source=src,
                             destination=dst, cleanup_error=cleanup.strerror or str(cleanup))
    except PermissionError:
        return _fail("permission_denied", "PAI may not move that (the device's own permissions).")
    except (OSError, shutil.Error) as exc:
        return _fail("move_failed", f"Could not move: {getattr(exc, 'strerror', None) or exc}")
    return {"ok": True, "source": src, "destination": dst}


_OPS = {"files.list": _list, "files.read": _read, "files.write": _write, "files.stat": _stat,
        "files.delete": _delete, "files.copy": _copy, "files.move": _move}


class FilesServerPlugin:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def describe(self) -> Dict[str, Any]:
        return {"name": "files_server", "capabilities": list(CAPABILITIES), "permissions": ["filesystem"]}

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        op = _OPS.get(capability)
        if op is None:
            return _fail("unknown_capability", f"Unknown capability: {capability}")
        params = parameters if isinstance(parameters, dict) else {}
        try:
            return await asyncio.to_thread(op, params)        # file work off the event loop (a big copy must not stall the agent)
        except _Refused as refused:
            return refused.result

    async def shutdown(self) -> None:
        return None


def create_plugin(config: Optional[Dict[str, Any]] = None) -> FilesServerPlugin:
    return FilesServerPlugin(config)
