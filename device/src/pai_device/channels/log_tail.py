"""``log.tail/1`` on the device: a bounded, read-only reader of the end of one log file (design section 8).

Everything here is bounded and synchronous (small reads, no network, no clock): the runner decides when to call it.

* The path is re-resolved and re-checked against the folder policy on EVERY poll, so a symlink swapped in after the
  channel opened cannot lead outside the allowed folders. The file is opened with ``O_NOFOLLOW | O_NONBLOCK`` and must
  be a regular file (a FIFO or a device node is refused, never opened for reading).
* Rotation (a different inode) and truncation (a smaller size) are reported as events, never silent.
* A line is held back until its newline arrives (a partial line is never sent early); a line with no newline longer
  than the read cap is emitted cut at the cap and the rest of it is discarded.
* Each line is decoded (invalid UTF-8 replaced), cleaned of control characters and ANSI escapes, redacted, and cut at
  the byte limit (at a character boundary) with a marker. Redaction happens before cutting.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator

from ..path_policy import resolve
from .redact import Redactor

NAME, VERSION = "log.tail", 1
LIVE_BACKLOG_BYTES = 64 * 1024
SNAPSHOT_BACKLOG_BYTES = 256 * 1024
READ_SLICE = 64 * 1024              # bytes read per slice
SLICES_PER_POLL = 4                 # at most 256 KiB per poll
MAX_LAG = 4 * 1024 * 1024           # behind by more than this: jump to the tail and say so
COUNT_CAP = 64 * 1024 * 1024        # newlines are counted exactly in a skipped region up to this size, then estimated
MAX_LINE_READ = 64 * 1024           # a raw line is cut here before any processing
TRUNCATED_MARK = "...[line truncated]"

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class LogTailSpec(BaseModel):
    """The device re-validates the server's parameters; it trusts nothing it was sent."""
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    backlog_lines: StrictInt = Field(default=200, ge=0, le=1000)
    follow: StrictBool = True
    strip_ansi: StrictBool = True
    redact_extra: List[str] = Field(default_factory=list, max_length=10)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if "\x00" in v or ".." in v.replace("\\", "/").split("/"):
            raise ValueError("the path must not contain '..'")
        if not (v.startswith("/") or v.startswith("~")):
            raise ValueError("the path must be absolute (or start with ~)")
        return v


def parse_spec(params: Any) -> LogTailSpec:
    if not isinstance(params, dict):
        raise ValueError("the channel parameters are not an object")
    try:
        return LogTailSpec.model_validate(params)
    except ValidationError as exc:
        e = exc.errors()[0]
        where = ".".join(str(x) for x in e.get("loc", ()))
        raise ValueError(f"{where}: {str(e.get('msg', 'invalid')).removeprefix('Value error, ')}") from None


@dataclass
class Limits:
    max_line_bytes: int = 4096
    max_lines_per_s: int = 200
    max_bytes_per_s: int = 262144
    batch_ms: int = 200

    @classmethod
    def parse(cls, raw: Any) -> "Limits":
        """Same ranges as the server's ``ChannelLimits``; anything outside is refused, not clamped."""
        raw = raw or {}
        if not isinstance(raw, dict):
            raise ValueError("limits is not an object")
        base = cls()
        ranges = {"max_line_bytes": (64, 65536), "max_lines_per_s": (1, 10000),
                  "max_bytes_per_s": (1024, 16 * 1024 * 1024), "batch_ms": (20, 5000)}
        for key, value in raw.items():
            if key not in ranges:
                raise ValueError(f"limits.{key}: unknown field")
            lo, hi = ranges[key]
            if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
                raise ValueError(f"limits.{key}: must be a whole number from {lo} to {hi}")
            setattr(base, key, value)
        return base


@dataclass
class Poll:
    lines: List[str] = field(default_factory=list)
    events: List[Tuple[str, str]] = field(default_factory=list)     # (kind, plain-words detail)
    dropped: int = 0                                                # lines skipped because the reader fell too far behind
    refused: Optional[str] = None                                   # the policy no longer allows this: the channel must end


RefusalFn = Callable[[str], Optional[str]]


