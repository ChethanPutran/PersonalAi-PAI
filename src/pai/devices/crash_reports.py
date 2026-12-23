"""Crash reports from devices: what broke on a device after an update, readable by its owner.

A device that crashed writes a redacted traceback to its own state directory and uploads it after it is back online
(``POST /devices/{id}/crash-report``, allowed with the device's own credential). The server keeps a few small reports
per device for a limited time, in files (no database table), and shows them only to the device's owner. Nothing here
runs code or contacts anyone: a report is text.

A traceback can contain paths, user names and, rarely, a token in a message. The device redacts before it saves, and
this module redacts again before it stores (the server does not trust the device to have done it).
"""

from __future__ import annotations

import builtins
import hashlib
import json
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_TRACEBACK_CHARS = 24_000
MAX_PER_DEVICE = 20
DEFAULT_TTL_DAYS = 30.0

# These read text a crash produced, of any length. A repetition that can start anywhere has an upper limit, or the time
# grows with the square of the length.
_HOME = re.compile(r"(?:/home/[^/\s\"']+|/Users/[^/\s\"']+|[A-Za-z]:\\Users\\[^\\\s\"']+|/root)")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,1000}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_ENROLL = re.compile(r"pai_enr_[A-Za-z0-9_-]+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
# A variable or key NAME that ends in a secret word (PAI_PASSWORD, OPENAI_API_KEY, db_secret), as ``NAME=value``,
# ``NAME: value`` or the quoted forms of a printed dict (``'password': 'x'``, ``"token": "x"``).
_ASSIGN = re.compile(
    r"(?i)((?:password|passwd|secret|token|api[_-]?key|authorization|credential|private[_-]?key)[A-Za-z0-9_]{0,200})"
    r"([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,300}://)[^/\s:@]+:[^/\s@]+@")
# Well-known key shapes, whatever surrounds them: AWS access keys, GitHub, Slack, Google and sk- style API keys.
_KEY_SHAPES = re.compile(
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAIza[A-Za-z0-9_-]{30,}\b|\bsk-[A-Za-z0-9_-]{16,}"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,300}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(text: str) -> str:
    """Paths, user names, tokens, passwords and e-mail addresses out of a traceback."""
    text = _HOME.sub("~", text or "")
    text = _JWT.sub("[token]", text)
    text = _ENROLL.sub("[token]", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [token]", text)
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}[redacted]@", text)
    text = _KEY_SHAPES.sub("[token]", text)
    text = _ASSIGN.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    return _EMAIL.sub("[email]", text)


def clean_report(raw: dict[str, Any]) -> dict[str, Any]:
    """The only fields a report may have, bounded and redacted."""

    def s(key: str, n: int) -> str:
        v = raw.get(key)
        return redact(str(v))[:n] if isinstance(v, (str, int, float)) else ""

    tb = redact(str(raw.get("traceback") or ""))
    if len(tb) > MAX_TRACEBACK_CHARS:  # keep the end: the failing call is at the bottom
        tb = "[... cut ...]\n" + tb[-MAX_TRACEBACK_CHARS:]
    return {
        "kind": s("kind", 40) or "crash",
        "summary": s("summary", 300),
        "version": s("version", 40),
        "python": s("python", 40),
        "platform": s("platform", 80),
        "occurred_at": s("occurred_at", 40),
        "traceback": tb,
    }


class CrashReportStore:
    def __init__(
        self,
        directory: Path,
        *,
        ttl_days: float = DEFAULT_TTL_DAYS,
        max_per_device: int = MAX_PER_DEVICE,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._dir = Path(directory)
        self._ttl = ttl_days * 86400
        self._max = max_per_device
        self._clock = clock

    def _device_dir(self, user_id: str, device_id: str) -> Path:
        key = hashlib.sha256(f"{user_id}\x00{device_id}".encode()).hexdigest()[:32]
        return self._dir / key

    def _read(self, folder: Path) -> builtins.list[dict[str, Any]]:
        out = []
        for f in sorted(folder.glob("*.json")):
            try:
                out.append(json.loads(f.read_text()))
            except (OSError, ValueError):
                f.unlink(missing_ok=True)
        return out

    def add(self, user_id: str, device_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        folder = self._device_dir(user_id, device_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        now = self._clock()
        rec = {
            "id": f"crash_{uuid.uuid4().hex[:12]}",
            "user_id": user_id,
            "device_id": device_id,
            "received_at": now,
            **clean_report(raw),
        }
        stamp = int(now * 1000)
        existing = sorted(folder.glob("*.json"))
        if existing:  # two reports in one millisecond must still sort in arrival order
            stamp = max(stamp, int(existing[-1].name.split("-", 1)[0]) + 1)
        path = folder / f"{stamp:015d}-{rec['id']}.json"
        path.write_text(json.dumps(rec))
        path.chmod(0o600)
        self._trim(folder, now)
        return self._public(rec)

    def _trim(self, folder: Path, now: float) -> None:
        files = sorted(folder.glob("*.json"))
        for f in files:
            try:
                if now - json.loads(f.read_text()).get("received_at", now) > self._ttl:
                    f.unlink(missing_ok=True)
            except (OSError, ValueError):
                f.unlink(missing_ok=True)
        files = sorted(folder.glob("*.json"))
        for f in files[: -self._max] if self._max > 0 else files:
            f.unlink(missing_ok=True)

    @staticmethod
    def _public(rec: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in rec.items() if k != "user_id"}

    def list(self, user_id: str, device_id: str) -> builtins.list[dict[str, Any]]:
        """Newest first; only this user's reports of this device."""
        folder = self._device_dir(user_id, device_id)
        if not folder.is_dir():
            return []
        self._trim(folder, self._clock())
        rows = [r for r in self._read(folder) if r.get("user_id") == user_id and r.get("device_id") == device_id]
        return [self._public(r) for r in reversed(rows)]

    def clear(self, user_id: str, device_id: str) -> int:
        folder = self._device_dir(user_id, device_id)
        n = 0
        if folder.is_dir():
            for f in folder.glob("*.json"):
                f.unlink(missing_ok=True)
                n += 1
        return n
