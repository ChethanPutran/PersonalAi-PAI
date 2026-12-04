"""File integrity (sha256 + size) and hostile-archive-safe extraction."""
from __future__ import annotations

import hashlib
import hmac
import os
import stat
import tarfile
from pathlib import Path, PurePosixPath
from typing import Optional

from .errors import IntegrityError, UnsafeArchiveError

_CHUNK = 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def verify_file(path: Path, sha256: str, size: Optional[int] = None) -> None:
    """Raise IntegrityError unless ``path`` has exactly the signed size and sha256."""
    actual_size = path.stat().st_size
    if size is not None and actual_size != size:
        raise IntegrityError(f"{path.name}: size {actual_size} != signed size {size}")
    if not hmac.compare_digest(sha256_file(path), sha256.lower()):
        raise IntegrityError(f"{path.name}: sha256 does not match the signed manifest")


def safe_extract_tar(
    archive: Path,
    dest: Path,
    *,
    max_files: int = 50_000,
    max_total_bytes: int = 4 * 1024**3,
) -> int:
    """Extract a .tar.gz into ``dest`` (which must not already exist) and return the file count.

    Refuses: absolute paths, ``..``, hard links, devices/fifos, symlinks that point outside ``dest``, writes through
    a symlinked directory, more than ``max_files`` / ``max_total_bytes`` (zip bombs). setuid/setgid/sticky bits are
    dropped and group/other write bits cleared; the owner's execute bit is kept.
    """
    dest = Path(dest)
    if dest.exists():
        raise UnsafeArchiveError(f"{dest} already exists")
    dest.mkdir(parents=True)
    root = os.path.realpath(dest)
    files = 0
    total = 0

    def inside(p: str) -> bool:
        return os.path.commonpath([root, os.path.realpath(p)]) == root

    try:
        with tarfile.open(archive, "r:*") as tar:
            for m in tar:
                name = PurePosixPath(m.name)
                if name.is_absolute() or ".." in name.parts:
                    raise UnsafeArchiveError(f"unsafe path in archive: {m.name!r}")
                if str(name) in ("", "."):
                    continue
                target = dest.joinpath(*name.parts)
                if not inside(str(target.parent)):
                    raise UnsafeArchiveError(f"{m.name!r} would be written outside the target")
                if m.isdir():
                    if os.path.islink(target):
                        raise UnsafeArchiveError(f"directory member {m.name!r} is a symlink created earlier in the archive")
                    target.mkdir(parents=True, exist_ok=True)
                    os.chmod(target, 0o755)
                    continue
                if m.issym():
                    link = PurePosixPath(m.linkname)
                    if link.is_absolute():
                        raise UnsafeArchiveError(f"absolute symlink in archive: {m.name!r} -> {m.linkname!r}")
                    resolved = os.path.realpath(os.path.join(target.parent, *link.parts))   # follows links made earlier
                    if not inside(resolved):
                        raise UnsafeArchiveError(f"symlink escapes the target: {m.name!r} -> {m.linkname!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(m.linkname, target)
                    continue
                if not m.isfile():
                    raise UnsafeArchiveError(f"{m.name!r}: only files, directories and safe symlinks are allowed")
                files += 1
                total += max(m.size, 0)
                if files > max_files or total > max_total_bytes:
                    raise UnsafeArchiveError("archive is too large (possible bomb)")
                target.parent.mkdir(parents=True, exist_ok=True)
                mode = 0o755 if m.mode & stat.S_IXUSR else 0o644
                try:
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
                except FileExistsError as exc:                 # duplicate member, or a file over a symlink
                    raise UnsafeArchiveError(f"{m.name!r} appears twice or collides with a link") from exc
                with os.fdopen(fd, "wb") as out:
                    src = tar.extractfile(m)
                    if src is None:
                        raise UnsafeArchiveError(f"cannot read {m.name!r}")
                    written = 0
                    while chunk := src.read(_CHUNK):
                        written += len(chunk)
                        if written > m.size:                       # a lying header
                            raise UnsafeArchiveError(f"{m.name!r} is larger than its header says")
                        out.write(chunk)
                os.chmod(target, mode)
    except BaseException:
        import shutil
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return files