def clean_line(raw: bytes, *, strip_ansi: bool, redactor: Redactor, max_line_bytes: int) -> str:
    text = raw[:MAX_LINE_READ].decode("utf-8", "replace").rstrip("\r")
    if strip_ansi:
        text = _ANSI.sub("", text)
    text = _CONTROL.sub("", text)
    text = redactor.apply(text)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_line_bytes:
        return text
    budget = max_line_bytes - len(TRUNCATED_MARK.encode("utf-8"))
    return encoded[:max(budget, 0)].decode("utf-8", "ignore") + TRUNCATED_MARK


class LogTailReader:
    def __init__(self, spec: LogTailSpec, *, refusal: RefusalFn, redactor: Redactor, limits: Limits) -> None:
        self.spec = spec
        self._refusal = refusal
        self._redactor = redactor
        self._limits = limits
        self._offset = 0
        self._ident: Optional[Tuple[int, int]] = None
        self._pending = b""
        self._discarding = False
        self.missing = False                     # the file is currently absent (the runner times this out)

    # ------------------------------------------------------------------ opening a file safely
    def _open(self) -> Tuple[Any, os.stat_result]:
        real = resolve(self.spec.path)
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(real, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise IsADirectoryError("not a regular file")
            return os.fdopen(fd, "rb"), st
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    def _guard(self) -> Optional[str]:
        return self._refusal(resolve(self.spec.path))

    def _clean(self, raw: bytes) -> str:
        return clean_line(raw, strip_ansi=self.spec.strip_ansi, redactor=self._redactor,
                          max_line_bytes=self._limits.max_line_bytes)

    # ------------------------------------------------------------------ the first read
    def backlog(self) -> Poll:
        out = Poll()
        reason = self._guard()
        if reason:
            out.refused = reason
            return out
        try:
            f, st = self._open()
        except FileNotFoundError:
            self.missing = True
            out.events.append(("file_missing", "the log file does not exist (yet)"))
            return out
        except IsADirectoryError:
            out.refused = "that is not a regular file (folders, pipes and devices cannot be tailed)"
            return out
        except OSError as exc:
            out.refused = f"cannot read the file: {exc.strerror or exc}"
            return out
        with f:
            size = st.st_size
            bound = SNAPSHOT_BACKLOG_BYTES if not self.spec.follow else LIVE_BACKLOG_BYTES
            start = max(0, size - bound)
            f.seek(start)
            data = f.read(size - start)
        self._ident = (st.st_dev, st.st_ino)
        self._offset = size
        if self.spec.backlog_lines == 0 or not data:
            return out
        if start > 0:                                            # we began in the middle of a line: drop that piece
            nl = data.find(b"\n")
            data = data[nl + 1:] if nl >= 0 else b""
        parts = data.split(b"\n")
        tail = parts.pop()                                       # b"" when the data ended with a newline
        if tail:
            if self.spec.follow:
                self._pending = tail[:MAX_LINE_READ]             # still being written: wait for its newline
            else:
                parts.append(tail)                               # a snapshot is of a finished file
        lines = [self._clean(p) for p in parts]                  # in order: a private-key block spans lines
        out.lines = lines[-self.spec.backlog_lines:]
        return out

    # ------------------------------------------------------------------ following
    def poll(self) -> Poll:
        out = Poll()
        reason = self._guard()
        if reason:
            out.refused = reason
            return out
        try:
            f, st = self._open()
        except FileNotFoundError:
            if not self.missing:
                self.missing = True
                out.events.append(("file_missing", "the log file disappeared"))
            return out
        except IsADirectoryError:
            out.refused = "that is not a regular file (folders, pipes and devices cannot be tailed)"
            return out
        except OSError as exc:
            out.refused = f"cannot read the file: {exc.strerror or exc}"
            return out
        with f:
            ident, size = (st.st_dev, st.st_ino), st.st_size
            if self.missing:                                     # it is back: read the new file from its start
                self.missing = False
                self._reset(ident)
                out.events.append(("rotated", "the log file is back"))
            elif self._ident is not None and ident != self._ident:
                self._flush_pending(out)
                self._reset(ident)
                out.events.append(("rotated", "the log was rotated; following the new file"))
            elif size < self._offset:
                self._pending, self._discarding = b"", False
                self._offset = 0
                out.events.append(("truncated", "the log was truncated; following from its start"))
            if size - self._offset > MAX_LAG:                    # far behind: keep "now" instead of reading for minutes
                skip_to = size - READ_SLICE
                out.dropped += self._count_lines(f, self._offset, skip_to)
                self._offset, self._pending, self._discarding = skip_to, b"", True
            budget = READ_SLICE * SLICES_PER_POLL
            while self._offset < size and budget > 0:
                f.seek(self._offset)
                chunk = f.read(min(READ_SLICE, size - self._offset, budget))
                if not chunk:
                    break
                self._offset += len(chunk)
                budget -= len(chunk)
                self._consume(chunk, out)
        return out

    def _reset(self, ident: Tuple[int, int]) -> None:
        self._ident, self._offset, self._pending, self._discarding = ident, 0, b"", False

    def _flush_pending(self, out: Poll) -> None:
        if self._pending and not self._discarding:
            out.lines.append(self._clean(self._pending))
        self._pending, self._discarding = b"", False

    def _consume(self, chunk: bytes, out: Poll) -> None:
        if self._discarding:                                     # the rest of an over-long line
            nl = chunk.find(b"\n")
            if nl < 0:
                return
            chunk, self._discarding = chunk[nl + 1:], False
        data = self._pending + chunk
        parts = data.split(b"\n")
        self._pending = parts.pop()
        for p in parts:
            out.lines.append(self._clean(p))
        if len(self._pending) > MAX_LINE_READ:                   # no newline in sight and already too long
            out.lines.append(self._clean(self._pending[:MAX_LINE_READ]))
            self._pending, self._discarding = b"", True

    @staticmethod
    def _count_lines(f: Any, start: int, end: int) -> int:
        """Lines in a region we are skipping: counted exactly up to COUNT_CAP, estimated beyond it."""
        if end <= start:
            return 0
        span = end - start
        counted = min(span, COUNT_CAP)
        total, pos = 0, start
        while pos < start + counted:
            f.seek(pos)
            block = f.read(min(1024 * 1024, start + counted - pos))
            if not block:
                break
            total += block.count(b"\n")
            pos += len(block)
        if span > counted:
            total += int(total * (span - counted) / max(counted, 1))
        return total


# ---------------------------------------------------------------------- rate limiting
class Batcher:
    """Collects lines for one batch window and applies the per-window budgets.

    When over budget it keeps the NEWEST lines that fit and reports how many it dropped: a tail is for "what is
    happening now", not for lossless capture (design section 8, step 6)."""

    def __init__(self, limits: Limits) -> None:
        window = limits.batch_ms / 1000.0
        self.max_lines = max(1, int(limits.max_lines_per_s * window))
        self.max_bytes = max(limits.max_line_bytes + 64, int(limits.max_bytes_per_s * window))   # one longest line always fits
        self._items: List[Dict[str, Any]] = []
        self._sizes: List[int] = []
        self._bytes = 0
        self._dropped = 0

    def add(self, lines: List[str], ts: float, dropped: int = 0) -> None:
        self._dropped += dropped
        for text in lines:
            size = len(text.encode("utf-8")) + 24                # 24: the JSON around it ({"text":...,"ts":...})
            self._items.append({"text": text, "ts": ts})
            self._sizes.append(size)
            self._bytes += size
        # Bound memory between flushes: never hold more than a few windows' worth.
        while len(self._items) > self.max_lines * 4 or self._bytes > self.max_bytes * 4:
            self._bytes -= self._sizes.pop(0)
            self._items.pop(0)
            self._dropped += 1

    def pending(self) -> bool:
        return bool(self._items) or self._dropped > 0

    def take(self) -> Tuple[List[Dict[str, Any]], int]:
        keep, kept_bytes = 0, 0
        for size in reversed(self._sizes):
            if keep >= self.max_lines or kept_bytes + size > self.max_bytes:
                break
            keep += 1
            kept_bytes += size
        dropped = self._dropped + (len(self._items) - keep)
        items = self._items[len(self._items) - keep:] if keep else []
        self._items, self._sizes, self._bytes, self._dropped = [], [], 0, 0
        return items, dropped
