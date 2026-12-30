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
import difflib
import fnmatch
import hashlib
import mimetypes
import os
import re
import tarfile
import zipfile
import shutil
import stat
import subprocess
import sys
import json
import select
import time
from typing import Any, Dict, List, Optional, Tuple

ROOTS_ENV = "PAI_FILES_ROOTS"
DEFAULT_ROOTS = ("/tmp/pai", "/data/pai")
# Never reachable, whatever the settings say (mirrors the device agent's watch folder rules).
HARD_DENY = ("/etc", "/proc", "/sys", "/root", "/boot", "/dev")
SECRET_DIRS = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.kube", "~/.docker", "~/.config/gcloud", "~/.password-store",
               "~/.local/share/keyrings", "~/.pai", "~/.config/autostart", "~/.config/systemd")
# Shell start-up files run on the next login: a write there is code execution as the user.
STARTUP_FILES = ("~/.bashrc", "~/.bash_profile", "~/.bash_login", "~/.bash_logout", "~/.profile", "~/.zshrc",
                 "~/.zshenv", "~/.zprofile", "~/.zlogin", "~/.config/fish/config.fish", "~/.inputrc", "~/.xprofile",
                 "~/.xinitrc", "~/.pam_environment")

DEFAULT_READ_BYTES = 1024 * 1024
MAX_READ_BYTES = 10 * 1024 * 1024
MAX_WRITE_BYTES = 50 * 1024 * 1024
DEFAULT_LIST = 500
MAX_LIST = 10000

CAPABILITIES = ("files.list", "files.read", "files.write", "files.stat", "files.delete", "files.copy", "files.move",
                "files.grep", "files.mkdir", "files.hash", "files.diff", "files.du", "files.read_many",
                "files.archive", "files.extract")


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
    return [_real(p) for p in (*HARD_DENY, *SECRET_DIRS, *STARTUP_FILES)]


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
    try:
        info = os.lstat(real)
    except OSError:
        return real  # a path that does not exist yet (a write target): nothing to inspect
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        # A hard link is the same file under another name, so the real path cannot tell where it really lives.
        raise _Refused(_fail("path_denied", f"'{raw}' is a hard link (the same file has another name), which PAI does not open.",
                             "Copy the file to a new name with a shell, or use a normal file."))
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
    bounds = {}
    for key in ("min_size", "max_size"):
        if params.get(key) is not None:
            try:
                bounds[key] = int(params[key])
            except (TypeError, ValueError):
                return _fail("bad_parameter", f"'{key}' must be a number of bytes.")
    for key in ("modified_after", "modified_before"):
        if params.get(key) is not None:
            stamp = _parse_time(params[key])
            if stamp is None:
                return _fail("bad_parameter", f"'{key}' must be a date such as 2026-12-01, a date and time, or epoch seconds.")
            bounds[key] = stamp
    rows: List[Dict[str, Any]] = []
    truncated = False
    # Without a sort the first `limit` entries (by name) are enough; with one every entry has to be seen.
    keep_all = sort is not None or bool(bounds)
    cap = MAX_SCAN if keep_all else limit

    def take(entry: "os.DirEntry[str]", label: str) -> bool:
        """False once no more entries are wanted."""
        nonlocal truncated
        if pattern and not fnmatch.fnmatchcase(entry.name.lower(), pattern):
            return True
        if want in ("file", "dir") and _kind(entry) != want:
            return True
        row = _row(entry, label)
        if bounds and (("min_size" in bounds and row["size"] < bounds["min_size"])
                       or ("max_size" in bounds and row["size"] > bounds["max_size"])
                       or ("modified_after" in bounds and row["mtime"] < bounds["modified_after"])
                       or ("modified_before" in bounds and row["mtime"] > bounds["modified_before"])):
            return True
        if len(rows) >= cap:
            truncated = True
            return False
        rows.append(row)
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
        rows.sort(key=_sort_key(sort or "name"), reverse=(order == "desc"))
        if len(rows) > limit:
            rows, truncated = rows[:limit], True
    lines = [f"{r['label']}\t{r['kind']}\t{r['size']}\t{_stamp(r['mtime'])}" for r in rows]
    return {"ok": True, "path": real, "count": len(lines), "truncated": truncated,
            "entries": [r["label"] for r in rows],                  # the names, as a list of strings
            "details": "".join(line + "\n" for line in lines),     # name\ttype\tsize\tmodified per line
            # The same rows as objects, aligned with `entries` (same order, same name strings) so a later step can
            # filter or sort them by field (data.select) and still hand a name on as an entries handle.
            "items": [{"name": r["label"], "kind": r["kind"], "size": r["size"], "modified": _stamp(r["mtime"])}
                      for r in rows]}


def _parse_time(value: Any) -> Optional[float]:
    """Epoch seconds from a number, ``2026-12-01`` or ``2026-12-01T10:30:00`` (UTC)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            import calendar
            return float(calendar.timegm(time.strptime(text, fmt)))
        except ValueError:
            continue
    return None


def _positive(value: Any, name: str, maximum: int) -> Optional[int]:
    if value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise _Refused(_fail("bad_parameter", f"'{name}' must be a whole number."))
    if n < 0:
        raise _Refused(_fail("bad_parameter", f"'{name}' cannot be negative."))
    return min(n, maximum)


def _read_part(real: str, params: Dict[str, Any], size: int, max_bytes: int) -> Dict[str, Any]:
    """A piece of a big file: ``head`` / ``tail`` lines, or ``offset`` + ``length`` bytes. Never reads the rest."""
    head = _positive(params.get("head"), "head", 100000)
    tail = _positive(params.get("tail"), "tail", 100000)
    offset = _positive(params.get("offset"), "offset", 1 << 62)
    length = _positive(params.get("length"), "length", max_bytes)
    if sum(x is not None for x in (head, tail)) + (offset is not None or length is not None) > 1:
        return _fail("bad_parameter", "Use only one of head, tail, or offset with length.")
    with open(real, "rb") as f:
        if tail is not None:
            block, pos, data = 65536, size, b""
            while pos > 0 and data.count(b"\n") <= tail and len(data) < max_bytes:
                step = min(block, pos)
                pos -= step
                f.seek(pos)
                data = f.read(step) + data
            lines = data.splitlines(keepends=True)[-tail:] if tail else []
            data = b"".join(lines)
        elif head is not None:
            lines = []
            for line in f:
                lines.append(line)
                if len(lines) >= head or sum(map(len, lines)) >= max_bytes:
                    break
            data = b"".join(lines)
        else:
            f.seek(offset or 0)
            data = f.read(min(length if length is not None else max_bytes, max_bytes))
    truncated = len(data) > max_bytes
    if truncated:
        data = data[-max_bytes:] if tail is not None else data[:max_bytes]
    if b"\x00" in data:
        return _fail("binary_file", "This is a binary file.", path=real, size=size)
    return {"ok": True, "path": real, "size": size, "content": data.decode("utf-8", "replace"), "encoding": "raw",
            "part": True, "returned_bytes": len(data), "truncated": truncated}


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
    if any(params.get(k) is not None for k in ("head", "tail", "offset", "length")):
        try:
            return _read_part(real, params, st.st_size, max_bytes)
        except PermissionError:
            return _fail("permission_denied", f"PAI may not read '{params.get('path')}' (the device's own permissions).")
    if st.st_size > max_bytes:
        return _fail("file_too_large", f"The file is {st.st_size} bytes; the limit for this read is {max_bytes}.",
                     "Ask for a larger maxBytes (at most 10 MB), or read part of it with tail, head, or offset and length.",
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
    create_dirs = params.get("create_dirs", True) not in (False, "false")
    if not create_dirs and not os.path.isdir(os.path.dirname(real)):
        return _fail("parent_missing", "The folder does not exist (set create_dirs to create it).")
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
        out["media_type"] = mimetypes.guess_type(real)[0] or "application/octet-stream"
    out["mode"] = oct(stat.S_IMODE(st.st_mode))
    out["owner_uid"] = st.st_uid
    out["changed_epoch"] = int(st.st_ctime)
    out["modified"] = _stamp(st.st_mtime)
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


def _overwrite_refused(params: Dict[str, Any], dst: str) -> Optional[Dict[str, Any]]:
    """The shared files contract: an existing destination is replaced only when ``overwrite`` is true."""
    if os.path.lexists(dst) and params.get("overwrite") not in (True, "true"):
        return _fail("destination_exists", "The destination already exists (set overwrite to replace it).",
                     destination=dst)
    return None


def _copy(params: Dict[str, Any]) -> Dict[str, Any]:
    src, dst = _two(params)
    if not os.path.lexists(src):
        return _fail("file_not_found", f"'{params.get('source')}' does not exist.")
    refused = _overwrite_refused(params, dst)
    if refused:
        return refused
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
    refused = _overwrite_refused(params, dst)
    if refused:
        return refused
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


# ------------------------------------------------------------------------------------------------ search, size, compare

GREP_FILE_MAX = 50 * 1024 * 1024          # bigger files are skipped (and counted), not read
GREP_LINE_MAX = 2000                       # characters of a line that are looked at
GREP_BUDGET_SECONDS = 15.0
DEFAULT_MATCHES, MAX_MATCHES = 200, 1000
GREP_SHOWN_MAX = 400                       # characters of a line that are returned (cut around the match)
GREP_TEXT_MAX = 28_000                     # bytes of text returned: a summary step reads 30 000 characters of it
GREP_SHARED_FILES = 20                     # up to this many files are all searched and share the result fairly


def _walk_files(root: str, glob: Optional[str], limit: int):
    """Regular files under ``root`` (never following symlinks), by name order, at most ``limit``."""
    if os.path.isfile(root):
        yield root
        return
    seen, stack = 0, [root]
    while stack:
        here = stack.pop()
        try:
            with os.scandir(here) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                stack.append(entry.path)
            elif entry.is_file(follow_symlinks=False) and (not glob or fnmatch.fnmatchcase(entry.name.lower(), glob)):
                seen += 1
                if seen > limit:
                    return
                yield entry.path


REGEX_FILE_SECONDS = 1.0     # one file's worth of regex matching; a pattern that needs longer is killed, not waited for

_WORKER = (
    "import sys, json, re\n"
    "first = json.loads(sys.stdin.readline())\n"
    "rx = re.compile(first['p'], first['f'])\n"
    "for raw in sys.stdin:\n"
    "    lines = json.loads(raw)\n"
    "    sys.stdout.write(json.dumps([i for i, l in enumerate(lines) if rx.search(l)]) + '\\n')\n"
    "    sys.stdout.flush()\n"
)


class _RegexWorker:
    """Regex matching in a separate, killable process: ``re`` backtracking holds the GIL, so a thread cannot be
    interrupted and one catastrophic pattern would freeze the whole device agent."""

    def __init__(self, pattern: str, flags: int) -> None:
        self.proc = subprocess.Popen([sys.executable, "-I", "-c", _WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
        self.proc.stdin.write((json.dumps({"p": pattern, "f": int(flags)}) + "\n").encode())
        self.proc.stdin.flush()

    def hits(self, lines: List[str], seconds: float) -> Optional[List[int]]:
        """Indexes of the matching lines, or None when the budget ran out (the worker is then killed)."""
        try:
            self.proc.stdin.write((json.dumps(lines) + "\n").encode())
            self.proc.stdin.flush()
            ready, _, _ = select.select([self.proc.stdout], [], [], seconds)
            if ready:
                line = self.proc.stdout.readline()
                if line:
                    return json.loads(line)
        except (OSError, ValueError):
            pass
        self.close()
        return None

    def close(self) -> None:
        try:
            os.killpg(self.proc.pid, 9)
        except OSError:
            pass
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.SubprocessError:
            pass


def _grep(params: Dict[str, Any]) -> Dict[str, Any]:
    """Matching lines of a file or of every file in a folder, found ON the device: only the matches travel back."""
    real = check_path(params.get("path"))
    needle = params.get("pattern")
    if not isinstance(needle, str) or not needle or len(needle) > 200:
        return _fail("bad_parameter", "'pattern' is required (at most 200 characters).")
    if not os.path.exists(real):
        return _fail("file_not_found", f"'{params.get('path')}' does not exist.")
    flags = re.IGNORECASE if params.get("ignore_case") in (True, "true") else 0
    use_regex = params.get("regex") in (True, "true")
    try:
        rx = re.compile(needle if use_regex else re.escape(needle), flags)
    except re.error as exc:
        return _fail("bad_parameter", f"'pattern' is not a valid regular expression: {exc}")
    try:
        context = min(max(int(params.get("context", 0)), 0), 5)
        cap = max(1, min(int(params.get("max_matches", DEFAULT_MATCHES)), MAX_MATCHES))
    except (TypeError, ValueError):
        return _fail("bad_parameter", "'context' and 'max_matches' must be whole numbers.")
    glob = str(params["glob"]).lower() if params.get("glob") else None
    sort = params.get("sort")
    if sort is not None and sort not in ("name", "size", "modified"):
        return _fail("bad_parameter", "'sort' must be name, size or modified.")
    order = params.get("order") or ("asc" if sort in (None, "name") else "desc")
    if order not in ("asc", "desc"):
        return _fail("bad_parameter", "'order' must be asc or desc.")
    try:
        max_files = None if params.get("max_files") is None else max(1, min(int(params["max_files"]), 1000))
    except (TypeError, ValueError):
        return _fail("bad_parameter", "'max_files' must be a whole number.")
    files = list(_walk_files(real, glob, MAX_SCAN))
    if sort in ("size", "modified"):                         # choose the files here: "the 3 largest logs" is one call
        def key(path: str):
            try:
                st = os.lstat(path)
            except OSError:
                return (0, path)
            return (st.st_size if sort == "size" else st.st_mtime, path)
        files.sort(key=key, reverse=(order == "desc"))
    elif sort == "name" and order == "desc":
        files.sort(reverse=True)
    if max_files is not None:
        files = files[:max_files]
    deadline = time.monotonic() + GREP_BUDGET_SECONDS
    worker = _RegexWorker(needle, flags) if use_regex else None
    try:
        return _grep_scan(files, real, rx, worker, deadline, context, cap)
    finally:
        if worker is not None:
            worker.close()


def _shown(line: str, rx: Any, plain: bool) -> str:
    """The line as it is returned: a long one is cut around the match. A regular expression is not run again here
    (only the worker may run it, it can be stopped), so such a line keeps its start."""
    if len(line) <= GREP_SHOWN_MAX:
        return line
    found = rx.search(line) if plain else None
    start = max(0, min(found.start() - GREP_SHOWN_MAX // 4, len(line) - GREP_SHOWN_MAX)) if found else 0
    end = start + GREP_SHOWN_MAX
    return ("..." if start else "") + line[start:end] + ("..." if end < len(line) else "")


def _hit_blocks(label: str, lines: List[str], hits: List[int], context: int, rx: Any, plain: bool) -> List[str]:
    """One piece of text per match: its line and the context lines no earlier match has shown."""
    blocks: List[str] = []
    marked, shown = set(hits), set()
    for i in hits:
        out = []
        for j in range(max(0, i - context), min(len(lines), i + context + 1)):
            if j not in shown:
                shown.add(j)
                out.append(f"{label}:{j + 1}{':' if j in marked else '-'} {_shown(lines[j], rx, plain)}\n")
        blocks.append("".join(out) + ("--\n" if context else ""))
    return blocks


def _share(groups: List[List[str]], cap: int) -> Tuple[List[int], bool]:
    """How many matches of each file are returned: one from every file in turn, until ``cap`` or the text limit."""
    taken = [0] * len(groups)
    left, room = cap, GREP_TEXT_MAX
    open_files = [n for n, blocks in enumerate(groups) if blocks]
    while open_files:
        for n in list(open_files):
            size = len(groups[n][taken[n]].encode("utf-8"))
            if left == 0 or size > room:
                return taken, True
            taken[n] += 1
            left -= 1
            room -= size
            if taken[n] == len(groups[n]):
                open_files.remove(n)
    return taken, False


def _grep_scan(files: List[str], real: str, rx, worker: Optional[_RegexWorker], deadline: float, context: int, cap: int) -> Dict[str, Any]:
    groups: List[List[str]] = []
    found_so_far = scanned = skipped = 0
    truncated = False
    share = len(files) <= GREP_SHARED_FILES          # few files: look at all of them, whatever the first ones hold
    for path in files:
        if time.monotonic() > deadline or (found_so_far >= cap and not share):
            truncated = True
            break
        try:
            if os.path.getsize(path) > GREP_FILE_MAX:
                skipped += 1
                continue
            with open(path, "rb") as f:
                head = f.read(4096)
                if b"\x00" in head:
                    skipped += 1                              # binary
                    continue
                f.seek(0)
                lines = [raw.decode("utf-8", "replace").rstrip("\r\n")[:GREP_LINE_MAX] for raw in f]
        except OSError:
            skipped += 1
            continue
        scanned += 1
        if worker is None:
            hit = [i for i, line in enumerate(lines) if rx.search(line)]
        else:
            found = worker.hits(lines, min(REGEX_FILE_SECONDS, max(0.05, deadline - time.monotonic())))
            if found is None:
                return _fail("pattern_too_slow", "That regular expression takes too long to match and was stopped.",
                             "Use a simpler pattern, or search for plain text (regex: false).")
            hit = found
        if not hit:
            continue
        if len(hit) > cap:
            truncated, hit = True, hit[:cap]
        found_so_far += len(hit)
        label = path if os.path.isdir(real) else os.path.basename(path)
        groups.append(_hit_blocks(label, lines, hit, context, rx, worker is None))
    taken, cut = _share(groups, cap)
    return {"ok": True, "path": real, "matches": sum(taken), "files_with_matches": len(groups), "files_scanned": scanned,
            "files_skipped": skipped, "truncated": truncated or cut,
            "searched": "".join(f + "\n" for f in files[:50]),      # the files that were searched, in order
            "text": "".join("".join(blocks[:n]) for blocks, n in zip(groups, taken, strict=True))}   # file:line: text


def _mkdir(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    if os.path.isfile(real):
        return _fail("not_a_directory", f"'{params.get('path')}' is a file.")
    if params.get("parents") in (False, "false") and not os.path.isdir(os.path.dirname(real)):
        return _fail("file_not_found", "The parent folder does not exist.", "Set parents=true to create it too.")
    existed = os.path.isdir(real)
    try:
        os.makedirs(real, exist_ok=True)
    except PermissionError:
        return _fail("permission_denied", f"PAI may not create '{params.get('path')}' (the device's own permissions).")
    except OSError as exc:
        return _fail("mkdir_failed", f"Could not create the folder: {exc.strerror or exc}")
    return {"ok": True, "path": real, "created": not existed}


HASHES = ("sha256", "sha1", "md5")


def _digest(real: str, algorithm: str) -> Tuple[str, int]:
    h, size = hashlib.new(algorithm), 0
    with open(real, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
            size += len(block)
    return h.hexdigest(), size


def _hash(params: Dict[str, Any]) -> Dict[str, Any]:
    real = check_path(params.get("path"))
    algorithm = params.get("algorithm") or "sha256"
    if algorithm not in HASHES:
        return _fail("bad_parameter", f"'algorithm' must be one of {', '.join(HASHES)}.")
    if not os.path.isfile(real):
        return _fail("file_not_found", f"'{params.get('path')}' is not a file that exists.")
    try:
        digest, size = _digest(real, algorithm)
    except PermissionError:
        return _fail("permission_denied", f"PAI may not read '{params.get('path')}' (the device's own permissions).")
    return {"ok": True, "path": real, "algorithm": algorithm, "hash": digest, "size": size}


DIFF_MAX = 1024 * 1024
DIFF_LINES = 200


def _diff(params: Dict[str, Any]) -> Dict[str, Any]:
    a = check_path(params.get("path"))
    b = check_path(params.get("other"), "other")
    for raw, real in ((params.get("path"), a), (params.get("other"), b)):
        if not os.path.isfile(real):
            return _fail("file_not_found", f"'{raw}' is not a file that exists.")
    try:
        (ha, sa), (hb, sb) = _digest(a, "sha256"), _digest(b, "sha256")
    except PermissionError:
        return _fail("permission_denied", "PAI may not read one of the files (the device's own permissions).")
    out: Dict[str, Any] = {"ok": True, "path": a, "other": b, "identical": ha == hb, "size": sa, "other_size": sb}
    if ha != hb and sa <= DIFF_MAX and sb <= DIFF_MAX:
        try:
            ta = open(a, "rb").read()
            tb = open(b, "rb").read()
        except OSError:
            return out
        if b"\x00" not in ta and b"\x00" not in tb:
            lines = list(difflib.unified_diff(ta.decode("utf-8", "replace").splitlines(), tb.decode("utf-8", "replace").splitlines(),
                                              fromfile=os.path.basename(a), tofile=os.path.basename(b), lineterm="", n=2))
            out["diff"] = "".join(line + "\n" for line in lines[:DIFF_LINES])
            out["diff_truncated"] = len(lines) > DIFF_LINES
    return out


def _du(params: Dict[str, Any]) -> Dict[str, Any]:
    """Size of a folder and of its biggest children, without listing everything."""
    real = check_path(params.get("path"))
    if not os.path.isdir(real):
        return _fail("not_a_directory", f"'{params.get('path')}' is not a folder.") if os.path.exists(real) \
            else _fail("file_not_found", f"'{params.get('path')}' does not exist.")
    try:
        top = max(1, min(int(params.get("top", 20)), 200))
    except (TypeError, ValueError):
        top = 20
    children, files, dirs, total, scanned, truncated = [], 0, 0, 0, 0, False
    try:
        with os.scandir(real) as it:
            entries = sorted(it, key=lambda e: e.name)
    except PermissionError:
        return _fail("permission_denied", f"PAI may not open '{params.get('path')}' (the device's own permissions).")
    for entry in entries:
        size = n_files = 0
        if entry.is_dir(follow_symlinks=False):
            dirs += 1
            for path in _walk_files(entry.path, None, MAX_SCAN):
                scanned += 1
                try:
                    size += os.lstat(path).st_size
                    n_files += 1
                except OSError:
                    pass
                if scanned >= MAX_SCAN:
                    truncated = True
                    break
        else:
            scanned += 1
            files += 1
            n_files = 1
            size = _size(entry)
        files += n_files if entry.is_dir(follow_symlinks=False) else 0
        total += size
        children.append((size, entry.name, "dir" if entry.is_dir(follow_symlinks=False) else "file", n_files))
        if truncated:
            break
    children.sort(key=lambda c: (-c[0], c[1]))
    shown = children[:top]
    return {"ok": True, "path": real, "total_bytes": total, "files": files, "folders": dirs, "truncated": truncated,
            "entries": [n for _, n, _, _ in shown],
            "items": [{"name": n, "kind": k, "size": sz} for sz, n, k, _ in shown],
            "details": "".join(f"{n}\t{k}\t{sz}\t{c}\n" for sz, n, k, c in shown)}   # name\ttype\tbytes\tfiles


READ_MANY_FILES = 20
READ_MANY_TOTAL = 2 * 1024 * 1024


def _read_many(params: Dict[str, Any]) -> Dict[str, Any]:
    paths = params.get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        return _fail("missing_required_param", "Missing required parameter: paths (a list of file paths)")
    if len(paths) > READ_MANY_FILES:
        return _fail("bad_parameter", f"At most {READ_MANY_FILES} files in one call.")
    real = [check_path(p) for p in paths]                       # every path is checked before any is read
    budget, parts, failed = READ_MANY_TOTAL, [], []
    for raw, path in zip(paths, real):
        one = _read({"path": raw, "maxBytes": min(budget, DEFAULT_READ_BYTES)}) if budget > 0 else \
            _fail("budget_exhausted", "The size limit for one call was reached.")
        if one.get("ok") and one.get("encoding") == "raw":
            budget -= len(one["content"].encode("utf-8"))
            parts.append(f"=== {path} ===\n{one['content']}")
        else:
            failed.append({"path": path, "error": one.get("error", "failed"), "message": one.get("message", "")})
    return {"ok": True, "count": len(parts), "failed": failed, "text": "\n".join(parts)}


ARCHIVE_FORMATS = ("zip", "tar.gz")
EXTRACT_MAX_BYTES = 1 << 30
EXTRACT_MAX_FILES = 20000


def _archive(params: Dict[str, Any]) -> Dict[str, Any]:
    src, dst = _two(params)
    fmt = params.get("format") or ("tar.gz" if dst.endswith((".tar.gz", ".tgz")) else "zip")
    if fmt not in ARCHIVE_FORMATS:
        return _fail("bad_parameter", f"'format' must be one of {', '.join(ARCHIVE_FORMATS)}.")
    if not os.path.lexists(src):
        return _fail("file_not_found", f"'{params.get('source')}' does not exist.")
    if os.path.lexists(dst):
        return _fail("already_exists", f"'{params.get('destination')}' already exists; it is never overwritten.",
                     "Pick another destination name.")
    if _within(dst, src) and os.path.isdir(src):
        return _fail("bad_parameter", "The archive cannot be created inside the folder it packs.")
    base, count = os.path.basename(src.rstrip(os.sep)), 0
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if fmt == "zip":
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
                for path in _walk_files(src, None, EXTRACT_MAX_FILES):
                    z.write(path, os.path.join(base, os.path.relpath(path, src)) if os.path.isdir(src) else base)
                    count += 1
        else:
            with tarfile.open(dst, "w:gz") as t:
                for path in _walk_files(src, None, EXTRACT_MAX_FILES):
                    t.add(path, arcname=os.path.join(base, os.path.relpath(path, src)) if os.path.isdir(src) else base,
                          recursive=False)
                    count += 1
    except PermissionError:
        return _fail("permission_denied", "PAI may not do that (the device's own permissions).")
    except OSError as exc:
        return _fail("archive_failed", f"Could not create the archive: {exc.strerror or exc}")
    return {"ok": True, "source": src, "destination": dst, "format": fmt, "files": count, "size": os.path.getsize(dst)}


def _extract(params: Dict[str, Any]) -> Dict[str, Any]:
    """Unpack a zip or tar.gz into a folder. Every member must land INSIDE it (no ``..``, no absolute names), links
    are skipped, nothing existing is overwritten, and the size and count are bounded (zip bombs)."""
    src, dst = _two(params)
    if not os.path.isfile(src):
        return _fail("file_not_found", f"'{params.get('source')}' is not a file that exists.")
    written, skipped, total = [], [], 0

    def target(name: str) -> Optional[str]:
        path = os.path.realpath(os.path.join(dst, name))
        return path if _within(path, dst) and path != dst and not name.startswith(("/", "\\")) else None

    def place(name: str, opener, size: int) -> None:
        nonlocal total
        path = target(name)
        if path is None or os.path.lexists(path) or len(written) >= EXTRACT_MAX_FILES or total + size > EXTRACT_MAX_BYTES:
            skipped.append(name)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with opener() as r, open(path, "xb") as w:
            copied = 0
            for block in iter(lambda: r.read(1 << 20), b""):
                copied += len(block)
                if total + copied > EXTRACT_MAX_BYTES:        # the header lied about the size
                    w.close()
                    os.remove(path)
                    skipped.append(name)
                    return
                w.write(block)
        total += copied
        written.append(name)

    try:
        os.makedirs(dst, exist_ok=True)
        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as z:
                for info in z.infolist():
                    if info.is_dir() or (info.external_attr >> 28) == 0xA:       # folders are implied; symlinks skipped
                        continue
                    place(info.filename, lambda i=info: z.open(i), info.file_size)
        elif tarfile.is_tarfile(src):
            with tarfile.open(src) as t:
                for member in t:
                    if not member.isreg():
                        if not member.isdir():
                            skipped.append(member.name)                          # links, devices, fifos
                        continue
                    place(member.name, lambda m=member: t.extractfile(m), member.size)
        else:
            return _fail("bad_parameter", "That is not a zip or tar.gz archive.")
    except PermissionError:
        return _fail("permission_denied", "PAI may not do that (the device's own permissions).")
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        return _fail("extract_failed", f"Could not unpack the archive: {getattr(exc, 'strerror', None) or exc}")
    return {"ok": True, "source": src, "destination": dst, "extracted": len(written), "skipped": len(skipped),
            "skipped_names": skipped[:20], "bytes": total}


_OPS = {"files.list": _list, "files.read": _read, "files.write": _write, "files.stat": _stat,
        "files.delete": _delete, "files.copy": _copy, "files.move": _move,
        "files.grep": _grep, "files.mkdir": _mkdir, "files.hash": _hash, "files.diff": _diff, "files.du": _du,
        "files.read_many": _read_many, "files.archive": _archive, "files.extract": _extract}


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
